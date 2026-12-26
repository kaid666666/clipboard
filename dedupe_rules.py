from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Callable, Dict, Iterable, List, Optional, Set, Tuple


Record = Dict[str, Any]


def parse_timestamp(ts: str) -> Optional[datetime]:
    if not ts:
        return None
    try:
        return datetime.strptime(ts, "%Y-%m-%d %H:%M:%S")
    except Exception:
        return None


def _latest_key(ts: Optional[datetime], index: int) -> Tuple[int, datetime, int]:
    # (has_ts, ts, index) so that missing timestamps are always older
    return (1 if ts is not None else 0, ts or datetime.min, index)


def _iter_records(history: Iterable[Any]) -> Iterable[Tuple[int, Record]]:
    for index, item in enumerate(history):
        if isinstance(item, dict):
            yield index, item


def _is_text_record(record: Record) -> bool:
    return (record.get("type") or "text") == "text"


def _is_image_record(record: Record) -> bool:
    return record.get("type") == "image"


def _dedupe_key(record: Record) -> Tuple[str, str]:
    record_type = record.get("type") or "text"
    if record_type == "image":
        image_hash = record.get("image_hash")
        if image_hash:
            return ("image", str(image_hash))
        # 没有 hash：不做“同图”合并，退化为按文件名区分
        return ("image_missing_hash", str(record.get("content") or ""))

    if record_type == "text":
        return ("text", str(record.get("content") or ""))

    return (str(record_type), str(record.get("id") or ""))


def _choose_latest(items: List[Tuple[int, Record]]) -> Record:
    best: Optional[Record] = None
    best_key: Optional[Tuple[int, datetime, int]] = None
    for index, rec in items:
        ts = parse_timestamp(str(rec.get("timestamp") or ""))
        key = _latest_key(ts, index)
        if best is None or key > best_key:  # type: ignore[operator]
            best = rec
            best_key = key
    return best or items[-1][1]


@dataclass(frozen=True)
class DedupeResult:
    history: List[Record]
    removed_ids: Set[str]
    removed_image_filenames: List[str]
    changed: bool


def dedupe_all(history: List[Record]) -> DedupeResult:
    """
    全量自检去重（不跨文件夹去重）：
    - 同一文件夹内：同内容(文本) / 同图(image_hash) 只保留最新 timestamp 的那条
    - 若该内容/图片在任意“已分类(folder_id!=None)”文件夹中存在，则“未分类(None)”里的同内容记录全部删除
    - pinned 合并：仅在“同一文件夹内的重复项”做 OR 合并（不跨文件夹）
    """
    indexed = list(_iter_records(history))

    buckets: Dict[Tuple[str, str], Dict[Optional[str], List[Tuple[int, Record]]]] = {}
    for index, rec in indexed:
        key = _dedupe_key(rec)
        folder_id = rec.get("folder_id")
        buckets.setdefault(key, {}).setdefault(folder_id, []).append((index, rec))

    keep_ids: Set[str] = set()
    pinned_by_keep_id: Dict[str, bool] = {}
    remove_ids: Set[str] = set()

    for _, by_folder in buckets.items():
        has_categorized = any(folder_id is not None for folder_id in by_folder.keys())

        for folder_id, items in by_folder.items():
            if has_categorized and folder_id is None:
                for _, rec in items:
                    rid = str(rec.get("id") or "")
                    if rid:
                        remove_ids.add(rid)
                continue

            keep = _choose_latest(items)
            keep_id = str(keep.get("id") or "")
            if keep_id:
                keep_ids.add(keep_id)

            pinned_final = any(bool(rec.get("pinned")) for _, rec in items)
            if keep_id:
                pinned_by_keep_id[keep_id] = bool(pinned_final)

            for _, rec in items:
                rid = str(rec.get("id") or "")
                if rid and rid != keep_id:
                    remove_ids.add(rid)

    pinned_changed = any(
        bool(rec.get("pinned")) != bool(pinned_by_keep_id[rid])
        for _, rec in indexed
        for rid in [str(rec.get("id") or "")]
        if rid and rid in pinned_by_keep_id
    )
    changed = bool(remove_ids) or pinned_changed
    if not changed and len(indexed) == len(history):
        return DedupeResult(
            history=list(history),
            removed_ids=set(),
            removed_image_filenames=[],
            changed=False,
        )

    still_used_filenames: Set[str] = set()
    removed_image_filenames: List[str] = []

    new_history: List[Record] = []
    for _, rec in indexed:
        rid = str(rec.get("id") or "")
        if rid and rid in remove_ids:
            if _is_image_record(rec):
                fname = str(rec.get("content") or "")
                if fname:
                    removed_image_filenames.append(fname)
            continue

        if rid and rid in keep_ids:
            target_pinned = bool(pinned_by_keep_id.get(rid, rec.get("pinned")))
            if bool(rec.get("pinned")) != target_pinned:
                updated = dict(rec)
                updated["pinned"] = target_pinned
                out_rec = updated
            else:
                out_rec = rec
            if _is_image_record(out_rec):
                fname = str(out_rec.get("content") or "")
                if fname:
                    still_used_filenames.add(fname)
            new_history.append(out_rec)
            continue

        # 既不在 keep_ids 也不在 remove_ids：属于未参与去重的记录（例如未知类型、缺 id 等）
        if _is_image_record(rec):
            fname = str(rec.get("content") or "")
            if fname:
                still_used_filenames.add(fname)
        new_history.append(rec)

    safe_removed: List[str] = []
    for fname in removed_image_filenames:
        if fname and fname not in still_used_filenames:
            safe_removed.append(fname)

    return DedupeResult(
        history=new_history,
        removed_ids=remove_ids,
        removed_image_filenames=safe_removed,
        changed=changed,
    )


@dataclass(frozen=True)
class ApplyEventResult:
    history: List[Record]
    created_ids: List[str]
    updated_ids: List[str]
    removed_ids: Set[str]
    removed_image_filenames: List[str]
    created_image_filename: Optional[str]
    changed: bool


def apply_new_text(
    history: List[Record],
    *,
    content: str,
    now_ts: str,
    uuid_fn: Callable[[], str],
) -> ApplyEventResult:
    """
    新文本事件（不跨文件夹去重）：
    - 若该文本已存在于任意已分类文件夹：同步更新这些文件夹里对应条目的 timestamp，并删除未分类(None)里的同内容记录
    - 若只存在于未分类：仅更新未分类那条（同一文件夹内只留最新一条）
    - 若完全不存在：新增一条未分类记录
    - pinned 合并：仅在“同一文件夹内的重复项”做 OR 合并（不跨文件夹）
    """
    indexed = list(_iter_records(history))
    matches = [(i, r) for i, r in indexed if _is_text_record(r) and str(r.get("content")) == content]

    if not matches:
        new_id = str(uuid_fn())
        record: Record = {
            "id": new_id,
            "timestamp": now_ts,
            "content": content,
            "type": "text",
            "pinned": False,
            "folder_id": None,
        }
        return ApplyEventResult(
            history=[r for _, r in indexed] + [record],
            created_ids=[new_id],
            updated_ids=[],
            removed_ids=set(),
            removed_image_filenames=[],
            created_image_filename=None,
            changed=True,
        )

    categorized_folders = {r.get("folder_id") for _, r in matches if r.get("folder_id") is not None}
    if categorized_folders:
        target_folders = sorted((fid for fid in categorized_folders if fid is not None), key=lambda x: str(x))
        remove_uncategorized_ids = {str(r.get("id") or "") for _, r in matches if r.get("folder_id") is None}
    else:
        target_folders = [None]
        remove_uncategorized_ids = set()

    by_folder: Dict[Optional[str], List[Tuple[int, Record]]] = {}
    for i, r in matches:
        by_folder.setdefault(r.get("folder_id"), []).append((i, r))

    moved_ids: Set[str] = set()
    updated_ids: List[str] = []
    removed_ids: Set[str] = {rid for rid in remove_uncategorized_ids if rid}
    moved_records: List[Record] = []

    for folder_id in target_folders:
        items = by_folder.get(folder_id, [])
        if not items:
            continue
        keep = _choose_latest(items)
        keep_id = str(keep.get("id") or "")
        if not keep_id:
            continue

        pinned_final = any(bool(rec.get("pinned")) for _, rec in items)
        for _, rec in items:
            rid = str(rec.get("id") or "")
            if rid and rid != keep_id:
                removed_ids.add(rid)

        updated = dict(keep)
        updated["timestamp"] = now_ts
        updated["content"] = content
        updated["type"] = "text"
        updated["folder_id"] = folder_id
        updated["pinned"] = bool(pinned_final)
        moved_records.append(updated)
        moved_ids.add(keep_id)
        updated_ids.append(keep_id)

    new_history: List[Record] = []
    for _, rec in indexed:
        rid = str(rec.get("id") or "")
        if rid and (rid in removed_ids or rid in moved_ids):
            continue
        new_history.append(rec)
    new_history.extend(moved_records)

    return ApplyEventResult(
        history=new_history,
        created_ids=[],
        updated_ids=updated_ids,
        removed_ids=removed_ids,
        removed_image_filenames=[],
        created_image_filename=None,
        changed=True,
    )


def apply_new_image_hash(
    history: List[Record],
    *,
    image_hash: str,
    now_ts: str,
    uuid_fn: Callable[[], str],
) -> ApplyEventResult:
    """
    新图片事件（不跨文件夹去重，依据 image_hash）：
    - 若该图片已存在于任意已分类文件夹：同步更新这些文件夹里对应条目的 timestamp，并删除未分类(None)里的同图记录
    - 若只存在于未分类：仅更新未分类那条（同一文件夹内只留最新一条）
    - 若完全不存在：新增一条未分类图片记录（返回 created_image_filename 供上层保存文件）
    - pinned 合并：仅在“同一文件夹内的重复项”做 OR 合并（不跨文件夹）
    """
    indexed = list(_iter_records(history))
    matches = [(i, r) for i, r in indexed if _is_image_record(r) and str(r.get("image_hash") or "") == image_hash]

    if not matches:
        new_id = str(uuid_fn())
        img_filename = f"{new_id}.png"
        record: Record = {
            "id": new_id,
            "timestamp": now_ts,
            "content": img_filename,
            "type": "image",
            "pinned": False,
            "folder_id": None,
            "image_hash": image_hash,
        }
        return ApplyEventResult(
            history=[r for _, r in indexed] + [record],
            created_ids=[new_id],
            updated_ids=[],
            removed_ids=set(),
            removed_image_filenames=[],
            created_image_filename=img_filename,
            changed=True,
        )

    categorized_folders = {r.get("folder_id") for _, r in matches if r.get("folder_id") is not None}
    if categorized_folders:
        target_folders = sorted((fid for fid in categorized_folders if fid is not None), key=lambda x: str(x))
        remove_uncategorized_ids = {str(r.get("id") or "") for _, r in matches if r.get("folder_id") is None}
    else:
        target_folders = [None]
        remove_uncategorized_ids = set()

    by_folder: Dict[Optional[str], List[Tuple[int, Record]]] = {}
    for i, r in matches:
        by_folder.setdefault(r.get("folder_id"), []).append((i, r))

    moved_ids: Set[str] = set()
    updated_ids: List[str] = []
    removed_ids: Set[str] = {rid for rid in remove_uncategorized_ids if rid}
    moved_records: List[Record] = []
    removed_image_filenames: List[str] = []

    for folder_id in target_folders:
        items = by_folder.get(folder_id, [])
        if not items:
            continue
        keep = _choose_latest(items)
        keep_id = str(keep.get("id") or "")
        if not keep_id:
            continue

        pinned_final = any(bool(rec.get("pinned")) for _, rec in items)
        for _, rec in items:
            rid = str(rec.get("id") or "")
            if rid and rid != keep_id:
                removed_ids.add(rid)

        updated = dict(keep)
        updated["timestamp"] = now_ts
        updated["type"] = "image"
        updated["folder_id"] = folder_id
        updated["pinned"] = bool(pinned_final)
        updated["image_hash"] = image_hash
        moved_records.append(updated)
        moved_ids.add(keep_id)
        updated_ids.append(keep_id)

    # 单次遍历完成过滤、被移除图片收集与仍在用文件名统计
    still_used_filenames: Set[str] = {
        str(r.get("content") or "")
        for r in moved_records
        if _is_image_record(r) and r.get("content")
    }
    new_history: List[Record] = []
    for _, rec in indexed:
        rid = str(rec.get("id") or "")
        if rid and rid in removed_ids:
            if _is_image_record(rec):
                fname = str(rec.get("content") or "")
                if fname:
                    removed_image_filenames.append(fname)
            continue
        if rid and rid in moved_ids:
            continue
        if _is_image_record(rec):
            fname = str(rec.get("content") or "")
            if fname:
                still_used_filenames.add(fname)
        new_history.append(rec)
    new_history.extend(moved_records)

    removed_image_filenames = [
        fname for fname in removed_image_filenames if fname not in still_used_filenames
    ]

    return ApplyEventResult(
        history=new_history,
        created_ids=[],
        updated_ids=updated_ids,
        removed_ids=removed_ids,
        removed_image_filenames=removed_image_filenames,
        created_image_filename=None,
        changed=True,
    )

