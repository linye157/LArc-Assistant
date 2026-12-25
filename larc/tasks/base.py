"""Thread-safe task runtime with F8 / API emergency stop and live telemetry logs."""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from datetime import datetime
import threading
import time
from typing import Callable

from ..engine.input import StopRequested


@dataclass
class TaskSnapshot:
    state: str = "idle"  # "idle" | "running" | "stopped" | "completed" | "error"
    task_name: str = ""
    message: str = "就绪"
    started_at: str = ""
    elapsed_sec: float = 0.0
    result: dict = field(default_factory=dict)
    logs: list[dict] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "state": self.state,
            "task_name": self.task_name,
            "message": self.message,
            "started_at": self.started_at,
            "elapsed_sec": round(self.elapsed_sec, 2),
            "result": self.result,
            "logs": self.logs,
        }


class TaskController:
    """Single-flight background task supervisor with immediate stop semantics."""

    def __init__(self, max_logs: int = 200) -> None:
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self.stop_event = threading.Event()
        self._logs: deque[dict] = deque(maxlen=max_logs)
        self._state = "idle"
        self._task_name = ""
        self._message = "就绪"
        self._started_at = ""
        self._start_mono = 0.0
        self._result: dict = {}

    @property
    def is_running(self) -> bool:
        with self._lock:
            return self._thread is not None and self._thread.is_alive()

    def log(self, message: str, *, level: str = "info", data: dict | None = None) -> None:
        entry = {
            "ts": datetime.now().strftime("%H:%M:%S.%f")[:-3],
            "level": level,
            "message": message,
        }
        if data:
            entry["data"] = data
        with self._lock:
            self._logs.append(entry)
            self._message = message

    def snapshot(self) -> TaskSnapshot:
        with self._lock:
            elapsed = (time.monotonic() - self._start_mono) if self._state == "running" and self._start_mono else 0.0
            return TaskSnapshot(
                state=self._state,
                task_name=self._task_name,
                message=self._message,
                started_at=self._started_at,
                elapsed_sec=elapsed,
                result=dict(self._result),
                logs=list(self._logs)[-80:],
            )

    def start(self, task_name: str, target: Callable[[Callable[..., None], threading.Event], dict]) -> bool:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return False
            self.stop_event.clear()
            self._state = "running"
            self._task_name = task_name
            self._message = f"正在启动：{task_name}"
            self._started_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            self._start_mono = time.monotonic()
            self._result = {}
            self._logs.append({"ts": datetime.now().strftime("%H:%M:%S.%f")[:-3], "level": "info", "message": self._message})

            def _worker() -> None:
                try:
                    res = target(self.log, self.stop_event)
                    with self._lock:
                        self._result = res or {}
                        if self.stop_event.is_set():
                            self._state = "stopped"
                            self._message = f"已停止：{task_name}"
                        else:
                            self._state = "completed"
                            self._message = res.get("summary") if isinstance(res, dict) and res.get("summary") else f"已完成：{task_name}"
                except StopRequested as exc:
                    with self._lock:
                        self._state = "stopped"
                        self._message = str(exc)
                        self._logs.append({"ts": datetime.now().strftime("%H:%M:%S.%f")[:-3], "level": "warn", "message": str(exc)})
                except Exception as exc:
                    with self._lock:
                        self._state = "error"
                        self._message = f"任务暂停：{exc}"
                        self._logs.append({"ts": datetime.now().strftime("%H:%M:%S.%f")[:-3], "level": "error", "message": str(exc)})

            self._thread = threading.Thread(target=_worker, name=f"larc-{task_name}", daemon=True)
            self._thread.start()
            return True

    def stop(self) -> None:
        self.stop_event.set()
        self.log("已发送停止信号", level="warn")
