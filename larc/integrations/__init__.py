"""Optional external adapters kept isolated from the core engine."""
from .jita_bridge import build_jita_priority_map, export_jita_preset_copy

__all__ = ["build_jita_priority_map", "export_jita_preset_copy"]
