import tempfile
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from PIL import Image, ImageDraw

from arc_assistant.data import STATS, write_json
from arc_assistant.jita_run import check_ownership, confirm_review, handoff_path, watch
from arc_assistant.jita_ui import JitaPanel, controls, has_banner, offset_for, targets
from arc_assistant.vision import Hit, ReadError


def panel(*keys, offset=0):
    image = Image.new("RGB", (360, 640), "white")
    for key in ("title", "play", *keys):
        x, y, ref = controls()[key]
        image.paste(ref, (x, y + (0 if key in ("title", "play") else offset)))
    return image


def final(clocks):
    image = panel("daily", "off", "normal", "friends_off", "accounts_off")
    for key in ("stop_selected", "no_diamonds", "double_off", "clock_enabled", "clocks"):
        x, y, ref = controls()[key]
        image.paste(ref, (x, y - 196))
    if not clocks:
        image.paste(controls()["toggle_off"][2], (9, 176))
    return image


class JitaPanelTest(unittest.TestCase):
    def test_stamina_target_rounds_up(self):
        profile = SimpleNamespace(targets=dict(zip(STATS, (1600, 650, 1300, 1200, 1200))))
        self.assertEqual(targets(profile), [1600, 700, 1300, 1200, 1200])
        profile.targets["speed"] = 1700
        with self.assertRaises(ReadError):
            targets(profile)

    def test_menu_anchor_must_be_unique(self):
        image = panel("dropdown", offset=30)
        self.assertEqual(offset_for(image, "dropdown"), 30)
        x, y, ref = controls()["dropdown"]
        image.paste(ref, (x, y + 200))
        with self.assertRaises(ReadError):
            offset_for(image, "dropdown")

    def test_must_match_clock_permission(self):
        for cap in (0, 5):
            JitaPanel.verify_final(final(cap), cap)
            with self.assertRaises(ReadError):
                JitaPanel.verify_final(final(cap), 5 - cap)

    def test_unlimited_or_daily_must_never_reach_start(self):
        for key in ("stop_selected", "no_diamonds", "double_off", "off", "fast_off"):
            with self.subTest(key=key):
                ui = JitaPanel(Mock(), Mock(), Mock())
                if key == "fast_off":
                    with self.assertRaises(ReadError):
                        ui.configure(panel("general"), Mock(), 0)
                else:
                    image = final(5)
                    x, y, ref = controls()[key]
                    if key != "off":
                        y -= 196
                    image.paste(Image.new("RGB", ref.size, "black"), (x, y))
                    ui.frame = Mock(return_value=image)
                    submit = Mock()
                    with self.assertRaises(ReadError):
                        ui.start(5, submit)
                    submit.assert_not_called()
                ui.window.click.assert_not_called()

    def test_mark_before_single_submit_no_replay_on_timeout(self):
        ui = JitaPanel(Mock(), Mock(), Mock())
        ui.frame = Mock(return_value=final(5))
        calls = []
        def timeout(point):
            calls.append(point)
            raise ReadError("ADB 超时")
        ui.window.click.side_effect = timeout
        with self.assertRaises(ReadError):
            ui.start(5, lambda: calls.append("marked"))
        self.assertEqual(calls, ["marked", (360, 1208)])


class HandoffTest(unittest.TestCase):
    def test_active_record_blocks_competing_runner(self):
        with tempfile.TemporaryDirectory() as directory:
            checkpoint = Path(directory) / "current.json"
            check_ownership(checkpoint)
            write_json(handoff_path(checkpoint), {"status": "submitted"})
            with self.assertRaises(ReadError):
                check_ownership(checkpoint)
            write_json(handoff_path(checkpoint), {"status": "review"})
            check_ownership(checkpoint)

    def setUp(self):
        self.profile = SimpleNamespace(character="测试选手", costume="测试服装")
        self.vision = Mock()
        self.vision.identify.return_value = "flow_end_review"
        self.vision.ocr.scan.return_value = [
            Hit("[测试服装]", .94, (0, 0)), Hit("测试选手", .94, (0, 0))]
        self.review = Image.new("RGB", (360, 640), "white")
        self.running = self.review.copy()
        ImageDraw.Draw(self.running).rectangle((70, 5, 108, 9), fill="red")

    def test_wrong_outfit_running_or_wrong_page_rejected(self):
        confirm_review(self.review, self.vision, self.profile)
        self.assertTrue(has_banner(self.running))
        with self.assertRaises(ReadError):
            confirm_review(self.running, self.vision, self.profile)
        self.profile.costume = "另一服装"
        with self.assertRaises(ReadError):
            confirm_review(self.review, self.vision, self.profile)
        self.vision.identify.return_value = "skills"
        with self.assertRaises(ReadError):
            confirm_review(self.review, self.vision, self.profile)

    @patch("arc_assistant.jita_run.time.monotonic", return_value=1)
    def test_passive_monitor_waits_for_stable_stop(self, _):
        runner = Mock(vision=self.vision)
        runner.state.turn = 31
        runner.window.output_size = (360, 640)
        session = SimpleNamespace(runner=runner, profile=self.profile)
        window = Mock()
        window.capture.side_effect = [self.running, self.review, self.running,
                                      self.review, self.review, self.review]
        watch(session, window, {"from_turn": 31})
        self.assertEqual(window.capture.call_count, 6)
        window.click.assert_not_called()
        runner.window.click.assert_not_called()
