from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Iterable


logger = logging.getLogger("clipboard_logger.image_store")


def resolve_image_path(
    images_dir: str | os.PathLike[str],
    filename: object,
) -> Path:
    root = Path(images_dir).resolve()
    name = str(filename or "")
    if not name:
        raise ValueError("图片文件名为空")
    path = (root / name).resolve()
    if path.parent != root:
        raise ValueError(f"图片路径超出存储目录: {name}")
    return path


def remove_unused_images(
    images_dir: str | os.PathLike[str],
    filenames: Iterable[object],
    *,
    used_filenames: Iterable[object] = (),
) -> list[Path]:
    used = {str(name) for name in used_filenames if name}
    removed: list[Path] = []
    seen: set[str] = set()

    for value in filenames:
        filename = str(value or "")
        if not filename or filename in used or filename in seen:
            continue
        seen.add(filename)
        try:
            path = resolve_image_path(images_dir, filename)
        except ValueError:
            logger.warning("拒绝清理不安全的图片路径: %s", filename)
            continue
        try:
            path.unlink(missing_ok=True)
        except OSError:
            logger.exception("删除图片文件失败: %s", path)
            continue
        removed.append(path)

    return removed
