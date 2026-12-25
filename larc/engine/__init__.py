"""High-speed execution engine for LDPlayer 9: GPU/Win32 capture, persistent input, zero-OCR detectors, anti-loop FSM."""
from .capture import CaptureBackend, CaptureStats, EmulatorInstance, FrameCapture, discover_ldplayer_instances
from .detector import AptitudeGrade, BarReader, Detector, FrameDiff, MatchResult, compare_frames, dhash, hamming_distance
from .fsm import CircuitBreakerError, FSMResult, FSMState, StateMachine, StepTrace
from .input import FastInput, InputBackend

__all__ = [
    "AptitudeGrade",
    "BarReader",
    "CaptureBackend",
    "CaptureStats",
    "CircuitBreakerError",
    "Detector",
    "EmulatorInstance",
    "FSMResult",
    "FSMState",
    "FastInput",
    "FrameCapture",
    "FrameDiff",
    "InputBackend",
    "MatchResult",
    "StateMachine",
    "StepTrace",
    "dhash",
    "discover_ldplayer_instances",
    "hamming_distance",
]
