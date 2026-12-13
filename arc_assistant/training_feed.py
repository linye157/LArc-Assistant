"""Optional local IPC for complete training observations from a cooperating producer."""
from __future__ import annotations

from hashlib import sha256
import json
from multiprocessing.shared_memory import SharedMemory
import struct
import time

from .data import STATS, STAT_LABELS
from .planner import Action
from .vision import ReadError

HEADER = struct.Struct("<4sI32s")
MAGIC = b"LAR1"
CAPACITY = 16384
MAX_AGE_MS = 3000


def publish(segment, snapshot):
    """Producer must retain the mapping. Timestamp the observation, not republication."""
    data = json.dumps(snapshot, ensure_ascii=False, allow_nan=False).encode("utf-8")
    if len(data) + HEADER.size > min(CAPACITY, segment.size):
        raise ValueError("训练数据超出共享内存大小")
    segment.buf[:4] = bytes(4)
    segment.buf[HEADER.size:HEADER.size+len(data)] = data
    segment.buf[:HEADER.size] = HEADER.pack(MAGIC, len(data), sha256(data).digest())


def _integer(number, lo, hi):
    if type(number) is not int or not lo <= number <= hi:
        raise ValueError("训练数据有缺失或数值超出范围")
    return number


def _stats(values, limit):
    if not isinstance(values, dict) or set(values) != set(STATS):
        raise ValueError("五维字段不完整")
    return {k: _integer(values[k], 0, limit) for k in STATS}


def _unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("训练数据含重复字段")
    return result


def _decode(segment, device, state):
    header = bytes(segment.buf[:HEADER.size])
    magic, length, digest = HEADER.unpack(header)
    if magic != MAGIC or not 0 < length <= min(segment.size, CAPACITY) - HEADER.size:
        raise ReadError("训练共享内存版本不符或数据未就绪")
    data = bytes(segment.buf[HEADER.size:HEADER.size+length])
    if header != bytes(segment.buf[:HEADER.size]) or sha256(data).digest() != digest:
        raise ReadError("读取期间训练数据发生变化")
    snapshot = json.loads(data.decode("utf-8"), object_pairs_hook=_unique)
    stamp = _integer(snapshot["observed_ms"], 1, 2**63 - 1)
    if not 0 <= time.time_ns() // 1_000_000 - stamp <= MAX_AGE_MS:
        raise ReadError("训练数据已过期或时钟不一致")
    if (snapshot["device"] != device or _integer(snapshot["turn"], 1, 67) != state.turn
            or _stats(snapshot["stats"], 2400) != state.stats
            or _integer(snapshot["energy"], 0, 100) != state.energy):
        raise ReadError("共享内存与当前设备、回合、五维或体力不符")
    training = snapshot["training"]
    if not isinstance(training, dict) or set(training) != set(STATS):
        raise ReadError("需要五项完整训练数据")
    result = []
    for key in STATS:
        row = training[key]
        gains = _stats(row["gains"], 300)
        if not gains[key]:
            raise ReadError("训练主属性收益缺失")
        result.append(Action(key, "train", STAT_LABELS[key] + "训练", gains,
                             failure=_integer(row["failure"], 0, 100),
                             energy=_integer(row["energy"], -100, 100),
                             bond=_integer(row["bond"], 0, 8),
                             gauge=_integer(row["gauge"], 0, 45),
                             aptitude_points=_integer(row["aptitude_points"], 0, 250),
                             skill_points=_integer(row["skill_points"], 0, 300),
                             meta={"source": "shared_memory"}))
    return result


def read_training(name, device, state):
    try:
        segment = SharedMemory(name=name, create=False)
        try:
            return _decode(segment, device, state)
        finally:
            segment.close()
    except (OSError, ValueError, KeyError, TypeError, RecursionError, struct.error) as exc:
        raise ReadError("训练共享内存不可用或格式有误，请核对数据提供端") from exc
