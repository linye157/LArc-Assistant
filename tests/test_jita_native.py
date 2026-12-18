import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from PIL import Image

from arc_assistant import jita
from arc_assistant.data import Race, STATS
from arc_assistant.jita_native import install, native_preset, NativeBatch
from arc_assistant.vision import Hit, ReadError
from test_jita_run import panel


class NativeTest(unittest.TestCase):
    def setUp(self):
        self.profile = SimpleNamespace(style="pace", race=Race("r", "比赛", "阪神", 1400, "turf"),
                                       targets=dict(zip(STATS, [1600, 650, 1300, 1200, 1200])))
        self.plan = SimpleNamespace(style="pace", skills=[{"name": "短兵相接", "style": "pace"}])
        self.rows = [{"info": "基础", "data": {
            "uiData": {"出战马": "123456", "支援卡": "11111", jita.PRIORITY: {"299999": "1"}},
            "单选框_比赛跑法": 2, "单选框_育成模式": 5, "多选框_使用闹钟": True,
            "多选框_钻买闹钟": True, "多选框_只选满破": False, "多选框_智能加赛": True,
            "输入框_技能点数": "9999", "输入框_技能点数2": "9999",
            **{f"单选框_目标值{i}": 2 for i in range(1, 6)}}}]
        self.row, _ = native_preset(self.rows, 0, self.profile, self.plan, jita.SkillList(("短兵相接",)))
        self.window = Mock()
        self.window.stop_requested.return_value = False
        self.window.capture.return_value = panel().resize((720, 1280), Image.Resampling.NEAREST)

    def test_preserve_base_and_native_ids_disable_unlisted(self):
        d = self.row["data"]
        self.assertEqual(d["uiData"]["支援卡"], "11111")
        self.assertEqual(d["uiData"]["出战马"], "123456")
        self.assertEqual(d["单选框_目标值2"], 6)
        self.assertFalse(d["多选框_钻买闹钟"])
        self.assertEqual(d["输入框_技能点数2"], "1300")
        self.assertEqual(jita.priorities(self.row)["299999"], "禁用")
        self.assertEqual(jita.priorities(self.rows[0]), {"299999": "1"})
        self.assertTrue(self.rows[0]["data"]["多选框_钻买闹钟"])

    def test_concurrent_change_prevents_replace_and_backup_is_exact(self):
        raw = json.dumps(self.rows).encode()
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp) / "backup"
            def transfer(*args):
                if args[-1] == jita.SAVE:
                    return raw + b" " if (directory / "after.local.json").exists() else raw
                if args[0] == "push":
                    return b""
                return (directory / "after.local.json").read_bytes()
            self.window._call.side_effect = transfer
            with self.assertRaisesRegex(ReadError, "未覆盖"):
                install(self.window, self.rows, self.row, directory=directory)
            self.assertEqual((directory / "before.local.json").read_bytes(), raw)
            self.assertFalse(any("mv" in c.args for c in self.window._call.call_args_list))

    def test_count_menu_scroll_and_pause_variants(self):
        ocr = Mock()
        controller = NativeBatch(self.window, lambda: False, ocr=ocr)
        for y in (176, 226):
            ocr.scan.return_value = [Hit("育成1次 (停在加技能前)", .99, (162, y-100)),
                                     Hit("育成1次 (停在选因子前)", .99, (162, y-50)),
                                     Hit("育成1次", .99, (82, y)), Hit("育成2次", .99, (81, y+50))]
            self.assertEqual(controller.count_option(None, 1), (82, y))
            del ocr.scan.return_value[2]
            with self.assertRaises(ReadError):
                controller.count_option(None, 1)

    def test_no_play_after_stop_or_missing_preset(self):
        controller = NativeBatch(self.window, lambda: True, sleep=lambda _: None)
        with patch.object(jita, "read_presets", return_value=self.rows):
            with self.assertRaisesRegex(ReadError, "追加"):
                controller.start(self.row, self.profile, 6)
        with patch.object(jita, "read_presets", return_value=self.rows + [self.row]):
            with self.assertRaisesRegex(ReadError, "停止"):
                controller.start(self.row, self.profile, 6)
        self.window.click.assert_not_called()
