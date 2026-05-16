"""channel_id → Adapter instance lookup.

Loads catalog/channels.yaml at first call, dynamically imports the adapter
class via importlib, instantiates once, caches.

Adapter strings in channels.yaml: "spain_tax.adapters.boe:BOEAdapter" —
parsed as `<module>:<ClassName>`. If the module path doesn't resolve under
spain_tax (because we run from project root without installation), falls
back to importing without the spain_tax prefix.
"""

from __future__ import annotations
import importlib
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml


CHANNELS_YAML = Path(__file__).resolve().parents[1] / "catalog" / "channels.yaml"

_ADAPTER_INSTANCES: dict[str, Any] = {}
_CHANNEL_CFG: dict[str, dict] | None = None


def _load_channels() -> dict[str, dict]:
    global _CHANNEL_CFG
    if _CHANNEL_CFG is None:
        raw = yaml.safe_load(CHANNELS_YAML.read_text(encoding="utf-8"))
        _CHANNEL_CFG = {c["channel_id"]: c for c in raw["channels"]}
    return _CHANNEL_CFG


def get_channel_cfg(channel_id: str) -> dict:
    return _load_channels()[channel_id]


def all_channel_ids() -> list[str]:
    return list(_load_channels().keys())


def _import_adapter(spec: str):
    """Resolve `module:Class` to a class, with fallback for non-installed layout."""
    module_path, _, class_name = spec.partition(":")
    if not class_name:
        raise ValueError(f"adapter spec must be 'module:Class', got {spec!r}")
    try:
        module = importlib.import_module(module_path)
    except ImportError:
        # Fall back: strip 'spain_tax.' prefix if present
        if module_path.startswith("spain_tax."):
            module = importlib.import_module(module_path[len("spain_tax."):])
        else:
            raise
    return getattr(module, class_name)


def get_adapter(channel_id: str) -> Any:
    """Return cached adapter instance for `channel_id`. Raises if not registered."""
    inst = _ADAPTER_INSTANCES.get(channel_id)
    if inst is not None:
        return inst
    cfg = get_channel_cfg(channel_id)
    cls = _import_adapter(cfg["adapter"])
    inst = cls()
    _ADAPTER_INSTANCES[channel_id] = inst
    return inst


def try_get_adapter(channel_id: str) -> Any | None:
    """Like get_adapter but returns None for adapters that don't yet exist."""
    try:
        return get_adapter(channel_id)
    except (KeyError, ImportError, AttributeError):
        return None
