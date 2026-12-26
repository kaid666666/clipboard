from __future__ import annotations

import json
import os
import uuid
from pathlib import Path
from typing import Any, Callable

import history_store


def _new_id(uuid_fn: Callable[[], str]) -> str:
    return str(uuid_fn())


def default_folders(
    *,
    uuid_fn: Callable[[], str] = lambda: str(uuid.uuid4()),
) -> list[dict[str, str]]:
    return [{"id": _new_id(uuid_fn), "name": "默认"}]


def normalize_folders(
    loaded: Any,
    *,
    uuid_fn: Callable[[], str] = lambda: str(uuid.uuid4()),
) -> tuple[list[dict[str, str]], bool]:
    if not isinstance(loaded, list):
        raise ValueError("文件夹配置根节点必须是 JSON 数组")

    folders: list[dict[str, str]] = []
    seen_ids: set[str] = set()
    migrated = False

    for item in loaded:
        if isinstance(item, str):
            name = item.strip()
            if not name:
                migrated = True
                continue
            folder_id = _new_id(uuid_fn)
            migrated = True
        elif isinstance(item, dict):
            raw_id = item.get("id")
            raw_name = item.get("name")
            folder_id = str(raw_id or "").strip()
            name = str(raw_name or "").strip()
            if raw_id != folder_id or raw_name != name:
                migrated = True
            if not folder_id:
                folder_id = _new_id(uuid_fn)
                migrated = True
            if not name:
                name = "未命名"
                migrated = True
            if set(item) != {"id", "name"}:
                migrated = True
        else:
            migrated = True
            continue

        if folder_id in seen_ids:
            migrated = True
            continue
        seen_ids.add(folder_id)
        folders.append({"id": folder_id, "name": name})

    if not folders:
        return default_folders(uuid_fn=uuid_fn), True
    return folders, migrated


def load_folders(
    path: str | os.PathLike[str],
    *,
    uuid_fn: Callable[[], str] = lambda: str(uuid.uuid4()),
) -> tuple[list[dict[str, str]], bool]:
    folder_path = Path(path)
    if not folder_path.exists():
        return default_folders(uuid_fn=uuid_fn), True
    with folder_path.open("r", encoding="utf-8") as file:
        return normalize_folders(json.load(file), uuid_fn=uuid_fn)


def save_folders(path: str | os.PathLike[str], folders: Any) -> None:
    history_store.save_json_atomic(path, folders)
