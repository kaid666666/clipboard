import json

import pytest

import settings_store


def test_missing_settings_use_defaults(tmp_path):
    settings, migrated = settings_store.load_settings(tmp_path / "missing.json")

    assert settings == settings_store.DEFAULT_SETTINGS
    assert migrated is False


def test_normalize_settings_clamps_size_and_theme():
    settings, migrated = settings_store.normalize_settings(
        {"theme": "invalid", "window_size": [100, 99999], "extra": True}
    )

    assert settings == {
        "theme": "light",
        "window_size": [820, 4320],
        "tray_tip_shown": False,
    }
    assert migrated is True


def test_normalize_settings_keeps_valid_values():
    settings, migrated = settings_store.normalize_settings(
        {"theme": "dark", "window_size": [1200, 700], "tray_tip_shown": True}
    )

    assert settings == {
        "theme": "dark",
        "window_size": [1200, 700],
        "tray_tip_shown": True,
    }
    assert migrated is False


def test_load_settings_rejects_invalid_json_root(tmp_path):
    path = tmp_path / "settings.json"
    path.write_text("[]", encoding="utf-8")

    with pytest.raises(ValueError, match="JSON 对象"):
        settings_store.load_settings(path)


def test_save_settings_writes_normalized_json(tmp_path):
    path = tmp_path / "settings.json"

    settings_store.save_settings(
        path,
        {"theme": "dark", "window_size": [1000, 600], "tray_tip_shown": True},
    )

    assert json.loads(path.read_text(encoding="utf-8")) == {
        "theme": "dark",
        "window_size": [1000, 600],
        "tray_tip_shown": True,
    }


def test_normalize_settings_handles_non_sequence_size():
    settings, migrated = settings_store.normalize_settings(
        {"theme": "light", "window_size": 123}
    )

    assert settings == settings_store.DEFAULT_SETTINGS
    assert migrated is True

