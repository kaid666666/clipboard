from __future__ import annotations

import json
import os
import uuid
from contextlib import suppress
from pathlib import Path
from typing import Any, Callable


INVISIBLE_TEXT_CHARS = "\u200b\u200c\u200d\ufeff\u2060"


def is_blank_text(content: Any) -> bool:
    if content is None:
        return True
    try:
        stripped = str(content).strip()
    except Exception:
        return True
    if not stripped:
        return True
    return not stripped.translate({ord(ch): None for ch in INVISIBLE_TEXT_CHARS}).strip()


def normalize_history(
    loaded: Any,
    *,
    uuid_fn: Callable[[], str] = lambda: str(uuid.uuid4()),
) -> tuple[list[dict[str, Any]], bool]:
    if not isinstance(loaded, list):
        raise ValueError("历史日志根节点必须是 JSON 数组")

    used_ids: set[str] = set()
    cleaned: list[dict[str, Any]] = []
    migrated = False

    for item in loaded:
        if not isinstance(item, dict):
            migrated = True
            continue

        record = dict(item)
        for key, default in (("type", "text"), ("pinned", False), ("folder_id", None)):
            if key not in record:
                record[key] = default
                migrated = True

        if record.get("type") == "text" and is_blank_text(record.get("content")):
            migrated = True
            continue

        raw_id = record.get("id")
        record_id = str(raw_id).strip() if raw_id is not None else ""
        if not record_id or record_id in used_ids:
            record_id = str(uuid_fn())
            migrated = True
        elif raw_id != record_id:
            migrated = True
        record["id"] = record_id
        used_ids.add(record_id)
        cleaned.append(record)

    return cleaned, migrated


def load_history(
    path: str | os.PathLike[str],
    *,
    uuid_fn: Callable[[], str] = lambda: str(uuid.uuid4()),
) -> tuple[list[dict[str, Any]], bool]:
    history_path = Path(path)
    if not history_path.exists():
        return [], False

    with history_path.open("r", encoding="utf-8") as file:
        return normalize_history(json.load(file), uuid_fn=uuid_fn)


def save_json_atomic(path: str | os.PathLike[str], value: Any) -> None:
    target = Path(path)
    temp = Path(f"{target}.tmp")
    try:
        with temp.open("w", encoding="utf-8") as file:
            json.dump(value, file, ensure_ascii=False, indent=2)
            file.flush()
            os.fsync(file.fileno())
        os.replace(temp, target)
    except Exception:
        with suppress(OSError):
            temp.unlink()
        raise
