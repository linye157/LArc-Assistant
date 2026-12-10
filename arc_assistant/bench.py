"""Read-only, interleaved benchmark of ADB frame formats on the same device."""
from __future__ import annotations

import argparse
import json
import statistics
import time

from .android import AndroidWindow
from .data import DATA
from .vision import ReadError, Vision


def measure(png, raw, vision, rounds, clock=time.perf_counter):
    out = {kind: {'capture': [], 'identify': [], 'unrecognized': 0} for kind in ('png', 'raw')}
    for i in range(rounds):
        order = [('png', png), ('raw', raw)]
        for kind, window in (order if i % 2 == 0 else reversed(order)):
            if window.stop_requested():
                raise ReadError('已停止只读测速')
            if window.capture_format != kind:
                continue
            start = clock()
            frame = window.capture()
            observed = clock()
            row = out[kind]
            if window.capture_format != kind:
                # A fallback measures PNG, not raw; do not mix them in the comparison.
                continue
            try:
                vision.identify(frame)
            except ReadError:
                row['unrecognized'] += 1
            row['capture'].append((observed - start) * 1000)
            row['identify'].append((clock() - observed) * 1000)
    return {kind: {'samples': len(row['capture']), 'unrecognized': row['unrecognized'],
                   **{f'{name}_median_ms': round(statistics.median(row[name]), 1) if row[name] else None
                      for name in ('capture', 'identify')}} for kind, row in out.items()}


def main():
    parser = argparse.ArgumentParser(description='比较 PNG 与 raw 截图速度；只截图，不操作游戏')
    parser.add_argument('--adb')
    parser.add_argument('--serial')
    parser.add_argument('--rounds', type=int, default=8)
    args = parser.parse_args()
    if not 2 <= args.rounds <= 30:
        parser.error('测速样本须在 2–30 对')
    try:
        v = Vision.from_file(DATA / 'layout.json')
        size = tuple(v.layout.get('reference_size', (649, 1153)))
        png = AndroidWindow(args.adb, args.serial, size=size)
        raw = AndroidWindow(png.executable, png.serial, size=size, capture_format='raw')
        print(json.dumps(measure(png, raw, v, args.rounds), ensure_ascii=False, indent=2))
    except ReadError as exc:
        parser.exit(2, f'{exc}\n')


if __name__ == '__main__':
    raise SystemExit(main())
