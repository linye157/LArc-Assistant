from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from PIL import Image

from arc_assistant.daily import DailyQueue, Screen, LEGEND
from arc_assistant.data import DATA
from arc_assistant.legend import cards, hishi_detail, open_card
from arc_assistant.vision import Hit, ReadError


def hit(text, x, y):
    return Hit(text, .99, (x, y))


TITLE = [hit("日常传奇赛事", 86, 29), hit("1/1", 654, 24)]
GRID = TITLE + [hit("传奇赛事", 512, 191), hit("返回", 80, 1080)]
SPRINT = "短途者锦标赛"


def grid(*states, hishi=False, shift=0):
    image = Image.new("RGB", (720, 1280), "white")
    if hishi:
        with Image.open(DATA / "legend/hishi-akebono.png") as logo:
            image.paste(logo, (530, 545+shift))
    hits = GRID.copy()
    for x, status in zip((136, 360, 584), states):
        hits.extend([hit(status, x, 618+shift), hit(SPRINT, x, 652+shift)])
    return Screen(image, hits)


@patch("time.sleep", lambda _: None)
class LegendTest(unittest.TestCase):
    def queue(self, *pages):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        device = Mock()
        device.stop_requested.return_value = False
        q = DailyQueue(device, lambda: False, lambda _: None, ocr=Mock(), output=Path(tmp.name))
        screens = iter(pages)

        def read():
            q.last = next(screens, pages[-1])
            return q.last.frame, q.last.hits

        q.read = read
        return q

    def test_find_preferred_after_scroll_even_with_smaller_deficit_on_first_screen(self):
        first = grid("距离解锁还差1")
        second = grid("距离解锁还差2", "距离才能开花还差166", "距离解锁还差28", hishi=True, shift=241)
        q = self.queue(first, first, second)
        card = open_card(q, True)
        self.assertTrue(card.hishi)
        self.assertEqual(card.missing, 28)
        q.window.scroll.assert_called_once()
        q.window.click.assert_called_once_with((584, 819))

    def test_enough_shards_and_bloom_are_excluded(self):
        page = grid("可解锁！", "距离才能开花还差2", "距离解锁还差0", hishi=True)
        self.assertEqual(cards(page), [])
        q = self.queue(page)
        with self.assertRaisesRegex(ReadError, "保留赛事券"):
            open_card(q, True)
        self.assertLessEqual(q.window.scroll.call_count, 2)
        q.window.click.assert_not_called()

    def test_fallback_and_stale_target(self):
        page = grid("距离解锁还差31", "距离解锁还差9", "可解锁！", hishi=True)
        q = self.queue(page)
        self.assertEqual(open_card(q, True).missing, 9)
        q.window.click.assert_called_once_with((360, 578))
        q = self.queue(page, page, grid("可解锁！"))
        with self.assertRaisesRegex(ReadError, "状态已变化"):
            open_card(q, False)
        q.window.click.assert_not_called()

    def test_duplicate_course_requires_detail_logo(self):
        page = grid("可解锁", "距离才能开花还差1", "距离解锁还差28", hishi=True)
        detail = Screen(Image.new("RGB", (720, 1280), "white"), TITLE + [
            hit(SPRINT, 146, 686), hit("中山草地1200米", 499, 649)])
        schedule = Screen(detail.frame, [hit("日常安排", 411, 783), hit("日常赛事", 214, 1002),
                                         hit("传奇赛事", 508, 1014)])
        q = self.queue(*([schedule]*4+[page]*5+[detail]))
        with self.assertRaisesRegex(ReadError, "未核实菱曙"):
            q.run([LEGEND], target="菱曙")
        self.assertEqual(q.window.click.call_count, 2)
        with Image.open(DATA / "legend/hishi-akebono-detail.png") as logo:
            detail.frame.paste(logo, (166, 191))
        self.assertTrue(hishi_detail(detail.frame))
