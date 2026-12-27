import hashlib
import queue
from collections import deque
from types import MethodType

import pytest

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
    app._save_ui_settings = lambda: None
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
    app._save_ui_settings = lambda: None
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


def test_save_ui_settings_persists_theme_and_window_size(tmp_path):
    app = type("App", (), {})()
    app.settings_file = str(tmp_path / "settings.json")
    app.current_theme = "dark"
    app._last_window_size = (1280, 720)
    app.ui_settings = {"tray_tip_shown": True}

    ClipboardLoggerApp._save_ui_settings(app)

    assert '"theme": "dark"' in (tmp_path / "settings.json").read_text(encoding="utf-8")
    assert '1280' in (tmp_path / "settings.json").read_text(encoding="utf-8")
    assert '"tray_tip_shown": true' in (
        tmp_path / "settings.json"
    ).read_text(encoding="utf-8")


def test_close_shows_tray_tip_only_once(monkeypatch):
    messages = []
    saves = []
    app = type("App", (), {})()
    app.root = type("Root", (), {"withdraw": lambda self: None})()
    app.ui_settings = {"tray_tip_shown": False}
    app._save_ui_settings = lambda: saves.append(True)
    monkeypatch.setattr(
        clipboard_logger_gui.messagebox,
        "showinfo",
        lambda *args, **kwargs: messages.append(args[1]),
    )

    ClipboardLoggerApp.on_closing(app)
    ClipboardLoggerApp.on_closing(app)

    assert app.ui_settings["tray_tip_shown"] is True
    assert len(messages) == 1
    assert "系统托盘" in messages[0]
    assert len(saves) == 2


def test_main_window_copy_uses_status_feedback_without_modal(monkeypatch):
    copied = []
    dialogs = []
    app = type("App", (), {})()
    app.root = object()
    app.statusbar = type(
        "Status",
        (),
        {"config": lambda self, **kwargs: copied.append(kwargs["text"])},
    )()
    monkeypatch.setattr(clipboard_logger_gui.pyperclip, "copy", lambda value: copied.append(value))
    monkeypatch.setattr(
        clipboard_logger_gui.messagebox,
        "showinfo",
        lambda *args, **kwargs: dialogs.append((args, kwargs)),
    )

    ClipboardLoggerApp.copy_to_clipboard(app, "content", show_message=False)

    assert copied == ["content", "内容已复制到剪贴板"]
    assert dialogs == []


def test_right_click_only_opens_menu_and_never_deletes_directly():
    calls = []
    tree = type("Tree", (), {})()
    tree.identify_row = lambda y: "record-1"
    tree.selection_set = lambda row_id: calls.append(("select", row_id))
    tree.focus = lambda row_id: calls.append(("focus", row_id))

    app = type("App", (), {})()
    app.tree = tree
    app._update_pin_ui = lambda: calls.append(("update", None))
    app._show_context_menu_now = lambda x, y: calls.append(("menu", (x, y)))
    app._hide_context_menu = lambda: calls.append(("hide", None))
    app._delete_record_by_id = lambda *args, **kwargs: calls.append(("delete", args))
    event = type("Event", (), {"x_root": 10, "y_root": 20, "y": 5})()

    result = ClipboardLoggerApp.show_context_menu(app, event)

    assert result == "break"
    assert not any(name == "delete" for name, _ in calls)
    assert ("menu", (10, 20)) in calls


def test_empty_history_shows_guidance_and_disables_clear():
    class Widget:
        def __init__(self):
            self.options = {}
            self.placed = False

        def configure(self, **kwargs):
            self.options.update(kwargs)

        def place(self, **kwargs):
            self.placed = True

        def place_forget(self):
            self.placed = False

    app = type("App", (), {})()
    app.clipboard_history = []
    app.current_folder_id = None
    app.tree_summary_label = Widget()
    app.empty_state_label = Widget()
    app.clear_button = Widget()
    app._get_filter_query = lambda: ""
    app.only_pinned_var = type("Var", (), {"get": lambda self: False})()
    app._update_header_status = lambda: None

    ClipboardLoggerApp._update_tree_overview(app, 0)

    assert app.tree_summary_label.options["text"] == "全部：显示 0 / 共 0 条"
    assert "开始监控" in app.empty_state_label.options["text"]
    assert app.empty_state_label.placed is True
    assert app.clear_button.options["state"] == clipboard_logger_gui.tk.DISABLED


def test_record_action_buttons_are_disabled_without_selection():
    class Button:
        def __init__(self):
            self.options = {}

        def configure(self, **kwargs):
            self.options.update(kwargs)

    menu_states = {}
    app = type("App", (), {})()
    app.tree = type("Tree", (), {"selection": lambda self: ()})()
    app.btn_preview_selected = Button()
    app.btn_copy_selected = Button()
    app.btn_toggle_pin = Button()
    app.btn_delete_selected = Button()
    app.btn_export_selected = Button()
    app._update_selection_context = lambda record=None: None
    app._menu_preview_index = 0
    app._menu_copy_index = 1
    app._menu_pin_index = 2
    app._menu_unpin_index = 3
    app._menu_delete_index = 4
    app.context_menu = type(
        "Menu",
        (),
        {"entryconfig": lambda self, index, **kwargs: menu_states.update({index: kwargs["state"]})},
    )()

    ClipboardLoggerApp._update_pin_ui(app)

    assert app.btn_preview_selected.options["state"] == clipboard_logger_gui.tk.DISABLED
    assert app.btn_delete_selected.options["state"] == clipboard_logger_gui.tk.DISABLED
    assert all(state == clipboard_logger_gui.tk.DISABLED for state in menu_states.values())


def test_folder_actions_only_enable_for_real_folder():
    class Button:
        def __init__(self):
            self.state = None

        def configure(self, **kwargs):
            self.state = kwargs["state"]

    app = type("App", (), {})()
    app.btn_rename_folder = Button()
    app.btn_delete_folder = Button()
    app._get_selected_folder_id = lambda: None

    ClipboardLoggerApp._update_folder_action_ui(app)
    assert app.btn_rename_folder.state == clipboard_logger_gui.tk.DISABLED

    app._get_selected_folder_id = lambda: "work"
    ClipboardLoggerApp._update_folder_action_ui(app)
    assert app.btn_rename_folder.state == clipboard_logger_gui.tk.NORMAL
    assert app.btn_delete_folder.state == clipboard_logger_gui.tk.NORMAL


def test_monitor_button_style_uses_primary_and_danger_colors():
    class Button:
        def __init__(self):
            self.options = {}

        def configure(self, **kwargs):
            self.options.update(kwargs)

    app = type("App", (), {})()
    app.current_theme = "light"
    app.themes = {
        "light": {
            "primary_bg": "blue",
            "primary_hover": "navy",
            "danger_bg": "red",
            "danger_hover": "darkred",
        }
    }
    app.toggle_button = Button()
    app.is_monitoring = False

    ClipboardLoggerApp._apply_monitor_button_style(app)
    assert app.toggle_button.options["bg"] == "blue"

    app.is_monitoring = True
    ClipboardLoggerApp._apply_monitor_button_style(app)
    assert app.toggle_button.options["bg"] == "red"
    assert app.toggle_button.options["fg"] == "#ffffff"


def test_record_type_labels_are_clear_and_stable():
    assert ClipboardLoggerApp._format_record_type({"type": "text"}) == "文本"
    assert ClipboardLoggerApp._format_record_type({"type": "image"}) == "图片"
    assert ClipboardLoggerApp._format_record_type({}) == "文本"


def test_selection_context_summarizes_selected_record():
    class Label:
        def __init__(self):
            self.text = ""

        def configure(self, **kwargs):
            self.text = kwargs["text"]

    app = type("App", (), {})()
    app.selection_context_label = Label()
    app.get_folder_name = lambda folder_id: "工作" if folder_id == "work" else None
    app._format_record_type = ClipboardLoggerApp._format_record_type

    ClipboardLoggerApp._update_selection_context(
        app,
        {
            "type": "image",
            "folder_id": "work",
            "timestamp": "2026-07-13 10:20:30",
        },
    )
    assert app.selection_context_label.text == "已选择 · 图片 · 工作 · 2026-07-13 10:20:30"

    ClipboardLoggerApp._update_selection_context(app)
    assert app.selection_context_label.text == "未选择记录"


def test_record_sorting_keeps_pinned_group_and_changes_time_order():
    class Var:
        def __init__(self, value):
            self.value = value

        def get(self):
            return self.value

    app = type("App", (), {})()
    app.clipboard_history = [
        {"id": "old", "timestamp": "2026-01-01", "pinned": False},
        {"id": "new-pin", "timestamp": "2026-03-01", "pinned": True},
        {"id": "new", "timestamp": "2026-04-01", "pinned": False},
        {"id": "old-pin", "timestamp": "2026-02-01", "pinned": True},
    ]

    app.sort_var = Var("最新优先")
    newest = ClipboardLoggerApp._iter_records_in_view_order(app)
    assert [record["id"] for record in newest] == [
        "new-pin", "old-pin", "new", "old"
    ]

    app.sort_var = Var("最早优先")
    oldest = ClipboardLoggerApp._iter_records_in_view_order(app)
    assert [record["id"] for record in oldest] == [
        "old-pin", "new-pin", "old", "new"
    ]


def test_shortcuts_help_lists_primary_keyboard_actions():
    text = ClipboardLoggerApp._get_shortcuts_text()

    for shortcut in ("Ctrl+F", "Enter", "Ctrl+C", "Ctrl+P", "Delete", "F5", "Ctrl+Q"):
        assert shortcut in text
    assert "拖动记录" in text


def test_scaled_minimum_height_grows_for_high_dpi_and_is_capped():
    class TkApi:
        def __init__(self, scale):
            self.scale = scale

        def call(self, *_args):
            return self.scale

    root = type("Root", (), {"tk": TkApi(96 / 72)})()
    assert ClipboardLoggerApp._scaled_min_window_size(root) == (820, 460)

    root.tk.scale = 2.0
    assert ClipboardLoggerApp._scaled_min_window_size(root) == (820, 690)

    root.tk.scale = 4.0
    assert ClipboardLoggerApp._scaled_min_window_size(root) == (820, 800)


def test_dpi_awareness_is_noop_outside_windows(monkeypatch):
    monkeypatch.setattr(clipboard_logger_gui.sys, "platform", "linux")
    assert clipboard_logger_gui.enable_windows_dpi_awareness() is False


def test_full_dedup_noop_skips_redraw_and_save():
    calls = []
    app = type("App", (), {})()
    app._full_dedup_generation = 4
    app._history_revision = 7
    app.clipboard_history = [{"id": "a", "content": "x"}]
    app._set_status_suffix = lambda text: calls.append(("suffix", text))
    app.refresh_tree_view = lambda **kwargs: calls.append(("tree", kwargs))
    app.save_log = lambda: calls.append(("save", None))

    ClipboardLoggerApp._apply_full_dedup_result(
        app,
        {
            "generation": 4,
            "revision": 7,
            "changed": False,
            "history": [{"id": "a", "content": "x"}],
            "removed_image_files": [],
        },
    )

    assert calls == [("suffix", "")]


def test_record_and_folder_indexes_provide_fast_lookup():
    app = type("App", (), {})()
    app.clipboard_history = [
        {"id": "r1", "content": "alpha"},
        {"id": "r2", "content": "beta"},
    ]
    app.folders = [{"id": "f1", "name": "工作"}, {"id": "f2", "name": "常用"}]

    ClipboardLoggerApp._rebuild_record_index(app)
    ClipboardLoggerApp._rebuild_folder_index(app)

    assert ClipboardLoggerApp.get_record_by_id(app, "r2") == {"id": "r2", "content": "beta"}
    assert ClipboardLoggerApp.get_record_by_id(app, "missing") is None
    assert ClipboardLoggerApp.get_folder_name(app, "f1") == "工作"
    assert ClipboardLoggerApp.get_folder_name(app, "missing") is None


def test_same_timestamp_sorting_preserves_insertion_order():
    class Var:
        def __init__(self, value):
            self.value = value

        def get(self):
            return self.value

    app = type("App", (), {})()
    app.clipboard_history = [
        {"id": "first", "timestamp": "2026-07-15 10:00:00", "pinned": False},
        {"id": "second", "timestamp": "2026-07-15 10:00:00", "pinned": False},
        {"id": "third", "timestamp": "2026-07-15 10:00:00", "pinned": False},
    ]

    app.sort_var = Var("最新优先")
    newest = ClipboardLoggerApp._iter_records_in_view_order(app)
    assert [r["id"] for r in newest] == ["third", "second", "first"]

    app.sort_var = Var("最早优先")
    oldest = ClipboardLoggerApp._iter_records_in_view_order(app)
    assert [r["id"] for r in oldest] == ["first", "second", "third"]


def test_delete_record_by_id_refreshes_tree_overview():
    overview_counts = []
    remaining = ["r2"]

    tree = type("Tree", (), {})()
    tree.delete = lambda rid: None
    tree.get_children = lambda: tuple(remaining)

    app = type("App", (), {})()
    app.root = object()
    app.tree = tree
    app.clipboard_history = [{"id": "r1", "type": "text"}, {"id": "r2", "type": "text"}]
    app.get_record_by_id = lambda rid: {"id": "r1", "type": "text"} if rid == "r1" else None
    app.delete_record = lambda rid: None
    app.refresh_folder_list = lambda **kwargs: None
    app._update_tree_overview = lambda count: overview_counts.append(count)
    app._update_pin_ui = lambda: None

    ClipboardLoggerApp._delete_record_by_id(app, "r1", confirm=False)

    assert overview_counts == [1]


def test_hidden_memory_trim_clears_thumbnails_only_when_hidden(monkeypatch):
    from collections import OrderedDict

    trimmed_ws = []
    cleared_items = []
    monkeypatch.setattr(clipboard_logger_gui, "trim_process_working_set", lambda: trimmed_ws.append(True))

    state = {"value": "normal"}
    app = type("App", (), {})()
    app.root = type("Root", (), {"state": lambda self: state["value"]})()
    app.tree = type(
        "Tree",
        (),
        {
            "get_children": lambda self: ("row1",),
            "item": lambda self, iid, option=None, **kw: (
                "thumb" if option == "image" else cleared_items.append((iid, kw))
            ),
        },
    )()
    app.thumbnail_cache = OrderedDict({"img1.png": object()})
    app._thumbnails_trimmed = False

    # 窗口可见时不回收
    ClipboardLoggerApp._trim_memory_when_hidden(app)
    assert len(app.thumbnail_cache) == 1
    assert app._thumbnails_trimmed is False
    assert trimmed_ws == []

    # 窗口隐藏到托盘后释放缩略图并标记待恢复
    state["value"] = "withdrawn"
    ClipboardLoggerApp._trim_memory_when_hidden(app)
    assert len(app.thumbnail_cache) == 0
    assert app._thumbnails_trimmed is True
    assert cleared_items == [("row1", {"image": ""})]
    assert trimmed_ws == [True]


def test_monitor_clipboard_skips_reads_when_sequence_unchanged(monkeypatch):
    import threading

    reads = []
    stop_event = threading.Event()
    seq_values = iter([42, 42])

    def fake_seq():
        try:
            return next(seq_values)
        except StopIteration:
            stop_event.set()
            return 42

    monkeypatch.setattr(clipboard_logger_gui, "get_clipboard_sequence_number", fake_seq)
    monkeypatch.setattr(clipboard_logger_gui, "CLIPBOARD_POLL_INTERVAL_SECONDS", 0.001)
    monkeypatch.setattr(clipboard_logger_gui.pyperclip, "paste", lambda: reads.append("text"))

    app = type("App", (), {})()
    app.is_monitoring = True
    app._monitor_stop_event = stop_event
    app._last_clipboard_seq = 42
    app.previous_content = None
    app.previous_image_hash = None
    app._get_clipboard_image = lambda: reads.append("image")
    app._enqueue_event = lambda *args, **kwargs: reads.append(("event", args, kwargs))

    ClipboardLoggerApp._monitor_clipboard(app)

    assert reads == []


def test_save_edited_content_only_dedupes_against_text_records(monkeypatch):
    written = []
    app = type("App", (), {})()
    app.clipboard_history = [
        {"id": "img1", "type": "image", "content": "same.png"},
    ]
    app.write_log = lambda content: written.append(content)
    app.statusbar = type("Status", (), {"config": lambda self, **kwargs: None})()
    monkeypatch.setattr(clipboard_logger_gui.messagebox, "showinfo", lambda *a, **kw: None)

    ClipboardLoggerApp.save_edited_content(app, "same.png", object())

    assert written == ["same.png"]


def test_about_text_includes_author_and_github_repo():
    text = ClipboardLoggerApp._get_about_text()

    assert clipboard_logger_gui.APP_VERSION in text
    assert clipboard_logger_gui.APP_AUTHOR == "kaid666666"
    assert clipboard_logger_gui.APP_REPO_URL == "https://github.com/kaid666666/clipboard"
    assert "kaid666666" in text
    assert "https://github.com/kaid666666/clipboard" in text


def test_set_autostart_syncs_var_tray_and_statusbar(monkeypatch):
    calls = []
    status_texts = []
    var_state = {"val": False}

    monkeypatch.setattr(
        clipboard_logger_gui.autostart_store,
        "set_autostart_enabled",
        lambda enabled: (calls.append(("reg", enabled)) or bool(enabled)),
    )

    app = type("App", (), {})()
    app.root = object()
    app.autostart_enabled = False
    app.autostart_var = type("Var", (), {"set": lambda self, v: var_state.update(val=v)})()
    app.tray_icon = type("Tray", (), {"update_menu": lambda self: calls.append(("tray_menu", True))})()
    app.statusbar = type("Status", (), {"config": lambda self, **kw: status_texts.append(kw["text"])})()
    app._render_status_text = lambda text: text

    assert ClipboardLoggerApp.set_autostart(app, True) is True
    assert app.autostart_enabled is True
    assert var_state["val"] is True
    assert ("reg", True) in calls
    assert ("tray_menu", True) in calls
    assert "开启开机自启" in status_texts[-1]

    assert ClipboardLoggerApp.set_autostart(app, False) is False
    assert app.autostart_enabled is False
    assert var_state["val"] is False
    assert "关闭开机自启" in status_texts[-1]


def test_viewport_lazy_thumbnails_restore_after_offscreen_eviction(monkeypatch):
    from collections import OrderedDict

    monkeypatch.setattr(clipboard_logger_gui, "THUMBNAIL_CACHE_MAX_SIZE", 5)
    monkeypatch.setattr(clipboard_logger_gui, "THUMBNAIL_VIEWPORT_BUFFER", 1)

    total_rows = 20
    row_ids = [f"img-{i}" for i in range(total_rows)]
    row_images = {iid: "" for iid in row_ids}
    yview_state = {"range": (0.0, 0.15)}  # 初始视口在前几行

    class FakeTree:
        def get_children(self):
            return tuple(row_ids)

        def yview(self):
            return yview_state["range"]

        def winfo_height(self):
            return 300

        def item(self, iid, option=None, **kw):
            if option == "image":
                return row_images[iid]
            if "image" in kw:
                row_images[iid] = kw["image"]
            return None

    app = type("App", (), {})()
    app.tree = FakeTree()
    app.thumbnail_cache = OrderedDict()
    app._image_row_paths = {iid: f"/tmp/{iid}.png" for iid in row_ids}
    app._path_to_row_ids = {f"/tmp/{iid}.png": {iid} for iid in row_ids}
    app._attached_thumb_rows = set()
    app._thumb_load_after_id = None
    app._get_tree_rowheight = lambda: 54
    app._get_visible_row_slice = MethodType(ClipboardLoggerApp._get_visible_row_slice, app)
    app._evict_offscreen_thumbnails = MethodType(ClipboardLoggerApp._evict_offscreen_thumbnails, app)

    def fake_create(path, *, protected_paths=None):
        if path in app.thumbnail_cache:
            app.thumbnail_cache.move_to_end(path)
            return app.thumbnail_cache[path]
        token = f"photo:{path}"
        app.thumbnail_cache[path] = token
        protected = set(protected_paths or ())
        protected.add(path)
        app._evict_offscreen_thumbnails(protected)
        return token

    app.create_thumbnail = fake_create

    # 1. 顶部视口加载：前 4 行应全部有图，后排尚未解码
    ClipboardLoggerApp._load_visible_thumbnails(app)
    assert row_images["img-0"] == "photo:/tmp/img-0.png"
    assert row_images["img-2"] == "photo:/tmp/img-2.png"
    assert row_images["img-19"] == ""

    # 2. 滚到底部：底部图片加载并淘汰顶部离屏缓存
    yview_state["range"] = (0.85, 1.0)
    ClipboardLoggerApp._load_visible_thumbnails(app)
    assert row_images["img-19"] == "photo:/tmp/img-19.png"
    assert len(app.thumbnail_cache) <= 5
    assert "img-0" not in app._attached_thumb_rows

    # 3. 滚回顶部：顶部前排图片自动恢复显示，不会变空白
    yview_state["range"] = (0.0, 0.15)
    ClipboardLoggerApp._load_visible_thumbnails(app)
    assert row_images["img-0"] == "photo:/tmp/img-0.png"
    assert row_images["img-1"] == "photo:/tmp/img-1.png"
    assert "img-0" in app._attached_thumb_rows


def test_evict_offscreen_thumbnails_never_evicts_protected_visible_paths(monkeypatch):
    from collections import OrderedDict

    monkeypatch.setattr(clipboard_logger_gui, "THUMBNAIL_CACHE_MAX_SIZE", 2)

    app = type("App", (), {})()
    app.tree = None
    app.thumbnail_cache = OrderedDict(
        [("p1.png", "t1"), ("p2.png", "t2"), ("p3.png", "t3")]
    )
    app._path_to_row_ids = {"p1.png": {"r1"}, "p2.png": {"r2"}, "p3.png": {"r3"}}
    app._attached_thumb_rows = {"r1", "r2", "r3"}

    # p1 和 p3 受视口保护，必须只淘汰 p2
    ClipboardLoggerApp._evict_offscreen_thumbnails(app, {"p1.png", "p3.png"})

    assert list(app.thumbnail_cache.keys()) == ["p1.png", "p3.png"]
    assert "r2" not in app._attached_thumb_rows
    assert "r1" in app._attached_thumb_rows
    assert "r3" in app._attached_thumb_rows


def test_hidden_memory_trim_unloads_and_restores_treeview_rows(monkeypatch):
    from collections import OrderedDict

    deleted = []
    refreshes = []
    monkeypatch.setattr(clipboard_logger_gui, "trim_process_working_set", lambda: True)

    class FakeTree:
        def __init__(self):
            self.rows = ["r1", "r2", "r3"]

        def get_children(self):
            return tuple(self.rows)

        def item(self, iid, option=None, **kw):
            return ""

        def selection(self):
            return ("r2",)

        def yview(self):
            return (0.25, 0.75)

        def delete(self, *iids):
            deleted.extend(iids)
            self.rows = [r for r in self.rows if r not in iids]

        def exists(self, iid):
            return iid in ("r1", "r2", "r3")

        def selection_set(self, *iids):
            refreshes.append(("select", iids))

        def focus(self, iid):
            refreshes.append(("focus", iid))

        def yview_moveto(self, pos):
            refreshes.append(("yview", pos))

    app = type("App", (), {})()
    app.root = type("Root", (), {"state": lambda self: "withdrawn"})()
    app.tree = FakeTree()
    app.thumbnail_cache = OrderedDict()
    app._image_row_paths = {"r1": "a.png"}
    app._path_to_row_ids = {"a.png": {"r1"}}
    app._attached_thumb_rows = {"r1"}
    app._thumbnails_trimmed = False
    app._tree_trimmed = False
    app._saved_view_before_trim = None
    app.refresh_folder_list = lambda **kw: refreshes.append(("folders", kw))
    app.refresh_tree_view = lambda **kw: refreshes.append(("tree", kw))
    app._update_pin_ui = lambda: refreshes.append(("pin_ui", None))
    app._schedule_visible_thumbnails = lambda **kw: refreshes.append(("thumbs", kw))

    ClipboardLoggerApp._trim_memory_when_hidden(app)
    assert deleted == ["r1", "r2", "r3"]
    assert app._tree_trimmed is True
    assert app._image_row_paths == {}
    assert app._saved_view_before_trim == (("r2",), (0.25, 0.75))

    ClipboardLoggerApp._restore_trimmed_view_if_needed(app)
    assert app._tree_trimmed is False
    assert ("folders", {"keep_selection": True}) in refreshes
    assert ("tree", {"keep_selection": False, "keep_yview": False}) in refreshes
    assert ("select", ("r2",)) in refreshes
    assert ("yview", 0.25) in refreshes


def test_trim_process_working_set_succeeds_on_windows():
    if clipboard_logger_gui.sys.platform == "win32":
        assert clipboard_logger_gui.trim_process_working_set() is True
    else:
        assert clipboard_logger_gui.trim_process_working_set() is False


def test_paned_sash_drag_uses_clamped_proxy_and_commits_once():
    calls = []

    class FakePaned:
        def identify(self, x, y):
            return (0, "sash") if 520 <= x <= 532 else ""

        def sash_coord(self, index):
            return (525, 0)

        def winfo_width(self):
            return 800

        def cget(self, key):
            return {"sashwidth": 2, "sashpad": 3}[key]

        def proxy_place(self, x, y):
            calls.append(("proxy_place", x, y))

        def proxy_forget(self):
            calls.append(("proxy_forget",))

        def sash_place(self, index, x, y):
            calls.append(("sash_place", index, x, y))

    app = type("App", (), {})()
    app.main_paned = FakePaned()
    app.root = type("Root", (), {"update_idletasks": lambda self: calls.append(("idle",))})()
    app._sash_drag = None
    app._clamp_sash_x = MethodType(ClipboardLoggerApp._clamp_sash_x, app)

    ev = lambda x, y=100: type("E", (), {"x": x, "y": y})()

    # 点击非分割线区域直接透传
    assert ClipboardLoggerApp._on_paned_press(app, ev(100)) is None
    assert app._sash_drag is None

    # 点击分割线：放置代理参考线，不触发实时 sash_place
    assert ClipboardLoggerApp._on_paned_press(app, ev(526)) == "break"
    assert calls[-1] == ("proxy_place", 525, 0)

    # 拖过左侧下限：被严格钳制在 TREE_PANE_MINSIZE + sashpad = 423
    assert ClipboardLoggerApp._on_paned_drag(app, ev(50)) == "break"
    assert calls[-1] == ("proxy_place", clipboard_logger_gui.TREE_PANE_MINSIZE + 3, 0)

    # 拖过右侧上限：被严格钳制在 800 - SIDE_PANE_MINSIZE - 2 - 3 = 559
    assert ClipboardLoggerApp._on_paned_drag(app, ev(780)) == "break"
    expected_max = 800 - clipboard_logger_gui.SIDE_PANE_MINSIZE - 2 - 3
    assert calls[-1] == ("proxy_place", expected_max, 0)

    # 拖动期间零次 sash_place；释放时仅提交一次并刷新空闲绘制
    assert not any(c[0] == "sash_place" for c in calls)
    assert ClipboardLoggerApp._on_paned_release(app, ev(780)) == "break"
    assert ("proxy_forget",) in calls
    assert ("sash_place", 0, expected_max, 0) in calls
    assert ("idle",) in calls
    assert app._sash_drag is None

    # Escape 取消拖动不提交 sash_place
    calls.clear()
    assert ClipboardLoggerApp._on_paned_press(app, ev(526)) == "break"
    assert ClipboardLoggerApp._cancel_paned_drag(app) == "break"
    assert calls[-1] == ("proxy_forget",)
    assert not any(c[0] == "sash_place" for c in calls)


def test_configure_handlers_ignore_child_and_width_only_storms():
    scheduled_density = []
    scheduled_thumbs = []
    wrap_updates = []

    root = type(
        "Root",
        (),
        {
            "state": lambda self: "normal",
            "after_cancel": lambda self, aid: None,
            "after": lambda self, ms, fn: scheduled_density.append(ms) or "aid",
        },
    )()
    child_widget = object()
    actions_panel = object()

    app = type("App", (), {})()
    app.root = root
    app.actions_panel = actions_panel
    app.selection_context_label = type(
        "Lbl", (), {"configure": lambda self, **kw: wrap_updates.append(kw["wraplength"])}
    )()
    app._density_after_id = None
    app._last_window_size = (900, 600)
    app._last_tree_viewport_height = None
    app._last_actions_wraplength = 220
    app._apply_density_from_state = lambda: None
    app._schedule_visible_thumbnails = lambda delay_ms=25: scheduled_thumbs.append(delay_ms)

    # 子控件 Configure 不应触发根窗口密度重算
    ClipboardLoggerApp._on_root_configure_density(
        app, type("E", (), {"widget": child_widget, "width": 500, "height": 400})()
    )
    assert scheduled_density == []

    # 根窗口自身 Configure 才记录尺寸与防抖更新
    ClipboardLoggerApp._on_root_configure_density(
        app, type("E", (), {"widget": root, "width": 1024, "height": 700})()
    )
    assert app._last_window_size == (1024, 700)
    assert len(scheduled_density) == 1

    # Treeview 仅宽度变化不触发缩略图视口扫描，高度变化才触发
    ClipboardLoggerApp._on_tree_configure(app, type("E", (), {"width": 600, "height": 400})())
    ClipboardLoggerApp._on_tree_configure(app, type("E", (), {"width": 520, "height": 400})())
    ClipboardLoggerApp._on_tree_configure(app, type("E", (), {"width": 450, "height": 400})())
    assert len(scheduled_thumbs) == 1
    ClipboardLoggerApp._on_tree_configure(app, type("E", (), {"width": 450, "height": 480})())
    assert len(scheduled_thumbs) == 2

    # 右侧操作卡宽度显著变化才更新 wraplength，微小抖动忽略
    ClipboardLoggerApp._on_actions_panel_configure(
        app, type("E", (), {"widget": actions_panel, "width": 246})()
    )
    assert wrap_updates == []
    ClipboardLoggerApp._on_actions_panel_configure(
        app, type("E", (), {"widget": actions_panel, "width": 320})()
    )
    assert wrap_updates == [296]


def test_image_display_text_uses_double_click_prompt():
    app = type("App", (), {})()
    app.current_folder_id = None
    app.get_folder_name = lambda fid: "截图" if fid == "f1" else None

    assert (
        ClipboardLoggerApp._format_record_display_text(
            app, {"type": "image", "content": "a.png"}
        )
        == "双击预览图片"
    )
    assert (
        ClipboardLoggerApp._format_record_display_text(
            app, {"type": "image", "content": "a.png", "pinned": True, "folder_id": "f1"}
        )
        == "【置顶】【截图】双击预览图片"
    )


def test_right_double_click_deletes_without_confirm_and_prevents_accidental_chain(monkeypatch):
    clock = {"t": 100.0}
    monkeypatch.setattr(clipboard_logger_gui.time, "monotonic", lambda: clock["t"])

    calls = []
    timers = {}
    next_id = {"n": 0}

    class FakeRoot:
        def after(self, ms, fn):
            next_id["n"] += 1
            aid = f"t{next_id['n']}"
            timers[aid] = fn
            calls.append(("after", aid, ms))
            return aid

        def after_cancel(self, aid):
            timers.pop(aid, None)
            calls.append(("cancel", aid))

    current_row = {"id": "r1"}
    tree = type("Tree", (), {})()
    tree.identify_row = lambda y: current_row["id"]
    tree.selection_set = lambda rid: calls.append(("select", rid))
    tree.focus = lambda rid: calls.append(("focus", rid))

    app = type("App", (), {})()
    app.root = FakeRoot()
    app.tree = tree
    app._context_menu_visible = False
    app._context_menu_after_id = None
    app._last_right_click = None
    app._update_pin_ui = lambda: None
    app._show_context_menu_now = lambda x, y: calls.append(("menu", (x, y)))
    app._hide_context_menu = MethodType(ClipboardLoggerApp._hide_context_menu, app)
    app._delete_record_by_id = lambda rid, confirm=True: calls.append(("delete", rid, confirm))
    app.statusbar = type("S", (), {"config": lambda self, **kw: calls.append(("status", kw["text"]))})()
    app._render_status_text = lambda s: s

    ev = lambda x=10, y=20: type("E", (), {"x_root": x, "y_root": y, "y": 5})()

    # 1. 单次右键：预约菜单，不删除
    ClipboardLoggerApp.show_context_menu(app, ev())
    assert not any(c[0] == "delete" for c in calls)
    assert len(timers) == 1

    # 2. 150ms 内右键同一行：取消菜单并无确认永久删除
    clock["t"] += 0.15
    ClipboardLoggerApp.show_context_menu(app, ev())
    assert ("delete", "r1", False) in calls
    assert timers == {}
    assert app._last_right_click is None

    # 3. 紧接着第 3 次右键（新顶上来的 r2）：不应连带删除 r2，只预约菜单
    calls.clear()
    current_row["id"] = "r2"
    clock["t"] += 0.10
    ClipboardLoggerApp.show_context_menu(app, ev())
    assert not any(c[0] == "delete" for c in calls)
    assert len(timers) == 1

    # 4. 快速右键另一行 r3：不误删 r2 或 r3，而是取消 r2 菜单并预约 r3 菜单
    current_row["id"] = "r3"
    clock["t"] += 0.10
    ClipboardLoggerApp.show_context_menu(app, ev())
    assert not any(c[0] == "delete" for c in calls)
    assert len(timers) == 1

    # 5. 超时回调触发：正常弹出 r3 右键菜单
    list(timers.values())[0]()
    assert ("menu", (10, 20)) in calls


@pytest.fixture(scope="module")
def shared_tk_root():
    import tkinter as tk

    root = tk.Tk()
    root.withdraw()
    try:
        yield root
    finally:
        try:
            root.destroy()
        except Exception:
            pass


def test_modern_vertical_scrollbar_enforces_visible_min_thumb_and_maps_drag(shared_tk_root):
    import tkinter as tk

    moved = []
    win = tk.Toplevel(shared_tk_root)
    win.withdraw()
    try:
        sb = clipboard_logger_gui.ModernVerticalScrollbar(
            win,
            command=lambda *args: moved.append(args),
            width=14,
            min_thumb_height=44,
        )
        sb.place(x=0, y=0, width=14, height=400)
        win.update_idletasks()

        # 模拟 3000 行（可视占比仅 0.4%），滑块仍保持至少 44px 高度
        sb.set(0.0, 0.004)
        thumb_h = sb._thumb_bottom - sb._thumb_top
        assert thumb_h >= 44

        # 拖动滑块到底部：应精确映射到 1.0 - span
        press_y = int(sb._thumb_top + 10)
        sb._on_press(type("E", (), {"y": press_y})())
        sb._on_drag(type("E", (), {"y": 400})())
        sb._on_release(type("E", (), {"y": 400})())
        assert moved
        assert moved[-1][0] == "moveto"
        assert abs(moved[-1][1] - (1.0 - 0.004)) < 1e-4

        # 全部内容在一屏内时隐藏滑块
        sb.set(0.0, 1.0)
        assert sb._thumb_bottom - sb._thumb_top == 0
    finally:
        try:
            win.destroy()
        except Exception:
            pass


def test_real_tk_right_double_click_deletes_row_without_opening_menu(
    monkeypatch, shared_tk_root
):
    import tkinter as tk

    monkeypatch.setattr(ClipboardLoggerApp, "create_tray_icon", lambda self: None)
    monkeypatch.setattr(ClipboardLoggerApp, "_start_startup_dedup_if_needed", lambda self: None)
    monkeypatch.setattr(ClipboardLoggerApp, "load_log", lambda self: None)
    monkeypatch.setattr(ClipboardLoggerApp, "save_log", lambda self, immediate=False: None)
    monkeypatch.setattr(clipboard_logger_gui, "RIGHT_DOUBLE_CLICK_MS", 80)

    win = tk.Toplevel(shared_tk_root)
    try:
        app = ClipboardLoggerApp(win)
        win.geometry("900x560")
        menu_opened = []
        app._show_context_menu_now = lambda x, y: menu_opened.append((x, y))
        app.clipboard_history = [
            {"id": "row-1", "type": "text", "content": "first", "timestamp": "2026-12-27 10:00:00"},
            {"id": "row-2", "type": "text", "content": "second", "timestamp": "2026-12-27 09:59:00"},
        ]
        app._rebuild_record_index()
        app.refresh_tree_view(keep_selection=False, keep_yview=False)
        win.update()

        bbox = app.tree.bbox("row-1")
        assert bbox, "row-1 should be visible"
        click_x = bbox[0] + 40
        click_y = bbox[1] + bbox[3] // 2

        # 真实触发 Tk 的右键双击 + 误触第三击（Button-3 -> Double-3 -> Triple-3）
        app.tree.event_generate("<ButtonPress-3>", x=click_x, y=click_y, time=1000)
        app.tree.event_generate("<ButtonRelease-3>", x=click_x, y=click_y, time=1020)
        app.tree.event_generate("<ButtonPress-3>", x=click_x, y=click_y, time=1120)
        app.tree.event_generate("<ButtonRelease-3>", x=click_x, y=click_y, time=1140)
        app.tree.event_generate("<ButtonPress-3>", x=click_x, y=click_y, time=1240)
        app.tree.event_generate("<ButtonRelease-3>", x=click_x, y=click_y, time=1260)
        win.update()

        # 等待超过右键菜单延迟，确保菜单没有延迟弹出
        done = tk.BooleanVar(master=win, value=False)
        win.after(120, lambda: done.set(True))
        win.wait_variable(done)

        remaining_ids = [r["id"] for r in app.clipboard_history]
        assert remaining_ids == ["row-2"]
        assert not app.tree.exists("row-1")
        assert app.tree.exists("row-2")
        assert menu_opened == []
    finally:
        try:
            win.destroy()
        except Exception:
            pass


def test_monitoring_skips_redundant_dedup_and_trims_after_hidden_save(monkeypatch):
    trimmed = []
    dedups = []
    hidden_schedules = []
    visible_schedules = []
    saved = []

    monkeypatch.setattr(clipboard_logger_gui, "trim_process_working_set", lambda: trimmed.append(True) or True)
    monkeypatch.setattr(clipboard_logger_gui.history_store, "save_json_atomic", lambda p, v: saved.append((p, len(v))))

    app = type("App", (), {})()
    app.root = type("Root", (), {"state": lambda self: "withdrawn"})()
    app.log_file = "fake.json"
    app.clipboard_history = []
    app._history_revision = 3
    app._last_clean_dedup_revision = 3
    app._quit_requested = False
    app._tree_trimmed = False
    app._save_log_after_id = None
    app._visible_trim_after_id = None
    app._is_window_hidden = MethodType(ClipboardLoggerApp._is_window_hidden, app)
    app._needs_full_dedup = MethodType(ClipboardLoggerApp._needs_full_dedup, app)
    app._schedule_idle_memory_trim = lambda delay_ms=None: hidden_schedules.append(delay_ms)
    app._schedule_visible_idle_trim = lambda delay_ms=None: visible_schedules.append(delay_ms)
    app._start_background_full_dedup = lambda *, reason: dedups.append(reason)
    app._set_status_suffix = lambda s: None
    app._full_dedup_generation = 1

    # 历史已是去重洁净版本时，不应重复扫描全量历史
    assert app._needs_full_dedup() is False

    # 隐藏态保存日志后，应自动预约短延迟（1.2s）内存回收
    ClipboardLoggerApp._write_log_file_atomic(app)
    assert len(saved) == 1
    assert hidden_schedules == [clipboard_logger_gui.HIDDEN_POST_SAVE_TRIM_DELAY_MS]
    assert visible_schedules == []

    # 后台去重在隐藏态完成（有变更）时，不重绘隐藏的 Treeview，而是标记待恢复并预约回收
    hidden_schedules.clear()
    refreshed = []
    app.refresh_tree_view = lambda **kw: refreshed.append("tree")
    app.refresh_folder_list = lambda **kw: refreshed.append("folders")
    app._cleanup_removed_image_files = lambda files: None
    app._bump_history_revision = lambda: setattr(app, "_history_revision", app._history_revision + 1)
    app.save_log = lambda: None

    ClipboardLoggerApp._apply_full_dedup_result(
        app,
        {
            "reason": "test",
            "generation": 1,
            "revision": 3,
            "history": [{"id": "r1", "type": "text", "content": "hi"}],
            "removed_image_files": [],
            "changed": True,
        },
    )
    assert refreshed == []
    assert app._tree_trimmed is True
    assert hidden_schedules == [clipboard_logger_gui.HIDDEN_POST_SAVE_TRIM_DELAY_MS]

    # 可见闲置回收：调用 Working Set 回收但不卸载可见列表
    app.root = type("Root", (), {"state": lambda self: "normal"})()
    ClipboardLoggerApp._trim_memory_when_visible_idle(app)
    assert trimmed == [True]


def test_monitor_clipboard_uses_text_hash_instead_of_retaining_large_string(monkeypatch):
    import threading

    stop_event = threading.Event()
    seq_values = iter([10, 11, 11])
    big_text = "X" * 50000
    events = []

    def fake_seq():
        try:
            return next(seq_values)
        except StopIteration:
            stop_event.set()
            return 11

    monkeypatch.setattr(clipboard_logger_gui, "get_clipboard_sequence_number", fake_seq)
    monkeypatch.setattr(clipboard_logger_gui, "CLIPBOARD_POLL_INTERVAL_SECONDS", 0.001)
    monkeypatch.setattr(clipboard_logger_gui.pyperclip, "paste", lambda: big_text)

    app = type("App", (), {})()
    app.is_monitoring = True
    app._monitor_stop_event = stop_event
    app._last_clipboard_seq = 10
    app.previous_content = None
    app._previous_text_hash = None
    app.previous_image_hash = None
    app._get_clipboard_image = lambda: None
    app._enqueue_event = lambda ev_type, **kw: events.append((ev_type, len(kw.get("content", ""))))

    ClipboardLoggerApp._monitor_clipboard(app)

    assert ("new_text", 50000) in events
    # 不再长期持有 50KB 原文，只保留 32 字节 SHA-256 摘要
    assert app.previous_content == ""
    assert isinstance(app._previous_text_hash, bytes) and len(app._previous_text_hash) == 32


def test_streaming_image_hash_matches_full_rgba_hash_bit_for_bit():
    from PIL import Image

    app = type("App", (), {})()
    for mode, size in [("RGB", (800, 600)), ("RGBA", (700, 500)), ("L", (640, 480))]:
        img = Image.new(mode, size)
        px = img.load()
        for y in range(0, size[1], 17):
            for x in range(0, size[0], 19):
                if mode == "RGB":
                    px[x, y] = ((x * 3) % 256, (y * 5) % 256, ((x + y) * 7) % 256)
                elif mode == "RGBA":
                    px[x, y] = ((x * 3) % 256, (y * 5) % 256, ((x + y) * 7) % 256, 200)
                else:
                    px[x, y] = (x + y) % 256
        expected = hashlib.sha256(
            f"{size[0]}x{size[1]}".encode("utf-8") + img.convert("RGBA").tobytes()
        ).hexdigest()
        actual = ClipboardLoggerApp._compute_image_hash_from_pil(app, img)
        assert actual == expected
        img.close()


def test_write_log_o1_fast_path_avoids_full_tree_rebuild_and_dedupes_duplicates():
    full_refreshes = []
    inc_inserts = []

    app = type("App", (), {})()
    app.clipboard_history = [
        {"id": "r1", "type": "text", "content": "existing", "timestamp": "2026-12-27 10:00:00", "pinned": False, "folder_id": None}
    ]
    app._history_revision = 1
    app._last_clean_dedup_revision = 1
    app._tree_trimmed = False
    app._is_window_hidden = lambda: False
    app._now_timestamp = lambda: "2026-12-28 02:30:00"
    app._bump_history_revision = lambda: setattr(app, "_history_revision", app._history_revision + 1)
    app.save_log = lambda: None
    app.refresh_folder_list = lambda **kw: full_refreshes.append("folders")
    app.refresh_tree_view = lambda **kw: full_refreshes.append("tree")
    app._apply_incremental_new_record_ui = lambda rec: inc_inserts.append(rec["content"])
    app._rebuild_record_index = MethodType(ClipboardLoggerApp._rebuild_record_index, app)
    app._is_record_index_synced = MethodType(ClipboardLoggerApp._is_record_index_synced, app)
    app._index_add_record = MethodType(ClipboardLoggerApp._index_add_record, app)

    app._rebuild_record_index()

    # 1. 全新文本走 O(1) 快路径：仅增量插入 1 行，不触发全量 refresh_tree_view
    ClipboardLoggerApp.write_log(app, "brand new text")
    assert inc_inserts == ["brand new text"]
    assert full_refreshes == []
    assert len(app.clipboard_history) == 2

    # 2. 重复文本命中哈希索引：回退完整去重规则，保持总条数为 2 并更新时间戳
    ClipboardLoggerApp.write_log(app, "existing")
    assert len(app.clipboard_history) == 2
    assert "tree" in full_refreshes
    matched = [r for r in app.clipboard_history if r["content"] == "existing"]
    assert len(matched) == 1 and matched[0]["timestamp"] == "2026-12-28 02:30:00"











