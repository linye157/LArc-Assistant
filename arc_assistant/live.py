"""Run a bounded in-career validation from a terminal."""
from __future__ import annotations

import argparse
import time
from pathlib import Path

from .android import AndroidWindow
from .jita_run import check_ownership, handoff_path, supervise
from .data import DATA, ROOT, STYLE, Race, race_matches, read_json, search_wiki
from .presentation import verify_fast_presentation
from .profiles import load_profile
from .recipes import load_recipe
from .runner import Runner
from .session import Session
from .vision import HOME_PAGES, ReadError, Vision
from .windows import LDWindow, activate_dpi_awareness, windows


def main():
    parser = argparse.ArgumentParser(description="雷电局内养成验证 · 只连接手动建立的养成局")
    parser.add_argument("--race", help="目标赛事；不指定方案时默认中山大奖赛")
    parser.add_argument("--profile", type=Path, help="使用已核实的本地方案 JSON")
    parser.add_argument("--recipe", type=Path, help="从开局配方绑定方案和六卡校验")
    parser.add_argument("--supervise", action="store_true", help="已提交行动和已标定赛后页面延长只读等待，不自动重试")
    scan = parser.add_mutually_exclusive_group()
    scan.add_argument("--fast-scan", action="store_true", help="流水线读取五张训练页；仍复读所选收益与风险")
    scan.add_argument("--training-map", help="从本机共享内存读取五项训练候选，需另有兼容的数据提供端")
    scan.add_argument("--jita", action="store_true", help="已核实的凯旋门局交给姬塔 v26.3 单局训练，结算前接回购技")
    parser.add_argument("--jita-clocks", type=int, choices=(0, 5), default=0, help="姬塔可用的现有闹钟上限，默认不用")
    parser.add_argument("--fast-presentation", action="store_true", help="在已核对的养成主页确认演出双箭头，不跳过决策校验")
    parser.add_argument("--check-profile", type=Path, help="离线校验方案和触发前置，不连接雷电")
    parser.add_argument("--quiet", action="store_true", help="仅打印回合、暂停原因和结算；详细数据仍写 JSON")
    parser.add_argument("--screenshots", action="store_true", help="调试时保留证据截图，默认不写图片")
    parser.add_argument("--race-json", type=Path, help="完整自定义赛事 JSON")
    parser.add_argument("--style", choices=STYLE)
    parser.add_argument("--backend", choices=("adb", "window"), default="adb")
    parser.add_argument("--adb")
    parser.add_argument("--adb-capture", choices=("png", "raw"), default="png", help="可选原始像素抓帧；不支持则退回 PNG")
    parser.add_argument("--serial")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--inspect", action="store_true", help="只核对编成、数值与目标")
    modes.add_argument("--preview", action="store_true", help="只浏览候选，不提交回合")
    parser.add_argument("--until-turn", type=int, default=68, help="到达此回合后停止，不提交该回合")
    parser.add_argument("--seconds", type=int)
    parser.add_argument("--review-skills", action="store_true", help="购技后、提交育成结束前停下核对实际已学技能")
    parser.add_argument("--core-skill", action="append", default=[], metavar="名称",
                        help="局末只扫描和购买明确指定的核心技，按指定顺序保留预算（可重复）")
    parser.add_argument("--extra-skill", action="append", default=[], metavar="名称",
                        help="同次扫描中查找经核准的追加技能，只花核心以外的预算（可重复）")
    parser.add_argument("--extra-reserve", type=int, default=450, metavar="SP",
                        help="有核心技未确认时为补查保留的技能点，默认 450")
    parser.add_argument("--resume", action="store_true", help="核对并恢复该目录中上次暂停的养成")
    parser.add_argument("--refresh-profile", action="store_true", help="续跑时更新同一方案的技能和事件资料；须保持赛事、跑法与五维目标")
    parser.add_argument("--output", type=Path, default=ROOT / "verification" / "next-live")
    args = parser.parse_args()
    if args.seconds is None:
        args.seconds = 3600 if args.jita else 300
    if args.jita_clocks and not args.jita:
        parser.error("--jita-clocks 需要 --jita")
    if args.jita:
        if (args.backend != "adb" or args.inspect or args.preview or args.check_profile
                or args.until_turn != 68 or not (args.profile or args.recipe) or not args.core_skill):
            parser.error("--jita 需要 ADB、方案或配方及 --core-skill，仅可接手已开局的完整单局")
        args.review_skills = True
        args.supervise = True
    if args.seconds <= 0 or not 1 <= args.until_turn <= 68:
        parser.error("时限须为正数，停止回合须在 1–68")
    if not 0 <= args.extra_reserve <= 5000:
        parser.error("--extra-reserve 须在 0–5000")
    try:
        if args.backend != "adb" and args.adb_capture != "png":
            parser.error("--adb-capture 仅适用于 ADB 后端")
        if args.training_map is not None and (not args.training_map.strip() or args.backend != "adb"):
            parser.error("--training-map 需要有效的共享内存名称和 ADB 后端")
        if args.check_profile:
            check = load_profile(args.check_profile)
            print(f"已校验 {check.identity} · {check.character} · {check.race.description} · {STYLE[check.style]}")
            print(f"五维目标：{check.targets}；技能 {len(check.skills)}；事件 {len(check.events)}")
            return 0
        if args.refresh_profile and not (args.resume and (args.profile or args.recipe)):
            parser.error("--refresh-profile 必须与 --resume 和 --profile 一起使用")
        if args.profile and args.recipe:
            parser.error("--profile 与 --recipe 只能选择一个")
        if (args.profile or args.recipe) and (args.race or args.race_json or args.style):
            parser.error("方案已包含赛事和跑法，不能同时传 --race、--race-json 或 --style")
        recipe = load_recipe(args.recipe) if args.recipe else None
        profile = recipe.profile if recipe else load_profile(args.profile) if args.profile else None
        if args.core_skill and (not profile or not args.review_skills):
            parser.error("--core-skill 需要指定方案与 --review-skills")
        if args.extra_skill and not args.core_skill:
            parser.error("--extra-skill 必须与 --core-skill 同用")
        checkpoint = args.output / "current.json"
        check_ownership(checkpoint)
        if args.resume and not checkpoint.is_file():
            parser.error("找不到本局断点；续跑不会创建新记录")
        if not (args.resume or args.inspect or args.preview) and checkpoint.exists():
            parser.error("运行目录已有断点；请续跑或使用新的运行目录")
        query = args.race or "中山大奖赛"
        style = profile.style if profile else args.style or "late"
        matches = ([profile.race] if profile else [Race(**read_json(args.race_json))] if args.race_json
                   else race_matches(query) or search_wiki(query))
        if len(matches) != 1:
            parser.error("赛事需唯一；可用 --race-json 指定准确条件")
        activate_dpi_awareness()
        scenario = read_json(DATA / "larc.json")
        vision = Vision.from_file(DATA / "layout.json")
        if args.backend == "adb":
            window = AndroidWindow(args.adb, args.serial, size=tuple(vision.layout.get("reference_size", (649, 1153))),
                                   capture_format=args.adb_capture)
        else:
            found = windows("雷电")
            if len(found) != 1:
                parser.error("窗口模式需要且仅能有一个可见雷电窗口")
            window = LDWindow(found[0][0], vision.layout.get("viewport", "auto"))
            window.identity = f"window:{found[0][0]}"
    except (ReadError, ValueError, OSError, TypeError, KeyError) as exc:
        parser.error(str(exc))

    deadline = time.monotonic() + args.seconds
    status = "paused"
    limit_reached = False

    printed_turn = None

    def report(tag, value):
        nonlocal printed_turn
        session.record(tag, value)
        if not args.quiet and tag in {"log", "state", "session", "skill_plan", "finish"}:
            print(f"{tag}: {value}", flush=True)
        elif args.quiet and tag == "state" and value["turn"] != printed_turn:
            printed_turn = value["turn"]
            print(f"第 {printed_turn} 回合", flush=True)
        elif args.quiet and tag == "finish":
            print(f"已结算：{value}", flush=True)
        elif args.preview and tag == "rank":
            print("已读取候选：" + "、".join(f"{a.label} {score:.1f}" for score,a,_ in value), flush=True)

    class ValidationRunner(Runner):
        def _home(self, image, page):
            nonlocal limit_reached
            if self._observe_home(image, page).turn >= args.until_turn:
                self._read_stats(image, page)
                limit_reached = True
                raise ReadError("已到达指定停止回合")
            super()._home(image, page)

    runner = ValidationRunner(window, vision, scenario, None, matches[0], lambda: time.monotonic() >= deadline,
                              report, max_failure=8, settle=getattr(window, "settle", .48),
                              review_skills=args.review_skills, transition_wait=150 if args.supervise else 0,
                              training_reader=Vision(vision.layout).training if args.fast_scan else None,
                              training_map=args.training_map,
                              core_skills=args.core_skill, extra_skills=args.extra_skill,
                              extra_reserve=args.extra_reserve)
    session = Session(runner, style, checkpoint, profile=profile, screenshots=args.screenshots, recipe=recipe)
    try:
        window.bring_to_front()
        page = session.prepare(resume=args.resume, track=not (args.inspect or args.preview),
                               refresh_profile=args.refresh_profile)
        if args.fast_presentation and not (args.inspect or args.preview) and page in HOME_PAGES:
            verify_fast_presentation(runner, runner._take(HOME_PAGES))
        if args.preview:
            runner.preview()
        elif not args.inspect:
            if args.jita:
                supervise(session, args.jita_clocks, page)
            runner.run()
            status = "completed"
        return 0
    except ReadError as exc:
        if args.quiet:
            print(str(exc), flush=True)
        report("log", str(exc))
        report("status", {"status": "limit_reached" if limit_reached else "paused", "reason": str(exc)})
        return 0 if limit_reached else 2
    finally:
        lock = handoff_path(checkpoint)
        if lock.exists() and read_json(lock)["status"] == "submitted":
            print("姬塔可能仍在运行。请在模拟器中确认脚本已停止，此时不要启动另一套操作。", flush=True)
        elif session.directory is not None and session.track:
            session.save(status)
            print(f"记录：{session.directory / 'career-decisions.json'}", flush=True)


if __name__ == "__main__":
    raise SystemExit(main())
