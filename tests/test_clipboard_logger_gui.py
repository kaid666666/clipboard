import hashlib
import queue
from collections import deque
from types import MethodType

import clipboard_logger_gui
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


def test_image_ingest_queue_preserves_clipboard_order():
    started = []
    app = type("App", (), {})()
    app._pending_image_ingests = deque()
    app._image_ingest_active = False
    app._start_background_image_ingest = lambda data: started.append(data)
    app._start_next_image_ingest = MethodType(
        ClipboardLoggerApp._start_next_image_ingest,
        app,
    )
    app._set_status_suffix = lambda _text: None

    ClipboardLoggerApp._queue_image_ingest(app, b"first")
    ClipboardLoggerApp._queue_image_ingest(app, b"second")

    assert started == [b"first"]
    assert list(app._pending_image_ingests) == [b"second"]

    ClipboardLoggerApp._finish_image_ingest(app)

    assert started == [b"first", b"second"]
    assert app._image_ingest_active is True


def test_stale_full_dedup_result_is_ignored():
    app = type("App", (), {})()
    app._full_dedup_generation = 2
    app.clipboard_history = [{"id": "current"}]

    ClipboardLoggerApp._apply_full_dedup_result(
        app,
        {"generation": 1, "history": [{"id": "stale"}]},
    )

    assert app.clipboard_history == [{"id": "current"}]


def test_full_dedup_retry_only_runs_for_current_generation():
    started = []
    app = type("App", (), {})()
    app._full_dedup_generation = 3
    app._start_background_full_dedup = lambda *, reason: started.append(reason)

    ClipboardLoggerApp._retry_full_dedup(app, 2, "stale")
    ClipboardLoggerApp._retry_full_dedup(app, 3, "current")

    assert started == ["current"]


def test_quit_waits_until_image_ingest_finishes():
    scheduled = []
    calls = []
    root = type("Root", (), {})()
    root.after = lambda delay, callback: scheduled.append((delay, callback))
    root.quit = lambda: calls.append("quit")

    app = type("App", (), {})()
    app.root = root
    app.monitoring_thread = None
    app._image_ingest_active = True
    app._pending_image_ingests = deque()
    app._event_queue = queue.Queue()
    app._quit_deadline = float("inf")
    app._try_finalize_quit = MethodType(ClipboardLoggerApp._try_finalize_quit, app)
    app._dedupe_all_sync = lambda *, reason: calls.append(reason)
    app.save_log = lambda *, immediate: calls.append(("save", immediate))
    app.tray_icon = None

    ClipboardLoggerApp._try_finalize_quit(app)

    assert calls == []
    assert scheduled[0][0] == 100

    app._image_ingest_active = False
    scheduled.pop(0)[1]()

    assert calls == ["退出自检", ("save", True), "quit"]


def test_full_dedup_jobs_are_tagged_with_increasing_generation(monkeypatch, tmp_path):
    events = []

    class ImmediateThread:
        def __init__(self, *, target, daemon):
            self.target = target

        def start(self):
            self.target()

    monkeypatch.setattr(clipboard_logger_gui.threading, "Thread", ImmediateThread)
    app = type("App", (), {})()
    app._full_dedup_generation = 0
    app._history_revision = 0
    app.images_dir = str(tmp_path)
    app.clipboard_history = []
    app._set_status_suffix = lambda text: None
    app._enqueue_event = lambda event_type, **payload: events.append(
        {"type": event_type, **payload}
    )

    ClipboardLoggerApp._start_background_full_dedup(app, reason="first")
    ClipboardLoggerApp._start_background_full_dedup(app, reason="second")

    apply_events = [event for event in events if event["type"] == "full_dedup_apply"]
    assert [event["generation"] for event in apply_events] == [1, 2]
    assert app._full_dedup_generation == 2


def test_quit_timeout_forces_final_save():
    scheduled = []
    calls = []
    root = type("Root", (), {})()
    root.after = lambda delay, callback: scheduled.append((delay, callback))
    root.quit = lambda: calls.append("quit")

    app = type("App", (), {})()
    app.root = root
    app.monitoring_thread = None
    app._image_ingest_active = True
    app._pending_image_ingests = deque([b"pending"])
    app._event_queue = queue.Queue()
    app._quit_deadline = 0.0
    app._dedupe_all_sync = lambda *, reason: calls.append(reason)
    app.save_log = lambda *, immediate: calls.append(("save", immediate))
    app.tray_icon = None
    app._set_status_suffix = lambda text: calls.append(text)

    ClipboardLoggerApp._try_finalize_quit(app)

    assert scheduled == []
    assert calls == [
        "后台任务超时，正在安全退出…",
        "退出自检",
        ("save", True),
        "quit",
    ]


def test_gui_image_cleanup_respects_remaining_history(tmp_path):
    images = tmp_path / "images"
    images.mkdir()
    used = images / "used.png"
    unused = images / "unused.png"
    used.write_bytes(b"used")
    unused.write_bytes(b"unused")

    app = type("App", (), {})()
    app.images_dir = str(images)
    app.clipboard_history = [
        {"type": "image", "content": "used.png"},
    ]
    app.thumbnail_cache = {
        str(used.resolve()): object(),
        str(unused.resolve()): object(),
    }

    ClipboardLoggerApp._cleanup_removed_image_files(
        app,
        ["used.png", "unused.png"],
    )

    assert used.exists()
    assert not unused.exists()
    assert str(used.resolve()) in app.thumbnail_cache
    assert str(unused.resolve()) not in app.thumbnail_cache

