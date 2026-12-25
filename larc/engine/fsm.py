"""Anti-loop declarative finite state machine (FSM).

Built specifically to eliminate the infinite loops reported in limited events /
daily legends by enforcing three hard invariants on every transition:
1. Per-state visit budget (`max_visits`).
2. Frame perceptual hash (`dhash`) stall detection (`max_stalls`).
3. Global step cap (`max_steps`) and explicit terminal outcomes (`completed`, `skipped`, `stopped`, `blocked`).
"""
from __future__ import annotations

from dataclasses import dataclass, field
import time
from typing import Callable

import numpy as np

from .detector import dhash, hamming_distance


class CircuitBreakerError(RuntimeError):
    """Raised when a state exceeds its visit cap or the UI stalls without progress."""


@dataclass(frozen=True)
class StepTrace:
    step: int
    state: str
    action: str
    frame_hash: int
    elapsed_ms: float
    note: str = ""

    def to_dict(self) -> dict:
        return {
            "step": self.step,
            "state": self.state,
            "action": self.action,
            "frame_hash": f"{self.frame_hash:016x}",
            "elapsed_ms": round(self.elapsed_ms, 2),
            "note": self.note,
        }


@dataclass
class FSMResult:
    status: str  # "completed" | "skipped" | "stopped" | "blocked"
    reason: str
    steps: int
    traces: list[StepTrace] = field(default_factory=list)
    data: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {
            "status": self.status,
            "reason": self.reason,
            "steps": self.steps,
            "data": self.data,
            "traces": [t.to_dict() for t in self.traces[-40:]],
        }


@dataclass
class FSMState:
    """One declarative state handler.

    ``handler(frame, ctx)`` returns a tuple ``(action_label, terminal_result_or_None)``.
    Returning a non-None ``FSMResult`` ends the FSM cleanly.
    """

    name: str
    matcher: Callable[[np.ndarray, dict], bool]
    handler: Callable[[np.ndarray, dict], tuple[str, FSMResult | None]]
    max_visits: int = 4
    priority: int = 0


class StateMachine:
    """Bounded, loop-proof state machine driven by live frames."""

    def __init__(
        self,
        name: str,
        states: list[FSMState],
        *,
        max_steps: int = 30,
        max_stalls: int = 4,
        max_unknown: int = 5,
        poll_interval: float = 0.08,
    ) -> None:
        self.name = name
        self.states = sorted(states, key=lambda s: -s.priority)
        self.max_steps = max_steps
        self.max_stalls = max_stalls
        self.max_unknown = max_unknown
        self.poll_interval = poll_interval

    def classify(self, frame: np.ndarray, ctx: dict) -> FSMState | None:
        for state in self.states:
            if state.matcher(frame, ctx):
                return state
        return None

    def run(
        self,
        grab_frame: Callable[[], np.ndarray],
        *,
        ctx: dict | None = None,
        check_stop: Callable[[], None] | None = None,
        on_trace: Callable[[StepTrace], None] | None = None,
        sleep_fn: Callable[[float], None] = time.sleep,
    ) -> FSMResult:
        context = ctx if ctx is not None else {}
        visits: dict[str, int] = {}
        traces: list[StepTrace] = []
        last_hash: int | None = None
        last_state: str | None = None
        stall_count = 0
        unknown_count = 0

        for step in range(1, self.max_steps + 1):
            if check_stop:
                check_stop()
            t0 = time.perf_counter()
            frame = grab_frame()
            fhash = dhash(frame)

            matched = self.classify(frame, context)
            if matched is None:
                unknown_count += 1
                trace = StepTrace(step, "unknown", "wait", fhash, (time.perf_counter() - t0) * 1000.0)
                traces.append(trace)
                if on_trace:
                    on_trace(trace)
                if unknown_count >= self.max_unknown:
                    return FSMResult(
                        "blocked",
                        f"连续 {unknown_count} 次未识别到预期画面，已安全中止（防盲点）",
                        step,
                        traces,
                        context.get("result", {}),
                    )
                sleep_fn(self.poll_interval)
                continue

            unknown_count = 0
            visits[matched.name] = visits.get(matched.name, 0) + 1
            if visits[matched.name] > matched.max_visits:
                trace = StepTrace(
                    step,
                    matched.name,
                    "circuit_break",
                    fhash,
                    (time.perf_counter() - t0) * 1000.0,
                    note=f"超过状态上限 {matched.max_visits}",
                )
                traces.append(trace)
                if on_trace:
                    on_trace(trace)
                return FSMResult(
                    "skipped",
                    f"状态「{matched.name}」重复进入超过 {matched.max_visits} 次，触发防死循环熔断并安全跳过",
                    step,
                    traces,
                    context.get("result", {}),
                )

            if last_hash is not None and last_state == matched.name and hamming_distance(last_hash, fhash) <= 2:
                stall_count += 1
                if stall_count >= self.max_stalls:
                    trace = StepTrace(
                        step,
                        matched.name,
                        "stall_break",
                        fhash,
                        (time.perf_counter() - t0) * 1000.0,
                        note=f"画面连续 {stall_count} 帧停滞",
                    )
                    traces.append(trace)
                    if on_trace:
                        on_trace(trace)
                    return FSMResult(
                        "skipped",
                        f"在「{matched.name}」画面连续 {stall_count} 次无变化，已防死循环退出",
                        step,
                        traces,
                        context.get("result", {}),
                    )
            else:
                stall_count = 0

            last_hash = fhash
            last_state = matched.name

            action_label, terminal = matched.handler(frame, context)
            trace = StepTrace(step, matched.name, action_label, fhash, (time.perf_counter() - t0) * 1000.0)
            traces.append(trace)
            if on_trace:
                on_trace(trace)
            if terminal is not None:
                terminal.traces = traces
                terminal.steps = step
                return terminal

            sleep_fn(self.poll_interval)

        return FSMResult(
            "skipped",
            f"达到最大步数上限 ({self.max_steps})，安全结束任务以防死循环",
            self.max_steps,
            traces,
            context.get("result", {}),
        )
