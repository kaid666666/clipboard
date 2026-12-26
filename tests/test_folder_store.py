import json

import pytest

import folder_store


def _uuid_gen(values):
    iterator = iter(values)
    return lambda: next(iterator)


def test_missing_folder_file_creates_default(tmp_path):
    folders, migrated = folder_store.load_folders(
        tmp_path / "missing.json",
        uuid_fn=_uuid_gen(["default-id"]),
    )

    assert folders == [{"id": "default-id", "name": "默认"}]
    assert migrated is True


def test_normalize_folders_migrates_old_and_invalid_items():
    loaded = [
        " 工作 ",
        {"id": "keep", "name": " 临时 "},
        {"id": "keep", "name": "重复"},
        {"id": "", "name": ""},
        None,
    ]

    folders, migrated = folder_store.normalize_folders(
        loaded,
        uuid_fn=_uuid_gen(["old-id", "generated-id"]),
    )

    assert migrated is True
    assert folders == [
        {"id": "old-id", "name": "工作"},
        {"id": "keep", "name": "临时"},
        {"id": "generated-id", "name": "未命名"},
    ]


def test_normalize_folders_rejects_non_array_root():
    with pytest.raises(ValueError, match="JSON 数组"):
        folder_store.normalize_folders({"id": "wrong"})


def test_save_and_load_folders_round_trip(tmp_path):
    path = tmp_path / "folders.json"
    folders = [{"id": "1", "name": "工作"}]

    folder_store.save_folders(path, folders)
    loaded, migrated = folder_store.load_folders(path)

    assert json.loads(path.read_text(encoding="utf-8")) == folders
    assert loaded == folders
    assert migrated is False


def test_normalize_folders_marks_trimmed_values_for_resave():
    folders, migrated = folder_store.normalize_folders(
        [{"id": 123, "name": " 工作 "}],
    )

    assert folders == [{"id": "123", "name": "工作"}]
    assert migrated is True


def test_load_folders_rejects_malformed_json(tmp_path):
    path = tmp_path / "folders.json"
    path.write_text("{broken", encoding="utf-8")

    with pytest.raises(json.JSONDecodeError):
        folder_store.load_folders(path)

