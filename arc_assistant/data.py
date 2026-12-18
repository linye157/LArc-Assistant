from __future__ import annotations

import gzip
import json
import re
import tempfile
import unicodedata
from dataclasses import dataclass
from functools import lru_cache
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
STATS = ("speed", "stamina", "power", "guts", "wisdom")
STYLE = {"front": "领跑", "pace": "跟前", "late": "居中", "end": "后追"}
STAT_LABELS = dict(zip(STATS, ("速度", "耐力", "力量", "毅力", "智力")))
TYPE_LABELS = {**STAT_LABELS, "friend": "友人", "group": "团队"}
DISTANCES = {"short": "短距离", "mile": "英里", "middle": "中距离", "long": "长距离"}
SURFACES = {"turf": "草地", "dirt": "泥地"}
WIKI = "https://wiki.biligame.com/umamusume/"


def normalized(value):
    return "".join(c for c in unicodedata.normalize("NFKC", str(value)).casefold()
                   if c.isalnum())


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def write_json(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=path.parent,
                                     delete=False) as buffer:
        tmp = Path(buffer.name)
        json.dump(data, buffer, ensure_ascii=False, indent=2)
        buffer.write("\n")
    try:
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


RACE_OPTIONS = {
    "turn": ("顺", "顺·内", "顺·外", "逆", "逆·内", "逆·外", "直线"),
    "season": ("春", "夏", "秋", "冬"),
    "weather": ("晴", "阴", "雨", "雪"),
    "ground": ("良", "稍重", "重", "不良"),
}
_RACE_ALIASES = {
    "turn": {"右": "顺", "顺时针": "顺", "左": "逆", "逆时针": "逆", "直": "直线",
             "右内": "顺·内", "顺内": "顺·内", "右外": "顺·外", "顺外": "顺·外",
             "左内": "逆·内", "逆内": "逆·内", "左外": "逆·外", "逆外": "逆·外"},
    "season": {f"{v}{suffix}": v for v in ("春", "夏", "秋", "冬") for suffix in ("季", "天")},
    "weather": {"晴天": "晴", "阴天": "阴", "多云": "阴", "雨天": "雨", "雪天": "雪"},
    "ground": {"良场地": "良", "良好": "良", "良好场地": "良", "稍重场地": "稍重", "重场地": "重",
               "不良场地": "不良", "路况不佳": "不良", "场地不良": "不良"},
}


def race_condition(key, raw):
    text = unicodedata.normalize("NFKC", str(raw or "")).strip()
    if not text or text in {"未指定", "任意", "未知", "—"}:
        return ""
    return _RACE_ALIASES[key].get(normalized(text), text)


def distance_for(meters):
    if meters <= 1400:
        return "short"
    if meters <= 1800:
        return "mile"
    return "middle" if meters <= 2400 else "long"


@dataclass(frozen=True)
class Race:
    id: str
    name: str
    course: str
    meters: int
    surface: str
    turn: str = ""
    season: str = ""
    weather: str = ""
    ground: str = ""
    source: str = ""
    aliases: tuple = ()
    stamina_adjustment: int = 0

    def __post_init__(self):
        if not 800 <= self.meters <= 4500 or self.surface not in SURFACES or not self.course.strip() or not self.name.strip():
            raise ValueError("赛场、赛道距离或场地无效")
        course = self.course.strip()
        if course.endswith(("赛场", "赛道")):
            course = course[:-2]
        object.__setattr__(self, "course", course)
        object.__setattr__(self, "aliases", tuple(self.aliases))
        for key in RACE_OPTIONS:
            object.__setattr__(self, key, race_condition(key, getattr(self, key)))

    @property
    def distance(self):
        return distance_for(self.meters)

    @property
    def description(self):
        return " · ".join(filter(None, (
            self.course, f"{SURFACES[self.surface]} {self.meters}m",
            DISTANCES[self.distance], self.turn, self.season, self.weather, self.ground,
        )))


def load_races():
    return [Race(**row) for row in read_json(DATA / "races.json")]


def race_matches(query, races=None):
    rows = load_races() if races is None else races
    key = normalized(query)
    if not key:
        return []
    exact, partial = [], []
    for race in rows:
        keys = [normalized(n) for n in (race.id, race.name, *race.aliases)]
        if key in keys:
            exact.append(race)
        elif any(key in n for n in keys):
            partial.append(race)
    return exact or partial


class WikiTables(HTMLParser):
    def __init__(self):
        super().__init__()
        self.rows = []
        self.row = None
        self.cell = None
        self.nested = 0

    def handle_starttag(self, tag, attrs):
        if tag == "table" and self.row is not None:
            self.nested += 1
        if self.nested:
            return
        if tag == "tr":
            self.row = []
        if tag in {"th", "td"} and self.row is not None:
            self.cell = []
            self.span = dict(attrs).get("rowspan", "1")
        if tag == "br" and self.cell is not None:
            self.cell.append(" ")

    def handle_endtag(self, tag):
        if self.nested:
            if tag == "table":
                self.nested -= 1
            return
        if tag in {"th", "td"} and self.row is not None and self.cell is not None:
            span = int(self.span) if self.span.isdecimal() else 1
            self.row.append(("".join(self.cell).strip(), max(1, span)))
            self.cell = None
        if tag == "tr" and self.row is not None:
            self.rows.append(self.row)
            self.row = None

    def handle_data(self, value):
        if self.cell is not None and not self.nested:
            self.cell.append(value)

    def expanded(self):
        active = {}
        for row in self.rows:
            current = {i: value for i, (value, _) in active.items()}
            active = {i: (v, left - 1) for i, (v, left) in active.items() if left > 1}
            pos = 0
            for value, span in row:
                while pos in current:
                    pos += 1
                current[pos] = value
                if span > 1:
                    active[pos] = (value, span - 1)
                pos += 1
            if current:
                yield [current.get(i, "") for i in range(max(current) + 1)]


def parse_wiki_races(html, query, source):
    tables = WikiTables()
    tables.feed(html)
    key = normalized(query)
    if not key:
        return []
    results = {}
    for row in tables.expanded():
        for i, value in enumerate(row):
            surface_name = normalized(value)
            if surface_name not in {"草地", "草", "泥地", "泥"} or i < 2 or i + 1 >= len(row):
                continue
            meters = re.fullmatch(r"(\d{3,4})(?:\s*[mM米])?", row[i + 1])
            if not meters or not 800 <= int(meters[1]) <= 4500:
                continue
            candidates = [cell for cell in row[:i - 1] if key in normalized(cell)
                          and 1 <= len(cell) <= 42]
            if not candidates:
                continue
            name = next((s for s in candidates if normalized(s) == key), candidates[0])
            course = row[i - 1]
            if not re.fullmatch(r"[\u4e00-\u9fff]{2,8}", course):
                continue
            turn = "".join(s for s in row[i + 2:i + 5] if s in {"顺", "逆", "直", "内", "外"})
            surface = "turf" if surface_name.startswith("草") else "dirt"
            race = Race(f"wiki-{normalized(name)}-{int(meters[1])}-{course}", name, course,
                        int(meters[1]), surface, turn, source=source)
            results[race.id] = race
    return race_matches(query, list(results.values()))


WIKI_TRACKS = dict(zip(
    ("10001", "10002", "10003", "10004", "10005", "10006", "10007", "10008",
     "10009", "10010", "10101", "10103", "10104", "10105", "10201"),
    ("札幌", "函馆", "新潟", "松浪", "中山", "东京", "中京", "京都",
     "阪神", "小仓", "大井", "川崎", "船桥", "盛冈", "隆尚"),
))


def module_rows(raw, table):
    block = re.search(r"^p\." + re.escape(table) + r"\s*=\s*\{(.*?)^\}", raw, re.M | re.S)
    if not block:
        return []
    return [dict(re.findall(r'(\w+)="([^"\n]*)"', row))
            for row in re.findall(r"^\{(.*?)\},?\s*$", block[1], re.M)]


def parse_wiki_module(raw, query):
    courses = {row["id"]: row for row in module_rows(raw, "race_course_set") if "id" in row}
    ids = {row["id"]: row.get("course_set") for row in module_rows(raw, "race") if "id" in row}
    results = {}
    for name in module_rows(raw, "text_data_29"):
        text = name.get("text", "")
        if not query or normalized(query) not in normalized(text):
            continue
        index = name.get("index", "")
        if not index.isdecimal():
            continue
        track_id = ids.get(index[:-2])
        course = courses.get(track_id, {})
        meters = course.get("distance", "")
        place = WIKI_TRACKS.get(course.get("race_track_id"))
        surface = {"1": "turf", "2": "dirt"}.get(course.get("ground"))
        if not place or not surface or not meters.isdecimal() or not 800 <= int(meters) <= 4500:
            continue
        direction = {"1": "顺", "2": "逆", "4": "直"}.get(course.get("turn"), "")
        lane = {"2": "内", "3": "外", "4": "外→内"}.get(course.get("inout"), "")
        route = "·".join(filter(None, (direction, lane)))
        key = normalized(text), track_id
        results[key] = Race(f"wiki-{index[:-2]}", text, place, int(meters), surface, route,
                            source=WIKI + quote("模块:简中比赛数据库内容"))
    return race_matches(query, list(results.values()))


@lru_cache(maxsize=2)
def _get_text(src):
    req = Request(src, headers={"User-Agent": "Mozilla/5.0 (compatible; ArcAssistant/0.1)"})
    with urlopen(req, timeout=12) as response:
        raw = response.read(5_000_000)
    if raw[:2] == b"\x1f\x8b":
        raw = gzip.decompress(raw)
    return raw.decode("utf-8", errors="replace")


def search_wiki(query):
    # The displayed race table can lose track fields when the site's
    # template fails. The underlying module carries the original IDs.
    raw_url = WIKI + "index.php?" + urlencode({"title": "模块:简中比赛数据库内容", "action": "raw"})
    first_error = None
    try:
        results = parse_wiki_module(_get_text(raw_url), query)
        if results:
            return results
    except OSError as exc:
        first_error = exc
    src = WIKI + quote("简中比赛")
    try:
        return parse_wiki_races(_get_text(src), query, src)
    except OSError:
        if first_error:
            raise first_error
        raise
