"""Read daily legend cards on the 720 x 1280 event list."""
from dataclasses import dataclass
from functools import lru_cache
import re
import time

from PIL import Image

from .data import DATA
from .vision import ReadError, locate_icon, template_for

PREFERRED = "菱曙"
UNLOCK = "未解锁优先"


@dataclass(frozen=True)
class LegendCard:
    course: str
    point: tuple[int, int]
    missing: int
    hishi: bool


@lru_cache(maxsize=2)
def _logo(detail):
    suffix = "-detail" if detail else ""
    with Image.open(DATA / "legend" / f"hishi-akebono{suffix}.png") as image:
        spec = template_for(image, (0, 0, 1, 1))
        spec["box"] = (0, 0, image.width / 720, image.height / 1280)
        return spec


def hishi_detail(frame):
    return locate_icon(frame, (.18, .11, .53, .26), _logo(True), .96) is not None


def cards(screen):
    """The status strip and course must belong to the same column and row."""
    logo = locate_icon(screen.frame, (.035, .367, .96, .79), _logo(False), .96)
    found = []
    for hit in screen.matches(r"距离解锁还差[1-9]\d{0,2}", 561, 971, confidence=.92):
        x, y = hit.point
        column = min((136, 360, 584), key=lambda c: abs(c-x))
        if abs(x-column) > 42:
            continue
        labels = screen.matches(r"[\u4e00-\u9fff（）：()·A-Za-z0-9]+", y+24, y+42,
                                column-62, column+62, .9)
        if len(labels) != 1:
            continue
        course = labels[0].text.strip()
        hishi = bool(logo and abs(logo[0]-column-19) < 9 and abs(logo[1]-y+43) < 9)
        if hishi and course != "短途者锦标赛":
            raise ReadError("菱曙卡片与赛事名称不符")
        found.append(LegendCard(course, (column, y-40), int(re.search(r"\d+", hit.text)[0]), hishi))
    return found


def _page(screen):
    if not screen.find("日常传奇赛事", 0, 80) or screen.tickets() != 1:
        return None
    if not screen.find("返回", 1020, 1150) or not screen.find("传奇赛事", 100, 250):
        return None
    # Ignore the animated host above the list and the floating control at the right.
    return screen.frame.crop((32, 475, 678, 1012)).resize((36, 30)).tobytes()


def choose(queue, prefer_hishi):
    """Find the preferred card before accepting a locked fallback, even off screen."""
    previous = None
    seeking = prefer_hishi
    for step in range(13):
        page = queue.wait("日常传奇角色列表", _page, 6)
        options = cards(queue.last)
        preferred = [card for card in options if card.hishi]
        if len(preferred) > 1:
            raise ReadError("菱曙卡片重复")
        if prefer_hishi and preferred:
            return preferred[0]
        # 菱曙 is near the end. Reach the bottom first, then search upward for fragments.
        if previous == page:
            if not seeking:
                break
            seeking = False
        if not seeking and options:
            return min(options, key=lambda card: card.missing)
        if step == 12:
            break
        previous = page
        queue.check()
        queue.window.scroll((350, 955 if seeking else 539), -650 if seeking else 480)
        time.sleep(1.5)
    raise ReadError("未找到仍缺解锁碎片的传奇角色，保留赛事券")


def open_card(queue, prefer_hishi):
    card = choose(queue, prefer_hishi)
    name = "菱曙" if card.hishi else card.course
    queue.note(f"选择{name}，距离解锁还差 {card.missing} 个碎片")
    queue.read()
    if not _page(queue.last) or cards(queue.last).count(card) != 1:
        raise ReadError("传奇角色或碎片状态已变化，未进入赛事")
    queue.tap(card.point)
    return card
