from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import history_store


DEFAULT_SETTINGS = {
    "theme": "light",
    "window_size": [920, 520],
    "tray_tip_shown": False,
}
MIN_WINDOW_SIZE = (820, 460)
MAX_WINDOW_SIZE = (7680, 4320)


def normalize_settings(loaded: Any) -> tuple[dict[str, Any], bool]:
    if not isinstance(loaded, dict):
        raise ValueError("界面设置根节点必须是 JSON 对象")

    migrated = False
    theme = loaded.get("theme")
    if theme not in {"light", "dark"}:
        theme = DEFAULT_SETTINGS["theme"]
        migrated = True

    raw_size = loaded.get("window_size")
    try:
        if not isinstance(raw_size, (list, tuple)) or len(raw_size) != 2:
            raise ValueError
        width, height = (int(raw_size[0]), int(raw_size[1]))
    except (TypeError, ValueError):
        width, height = DEFAULT_SETTINGS["window_size"]
        migrated = True

    clamped_width = min(MAX_WINDOW_SIZE[0], max(MIN_WINDOW_SIZE[0], width))
    clamped_height = min(MAX_WINDOW_SIZE[1], max(MIN_WINDOW_SIZE[1], height))
    original_size = list(raw_size) if isinstance(raw_size, (list, tuple)) else None
    if [clamped_width, clamped_height] != original_size:
        migrated = True

    settings = {
        "theme": theme,
        "window_size": [clamped_width, clamped_height],
        "tray_tip_shown": loaded.get("tray_tip_shown") is True,
    }
    if set(loaded) != set(settings):
        migrated = True
    return settings, migrated


def load_settings(path: str | os.PathLike[str]) -> tuple[dict[str, Any], bool]:
    settings_path = Path(path)
    if not settings_path.exists():
        return dict(DEFAULT_SETTINGS), False
    with settings_path.open("r", encoding="utf-8") as file:
        return normalize_settings(json.load(file))


def save_settings(path: str | os.PathLike[str], settings: Any) -> None:
    normalized, _ = normalize_settings(settings)
    history_store.save_json_atomic(path, normalized)
