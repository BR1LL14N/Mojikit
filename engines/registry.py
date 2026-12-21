"""Engine adapter registry mapping game.json engine identifiers to EngineAdapter instances."""

from __future__ import annotations

from importlib import metadata
from typing import Iterable

from engines.base import EngineAdapter
from engines.godot.adapter import GodotAdapter
from engines.lucasystem.adapter import LucaSystemAdapter
from engines.renpy.adapter import RenpyAdapter
from engines.rpgmaker.adapter import RpgMakerAdapter, RpgMakerClassicAdapter
from engines.unity_il2cpp.adapter import UnityIl2CppAdapter
from engines.unity_mono.adapter import UnityMonoAdapter
from engines.unreal.adapter import UnrealAdapter
from engines.vn_classic.adapter import VnClassicAdapter
from engines.web_electron.adapter import WebElectronAdapter

ENTRYPOINT_GROUP = "game_loc.adapters"

ADAPTER_REGISTRY: dict[str, EngineAdapter] = {
    "unity-mono": UnityMonoAdapter(),
    "renpy": RenpyAdapter(),
    "rpgmaker-mv-mz": RpgMakerAdapter(),
    "rpgmaker-classic": RpgMakerClassicAdapter(),
    "lucasystem": LucaSystemAdapter(),
    "unity-il2cpp": UnityIl2CppAdapter(),
    "kirikiri-kag": VnClassicAdapter("kirikiri-kag"),
    "artemis": VnClassicAdapter("artemis"),
    "tyranobuilder": VnClassicAdapter("tyranobuilder"),
    "electron-nwjs": WebElectronAdapter(),
    "godot": GodotAdapter(),
    "unreal": UnrealAdapter(),
}

_ENTRYPOINTS_LOADED = False


def register_adapter(engine: str, adapter: EngineAdapter) -> None:
    """Register or override an EngineAdapter in ADAPTER_REGISTRY."""
    key = (engine or "").strip().lower()
    if not key:
        raise ValueError("Engine identifier must be non-empty")
    ADAPTER_REGISTRY[key] = adapter


def load_entrypoint_adapters(group: str = ENTRYPOINT_GROUP) -> list[str]:
    """Discover and register external EngineAdapters installed via Python entry points."""
    loaded: list[str] = []
    eps: Iterable[metadata.EntryPoint] = metadata.entry_points(group=group)
    for ep in eps:
        obj = ep.load()
        instance = obj() if isinstance(obj, type) else obj
        if isinstance(instance, EngineAdapter) or (
            hasattr(instance, "probe") and hasattr(instance, "extract") and hasattr(instance, "build")
        ):
            register_adapter(ep.name, instance)
            loaded.append(ep.name.strip().lower())
    return loaded


def _ensure_entrypoints_loaded() -> None:
    global _ENTRYPOINTS_LOADED
    if not _ENTRYPOINTS_LOADED:
        _ENTRYPOINTS_LOADED = True
        load_entrypoint_adapters()


def list_supported_engines() -> list[str]:
    """Return all registered engine identifiers."""
    _ensure_entrypoints_loaded()
    return sorted(ADAPTER_REGISTRY.keys())


def get_adapter(engine: str) -> EngineAdapter:
    """Resolve an engine string from game.json to its registered EngineAdapter."""
    _ensure_entrypoints_loaded()
    key = (engine or "").strip().lower()
    adapter = ADAPTER_REGISTRY.get(key)
    if adapter is None:
        supported = ", ".join(list_supported_engines())
        raise ValueError(f"Unsupported engine {engine!r}; registered engines: {supported}")
    return adapter
