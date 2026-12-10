import io
import struct
from threading import Event, get_ident
from unittest import TestCase
from unittest.mock import Mock, patch

from PIL import Image

from arc_assistant.android import AndroidWindow, decode_raw_frame
from arc_assistant.bench import measure
from arc_assistant.data import STATS
from arc_assistant.vision import OCR, ReadError, Vision, template_for
import test_core


class CaptureTest(TestCase):
    def test_three_and_four_word_raw_headers_leave_colors_unchanged(self):
        for mode, pixel in ((1, bytes((255, 24, 13, 128))), (2, bytes((255, 24, 13, 0))),
                            (3, bytes((255, 24, 13)))):
            body = pixel * (240 * 427)
            for extra in (b'', struct.pack('<I', 0)):
                payload = struct.pack('<III', 240, 427, mode) + extra + body
                frame = decode_raw_frame(payload)
                self.assertEqual(frame.size, (240, 427))
                self.assertEqual(frame.getpixel((239, 426)), (255, 24, 13))
        for bad in (b'error', payload[:-1], struct.pack('<III', 800, 600, 1) + body):
            with self.assertRaises(ValueError):
                decode_raw_frame(bad)

    def test_raw_pixel_mismatch_falls_back_once_but_offline_does_not(self):
        stream = io.BytesIO()
        Image.new('RGB', (240, 427)).save(stream, format='PNG')
        w = AndroidWindow.__new__(AndroidWindow)
        w.capture_format, w.output_size = 'raw', None
        w._call = Mock(side_effect=[b'unexpected header', stream.getvalue(), stream.getvalue()])
        w.capture()
        w.capture()
        self.assertEqual([c.args for c in w._call.call_args_list],
                         [('exec-out', 'screencap'), ('exec-out', 'screencap', '-p'),
                          ('exec-out', 'screencap', '-p')])
        w._call = Mock(side_effect=ReadError('device offline'))
        w.capture_format = 'raw'
        with self.assertRaisesRegex(ReadError, 'offline'):
            w.capture()
        w._call.assert_called_once_with('exec-out', 'screencap')
        self.assertIsNone(w._frame_size)

    def test_benchmark_excludes_fallback_from_raw_timing(self):
        png, raw, v = Mock(capture_format='png'), Mock(capture_format='raw'), Mock()
        png.stop_requested.return_value = raw.stop_requested.return_value = False
        def fallback():
            raw.capture_format = 'png'
            return object()
        raw.capture.side_effect = fallback
        report = measure(png, raw, v, 3, clock=iter(float(i) for i in range(100)).__next__)
        self.assertEqual(report['png']['samples'], 3)
        self.assertEqual(report['raw']['samples'], 0)
        for w in (png, raw):
            w.click.assert_not_called()


class OCRCacheTest(TestCase):
    def test_line_cache_reuses_only_identical_pixels_and_reports_current_coordinates(self):
        reader = OCR()
        reader._engine = Mock(side_effect=[([('120', .97)], None), ([('128', .98)], None)])
        frame = Image.new('RGB', (80, 80), 'white')
        self.assertEqual(reader.line(frame, (0, 0, .5, .5))[0].text, '120')
        self.assertEqual(reader.line(frame, (.5, .5, 1, 1))[0].point, (60, 60))
        changed = frame.copy()
        changed.putpixel((60, 60), (1, 2, 3))
        self.assertEqual(reader.line(changed, (.5, .5, 1, 1))[0].text, '128')
        self.assertEqual(reader._engine.call_count, 2)


class PipelinedScanTest(TestCase):
    def test_worker_overlaps_reads_with_serial_navigation_and_preserves_choice(self):
        r, w, _ = test_core.RunnerTest().runner()
        main = get_ident()
        first_started, switched = Event(), Event()
        click = w.click
        def click_on_main(action):
            self.assertEqual(get_ident(), main)
            if action == 'tab_stamina':
                self.assertTrue(first_started.wait(2))
                switched.set()
            click(action)
        def read(image, page, stat, state):
            self.assertNotEqual(get_ident(), main)
            self.assertEqual(image.info['active'], stat)
            if stat == 'speed':
                first_started.set()
                self.assertTrue(switched.wait(2))
            return r.vision.training(image, page, stat, state)
        w.click = click_on_main
        r.training_reader = read
        r.run(continuous=False)
        self.assertEqual(w.actions, ['training', 'tab_stamina', 'tab_power', 'tab_guts', 'tab_wisdom',
                                     'tab_speed', 'commit_speed'])
        self.assertEqual(w.turn, 8)

    def test_still_rechecks_committed_tab_on_live_main_capture(self):
        r, w, _ = test_core.RunnerTest().runner(bad=True)
        r.training_reader = r.vision.training
        with self.assertRaisesRegex(ReadError, '执行前复读'):
            r.run(continuous=False)
        self.assertFalse(any('commit' in action for action in w.actions))

    def test_unreadable_worker_frame_is_retried_on_the_actual_tab(self):
        r, w, _ = test_core.RunnerTest().runner()
        def read(im, page, stat, state):
            if stat == 'power':
                raise ReadError('animated frame')
            return r.vision.training(im, page, stat, state)
        r.training_reader = read
        r.run(continuous=False)
        self.assertEqual(w.actions.count('tab_power'), 2)
        self.assertEqual(w.actions.count('commit_speed'), 1)

    def test_page_priority_does_not_execute_unneeded_lower_priority_ocr(self):
        img = Image.new('RGB', (80, 80), 'white')
        common = {'anchors': [template_for(img, [.1, .1, .4, .4])]}
        pages = {'low': {**common, 'text_anchors': [{'labels': ['unknown']}]},
                 'high': {**common, 'priority': 3}}
        v = Vision({'pages': pages}, Mock())
        v._matches_text_anchor = Mock(return_value=True)
        self.assertEqual(v.identify(img), 'high')
        v._matches_text_anchor.assert_not_called()
        pages['another_high'] = {**common, 'priority': 3}
        with self.assertRaisesRegex(ReadError, '多个页面'):
            v.identify(img)
