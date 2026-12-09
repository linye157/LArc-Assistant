"""Aggregate a local run trace without printing private values or screenshots."""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from datetime import datetime
import json
from pathlib import Path
import statistics

from .runner import ONE_SHOT_FLOWS


def summarize(events):
    first = defaultdict(dict)
    transitions, pauses = defaultdict(list), Counter()
    for row in events:
        tag, data = row['type'], row['data']
        turn = row.get('observed_turn')
        if tag == 'status' and data.get('status') == 'paused':
            reason = data.get('reason', '')
            kind = ('transition' if any(term in reason for term in ('未识别界面', '等待转场', '界面未推进'))
                    else 'event' if '待处理事件' in reason else 'skill_review' if '核对实际已学' in reason else 'other')
            pauses[kind] += 1
        if tag == 'transition':
            phase = data.get('phase', 'unknown')
            # Only emit bounded stage names, not free-form messages.
            if phase != 'turn_action' and phase not in ONE_SHOT_FLOWS:
                phase = 'unknown'
            if isinstance(data.get('seconds'), (int, float)) and data['seconds'] >= 0:
                transitions[phase].append(data['seconds'])
        if type(turn) is not int:
            continue
        if tag == 'decision' and data.get('kind') == 'turn_action':
            tag = 'commit'
        if tag in {'state', 'candidates', 'commit'}:
            first[turn].setdefault(tag, datetime.fromisoformat(row['time']))

    def stats(samples):
        return {'samples': len(samples), 'median_seconds': round(statistics.median(samples), 1) if samples else None}

    scan, action = [], []
    for turn, entries in first.items():
        if 'state' in entries and 'candidates' in entries:
            delta = (entries['candidates'] - entries['state']).total_seconds()
            if 0 <= delta <= 60:
                scan.append(delta)
        later = first.get(turn + 1, {})
        if 'commit' in entries and 'state' in later:
            delta = (later['state'] - entries['commit']).total_seconds()
            if 0 <= delta <= 180:
                action.append(delta)
    return {'turns_observed': len(first), 'scan_le_60s': stats(scan), 'commit_to_home_le_180s': stats(action),
            'supervised_observations': {key: stats(values) for key, values in sorted(transitions.items())},
            'pause_counts': dict(pauses)}


def main():
    parser = argparse.ArgumentParser(description='汇总本地 decisions.jsonl，只输出阶段耗时和次数')
    parser.add_argument('journal', type=Path)
    args = parser.parse_args()
    try:
        with args.journal.open(encoding='utf-8') as source:
            result = summarize(json.loads(line) for line in source if line.strip())
    except (OSError, ValueError, KeyError, TypeError) as exc:
        # Do not echo log contents, even when a local trace is malformed.
        parser.exit(2, f'无法读取 Trace：{type(exc).__name__}\n')
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
