import dedupe_rules


def _uuid_gen(values):
    it = iter(values)
    return lambda: next(it)


def test_apply_new_text_sync_updates_categorized_and_removes_uncategorized():
    now_ts = "2026-01-26 12:00:00"
    content = "SAME"
    history = [
        # work folder duplicates: pinned should OR within folder, keep latest by timestamp
        {"id": "w1", "timestamp": "2026-01-01 00:00:00", "content": content, "type": "text", "pinned": True, "folder_id": "work"},
        {"id": "w2", "timestamp": "2026-01-02 00:00:00", "content": content, "type": "text", "pinned": False, "folder_id": "work"},
        # temp folder single
        {"id": "t1", "timestamp": "2026-01-03 00:00:00", "content": content, "type": "text", "pinned": False, "folder_id": "temp"},
        # uncategorized copy must be removed if any categorized exists
        {"id": "n1", "timestamp": "2026-01-04 00:00:00", "content": content, "type": "text", "pinned": True, "folder_id": None},
        # unrelated record preserved
        {"id": "x1", "timestamp": "2026-01-05 00:00:00", "content": "OTHER", "type": "text", "pinned": False, "folder_id": None},
    ]

    res = dedupe_rules.apply_new_text(
        history, content=content, now_ts=now_ts, uuid_fn=_uuid_gen(["new1"])
    )
    new_history = res.history

    assert res.changed is True
    assert "w1" in res.removed_ids
    assert "n1" in res.removed_ids
    assert "w2" in res.updated_ids
    assert "t1" in res.updated_ids

    # one per categorized folder, none in uncategorized
    assert sum(1 for r in new_history if r.get("type") == "text" and r.get("content") == content and r.get("folder_id") == "work") == 1
    assert sum(1 for r in new_history if r.get("type") == "text" and r.get("content") == content and r.get("folder_id") == "temp") == 1
    assert sum(1 for r in new_history if r.get("type") == "text" and r.get("content") == content and r.get("folder_id") is None) == 0

    work = next(r for r in new_history if r.get("content") == content and r.get("folder_id") == "work")
    temp = next(r for r in new_history if r.get("content") == content and r.get("folder_id") == "temp")
    assert work["timestamp"] == now_ts
    assert temp["timestamp"] == now_ts
    assert work["pinned"] is True  # OR within work folder duplicates
    assert temp["pinned"] is False


def test_apply_new_text_only_uncategorized_updates_single_record():
    now_ts = "2026-01-26 12:00:00"
    content = "ONLY_NONE"
    history = [
        {"id": "n1", "timestamp": "2026-01-01 00:00:00", "content": content, "type": "text", "pinned": True, "folder_id": None},
        {"id": "n2", "timestamp": "2026-01-02 00:00:00", "content": content, "type": "text", "pinned": False, "folder_id": None},
    ]
    res = dedupe_rules.apply_new_text(
        history, content=content, now_ts=now_ts, uuid_fn=_uuid_gen(["new1"])
    )
    new_history = res.history

    assert sum(1 for r in new_history if r.get("content") == content and r.get("folder_id") is None) == 1
    kept = next(r for r in new_history if r.get("content") == content and r.get("folder_id") is None)
    assert kept["timestamp"] == now_ts
    assert kept["pinned"] is True  # OR within folder


def test_apply_new_text_first_time_creates_uncategorized_record():
    now_ts = "2026-01-26 12:00:00"
    content = "NEW"
    history = [
        {"id": "x1", "timestamp": "2026-01-01 00:00:00", "content": "OTHER", "type": "text", "pinned": False, "folder_id": "work"},
    ]
    res = dedupe_rules.apply_new_text(
        history, content=content, now_ts=now_ts, uuid_fn=_uuid_gen(["id-new"])
    )
    new_history = res.history

    assert res.created_ids == ["id-new"]
    created = next(r for r in new_history if r.get("id") == "id-new")
    assert created["folder_id"] is None
    assert created["timestamp"] == now_ts
    assert created["content"] == content


def test_apply_new_image_hash_sync_updates_and_removes_uncategorized():
    now_ts = "2026-01-26 12:00:00"
    image_hash = "hash123"
    history = [
        {"id": "w1", "timestamp": "2026-01-01 00:00:00", "content": "w1.png", "type": "image", "pinned": True, "folder_id": "work", "image_hash": image_hash},
        {"id": "w2", "timestamp": "2026-01-02 00:00:00", "content": "w2.png", "type": "image", "pinned": False, "folder_id": "work", "image_hash": image_hash},
        {"id": "t1", "timestamp": "2026-01-03 00:00:00", "content": "t1.png", "type": "image", "pinned": False, "folder_id": "temp", "image_hash": image_hash},
        {"id": "n1", "timestamp": "2026-01-04 00:00:00", "content": "n1.png", "type": "image", "pinned": False, "folder_id": None, "image_hash": image_hash},
    ]
    res = dedupe_rules.apply_new_image_hash(
        history, image_hash=image_hash, now_ts=now_ts, uuid_fn=_uuid_gen(["img-new"])
    )
    new_history = res.history

    assert sum(1 for r in new_history if r.get("type") == "image" and r.get("image_hash") == image_hash and r.get("folder_id") == "work") == 1
    assert sum(1 for r in new_history if r.get("type") == "image" and r.get("image_hash") == image_hash and r.get("folder_id") == "temp") == 1
    assert sum(1 for r in new_history if r.get("type") == "image" and r.get("image_hash") == image_hash and r.get("folder_id") is None) == 0

    work = next(r for r in new_history if r.get("type") == "image" and r.get("folder_id") == "work")
    temp = next(r for r in new_history if r.get("type") == "image" and r.get("folder_id") == "temp")
    assert work["timestamp"] == now_ts
    assert temp["timestamp"] == now_ts
    assert work["pinned"] is True
    assert temp["pinned"] is False

    # removed image files should include n1.png and w1.png (w2.png kept)
    assert "n1.png" in res.removed_image_filenames
    assert "w1.png" in res.removed_image_filenames
    assert "w2.png" not in res.removed_image_filenames


def test_dedupe_all_keeps_latest_per_folder_and_drops_uncategorized_if_categorized_exists():
    content = "SAME"
    history = [
        {"id": "w1", "timestamp": "2026-01-01 00:00:00", "content": content, "type": "text", "pinned": True, "folder_id": "work"},
        {"id": "w2", "timestamp": "2026-01-02 00:00:00", "content": content, "type": "text", "pinned": False, "folder_id": "work"},
        {"id": "n1", "timestamp": "2026-01-03 00:00:00", "content": content, "type": "text", "pinned": False, "folder_id": None},
        {"id": "s1", "timestamp": "2026-01-04 00:00:00", "content": "SAME ", "type": "text", "pinned": False, "folder_id": "work"},
    ]

    res = dedupe_rules.dedupe_all(history)
    new_history = res.history

    # within work, keep w2; pinned OR within folder => pinned True on w2
    kept = next(r for r in new_history if r.get("id") == "w2")
    assert kept["pinned"] is True
    assert all(r.get("id") != "w1" for r in new_history)

    # uncategorized removed because categorized exists for SAME
    assert all(not (r.get("folder_id") is None and r.get("content") == content) for r in new_history)

    # exact-match rule: "SAME " remains (not normalized)
    assert any(r.get("content") == "SAME " for r in new_history)


def test_dedupe_all_preserves_dict_record_without_id():
    record = {
        "timestamp": "2026-01-01 00:00:00",
        "content": "legacy",
        "type": "unknown",
    }

    result = dedupe_rules.dedupe_all([record])

    assert result.history == [record]
    assert result.changed is False


def test_apply_new_image_hash_does_not_delete_filename_still_in_use():
    image_hash = "same-hash"
    history = [
        {
            "id": "categorized",
            "timestamp": "2026-01-02 00:00:00",
            "content": "kept.png",
            "type": "image",
            "folder_id": "work",
            "image_hash": image_hash,
        },
        {
            "id": "uncategorized",
            "timestamp": "2026-01-01 00:00:00",
            "content": "shared.png",
            "type": "image",
            "folder_id": None,
            "image_hash": image_hash,
        },
        {
            "id": "other",
            "timestamp": "2026-01-03 00:00:00",
            "content": "shared.png",
            "type": "image",
            "folder_id": None,
            "image_hash": "other-hash",
        },
    ]

    result = dedupe_rules.apply_new_image_hash(
        history,
        image_hash=image_hash,
        now_ts="2026-01-26 12:00:00",
        uuid_fn=_uuid_gen(["unused"]),
    )

    assert "uncategorized" in result.removed_ids
    assert "shared.png" not in result.removed_image_filenames
    assert any(record.get("id") == "other" for record in result.history)


def test_dedupe_all_noop_reuses_untouched_records():
    r1 = {"id": "1", "timestamp": "2026-01-01 00:00:00", "content": "A", "type": "text", "pinned": False, "folder_id": None}
    r2 = {"id": "2", "timestamp": "2026-01-02 00:00:00", "content": "B", "type": "text", "pinned": True, "folder_id": "work"}
    history = [r1, r2]

    result = dedupe_rules.dedupe_all(history)

    assert result.changed is False
    assert result.history == history
    assert result.history[0] is r1
    assert result.history[1] is r2

