from __future__ import annotations

import base64
import io
import re
import unicodedata
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from .data import STATS, STAT_LABELS, normalized, read_json
from .planner import Action, DEFAULT_TRAIN_COST, State


class ReadError(RuntimeError):
    """The displayed UI cannot be safely interpreted."""


HOME_PAGES = {"home", "home_race", "home_overseas"}


@dataclass(frozen=True)
class Hit:
    text: str
    confidence: float
    point: tuple[int, int]


def pixel_box(image, box):
    if (len(box) != 4 or not all(0 <= k <= 1 for k in box)
            or box[0] >= box[2] or box[1] >= box[3]):
        raise ReadError(f"无效的标定区域 {box}")
    return tuple(round(f * span) for f, span in zip(box, (*image.size, *image.size)))


def crop(image, box):
    return image.crop(pixel_box(image, box))


def template_for(image, box):
    output = io.BytesIO()
    crop(image, box).convert("RGB").save(output, format="PNG", optimize=True)
    return {"box": box, "png": base64.b64encode(output.getvalue()).decode("ascii")}


@lru_cache(maxsize=256)
def _decode_template(png):
    from PIL import Image
    with Image.open(io.BytesIO(base64.b64decode(png, validate=True))) as source:
        return source.convert("RGB")


def image_from_template(spec):
    return _decode_template(spec["png"])


def template_matches(image, template, tolerance=0.10):
    from PIL import ImageChops, ImageStat
    reference = image_from_template(template)
    actual = crop(image, template["box"])
    if not actual.width or not actual.height:
        return False
    actual = actual.convert("RGB").resize(reference.size)
    diff = ImageChops.difference(actual, reference)
    return sum(ImageStat.Stat(diff).mean) / (255 * 3) <= tolerance


def locate_icon(image, region, template, threshold=0.94):
    import cv2
    import numpy as np
    reference = image_from_template(template)
    expected_w, expected_h = crop(image, template["box"]).size
    reference = np.asarray(reference.resize((expected_w, expected_h)))
    x, y, right, bottom = pixel_box(image, region)
    area = np.asarray(image.crop((x, y, right, bottom)).convert("RGB"))
    h, w = reference.shape[:2]
    if min(w, h) < 8 or w > area.shape[1] or h > area.shape[0] or reference.std() < 8:
        return None
    scores = cv2.matchTemplate(area, reference, cv2.TM_SQDIFF_NORMED)
    value, _, peak, _ = cv2.minMaxLoc(scores)
    if 1 - value < threshold:
        return None
    xx, yy = peak
    scores[max(0, yy-h//2):yy+h//2+1, max(0, xx-w//2):xx+w//2+1] = 1
    if scores.min() < 1 - threshold:
        return None
    return x + xx + w // 2, y + yy + h // 2


class OCR:
    def __init__(self):
        self._engine = None
        self._cache = {}
        self._line_cache = {}

    def _recognizer(self):
        if self._engine is None:
            from rapidocr_onnxruntime import RapidOCR
            # Orientation classification can rotate upright short gains such as +7.
            self._engine = RapidOCR(intra_op_num_threads=2, inter_op_num_threads=1, use_cls=False)
        return self._engine

    def _scan(self, view, scale=1):
        import numpy as np
        from hashlib import blake2b

        key = (view.size, blake2b(view.tobytes(), digest_size=16).digest())
        if key in self._cache:
            return self._cache[key]
        if scale != 1:
            view = view.resize((view.width * scale, view.height * scale))
        image = np.asarray(view.convert("RGB"))[:, :, ::-1].copy()
        if min(view.size) < 12:
            return ()
        results, _ = self._recognizer()(image)
        hits = tuple(Hit(text, float(confidence), (
            round(sum(p[0] for p in quad) / (4 * scale)),
            round(sum(p[1] for p in quad) / (4 * scale)),
        )) for quad, text, confidence in (results or ()))
        if len(self._cache) >= 96:
            self._cache.pop(next(iter(self._cache)))
        self._cache[key] = hits
        return hits

    def scan(self, image, box=(0, 0, 1, 1)):
        left, top, right, bottom = pixel_box(image, box)
        view = image.crop((left, top, right, bottom))
        scale = 2 if min(view.size) < 75 else 1
        return [Hit(h.text, h.confidence, (left + h.point[0], top + h.point[1]))
                for h in self._scan(view, scale)]

    def line(self, image, box):
        from hashlib import blake2b

        import numpy as np

        left, top, right, bottom = pixel_box(image, box)
        if min(right - left, bottom - top) < 4:
            return []
        view = image.crop((left, top, right, bottom)).convert("RGB")
        # Confirmations still use a fresh screen. Reuse only OCR of identical pixels,
        # keeping the reported position tied to this frame's crop, not to the cache.
        key = (view.size, blake2b(view.tobytes(), digest_size=16).digest())
        if key not in self._line_cache:
            data = np.asarray(view)[:, :, ::-1].copy()
            hits, _ = self._recognizer()(data, use_det=False)
            if len(self._line_cache) >= 192:
                self._line_cache.pop(next(iter(self._line_cache)))
            self._line_cache[key] = tuple((text, float(score)) for text, score in hits or ())
        point = ((left + right) // 2, (top + bottom) // 2)
        return [Hit(text, score, point) for text, score in self._line_cache[key]]

    def fields(self, image, boxes):
        from PIL import Image
        fields = []
        for key, spec in boxes.items():
            if isinstance(spec, dict) and spec.get("mode") == "bar":
                continue
            box = spec["box"] if isinstance(spec, dict) else spec
            view = crop(image, box).convert("RGB")
            if min(view.size) < 4:
                continue
            scale = min(4, max(1, round(60 / view.height)))
            fields.append((key, view.resize((view.width * scale, view.height * scale))))
        if not fields:
            return {}
        rows = []
        width = 820
        x = y = 12
        height = 0
        sheet = Image.new("RGB", (width, max(100, sum(v.height + 18 for _, v in fields) + 24)),
                          (247, 246, 242))
        for key, view in fields:
            if view.width > width - 24:
                view.thumbnail((width - 24, view.height))
            if x + view.width + 12 > width:
                y += height + 20
                x, height = 12, 0
            sheet.paste(view, (x, y))
            # Extra padding lets the detector read rows close to the crops' edges.
            rows.append((key, (x-4, y-4, x+view.width+4, y+view.height+4)))
            x += view.width + 26
            height = max(height, view.height)
        hits = self._scan(sheet.crop((0, 0, width, y + height + 12)))
        return {key: [h for h in hits if left <= h.point[0] <= right and top <= h.point[1] <= bottom]
                for key, (left, top, right, bottom) in rows}


def sane_number(hits, minimum=0, maximum=99999, default=None, signed=False):
    numbers = []
    for hit in hits:
        text = unicodedata.normalize("NFKC", hit.text).replace(",", "").replace("−", "-")
        chunks = re.findall(r"[-+]?\d+" if signed else r"\d+", text)
        if hit.confidence >= 0.65 and len(chunks) == 1:
            number = int(chunks[0])
            if minimum <= number <= maximum:
                numbers.append(number)
    return numbers[0] if len(numbers) == 1 else default


def parse_turn(text, goal_counter=None):
    text = unicodedata.normalize("NFKC", text).replace(" ", "")
    date = re.search(r"(1[0-2]|0?[1-9])月(前半?|后半?|上半?|下半?)", text)
    if not date:
        if "出道前" in text and type(goal_counter) is int and 0 <= goal_counter <= 11:
            return 12 - goal_counter
        return None
    years = (("第一年", "第1年", "1年目", "新秀", "新手", "少年", "初级"),
             ("第二年", "第2年", "2年目", "经典", "经典级", "クラシック"),
             ("第三年", "第3年", "3年目", "资深", "高级", "成年", "シニア"))
    matches = [i for i, terms in enumerate(years) if any(term in text for term in terms)]
    if len(matches) != 1:
        return None
    turn = matches[0] * 24 + (int(date[1]) - 1) * 2 + (2 if date[2][0] in "后下" else 1)
    return turn if turn <= 67 else None


def parse_energy(hits):
    observed = []
    for hit in hits:
        text = unicodedata.normalize("NFKC", hit.text).strip()
        ratio = re.fullmatch(r"(\d{1,3})\s*/\s*(\d{2,3})", text)
        if ratio and hit.confidence >= .65:
            amount, maximum = map(int, ratio.groups())
            if 100 <= maximum <= 180 and 0 <= amount <= maximum:
                observed.append(round(100 * amount / maximum))
    return observed[0] if len(observed) == 1 else sane_number(hits, 0, 100)


def visible_stat(hits):
    # On the attribute panel the current number can share a box with /cap.
    numeric = [h for h in hits if h.confidence >= .65 and re.search(r"\d", h.text)]
    for hit in numeric:
        text = unicodedata.normalize("NFKC", hit.text)
        total = re.fullmatch(r"(?:[UDCBASEFG+]{1,3})?\s*(\d{1,4})\s*/\s*\d{3,4}", text)
        if total and 0 < int(total[1]) <= 2400:
            return int(total[1])
    return sane_number([h for h in numeric if not h.text.strip().startswith("/")], 1, 2400)


def bar_value(image, spec):
    import numpy as np
    view = crop(image, spec["box"]).convert("RGB")
    if view.width < 25 or not view.height:
        return None

    def center_band(source):
        top = source.height // 3
        bottom = max(top + 1, source.height * 2 // 3)
        return np.median(np.asarray(source, dtype=np.float32)[top:bottom], axis=0)

    band = center_band(view)
    if spec.get("gradient"):
        # The rainbow changes hue as the bar width changes with maximum energy.
        mask = np.ptp(band, axis=1) >= 45
        empty = (np.ptp(band, axis=1) <= 25) & (band.mean(axis=1) >= 65) & (band.mean(axis=1) <= 180)
        if np.count_nonzero(~mask & ~empty) > view.width * .10:
            return None
    elif "reference" in spec:
        fill = center_band(image_from_template(spec["reference"]).resize(view.size))
        mask = np.linalg.norm(band - fill, axis=1) <= 45
        # The empty part of the game's rainbow bar is a solid neutral gray.
        empty = (np.ptp(band, axis=1) <= 25) & (band.mean(axis=1) >= 65) & (band.mean(axis=1) <= 180)
        if np.count_nonzero(~mask & ~empty) > view.width * .10:
            return None
    else:
        fill = np.asarray(spec["fill"], dtype=np.float32)
        empty = np.asarray(spec["empty"], dtype=np.float32)
        if np.linalg.norm(fill - empty) < 30:
            return None
        filled = np.linalg.norm(band - fill, axis=1)
        blank = np.linalg.norm(band - empty, axis=1)
        if np.median(np.minimum(filled, blank)) > 55:
            return None
        mask = filled < blank

    n = len(mask)
    # Shifting the boundary past a filled column removes one mismatch.
    errors = np.count_nonzero(mask) + np.r_[0, np.cumsum(np.where(mask, -1, 1))]
    best = int(errors.argmin())
    misfits = errors[best]
    if misfits > n * .13:
        return None
    return round(best / n * 100)


class Vision:
    def __init__(self, layout, ocr=None):
        self.layout = layout
        self.ocr = ocr or OCR()
        self.pages = layout.get("pages", {})

    @classmethod
    def from_file(cls, path):
        return cls(read_json(Path(path)))

    def identify(self, image):
        candidates = []
        # Lower-priority pages cannot change the winning page or break a same-priority tie.
        # Evaluate them only if no higher-priority anchor set has matched.
        priority = None
        for name, spec in sorted(self.pages.items(), key=lambda item: -int(item[1].get("priority", 0))):
            level = int(spec.get("priority", 0))
            if candidates and level != priority:
                break
            anchors = spec.get("anchors", ())
            if not anchors or not all(template_matches(image, a, spec.get("tolerance", .09)) for a in anchors):
                continue
            if not all(self._matches_text_anchor(image, a) for a in spec.get("text_anchors", ())):
                continue
            priority = level
            candidates.append(name)
        if not candidates:
            raise ReadError("未识别界面，或布局尚未标定")
        if len(candidates) > 1:
            raise ReadError("多个页面模板同时匹配：" + "、".join(candidates))
        return candidates[0]

    def _matches_text_anchor(self, image, spec):
        scan = self.ocr.line if spec.get("mode") == "line" else self.ocr.scan
        terms = {normalized(label) for label in spec["labels"]}
        hits = [hit for hit in scan(image, spec["box"]) if hit.confidence >= spec.get("confidence", .85)]
        return len(hits) == 1 and normalized(hits[0].text) in terms

    def fields(self, image, page, only=None):
        boxes = self.pages[page].get("fields", {})
        if only is not None:
            boxes = {key: spec for key, spec in boxes.items() if key in only}
        return self.ocr.fields(image, boxes)

    @staticmethod
    def text(hits):
        return " ".join(h.text for h in hits if h.confidence >= .65)

    def number(self, image, page, key, hits, low=0, high=99999, default=None, signed=False):
        spec = self.pages[page].get("fields", {}).get(key)
        if isinstance(spec, dict) and spec.get("mode") == "bar":
            return bar_value(image, spec)
        return sane_number(hits.get(key, ()), low, high, default, signed)

    def marker(self, image, page, key):
        spec = self.pages[page].get("markers", {}).get(key)
        return bool(spec and template_matches(image, spec, spec.get("tolerance", .09)))

    def target(self, image, page, key):
        spec = self.pages[page].get("targets", {}).get(key)
        if not spec:
            raise ReadError(f"{page} 缺少点击目标 {key}")
        if spec.get("mode") == "line":
            if not spec.get("labels") or not self._matches_text_anchor(image, spec):
                raise ReadError(f"{page} 的 {key} 未显示预期按钮文字")
        elif "reference" in spec or "references" in spec:
            references = spec["references"] if "references" in spec else (spec["reference"],)
            if not any(template_matches(image, ref, spec.get("tolerance", .12)) for ref in references):
                if "labels" in spec:
                    return self.named_target(image, spec.get("label_box", spec["box"]), spec["labels"],
                                             contains=spec.get("contains", False))
                raise ReadError(f"{page} 的 {key} 未显示预期按钮外观")
        elif "labels" in spec:
            return self.named_target(image, spec["box"], spec["labels"], contains=spec.get("contains", False))
        else:
            raise ReadError(f"{page} 的 {key} 没有按钮校验模板")
        left, top, right, bottom = pixel_box(image, spec["box"])
        return (left + right) // 2, (top + bottom) // 2

    def named_target(self, image, box, labels, contains=False):
        terms = {normalized(name) for name in labels if normalized(name)}
        hits = []
        for hit in self.ocr.scan(image, box):
            key = normalized(hit.text)
            matched = key in terms or (contains and any(term in key for term in terms if len(term) >= 2))
            if hit.confidence >= .75 and matched:
                hits.append(hit.point)
        if len(hits) != 1:
            raise ReadError("无法唯一匹配 " + " / ".join(labels))
        return hits[0]

    def visible_skills(self, image, page, names):
        """Find unobscured skill rows with enabled purchase buttons."""
        import cv2
        import numpy as np

        spec = self.pages[page]["skill_scan"]
        left, top, right, bottom = pixel_box(image, spec["buttons"])
        target = spec["plus"]
        reference = image_from_template(target).resize(crop(image, target["box"]).size)
        w, h = reference.size
        if right - left < w or bottom - top < h:
            return []
        scores = cv2.matchTemplate(np.asarray(image.crop((left, top, right, bottom)).convert("RGB")),
                                   np.asarray(reference), cv2.TM_SQDIFF_NORMED)
        rows = []
        fallback = None
        lookup = [(name, tuple(_skill_text(alias) for alias in (name, *names[name].get("aliases", ()))))
                   if isinstance(names, dict) else (name, (_skill_text(name),)) for name in names]
        while True:
            error, _, (x, y), _ = cv2.minMaxLoc(scores)
            if error > .07:
                break
            scores[max(0, y - h):y + h + 1, :] = 1
            center = top + y + h // 2
            relative_y = center / image.height
            title_x1, title_dy1, title_x2, title_dy2 = spec["title"]
            cost_x1, cost_dy1, cost_x2, cost_dy2 = spec["cost"]
            if relative_y + title_dy1 < spec["buttons"][1] or relative_y + cost_dy2 > spec["buttons"][3]:
                continue
            text = self.ocr.line(image, (title_x1, relative_y + title_dy1, title_x2, relative_y + title_dy2))
            matches = [name for name, aliases in lookup if any(_skill_text(h.text) in aliases
                                                               and h.confidence >= .73 for h in text)]
            if len(matches) != 1:
                if fallback is None:
                    fallback = self.ocr.scan(image, (.08, spec["buttons"][1], .87, spec["buttons"][3]))
                titles = [hit for hit in fallback if hit.confidence >= .76 and hit.point[0] < image.width * .67
                          and (title_dy1 - .003) * image.height <= hit.point[1] - center <= (title_dy2 + .004) * image.height]
                matches = [name for name, aliases in lookup if any(_skill_text(h.text) in aliases for h in titles)]
            if len(matches) != 1:
                continue
            cost = sane_number(self.ocr.line(
                image, (cost_x1, relative_y + cost_dy1, cost_x2, relative_y + cost_dy2)), 1, 1000)
            if cost is None:
                if fallback is None:
                    fallback = self.ocr.scan(image, (.08, spec["buttons"][1], .87, spec["buttons"][3]))
                titles = [hit for hit in fallback if hit.confidence >= .76 and hit.point[0] < image.width * .67
                          and (title_dy1 - .003) * image.height <= hit.point[1] - center <= (title_dy2 + .004) * image.height]
                rescanned = [name for name, aliases in lookup if any(_skill_text(h.text) in aliases for h in titles)]
                if rescanned != matches:
                    continue
                costs = [hit for hit in fallback if hit.confidence >= .76 and .74 < hit.point[0]/image.width < .87
                         and abs(hit.point[1] - center) <= .014 * image.height]
                cost = sane_number(costs, 1, 1000)
            if len(matches) == 1 and cost is not None:
                rows.append((matches[0], cost, (left + x + w // 2, center)))
        return rows

    def home(self, image, page, existing=None):
        all_fields = self.fields(image, page)
        n = lambda name, low=0, high=99999: self.number(image, page, name, all_fields, low, high)
        date = self.text(all_fields.get("date", ()))
        counter = n("goal_counter", 0, 11)
        if page == "home_race" and "出道前" in date:
            counter = 0
        turn = parse_turn(date, counter)
        stats = {k: visible_stat(all_fields.get(k, ())) for k in STATS}
        for key, value in stats.items():
            prior = existing.stats[key] if existing else None
            plausible = lambda v: v is not None and (prior is None or prior - 150 <= v <= prior + 450)
            if not plausible(value):
                box = self.pages[page].get("fields", {}).get(key)
                value = visible_stat(self.ocr.line(image, box)) if isinstance(box, (list, tuple)) else None
                stats[key] = value if plausible(value) else None
        energy = n("energy", 0, 100)
        if energy is None:
            energy = parse_energy(all_fields.get("energy", ()))
        missing = [k for k, v in {"date":turn, "energy":energy, **stats}.items() if v is None]
        if missing:
            raise ReadError("未可靠读取 " + "、".join(missing) + (f"（日期 OCR：{date}）" if date else ""))
        mood_text = self.text(all_fields.get("mood", ()))
        mood = next((m for label, m in (("绝佳",4), ("极佳",4), ("好调",3), ("良好",3), ("上佳",3), ("普通",2),
                                          ("不佳",1), ("欠佳",1), ("低迷",0), ("糟糕",0), ("低落",0)) if label in mood_text), 2)
        supporters = n("supporters")
        if supporters is None and self.marker(image, page, "larc"):
            box = self.pages[page].get("fields", {}).get("supporters")
            if box:
                supporters = sane_number(self.ocr.scan(image, box))
        fan_requirement = self.text(all_fields.get("fan_requirement", ()))
        fans_needed = n("fans_needed") if "剩" in fan_requirement else None
        if "剩" in fan_requirement and fans_needed is None:
            raise ReadError("未可靠读取目标赛事剩余粉丝数")
        aptitude_points = n("aptitude_points")
        if page == "home_overseas" and aptitude_points is None:
            raise ReadError("未可靠读取海外适应点")
        return State(turn, stats, energy, mood, aptitude_points or 0,
                     supporters, n("ss_wins"), n("skill_points"),
                     self.marker(image, page, "ailment"),
                     (existing.aptitudes.copy() if existing else {}),
                     fans_needed=fans_needed)

    def training(self, image, page, stat, state):
        if not self.marker(image, page, "active_" + stat):
            raise ReadError(f"无法确认当前为{STAT_LABELS[stat]}训练")
        boxes = self.pages[page].get("fields", {})
        failure_key = "failure_" + stat
        if failure_key not in boxes:
            failure_key = "failure"
        signed_gains = self.pages[page].get("signed_gain_fields")
        only = {key for key in boxes if not key.startswith("failure") or key == failure_key}
        if signed_gains:
            only = {key for key in only if not key.startswith("gain_") and key != "skill_gain"}
        fields = self.fields(image, page, only)
        n = lambda key, low=0, high=9999, default=None, signed=False: self.number(
            image, page, key, fields, low, high, default, signed)
        failure = n(failure_key, 0, 100)
        if failure is None:
            raise ReadError(f"{STAT_LABELS[stat]}训练失败率无法读取")
        # A nonempty but unreadable cell is not a missing gain. Require the
        # principal gain and at least one known positive number.
        gains = {}
        for key in STATS:
            field = "gain_" + key
            if field not in self.pages[page].get("fields", {}):
                raise ReadError(f"{page} 缺少 {field}")
            hits = fields.get(field, ())
            value = self._gain_line(image, boxes[field]) if signed_gains else n(field, 0, 300)
            if hits and value is None:
                raise ReadError(f"{STAT_LABELS[stat]}训练的 {field} 读数不可靠")
            gains[key] = value or 0
        if gains[stat] < 1:
            raise ReadError(f"{STAT_LABELS[stat]}主属性收益无法读取")
        corrected = []
        if signed_gains:
            for key, observed in gains.items():
                if key == stat:
                    cap = 110 if state.turn <= 36 else 195
                else:
                    cap = max(26 if state.turn <= 36 else 45, int(.9 * gains[stat]) + 10)
                if observed <= cap:
                    continue
                x1, y1, x2, y2 = boxes["gain_" + key]
                reread = self._gain_line(image, (x1, y1, x2 - (x2 - x1) * .18, y2))
                if reread == observed and key != stat:
                    continue
                if key == stat and (reread is None or reread > cap):
                    raise ReadError(f"{STAT_LABELS[stat]}训练主属性收益异常：{observed}")
                gains[key] = reread if reread is not None and reread <= cap else 0
                corrected.append({"field": key, "read": observed, "used": gains[key]})
        energy = n("energy_delta", -100, 100, signed=True)
        bond = n("bond", 0, 8)
        if bond is None:
            bond = sum(self.marker(image, page, f"bond_{i}") for i in range(1, 7))
        gauge = n("gauge", 0, 45)
        if gauge is None:
            gauge = sum(self.marker(image, page, f"gauge_{i}") for i in range(1, 7))
        skill_gain = (self._gain_line(image, boxes["skill_gain"]) if signed_gains and "skill_gain" in boxes
                      else n("skill_gain", 0, 300, 0))
        return Action(stat, "train", STAT_LABELS[stat] + "训练", gains, failure, DEFAULT_TRAIN_COST[stat] if energy is None else energy,
                      bond, gauge, n("aptitude_gain", 0, 250, 0),
                      skill_points=skill_gain or 0,
                      meta={"energy_source": "OCR" if energy is not None else "估计", "gain_rechecks": corrected})

    def _gain_line(self, image, box):
        values = []
        for hit in self.ocr.line(image, box):
            text = unicodedata.normalize("NFKC", hit.text)
            match = re.search(r"\+(\d{1,3})(?!\d)", text)
            if hit.confidence >= .66 and match and 0 < int(match[1]) <= 300:
                values.append(int(match[1]))
        return values[0] if len(values) == 1 else None


def _skill_text(text):
    # OCR often drops the basic circle. Keep ◎ distinct so an unplanned upgrade is not purchased.
    text = unicodedata.normalize("NFKC", text)
    return normalized(text) + ("◎" if "◎" in text else "")
