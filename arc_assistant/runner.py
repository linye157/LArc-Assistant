from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor

from PIL import ImageChops, ImageStat
from dataclasses import asdict

from .data import STATS, STYLE, normalized
from .events import effect_signature, event_sections, select_event_effect, validate_event_sections
from .evolutions import (EVOLUTION_CONFIRM, EVOLUTION_SELECT, enabled_evolution_submit,
                         evolution_pairs, read_evolution_rows)
from .planner import Action, fits_skill, next_race, recommend_skills, score_actions, upgrade_value
from .vision import HOME_PAGES, ReadError, _skill_text, pixel_box, sane_number


# On these verified pages, one click advances to a different screen. While waiting,
# an unchanged page (or a rerender of it) is never a reason to click again.
ONE_SHOT_FLOWS = frozenset({"flow_race_confirm", "flow_represent_confirm", "flow_race_lineup",
                           "flow_race_standings", "flow_goal_done", "flow_goal_list",
                           "flow_represent_schedule", "flow_end_confirm", "flow_apt_confirm", "flow_apt_reward",
                           "flow_race_summary"})


class Runner:
    def __init__(self, window, vision, scenario, plan, race, cancelled, report,
                 max_failure=15, settle=.48, *, review_skills=False, transition_wait=0, training_reader=None,
                 core_skills=(), extra_skills=(), extra_reserve=450, training_map=None):
        self.window, self.vision = window, vision
        self.scenario, self.plan, self.race = scenario, plan, race
        self.cancelled, self.report = cancelled, report
        self.max_failure, self.settle = max_failure, settle
        self.review_skills = review_skills
        self.transition_wait = transition_wait
        self.training_reader = training_reader
        self.training_map = training_map
        self.core_skills = tuple(dict.fromkeys(core_skills))
        self.extra_skills = tuple(dict.fromkeys(extra_skills))
        self.extra_reserve = extra_reserve
        self.state = None
        self._pending_turn = None
        self._race_open = None
        self._race_selected = False
        self._representative_race = False
        self._pending_upgrade = None
        self._aptitude_checked = None
        self._skills_checked = None
        self._skill_purchase = None
        self._skill_batch = None
        self._skill_draft = None
        self._evolution_pending = None
        self._settling_skills = False
        self._learned_skills = set()
        self._flow_timeout = 3
        self._next_observation = None
        self._home_read = None

    def _check(self):
        if self.cancelled() or self.window.stop_requested():
            raise ReadError("已停止")

    def _wait(self, seconds):
        until = time.monotonic() + seconds
        while time.monotonic() < until:
            self._check()
            time.sleep(min(.05, max(0, until - time.monotonic())))

    def _observe_home(self, image, page):
        # _take, the CLI stop gate, and _read_stats can all inspect the same
        # frame. Cache only that exact frame with the same validation baseline.
        cached = self._home_read
        if cached and cached[0] is image and cached[1] == page and cached[2] is self.state:
            return cached[3]
        observed = self.vision.home(image, page, self.state)
        self._home_read = (image, page, self.state, observed)
        return observed

    def _take(self, expected=None, timeout=3, marker=None, *, skip=(), after_turn=None):
        until = time.monotonic() + timeout
        last_error = None
        while True:
            self._check()
            image = self.window.capture()
            try:
                page = self.vision.identify(image)
                if page in skip:
                    raise ReadError(f"画面仍停在 {page}，未确认回合行动的结果")
                if expected and page not in expected:
                    raise ReadError(f"当前为 {page}，预期 {' / '.join(expected)}")
                if marker and not self.vision.marker(image, page, marker):
                    raise ReadError(f"未确认预期状态 {marker}")
                if page in HOME_PAGES:
                    observed = self._observe_home(image, page)
                    if after_turn is not None and observed.turn <= after_turn:
                        raise ReadError("正在等待本次行动结束")
                return image, page
            except ReadError as error:
                last_error = error
            if time.monotonic() >= until:
                self.report("frame", image)
                if after_turn is not None:
                    raise ReadError(f"第 {after_turn} 回合行动已提交，等待转场超时：{last_error}") from last_error
                raise last_error
            self._wait(.17)

    def _await_transition(self, expected=None, *, timeout=8, skip=(), after_turn=None, phase):
        """Observe after an input, without replaying it or relaxing identity checks."""
        budget = max(timeout, self.transition_wait)
        started = time.monotonic()
        try:
            result = self._take(expected, timeout=budget, skip=skip, after_turn=after_turn)
        except ReadError:
            if self.transition_wait:
                self.report("transition", {"phase": phase, "seconds": round(time.monotonic() - started, 2),
                                           "status": "unresolved"})
            raise
        if self.transition_wait:
            self.report("transition", {"phase": phase, "page": result[1],
                                       "seconds": round(time.monotonic() - started, 2), "status": "observed"})
        return result

    def _expect_next(self, expected=None, *, timeout=8, skip=()):
        self._next_observation = (*self._take(expected, timeout=timeout, skip=skip), time.monotonic())

    def _click(self, image, page, target, *, decision=None):
        self._next_observation = None
        self._check()
        point = self.vision.target(image, page, target)
        self._check()
        self.window.click(point)
        if decision is not None:
            if decision.get("kind") == "turn_action" and self.state is not None:
                self._pending_turn = self.state.turn
            self.report("decision", decision)
        self._wait(self.settle)

    def _click_named(self, image, page, labels, region="name_list", *, decision=None):
        areas = self.vision.pages[page].get("regions", {})
        if region not in areas:
            raise ReadError(f"{page} 缺少 {region} 搜索区域")
        self._check()
        point = self.vision.named_target(image, areas[region], labels)
        self._check()
        self.window.click(point)
        if decision is not None:
            self.report("decision", decision)
        self._wait(self.settle)

    def _configured(self, page, target):
        return target in self.vision.pages.get(page, {}).get("targets", {})

    def _available(self, image, page, target):
        if not self._configured(page, target):
            return False
        try:
            self.vision.target(image, page, target)
            return True
        except ReadError:
            return False

    def _train_page(self):
        return {page for page in ("training", "training_overseas") if page in self.vision.pages}

    def _open_training(self, image, page):
        self._click(image, page, "training")
        training = self._train_page()
        image, page = self._take(training | {"ss"})
        if page == "ss":
            self._click(image, page, "tab_speed")
            return self._take(training, marker="active_speed")
        return image, page

    def _read_stats(self, image, page):
        observed = self._observe_home(image, page)
        if self.state and observed.turn < self.state.turn:
            raise ReadError("回合倒退，请为新育成重新连接")
        if self.state and observed.turn > self.state.turn:
            self._aptitude_checked = self._skills_checked = self._race_open = None
            self._representative_race = False
        self.state = observed
        self.report("state", asdict(observed))
        return observed

    def _match_training(self, image, page, key):
        return self.vision.marker(image, page, "active_" + key)

    def _training_tab(self, image, page, stat):
        if self._match_training(image, page, stat):
            return image, page
        self._click(image, page, "tab_" + stat)
        return self._take(self._train_page(), marker="active_" + stat)

    def _scan_training_pipelined(self, image, page, order):
        """Only OCR immutable, already-verified frames in the worker; input stays serial."""
        candidates = []
        with ThreadPoolExecutor(max_workers=1, thread_name_prefix="larc-training-ocr") as worker:
            reads = []
            for stat in order:
                self._check()
                image, page = self._training_tab(image, page, stat)
                reads.append((stat, worker.submit(self.training_reader, image, page, stat, self.state)))
            for stat, result in reads:
                while not result.done():
                    self._wait(.05)
                self._check()
                try:
                    candidate = result.result()
                except ReadError:
                    # Match and freshly capture the same tab before falling back to inline OCR.
                    image, page = self._training_tab(image, page, stat)
                    image, page = self._take(self._train_page(), marker="active_" + stat)
                    try:
                        candidate = self.vision.training(image, page, stat, self.state)
                    except ReadError as exc:
                        self.report("log", f"跳过无法读取的训练：{exc}")
                        continue
                candidates.append(candidate)
        return image, page, candidates

    def _scan_training_serial(self, image, page, order):
        candidates = []
        for stat in order:
            image, page = self._training_tab(image, page, stat)
            try:
                candidate = self.vision.training(image, page, stat, self.state)
            except ReadError:
                image, page = self._take(self._train_page(), marker="active_" + stat)
                try:
                    candidate = self.vision.training(image, page, stat, self.state)
                except ReadError as exc:
                    self.report("log", f"跳过无法读取的训练：{exc}")
                    continue
            candidates.append(candidate)
        return image, page, candidates

    def _scan_training(self, image, page):
        if self.training_map:
            from .training_feed import read_training
            candidates = read_training(self.training_map, self.window.identity, self.state)
        else:
            # The game may remember a tab. Read that one before switching away.
            active = next((key for key in STATS if self._match_training(image, page, key)), None)
            order = STATS if not active else (active, *(key for key in STATS if key != active))
            scan = self._scan_training_pipelined if self.training_reader else self._scan_training_serial
            image, page, candidates = scan(image, page, order)
        if not self.state.overseas:
            fields = self.vision.fields(image, page, ("ss_members",))
            members = self.vision.number(image, page, "ss_members", fields, 1, 5)
            early_charming = self.vision.marker(image, page, "ss_charming")
            if getattr(self.state, "supporters", None) is not None:
                deadline = next((goal for goal in self.scenario["supporter_goals"]
                                 if goal["turn"] >= self.state.turn), None)
            else:
                deadline = None
            urgent = (deadline and deadline["turn"] - self.state.turn <= 3
                      and self.state.supporters < deadline["amount"])
            minimum = 3 if urgent or early_charming else 5
            if members is not None and members >= minimum and self._available(image, page, "tab_ss"):
                self._click(image, page, "tab_ss")
                image, page = self._take({"ss"})
                candidates.append(self._read_ss(image, page, members))
        return image, page, candidates

    def _read_ss(self, image, page, members):
        fields = self.vision.fields(image, page)
        def n(key, low=0, high=300, default=None):
            return self.vision.number(image, page, key, fields, low, high, default, low < 0)
        observed = n("ss_members", 1, 5)
        if observed is not None and observed != members:
            raise ReadError("群星赛对手数量前后不一致")
        ss_risk = self.vision.marker(image, page, "danger")
        if self.vision.pages[page].get("verify_win_slots"):
            ss_risk = ss_risk or not all(self.vision.marker(image, page, f"win_{slot}")
                                        for slot in range(1, members + 1))
        tier = "SSS" if self.vision.marker(image, page, "sss") else "SS"
        multiplier = 1.30 if tier == "SSS" else 1
        fallback = round(members * 2 * multiplier)
        gains = {key: n("gain_" + key, default=fallback) for key in STATS}
        corrected = []
        for key, observed_gain in gains.items():
            if observed_gain <= 120:
                continue
            x1, y1, x2, y2 = self.vision.pages[page]["fields"]["gain_" + key]
            hits = self.vision.ocr.line(image, (x1, y1, x2 - (x2 - x1) * .18, y2))
            gains[key] = sane_number(hits, 1, 120, fallback)
            corrected.append({"field": key, "read": observed_gain, "used": gains[key]})
        return Action("ss", "ss", "群星赛", gains, 30 if ss_risk else 0, n("energy_delta", -100, 100, 0),
                      aptitude_points=n("aptitude_gain", 0, 100, 10 * members),
                      supporters=n("supporter_gain", 0, 20000, 550 * members),
                      skill_points=n("skill_gain", 0, 300, 3 * members), members=members, tier=tier,
                      meta={"charming": self.vision.marker(image, page, "charming"), "gain_rechecks": corrected})

    def _home_actions(self, image, page, state):
        actions = []
        for key, label, effect in (
            ("rest", "休息", {"energy": 50}),
            ("outing", "外出", {"energy": 18, "mood": 1}),
            ("medical", "治疗", {}),
        ):
            if key == "medical" and not state.ailments:
                continue
            if self._available(image, page, key):
                actions.append(Action(key, key, label, **effect))
        return actions

    def _spend_aptitude(self, image, page):
        if "tile_regions" in self.vision.pages[page]:
            self._spend_aptitude_grid(image, page)
            return
        fields = self.vision.fields(image, page)
        points = self.vision.number(image, page, "aptitude_points", fields, 0, 9999)
        if points is None:
            raise ReadError("适性界面无法读取可用适应点")
        self.state.aptitude_points = points
        purchases = []
        for key, spec in self.scenario["aptitudes"].items():
            if self.vision.marker(image, page, f"locked_{key}"):
                self.state.aptitudes[key] = 0
                continue
            level = self.vision.number(image, page, "level_" + key, fields, 1, 3)
            if level is None:
                continue
            self.state.aptitudes[key] = level
            target = "buy_" + key
            if level < 3 and self._available(image, page, target):
                action = Action(target, "upgrade", spec["name"], meta={"aptitude": key, "level": level+1})
                purchases.append(action)
        ranking = score_actions(self.state, purchases, self.plan, self.scenario, self.max_failure)
        if self._pending_upgrade:
            key, level, old_points = self._pending_upgrade
            if self.state.aptitudes.get(key) != level or points >= old_points:
                raise ReadError("尚未确认海外适性升级完成")
            self.report("verified", {"kind": "aptitude_upgrade", "aptitude": key, "level": level,
                                     "points_before": old_points, "points_after": points})
            self._pending_upgrade = None
        if ranking:
            _, action, reason = ranking[0]
            self._pending_upgrade = (action.meta["aptitude"], action.meta["level"], points)
            self.report("log", f"{reason}：{action.label} → Lv{action.meta['level']}")
            self._click(image, page, action.id)
            return
        self._aptitude_checked = self.state.turn
        self._click(image, page, "back")

    def _spend_aptitude_grid(self, image, page):
        spec = self.vision.pages[page]
        fields = spec["fields"]

        def number(frame, key, low=0, high=9999):
            hits = self.vision.ocr.line(frame, fields[key])
            value = sane_number(hits, low, high)
            if value is None:
                value = sane_number(self.vision.ocr.scan(frame, fields[key]), low, high)
            if value is None and low == 0 and self.vision.text(hits).casefold().replace(" ", "") == "opt":
                value = 0  # OCR reads the Aptitude panel's fixed "0pt" label as "Opt".
            return value

        points = number(image, "aptitude_points")
        if points is None:
            raise ReadError("未读到海外适应性积分")
        self.state.aptitude_points = points
        purchases = []
        for key, levels_box in spec["tile_regions"].items():
            hits = self.vision.ocr.line(image, levels_box)
            raw = self.vision.text(hits)
            if "未获得" in raw:
                self.state.aptitudes[key] = 0
                continue
            level = sane_number(hits, 1, 3)
            if level is None:
                continue
            self.state.aptitudes[key] = level
            data = self.scenario["aptitudes"][key]
            if level < 3 and data.get(f"lv{level + 1}"):
                purchases.append(Action(key, "upgrade", data["name"], meta={
                    "aptitude": key, "level": level + 1, "cost": data[f"lv{level + 1}"]}))
        if self._pending_upgrade:
            key, level, old_points = self._pending_upgrade
            if self.state.aptitudes.get(key) != level or points >= old_points:
                for _ in range(4):
                    self._wait(.4)
                    image, _ = self._take({page})
                    points_after = number(image, "aptitude_points")
                    level_after = sane_number(self.vision.ocr.line(image, spec["tile_regions"][key]), 1, 3)
                    if points_after is not None and points_after < old_points and level_after == level:
                        self.state.aptitudes[key] = level
                        self.state.aptitude_points = points_after
                        points = points_after
                        purchases = [a for a in purchases if a.id != key]
                        break
                else:
                    raise ReadError("尚未确认海外适性升级完成")
            self.report("verified", {"kind": "aptitude_upgrade", "aptitude": key, "level": level,
                                     "points_before": old_points, "points_after": points})
            self._pending_upgrade = None
        representative = self.state.turn in self.scenario.get("representative_turns", ())
        if representative:
            order = ("turf", "longchamp")
            ranking = [(0, action, "解除代表交流赛减益") for key in order for action in purchases
                       if action.id == key and action.meta["level"] == 2 and action.meta["cost"] <= points]
        else:
            ranking = score_actions(self.state, purchases, self.plan, self.scenario, self.max_failure)
        if not ranking:
            # The button can remain hidden during the upgrade animation.
            # Refresh only the screen; send the actual back action once.
            for _ in range(6):
                if self._available(image, page, "back"):
                    break
                self._wait(.45)
                image, _ = self._take({page})
            self._click(image, page, "back")
            self._aptitude_checked = self.state.turn
            return

        _, action, reason = ranking[0]
        left, top, right, bottom = pixel_box(image, spec["tile_regions"][action.id])
        self._check()
        self.window.click(((left + right) // 2, (top + bottom) // 2))
        self._wait(self.settle)
        image, _ = self._take({page})
        title = self.vision.text(self.vision.ocr.line(image, fields["selected_title"]))
        choices = spec["tile_names"].get(action.id, (action.label,))
        if not any(normalized(name) in normalized(title) for name in choices):
            raise ReadError(f"无法核对选中的海外适性（读取到「{title}」）")
        self._click(image, page, "next_level")
        image, _ = self._take({page})
        if number(image, "selected_level", 1, 3) != action.meta["level"] or number(
            image, "selected_cost"
        ) != action.meta["cost"]:
            raise ReadError("海外适性待升级的等级或花费与预期不一致")
        self.report("log", f"{reason} · {action.label} Lv.{action.meta['level']}")
        self._pending_upgrade = action.id, action.meta["level"], points
        self._click(image, page, "confirm")

    def _leave_skills(self, image, page):
        target = "back_final" if self._available(image, page, "back_final") else "back"
        self._click(image, page, target)

    def _read_skills(self, image, page):
        fields = self.vision.fields(image, page)
        points = self.vision.number(image, page, "skill_points", fields, 0, 9999)
        if points is None:
            raise ReadError("技能界面无法读取技能点")
        if not self._settling_skills and not self._skill_purchase and not self._skill_batch:
            raise ReadError("技能默认留到结算前。请返回育成主界面后继续。")
        catalog = {entry["name"]: entry for entry in self.plan.skills
                   if isinstance(entry, dict) and fits_skill(entry, self.race, self.plan.style)}
        self._buy_visible_skills(image, page, points, catalog)

    def _skill_frames(self, image, page, direction):
        region = self.vision.pages[page]["regions"]["list"]
        box = pixel_box(image, region)
        point = ((box[0] + box[2]) // 2, (box[1] + box[3]) // 2)
        stable_region = self.vision.pages[page]["regions"].get("scrollbar", region)
        for _ in range(96):
            yield image
            self._check()
            self.window.scroll(point, direction * 330)
            self._wait(max(self.settle, .85))
            new, _ = self._take({page})
            prior_list = image.crop(pixel_box(image, stable_region))
            current_list = new.crop(pixel_box(new, stable_region))
            if prior_list.size != current_list.size:
                raise ReadError("扫描技能时窗口尺寸发生变化")
            difference = ImageChops.difference(prior_list, current_list)
            if sum(ImageStat.Stat(difference).mean) / (255 * 3) < .003:
                return
            image = new
        raise ReadError("技能列表未能在滚动范围内读完")

    def _skill_balance(self, image, page):
        return self.vision.number(image, page, "skill_points", self.vision.fields(image, page, ("skill_points",)))

    def _buy_visible_skills(self, image, page, points, catalog):
        if self._skill_batch:
            if points != self._skill_batch["remaining"]:
                raise ReadError("购买后技能点与已确认的折后价不一致")
            names = [entry["name"] for entry in self._skill_batch["choices"]]
            self._learned_skills.update(names)
            self.report("verified", {"kind": "skill_bundle", **self._skill_batch})
            self._skill_batch = None
            self._skills_checked = self.state.turn
            self._leave_skills(image, page)
            return
        if self._skill_purchase:  # Recognize checkpoints produced before bundle support.
            name, prior_points = self._skill_purchase
            if points >= prior_points:
                raise ReadError(f"未确认已学习{name}")
            self._learned_skills.add(name)
            self._skill_purchase = None
        if self._skill_draft:
            if points != self._skill_draft["remaining"]:
                raise ReadError("当前技能点与已核实的临时勾选不一致")
            if self._skill_draft["picked"] and not self._available(image, page, "confirm"):
                raise ReadError("未核实技能页仍保留临时勾选")
            self._continue_skill_draft(image, page, catalog)
            return
        if self._available(image, page, "confirm"):
            raise ReadError("技能页已有待提交项目，请先在游戏中核对或重置，再继续结算")
        # Explicit closing targets are a strict allowlist. They also cover inherited
        # uniques not present in the generic planner catalog.
        # An explicit inherited unique can be absent from the catalog. A known
        # skill rejected by the race filter must not re-enter as an unknown one.
        known = {s["name"] for s in self.plan.skills if isinstance(s, dict)}
        targets = {name: catalog.get(name, {"name": name}) for name in self.core_skills
                   if name not in self._learned_skills and (name in catalog or name not in known)}
        extras = {name: catalog[name] for name in self.extra_skills
                  if name in catalog and name not in self.core_skills and name not in self._learned_skills}
        lookup = {**targets, **extras} if self.core_skills else catalog
        if self.core_skills and not lookup:
            self._skills_checked = self.state.turn
            self._leave_skills(image, page)
            return
        for top in self._skill_frames(image, page, 1):
            pass
        candidates = {}
        for current in self._skill_frames(top, page, -1):
            for name, cost, _ in self.vision.visible_skills(current, page, lookup):
                candidates[name] = {**lookup[name], "cost": cost}
            if self.core_skills and candidates.keys() >= lookup.keys():
                break
        if self.core_skills:
            selection, budget = [], points
            selected = set()
            for name in targets:
                offer = candidates.get(name)
                # An ordered allowlist can include a base as an explicit fallback.
                # Only allocate it when the associated upgrade was not kept.
                if (offer is None or offer["cost"] > budget
                        or offer.get("replaces") in selected
                        or any(catalog.get(other, {}).get("replaces") == name
                               for other in selected | self._learned_skills)):
                    continue
                selection.append(offer)
                selected.add(name)
                budget -= offer["cost"]
            blocked = selected | self._learned_skills
            core_entries = [catalog.get(name, {}) for name in blocked]
            if extras:
                optional = (offer for name, offer in candidates.items() if name in extras
                            and offer.get("replaces") not in blocked
                            and not any(core.get("replaces") == name
                                        or core.get("family") and core["family"] == offer.get("family")
                                        for core in core_entries))
                covered = blocked | {entry["replaces"] for entry in core_entries if entry.get("replaces")}
                leftover = max(0, budget - self.extra_reserve) if targets.keys() - covered else budget
                selection.extend(recommend_skills(optional, blocked, leftover, self.state, self.plan, self.race))
        else:
            selection = recommend_skills(candidates.values(), self._learned_skills, points,
                                         self.state, self.plan, self.race)
        self.report("skill_plan", {"race": self.race.description, "style": self.plan.style, "points": points,
                                   "offers": list(candidates.values()), "selected": selection,
                                   **({"unavailable": [name for name in targets if name not in candidates]}
                                      if self.core_skills else {})})
        if not selection:
            self._skills_checked = self.state.turn
            self._leave_skills(current, page)
            return
        self._skill_draft = {"choices": selection, "points_before": points, "remaining": points,
                             "picked": []}
        self._continue_skill_draft(current, page, catalog)

    def _continue_skill_draft(self, current, page, catalog):
        draft = self._skill_draft
        pending = {entry["name"]: entry for entry in draft["choices"] if entry["name"] not in draft["picked"]}
        remaining = draft["remaining"]
        for direction in (1, -1):
            for current in self._skill_frames(current, page, direction):
                for upgrade in draft["picked"]:
                    base = catalog.get(upgrade, {}).get("replaces")
                    if base in pending and self._skill_row_is_acquired(current, page, base):
                        self.report("verified", {"kind": "skill_replaced", "base": base, "upgrade": upgrade})
                        del pending[base]
                        draft["choices"] = [entry for entry in draft["choices"] if entry["name"] != base]
                while pending:
                    offers = self.vision.visible_skills(current, page, pending)
                    if not offers:
                        break
                    name, cost, point = offers[0]
                    if cost != pending[name]["cost"]:
                        raise ReadError(f"{name} 折后价改变，已保留待选项目供核对")
                    verified_point = None
                    for _ in range(3):
                        self._wait(.37)
                        current, _ = self._take({page})
                        confirmed = self.vision.visible_skills(current, page, {name: pending[name]})
                        if len(confirmed) != 1 or confirmed[0][1] != cost:
                            continue
                        new_point = confirmed[0][2]
                        if max(abs(a - b) for a, b in zip(new_point, point)) <= 8:
                            verified_point = new_point
                            break
                        point = new_point
                    if verified_point is None:
                        break  # The next scroll frame may expose the row at a stable position.
                    self._check()
                    self.window.click(verified_point)
                    for _ in range(3):
                        self._wait(max(self.settle, .25))
                        current, _ = self._take({page})
                        balance = self._skill_balance(current, page)
                        if balance == remaining - cost:
                            break
                    else:
                        raise ReadError(f"无法复核勾选{name}后的技能点")
                    self.report("decision", {"kind": "skill_selection", "skill": name,
                                             "cost": cost, "points_after": balance})
                    remaining = balance
                    pending.pop(name)
                    draft["picked"].append(name)
                    draft["remaining"] = remaining
                if not pending:
                    self._skill_batch = {key: draft[key] for key in ("choices", "points_before", "remaining")}
                    self._click(current, page, "confirm")
                    self._skill_draft = None
                    return
        optional_names = set(self.extra_skills) - set(self.core_skills)
        if pending.keys() <= optional_names and draft["picked"]:
            # Drop only unselected optional proposals. The confirmation list and
            # resulting balance still have to match the actual checked rows.
            self.report("log", "未重新定位的追加技能不再回扫：" + "、".join(pending))
            draft["choices"] = [e for e in draft["choices"] if e["name"] not in pending]
            self._skill_batch = {key: draft[key] for key in ("choices", "points_before", "remaining")}
            self._click(current, page, "confirm")
            self._skill_draft = None
            return
        raise ReadError("没有重新定位全部待选技能；保留已勾选项目，请核对：" + "、".join(pending))

    def _skill_row_is_acquired(self, image, page, skill):
        _, top, _, bottom = self.vision.pages[page]["regions"]["list"]
        height = image.height
        matches = [hit for hit in self.vision.ocr.scan(image, (.17, top, .68, bottom))
                   if hit.confidence >= .85 and _skill_text(hit.text) == _skill_text(skill)]
        if len(matches) != 1:
            return False
        title_y = matches[0].point[1] / height
        row_top, row_bottom = title_y + .032, min(bottom, title_y + .059)
        if row_bottom <= row_top:
            return False
        return any(hit.confidence >= .85 and normalized(hit.text) == "已获得"
                   for hit in self.vision.ocr.scan(image, (.75, row_top, .867, row_bottom)))

    def _check_skill_bundle(self, image, page):
        wanted = {entry["name"]: {_skill_text(x) for x in (entry["name"], *entry.get("aliases", ()))}
                  for entry in self._skill_batch["choices"]}
        spec = self.vision.pages[page]
        region = spec.get("regions", {}).get("skill_names", (.215, .095, .82, .80))
        bounds = pixel_box(image, region)
        for direction in (1, -1):
            for _ in range(40):
                hits = {_skill_text(h.text) for h in self.vision.ocr.scan(image, region) if h.confidence >= .75}
                wanted = {name: keys for name, keys in wanted.items() if not keys.intersection(hits)}
                if not wanted:
                    return image
                self._check()
                self.window.scroll((round(.65 * image.width), round(.56 * image.height)), direction * 300)
                self._wait(max(self.settle, .7))
                updated, _ = self._take({page})
                difference = ImageChops.difference(image.crop(bounds), updated.crop(bounds))
                image = updated
                if sum(ImageStat.Stat(difference).mean) / (255 * 3) < .002:
                    break
        raise ReadError("技能确认框尚未核对：" + "、".join(wanted))

    def preview(self):
        image, page = self._take(HOME_PAGES)
        state = self._read_stats(image, page)
        actions = self._home_actions(image, page, state)
        mandatory = next_race(state.turn, self.scenario)
        if mandatory and mandatory["turn"] == state.turn:
            actions.append(Action("race_open", "race", mandatory["name"], must=True))
        else:
            image, page = self._open_training(image, page)
            image, page, training = self._scan_training(image, page)
            actions.extend(training)
            self._click(image, page, "back")
            image, page = self._take(HOME_PAGES)
        self.report("rank", score_actions(
            state, actions, self.plan, self.scenario, self.max_failure))
        self.report("frame", image)

    def _home(self, image, page):
        state = self._read_stats(image, page)
        if self._pending_turn is not None:
            if state.turn <= self._pending_turn:
                raise ReadError("执行后回合未推进，请检查是否有确认弹窗或动作未生效")
            self._pending_turn = None
        # A checkpoint may observe the next home frame after an animation timeout.
        if self._race_open and self._race_open.get("turn", state.turn) < state.turn:
            self._race_open = None
            self._race_selected = self._representative_race = False
        mandatory = next_race(state.turn, self.scenario)
        mandatory = mandatory if mandatory and mandatory["turn"] == state.turn else None
        apt_window = bool(mandatory and mandatory.get("required")) or state.overseas
        if (apt_window and state.aptitude_points >= 50 and self._aptitude_checked != state.turn
                and self._available(image, page, "aptitude_open")):
            self._click(image, page, "aptitude_open")
            self._take({"aptitude"})
            return
        if mandatory:
            if self._race_open is not None:
                raise ReadError("同一回合的目标赛事仍未完成")
            self.report("log", "剧本目标赛事：" + mandatory["name"])
            self._race_open = mandatory
            self._race_selected = False
            self._click(image, page, "race_open")
            return
        qualification = next((race for race in self.scenario.get("qualification_races", ())
                              if race["turn"] == state.turn), None)
        if qualification and (state.fans_needed or 0) > 0:
            if self._race_open is not None:
                raise ReadError("同一回合的补粉丝赛事仍未完成")
            self._race_open, self._race_selected = qualification, False
            self.report("log", f"为下个剧本目标补足粉丝：{qualification['name']}（还差 {state.fans_needed}）")
            self._click(image, page, "race_open")
            return
        actions = self._home_actions(image, page, state)
        if state.ailments and any(a.kind == "medical" for a in actions):
            self._click(image, page, "medical", decision={"kind": "turn_action", "action": {"id": "medical", "label": "治疗"}})
            return
        image, page = self._open_training(image, page)
        image, page, training = self._scan_training(image, page)
        ranking = score_actions(state, (*training, *actions), self.plan, self.scenario, self.max_failure)
        self.report("candidates", {"actions": [asdict(a) for a in (*training, *actions)],
            "ranking": [{"score": score, "action": a.id, "reason": why} for score, a, why in ranking]})
        if not ranking:
            raise ReadError("没有满足风险限制且识别完整的行动")
        self.report("rank", ranking)
        self.report("frame", image)
        _, action, reason = ranking[0]
        self.report("log", f"{state.date} · {action.label} · {reason}")
        decision = {"kind": "turn_action", "action": asdict(action), "reason": reason}
        if action.kind in {"rest", "outing", "medical"}:
            self._click(image, page, "back")
            image, page = self._take(HOME_PAGES)
            turn = self._read_stats(image, page).turn
            if turn != state.turn:
                raise ReadError("浏览训练期间回合发生变化")
            self._click(image, page, action.id, decision=decision)
        elif action.kind == "ss":
            image, page = self._take({"ss"})
            self._click(image, page, "commit", decision=decision)
            # SS has a longer result sequence than a normal training animation.
            self._flow_timeout = 32
        else:
            if page == "ss":
                if self._configured(page, "tab_" + action.id):
                    self._click(image, page, "tab_" + action.id)
                    image, page = self._take(self._train_page(), marker="active_" + action.id)
                else:
                    self._click(image, page, "back")
                    image, page = self._take(self._train_page())
            if not self._match_training(image, page, action.id):
                self._click(image, page, "tab_" + action.id)
            image, page = self._take(self._train_page(), marker="active_" + action.id)
            for _ in range(3):
                try:
                    again = self.vision.training(image, page, action.id, state)
                    if again.failure == action.failure and again.gains == action.gains:
                        break
                except ReadError:
                    pass
                self._wait(.20)
                image, page = self._take(self._train_page(), marker="active_" + action.id)
            else:
                raise ReadError("执行前复读发现训练收益或失败率变化")
            self._click(image, page, "commit_" + action.id, decision=decision)

    def _evolve_skills(self, image, page):
        approved = self.plan.evolutions
        if not self.state or self.state.turn != 67 or not self._settling_skills or not approved:
            raise ReadError("当前方案没有可自动确认的技能进化规则")
        learned = {normalized(name) for name in self._learned_skills}
        rows = read_evolution_rows(image, self.vision, page)
        pairs = evolution_pairs(rows)
        if any(base not in learned or name != normalized(approved.get(base, "")) for base, name in pairs):
            raise ReadError("有进化候选不在本局已学技能和方案规则中，未提交进化")
        if page == EVOLUTION_SELECT:
            for i in range(len(rows)):
                if not rows[i].selected:
                    self._check()
                    self.window.click(rows[i].radio)
                    # The radio's animation can outlast a single capture. Re-read only;
                    # never click again if the button still looks unselected.
                    for _ in range(4):
                        self._wait(max(self.settle, .35))
                        image, _ = self._take({page}, timeout=8)
                        try:
                            rows = read_evolution_rows(image, self.vision, page)
                        except ReadError:
                            continue
                        if evolution_pairs(rows) != pairs:
                            raise ReadError("进化选项在选择后发生变化，未提交进化")
                        if all(r.selected for r in rows[:i + 1]):
                            break
                    else:
                        raise ReadError("未核实技能进化的选中状态，未提交进化")
            if not all(row.selected for row in rows):
                raise ReadError("有进化选项未选中，未提交进化")
            point = enabled_evolution_submit(image, self.vision)
            self._evolution_pending = [list(pair) for pair in pairs]
            self._check()
            self.window.click(point)
            self._expect_next({EVOLUTION_CONFIRM}, timeout=12)
            return
        if self._evolution_pending != [list(pair) for pair in pairs]:
            raise ReadError("进化确认页与程序已核实的选择不一致，未提交进化")
        self._click(image, page, "next", decision={"kind": "skill_evolution",
                    "choices": [row.name for row in rows], "verified_pairs": self._evolution_pending})
        self._evolution_pending = None
        # Confirmation can linger during the animation. Do not process it a second time.
        self._expect_next(timeout=32, skip=(EVOLUTION_CONFIRM,))

    def matches_race_details(self, image, race):
        """The tall race-details modal shares a template with representative entry."""
        hits = self.vision.ocr.scan(image, (.25, .15, .75, .28))
        aliases = {normalized(name) for name in race.get("aliases", ())}
        names = [normalized(hit.text) for hit in hits if hit.confidence >= .85]
        return len(names) == 1 and names[0] in aliases

    def _simple_page(self, image, page):
        if page in {"flow_skill_evolutions", "flow_skill_evolutions_confirm"}:
            self._evolve_skills(image, page)
            return
        if (page in {"flow_race_rank", "flow_race_rank_2", "flow_race_rank_other", "flow_race_summary"}
                and not (self._race_open or self._representative_race)):
            raise ReadError("名次弹窗没有对应的局内赛事，未点击")
        if page in {"flow_final_arc_intro", "flow_final_arc_intro_gold"} and not (
                self.state and self.state.turn == 67 and self._race_open
                and self._race_open.get("turn") == 67 and self._race_open.get("name") == "凯旋门奖"):
            raise ReadError("未核实最终凯旋门奖的比赛状态，未点击开场页")
        if page == "flow_end_review":
            fields = self.vision.fields(image, page)
            points = self.vision.number(image, page, "skill_points", fields)
            if points is None:
                raise ReadError("结束确认页未可靠读取技能点")
            if self.state and self._skills_checked != self.state.turn and points > 0:
                self._settling_skills = True
                self._click(image, page, "skills")
                self._expect_next({"skills"}, timeout=12)
                return
            if self.review_skills:
                raise ReadError("已在养成结束前暂停，请核对实际已学技能")
        if page == "flow_skill_confirm":
            if self._skill_batch:
                image = self._check_skill_bundle(image, page)
            elif self._skill_purchase:
                name = self.vision.text(self.vision.fields(image, page, ("name",)).get("name", ()))
                if _skill_text(name) != _skill_text(self._skill_purchase[0]):
                    raise ReadError("技能确认名称与计划不一致：" + name)
            else:
                raise ReadError("技能确认框没有对应的购买计划")
        if page == "flow_represent_home" and self.state and self._aptitude_checked != self.state.turn:
            self._click(image, page, "aptitude_open")
            self._take({"aptitude"})
            return
        transitions = self.vision.layout.get("flow", {}).get(page)
        if not transitions:
            raise ReadError(f"{page} 需要该界面的处理规则")
        active = [rule for rule in transitions
                  if all(self.vision.marker(image, page, k) for k in rule.get("if", ()))
                  and self._available(image, page, rule["target"])]
        if len(active) != 1:
            raise ReadError(f"{page} 未找到唯一匹配规则，已在当前界面暂停")
        rule = dict(active[0])
        if page == "flow_apt_confirm":
            if not self._pending_upgrade:
                raise ReadError("适性确认框没有对应的升级计划")
            key, level, _ = self._pending_upgrade
            if level == 2 and key == "dream":
                rule["after"] = ["aptitude", "flow_apt_reward"]
            else:
                rule["after"] = ["flow_apt_reward"] if level == 2 else ["aptitude"]
        self.report("log", rule.get("label", page))
        if rule.get("before_click"):
            self._wait(rule["before_click"])
            image, page = self._take({page})
        if (page == "flow_represent_confirm" and self._race_selected and self._race_open
                and not self._representative_race and not self.matches_race_details(image, self._race_open)):
            raise ReadError("赛事详情中的名称与已选赛事不符，未点击参赛")
        decision = None
        if page == "flow_skill_confirm":
            decision = ({"kind": "skill_bundle_submit", **self._skill_batch} if self._skill_batch else
                        {"kind": "skill_purchase", "skill": self._skill_purchase[0],
                         "points_before": self._skill_purchase[1]})
        elif page == "flow_apt_confirm":
            key, level, points = self._pending_upgrade
            decision = {"kind": "aptitude_upgrade", "aptitude": key, "level": level, "points_before": points}
        elif page in {"flow_race_confirm", "flow_race_lineup", "flow_represent_confirm"}:
            if page == "flow_represent_confirm" and (not self._race_open or self._representative_race):
                self._representative_race = True
            race = ("凯旋门代表交流赛" if self._representative_race
                    else self._race_open["name"] if self._race_open else None)
            decision = {"kind": "race_flow", "page": page, "action": rule.get("label", rule["target"]), "race": race}
        elif page == "flow_represent_home":
            self._representative_race = True
        elif page == "flow_end_confirm":
            fields = self.vision.fields(image, page)
            points = self.vision.number(image, page, "unused_skill_points", fields)
            if points is None:
                raise ReadError("结束弹窗未可靠读取剩余技能点")
            decision = {"kind": "finish_career", "unused_skill_points": points}
        if decision is None:
            self._click(image, page, rule["target"])
        else:
            self._click(image, page, rule["target"], decision=decision)
        self._wait(rule.get("after_click", 0))
        self._flow_timeout = rule.get("timeout", 3)
        if self.transition_wait and page in ONE_SHOT_FLOWS:
            expected = set(rule["after"]) if "after" in rule else None
            observed = self._await_transition(expected, timeout=self._flow_timeout, skip=(page,), phase=page)
            self._next_observation = (*observed, time.monotonic())
        elif "after" in rule:
            self._expect_next(set(rule["after"]), timeout=self._flow_timeout)
        elif rule.get("repeat"):
            self._reject_unchanged(image, page, "界面尚未推进", timeout=self._flow_timeout)
        elif self.vision.identify(self.window.capture()) == page:
            raise ReadError(f"{page} 未确认界面变化，请配置后续页面或人工确认")

    def _event_from_catalog(self, image, page, title, rule):
        """Use sourced outcomes only when the visible choices are exactly the same set."""
        region = self.vision.pages[page].get("regions", {}).get("options")
        if not self.state or not region:
            raise ReadError(f"待处理事件：{title}（缺少用于核对选项和效果的画面）")
        hits = sorted((h for h in self.vision.ocr.scan(image, region) if h.confidence >= .75),
                      key=lambda h: h.point[1])
        outcomes = {normalized(label): (label, effect) for label, effect in rule["outcomes"].items()}
        visible = [normalized(hit.text) for hit in hits]
        if len(visible) != len(outcomes) or set(visible) != set(outcomes):
            raise ReadError(f"待处理事件：{title}（实际选项与已备资料不一致）")
        effects = [outcomes[label][1] for label in visible]
        choice = select_event_effect(effects, self.state, self.plan, self.scenario, self.race)
        self._click_named(image, page, (outcomes[visible[choice - 1]][0],), "options",
                         decision={"kind": "event", "title": title, "chosen_option": choice,
                                   "visible_options": [hit.text for hit in hits],
                                   "option_effects": effects, "source": rule["source"]})
        self._reject_unchanged(image, page, "事件选项尚未生效")
        self._flow_timeout = 16 if self._race_open else 8

    def _match_event_rows(self, image, page, labels):
        """Re-read each calibrated button as a single line when OCR splits a label."""
        page_spec = self.vision.pages[page]
        targets = page_spec["targets"]
        left, _, right, _ = page_spec["regions"]["options"]
        rows = [(self.vision.target(image, page, key), key, spec["box"])
                for key, spec in targets.items() if key.startswith("choice_")]
        rows.sort(key=lambda row: row[0][1])
        if len(rows) != len(labels) or any(a[0][1] >= b[0][1] for a, b in zip(rows, rows[1:])):
            raise ReadError("无法核对事件按钮的数量或顺序")
        for (_, _, box), label in zip(rows, labels):
            # A button's anchor covers only the stable middle; its label can extend past it.
            hits = self.vision.ocr.line(image, (left, box[1], right, box[3]))
            if len(hits) != 1 or hits[0].confidence < .75 or normalized(hits[0].text) != normalized(label):
                raise ReadError(f"无法在已标定的事件按钮核对 {label}")
        return [key for _, key, _ in rows]

    def _event(self, image, page):
        rules = self.vision.layout.get("events", [])
        fields = self.vision.fields(image, page, ("title",))
        title = self.vision.text(fields.get("title", ()))
        active = [r for r in rules
                  if title and normalized(title) in {normalized(t) for t in r.get("titles", [r.get("title")]) if t}
                  and r.get("race", self.race.id) == self.race.id
                  and r.get("distance", self.race.distance) == self.race.distance
                  and r.get("style", self.plan.style) == self.plan.style
                  and (not r.get("skill") or any(isinstance(skill, dict) and skill.get("name") == r["skill"]
                                                  for skill in self.plan.skills))]
        if len(active) == 1 and "outcomes" in active[0]:
            self._event_from_catalog(image, page, title, active[0])
            return
        if len(active) == 1 and active[0].get("options") and "target" not in active[0] and self.state:
            region = self.vision.pages[page].get("regions", {}).get("options")
            if region and self._available(image, page, "effects"):
                try:
                    self.vision.named_target(image, region, active[0]["options"])
                except ReadError:
                    # Character-specific wording can differ inside the same generic event.
                    active = []
        if not active and self.state and self._available(image, page, "effects"):
            self._click(image, page, "effects")
            details, effect_page = self._take({"inspect_event_effects", "flow_event_effects_tall"})
            regions = self.vision.pages[effect_page]["regions"]
            expected = sum(key.startswith("choice_") for key in self.vision.pages[page]["targets"])
            fault = None
            try:
                if expected not in {2, 3}:
                    raise ReadError("无法核对事件选项数量")

                def thumb_rows(frame):
                    if not (bar := regions.get("scrollbar")):
                        return [], 0
                    thumb = frame.crop(pixel_box(frame, bar)).convert("RGB")
                    rows = [y for y in range(thumb.height) if sum(
                        b-r > 9 and 55 < r < 190 and b-g > 9
                        for r,g,b in thumb.crop((0,y,thumb.width,y+1)).getdata()) >= 3]
                    return rows, thumb.height

                rows, height = thumb_rows(details)
                clipped = len(rows) > 15 and rows[-1] - rows[0] < .92 * height
                sections = event_sections(details, regions["effects"], self.vision.ocr)
                if clipped:
                    # Store an option only when the next heading bounds its end, or when
                    # the scrollbar confirms the end of the list. Match frames by heading.
                    if rows[0] >= 12:
                        raise ReadError("未确认选项效果列表位于顶部")
                    option_area = self.vision.pages[page]["regions"]["options"]
                    hits = self.vision.ocr.scan(image, option_area)
                    visible = [normalized(hit.text) for hit in sorted(hits, key=lambda hit: hit.point[1])
                               if hit.confidence >= .75]
                    if len(visible) != expected or len(set(visible)) != expected:
                        raise ReadError("无法核对滚动效果列表对应的选项")
                    bounded = {}
                    # Keep adjacent headings on-screen together when possible: a larger
                    # swipe can crop away the middle option before its end is observed.
                    for _ in range(20):
                        at_end = bool(rows and rows[-1] >= height - 12)
                        for label, effect in sections if at_end else sections[:-1]:
                            key = normalized(label)
                            if key in visible and effect.strip():
                                if key in bounded and effect_signature(bounded[key][1]) != effect_signature(effect):
                                    raise ReadError("滚动前后读取的选项效果不一致")
                                bounded[key] = label, effect
                        if at_end:
                            break
                        x1, y1, x2, y2 = pixel_box(details, regions["effects"])
                        self._check()
                        self.window.scroll(((x1+x2)//2, (y1+y2)//2), -90)
                        self._wait(max(self.settle, .45))
                        details, effect_page = self._take({effect_page})
                        rows, height = thumb_rows(details)
                        sections = event_sections(details, regions["effects"], self.vision.ocr)
                    else:
                        raise ReadError("未确认选项效果列表的结尾")
                    sections = [bounded[key] for key in visible if key in bounded]
                sections = validate_event_sections(sections, expected)
                effects = [effect for _, effect in sections]
                choice = select_event_effect(effects, self.state, self.plan, self.scenario, self.race)
            except ReadError as exc:
                fault = exc
                self.report("evidence", ("event-effects", details))
            self._click(details, effect_page, "next" if effect_page == "flow_event_effects_tall" else "close")
            image, page = self._take({page})
            if fault:
                raise ReadError(f"待处理事件：{title}（{fault}）") from fault
            current = self.vision.text(self.vision.fields(image, page, ("title",)).get("title", ()))
            if not title or normalized(current) != normalized(title):
                raise ReadError("关闭效果详情后，事件标题发生变化")
            # Verify that each effect heading still maps to a unique button, in displayed order.
            region = self.vision.pages[page]["regions"]["options"]
            labels = [label for label, _ in sections]
            fallback_rows = None
            try:
                points = [self.vision.named_target(image, region, (label,)) for label in labels]
            except ReadError:
                fallback_rows = self._match_event_rows(image, page, labels)
            else:
                if any(before[1] >= after[1] for before, after in zip(points, points[1:])):
                    raise ReadError("选项效果与按钮顺序不一致")
            self.report("log", f"事件 {title} · 选择 {choice}：{effects[choice - 1]}")
            decision = {"kind": "event", "title": title, "chosen_option": choice,
                        "option_effects": effects, "visible_options": labels}
            if fallback_rows:
                self._click(image, page, fallback_rows[choice - 1], decision=decision)
            else:
                self._click_named(image, page, (labels[choice - 1],), "options", decision=decision)
            self._reject_unchanged(image, page, "事件选项尚未生效")
            return
        if len(active) != 1:
            raise ReadError("待处理事件：" + (title or "标题未识别"))
        rule = active[0]
        region = self.vision.pages[page].get("regions", {}).get("options")
        visible = [h.text for h in self.vision.ocr.scan(image, region) if h.confidence >= .75] if region else None
        decision = {"kind": "event", "title": title, "rule": rule, "visible_options": visible}
        if "target" in rule:
            self.report("log", f"事件 {title} · {rule.get('label', rule['target'])}")
            self._click(image, page, rule["target"], decision=decision)
        else:
            labels = rule.get("options", [])
            self.report("log", f"事件 {title} · {' / '.join(labels)}")
            self._click_named(image, page, labels, "options", decision=decision)
        self._reject_unchanged(image, page, "事件选项尚未生效")
        self._flow_timeout = 16 if self._race_open else 8

    def _select_maiden(self, image, page):
        """If debut was lost, recover eligibility before attempting a fan race."""
        planned = self._race_open
        if (not self.state or not self.state.fans_needed
                or not any(row['name'] == planned.get('name') and row['turn'] == self.state.turn
                           for row in self.scenario.get('qualification_races', ()))):
            raise ReadError("当前没有补赛计划")
        requirement = self.vision.text(self.vision.ocr.scan(image, (.44, .08, .86, .105)))
        if "零胜战第1名" not in normalized(requirement):
            raise ReadError("当前选错补赛且未核实需要赢得零胜战")
        candidates = (.36, .549, .92, .798)
        for _ in range(5):
            labels = [h for h in self.vision.ocr.scan(image, candidates) if h.confidence >= .85
                      and "草地2000米中距离" in normalized(h.text)]
            if len(labels) == 1:
                self._check()
                self.window.click(labels[0].point)
                self._wait(self.settle)
                self._race_open = {"turn": self.state.turn, "name": "经典级零胜战",
                                   "aliases": ["经典级零胜战"]}
                return
            if labels:
                raise ReadError("有多场名称相同的草地2000米零胜战")
            self._check()
            self.window.scroll((419 * image.width // 649, 844 * image.height // 1153), -245)
            self._wait(max(self.settle, .45))
            image, page = self._take({page})
        raise ReadError("未找到草地2000米零胜战；未提交参赛")

    def _race(self, image, page):
        if self._race_open is None:
            raise ReadError("当前比赛未与本轮剧本目标关联")
        if self._race_selected and "selected_name" not in self.vision.pages[page].get("fields", {}):
            raise ReadError("目标赛事已选择，等待已标定的确认界面")
        if not self._race_selected:
            try:
                self._click_named(image, page, self._race_open["aliases"])
            except ReadError as exc:
                if not str(exc).startswith("无法唯一匹配"):
                    raise
                self._select_maiden(image, page)
            self._race_selected = True
        refreshed, actual = self._take()
        if actual == page:
            if "selected_name" in self.vision.pages[page].get("fields", {}):
                title = self.vision.text(self.vision.fields(refreshed, page, ("selected_name",)).get("selected_name", ()))
                observed = normalized(title)
                expected = {normalized(n) for n in self._race_open["aliases"]}
                # On these verified banners the wide crop can also read track signage.
                if (observed not in expected and (self._race_open.get("turn") == 12
                        or self._race_open.get("name") in {"经典级零胜战", "弥生奖"})
                        and (debut := self.vision.pages[page]["fields"].get("debut_selected_name"))):
                    narrower = self.vision.text(self.vision.ocr.scan(refreshed, debut))
                    if normalized(narrower) in expected:
                        observed = normalized(narrower)
                elif self._race_open.get("turn") == 34 and observed == "金国德比":
                    observed = "全国德比"
                if observed not in expected:
                    raise ReadError("当前选中赛事名称与计划不一致：" + title)
            elif not self.vision.marker(refreshed, page, "selected_race"):
                raise ReadError("无法核实比赛列表中已选中目标赛事")
            self._click(refreshed, page, "enter", decision={"kind": "race_entry", "race": self._race_open["name"]})
            if self.transition_wait:
                observed = self._await_transition(timeout=15, skip=(page,), phase="race_entry")
                self._next_observation = (*observed, time.monotonic())
            else:
                self._expect_next(skip=(page,), timeout=15)

    def _reject_unchanged(self, image, page, message, timeout=2):
        until = time.monotonic() + timeout
        while True:
            self._check()
            current = self.window.capture()
            try:
                still = self.vision.identify(current) == page
            except ReadError:
                return
            if not still or current.size != image.size:
                return
            delta = ImageChops.difference(image, current)
            if sum(ImageStat.Stat(delta).mean) / (255 * 3) >= .006:
                return
            if time.monotonic() >= until:
                raise ReadError(message)
            self._wait(.15)

    def run(self, continuous=True):
        transitions = 0
        turn_steps = 0
        budget_turn = None
        old_stamp = None
        repeats = 0
        first_turn = None
        while True:
            self._check()
            queued, self._next_observation = self._next_observation, None
            if queued and self._pending_turn is None and time.monotonic() - queued[2] < .75:
                image, page, _ = queued
            elif self._pending_turn is None:
                image, page = self._take(timeout=self._flow_timeout)
            else:
                # The on-device training animation can outlast the ordinary navigation timeout.
                if self.transition_wait:
                    image, page = self._await_transition(timeout=max(32, self._flow_timeout),
                                                         skip=("training", "training_overseas", "ss"),
                                                         after_turn=self._pending_turn, phase="turn_action")
                else:
                    image, page = self._take(timeout=max(32, self._flow_timeout), skip=("training", "training_overseas", "ss"),
                                             after_turn=self._pending_turn)
            self._flow_timeout = 3
            if not continuous and transitions == 0 and page not in HOME_PAGES:
                raise ReadError("单回合执行请从育成主界面启动")
            self.report("frame", image)
            stamp = (page, image.resize((24, 36)).tobytes())
            repeats = repeats + 1 if stamp == old_stamp else 0
            old_stamp = stamp
            if page in HOME_PAGES:
                seen_turn = self._observe_home(image, page).turn
                if budget_turn is None or seen_turn > budget_turn:
                    budget_turn, turn_steps = seen_turn, 0
            if repeats >= 2:
                raise ReadError("连续画面未推进，未继续操作")
            if turn_steps >= 96:
                raise ReadError("同一回合页面操作达到上限，未继续操作")
            if page in {"flow_race_lineup", "flow_race_standings", "flow_race_rank_2", "flow_race_rank_other", "flow_end_review", "flow_end_confirm", "flow_skill_success", "done"}:
                self.report("evidence", (page, image))
            if page == "done":
                self.report("finish", {"page": page, "fields": {key: self.vision.text(hits)
                    for key, hits in self.vision.fields(image, page).items()}})
                self.report("log", "已识别育成结束界面")
                return
            if page in HOME_PAGES:
                if not continuous:
                    now = self._observe_home(image, page)
                    if first_turn is None:
                        first_turn = now.turn
                    elif now.turn > first_turn:
                        self._read_stats(image, page)
                        self.report("log", f"单回合完成，已进入 {now.date}")
                        return
                self._home(image, page)
            elif page in self._train_page() | {"ss"} and continuous and self.state and self._pending_turn is None:
                self._click(image, page, "back")
                self._take(HOME_PAGES, timeout=8)
            elif page == "aptitude" and self.state:
                self._spend_aptitude(image, page)
            elif page == "skills" and self.state:
                self._read_skills(image, page)
            elif page == "event" or page.startswith("event_"):
                self._event(image, page)
            elif page == "race":
                self._race(image, page)
            elif page.startswith("setup_"):
                raise ReadError("请在游戏里手动完成角色、协助卡和继承，再进入育成主界面。")
            else:
                self._simple_page(image, page)
            transitions += 1
            turn_steps += 1
