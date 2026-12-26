import json

import pytest

import history_store


def _uuid_gen(values):
    iterator = iter(values)
    return lambda: next(iterator)


def test_load_missing_history_returns_empty(tmp_path):
    assert history_store.load_history(tmp_path / "missing.json") == ([], False)


def test_normalize_history_migrates_defaults_ids_and_blank_records():
    loaded = [
        {"id": "same", "content": "保留"},
        {"id": "same", "content": "重复 ID", "type": "text"},
        {"content": "\u200b\ufeff", "type": "text"},
        "invalid",
    ]

    history, migrated = history_store.normalize_history(
        loaded,
        uuid_fn=_uuid_gen(["replacement"]),
    )

    assert migrated is True
    assert [record["id"] for record in history] == ["same", "replacement"]
    assert history[0]["type"] == "text"
    assert history[0]["pinned"] is False
    assert history[0]["folder_id"] is None
    assert loaded[0] == {"id": "same", "content": "保留"}


def test_normalize_history_rejects_non_array_root():
    with pytest.raises(ValueError, match="JSON 数组"):
        history_store.normalize_history({"content": "wrong root"})


def test_save_json_atomic_writes_unicode_and_removes_temp(tmp_path):
    path = tmp_path / "history.json"
    value = [{"id": "1", "content": "中文"}]

    history_store.save_json_atomic(path, value)

    assert json.loads(path.read_text(encoding="utf-8")) == value
    assert not (tmp_path / "history.json.tmp").exists()


def test_failed_atomic_save_keeps_existing_file(tmp_path):
    path = tmp_path / "history.json"
    path.write_text('[{"id": "old"}]', encoding="utf-8")

    with pytest.raises(TypeError):
        history_store.save_json_atomic(path, [{"bad": object()}])

    assert json.loads(path.read_text(encoding="utf-8")) == [{"id": "old"}]
    assert not (tmp_path / "history.json.tmp").exists()


def test_load_history_rejects_malformed_json(tmp_path):
    path = tmp_path / "history.json"
    path.write_text("{broken", encoding="utf-8")

    with pytest.raises(json.JSONDecodeError):
        history_store.load_history(path)

