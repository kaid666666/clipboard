import hashlib

from clipboard_logger_gui import ClipboardLoggerApp


def test_hash_image_uses_stable_sha256_digest():
    payload = b"clipboard-image"

    assert ClipboardLoggerApp._hash_image(None, payload) == hashlib.sha256(payload).digest()
    assert ClipboardLoggerApp._hash_image(None, b"") is None


def test_gui_save_log_uses_atomic_store(tmp_path):
    app = type("App", (), {})()
    app._save_log_after_id = "scheduled"
    app.log_file = str(tmp_path / "history.json")
    app.clipboard_history = [{"id": "1", "content": "保存"}]

    ClipboardLoggerApp._write_log_file_atomic(app)

    assert app._save_log_after_id is None
    assert "保存" in (tmp_path / "history.json").read_text(encoding="utf-8")


def test_gui_load_log_applies_migration_and_schedules_save(tmp_path):
    path = tmp_path / "history.json"
    path.write_text('[{"id": "1", "content": "legacy"}]', encoding="utf-8")
    calls = []
    app = type("App", (), {})()
    app.log_file = str(path)
    app.clipboard_history = []
    app.root = None
    app.refresh_tree_view = lambda **kwargs: calls.append(("tree", kwargs))
    app.refresh_folder_list = lambda **kwargs: calls.append(("folders", kwargs))
    app._bump_history_revision = lambda: calls.append(("revision", {}))
    app.save_log = lambda: calls.append(("save", {}))

    ClipboardLoggerApp.load_log(app)

    assert app.clipboard_history[0]["type"] == "text"
    assert [name for name, _ in calls] == ["tree", "folders", "revision", "save"]

