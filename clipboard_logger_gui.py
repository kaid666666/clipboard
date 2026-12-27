import tkinter as tk
import gc
import logging
from collections import OrderedDict, deque
from tkinter import scrolledtext, messagebox, ttk, filedialog, simpledialog
import pyperclip
import time
import threading
import os
import shutil
import subprocess
from datetime import datetime
import pystray
from PIL import Image, ImageDraw, ImageTk
import uuid
import hashlib
import sys
import queue

import app_logging
import autostart_store
import dedupe_rules
import folder_store
import history_store
import image_store
import settings_store

logger = logging.getLogger("clipboard_logger")

# 导入处理剪贴板图片所需的模块
try:
    import win32clipboard
    from io import BytesIO
    HAS_WIN32CLIPBOARD = True
except ImportError:
    HAS_WIN32CLIPBOARD = False
    print("警告: win32clipboard 模块未安装，图片剪贴板功能可能受限")

UNCATEGORIZED_FOLDER_ID = "__uncategorized__"
QUIT_WAIT_TIMEOUT_SECONDS = 8.0
APP_VERSION = "6.10.0"
APP_AUTHOR = "kaid666666"
APP_REPO_URL = "https://github.com/kaid666666/clipboard"
UI_FONT = "Microsoft YaHei UI" if sys.platform == "win32" else "Segoe UI"
MONO_FONT = "Consolas" if sys.platform == "win32" else "TkFixedFont"
THUMBNAIL_CACHE_MAX_SIZE = 160
THUMBNAIL_VIEWPORT_BUFFER = 20
IDLE_MEMORY_TRIM_DELAY_MS = 2500
HIDDEN_POST_SAVE_TRIM_DELAY_MS = 400
VISIBLE_IDLE_TRIM_DELAY_MS = 10000
SAVE_LOG_DEBOUNCE_MS = 1200
EVENT_POLL_ACTIVE_MS = 100
EVENT_POLL_IDLE_MS = 600
CLIPBOARD_POLL_INTERVAL_SECONDS = 0.6
RIGHT_DOUBLE_CLICK_MS = 340
TREE_PANE_MINSIZE = 420
SIDE_PANE_MINSIZE = 236
SIDE_PANE_DEFAULT_WIDTH = 264

_WIN32_SEQ_FN = None
_WIN32_SEQ_INIT = False
_WIN32_MEM_FUNCS = None
_WIN32_MEM_INIT = False


def enable_windows_dpi_awareness():
    """在创建首个窗口前启用 Windows Per-Monitor V2 DPI 感知。"""
    if sys.platform != "win32":
        return False
    try:
        import ctypes

        return bool(ctypes.windll.user32.SetProcessDpiAwarenessContext(-4))
    except (AttributeError, OSError):
        return False


def get_clipboard_sequence_number():
    """读取 Windows 剪贴板序号（零开销，缓存函数句柄不重复导入）；非 Windows 返回 None。"""
    global _WIN32_SEQ_FN, _WIN32_SEQ_INIT
    if sys.platform != "win32":
        return None
    if not _WIN32_SEQ_INIT:
        _WIN32_SEQ_INIT = True
        try:
            import ctypes
            import ctypes.wintypes as wt

            fn = ctypes.windll.user32.GetClipboardSequenceNumber
            fn.argtypes = []
            fn.restype = wt.DWORD
            _WIN32_SEQ_FN = fn
        except (AttributeError, OSError):
            _WIN32_SEQ_FN = None
    if _WIN32_SEQ_FN is None:
        return None
    try:
        return int(_WIN32_SEQ_FN())
    except (OSError, ValueError):
        return None


def trim_process_working_set():
    """在 Windows 上提示系统回收闲置工作集内存（缓存 64 位句柄与函数），失败时安全忽略。"""
    global _WIN32_MEM_FUNCS, _WIN32_MEM_INIT
    if sys.platform != "win32":
        return False
    if not _WIN32_MEM_INIT:
        _WIN32_MEM_INIT = True
        try:
            import ctypes
            import ctypes.wintypes as wt

            kernel32 = ctypes.windll.kernel32
            kernel32.GetCurrentProcess.restype = wt.HANDLE
            empty_ws = None
            try:
                psapi = ctypes.windll.psapi
                psapi.EmptyWorkingSet.argtypes = [wt.HANDLE]
                psapi.EmptyWorkingSet.restype = wt.BOOL
                empty_ws = psapi.EmptyWorkingSet
            except (AttributeError, OSError):
                empty_ws = None
            kernel32.SetProcessWorkingSetSize.argtypes = [
                wt.HANDLE,
                ctypes.c_size_t,
                ctypes.c_size_t,
            ]
            kernel32.SetProcessWorkingSetSize.restype = wt.BOOL
            _WIN32_MEM_FUNCS = (
                kernel32.GetCurrentProcess,
                empty_ws,
                kernel32.SetProcessWorkingSetSize,
                ctypes.c_size_t(-1),
            )
        except (AttributeError, OSError):
            _WIN32_MEM_FUNCS = None
    if _WIN32_MEM_FUNCS is None:
        return False
    try:
        get_proc, empty_ws, set_ws, neg_one = _WIN32_MEM_FUNCS
        handle = get_proc()
        if empty_ws is not None and empty_ws(handle):
            return True
        return bool(set_ws(handle, neg_one, neg_one))
    except OSError:
        return False


class ModernVerticalScrollbar(tk.Canvas):
    """高对比度圆角胶囊垂直滚动条，保证海量记录下仍具备清晰易见的最小滑块高度。"""

    def __init__(self, master, *, command=None, width=14, min_thumb_height=44, **kwargs):
        self._command = command
        self._bar_width = int(width)
        self._min_thumb_height = int(min_thumb_height)
        self._first = 0.0
        self._last = 1.0
        self._thumb_top = 0.0
        self._thumb_bottom = 0.0
        self._dragging = False
        self._drag_offset = 0.0
        self._hovering = False
        self._colors = {
            "trough": "#e8eef5",
            "thumb": "#64748b",
            "hover": "#475569",
            "pressed": "#2563eb",
        }
        super().__init__(
            master,
            width=self._bar_width,
            bd=0,
            highlightthickness=0,
            relief="flat",
            bg=self._colors["trough"],
            cursor="hand2",
            **kwargs,
        )
        self.bind("<Configure>", lambda _e: self._redraw())
        self.bind("<ButtonPress-1>", self._on_press)
        self.bind("<B1-Motion>", self._on_drag)
        self.bind("<ButtonRelease-1>", self._on_release)
        self.bind("<Motion>", self._on_motion)
        self.bind("<Leave>", self._on_leave)
        self.bind("<MouseWheel>", self._on_mousewheel)

    def apply_colors(self, *, trough, thumb, hover, pressed):
        self._colors = {
            "trough": trough,
            "thumb": thumb,
            "hover": hover,
            "pressed": pressed,
        }
        try:
            self.configure(bg=trough)
        except Exception:
            pass
        self._redraw()

    def set(self, first, last):
        try:
            f = max(0.0, min(1.0, float(first)))
            l = max(f, min(1.0, float(last)))
        except (TypeError, ValueError):
            return
        if abs(f - self._first) < 1e-6 and abs(l - self._last) < 1e-6 and self.find_withtag("thumb"):
            return
        self._first = f
        self._last = l
        self._redraw()

    def _compute_geometry(self):
        try:
            h = int(self.winfo_height())
            w = int(self.winfo_width())
        except Exception:
            return None
        if w <= 1:
            w = self._bar_width
        if h <= 4:
            return None
        span = max(0.0, min(1.0, self._last - self._first))
        if span >= 0.9999:
            return None
        pad_y = 3
        track_h = max(1, h - 2 * pad_y)
        min_thumb = min(self._min_thumb_height, max(18, track_h // 3))
        thumb_h = min(track_h, max(min_thumb, int(round(track_h * span))))
        max_travel = max(1, track_h - thumb_h)
        ratio = max(0.0, min(1.0, self._first / max(1e-9, 1.0 - span)))
        top = pad_y + ratio * max_travel
        bottom = top + thumb_h
        return (w, pad_y, thumb_h, max_travel, span, top, bottom)

    def _redraw(self):
        try:
            self.delete("thumb")
        except Exception:
            return
        geom = self._compute_geometry()
        if geom is None:
            self._thumb_top = 0.0
            self._thumb_bottom = 0.0
            return
        w, _pad_y, _thumb_h, _max_travel, _span, top, bottom = geom
        self._thumb_top = top
        self._thumb_bottom = bottom

        if self._dragging:
            color = self._colors["pressed"]
        elif self._hovering:
            color = self._colors["hover"]
        else:
            color = self._colors["thumb"]

        pad_x = 2
        x0 = pad_x
        x1 = max(x0 + 4, w - pad_x)
        d = min(x1 - x0, bottom - top)
        self.create_oval(x0, top, x1, top + d, fill=color, outline="", tags="thumb")
        self.create_oval(x0, bottom - d, x1, bottom, fill=color, outline="", tags="thumb")
        if bottom - top > d:
            self.create_rectangle(
                x0, top + d / 2.0, x1, bottom - d / 2.0, fill=color, outline="", tags="thumb"
            )

    def _moveto_from_top(self, desired_top, geom):
        _w, pad_y, _thumb_h, max_travel, span, _top, _bottom = geom
        clamped_top = max(float(pad_y), min(float(pad_y + max_travel), float(desired_top)))
        ratio = (clamped_top - pad_y) / max_travel
        target_first = max(0.0, min(1.0 - span, ratio * (1.0 - span)))
        if self._command:
            try:
                self._command("moveto", target_first)
            except Exception:
                pass

    def _on_press(self, event):
        geom = self._compute_geometry()
        if geom is None:
            return "break"
        _w, _pad_y, thumb_h, _max_travel, _span, top, bottom = geom
        self._dragging = True
        if top <= event.y <= bottom:
            self._drag_offset = event.y - top
        else:
            self._drag_offset = thumb_h / 2.0
            self._moveto_from_top(event.y - self._drag_offset, geom)
        self._redraw()
        return "break"

    def _on_drag(self, event):
        if not self._dragging:
            return
        geom = self._compute_geometry()
        if geom is None:
            return
        self._moveto_from_top(event.y - self._drag_offset, geom)

    def _on_release(self, event):
        if not self._dragging:
            return
        self._dragging = False
        self._hovering = self._thumb_top <= event.y <= self._thumb_bottom
        self._redraw()

    def _on_motion(self, event):
        if self._dragging:
            return
        now_hover = self._thumb_top <= event.y <= self._thumb_bottom
        if now_hover != self._hovering:
            self._hovering = now_hover
            self._redraw()

    def _on_leave(self, _event):
        if not self._dragging and self._hovering:
            self._hovering = False
            self._redraw()

    def _on_mousewheel(self, event):
        if not self._command:
            return
        delta = getattr(event, "delta", 0)
        if not delta:
            return
        steps = -3 if delta > 0 else 3
        try:
            self._command("scroll", steps, "units")
        except Exception:
            pass
        return "break"


class ClipboardLoggerApp:
    def __init__(self, root, *, autostart_launch=False):
        self.root = root
        self._autostart_launch = bool(autostart_launch)
        root.title("剪贴板记录器")
        try:
            min_width, min_height = self._scaled_min_window_size(root)
            root.minsize(min_width, min_height)
        except Exception:
            pass

        # 运行目录与资源目录（兼容源码运行与 PyInstaller 打包）
        if getattr(sys, "frozen", False):
            self.data_dir = os.path.dirname(sys.executable)
            self.resource_dir = getattr(sys, "_MEIPASS", self.data_dir)
        else:
            self.data_dir = os.path.abspath(os.path.dirname(__file__))
            self.resource_dir = self.data_dir

        self.icon_path = os.path.join(self.resource_dir, "clipboard.ico")
        self.log_file = os.path.join(self.data_dir, "clipboard_log.json")
        self.folders_file = os.path.join(self.data_dir, "clipboard_folders.json")
        self.settings_file = os.path.join(self.data_dir, "clipboard_settings.json")
        self.error_log_path = None
        try:
            self.error_log_path = app_logging.configure_file_logging(logger, self.data_dir)
        except OSError:
            logger.exception("创建错误日志文件失败")

        try:
            self.ui_settings, settings_migrated = settings_store.load_settings(
                self.settings_file
            )
            if settings_migrated:
                settings_store.save_settings(self.settings_file, self.ui_settings)
        except Exception:
            logger.exception("加载界面设置失败，已使用默认设置")
            self.ui_settings = dict(settings_store.DEFAULT_SETTINGS)
        width, height = self.ui_settings["window_size"]
        self._last_window_size = (width, height)
        root.geometry(f"{width}x{height}")

        # 缩略图有界 LRU 缓存、视口按需加载索引与待机内存回收状态
        self.thumbnail_cache = OrderedDict()
        self._image_row_paths = {}
        self._path_to_row_ids = {}
        self._attached_thumb_rows = set()
        self._thumb_load_after_id = None
        self._thumbnails_trimmed = False
        self._tree_trimmed = False
        self._saved_view_before_trim = None
        self._memory_trim_after_id = None
        self._visible_trim_after_id = None
        self._sash_drag = None
        self._last_tree_viewport_height = None
        self._last_actions_wraplength = 220

        # UI 密度（非最大化更紧凑，最大化更舒展）
        self._density_after_id = None
        self._ui_density_presets = {
            "compact": {
                "thumbnail_size": (76, 46),
                "tree_row_pad": 8,
                "preview_col_extra": 14,
                "tree_font": (UI_FONT, 9),
                "heading_font": (UI_FONT, 9, "bold"),
                "heading_padding": (6, 5, 6, 5),
                "title_font": (UI_FONT, 10, "bold"),
                "help_font": (UI_FONT, 8),
                "main_paned_padx": 12,
                "main_paned_pady": 8,
                "side_inner_padx": 0,
                "side_inner_pady": 0,
                "button_frame_padx": 0,
                "button_frame_pady": 0,
            },
            "normal": {
                "thumbnail_size": (148, 92),
                "tree_row_pad": 10,
                "preview_col_extra": 18,
                "tree_font": (UI_FONT, 10),
                "heading_font": (UI_FONT, 10, "bold"),
                "heading_padding": (8, 6, 8, 6),
                "title_font": (UI_FONT, 10, "bold"),
                "help_font": (UI_FONT, 9),
                "main_paned_padx": 14,
                "main_paned_pady": 10,
                "side_inner_padx": 0,
                "side_inner_pady": 0,
                "button_frame_padx": 0,
                "button_frame_pady": 0,
            },
        }
        self._ui_density = self._determine_ui_density()
        self.thumbnail_size = self._ui_density_presets[self._ui_density]["thumbnail_size"]
        
        # 设置窗口图标
        try:
            # 检查图标是否存在
            if os.path.exists(self.icon_path):
                # 使用iconbitmap设置窗口图标
                root.iconbitmap(self.icon_path)
                
                # 使用iconphoto设置默认图标，影响对话框等
                with Image.open(self.icon_path) as ico_image:
                    self.icon_photo = ImageTk.PhotoImage(ico_image.copy())
                root.iconphoto(True, self.icon_photo)
            else:
                print(f"图标文件不存在: {self.icon_path}")
        except Exception as e:
            print(f"设置图标失败: {e}")

        # 创建图片存储目录
        self.images_dir = os.path.join(self.data_dir, "clipboard_images")
        os.makedirs(self.images_dir, exist_ok=True)
        
        # 文件夹分类数据
        self.folders = []
        self._folder_list_ids = []
        self._folder_name_by_id = {}
        self.current_folder_id = None  # None 表示“全部”
        self.load_folders()

        # 创建ttk样式
        self.style = ttk.Style()
        self._default_ttk_theme = self.style.theme_use()
        
        # 定义现代分层双主题色板（Slate Light / Slate Dark）
        self.themes = {
            "light": {
                "bg": "#f1f5f9",
                "surface": "#ffffff",
                "surface_alt": "#f8fafc",
                "border": "#cbd5e1",
                "border_subtle": "#e2e8f0",
                "fg": "#0f172a",
                "muted_fg": "#64748b",
                "button_bg": "#f1f5f9",
                "button_hover": "#e2e8f0",
                "button_fg": "#1e293b",
                "button_disabled_fg": "#94a3b8",
                "text_bg": "#ffffff",
                "text_fg": "#0f172a",
                "status_bg": "#f8fafc",
                "status_fg": "#475569",
                "select_bg": "#dbeafe",
                "select_fg": "#1e3a8a",
                "pinned_bg": "#fef3c7",
                "pinned_fg": "#78350f",
                "heading_bg": "#f1f5f9",
                "heading_fg": "#334155",
                "primary_bg": "#2563eb",
                "primary_hover": "#1d4ed8",
                "danger_bg": "#dc2626",
                "danger_hover": "#b91c1c",
                "danger_soft_bg": "#fef2f2",
                "danger_soft_hover": "#fee2e2",
                "danger_soft_fg": "#b91c1c",
                "pill_idle_bg": "#e2e8f0",
                "pill_idle_fg": "#475569",
                "pill_run_bg": "#dcfce7",
                "pill_run_fg": "#166534",
                "pill_run_dot": "#16a34a",
                "pill_err_bg": "#fee2e2",
                "pill_err_fg": "#b91c1c",
                "thumb_bg": "#f1f5f9",
                "scroll_trough": "#e8eef5",
                "scroll_thumb": "#64748b",
                "scroll_thumb_hover": "#475569",
                "scroll_thumb_pressed": "#2563eb",
            },
            "dark": {
                "bg": "#0f172a",
                "surface": "#1e293b",
                "surface_alt": "#172033",
                "border": "#334155",
                "border_subtle": "#273449",
                "fg": "#f1f5f9",
                "muted_fg": "#94a3b8",
                "button_bg": "#263348",
                "button_hover": "#334155",
                "button_fg": "#f1f5f9",
                "button_disabled_fg": "#64748b",
                "text_bg": "#1e293b",
                "text_fg": "#f1f5f9",
                "status_bg": "#111c30",
                "status_fg": "#94a3b8",
                "select_bg": "#254b8a",
                "select_fg": "#f8fafc",
                "pinned_bg": "#382e18",
                "pinned_fg": "#fde68a",
                "heading_bg": "#172033",
                "heading_fg": "#cbd5e1",
                "primary_bg": "#3b82f6",
                "primary_hover": "#2563eb",
                "danger_bg": "#ef4444",
                "danger_hover": "#dc2626",
                "danger_soft_bg": "#3b1d24",
                "danger_soft_hover": "#4c222b",
                "danger_soft_fg": "#fca5a5",
                "pill_idle_bg": "#1e293b",
                "pill_idle_fg": "#94a3b8",
                "pill_run_bg": "#133224",
                "pill_run_fg": "#86efac",
                "pill_run_dot": "#22c55e",
                "pill_err_bg": "#3b1d24",
                "pill_err_fg": "#fca5a5",
                "thumb_bg": "#273549",
                "scroll_trough": "#0f172a",
                "scroll_thumb": "#64748b",
                "scroll_thumb_hover": "#94a3b8",
                "scroll_thumb_pressed": "#3b82f6",
            },
        }
        self._hover_buttons = []
        self.current_theme = self.ui_settings["theme"]

        self.is_monitoring = False
        self.previous_content = ""
        self._previous_text_hash = None
        self.previous_image_hash = None
        self._last_clipboard_seq = None
        self._monitor_stop_event = threading.Event()
        self.monitoring_thread = None
        self.tray_icon = None
        self.clipboard_history = []
        self._record_by_id = {}
        self._text_hash_to_ids = {}
        self._image_hash_to_ids = {}
        self._missing_image_hash_ids = set()
        self._folder_counts = {}
        self._uncategorized_count = 0
        self._index_synced_len = 0
        self._refresh_tree_after_id = None
        self._refresh_folders_after_id = None
        self._event_queue: "queue.Queue[dict]" = queue.Queue()
        self._event_poll_interval_ms = EVENT_POLL_ACTIVE_MS
        self._save_log_after_id = None
        self._context_menu_visible = False
        self._context_menu_after_id = None
        self._last_right_click = None
        self._history_revision = 0
        self._last_clean_dedup_revision = None
        self._status_suffix = ""
        self._startup_dedup_started = False
        self._pending_image_ingests = deque()
        self._image_ingest_active = False
        self._full_dedup_generation = 0
        self._quit_requested = False
        self._quit_deadline = None

        self.search_var = tk.StringVar(value="")
        self.only_pinned_var = tk.BooleanVar(value=False)
        self.sort_var = tk.StringVar(value="置顶优先")

        self._drag_state = {
            "active": False,
            "item_id": None,
            "start_x": 0,
            "start_y": 0,
            "ghost": None,
        }

        # 处理跨线程事件（监控线程/托盘线程 -> Tk主线程）
        self.root.after(100, self._process_event_queue)

        # 创建菜单栏
        self.menu_bar = tk.Menu(root)
        root.config(menu=self.menu_bar)

        self.app_menu = tk.Menu(self.menu_bar, tearoff=0)
        self.menu_bar.add_cascade(label="程序", menu=self.app_menu)
        self.autostart_enabled = autostart_store.is_autostart_enabled()
        self.autostart_var = tk.BooleanVar(value=self.autostart_enabled)
        self.app_menu.add_checkbutton(
            label="开机自启",
            variable=self.autostart_var,
            command=self._on_menu_toggle_autostart,
            state=(tk.NORMAL if autostart_store.is_supported() else tk.DISABLED),
        )
        self.app_menu.add_separator()
        self.app_menu.add_command(label="打开历史日志", command=self.open_log_file)
        self.app_menu.add_command(label="打开图片目录", command=self.open_images_dir)
        self.app_menu.add_separator()
        self.app_menu.add_command(
            label="退出程序", accelerator="Ctrl+Q", command=self._request_quit
        )

        # 主题菜单
        self.theme_var = tk.StringVar(value=self.current_theme)
        self.theme_menu = tk.Menu(self.menu_bar, tearoff=0)
        self.menu_bar.add_cascade(label="主题", menu=self.theme_menu)
        self.theme_menu.add_radiobutton(
            label="亮色主题",
            value="light",
            variable=self.theme_var,
            command=lambda: self.change_theme("light"),
        )
        self.theme_menu.add_radiobutton(
            label="暗色主题",
            value="dark",
            variable=self.theme_var,
            command=lambda: self.change_theme("dark"),
        )

        self.help_menu = tk.Menu(self.menu_bar, tearoff=0)
        self.menu_bar.add_cascade(label="帮助", menu=self.help_menu)
        self.help_menu.add_command(
            label="快捷键与使用说明",
            accelerator="F1",
            command=self.show_shortcuts_help,
        )
        self.help_menu.add_command(label="隐私说明", command=self.show_privacy_help)
        self.help_menu.add_separator()
        self.help_menu.add_command(label="关于", command=self.show_about)

        # 顶部栏：左=标题/副标题，右=状态胶囊徽标 + 主/次操作按钮
        preset = self._ui_density_presets.get(self._ui_density, self._ui_density_presets["compact"])
        self.header_frame = tk.Frame(root, padx=14, pady=10)
        self.header_frame.pack(fill="x")
        self.header_frame.columnconfigure(0, weight=1)
        self.header_frame.columnconfigure(1, weight=0)

        self.header_title = tk.Label(
            self.header_frame,
            text="剪贴板记录器",
            anchor="w",
            font=(UI_FONT, 15, "bold"),
        )
        self.header_title.grid(row=0, column=0, sticky="w")
        self.header_subtitle = tk.Label(
            self.header_frame,
            text="本地优先 · 文本与图片 · 搜索分类",
            anchor="w",
            font=(UI_FONT, 9),
        )
        self.header_subtitle.grid(row=1, column=0, sticky="w", pady=(2, 0))

        self.header_right = tk.Frame(self.header_frame)
        self.header_right.grid(row=0, column=1, rowspan=2, sticky="e")

        # 状态胶囊徽标（柔和底色 + 彩色圆点 + 状态 · 记录数）
        self.status_pill = tk.Frame(self.header_right, padx=10, pady=4, bd=0, highlightthickness=1)
        self.status_pill.pack(side="left", padx=(0, 12))
        self.status_dot = tk.Label(self.status_pill, text="●", font=(UI_FONT, 9))
        self.status_dot.pack(side="left", padx=(0, 5))
        self.status_label = tk.Label(
            self.status_pill, text="未启动 · 共 0 条", anchor="e", font=(UI_FONT, 9, "bold")
        )
        self.status_label.pack(side="left")
        self._monitor_state = "idle"

        # 主操作按钮区（开始/停止 + 清空）
        self.button_frame = tk.Frame(
            self.header_right,
            padx=preset["button_frame_padx"],
            pady=preset["button_frame_pady"],
        )
        self.button_frame.pack(side="left")

        self.toggle_button = tk.Button(
            self.button_frame,
            text="▶ 开始监控",
            command=self.toggle_monitoring,
            font=(UI_FONT, 9, "bold"),
            padx=14,
            pady=6,
            bd=0,
            relief="flat",
            cursor="hand2",
        )
        self.toggle_button.pack(side="left")
        self._register_hover_button(self.toggle_button, role="monitor")

        self.clear_button = tk.Button(
            self.button_frame,
            text="清空全部",
            command=self.clear_log,
            state=tk.DISABLED,
            font=(UI_FONT, 9),
            padx=11,
            pady=5,
            bd=0,
            relief="flat",
            highlightthickness=1,
            cursor="hand2",
        )
        self.clear_button.pack(side="left", padx=(8, 0))
        self._register_hover_button(self.clear_button, role="danger_soft")

        self.header_divider = tk.Frame(root, height=1)
        self.header_divider.pack(fill="x")

        # 底部状态栏先于中间主区域 pack，避免小窗口高度下被 main_paned 挤压裁剪
        self.statusbar = tk.Label(
            root, text="就绪", bd=0, padx=12, pady=4, anchor="w", font=(UI_FONT, 8)
        )
        self.statusbar.pack(side=tk.BOTTOM, fill=tk.X)
        self.statusbar_divider = tk.Frame(root, height=1)
        self.statusbar_divider.pack(side=tk.BOTTOM, fill=tk.X)

        # 主区域：左侧筛选+列表卡片 + 右侧分类+快捷操作卡片（无需切 Tab）
        # 使用非实时代理分割线（opaqueresize=False）+ 2px 主题色参考线，避免 Win32 Tk 拖动时多子窗口重绘撕裂与错位
        self.main_paned = tk.PanedWindow(
            root,
            orient=tk.HORIZONTAL,
            sashrelief=tk.FLAT,
            sashwidth=2,
            sashpad=3,
            sashcursor="sb_h_double_arrow",
            opaqueresize=False,
            proxyrelief=tk.FLAT,
            proxyborderwidth=0,
            bd=0,
        )
        self.main_paned.pack(
            padx=preset["main_paned_padx"],
            pady=preset["main_paned_pady"],
            fill="both",
            expand=True,
        )

        self.tree_frame = tk.Frame(self.main_paned, bd=0, highlightthickness=1)
        self.side_panel = tk.Frame(self.main_paned, width=SIDE_PANE_DEFAULT_WIDTH)
        self.main_paned.add(self.tree_frame, stretch="always", minsize=TREE_PANE_MINSIZE)
        self.main_paned.add(
            self.side_panel,
            stretch="never",
            minsize=SIDE_PANE_MINSIZE,
            width=SIDE_PANE_DEFAULT_WIDTH,
        )
        self.main_paned.bind("<ButtonPress-1>", self._on_paned_press)
        self.main_paned.bind("<B1-Motion>", self._on_paned_drag)
        self.main_paned.bind("<ButtonRelease-1>", self._on_paned_release)
        self.main_paned.bind("<Escape>", self._cancel_paned_drag)

        # ---- 左侧主卡片：顶部常驻搜索/筛选栏 + 统计条 + 列表 ----
        self.toolbar_frame = tk.Frame(self.tree_frame, padx=10, pady=8)
        self.toolbar_frame.pack(side="top", fill="x")
        self.toolbar_frame.columnconfigure(0, weight=0)
        self.toolbar_frame.columnconfigure(1, weight=1, minsize=90)
        self.toolbar_frame.columnconfigure(2, weight=0)
        self.toolbar_frame.columnconfigure(3, weight=0)

        self.side_search_title = tk.Label(
            self.toolbar_frame,
            text="搜索",
            anchor="w",
            font=(UI_FONT, 9, "bold"),
        )
        self.side_search_title.grid(row=0, column=0, sticky="w", padx=(0, 6))

        self.search_box_wrap = tk.Frame(self.toolbar_frame, bd=0, highlightthickness=1)
        self.search_box_wrap.grid(row=0, column=1, sticky="ew")
        self.search_box_wrap.columnconfigure(0, weight=1)
        self.search_box_wrap.columnconfigure(1, weight=0)

        self.side_search_entry = tk.Entry(
            self.search_box_wrap,
            textvariable=self.search_var,
            width=1,
            bd=0,
            relief="flat",
            highlightthickness=0,
            font=(UI_FONT, 9),
        )
        self.side_search_entry.grid(row=0, column=0, sticky="ew", padx=(8, 4), pady=4)
        self.search_var.trace_add("write", self._on_search_changed)

        self.btn_clear_search = tk.Button(
            self.search_box_wrap,
            text="×",
            command=self.clear_search,
            state=tk.DISABLED,
            font=(UI_FONT, 10, "bold"),
            padx=6,
            pady=0,
            bd=0,
            relief="flat",
            cursor="hand2",
        )
        self.btn_clear_search.grid(row=0, column=1, sticky="ns")
        self._register_hover_button(self.btn_clear_search, role="input_ghost")

        self.side_search_controls = tk.Frame(self.toolbar_frame)
        self.side_search_controls.grid(row=0, column=2, sticky="e", padx=(10, 0))

        self.chk_only_pinned = tk.Checkbutton(
            self.side_search_controls,
            text="仅置顶",
            variable=self.only_pinned_var,
            command=self.refresh_tree_view,
            font=(UI_FONT, 9),
            cursor="hand2",
        )
        self.chk_only_pinned.pack(side="left")

        self.sort_controls = tk.Frame(self.toolbar_frame)
        self.sort_controls.grid(row=0, column=3, sticky="e", padx=(10, 0))
        self.sort_label = tk.Label(
            self.sort_controls, text="排序", anchor="w", font=(UI_FONT, 9)
        )
        self.sort_label.pack(side="left", padx=(0, 6))
        self.sort_menu = ttk.Combobox(
            self.sort_controls,
            textvariable=self.sort_var,
            values=("置顶优先", "最新优先", "最早优先"),
            state="readonly",
            width=9,
            font=(UI_FONT, 9),
        )
        self.sort_menu.bind(
            "<<ComboboxSelected>>",
            lambda _e: self.refresh_tree_view(keep_selection=True, keep_yview=False),
        )
        self.sort_menu.pack(side="left")

        self.toolbar_divider = tk.Frame(self.tree_frame, height=1)
        self.toolbar_divider.pack(side="top", fill="x")

        self.tree_summary_label = tk.Label(
            self.tree_frame,
            text="共 0 条",
            anchor="w",
            padx=10,
            pady=4,
            font=(UI_FONT, 8),
        )
        self.tree_summary_label.pack(side="top", fill="x")

        # 创建Treeview和滚动条
        self.tree = ttk.Treeview(
            self.tree_frame,
            columns=("类型", "时间", "内容"),
            show="tree headings",
            height=15,
        )
        self.tree.heading("#0", text="预览", anchor="center")
        self.tree.heading("类型", text="类型", anchor="center")
        self.tree.heading("时间", text="时间", anchor="center")
        self.tree.heading("内容", text="内容", anchor="w")
        self.tree.column(
            "#0",
            width=self.thumbnail_size[0] + preset["preview_col_extra"],
            stretch=False,
            anchor="center",
        )
        self.tree.column("类型", width=62, stretch=False, anchor="center")
        self.tree.column("时间", width=148, stretch=False, anchor="center")
        self.tree.column("内容", width=380, stretch=True, anchor="w")

        self.style.configure("Treeview", rowheight=self._get_tree_rowheight())

        # 右侧滚动条 + 顶部/底部跳转按钮
        self.scroll_frame = tk.Frame(self.tree_frame)
        self.scroll_frame.pack(side="right", fill="y")

        self.btn_scroll_top = tk.Button(
            self.scroll_frame,
            text="▲",
            width=2,
            command=self.scroll_to_top,
            font=(UI_FONT, 7),
            bd=0,
            relief="flat",
            cursor="hand2",
        )
        self.btn_scroll_top.pack(side="top", pady=(0, 1))
        self._register_hover_button(self.btn_scroll_top, role="ghost")

        self.tree_scrollbar = ModernVerticalScrollbar(
            self.scroll_frame, command=self.tree.yview, width=14, min_thumb_height=44
        )
        self.tree.configure(yscrollcommand=self._on_tree_yscroll)
        self.tree_scrollbar.pack(side="top", fill="y", expand=True)
        self.tree.bind(
            "<Configure>",
            self._on_tree_configure,
            add="+",
        )

        self.btn_scroll_bottom = tk.Button(
            self.scroll_frame,
            text="▼",
            width=2,
            command=self.scroll_to_bottom,
            font=(UI_FONT, 7),
            bd=0,
            relief="flat",
            cursor="hand2",
        )
        self.btn_scroll_bottom.pack(side="bottom", pady=(1, 0))
        self._register_hover_button(self.btn_scroll_bottom, role="ghost")

        self.tree.pack(side="left", fill="both", expand=True)
        self.empty_state_label = tk.Label(
            self.tree_frame,
            text="",
            justify="center",
            padx=24,
            pady=14,
            font=(UI_FONT, 10),
        )

        # ---- 右侧统一面板：上半部文件夹卡片（常驻可拖入）+ 下半部记录操作卡片 ----
        self.side_panel_inner = tk.Frame(self.side_panel)
        self.side_panel_inner.pack(
            fill="both",
            expand=True,
            padx=preset["side_inner_padx"],
            pady=preset["side_inner_pady"],
        )

        self.filter_panel = tk.Frame(
            self.side_panel_inner, padx=10, pady=8, bd=0, highlightthickness=1
        )
        self.filter_panel.pack(fill="both", expand=True, pady=(0, 8))

        self.folders_header_row = tk.Frame(self.filter_panel)
        self.folders_header_row.pack(fill="x", pady=(0, 6))
        self.side_folders_title = tk.Label(
            self.folders_header_row,
            text="文件夹分类",
            anchor="w",
            font=preset["title_font"],
        )
        self.side_folders_title.pack(side="left")
        self.folders_hint_label = tk.Label(
            self.folders_header_row,
            text="拖入归类",
            anchor="e",
            font=(UI_FONT, 8),
        )
        self.folders_hint_label.pack(side="right")

        self.folder_listbox = tk.Listbox(
            self.filter_panel,
            height=6,
            activestyle="none",
            font=(UI_FONT, 9),
            bd=0,
            highlightthickness=1,
            relief="flat",
            exportselection=False,
        )
        self.folder_listbox.pack(fill="both", expand=True, pady=(0, 8))
        self.folder_listbox.bind("<<ListboxSelect>>", self.on_folder_select)

        self.folder_buttons_frame = tk.Frame(self.filter_panel)
        self.folder_buttons_frame.pack(fill="x")
        for col in range(3):
            self.folder_buttons_frame.columnconfigure(col, weight=1)

        self.btn_new_folder = tk.Button(
            self.folder_buttons_frame,
            text="新建",
            command=self.create_folder,
            font=(UI_FONT, 9),
            pady=4,
            bd=0,
            relief="flat",
            highlightthickness=1,
            cursor="hand2",
        )
        self.btn_rename_folder = tk.Button(
            self.folder_buttons_frame,
            text="重命名",
            command=self.rename_selected_folder,
            font=(UI_FONT, 9),
            pady=4,
            bd=0,
            relief="flat",
            highlightthickness=1,
            cursor="hand2",
        )
        self.btn_delete_folder = tk.Button(
            self.folder_buttons_frame,
            text="删除",
            command=self.delete_selected_folder,
            font=(UI_FONT, 9),
            pady=4,
            bd=0,
            relief="flat",
            highlightthickness=1,
            cursor="hand2",
        )

        self.btn_new_folder.grid(row=0, column=0, sticky="ew", padx=(0, 4))
        self.btn_rename_folder.grid(row=0, column=1, sticky="ew", padx=2)
        self.btn_delete_folder.grid(row=0, column=2, sticky="ew", padx=(4, 0))
        self._register_hover_button(self.btn_new_folder, role="secondary")
        self._register_hover_button(self.btn_rename_folder, role="secondary")
        self._register_hover_button(self.btn_delete_folder, role="danger_soft")

        # 初始填充文件夹列表（日志加载后会刷新数量）
        self.refresh_folder_list(keep_selection=False)
        try:
            self.folder_listbox.selection_clear(0, tk.END)
            self.folder_listbox.selection_set(0)
            self.folder_listbox.activate(0)
        except Exception:
            pass

        # 下半部：记录操作卡片
        self.actions_panel = tk.Frame(
            self.side_panel_inner, padx=10, pady=8, bd=0, highlightthickness=1
        )
        self.actions_panel.pack(fill="x")
        self.actions_panel.bind("<Configure>", self._on_actions_panel_configure, add="+")

        self.side_actions_title = tk.Label(
            self.actions_panel,
            text="记录操作",
            anchor="w",
            font=preset["title_font"],
        )
        self.side_actions_title.pack(fill="x", pady=(0, 4))

        self.selection_context_label = tk.Label(
            self.actions_panel,
            text="未选择记录",
            anchor="w",
            justify="left",
            wraplength=220,
            font=(UI_FONT, 8),
        )
        self.selection_context_label.pack(fill="x", pady=(0, 8))

        self.side_buttons_frame = tk.Frame(self.actions_panel)
        self.side_buttons_frame.pack(fill="x")
        self.side_buttons_frame.columnconfigure(0, weight=1)
        self.side_buttons_frame.columnconfigure(1, weight=1)

        btn_kwargs = {
            "font": (UI_FONT, 9),
            "pady": 5,
            "bd": 0,
            "relief": "flat",
            "highlightthickness": 1,
            "cursor": "hand2",
        }
        self.btn_preview_selected = tk.Button(
            self.side_buttons_frame, text="预览", command=self.preview_selected, **btn_kwargs
        )
        self.btn_copy_selected = tk.Button(
            self.side_buttons_frame, text="复制", command=self.copy_selected, **btn_kwargs
        )
        self.btn_toggle_pin = tk.Button(
            self.side_buttons_frame, text="置顶选中", command=self.toggle_pin_selected, **btn_kwargs
        )
        self.btn_export_selected = tk.Button(
            self.side_buttons_frame, text="导出…", command=self.export_selected_record, **btn_kwargs
        )
        self.btn_delete_selected = tk.Button(
            self.side_buttons_frame, text="删除选中", command=self.delete_selected, **btn_kwargs
        )

        self.btn_preview_selected.grid(row=0, column=0, sticky="ew", padx=(0, 3), pady=(0, 6))
        self.btn_copy_selected.grid(row=0, column=1, sticky="ew", padx=(3, 0), pady=(0, 6))
        self.btn_toggle_pin.grid(row=1, column=0, sticky="ew", padx=(0, 3), pady=(0, 6))
        self.btn_export_selected.grid(row=1, column=1, sticky="ew", padx=(3, 0), pady=(0, 6))
        self.btn_delete_selected.grid(row=2, column=0, columnspan=2, sticky="ew")

        for b in (
            self.btn_preview_selected,
            self.btn_copy_selected,
            self.btn_toggle_pin,
            self.btn_export_selected,
        ):
            self._register_hover_button(b, role="secondary")
        self._register_hover_button(self.btn_delete_selected, role="danger_soft")

        self.side_help_hint = tk.Label(
            self.side_panel_inner,
            text="双击预览 · 右键双击删 · F1 快捷键",
            anchor="w",
            font=preset["help_font"],
        )
        self.side_help_hint.pack(fill="x", pady=(6, 2), padx=2)
        
        # 绑定右键：单击打开菜单，双击同一条记录无需确认直接永久删除，三击忽略防止连删下一行
        self.tree.bind("<Button-3>", self.show_context_menu)
        self.tree.bind("<Double-3>", self._on_tree_right_double_click)
        self.tree.bind("<Triple-3>", lambda _e: "break")
        
        # 绑定双击事件
        self.tree.bind("<Double-1>", self.show_content_preview)

        # 选中项变化：更新“置顶”按钮状态
        self.tree.bind("<<TreeviewSelect>>", self._on_tree_selection_change)

        # 拖动条目到文件夹列表：完成归类
        self.tree.bind("<ButtonPress-1>", self._on_tree_left_press, add="+")
        self.tree.bind("<B1-Motion>", self._on_tree_left_drag, add="+")
        self.tree.bind("<ButtonRelease-1>", self._on_tree_left_release, add="+")
        
        # 右键菜单使用 post（非阻塞）：点其它地方/滚轮/ESC 关闭菜单
        self.root.bind_all("<Button-1>", self._hide_context_menu, add="+")
        self.root.bind_all("<MouseWheel>", self._hide_context_menu, add="+")
        self.root.bind_all("<Escape>", self._hide_context_menu, add="+")
        self.root.bind_all("<Escape>", self._cancel_paned_drag, add="+")
        
        # 创建右键菜单
        self.context_menu = tk.Menu(root, tearoff=0)
        self.context_menu.add_command(
            label="预览", accelerator="Enter", command=self.preview_selected
        )
        self._menu_preview_index = self.context_menu.index("end")
        self.context_menu.add_command(
            label="复制", accelerator="Ctrl+C", command=self.copy_selected
        )
        self._menu_copy_index = self.context_menu.index("end")
        self.context_menu.add_command(
            label="置顶", accelerator="Ctrl+P", command=self.pin_selected
        )
        self._menu_pin_index = self.context_menu.index("end")
        self.context_menu.add_command(label="取消置顶", command=self.unpin_selected)
        self._menu_unpin_index = self.context_menu.index("end")
        self.context_menu.add_command(
            label="删除", accelerator="Delete", command=self.delete_selected
        )
        self._menu_delete_index = self.context_menu.index("end")
        self._bind_keyboard_shortcuts()

        # 应用初始主题
        self.apply_theme()

        # 创建系统托盘图标
        self.create_tray_icon()

        # 绑定窗口事件
        root.protocol("WM_DELETE_WINDOW", self.on_closing)
        root.bind("<Unmap>", self.on_minimize)
        root.bind("<Map>", self._on_window_restore, add="+")
        root.bind("<FocusOut>", self._on_window_focus_out, add="+")
        root.bind("<FocusIn>", self._on_window_focus_in, add="+")
        root.bind("<Configure>", self._on_root_configure_density, add="+")

        # 加载日志和图像缩略图
        self.load_log()

        # 启动自检去重：后台执行，避免影响正常使用
        self.root.after(200, self._start_startup_dedup_if_needed)

        # 开机自启模式：静默隐藏在托盘并开启低功耗监听（不读取启动前已有剪贴板）
        if self._autostart_launch:
            try:
                self.root.withdraw()
            except Exception:
                pass
            self._schedule_idle_memory_trim()
            self.start_monitoring()

    def _enqueue_event(self, event_type, **payload):
        self._event_queue.put({"type": event_type, **payload})

    def _bump_history_revision(self):
        try:
            self._history_revision += 1
        except Exception:
            self._history_revision = int(getattr(self, "_history_revision", 0) or 0) + 1

    def _render_status_text(self, base_text: str):
        suffix = getattr(self, "_status_suffix", "") or ""
        if suffix:
            return f"{base_text}  |  {suffix}"
        return base_text

    def _set_status_suffix(self, suffix: str):
        self._status_suffix = (suffix or "").strip()
        try:
            current = str(self.statusbar.cget("text") or "")
        except Exception:
            current = ""
        try:
            base = current.split("  |  ")[0]
            self.statusbar.config(text=self._render_status_text(base))
        except Exception:
            pass

    def _now_timestamp(self):
        return datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    def _compute_image_hash_from_pil(self, pil_img: Image.Image):
        """流式分条带计算 RGBA 像素 SHA-256（与整图转 RGBA 后哈希逐比特一致，大幅压低 4K 截图峰值内存）。"""
        try:
            w, h = pil_img.size
            hsh = hashlib.sha256()
            hsh.update(f"{w}x{h}".encode("utf-8"))
            max_strip_pixels = 262144  # 约 1 MB RGBA 缓冲
            if w * h <= max_strip_pixels:
                rgba = pil_img if pil_img.mode == "RGBA" else pil_img.convert("RGBA")
                payload = rgba.tobytes()
                hsh.update(payload)
                del payload
                if rgba is not pil_img:
                    rgba.close()
            else:
                strip_rows = max(1, min(256, (max_strip_pixels + w - 1) // max(1, w)))
                for y0 in range(0, h, strip_rows):
                    y1 = min(h, y0 + strip_rows)
                    crop = pil_img.crop((0, y0, w, y1))
                    rgba = crop if crop.mode == "RGBA" else crop.convert("RGBA")
                    payload = rgba.tobytes()
                    hsh.update(payload)
                    del payload
                    if rgba is not crop:
                        rgba.close()
                    crop.close()
            return hsh.hexdigest()
        except Exception:
            return None

    def _compute_image_hash_from_file(self, img_path: str):
        try:
            with Image.open(img_path) as img:
                img_copy = img.copy()
            return self._compute_image_hash_from_pil(img_copy)
        except Exception:
            return None

    def _start_startup_dedup_if_needed(self):
        if getattr(self, "_startup_dedup_started", False):
            return
        self._startup_dedup_started = True
        self._start_background_full_dedup(reason="启动自检")

    def _process_event_queue(self):
        processed = 0
        try:
            while True:
                event = self._event_queue.get_nowait()
                processed += 1
                event_type = event.get("type")

                if event_type == "status":
                    text = event.get("text", "")
                    self.statusbar.config(text=self._render_status_text(text))

                elif event_type == "new_text":
                    content = event.get("content", "")
                    self.write_log(content)

                elif event_type == "new_image":
                    self._queue_image_ingest(event.get("image_data"))

                elif event_type == "image_ingest_progress":
                    self._set_status_suffix(event.get("suffix", ""))

                elif event_type == "image_ingest_ready":
                    try:
                        self._apply_image_ingest_result(event)
                    except Exception as e:
                        logger.exception("应用剪贴板图片处理结果失败")
                        self.statusbar.config(text=f"图片保存失败: {e}")
                    finally:
                        self._finish_image_ingest()

                elif event_type == "image_ingest_failed":
                    self.statusbar.config(text=f"图片处理失败: {event.get('message', '未知错误')}")
                    self._finish_image_ingest()

                elif event_type == "full_dedup_progress":
                    if event.get("generation") == self._full_dedup_generation:
                        self._set_status_suffix(event.get("suffix", ""))

                elif event_type == "full_dedup_apply":
                    self._apply_full_dedup_result(event)

                elif event_type == "monitor_error":
                    message = event.get("message", "剪贴板访问失败。")
                    self.stop_monitoring()
                    self._update_header_status("error")
                    messagebox.showerror("错误", message, parent=self.root)

                elif event_type == "tray_show":
                    self._restore_window_from_tray()

                elif event_type == "tray_toggle":
                    try:
                        state = self.root.state()
                    except Exception:
                        state = "normal"

                    if state in ("withdrawn", "iconic"):
                        self._restore_window_from_tray()
                    else:
                        self.root.withdraw()
                        self._schedule_idle_memory_trim()

                elif event_type == "tray_toggle_autostart":
                    self.set_autostart(not bool(getattr(self, "autostart_enabled", False)))

                elif event_type == "tray_quit":
                    self._request_quit()

                else:
                    print(f"Unknown event: {event}")

        except queue.Empty:
            pass
        finally:
            if processed > 0 or self._image_ingest_active or self._quit_requested:
                self._event_poll_interval_ms = EVENT_POLL_ACTIVE_MS
            else:
                try:
                    hidden = self.root.state() in ("withdrawn", "iconic")
                except Exception:
                    hidden = False
                cap = EVENT_POLL_IDLE_MS if hidden else 200
                self._event_poll_interval_ms = min(cap, self._event_poll_interval_ms + 50)
            self.root.after(self._event_poll_interval_ms, self._process_event_queue)

    def _is_window_hidden(self):
        try:
            return self.root.state() in ("withdrawn", "iconic")
        except Exception:
            return False

    def _restore_trimmed_view_if_needed(self):
        need_tree = getattr(self, "_tree_trimmed", False)
        need_thumbs = getattr(self, "_thumbnails_trimmed", False)
        if not (need_tree or need_thumbs):
            return
        self._tree_trimmed = False
        self._thumbnails_trimmed = False
        saved = getattr(self, "_saved_view_before_trim", None)
        self._saved_view_before_trim = None
        if need_tree:
            self.refresh_folder_list(keep_selection=True)
        self.refresh_tree_view(keep_selection=not need_tree, keep_yview=not need_tree)
        if need_tree and saved:
            selected_ids, yview = saved
            try:
                existing = [rid for rid in selected_ids if self.tree.exists(rid)]
                if existing:
                    self.tree.selection_set(*existing)
                    self.tree.focus(existing[0])
                    self._update_pin_ui()
                if yview:
                    self.tree.yview_moveto(yview[0])
                    self._schedule_visible_thumbnails(delay_ms=10)
            except Exception:
                pass

    def _restore_window_from_tray(self):
        self._cancel_idle_memory_trim()
        self._cancel_visible_idle_trim()
        self._event_poll_interval_ms = EVENT_POLL_ACTIVE_MS
        self.root.deiconify()
        self.root.lift()
        try:
            self.root.focus_force()
        except Exception:
            pass
        self._restore_trimmed_view_if_needed()

    def _cancel_idle_memory_trim(self):
        after_id = getattr(self, "_memory_trim_after_id", None)
        if after_id is not None:
            try:
                self.root.after_cancel(after_id)
            except Exception:
                pass
            self._memory_trim_after_id = None

    def _schedule_idle_memory_trim(self, delay_ms=None):
        self._cancel_idle_memory_trim()
        self._cancel_visible_idle_trim()
        if not hasattr(self.root, "after"):
            return
        wait_ms = IDLE_MEMORY_TRIM_DELAY_MS if delay_ms is None else max(100, int(delay_ms))
        try:
            self._memory_trim_after_id = self.root.after(
                wait_ms, self._trim_memory_when_hidden
            )
        except Exception:
            self._memory_trim_after_id = None

    def _cancel_visible_idle_trim(self):
        after_id = getattr(self, "_visible_trim_after_id", None)
        if after_id is not None:
            try:
                self.root.after_cancel(after_id)
            except Exception:
                pass
            self._visible_trim_after_id = None

    def _schedule_visible_idle_trim(self, delay_ms=None):
        self._cancel_visible_idle_trim()
        if not hasattr(self.root, "after"):
            return
        wait_ms = VISIBLE_IDLE_TRIM_DELAY_MS if delay_ms is None else max(500, int(delay_ms))
        try:
            self._visible_trim_after_id = self.root.after(
                wait_ms, self._trim_memory_when_visible_idle
            )
        except Exception:
            self._visible_trim_after_id = None

    def _trim_memory_when_visible_idle(self):
        self._visible_trim_after_id = None
        if self._is_window_hidden():
            self._trim_memory_when_hidden()
            return
        # 可见但闲置时仅回收冷内存页与 Python 垃圾，不卸载可见列表与缩略图，避免界面闪烁
        gc.collect()
        trim_process_working_set()

    def _on_window_focus_out(self, event=None):
        if event is not None and event.widget != self.root:
            return
        if not self._is_window_hidden():
            self._schedule_visible_idle_trim()

    def _on_window_focus_in(self, event=None):
        if event is not None and event.widget != self.root:
            return
        self._cancel_visible_idle_trim()

    def _trim_memory_when_hidden(self):
        self._memory_trim_after_id = None
        try:
            if self.root.state() not in ("withdrawn", "iconic"):
                return
        except Exception:
            return

        children = ()
        try:
            children = tuple(self.tree.get_children())
        except Exception:
            children = ()

        had_thumbs = bool(self.thumbnail_cache)
        if had_thumbs:
            try:
                for iid in children:
                    if self.tree.item(iid, "image"):
                        self.tree.item(iid, image="")
            except Exception:
                pass
            self.thumbnail_cache.clear()
            if hasattr(self, "_attached_thumb_rows"):
                self._attached_thumb_rows.clear()
            self._thumbnails_trimmed = True

        # 隐藏到托盘待机时卸载 Treeview 行节点，释放 Tcl 对象堆内存
        if children and hasattr(self.tree, "delete"):
            try:
                sel = tuple(self.tree.selection()) if hasattr(self.tree, "selection") else ()
                yv = self.tree.yview() if hasattr(self.tree, "yview") else None
                self._saved_view_before_trim = (sel, yv)
            except Exception:
                self._saved_view_before_trim = None
            try:
                self.tree.delete(*children)
                if hasattr(self, "_image_row_paths"):
                    self._image_row_paths.clear()
                if hasattr(self, "_path_to_row_ids"):
                    self._path_to_row_ids.clear()
                if hasattr(self, "_attached_thumb_rows"):
                    self._attached_thumb_rows.clear()
                self._tree_trimmed = True
            except Exception:
                pass

        gc.collect()
        trim_process_working_set()

    def _on_window_restore(self, event=None):
        if event is not None and event.widget != self.root:
            return
        self._cancel_idle_memory_trim()
        self._cancel_visible_idle_trim()
        self._event_poll_interval_ms = EVENT_POLL_ACTIVE_MS
        self._restore_trimmed_view_if_needed()

    def _request_quit(self):
        if self._quit_requested:
            return
        self._quit_requested = True
        self._quit_deadline = time.monotonic() + QUIT_WAIT_TIMEOUT_SECONDS
        self.stop_monitoring()
        self._set_status_suffix("正在完成待处理图片…")
        self.root.after(100, self._try_finalize_quit)

    def _try_finalize_quit(self):
        monitor_alive = bool(self.monitoring_thread and self.monitoring_thread.is_alive())
        busy = (
            monitor_alive
            or self._image_ingest_active
            or self._pending_image_ingests
            or not self._event_queue.empty()
        )
        deadline = getattr(self, "_quit_deadline", 0.0) or 0.0
        if busy and time.monotonic() < deadline:
            self.root.after(100, self._try_finalize_quit)
            return
        if busy:
            logger.warning("后台任务未在 %.1f 秒内结束，执行退出兜底", QUIT_WAIT_TIMEOUT_SECONDS)
            self._set_status_suffix("后台任务超时，正在安全退出…")

        try:
            self._save_ui_settings()
            self._dedupe_all_sync(reason="退出自检")
            self.save_log(immediate=True)
        except Exception:
            logger.exception("退出前保存失败")
        try:
            if self.tray_icon:
                self.tray_icon.stop()
        except Exception:
            logger.exception("停止托盘图标失败")
        self.root.quit()

    def create_tray_icon(self):
        try:
            # 加载图标（找不到就用默认图标）
            if os.path.exists(self.icon_path):
                with Image.open(self.icon_path) as im:
                    icon = im.copy()
            else:
                icon = self.create_default_icon()

            # 调整图标大小
            icon = icon.resize((64, 64))
            
            # 创建菜单
            # 说明：Windows 下，左键点击托盘图标会触发“默认菜单项（default=True）”。
            # 用不可见的默认菜单项实现“左键切换显示/隐藏”，右键菜单提供“开机自启”勾选与“退出”。
            menu = (
                pystray.MenuItem(
                    "切换显示/隐藏",
                    self.toggle_window,
                    default=True,
                    visible=False,
                ),
                pystray.MenuItem(
                    "开机自启",
                    self._on_tray_toggle_autostart,
                    checked=lambda _item: bool(getattr(self, "autostart_enabled", False)),
                    enabled=lambda _item: autostart_store.is_supported(),
                ),
                pystray.Menu.SEPARATOR,
                pystray.MenuItem("退出", self.quit_app),
            )
            
            # 创建托盘图标
            self.tray_icon = pystray.Icon(
                "clipboard_logger",
                icon,
                "剪贴板记录器",
                menu
            )
            
            # 在新线程中运行托盘图标
            threading.Thread(target=self.tray_icon.run, daemon=True).start()
        except Exception as e:
            print(f"创建托盘图标失败: {e}")
            self.tray_icon = None

    def create_default_icon(self):
        size = 64
        image = Image.new('RGBA', (size, size), color=(0, 0, 0, 0))
        draw = ImageDraw.Draw(image)
        
        # 绘制剪贴板形状
        draw.rectangle([8, 8, size-8, size-8], outline=(0, 120, 212), width=2)
        draw.rectangle([size//2-10, 4, size//2+10, 12], fill=(0, 120, 212))
        draw.line([16, 24, size-16, 24], fill=(0, 120, 212), width=2)
        draw.line([16, 36, size-16, 36], fill=(0, 120, 212), width=2)
        draw.line([16, 48, size-16, 48], fill=(0, 120, 212), width=2)
        
        return image

    def show_window(self):
        self._enqueue_event("tray_show")

    def quit_app(self):
        self._enqueue_event("tray_quit")

    def toggle_window(self, *args, **kwargs):
        self._enqueue_event("tray_toggle")

    def _on_tray_toggle_autostart(self, *args, **kwargs):
        self._enqueue_event("tray_toggle_autostart")

    def _on_menu_toggle_autostart(self):
        self.set_autostart(bool(self.autostart_var.get()))

    def set_autostart(self, enabled: bool):
        target = bool(enabled)
        try:
            actual = autostart_store.set_autostart_enabled(target)
        except Exception as e:
            logger.exception("更新开机自启设置失败")
            if hasattr(self, "autostart_var"):
                self.autostart_var.set(bool(getattr(self, "autostart_enabled", False)))
            messagebox.showerror(
                "错误", f"更新开机自启设置失败：{e}", parent=self.root
            )
            return False

        self.autostart_enabled = bool(actual)
        if hasattr(self, "autostart_var"):
            self.autostart_var.set(self.autostart_enabled)
        if getattr(self, "tray_icon", None) is not None:
            try:
                self.tray_icon.update_menu()
            except Exception:
                pass
        if hasattr(self, "statusbar"):
            msg = "已开启开机自启（开机将静默隐藏到托盘）" if self.autostart_enabled else "已关闭开机自启"
            self.statusbar.config(text=self._render_status_text(msg))
        return self.autostart_enabled

    def on_minimize(self, event):
        if event.widget == self.root:
            self.root.withdraw()
            self._schedule_idle_memory_trim()

    def on_closing(self):
        self.root.withdraw()
        if hasattr(self, "_schedule_idle_memory_trim"):
            self._schedule_idle_memory_trim()
        if not self.ui_settings.get("tray_tip_shown", False):
            self.ui_settings["tray_tip_shown"] = True
            self._save_ui_settings()
            messagebox.showinfo(
                "仍在后台运行",
                "窗口已隐藏到系统托盘，剪贴板监控不会停止。\n\n"
                "左键单击托盘图标可重新显示窗口；需要完全退出时，"
                "请使用“程序 → 退出程序”或托盘右键菜单。",
                parent=self.root,
            )
        else:
            self._save_ui_settings()

    def _save_ui_settings(self):
        try:
            width, height = self._last_window_size
            settings_store.save_settings(
                self.settings_file,
                {
                    "theme": self.current_theme,
                    "window_size": [width, height],
                    "tray_tip_shown": self.ui_settings.get("tray_tip_shown", False),
                },
            )
        except Exception:
            logger.exception("保存界面设置失败")

    def change_theme(self, theme_name):
        if theme_name not in self.themes:
            return
        changed = self.current_theme != theme_name
        self.current_theme = theme_name
        if hasattr(self, "theme_var"):
            self.theme_var.set(theme_name)
        if changed and hasattr(self, "thumbnail_cache"):
            self.thumbnail_cache.clear()
        if changed and hasattr(self, "_attached_thumb_rows"):
            self._attached_thumb_rows.clear()
        self.apply_theme()
        if changed and hasattr(self, "tree"):
            self.refresh_tree_view(keep_selection=True, keep_yview=True)
        self._save_ui_settings()

    @staticmethod
    def _scaled_min_window_size(root):
        """按 Tk 的点阵缩放提高最小高度，避免高 DPI 下控件被截断。"""
        try:
            scale = float(root.tk.call("tk", "scaling"))
        except (AttributeError, TypeError, ValueError, tk.TclError):
            scale = 96 / 72
        ratio = max(1.0, scale / (96 / 72))
        return 820, min(800, round(460 * ratio))

    def _determine_ui_density(self):
        """非最大化：紧凑；最大化：正常。"""
        try:
            return "normal" if self.root.state() == "zoomed" else "compact"
        except Exception:
            return "compact"

    def _get_ui_preset(self, density=None):
        density = density or getattr(self, "_ui_density", None) or "compact"
        preset = getattr(self, "_ui_density_presets", {}).get(density)
        if not preset:
            preset = getattr(self, "_ui_density_presets", {}).get("compact", {})
        return preset

    def _get_tree_rowheight(self):
        preset = self._get_ui_preset()
        thumb_h = int(self.thumbnail_size[1]) if getattr(self, "thumbnail_size", None) else 44
        return max(20, thumb_h + int(preset.get("tree_row_pad", 6)))

    def _on_root_configure_density(self, event=None):
        if event is not None and event.widget != self.root:
            return
        if event is not None:
            try:
                if self.root.state() == "normal" and event.width >= 820 and event.height >= 460:
                    self._last_window_size = (int(event.width), int(event.height))
            except Exception:
                pass
        if getattr(self, "_density_after_id", None):
            try:
                self.root.after_cancel(self._density_after_id)
            except Exception:
                pass
        self._density_after_id = self.root.after(150, self._apply_density_from_state)

    def _on_tree_configure(self, event=None):
        height = getattr(event, "height", None)
        if height is not None:
            try:
                height = int(height)
            except (TypeError, ValueError):
                height = None
        if height is not None:
            if height == getattr(self, "_last_tree_viewport_height", None):
                return
            self._last_tree_viewport_height = height
        self._schedule_visible_thumbnails(delay_ms=40)

    def _on_actions_panel_configure(self, event=None):
        if event is not None and event.widget != getattr(self, "actions_panel", None):
            return
        try:
            width = int(getattr(event, "width", 0) or 0)
        except (TypeError, ValueError):
            return
        if width <= 0:
            return
        target = max(180, width - 24)
        last = int(getattr(self, "_last_actions_wraplength", 220) or 220)
        if abs(target - last) < 8:
            return
        self._last_actions_wraplength = target
        try:
            self.selection_context_label.configure(wraplength=target)
        except Exception:
            pass

    def _clamp_sash_x(self, raw_x):
        try:
            total_w = int(self.main_paned.winfo_width())
            sash_w = int(self.main_paned.cget("sashwidth"))
            sash_pad = int(self.main_paned.cget("sashpad"))
        except Exception:
            return int(raw_x)
        if total_w <= 1:
            return int(raw_x)
        min_x = TREE_PANE_MINSIZE + sash_pad
        max_x = max(min_x, total_w - SIDE_PANE_MINSIZE - sash_w - sash_pad)
        return max(min_x, min(max_x, int(raw_x)))

    def _on_paned_press(self, event):
        try:
            hit = self.main_paned.identify(event.x, event.y)
        except Exception:
            hit = None
        if not hit or len(hit) < 2 or hit[1] != "sash":
            return None
        sash_index = int(hit[0])
        try:
            sx, _ = self.main_paned.sash_coord(sash_index)
        except Exception:
            return None
        clamped_x = self._clamp_sash_x(sx)
        self._sash_drag = {
            "index": sash_index,
            "offset_x": sx - event.x,
            "x": clamped_x,
        }
        try:
            self.main_paned.proxy_place(clamped_x, 0)
        except Exception:
            self._sash_drag = None
            return None
        return "break"

    def _on_paned_drag(self, event):
        drag = getattr(self, "_sash_drag", None)
        if not drag:
            return None
        clamped_x = self._clamp_sash_x(event.x + drag["offset_x"])
        drag["x"] = clamped_x
        try:
            self.main_paned.proxy_place(clamped_x, 0)
        except Exception:
            pass
        return "break"

    def _on_paned_release(self, event):
        drag = getattr(self, "_sash_drag", None)
        if not drag:
            return None
        self._sash_drag = None
        final_x = self._clamp_sash_x(drag["x"])
        try:
            self.main_paned.proxy_forget()
            self.main_paned.sash_place(drag["index"], final_x, 0)
            self.root.update_idletasks()
        except Exception:
            pass
        return "break"

    def _cancel_paned_drag(self, event=None):
        drag = getattr(self, "_sash_drag", None)
        if not drag:
            return None
        self._sash_drag = None
        try:
            self.main_paned.proxy_forget()
        except Exception:
            pass
        return "break"

    def _apply_density_from_state(self):
        self._density_after_id = None
        target = self._determine_ui_density()
        self._set_ui_density(target)

    def _set_ui_density(self, density, refresh_tree=True):
        density = density or "compact"
        if getattr(self, "_ui_density", None) == density:
            return

        self._ui_density = density
        preset = self._get_ui_preset(density)
        if preset.get("thumbnail_size"):
            self.thumbnail_size = preset["thumbnail_size"]
        self.thumbnail_cache = OrderedDict()
        if hasattr(self, "_attached_thumb_rows"):
            self._attached_thumb_rows.clear()

        try:
            self.button_frame.configure(
                padx=preset.get("button_frame_padx", 8),
                pady=preset.get("button_frame_pady", 2),
            )
        except Exception:
            pass
        try:
            self.main_paned.pack_configure(
                padx=preset.get("main_paned_padx", 8),
                pady=preset.get("main_paned_pady", 4),
            )
        except Exception:
            pass
        try:
            self.side_panel_inner.pack_configure(
                padx=preset.get("side_inner_padx", 8),
                pady=preset.get("side_inner_pady", 8),
            )
        except Exception:
            pass

        for title in (
            getattr(self, "side_folders_title", None),
            getattr(self, "side_actions_title", None),
        ):
            if not title:
                continue
            try:
                title.configure(font=preset.get("title_font"))
            except Exception:
                pass

        try:
            self.side_help_hint.configure(font=preset.get("help_font"))
        except Exception:
            pass

        try:
            self.tree.column(
                "#0",
                width=self.thumbnail_size[0] + int(preset.get("preview_col_extra", 14)),
                stretch=False,
                anchor="center",
            )
        except Exception:
            pass

        try:
            self.apply_theme()
        except Exception:
            pass

        if refresh_tree:
            try:
                self.refresh_tree_view(keep_selection=True, keep_yview=True)
            except Exception:
                pass

    def _register_hover_button(self, button, *, role="secondary"):
        self._hover_buttons.append((button, role))

        def _colors_for(cur_role):
            theme = self.themes[self.current_theme]
            if cur_role == "monitor":
                bg = theme["danger_bg"] if self.is_monitoring else theme["primary_bg"]
                hv = theme["danger_hover"] if self.is_monitoring else theme["primary_hover"]
                return bg, hv
            if cur_role == "danger_soft":
                return theme["danger_soft_bg"], theme["danger_soft_hover"]
            if cur_role == "input_ghost":
                return theme["surface_alt"], theme["button_hover"]
            if cur_role == "ghost":
                return theme["surface"], theme["button_hover"]
            return theme["button_bg"], theme["button_hover"]

        def _on_enter(_event):
            try:
                if str(button.cget("state")) == tk.DISABLED:
                    return
                _, hv = _colors_for(role)
                button.configure(bg=hv)
            except Exception:
                pass

        def _on_leave(_event):
            try:
                bg, _ = _colors_for(role)
                button.configure(bg=bg)
            except Exception:
                pass

        button.bind("<Enter>", _on_enter, add="+")
        button.bind("<Leave>", _on_leave, add="+")

    def apply_theme(self):
        theme = self.themes[self.current_theme]
        preset = self._get_ui_preset()

        # 统一使用 clam 主题，确保亮/暗双主题下的 Treeview 表头、滚动条与 Combobox 完全可控
        try:
            self.style.theme_use("clam")
        except Exception:
            pass

        self.root.configure(bg=theme["bg"])
        try:
            self.header_frame.configure(bg=theme["surface"])
            self.header_right.configure(bg=theme["surface"])
            self.header_title.configure(bg=theme["surface"], fg=theme["fg"])
            self.header_subtitle.configure(bg=theme["surface"], fg=theme["muted_fg"])
            self.header_divider.configure(bg=theme["border_subtle"])
            self.button_frame.configure(bg=theme["surface"])
        except Exception:
            pass
        try:
            self.main_paned.configure(
                bg=theme["bg"],
                proxybackground=theme["primary_bg"],
            )
            self.side_panel.configure(bg=theme["bg"])
            self.side_panel_inner.configure(bg=theme["bg"])
            self.side_help_hint.configure(bg=theme["bg"], fg=theme["muted_fg"])
        except Exception:
            pass
        try:
            self.tree_frame.configure(
                bg=theme["surface"],
                highlightbackground=theme["border_subtle"],
                highlightcolor=theme["border_subtle"],
            )
            self.toolbar_frame.configure(bg=theme["surface"])
            self.toolbar_divider.configure(bg=theme["border_subtle"])
            self.side_search_controls.configure(bg=theme["surface"])
            self.sort_controls.configure(bg=theme["surface"])
            self.search_box_wrap.configure(
                bg=theme["surface_alt"],
                highlightbackground=theme["border"],
                highlightcolor=theme["primary_bg"],
            )
            self.scroll_frame.configure(bg=theme["surface"])
            self.tree_summary_label.configure(
                bg=theme["surface_alt"], fg=theme["muted_fg"]
            )
            self.empty_state_label.configure(
                bg=theme["surface"], fg=theme["muted_fg"]
            )
        except Exception:
            pass
        try:
            for card in (self.filter_panel, self.actions_panel):
                card.configure(
                    bg=theme["surface"],
                    highlightbackground=theme["border_subtle"],
                    highlightcolor=theme["border_subtle"],
                )
            for inner in (
                self.folders_header_row,
                self.folder_buttons_frame,
                self.side_buttons_frame,
            ):
                inner.configure(bg=theme["surface"])
        except Exception:
            pass

        self._update_header_status()
        self._apply_monitor_button_style()

        for widget in (
            self.side_search_title,
            self.side_folders_title,
            self.side_actions_title,
            self.sort_label,
        ):
            try:
                widget.configure(bg=theme["surface"], fg=theme["fg"])
            except Exception:
                pass

        for muted_widget in (self.folders_hint_label, self.selection_context_label):
            try:
                muted_widget.configure(bg=theme["surface"], fg=theme["muted_fg"])
            except Exception:
                pass

        try:
            self.side_search_entry.configure(
                bg=theme["surface_alt"],
                fg=theme["text_fg"],
                insertbackground=theme["fg"],
            )
        except Exception:
            pass
        try:
            self.chk_only_pinned.configure(
                bg=theme["surface"],
                fg=theme["fg"],
                activebackground=theme["surface"],
                activeforeground=theme["fg"],
                selectcolor=theme["surface_alt"],
            )
        except Exception:
            pass

        try:
            self.folder_listbox.configure(
                bg=theme["surface_alt"],
                fg=theme["text_fg"],
                selectbackground=theme["select_bg"],
                selectforeground=theme["select_fg"],
                highlightbackground=theme["border_subtle"],
                highlightcolor=theme["primary_bg"],
            )
        except Exception:
            pass

        # 分角色统一样式：次级按钮 / 柔红危险按钮 / 轻量幽灵按钮
        for btn in (
            self.btn_new_folder,
            self.btn_rename_folder,
            self.btn_preview_selected,
            self.btn_copy_selected,
            self.btn_toggle_pin,
            self.btn_export_selected,
        ):
            try:
                btn.configure(
                    bg=theme["button_bg"],
                    fg=theme["button_fg"],
                    activebackground=theme["button_hover"],
                    activeforeground=theme["button_fg"],
                    disabledforeground=theme["button_disabled_fg"],
                    highlightbackground=theme["border"],
                    highlightcolor=theme["primary_bg"],
                )
            except Exception:
                pass

        for btn in (self.clear_button, self.btn_delete_folder, self.btn_delete_selected):
            try:
                btn.configure(
                    bg=theme["danger_soft_bg"],
                    fg=theme["danger_soft_fg"],
                    activebackground=theme["danger_soft_hover"],
                    activeforeground=theme["danger_soft_fg"],
                    disabledforeground=theme["button_disabled_fg"],
                    highlightbackground=theme["border_subtle"],
                    highlightcolor=theme["danger_bg"],
                )
            except Exception:
                pass

        for btn in (self.btn_scroll_top, self.btn_scroll_bottom):
            try:
                btn.configure(
                    bg=theme["surface"],
                    fg=theme["muted_fg"],
                    activebackground=theme["button_hover"],
                    activeforeground=theme["fg"],
                )
            except Exception:
                pass

        try:
            self.btn_clear_search.configure(
                bg=theme["surface_alt"],
                fg=theme["muted_fg"],
                activebackground=theme["button_hover"],
                activeforeground=theme["fg"],
                disabledforeground=theme["border"],
            )
        except Exception:
            pass

        # ttk Combobox & 下拉弹窗配色
        try:
            self.style.configure(
                "TCombobox",
                fieldbackground=theme["surface_alt"],
                background=theme["button_bg"],
                foreground=theme["text_fg"],
                arrowcolor=theme["muted_fg"],
                bordercolor=theme["border"],
                lightcolor=theme["border"],
                darkcolor=theme["border"],
                padding=(6, 3),
            )
            self.style.map(
                "TCombobox",
                fieldbackground=[("readonly", theme["surface_alt"])],
                foreground=[("readonly", theme["text_fg"])],
                selectbackground=[("readonly", theme["surface_alt"])],
                selectforeground=[("readonly", theme["text_fg"])],
            )
            self.root.option_add("*TCombobox*Listbox*Background", theme["surface"])
            self.root.option_add("*TCombobox*Listbox*Foreground", theme["text_fg"])
            self.root.option_add("*TCombobox*Listbox*selectBackground", theme["select_bg"])
            self.root.option_add("*TCombobox*Listbox*selectForeground", theme["select_fg"])
        except Exception:
            pass

        # 滚动条配色（主列表高对比度圆角胶囊滑块 + 预览弹窗 ttk 滚动条）
        try:
            if hasattr(self, "tree_scrollbar") and hasattr(self.tree_scrollbar, "apply_colors"):
                self.tree_scrollbar.apply_colors(
                    trough=theme["scroll_trough"],
                    thumb=theme["scroll_thumb"],
                    hover=theme["scroll_thumb_hover"],
                    pressed=theme["scroll_thumb_pressed"],
                )
        except Exception:
            pass
        try:
            self.style.configure(
                "Vertical.TScrollbar",
                background=theme["scroll_thumb"],
                troughcolor=theme["scroll_trough"],
                bordercolor=theme["scroll_thumb"],
                lightcolor=theme["scroll_thumb"],
                darkcolor=theme["scroll_thumb"],
                arrowcolor=theme["fg"],
                arrowsize=15,
                gripcount=0,
                relief="flat",
            )
            self.style.map(
                "Vertical.TScrollbar",
                background=[
                    ("pressed", theme["scroll_thumb_pressed"]),
                    ("active", theme["scroll_thumb_hover"]),
                ],
            )
            self.style.configure(
                "Horizontal.TScrollbar",
                background=theme["scroll_thumb"],
                troughcolor=theme["scroll_trough"],
                bordercolor=theme["scroll_thumb"],
                lightcolor=theme["scroll_thumb"],
                darkcolor=theme["scroll_thumb"],
                arrowcolor=theme["fg"],
                arrowsize=15,
                gripcount=0,
                relief="flat",
            )
            self.style.map(
                "Horizontal.TScrollbar",
                background=[
                    ("pressed", theme["scroll_thumb_pressed"]),
                    ("active", theme["scroll_thumb_hover"]),
                ],
            )
        except Exception:
            pass

        # Treeview 与表头配色（斑马纹 + 柔和蓝选中 + 暖琥珀置顶）
        self.style.configure(
            "Treeview",
            rowheight=self._get_tree_rowheight(),
            background=theme["surface"],
            foreground=theme["text_fg"],
            fieldbackground=theme["surface"],
            bordercolor=theme["surface"],
            lightcolor=theme["surface"],
            darkcolor=theme["surface"],
            borderwidth=0,
            font=preset.get("tree_font"),
        )
        self.style.map(
            "Treeview",
            background=[("selected", theme["select_bg"])],
            foreground=[("selected", theme["select_fg"])],
        )

        try:
            self.tree.tag_configure(
                "even", background=theme["surface"], foreground=theme["text_fg"]
            )
            self.tree.tag_configure(
                "odd", background=theme["surface_alt"], foreground=theme["text_fg"]
            )
            self.tree.tag_configure(
                "pinned", background=theme["pinned_bg"], foreground=theme["pinned_fg"]
            )
        except Exception:
            pass

        self.style.configure(
            "Treeview.Heading",
            background=theme["heading_bg"],
            foreground=theme["heading_fg"],
            bordercolor=theme["border_subtle"],
            lightcolor=theme["heading_bg"],
            darkcolor=theme["border_subtle"],
            relief="flat",
            font=preset.get("heading_font"),
            padding=preset.get("heading_padding"),
        )
        self.style.map(
            "Treeview.Heading",
            background=[("active", theme["button_hover"])],
        )

        try:
            self.statusbar_divider.configure(bg=theme["border_subtle"])
            self.statusbar.configure(bg=theme["status_bg"], fg=theme["status_fg"])
        except Exception:
            pass

    def _apply_monitor_button_style(self):
        """让唯一主操作始终具备明确的开始/停止视觉语义。"""
        theme = self.themes[self.current_theme]
        background = theme["danger_bg"] if self.is_monitoring else theme["primary_bg"]
        active = theme["danger_hover"] if self.is_monitoring else theme["primary_hover"]
        self.toggle_button.configure(
            bg=background,
            fg="#ffffff",
            activebackground=active,
            activeforeground="#ffffff",
        )

    def _update_header_status(self, state=None):
        """刷新顶部状态胶囊徽标：柔色胶囊底 + 彩色圆点 + 状态文字 · 记录数。"""
        if state is not None:
            self._monitor_state = state
        state = getattr(self, "_monitor_state", "idle")
        theme = self.themes[self.current_theme]
        mapping = {
            "idle": (
                theme.get("pill_idle_bg", theme["bg"]),
                theme["muted_fg"],
                theme.get("pill_idle_fg", theme["muted_fg"]),
                "未启动",
            ),
            "running": (
                theme.get("pill_run_bg", theme["bg"]),
                theme.get("pill_run_dot", "#22c55e"),
                theme.get("pill_run_fg", theme["fg"]),
                "监控中",
            ),
            "stopped": (
                theme.get("pill_idle_bg", theme["bg"]),
                theme["muted_fg"],
                theme.get("pill_idle_fg", theme["muted_fg"]),
                "已停止",
            ),
            "error": (
                theme.get("pill_err_bg", theme["bg"]),
                theme["danger_bg"],
                theme.get("pill_err_fg", theme["danger_bg"]),
                "剪贴板错误",
            ),
        }
        pill_bg, dot_color, text_fg, label = mapping.get(state, mapping["idle"])
        count = len(getattr(self, "clipboard_history", None) or [])
        try:
            self.status_pill.configure(
                bg=pill_bg,
                highlightbackground=theme.get("border_subtle", pill_bg),
                highlightcolor=theme.get("border_subtle", pill_bg),
            )
            self.status_dot.configure(bg=pill_bg, fg=dot_color)
            self.status_label.configure(
                bg=pill_bg, fg=text_fg, text=f"{label} · 共 {count} 条"
            )
        except Exception:
            pass

    def toggle_monitoring(self):
        if not self.is_monitoring:
            self.start_monitoring()
        else:
            self.stop_monitoring()

    @staticmethod
    def _hash_text(content):
        if content is None:
            return None
        try:
            return hashlib.sha256(str(content).encode("utf-8", errors="surrogatepass")).digest()
        except Exception:
            return None

    def _needs_full_dedup(self):
        last_clean = getattr(self, "_last_clean_dedup_revision", None)
        cur_rev = int(getattr(self, "_history_revision", 0) or 0)
        return last_clean is None or last_clean != cur_rev

    def start_monitoring(self):
        if self.is_monitoring:
            return
        self.previous_content = None
        self._previous_text_hash = None
        self.previous_image_hash = None
        self._last_clipboard_seq = get_clipboard_sequence_number()
        self._monitor_stop_event.clear()
        self.is_monitoring = True
        self.toggle_button.config(text="■ 停止监控")
        self._apply_monitor_button_style()
        self._update_header_status("running")
        self.statusbar.config(text=self._render_status_text("监控中（低功耗监听剪贴板变化）"))
        self.monitoring_thread = threading.Thread(target=self._monitor_clipboard, daemon=True)
        self.monitoring_thread.start()
        if self._needs_full_dedup():
            self._start_background_full_dedup(reason="开始监控自检")
        elif self._is_window_hidden():
            self._schedule_idle_memory_trim(delay_ms=HIDDEN_POST_SAVE_TRIM_DELAY_MS)
        else:
            self._schedule_visible_idle_trim(delay_ms=5000)

    def stop_monitoring(self):
        if not self.is_monitoring:
            return
        self.is_monitoring = False
        self._monitor_stop_event.set()
        self.toggle_button.config(text="▶ 开始监控")
        self._apply_monitor_button_style()
        self._update_header_status("stopped")
        self.statusbar.config(text=self._render_status_text("已停止监控"))
        if not self._quit_requested and self._needs_full_dedup():
            self._start_background_full_dedup(reason="停止监控自检")

    def _monitor_clipboard(self):
        consecutive_errors = 0  # 连续错误计数

        while self.is_monitoring and not self._monitor_stop_event.is_set():
            try:
                # Windows 零开销快速路径：仅当系统剪贴板序号变化时才打开剪贴板读取内容
                seq = get_clipboard_sequence_number()
                if seq is not None and seq != 0:
                    if self._last_clipboard_seq is None:
                        self._last_clipboard_seq = seq
                        self._monitor_stop_event.wait(CLIPBOARD_POLL_INTERVAL_SECONDS)
                        continue
                    if seq == self._last_clipboard_seq:
                        self._monitor_stop_event.wait(CLIPBOARD_POLL_INTERVAL_SECONDS)
                        continue

                # 首先尝试检查图片
                image_data = None
                if HAS_WIN32CLIPBOARD:
                    image_data = self._get_clipboard_image()

                if image_data:
                    # 如果剪贴板中有图片，处理图片
                    img_hash = self._hash_image(image_data)
                    if self.previous_image_hash != img_hash:
                        timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                        self.previous_image_hash = img_hash
                        self._enqueue_event("new_image", image_data=image_data)
                        self._enqueue_event("status", text=f"最后更新: {timestamp} (图片)")
                    if seq is not None and seq != 0:
                        self._last_clipboard_seq = seq
                    consecutive_errors = 0
                else:
                    # 如果剪贴板中没有图片，检查文本（仅保留 32 字节摘要对比，避免长期滞留大段文本）
                    current_content = pyperclip.paste()
                    text_hash = ClipboardLoggerApp._hash_text(current_content)
                    prev_hash = getattr(self, "_previous_text_hash", None)
                    if prev_hash is not None and text_hash != prev_hash:
                        timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                        self._previous_text_hash = text_hash
                        self.previous_content = ""
                        self._enqueue_event("new_text", content=current_content)
                        self._enqueue_event("status", text=f"最后更新: {timestamp}")
                    elif prev_hash is None:
                        self._previous_text_hash = text_hash
                        self.previous_content = ""
                        if seq is not None and seq != 0:
                            # 序号已变化说明是启动后的新复制内容，立即记录
                            timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                            self._enqueue_event("new_text", content=current_content)
                            self._enqueue_event("status", text=f"最后更新: {timestamp}")
                    del current_content
                    if seq is not None and seq != 0:
                        self._last_clipboard_seq = seq
                    consecutive_errors = 0
            except pyperclip.PyperclipException:
                consecutive_errors += 1
                # 静默处理：只在状态栏提示，不停止监控（不推进 seq 以便下次重试）
                timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                self._enqueue_event("status", text=f"{timestamp} 剪贴板忙，等待中... (已跳过{consecutive_errors}次)")
            except Exception:
                consecutive_errors += 1
                timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                self._enqueue_event("status", text=f"{timestamp} 剪贴板忙，等待中...")
            self._monitor_stop_event.wait(CLIPBOARD_POLL_INTERVAL_SECONDS)
    
    def _get_clipboard_image(self):
        """从剪贴板获取图片，包含重试机制"""
        image_data = None
        max_retries = 3
        retry_delay = 0.1  # 100ms

        for attempt in range(max_retries):
            try:
                win32clipboard.OpenClipboard()
                if win32clipboard.IsClipboardFormatAvailable(win32clipboard.CF_DIB):
                    # 处理位图格式
                    data = win32clipboard.GetClipboardData(win32clipboard.CF_DIB)
                    image_data = data
                win32clipboard.CloseClipboard()
                return image_data  # 成功则返回
            except Exception as e:
                try:
                    win32clipboard.CloseClipboard()
                except:
                    pass
                if attempt < max_retries - 1:
                    time.sleep(retry_delay)  # 等待后重试
                else:
                    print(f"获取剪贴板图片失败 (尝试 {attempt + 1}/{max_retries}): {e}")
        return image_data
        
    def _hash_image(self, image_data):
        """生成用于检测剪贴板图片变化的稳定哈希。"""
        if not image_data:
            return None
        return hashlib.sha256(image_data).digest()
        
    def write_log(self, content):
        # 忽略空白/不可见内容（例如只有空格、换行，或某些应用写入的零宽字符）
        if history_store.is_blank_text(content):
            try:
                self.statusbar.config(text="空白内容已忽略")
            except Exception:
                pass
            return

        now_ts = self._now_timestamp()
        content_str = str(content)
        text_hash = ClipboardLoggerApp._hash_text(content_str)
        fast_created_record = None

        # O(1) 零扫描快路径：索引同步且确认新文本在历史中不存在时，避免遍历数千条冷历史字典
        if (
            text_hash is not None
            and hasattr(self, "_is_record_index_synced")
            and self._is_record_index_synced()
            and text_hash not in self._text_hash_to_ids
        ):
            new_id = str(uuid.uuid4())
            fast_created_record = {
                "id": new_id,
                "timestamp": now_ts,
                "content": content_str,
                "type": "text",
                "pinned": False,
                "folder_id": None,
            }
            self.clipboard_history.append(fast_created_record)
            self._index_add_record(fast_created_record, text_hash=text_hash)
        else:
            result = dedupe_rules.apply_new_text(
                self.clipboard_history,
                content=content_str,
                now_ts=now_ts,
                uuid_fn=lambda: str(uuid.uuid4()),
            )
            self.clipboard_history = result.history
            self._rebuild_record_index()
            if (
                len(result.created_ids) == 1
                and not result.updated_ids
                and not result.removed_ids
            ):
                fast_created_record = self._record_by_id.get(result.created_ids[0])

        if self._is_window_hidden():
            self._tree_trimmed = True
            self._schedule_idle_memory_trim(delay_ms=HIDDEN_POST_SAVE_TRIM_DELAY_MS)
        elif fast_created_record is not None and not getattr(self, "_tree_trimmed", False):
            self._apply_incremental_new_record_ui(fast_created_record)
        else:
            self.refresh_folder_list(keep_selection=True)
            self.refresh_tree_view(keep_selection=False, keep_yview=True)
        was_clean = (
            getattr(self, "_last_clean_dedup_revision", None)
            == int(getattr(self, "_history_revision", 0) or 0)
        )
        self._bump_history_revision()
        if was_clean:
            self._last_clean_dedup_revision = self._history_revision
        self.save_log()
    
    def format_content_for_display(self, content):
        """格式化内容用于在表格中显示"""
        if not content:
            return ""
            
        # 移除多余的空白行
        lines = content.strip().split('\n')
        # 如果内容超过1行，显示预览并添加省略号
        if len(lines) > 1:
            return lines[0][:50] + " ..."
        # 如果单行文本太长，截断显示
        elif len(content) > 50:
            return content[:50] + " ..."
        else:
            return content

    def _get_sidebar_help_text(self):
        return (
            "快速开始：① 点击开始监控 ② 复制文本或图片 ③ 在列表中搜索、预览或归类\n\n"
            "- Ctrl+F：聚焦搜索；F5：刷新；Ctrl+Q：退出\n"
            "- Enter/双击：预览；Ctrl+C：复制选中\n"
            "- Ctrl+P：切换置顶；Delete：确认后删除\n"
            "- 右键单击：打开操作菜单；右键双击：无需确认永久删除\n"
            "- 置顶：置顶内容会显示在最上方\n"
            "- 拖动条目到右侧文件夹：完成归类\n"
            "- 托盘：左键图标切换显示/隐藏，右键可退出\n"
        )

    def _set_help_text(self, text):
        try:
            self.side_help_body.configure(state=tk.NORMAL)
            self.side_help_body.delete("1.0", tk.END)
            self.side_help_body.insert("1.0", text)
            self.side_help_body.configure(state=tk.DISABLED)
        except Exception:
            pass

    def _on_side_panel_configure(self, event):
        # 保留占位：右侧面板未来可在这里做自适应布局
        return

    def _rebuild_folder_index(self):
        self._folder_name_by_id = {
            folder.get("id"): (folder.get("name") or None)
            for folder in getattr(self, "folders", [])
            if isinstance(folder, dict) and folder.get("id")
        }

    def _rebuild_record_index(self):
        record_by_id = {}
        text_hash_to_ids = {}
        image_hash_to_ids = {}
        missing_image_hash_ids = set()
        folder_counts = {}
        uncategorized_count = 0

        history = getattr(self, "clipboard_history", []) or []
        for record in history:
            if not isinstance(record, dict):
                continue
            rid = record.get("id")
            if rid:
                record_by_id[rid] = record
            fid = record.get("folder_id")
            if fid:
                folder_counts[fid] = folder_counts.get(fid, 0) + 1
            else:
                uncategorized_count += 1
            rec_type = record.get("type") or "text"
            if rec_type == "text" and rid:
                th = ClipboardLoggerApp._hash_text(record.get("content", ""))
                if th is not None:
                    text_hash_to_ids.setdefault(th, set()).add(rid)
            elif rec_type == "image" and rid:
                ih = record.get("image_hash")
                if ih:
                    image_hash_to_ids.setdefault(str(ih), set()).add(rid)
                elif record.get("content"):
                    missing_image_hash_ids.add(rid)

        self._record_by_id = record_by_id
        self._text_hash_to_ids = text_hash_to_ids
        self._image_hash_to_ids = image_hash_to_ids
        self._missing_image_hash_ids = missing_image_hash_ids
        self._folder_counts = folder_counts
        self._uncategorized_count = uncategorized_count
        self._index_synced_len = len(history)

    def _is_record_index_synced(self):
        history = getattr(self, "clipboard_history", None)
        if not isinstance(history, list):
            return False
        return (
            hasattr(self, "_text_hash_to_ids")
            and hasattr(self, "_image_hash_to_ids")
            and getattr(self, "_index_synced_len", -1) == len(history)
            and len(getattr(self, "_record_by_id", {})) == len(history)
        )

    def _index_add_record(self, record, *, text_hash=None):
        if not isinstance(record, dict):
            return
        rid = record.get("id")
        if rid:
            self._record_by_id[rid] = record
        fid = record.get("folder_id")
        if fid:
            self._folder_counts[fid] = self._folder_counts.get(fid, 0) + 1
        else:
            self._uncategorized_count = int(getattr(self, "_uncategorized_count", 0)) + 1
        rec_type = record.get("type") or "text"
        if rec_type == "text" and rid:
            th = text_hash if text_hash is not None else ClipboardLoggerApp._hash_text(record.get("content", ""))
            if th is not None:
                self._text_hash_to_ids.setdefault(th, set()).add(rid)
        elif rec_type == "image" and rid:
            ih = record.get("image_hash")
            if ih:
                self._image_hash_to_ids.setdefault(str(ih), set()).add(rid)
            elif record.get("content"):
                self._missing_image_hash_ids.add(rid)
        self._index_synced_len = len(getattr(self, "clipboard_history", []))

    def _index_remove_record(self, record):
        if not isinstance(record, dict):
            self._index_synced_len = -1
            return
        rid = record.get("id")
        if rid and hasattr(self, "_record_by_id"):
            self._record_by_id.pop(rid, None)
        fid = record.get("folder_id")
        if hasattr(self, "_folder_counts"):
            if fid:
                cur = self._folder_counts.get(fid, 0)
                if cur <= 1:
                    self._folder_counts.pop(fid, None)
                else:
                    self._folder_counts[fid] = cur - 1
            else:
                self._uncategorized_count = max(0, int(getattr(self, "_uncategorized_count", 0)) - 1)
        rec_type = record.get("type") or "text"
        if rec_type == "text" and rid and hasattr(self, "_text_hash_to_ids"):
            th = ClipboardLoggerApp._hash_text(record.get("content", ""))
            if th is not None and th in self._text_hash_to_ids:
                self._text_hash_to_ids[th].discard(rid)
                if not self._text_hash_to_ids[th]:
                    self._text_hash_to_ids.pop(th, None)
        elif rec_type == "image" and rid:
            ih = record.get("image_hash")
            if ih and hasattr(self, "_image_hash_to_ids") and str(ih) in self._image_hash_to_ids:
                self._image_hash_to_ids[str(ih)].discard(rid)
                if not self._image_hash_to_ids[str(ih)]:
                    self._image_hash_to_ids.pop(str(ih), None)
            if hasattr(self, "_missing_image_hash_ids"):
                self._missing_image_hash_ids.discard(rid)
        self._index_synced_len = len(getattr(self, "clipboard_history", []))

    def _update_folder_counts_incrementally_ui(self):
        if not hasattr(self, "folder_listbox") or not hasattr(self, "_folder_list_ids"):
            return False
        if len(self._folder_list_ids) < 2:
            return False
        if self._folder_list_ids[0] is not None or self._folder_list_ids[1] != UNCATEGORIZED_FOLDER_ID:
            return False
        try:
            sel = self.folder_listbox.curselection()
            total = len(self.clipboard_history)
            uncat = int(getattr(self, "_uncategorized_count", 0))
            self.folder_listbox.delete(0, 1)
            self.folder_listbox.insert(0, f"全部 ({total})")
            self.folder_listbox.insert(1, f"未分类 ({uncat})")
            if sel:
                self.folder_listbox.selection_clear(0, tk.END)
                self.folder_listbox.selection_set(int(sel[0]))
                self.folder_listbox.activate(int(sel[0]))
            return True
        except Exception:
            return False

    def _apply_incremental_new_record_ui(self, record):
        """单条全新记录 O(1) 增量插入列表与计数更新，避免复制瞬间重建数千行 Treeview。"""
        if not self._update_folder_counts_incrementally_ui():
            self.refresh_folder_list(keep_selection=True)
        query = self._get_filter_query()
        visible = self._is_record_visible(record, query=query)
        try:
            children = self.tree.get_children()
        except Exception:
            self.refresh_tree_view(keep_selection=False, keep_yview=True)
            return

        if visible:
            sort_mode = self.sort_var.get() if hasattr(self, "sort_var") else "置顶优先"
            if sort_mode == "最早优先":
                insert_pos = "end"
                row_idx = len(children)
            elif sort_mode == "最新优先":
                insert_pos = 0
                row_idx = 0
            else:
                # 置顶优先：新记录未置顶，插入在所有置顶行之后（通常 0~5 行）
                idx = 0
                for cid in children:
                    rec = self._record_by_id.get(cid)
                    if rec and rec.get("pinned"):
                        idx += 1
                    else:
                        break
                insert_pos = idx
                row_idx = idx
            # 保持与下一行交替的斑马纹配色
            if isinstance(insert_pos, int) and insert_pos < len(children):
                try:
                    next_tags = self.tree.item(children[insert_pos], "tags") or ()
                    if "even" in next_tags:
                        row_idx = 1
                    elif "odd" in next_tags:
                        row_idx = 0
                except Exception:
                    pass
            self._insert_record_row(
                record, check_visible=False, row_index=row_idx, insert_index=insert_pos
            )
            visible_count = len(children) + 1
            if record.get("type") == "image":
                self._schedule_visible_thumbnails(delay_ms=20)
        else:
            visible_count = len(children)
        self._update_tree_overview(visible_count)
        self._update_pin_ui()

    def load_folders(self):
        """加载并迁移文件夹配置。"""
        try:
            self.folders, migrated = folder_store.load_folders(
                self.folders_file,
                uuid_fn=lambda: str(uuid.uuid4()),
            )
            if migrated:
                self.save_folders()
        except Exception:
            logger.exception("加载文件夹失败，已回退到默认文件夹")
            self.folders = folder_store.default_folders(
                uuid_fn=lambda: str(uuid.uuid4()),
            )
        self._rebuild_folder_index()

    def save_folders(self):
        try:
            folder_store.save_folders(self.folders_file, self.folders)
        except Exception as e:
            logger.exception("保存文件夹失败")
            messagebox.showerror("错误", f"保存文件夹失败: {e}", parent=self.root)

    def get_folder_name(self, folder_id):
        if not folder_id:
            return None
        cache = getattr(self, "_folder_name_by_id", None)
        if isinstance(cache, dict) and len(cache) == len(getattr(self, "folders", [])):
            return cache.get(folder_id)
        for folder in self.folders:
            if folder.get("id") == folder_id:
                return folder.get("name") or None
        return None

    def refresh_folder_list(self, keep_selection=True):
        if not hasattr(self, "folder_listbox"):
            return

        selected_id = self.current_folder_id if keep_selection else None

        counts = {}
        uncategorized = 0
        for record in self.clipboard_history:
            fid = record.get("folder_id")
            if fid:
                counts[fid] = counts.get(fid, 0) + 1
            else:
                uncategorized += 1

        items = []
        ids = []
        total = len(self.clipboard_history)
        items.append(f"全部 ({total})")
        ids.append(None)
        items.append(f"未分类 ({uncategorized})")
        ids.append(UNCATEGORIZED_FOLDER_ID)

        for folder in self.folders:
            folder_id = folder.get("id")
            name = str(folder.get("name") or "").strip() or "未命名"
            if not folder_id:
                continue
            items.append(f"{name} ({counts.get(folder_id, 0)})")
            ids.append(folder_id)

        self._folder_list_ids = ids

        try:
            self.folder_listbox.delete(0, tk.END)
            for item in items:
                self.folder_listbox.insert(tk.END, item)
        except Exception:
            return

        # 恢复选择
        if selected_id not in self._folder_list_ids:
            selected_id = None
            self.current_folder_id = None

        try:
            index = self._folder_list_ids.index(selected_id)
        except ValueError:
            index = 0
            self.current_folder_id = None

        try:
            self.folder_listbox.selection_clear(0, tk.END)
            self.folder_listbox.selection_set(index)
            self.folder_listbox.activate(index)
        except Exception:
            pass
        self._update_folder_action_ui()

    def _get_selected_folder_list_index(self):
        try:
            sel = self.folder_listbox.curselection()
            return int(sel[0]) if sel else None
        except Exception:
            return None

    def _get_selected_folder_id(self):
        index = self._get_selected_folder_list_index()
        if index is None:
            return None
        if 0 <= index < len(self._folder_list_ids):
            return self._folder_list_ids[index]
        return None

    def _update_folder_action_ui(self):
        folder_id = self._get_selected_folder_id()
        state = (
            tk.NORMAL
            if folder_id not in (None, UNCATEGORIZED_FOLDER_ID)
            else tk.DISABLED
        )
        self.btn_rename_folder.configure(state=state)
        self.btn_delete_folder.configure(state=state)

    def on_folder_select(self, event=None):
        folder_id = self._get_selected_folder_id()
        self.current_folder_id = folder_id
        self._update_folder_action_ui()
        self.refresh_tree_view(keep_selection=False, keep_yview=False)
        self._update_pin_ui()

    def create_folder(self):
        name = simpledialog.askstring("新建文件夹", "请输入文件夹名称：", parent=self.root)
        if name is None:
            return
        name = name.strip()
        if not name:
            messagebox.showerror("错误", "文件夹名称不能为空。", parent=self.root)
            return

        folder = {"id": str(uuid.uuid4()), "name": name}
        self.folders.append(folder)
        self._rebuild_folder_index()
        self.save_folders()
        self.refresh_folder_list(keep_selection=True)

        # 选中新建文件夹并切换视图
        self.current_folder_id = folder["id"]
        self.refresh_folder_list(keep_selection=True)
        self.refresh_tree_view(keep_selection=False, keep_yview=False)

    def _rename_folder_by_id(self, folder_id):
        if not folder_id or folder_id in (None, UNCATEGORIZED_FOLDER_ID):
            return
        current_name = self.get_folder_name(folder_id) or ""
        new_name = simpledialog.askstring(
            "重命名文件夹", "请输入新的文件夹名称：", initialvalue=current_name, parent=self.root
        )
        if new_name is None:
            return
        new_name = new_name.strip()
        if not new_name:
            messagebox.showerror("错误", "文件夹名称不能为空。", parent=self.root)
            return

        for folder in self.folders:
            if folder.get("id") == folder_id:
                folder["name"] = new_name
                break
        self._rebuild_folder_index()
        self.save_folders()
        self.refresh_folder_list(keep_selection=True)
        self.refresh_tree_view(keep_selection=True, keep_yview=True)

    def rename_selected_folder(self):
        folder_id = self._get_selected_folder_id()
        if folder_id in (None, UNCATEGORIZED_FOLDER_ID):
            messagebox.showinfo("提示", "“全部/未分类”无法重命名。", parent=self.root)
            return
        if not folder_id:
            return
        self._rename_folder_by_id(folder_id)

    def delete_selected_folder(self):
        folder_id = self._get_selected_folder_id()
        if folder_id in (None, UNCATEGORIZED_FOLDER_ID):
            messagebox.showinfo("提示", "“全部/未分类”无法删除。", parent=self.root)
            return
        if not folder_id:
            return

        folder_name = self.get_folder_name(folder_id) or "该文件夹"
        if not messagebox.askyesno(
            "确认", f"确定要删除“{folder_name}”吗？\n文件夹内的条目将变为“未分类”。", parent=self.root
        ):
            return

        self.folders = [f for f in self.folders if f.get("id") != folder_id]
        self._rebuild_folder_index()
        for record in self.clipboard_history:
            if record.get("folder_id") == folder_id:
                record["folder_id"] = None

        self.save_folders()
        self.save_log()
        self.current_folder_id = None
        self.refresh_folder_list(keep_selection=False)
        self.refresh_tree_view(keep_selection=False, keep_yview=False)

    def _on_search_changed(self, *_args):
        state = tk.NORMAL if self.search_var.get() else tk.DISABLED
        try:
            self.btn_clear_search.configure(state=state)
        except Exception:
            pass
        self._schedule_refresh_tree()

    def _focus_search(self, event=None):
        self.side_search_entry.focus_set()
        self.side_search_entry.select_range(0, tk.END)
        return "break"

    def _focused_widget_accepts_text(self):
        widget = self.root.focus_get()
        return isinstance(widget, (tk.Entry, tk.Text, ttk.Entry))

    def _run_record_shortcut(self, callback, event=None, *, tree_only=False):
        if self._focused_widget_accepts_text():
            return None
        if tree_only and self.root.focus_get() != self.tree:
            return None
        callback()
        return "break"

    def _bind_keyboard_shortcuts(self):
        bindings = {
            "<Control-f>": self._focus_search,
            "<Control-c>": lambda event: self._run_record_shortcut(
                self.copy_selected, event
            ),
            "<Control-e>": lambda event: self._run_record_shortcut(
                self.export_selected_record, event
            ),
            "<Control-p>": lambda event: self._run_record_shortcut(
                self.toggle_pin_selected, event
            ),
            "<Return>": lambda event: self._run_record_shortcut(
                self.preview_selected, event, tree_only=True
            ),
            "<Delete>": lambda event: self._run_record_shortcut(
                self.delete_selected, event, tree_only=True
            ),
            "<F5>": lambda event: (self.refresh_tree_view() or "break"),
            "<F1>": lambda event: (self.show_shortcuts_help() or "break"),
            "<Control-q>": lambda event: (self._request_quit() or "break"),
        }
        for sequence, callback in bindings.items():
            self.root.bind_all(sequence, callback, add="+")

    def clear_search(self):
        self.search_var.set("")
        self.side_search_entry.focus_set()

    def _schedule_refresh_tree(self):
        if self._refresh_tree_after_id is not None:
            try:
                self.root.after_cancel(self._refresh_tree_after_id)
            except Exception:
                pass
        self._refresh_tree_after_id = self.root.after(150, self.refresh_tree_view)

    def _get_filter_query(self):
        return (self.search_var.get() or "").strip().lower()

    def _is_record_visible(self, record, query=None):
        # 文件夹筛选
        if self.current_folder_id == UNCATEGORIZED_FOLDER_ID:
            if record.get("folder_id"):
                return False
        elif self.current_folder_id:
            if record.get("folder_id") != self.current_folder_id:
                return False

        if self.only_pinned_var.get() and not record.get("pinned"):
            return False

        if query is None:
            query = self._get_filter_query()
        if not query:
            return True

        record_type = record.get("type", "text")
        timestamp = str(record.get("timestamp", ""))
        content = str(record.get("content", ""))
        if record_type == "image":
            haystack = f"图片 {timestamp} {content}".lower()
        else:
            haystack = f"{timestamp} {content}".lower()
        return query in haystack

    def _iter_records_in_view_order(self):
        pinned = []
        others = []
        for idx, record in enumerate(self.clipboard_history):
            if record.get("pinned"):
                pinned.append((idx, record))
            else:
                others.append((idx, record))
        sort_mode = self.sort_var.get() if hasattr(self, "sort_var") else "置顶优先"
        if sort_mode in {"最新优先", "最早优先"}:
            reverse = sort_mode == "最新优先"
            key = lambda item: (str(item[1].get("timestamp", "")), item[0])
            pinned.sort(key=key, reverse=reverse)
            others.sort(key=key, reverse=reverse)
        return [item[1] for item in pinned] + [item[1] for item in others]

    def _format_record_display_text(self, record, *, image_exists=None):
        prefix_parts = []
        if record.get("pinned"):
            prefix_parts.append("置顶")

        # 在“全部”视图下显示文件夹标识，便于区分归类
        folder_id = record.get("folder_id")
        if self.current_folder_id is None and folder_id:
            folder_name = self.get_folder_name(folder_id)
            if folder_name:
                prefix_parts.append(folder_name)

        prefix = "".join(f"【{p}】" for p in prefix_parts)
        record_type = record.get("type", "text")
        if record_type == "image":
            if image_exists is False:
                return f"{prefix}[图片文件已丢失] {record.get('content', '')}"
            return f"{prefix}双击预览图片"

        return f"{prefix}{self.format_content_for_display(record.get('content', ''))}"

    @staticmethod
    def _format_record_type(record):
        return "图片" if record.get("type", "text") == "image" else "文本"

    def _resolve_image_path(self, filename):
        try:
            return str(image_store.resolve_image_path(self.images_dir, filename))
        except ValueError:
            logger.warning("拒绝访问不安全的图片路径: %s", filename)
            return None

    def _insert_record_row(self, record, *, check_visible=True, row_index=0, insert_index="end"):
        if not record:
            return
        record_id = record.get("id")
        if not record_id:
            return

        if check_visible:
            query = self._get_filter_query()
            if not self._is_record_visible(record, query=query):
                return

        if record.get("pinned"):
            tags = ("pinned",)
        else:
            tags = ("even",) if row_index % 2 == 0 else ("odd",)
        timestamp = record.get("timestamp", "")
        record_type = record.get("type", "text")
        type_label = self._format_record_type(record)

        if record_type == "image":
            img_filename = record.get("content", "")
            img_path = self._resolve_image_path(img_filename)
            img_exists = bool(img_path and os.path.exists(img_path))
            display_text = self._format_record_display_text(record, image_exists=img_exists)
            cached_thumb = ""
            if img_exists and img_path:
                self._image_row_paths[record_id] = img_path
                self._path_to_row_ids.setdefault(img_path, set()).add(record_id)
                if img_path in self.thumbnail_cache:
                    cached_thumb = self.thumbnail_cache[img_path]
                    self._attached_thumb_rows.add(record_id)
            self.tree.insert(
                "",
                insert_index,
                iid=record_id,
                text="",
                image=cached_thumb,
                values=(type_label, timestamp, display_text),
                tags=tags,
            )
            return

        display_text = self._format_record_display_text(record)
        self.tree.insert(
            "",
            insert_index,
            iid=record_id,
            values=(type_label, timestamp, display_text),
            tags=tags,
        )

    @staticmethod
    def _get_shortcuts_text():
        return (
            "Ctrl+F　聚焦搜索\n"
            "Enter　预览选中记录\n"
            "Ctrl+C　复制选中记录\n"
            "Ctrl+P　切换置顶\n"
            "Ctrl+E　导出选中记录\n"
            "Delete　确认删除选中记录\n"
            "F5　刷新列表\n"
            "Ctrl+Q　完全退出程序\n\n"
            "左键双击记录可以预览；右键双击记录无需确认直接永久删除；拖动记录到右侧文件夹可以归类。"
        )

    def show_shortcuts_help(self):
        messagebox.showinfo(
            "快捷键与使用说明", self._get_shortcuts_text(), parent=self.root
        )

    def show_privacy_help(self):
        messagebox.showinfo(
            "隐私说明",
            "剪贴板历史、图片、分类和界面设置只保存在本机程序目录。\n\n"
            "程序不会上传剪贴板内容，也不会保存搜索词或筛选条件。\n"
            "分享截图或错误日志前，请先检查并移除敏感信息。",
            parent=self.root,
        )

    @staticmethod
    def _get_about_text():
        return (
            f"剪贴板记录器 v{APP_VERSION}\n\n"
            "本地优先的文本与图片剪贴板历史管理工具。\n"
            f"作者：{APP_AUTHOR}\n"
            f"GitHub 仓库：{APP_REPO_URL}\n"
            "开源协议：MIT License"
        )

    def _open_repo_url(self, window=None):
        try:
            if os.name == "nt":
                os.startfile(APP_REPO_URL)
            else:
                import webbrowser

                webbrowser.open(APP_REPO_URL)
        except Exception as e:
            messagebox.showerror(
                "错误", f"无法打开浏览器：{e}", parent=window or self.root
            )

    def show_about(self):
        theme = self.themes[self.current_theme]
        about_win = tk.Toplevel(self.root)
        about_win.title("关于剪贴板记录器")
        about_win.resizable(False, False)
        about_win.configure(bg=theme["bg"])
        about_win.transient(self.root)

        try:
            about_win.iconbitmap(self.icon_path)
            if hasattr(self, "icon_photo"):
                about_win.iconphoto(True, self.icon_photo)
        except Exception:
            pass

        card = tk.Frame(
            about_win,
            bg=theme["surface"],
            padx=20,
            pady=18,
            bd=0,
            highlightthickness=1,
            highlightbackground=theme["border_subtle"],
        )
        card.pack(fill="both", expand=True, padx=14, pady=(14, 10))

        title_row = tk.Frame(card, bg=theme["surface"])
        title_row.pack(fill="x")
        tk.Label(
            title_row,
            text="剪贴板记录器",
            bg=theme["surface"],
            fg=theme["fg"],
            font=(UI_FONT, 13, "bold"),
        ).pack(side="left")
        tk.Label(
            title_row,
            text=f"v{APP_VERSION}",
            bg=theme["select_bg"],
            fg=theme["select_fg"],
            font=(UI_FONT, 8, "bold"),
            padx=7,
            pady=2,
        ).pack(side="left", padx=(8, 0))

        tk.Label(
            card,
            text="本地优先的文本与图片剪贴板历史管理工具。",
            bg=theme["surface"],
            fg=theme["muted_fg"],
            anchor="w",
            font=(UI_FONT, 9),
        ).pack(fill="x", pady=(6, 12))

        meta_frame = tk.Frame(card, bg=theme["surface"])
        meta_frame.pack(fill="x")

        tk.Label(
            meta_frame,
            text=f"作者：{APP_AUTHOR}",
            bg=theme["surface"],
            fg=theme["fg"],
            anchor="w",
            font=(UI_FONT, 9),
        ).pack(fill="x", pady=(0, 4))

        tk.Label(
            meta_frame,
            text="开源协议：MIT License",
            bg=theme["surface"],
            fg=theme["fg"],
            anchor="w",
            font=(UI_FONT, 9),
        ).pack(fill="x", pady=(0, 4))

        repo_row = tk.Frame(meta_frame, bg=theme["surface"])
        repo_row.pack(fill="x")
        tk.Label(
            repo_row,
            text="GitHub 仓库：",
            bg=theme["surface"],
            fg=theme["fg"],
            font=(UI_FONT, 9),
        ).pack(side="left")
        repo_link = tk.Label(
            repo_row,
            text=APP_REPO_URL,
            bg=theme["surface"],
            fg=theme["primary_bg"],
            font=(UI_FONT, 9, "underline"),
            cursor="hand2",
        )
        repo_link.pack(side="left")
        repo_link.bind("<Button-1>", lambda _e: self._open_repo_url(about_win))

        btn_bar = tk.Frame(about_win, bg=theme["bg"])
        btn_bar.pack(fill="x", padx=14, pady=(0, 14))

        tk.Button(
            btn_bar,
            text="打开 GitHub 仓库",
            command=lambda: self._open_repo_url(about_win),
            bg=theme["primary_bg"],
            fg="#ffffff",
            activebackground=theme["primary_hover"],
            activeforeground="#ffffff",
            font=(UI_FONT, 9, "bold"),
            padx=12,
            pady=5,
            bd=0,
            relief="flat",
            cursor="hand2",
        ).pack(side="left")

        tk.Button(
            btn_bar,
            text="复制链接",
            command=lambda: self.copy_to_clipboard(
                APP_REPO_URL, about_win, show_message=False
            ),
            bg=theme["button_bg"],
            fg=theme["button_fg"],
            activebackground=theme["button_hover"],
            activeforeground=theme["button_fg"],
            font=(UI_FONT, 9),
            padx=10,
            pady=5,
            bd=0,
            relief="flat",
            cursor="hand2",
        ).pack(side="left", padx=(8, 0))

        tk.Button(
            btn_bar,
            text="关闭",
            command=about_win.destroy,
            bg=theme["button_bg"],
            fg=theme["button_fg"],
            activebackground=theme["button_hover"],
            activeforeground=theme["button_fg"],
            font=(UI_FONT, 9),
            padx=12,
            pady=5,
            bd=0,
            relief="flat",
            cursor="hand2",
        ).pack(side="right")

        about_win.bind("<Escape>", lambda _e: about_win.destroy())
        about_win.update_idletasks()
        try:
            rx = self.root.winfo_rootx() + (self.root.winfo_width() - about_win.winfo_width()) // 2
            ry = self.root.winfo_rooty() + (self.root.winfo_height() - about_win.winfo_height()) // 2
            about_win.geometry(f"+{max(20, rx)}+{max(20, ry)}")
        except Exception:
            pass
        about_win.grab_set()
        about_win.focus_set()

    def _update_tree_overview(self, visible_count):
        total_count = len(self.clipboard_history)
        if self.current_folder_id == UNCATEGORIZED_FOLDER_ID:
            scope = "未分类"
        elif self.current_folder_id:
            scope = self.get_folder_name(self.current_folder_id) or "当前文件夹"
        else:
            scope = "全部"
        self.tree_summary_label.configure(
            text=f"{scope}：显示 {visible_count} / 共 {total_count} 条"
        )
        self.clear_button.configure(
            state=(tk.NORMAL if total_count else tk.DISABLED)
        )
        self._update_header_status()

        if visible_count:
            self.empty_state_label.place_forget()
            return
        if not total_count:
            message = "暂无剪贴板记录\n点击“开始监控”后复制文本或图片即可记录"
        elif self._get_filter_query() or self.only_pinned_var.get() or self.current_folder_id is not None:
            message = "当前筛选条件下没有记录\n可清空搜索、关闭“仅置顶”或切换文件夹"
        else:
            message = "暂无可显示的记录"
        self.empty_state_label.configure(text=message)
        self.empty_state_label.place(relx=0.5, rely=0.5, anchor="center")

    def refresh_tree_view(self, keep_selection=True, keep_yview=True):
        if self._refresh_tree_after_id is not None:
            try:
                self.root.after_cancel(self._refresh_tree_after_id)
            except Exception:
                pass
            self._refresh_tree_after_id = None
        
        selected_ids = []
        if keep_selection:
            try:
                selected_ids = list(self.tree.selection())
            except Exception:
                selected_ids = []

        yview = None
        if keep_yview:
            try:
                yview = self.tree.yview()
            except Exception:
                yview = None

        try:
            self.tree.delete(*self.tree.get_children())
        except Exception:
            for child in self.tree.get_children():
                try:
                    self.tree.delete(child)
                except Exception:
                    pass

        if hasattr(self, "_image_row_paths"):
            self._image_row_paths.clear()
        if hasattr(self, "_path_to_row_ids"):
            self._path_to_row_ids.clear()
        if hasattr(self, "_attached_thumb_rows"):
            self._attached_thumb_rows.clear()

        query = self._get_filter_query()
        visible_records = [
            record
            for record in self._iter_records_in_view_order()
            if self._is_record_visible(record, query=query)
        ]
        for idx, record in enumerate(visible_records):
            self._insert_record_row(record, check_visible=False, row_index=idx)

        existing_selected = [rid for rid in selected_ids if self.tree.exists(rid)]
        if existing_selected:
            try:
                self.tree.selection_set(*existing_selected)
                self.tree.focus(existing_selected[0])
                self.tree.see(existing_selected[0])
            except Exception:
                pass

        if yview:
            try:
                self.tree.yview_moveto(yview[0])
            except Exception:
                pass

        self._load_visible_thumbnails()
        self._schedule_visible_thumbnails(delay_ms=60)
        self._update_tree_overview(len(visible_records))
        self._update_pin_ui()

    def _on_tree_yscroll(self, first, last):
        try:
            self.tree_scrollbar.set(first, last)
        except Exception:
            pass
        self._schedule_visible_thumbnails(delay_ms=25)

    def _schedule_visible_thumbnails(self, delay_ms=25):
        if not getattr(self, "_image_row_paths", None):
            return
        if not hasattr(self, "root") or not hasattr(self.root, "after"):
            return
        after_id = getattr(self, "_thumb_load_after_id", None)
        if after_id is not None:
            try:
                self.root.after_cancel(after_id)
            except Exception:
                pass
        try:
            self._thumb_load_after_id = self.root.after(
                delay_ms, self._load_visible_thumbnails
            )
        except Exception:
            self._thumb_load_after_id = None

    def _get_visible_row_slice(self, total):
        if total <= 0:
            return 0, 0
        try:
            first_frac, last_frac = self.tree.yview()
            first_frac = max(0.0, min(1.0, float(first_frac)))
            last_frac = max(first_frac, min(1.0, float(last_frac)))
        except Exception:
            first_frac, last_frac = 0.0, 1.0

        # 窗口尚未完成首次布局时 yview 可能返回 (0.0, 1.0)，按视口估计高度截断首批渲染数量
        if first_frac <= 0.0 and last_frac >= 1.0 and total > 60:
            try:
                tree_h = int(self.tree.winfo_height())
            except Exception:
                tree_h = 0
            row_h = max(20, int(self._get_tree_rowheight()))
            est_rows = max(20, (tree_h // row_h) + 2) if tree_h > 40 else 30
            return 0, min(total, est_rows + THUMBNAIL_VIEWPORT_BUFFER)

        start = max(0, int(first_frac * total) - THUMBNAIL_VIEWPORT_BUFFER)
        end = min(total, int(last_frac * total + 0.999) + THUMBNAIL_VIEWPORT_BUFFER)
        return start, end

    def _load_visible_thumbnails(self):
        self._thumb_load_after_id = None
        image_rows = getattr(self, "_image_row_paths", None)
        if not image_rows:
            return
        try:
            children = self.tree.get_children()
        except Exception:
            return
        total = len(children)
        if total == 0:
            return

        start, end = self._get_visible_row_slice(total)
        window_ids = children[start:end]
        protected_paths = {
            image_rows[iid] for iid in window_ids if iid in image_rows
        }

        attached = getattr(self, "_attached_thumb_rows", None)
        if attached is None:
            attached = set()
            self._attached_thumb_rows = attached

        for iid in window_ids:
            img_path = image_rows.get(iid)
            if not img_path:
                continue
            if iid in attached and img_path in self.thumbnail_cache:
                if hasattr(self.thumbnail_cache, "move_to_end"):
                    self.thumbnail_cache.move_to_end(img_path)
                continue
            thumb = self.create_thumbnail(img_path, protected_paths=protected_paths)
            if thumb is not None:
                try:
                    self.tree.item(iid, image=thumb, text="")
                    attached.add(iid)
                except Exception:
                    pass

    def _set_record_pinned(self, record_id, pinned):
        record = self.get_record_by_id(record_id)
        if not record:
            return
        record["pinned"] = bool(pinned)
        self._bump_history_revision()
        self.save_log()
        self.refresh_tree_view(keep_selection=True, keep_yview=False)

    def toggle_pin_selected(self):
        self._hide_context_menu()
        selected_item = self.tree.selection()
        if not selected_item:
            messagebox.showinfo("提示", "请先选中一条记录。", parent=self.root)
            return

        record_id = selected_item[0]
        record = self.get_record_by_id(record_id)
        if not record:
            return

        self._set_record_pinned(record_id, not record.get("pinned"))

    def pin_selected(self):
        self._hide_context_menu()
        selected_item = self.tree.selection()
        if not selected_item:
            return
        self._set_record_pinned(selected_item[0], True)

    def unpin_selected(self):
        self._hide_context_menu()
        selected_item = self.tree.selection()
        if not selected_item:
            return
        self._set_record_pinned(selected_item[0], False)

    def _on_tree_selection_change(self, event=None):
        self._update_pin_ui()

    def _update_selection_context(self, record=None):
        label = getattr(self, "selection_context_label", None)
        if label is None:
            return
        if not record:
            label.configure(text="未选择记录")
            return

        type_label = self._format_record_type(record)
        timestamp = str(record.get("timestamp", "")).strip()
        folder_name = self.get_folder_name(record.get("folder_id")) or "未分类"
        details = [type_label, folder_name]
        if timestamp:
            details.append(timestamp)
        label.configure(text="已选择 · " + " · ".join(details))

    def _update_pin_ui(self):
        try:
            selected_item = self.tree.selection()
        except Exception:
            selected_item = ()

        action_buttons = (
            self.btn_preview_selected,
            self.btn_copy_selected,
            self.btn_toggle_pin,
            self.btn_delete_selected,
            self.btn_export_selected,
        )
        if not selected_item:
            self._update_selection_context()
            for button in action_buttons:
                button.configure(state=tk.DISABLED)
            self.btn_toggle_pin.configure(text="置顶选中")
            for index in (
                self._menu_preview_index,
                self._menu_copy_index,
                self._menu_pin_index,
                self._menu_unpin_index,
                self._menu_delete_index,
            ):
                self.context_menu.entryconfig(index, state=tk.DISABLED)
            return

        for button in action_buttons:
            button.configure(state=tk.NORMAL)
        self.context_menu.entryconfig(self._menu_preview_index, state=tk.NORMAL)
        self.context_menu.entryconfig(self._menu_copy_index, state=tk.NORMAL)
        self.context_menu.entryconfig(self._menu_delete_index, state=tk.NORMAL)

        record = self.get_record_by_id(selected_item[0])
        self._update_selection_context(record)
        pinned = bool(record.get("pinned")) if record else False

        try:
            self.btn_toggle_pin.configure(text="取消置顶" if pinned else "置顶选中", state=tk.NORMAL)
        except Exception:
            pass

        try:
            self.context_menu.entryconfig(
                self._menu_pin_index, state=(tk.DISABLED if pinned else tk.NORMAL)
            )
            self.context_menu.entryconfig(
                self._menu_unpin_index, state=(tk.NORMAL if pinned else tk.DISABLED)
            )
        except Exception:
            pass

    def _set_records_folder(self, record_ids, folder_id):
        changed = False
        for record_id in record_ids:
            record = self.get_record_by_id(record_id)
            if not record:
                continue
            if record.get("folder_id") != folder_id:
                record["folder_id"] = folder_id
                changed = True

        if not changed:
            return

        self._bump_history_revision()
        self.save_log()
        self.refresh_folder_list(keep_selection=True)
        self.refresh_tree_view(keep_selection=True, keep_yview=True)
        # 拖拽归类后自检去重：避免归类后同一文件夹出现重复内容
        self._start_background_full_dedup(reason="归类自检")

    def _cleanup_drag_state(self):
        ghost = self._drag_state.get("ghost")
        if ghost is not None:
            try:
                ghost.destroy()
            except Exception:
                pass

        self._drag_state.update(
            {"active": False, "item_id": None, "start_x": 0, "start_y": 0, "ghost": None}
        )

    def _on_tree_left_press(self, event):
        # 记录潜在拖动起点（不影响 Treeview 默认选择行为）
        try:
            item_id = self.tree.identify_row(event.y)
        except Exception:
            item_id = ""

        self._drag_state.update(
            {
                "active": False,
                "item_id": item_id or None,
                "start_x": event.x_root,
                "start_y": event.y_root,
            }
        )

    def _on_tree_left_drag(self, event):
        item_id = self._drag_state.get("item_id")
        if not item_id:
            return

        dx = abs(event.x_root - int(self._drag_state.get("start_x", 0)))
        dy = abs(event.y_root - int(self._drag_state.get("start_y", 0)))
        if not self._drag_state.get("active"):
            if dx < 6 and dy < 6:
                return
            self._drag_state["active"] = True
            try:
                theme = self.themes[self.current_theme]
                ghost = tk.Toplevel(self.root)
                ghost.overrideredirect(True)
                ghost.attributes("-topmost", True)
                ghost.configure(bg=theme["primary_bg"])
                label = tk.Label(
                    ghost,
                    text="拖动到右侧文件夹以归类",
                    padx=10,
                    pady=5,
                    bg=theme["primary_bg"],
                    fg="#ffffff",
                    font=(UI_FONT, 9, "bold"),
                )
                label.pack()
                self._drag_state["ghost"] = ghost
            except Exception:
                self._drag_state["ghost"] = None

        ghost = self._drag_state.get("ghost")
        if ghost is not None:
            try:
                ghost.geometry(f"+{event.x_root + 12}+{event.y_root + 12}")
            except Exception:
                pass

    def _on_tree_left_release(self, event):
        if not self._drag_state.get("active"):
            self._cleanup_drag_state()
            return

        try:
            widget = self.root.winfo_containing(event.x_root, event.y_root)
        except Exception:
            widget = None

        if widget != getattr(self, "folder_listbox", None):
            self._cleanup_drag_state()
            return

        # 计算落点对应的文件夹
        try:
            local_y = event.y_root - self.folder_listbox.winfo_rooty()
            index = int(self.folder_listbox.nearest(local_y))
        except Exception:
            self._cleanup_drag_state()
            return

        if index < 0 or index >= len(self._folder_list_ids):
            self._cleanup_drag_state()
            return

        target = self._folder_list_ids[index]
        # “全部”不是实际文件夹，忽略
        if target is None:
            self._cleanup_drag_state()
            return

        folder_id = None if target == UNCATEGORIZED_FOLDER_ID else target

        dragged_item = self._drag_state.get("item_id")
        selected = []
        try:
            selected = list(self.tree.selection())
        except Exception:
            selected = []

        if dragged_item and dragged_item in selected:
            record_ids = selected
        elif dragged_item:
            record_ids = [dragged_item]
        else:
            record_ids = selected

        self._set_records_folder(record_ids, folder_id)
        self._cleanup_drag_state()

    def _open_path(self, path):
        try:
            if os.name == "nt":
                os.startfile(path)
            elif sys.platform == "darwin":
                subprocess.Popen(["open", path])
            else:
                subprocess.Popen(["xdg-open", path])
        except Exception as e:
            messagebox.showerror("错误", f"无法打开：{path}\n{e}", parent=self.root)

    def open_images_dir(self):
        self._hide_context_menu()
        if not os.path.exists(self.images_dir):
            messagebox.showerror("错误", f"目录不存在：{self.images_dir}", parent=self.root)
            return
        self._open_path(self.images_dir)

    def scroll_to_top(self):
        """滚动列表到顶部"""
        children = self.tree.get_children()
        if children:
            self.tree.see(children[0])
            self.tree.yview_moveto(0)
            self._schedule_visible_thumbnails(delay_ms=10)

    def scroll_to_bottom(self):
        """滚动列表到底部"""
        children = self.tree.get_children()
        if children:
            self.tree.see(children[-1])
            self.tree.yview_moveto(1)
            self._schedule_visible_thumbnails(delay_ms=10)

    def open_log_file(self):
        self._hide_context_menu()
        if not os.path.exists(self.log_file):
            messagebox.showerror("错误", f"日志文件不存在：{self.log_file}", parent=self.root)
            return
        self._open_path(self.log_file)

    def _safe_filename(self, filename, fallback):
        if not filename:
            return fallback
        for ch in '<>:"/\\\\|?*':
            filename = filename.replace(ch, "-")
        filename = filename.strip().strip(".")
        return filename or fallback

    def export_selected_record(self):
        self._hide_context_menu()
        selected_item = self.tree.selection()
        if not selected_item:
            messagebox.showinfo("提示", "请先选中一条记录。", parent=self.root)
            return

        record_id = selected_item[0]
        record = self.get_record_by_id(record_id)
        if not record:
            messagebox.showerror("错误", "未找到对应记录。", parent=self.root)
            return

        if record.get("type") == "image":
            src_path = self._resolve_image_path(record.get("content", ""))
            if not src_path or not os.path.exists(src_path):
                messagebox.showerror("错误", f"图片文件未找到：{src_path}", parent=self.root)
                return

            initialfile = self._safe_filename(record.get("content"), "clipboard_image.png")
            dst_path = filedialog.asksaveasfilename(
                title="导出图片",
                initialfile=initialfile,
                defaultextension=".png",
                filetypes=[("PNG 图片", "*.png"), ("所有文件", "*.*")],
                parent=self.root,
            )
            if not dst_path:
                return

            try:
                shutil.copy2(src_path, dst_path)
                self.statusbar.config(text="已导出图片")
            except Exception as e:
                messagebox.showerror("错误", f"导出图片失败：{e}", parent=self.root)
            return

        # 文本记录
        ts = (record.get("timestamp") or "").replace(":", "-").replace(" ", "_")
        initialfile = self._safe_filename(f"clipboard_{ts}.txt" if ts else "clipboard.txt", "clipboard.txt")
        dst_path = filedialog.asksaveasfilename(
            title="导出文本",
            initialfile=initialfile,
            defaultextension=".txt",
            filetypes=[("文本文件", "*.txt"), ("所有文件", "*.*")],
            parent=self.root,
        )
        if not dst_path:
            return

        try:
            with open(dst_path, "w", encoding="utf-8") as f:
                f.write(record.get("content", ""))
            self.statusbar.config(text="已导出文本")
        except Exception as e:
            messagebox.showerror("错误", f"导出文本失败：{e}", parent=self.root)

    def _cancel_pending_context_menu(self):
        after_id = getattr(self, "_context_menu_after_id", None)
        if after_id is not None:
            try:
                self.root.after_cancel(after_id)
            except Exception:
                pass
            self._context_menu_after_id = None

    def _hide_context_menu(self, event=None):
        ClipboardLoggerApp._cancel_pending_context_menu(self)
        self._last_right_click = None
        if not getattr(self, "_context_menu_visible", False):
            return
        try:
            self.context_menu.unpost()
        except Exception:
            pass
        self._context_menu_visible = False

    def _fast_delete_on_right_double_click(self, row_id):
        ClipboardLoggerApp._cancel_pending_context_menu(self)
        self._hide_context_menu()
        self._last_right_click = None
        self._delete_record_by_id(row_id, confirm=False)
        if hasattr(self, "statusbar"):
            try:
                render = getattr(self, "_render_status_text", lambda s: s)
                self.statusbar.config(text=render("已永久删除选中记录"))
            except Exception:
                pass

    def _on_tree_right_double_click(self, event):
        row_id = self.tree.identify_row(event.y)
        if not row_id:
            self._hide_context_menu()
            return "break"
        last_click = getattr(self, "_last_right_click", None)
        if last_click and last_click[0] != row_id:
            return "break"
        ClipboardLoggerApp._fast_delete_on_right_double_click(self, row_id)
        return "break"

    def show_context_menu(self, event):
        row_id = self.tree.identify_row(event.y)
        if not row_id:
            self._hide_context_menu()
            return "break"

        now = time.monotonic()
        last_click = getattr(self, "_last_right_click", None)
        if (
            last_click
            and last_click[0] == row_id
            and (now - last_click[1]) * 1000.0 <= RIGHT_DOUBLE_CLICK_MS
        ):
            # 同一条记录在双击间隔内再次右击（即使轻微移动鼠标未触发系统 Double-3）：直接永久删除
            ClipboardLoggerApp._fast_delete_on_right_double_click(self, row_id)
            return "break"

        ClipboardLoggerApp._cancel_pending_context_menu(self)
        if getattr(self, "_context_menu_visible", False):
            try:
                self.context_menu.unpost()
            except Exception:
                pass
            self._context_menu_visible = False

        self.tree.selection_set(row_id)
        self.tree.focus(row_id)
        self._update_pin_ui()
        self._last_right_click = (row_id, now)

        x_root, y_root = event.x_root, event.y_root
        root = getattr(self, "root", None)
        if hasattr(root, "after"):
            def _open_delayed():
                self._context_menu_after_id = None
                self._last_right_click = None
                self._show_context_menu_now(x_root, y_root)

            self._context_menu_after_id = root.after(
                RIGHT_DOUBLE_CLICK_MS, _open_delayed
            )
        else:
            self._show_context_menu_now(x_root, y_root)
        return "break"

    def _show_context_menu_now(self, x_root, y_root):
        try:
            self.context_menu.unpost()
        except Exception:
            pass

        # 稍微偏移，避免菜单遮挡点击位置。
        try:
            self.context_menu.post(int(x_root) + 2, int(y_root) + 2)
            self._context_menu_visible = True
        except Exception:
            self._context_menu_visible = False

    def _delete_record_by_id(self, record_id, *, confirm=True):
        if not record_id:
            return

        record_to_delete = self.get_record_by_id(record_id)
        if not record_to_delete:
            try:
                self.tree.delete(record_id)
            except Exception:
                pass
            return

        if confirm and not messagebox.askyesno("确认", "确定要删除选中的记录吗？", parent=self.root):
            return

        image_filename = (
            record_to_delete.get("content")
            if record_to_delete.get("type") == "image"
            else None
        )
        self.delete_record(record_id)
        if image_filename:
            self._cleanup_removed_image_files([image_filename])
        try:
            self.tree.delete(record_id)
        except Exception:
            pass
        if hasattr(self, "_image_row_paths"):
            old_path = self._image_row_paths.pop(record_id, None)
            if old_path and hasattr(self, "_path_to_row_ids"):
                row_set = self._path_to_row_ids.get(old_path)
                if row_set is not None:
                    row_set.discard(record_id)
                    if not row_set:
                        self._path_to_row_ids.pop(old_path, None)
        if hasattr(self, "_attached_thumb_rows"):
            self._attached_thumb_rows.discard(record_id)
        self.refresh_folder_list(keep_selection=True)
        try:
            visible_count = len(self.tree.get_children())
        except Exception:
            visible_count = len(self.clipboard_history)
        self._update_tree_overview(visible_count)
        self._update_pin_ui()

    def show_content_preview(self, event):
        """双击记录显示内容预览"""
        selected_item = self.tree.selection()
        if not selected_item:
            return
        self.preview_selected()
    
    def preview_selected(self):
        """显示选中记录的完整内容"""
        self._hide_context_menu()
        selected_item = self.tree.selection()
        if not selected_item:
            return
            
        record_id = selected_item[0]
        record = self.get_record_by_id(record_id)
        
        if not record:
            return
            
        # 根据记录类型创建不同的预览窗口
        if record['type'] == 'image':
            self.preview_image(record)
        else:
            self.preview_text(record)
    
    def preview_image(self, record):
        """预览图片记录（支持自适应缩放/100%原图切换、滚轮缩放、主题适配与关闭释放内存）。"""
        img_filename = record["content"]
        img_path = self._resolve_image_path(img_filename)

        if not img_path or not os.path.exists(img_path):
            messagebox.showerror("错误", f"图片文件未找到: {img_path}", parent=self.root)
            return

        theme = self.themes[self.current_theme]
        preview_window = tk.Toplevel(self.root)
        preview_window.title(f"图片预览 - {img_filename}")
        preview_window.geometry("760x560")
        preview_window.minsize(420, 320)
        preview_window.resizable(True, True)
        preview_window.configure(bg=theme["bg"])

        if os.name == "nt":
            try:
                import ctypes

                hwnd = ctypes.windll.user32.GetParent(preview_window.winfo_id())
                style = ctypes.windll.user32.GetWindowLongW(hwnd, -16)
                style |= 0x00010000  # WS_MAXIMIZEBOX
                ctypes.windll.user32.SetWindowLongW(hwnd, -16, style)
            except Exception:
                pass

        try:
            preview_window.iconbitmap(self.icon_path)
            if hasattr(self, "icon_photo"):
                preview_window.iconphoto(True, self.icon_photo)
        except Exception:
            pass

        # 先固定底部操作栏，避免被画布挤压错位
        divider = tk.Frame(preview_window, height=1, bg=theme["border_subtle"])
        divider.pack(side="bottom", fill="x")

        button_frame = tk.Frame(preview_window, bg=theme["surface"], padx=12, pady=10)
        button_frame.pack(side="bottom", fill="x")

        # 画布容器
        canvas_frame = tk.Frame(preview_window, bg=theme["bg"])
        canvas_frame.pack(side="top", fill="both", expand=True)

        canvas = tk.Canvas(
            canvas_frame, bg=theme["bg"], bd=0, highlightthickness=0
        )
        scrollbar_y = ttk.Scrollbar(canvas_frame, orient="vertical", command=canvas.yview)
        scrollbar_x = ttk.Scrollbar(canvas_frame, orient="horizontal", command=canvas.xview)
        canvas.configure(yscrollcommand=scrollbar_y.set, xscrollcommand=scrollbar_x.set)

        scrollbar_y.pack(side="right", fill="y")
        scrollbar_x.pack(side="bottom", fill="x")
        canvas.pack(side="left", fill="both", expand=True)

        try:
            with Image.open(img_path) as image:
                source_image = image.copy()
            img_width, img_height = source_image.size
            state = {"mode": "fit", "scale": 1.0, "source": source_image, "item": None}

            info_label = tk.Label(
                button_frame,
                text=f"{img_width} × {img_height}",
                bg=theme["surface"],
                fg=theme["muted_fg"],
                font=(UI_FONT, 9),
            )
            info_label.pack(side="left", padx=(0, 12))

            def _render_image():
                src = state.get("source")
                if src is None:
                    return
                cw = max(200, canvas.winfo_width() or 720)
                ch = max(160, canvas.winfo_height() or 480)
                if state["mode"] == "fit":
                    scale = min(1.0, (cw - 24) / max(1, img_width), (ch - 24) / max(1, img_height))
                    state["scale"] = scale
                else:
                    scale = state["scale"]

                target_w = max(1, round(img_width * scale))
                target_h = max(1, round(img_height * scale))
                if target_w == img_width and target_h == img_height:
                    display_img = src
                else:
                    resampling = getattr(Image, "Resampling", Image).LANCZOS
                    display_img = src.resize((target_w, target_h), resampling)

                photo = ImageTk.PhotoImage(display_img)
                canvas.delete("all")
                ox = max(0, (cw - target_w) // 2)
                oy = max(0, (ch - target_h) // 2)
                canvas.create_image(ox, oy, image=photo, anchor="nw")
                canvas.configure(scrollregion=(0, 0, max(cw, target_w), max(ch, target_h)))
                canvas.image = photo
                pct = round(scale * 100)
                mode_label = "适应窗口" if state["mode"] == "fit" else f"{pct}%"
                info_label.configure(text=f"{img_width} × {img_height}  ·  {mode_label}")
                toggle_fit_btn.configure(
                    text="100% 原图" if state["mode"] == "fit" else "适应窗口"
                )

            def _toggle_fit():
                if state["mode"] == "fit":
                    state["mode"] = "custom"
                    state["scale"] = 1.0
                else:
                    state["mode"] = "fit"
                _render_image()

            def _on_wheel(event):
                if getattr(event, "state", 0) & 0x0004:  # Ctrl + 滚轮缩放
                    factor = 1.15 if event.delta > 0 else (1 / 1.15)
                    state["mode"] = "custom"
                    state["scale"] = min(4.0, max(0.1, state["scale"] * factor))
                    _render_image()
                    return "break"
                return None

            resize_job = {"id": None}

            def _on_canvas_configure(_event):
                if state["mode"] != "fit":
                    return
                if resize_job["id"] is not None:
                    try:
                        preview_window.after_cancel(resize_job["id"])
                    except Exception:
                        pass
                resize_job["id"] = preview_window.after(80, _render_image)

            def _on_destroy(event):
                if event.widget == preview_window:
                    canvas.image = None
                    state["source"] = None

            canvas.bind("<Configure>", _on_canvas_configure)
            canvas.bind("<MouseWheel>", _on_wheel)
            preview_window.bind("<Destroy>", _on_destroy)
            preview_window.bind("<Escape>", lambda _e: preview_window.destroy())

            copy_button = tk.Button(
                button_frame,
                text="复制到剪贴板",
                command=lambda: self.copy_image_to_clipboard(img_path, preview_window),
                bg=theme["primary_bg"],
                fg="#ffffff",
                activebackground=theme["primary_hover"],
                activeforeground="#ffffff",
                font=(UI_FONT, 9, "bold"),
                padx=12,
                pady=5,
                bd=0,
                relief="flat",
                cursor="hand2",
            )
            copy_button.pack(side="left")

            toggle_fit_btn = tk.Button(
                button_frame,
                text="100% 原图",
                command=_toggle_fit,
                bg=theme["button_bg"],
                fg=theme["button_fg"],
                activebackground=theme["button_hover"],
                activeforeground=theme["button_fg"],
                font=(UI_FONT, 9),
                padx=10,
                pady=5,
                bd=0,
                relief="flat",
                highlightthickness=1,
                highlightbackground=theme["border"],
                cursor="hand2",
            )
            toggle_fit_btn.pack(side="left", padx=(8, 0))

            close_button = tk.Button(
                button_frame,
                text="关闭",
                command=preview_window.destroy,
                bg=theme["button_bg"],
                fg=theme["button_fg"],
                activebackground=theme["button_hover"],
                activeforeground=theme["button_fg"],
                font=(UI_FONT, 9),
                padx=12,
                pady=5,
                bd=0,
                relief="flat",
                highlightthickness=1,
                highlightbackground=theme["border"],
                cursor="hand2",
            )
            close_button.pack(side="right")

            preview_window.after(20, _render_image)

        except Exception as e:
            messagebox.showerror("错误", f"无法加载图片: {e}", parent=preview_window)

    def preview_text(self, record):
        """预览文本记录（完整主题适配、字数统计与快捷键关闭）。"""
        content = record["content"]
        theme = self.themes[self.current_theme]

        preview_window = tk.Toplevel(self.root)
        preview_window.title("内容预览")
        preview_window.geometry("620x460")
        preview_window.minsize(400, 280)
        preview_window.resizable(True, True)
        preview_window.configure(bg=theme["bg"])

        if os.name == "nt":
            try:
                import ctypes

                hwnd = ctypes.windll.user32.GetParent(preview_window.winfo_id())
                style = ctypes.windll.user32.GetWindowLongW(hwnd, -16)
                style |= 0x00010000  # WS_MAXIMIZEBOX
                ctypes.windll.user32.SetWindowLongW(hwnd, -16, style)
            except Exception:
                pass

        try:
            preview_window.iconbitmap(self.icon_path)
            if hasattr(self, "icon_photo"):
                preview_window.iconphoto(True, self.icon_photo)
        except Exception:
            pass

        divider = tk.Frame(preview_window, height=1, bg=theme["border_subtle"])
        divider.pack(side="bottom", fill="x")

        button_frame = tk.Frame(preview_window, bg=theme["surface"], padx=12, pady=10)
        button_frame.pack(side="bottom", fill="x")

        text_frame = tk.Frame(
            preview_window,
            bg=theme["surface"],
            bd=0,
            highlightthickness=1,
            highlightbackground=theme["border_subtle"],
        )
        text_frame.pack(side="top", fill="both", expand=True, padx=12, pady=12)

        text_widget = scrolledtext.ScrolledText(
            text_frame,
            wrap=tk.WORD,
            font=(UI_FONT, 10),
            bd=0,
            relief="flat",
            padx=10,
            pady=8,
            bg=theme["text_bg"],
            fg=theme["text_fg"],
            insertbackground=theme["fg"],
            selectbackground=theme["select_bg"],
            selectforeground=theme["select_fg"],
        )
        text_widget.pack(fill=tk.BOTH, expand=True)
        text_widget.insert(tk.END, content)

        line_count = content.count("\n") + 1 if content else 0
        meta_label = tk.Label(
            button_frame,
            text=f"{len(content)} 字符 · {line_count} 行",
            bg=theme["surface"],
            fg=theme["muted_fg"],
            font=(UI_FONT, 9),
        )
        meta_label.pack(side="left", padx=(0, 12))

        copy_button = tk.Button(
            button_frame,
            text="复制到剪贴板",
            command=lambda: self.copy_to_clipboard(
                text_widget.get("1.0", tk.END).strip(), preview_window
            ),
            bg=theme["primary_bg"],
            fg="#ffffff",
            activebackground=theme["primary_hover"],
            activeforeground="#ffffff",
            font=(UI_FONT, 9, "bold"),
            padx=12,
            pady=5,
            bd=0,
            relief="flat",
            cursor="hand2",
        )
        copy_button.pack(side="left")

        save_button = tk.Button(
            button_frame,
            text="保存为新记录",
            command=lambda: self.save_edited_content(
                text_widget.get("1.0", tk.END).strip(), preview_window
            ),
            bg=theme["button_bg"],
            fg=theme["button_fg"],
            activebackground=theme["button_hover"],
            activeforeground=theme["button_fg"],
            font=(UI_FONT, 9),
            padx=10,
            pady=5,
            bd=0,
            relief="flat",
            highlightthickness=1,
            highlightbackground=theme["border"],
            cursor="hand2",
        )
        save_button.pack(side="left", padx=(8, 0))

        close_button = tk.Button(
            button_frame,
            text="关闭",
            command=preview_window.destroy,
            bg=theme["button_bg"],
            fg=theme["button_fg"],
            activebackground=theme["button_hover"],
            activeforeground=theme["button_fg"],
            font=(UI_FONT, 9),
            padx=12,
            pady=5,
            bd=0,
            relief="flat",
            highlightthickness=1,
            highlightbackground=theme["border"],
            cursor="hand2",
        )
        close_button.pack(side="right")

        preview_window.bind("<Escape>", lambda _e: preview_window.destroy())

    def copy_selected(self):
        """复制选中记录的内容到剪贴板"""
        self._hide_context_menu()
        selected_item = self.tree.selection()
        if not selected_item:
            return
            
        record_id = selected_item[0]
        record = self.get_record_by_id(record_id)
                
        if not record:
            return
            
        # 根据记录类型执行不同的复制操作
        if record['type'] == 'image':
            img_path = self._resolve_image_path(record['content'])
            if img_path:
                self.copy_image_to_clipboard(img_path, show_message=False)
        else:
            self.copy_to_clipboard(record['content'], show_message=False)
    
    def copy_image_to_clipboard(self, img_path, window=None, show_message=True):
        """复制图片到剪贴板"""
        if not os.path.exists(img_path):
            messagebox.showerror("错误", "图片文件未找到", parent=window or self.root)
            return
            
        try:
            if HAS_WIN32CLIPBOARD:
                # 加载图片
                with Image.open(img_path) as image:
                    image_copy = image.copy()
                
                # 将图片转换为位图格式
                output = BytesIO()
                image_copy.convert('RGB').save(output, 'BMP')
                data = output.getvalue()[14:]  # BMP文件头为14字节
                output.close()
                
                # 复制到剪贴板
                clipboard_opened = False
                try:
                    win32clipboard.OpenClipboard()
                    clipboard_opened = True
                    win32clipboard.EmptyClipboard()
                    win32clipboard.SetClipboardData(win32clipboard.CF_DIB, data)
                finally:
                    if clipboard_opened:
                        try:
                            win32clipboard.CloseClipboard()
                        except Exception:
                            pass
                
                if show_message:
                    messagebox.showinfo(
                        "成功",
                        "图片已复制到剪贴板",
                        parent=window or self.root,
                    )
                self.statusbar.config(text="图片已复制到剪贴板")
            else:
                messagebox.showerror("错误", "复制图片需要win32clipboard模块", parent=window or self.root)
        except Exception as e:
            messagebox.showerror("错误", f"复制图片失败: {e}", parent=window or self.root)

    def copy_to_clipboard(self, content, window=None, show_message=True):
        """复制文本内容到剪贴板"""
        pyperclip.copy(content)
        self.statusbar.config(text="内容已复制到剪贴板")
        if show_message:
            messagebox.showinfo(
                "成功",
                "内容已复制到剪贴板",
                parent=window or self.root,
            )
    
    def get_record_by_id(self, record_id):
        if not record_id:
            return None
        index = getattr(self, "_record_by_id", None)
        if isinstance(index, dict) and len(index) == len(getattr(self, "clipboard_history", [])):
            rec = index.get(record_id)
            if rec is not None:
                return rec
        for record in self.clipboard_history:
            if record.get("id") == record_id:
                return record
        return None

    def delete_selected(self):
        self._hide_context_menu()
        selected_item = self.tree.selection()
        if not selected_item:
            return

        self._delete_record_by_id(selected_item[0], confirm=True)

    def delete_record(self, record_id):
        removed = self._record_by_id.get(record_id) if hasattr(self, "_record_by_id") else None
        # 从历史记录中删除
        self.clipboard_history = [record for record in self.clipboard_history 
                                if record.get("id") != record_id]
        if removed is not None and hasattr(self, "_index_remove_record"):
            self._index_remove_record(removed)
        elif hasattr(self, "_record_by_id"):
            self._record_by_id.pop(record_id, None)
            self._index_synced_len = -1
        # 保存到文件
        self._bump_history_revision()
        self.save_log()

    def save_log(self, immediate=False):
        if immediate:
            return self._write_log_file_atomic()

        if self._save_log_after_id is not None:
            try:
                self.root.after_cancel(self._save_log_after_id)
            except Exception:
                pass

        self._save_log_after_id = self.root.after(SAVE_LOG_DEBOUNCE_MS, self._write_log_file_atomic)

    def _write_log_file_atomic(self):
        self._save_log_after_id = None
        try:
            history_store.save_json_atomic(self.log_file, self.clipboard_history)
        except Exception as e:
            logger.exception("保存历史日志失败")
            messagebox.showerror("错误", f"保存日志文件失败: {e}", parent=self.root)
            return
        if not getattr(self, "_quit_requested", False):
            if hasattr(self, "_is_window_hidden") and self._is_window_hidden():
                if hasattr(self, "_schedule_idle_memory_trim"):
                    self._schedule_idle_memory_trim(delay_ms=HIDDEN_POST_SAVE_TRIM_DELAY_MS)
            elif hasattr(self, "_schedule_visible_idle_trim"):
                self._schedule_visible_idle_trim()

    def load_log(self):
        try:
            history, migrated = history_store.load_history(
                self.log_file,
                uuid_fn=lambda: str(uuid.uuid4()),
            )
            self.clipboard_history = history
            if hasattr(self, "_rebuild_record_index"):
                self._rebuild_record_index()
            self.refresh_tree_view(keep_selection=False, keep_yview=False)
            self.refresh_folder_list(keep_selection=True)
            self._bump_history_revision()

            if migrated:
                self.save_log()
        except Exception as e:
            logger.exception("加载历史日志失败")
            messagebox.showerror("错误", f"加载日志文件失败: {e}", parent=self.root)

    def clear_log(self):
        if messagebox.askyesno("确认", "确定要清空所有记录吗？\n这将删除所有文本记录和图片文件。", parent=self.root):
            try:
                image_filenames = [
                    record.get("content")
                    for record in self.clipboard_history
                    if record.get("type") == "image" and record.get("content")
                ]
                self.clipboard_history = []
                self._rebuild_record_index()
                self._cleanup_removed_image_files(image_filenames)
                self.thumbnail_cache = OrderedDict()
                if hasattr(self, "_image_row_paths"):
                    self._image_row_paths.clear()
                if hasattr(self, "_path_to_row_ids"):
                    self._path_to_row_ids.clear()
                if hasattr(self, "_attached_thumb_rows"):
                    self._attached_thumb_rows.clear()
                self.tree.delete(*self.tree.get_children())
                self._update_tree_overview(0)
                self._update_pin_ui()
                self.refresh_folder_list(keep_selection=False)
                self._bump_history_revision()
                self.save_log()
                self.statusbar.config(text="日志已清空")
            except Exception as e:
                messagebox.showerror("错误", f"清空日志文件失败: {e}", parent=self.root)

    def _queue_image_ingest(self, image_data: bytes):
        if not image_data:
            return
        self._pending_image_ingests.append(image_data)
        self._start_next_image_ingest()

    def _start_next_image_ingest(self):
        if self._image_ingest_active or not self._pending_image_ingests:
            return
        self._image_ingest_active = True
        image_data = self._pending_image_ingests.popleft()
        try:
            self._start_background_image_ingest(image_data)
        except Exception as e:
            logger.exception("启动剪贴板图片处理失败")
            self._enqueue_event("image_ingest_failed", message=str(e))

    def _finish_image_ingest(self):
        self._image_ingest_active = False
        self._set_status_suffix("")
        self._start_next_image_ingest()

    def _start_background_image_ingest(self, image_data: bytes):
        images_dir = self.images_dir

        missing_hash_items = []
        if hasattr(self, "_is_record_index_synced") and self._is_record_index_synced():
            # O(1) 读取缺失哈希图片集合，零全量扫描
            for rid in list(getattr(self, "_missing_image_hash_ids", ())):
                rec = self._record_by_id.get(rid)
                fname = rec.get("content") if isinstance(rec, dict) else None
                if rid and fname:
                    try:
                        path = image_store.resolve_image_path(images_dir, fname)
                    except ValueError:
                        logger.warning("跳过不安全的历史图片路径: %s", fname)
                        continue
                    missing_hash_items.append((rid, str(path)))
        else:
            for rec in list(getattr(self, "clipboard_history", []) or []):
                if not isinstance(rec, dict) or rec.get("type") != "image":
                    continue
                if rec.get("image_hash"):
                    continue
                rid = rec.get("id")
                fname = rec.get("content")
                if rid and fname:
                    try:
                        path = image_store.resolve_image_path(images_dir, fname)
                    except ValueError:
                        logger.warning("跳过不安全的历史图片路径: %s", fname)
                        continue
                    missing_hash_items.append((rid, str(path)))

        raw_holder = [image_data]
        del image_data

        def worker():
            self._enqueue_event("image_ingest_progress", suffix="图片处理中…")

            try:
                raw_bytes = raw_holder.pop()
                stream = BytesIO(raw_bytes)
                del raw_bytes
                with Image.open(stream) as img:
                    img.load()
                    stream.close()
                    del stream
                    incoming_hash = self._compute_image_hash_from_pil(img)
                    if not incoming_hash:
                        raise RuntimeError("image hash failed")
                    buf = BytesIO()
                    img.save(buf, format="PNG")
                    png_bytes = buf.getvalue()
                    buf.close()
                    del buf
            except Exception as e:
                logger.exception("处理剪贴板图片失败")
                self._enqueue_event("image_ingest_failed", message=str(e))
                return

            # 补齐历史图片的 image_hash（仅对缺失者，后台）
            record_hashes = {}
            try:
                total = len(missing_hash_items)
                last_report = 0.0
                for i, (rid, path) in enumerate(missing_hash_items, start=1):
                    if not os.path.exists(path):
                        continue
                    hsh = self._compute_image_hash_from_file(path)
                    if hsh:
                        record_hashes[rid] = hsh
                    now = time.monotonic()
                    if total and (now - last_report) >= 0.25:
                        last_report = now
                        self._enqueue_event(
                            "image_ingest_progress",
                            suffix=f"图片处理中…(历史哈希 {i}/{total})",
                        )
            except Exception:
                logger.exception("补齐历史图片哈希失败")

            self._enqueue_event(
                "image_ingest_ready",
                incoming_hash=incoming_hash,
                png_bytes=png_bytes,
                record_hashes=record_hashes,
            )

        threading.Thread(target=worker, daemon=True).start()

    def _apply_image_ingest_result(self, event: dict):
        incoming_hash = event.get("incoming_hash")
        png_bytes = event.get("png_bytes")
        record_hashes = event.get("record_hashes") or {}

        if record_hashes:
            for rec in self.clipboard_history:
                rid = rec.get("id")
                if rid and rid in record_hashes:
                    rec["image_hash"] = record_hashes[rid]

        self._upsert_image_by_hash(incoming_hash, png_bytes)
        if isinstance(event, dict):
            event.pop("png_bytes", None)

    def _cleanup_removed_image_files(self, filenames):
        used_filenames = {
            str(record.get("content"))
            for record in self.clipboard_history
            if record.get("type") == "image" and record.get("content")
        }
        for path in image_store.remove_unused_images(
            self.images_dir,
            filenames,
            used_filenames=used_filenames,
        ):
            self.thumbnail_cache.pop(str(path), None)

    def _upsert_image_by_hash(self, incoming_hash: str, png_bytes: bytes):
        if not incoming_hash:
            return

        now_ts = self._now_timestamp()
        hash_str = str(incoming_hash)
        fast_created_record = None
        removed_image_filenames = []

        if (
            hasattr(self, "_is_record_index_synced")
            and self._is_record_index_synced()
            and hash_str not in self._image_hash_to_ids
        ):
            new_id = str(uuid.uuid4())
            created_filename = f"{new_id}.png"
            img_path = self._resolve_image_path(created_filename)
            try:
                with open(img_path, "wb") as f:
                    f.write(png_bytes or b"")
            except Exception as e:
                logger.exception("保存剪贴板图片失败")
                messagebox.showerror("错误", f"保存图片失败: {e}", parent=self.root)
                return
            fast_created_record = {
                "id": new_id,
                "timestamp": now_ts,
                "content": created_filename,
                "type": "image",
                "pinned": False,
                "folder_id": None,
                "image_hash": hash_str,
            }
            self.clipboard_history.append(fast_created_record)
            self._index_add_record(fast_created_record)
        else:
            previous_history = self.clipboard_history
            result = dedupe_rules.apply_new_image_hash(
                self.clipboard_history,
                image_hash=hash_str,
                now_ts=now_ts,
                uuid_fn=lambda: str(uuid.uuid4()),
            )

            created_filename = result.created_image_filename
            if created_filename:
                img_path = self._resolve_image_path(created_filename)
                try:
                    with open(img_path, "wb") as f:
                        f.write(png_bytes or b"")
                except Exception as e:
                    logger.exception("保存剪贴板图片失败")
                    messagebox.showerror("错误", f"保存图片失败: {e}", parent=self.root)
                    self.clipboard_history = previous_history
                    return

            self.clipboard_history = result.history
            self._rebuild_record_index()
            removed_image_filenames = result.removed_image_filenames
            if (
                len(result.created_ids) == 1
                and not result.updated_ids
                and not result.removed_ids
            ):
                fast_created_record = self._record_by_id.get(result.created_ids[0])

        if removed_image_filenames:
            self._cleanup_removed_image_files(removed_image_filenames)

        if self._is_window_hidden():
            self._tree_trimmed = True
            self._schedule_idle_memory_trim(delay_ms=HIDDEN_POST_SAVE_TRIM_DELAY_MS)
        elif fast_created_record is not None and not getattr(self, "_tree_trimmed", False):
            self._apply_incremental_new_record_ui(fast_created_record)
        else:
            self.refresh_folder_list(keep_selection=True)
            self.refresh_tree_view(keep_selection=False, keep_yview=True)
        was_clean = (
            getattr(self, "_last_clean_dedup_revision", None)
            == int(getattr(self, "_history_revision", 0) or 0)
        )
        self._bump_history_revision()
        if was_clean:
            self._last_clean_dedup_revision = self._history_revision
        self.save_log()

    def _start_background_full_dedup(self, *, reason: str):
        self._full_dedup_generation += 1
        generation = self._full_dedup_generation
        revision = int(getattr(self, "_history_revision", 0) or 0)
        images_dir = self.images_dir
        self._set_status_suffix(f"{reason}…")

        # 仅保留浅列表快照（dedupe_all 为纯函数，不修改原记录），避免启动时复制数千条大字典
        snapshot = [
            rec for rec in list(self.clipboard_history) if isinstance(rec, dict)
        ]

        def worker():
            record_hashes = {}
            try:
                image_items = []
                for rec in snapshot:
                    if rec.get("type") != "image":
                        continue
                    if rec.get("image_hash"):
                        continue
                    rid = rec.get("id")
                    fname = rec.get("content")
                    if rid and fname:
                        try:
                            path = image_store.resolve_image_path(images_dir, fname)
                        except ValueError:
                            logger.warning("跳过不安全的历史图片路径: %s", fname)
                            continue
                        image_items.append((rid, str(path)))

                total = len(image_items)
                last_report = 0.0
                for i, (rid, path) in enumerate(image_items, start=1):
                    if not os.path.exists(path):
                        continue
                    hsh = self._compute_image_hash_from_file(path)
                    if hsh:
                        record_hashes[rid] = hsh
                    now = time.monotonic()
                    if total and (now - last_report) >= 0.25:
                        last_report = now
                        self._enqueue_event(
                            "full_dedup_progress",
                            generation=generation,
                            suffix=f"{reason}…(图片哈希 {i}/{total})",
                        )
            except Exception:
                logger.exception("全量去重补齐图片哈希失败")

            try:
                if record_hashes:
                    snapshot_history = []
                    for rec in snapshot:
                        rid = rec.get("id")
                        if rid and rid in record_hashes:
                            updated = dict(rec)
                            updated["image_hash"] = record_hashes[rid]
                            snapshot_history.append(updated)
                        else:
                            snapshot_history.append(rec)
                else:
                    snapshot_history = snapshot

                deduped = dedupe_rules.dedupe_all(snapshot_history)
                new_history = deduped.history
                removed_image_files = deduped.removed_image_filenames
                has_changes = bool(deduped.changed or record_hashes)
            except Exception:
                logger.exception("全量去重计算失败")
                new_history = snapshot
                removed_image_files = []
                has_changes = bool(record_hashes)

            self._enqueue_event(
                "full_dedup_apply",
                reason=reason,
                generation=generation,
                revision=revision,
                history=new_history,
                removed_image_files=removed_image_files,
                changed=has_changes,
            )

        threading.Thread(target=worker, daemon=True).start()

    def _retry_full_dedup(self, generation: int, reason: str):
        if generation == self._full_dedup_generation:
            self._start_background_full_dedup(reason=reason)

    def _apply_full_dedup_result(self, event: dict):
        reason = event.get("reason") or "自检去重"
        generation = event.get("generation")
        if generation != self._full_dedup_generation:
            return

        revision = event.get("revision")
        new_history = event.get("history") or []
        removed_image_files = event.get("removed_image_files") or []

        if revision is not None and int(getattr(self, "_history_revision", 0) or 0) != int(revision):
            self._set_status_suffix("")
            self.root.after(
                800,
                lambda: self._retry_full_dedup(int(generation), reason),
            )
            return

        # 若既无重复记录也无新增图片哈希，跳过无意义的重绘与落盘
        if event.get("changed") is False:
            self._last_clean_dedup_revision = int(getattr(self, "_history_revision", 0) or 0)
            self._set_status_suffix("")
            if hasattr(self, "_is_window_hidden") and self._is_window_hidden():
                if hasattr(self, "_schedule_idle_memory_trim"):
                    self._schedule_idle_memory_trim(delay_ms=HIDDEN_POST_SAVE_TRIM_DELAY_MS)
            elif hasattr(self, "_schedule_visible_idle_trim"):
                self._schedule_visible_idle_trim()
            return

        self.clipboard_history = [dict(r) for r in new_history if isinstance(r, dict)]
        if hasattr(self, "_rebuild_record_index"):
            self._rebuild_record_index()
        self._cleanup_removed_image_files(removed_image_files)

        if hasattr(self, "_is_window_hidden") and self._is_window_hidden():
            self._tree_trimmed = True
            if hasattr(self, "_schedule_idle_memory_trim"):
                self._schedule_idle_memory_trim(delay_ms=HIDDEN_POST_SAVE_TRIM_DELAY_MS)
        else:
            self.refresh_tree_view(keep_selection=False, keep_yview=True)
            self.refresh_folder_list(keep_selection=True)
        self._bump_history_revision()
        self._last_clean_dedup_revision = int(getattr(self, "_history_revision", 0) or 0)
        self.save_log()
        self._set_status_suffix("")

    def _dedupe_all_sync(self, *, reason: str):
        self._set_status_suffix(f"{reason}…")

        # 补齐图片 hash（同步）
        for rec in self.clipboard_history:
            if rec.get("type") != "image":
                continue
            if rec.get("image_hash"):
                continue
            fname = rec.get("content")
            if not fname:
                continue
            path = self._resolve_image_path(fname)
            if not path or not os.path.exists(path):
                continue
            hsh = self._compute_image_hash_from_file(path)
            if hsh:
                rec["image_hash"] = hsh

        deduped = dedupe_rules.dedupe_all(self.clipboard_history)
        self.clipboard_history = deduped.history
        if hasattr(self, "_rebuild_record_index"):
            self._rebuild_record_index()
        self._cleanup_removed_image_files(deduped.removed_image_filenames)

        self._bump_history_revision()
        self._set_status_suffix("")

    def save_edited_content(self, content, window):
        """保存编辑后的内容为新记录"""
        if content:
            # 仅与文本类型记录判重，避免与图片文件名误匹配
            content_exists = any(
                (record.get("type") or "text") == "text" and record.get("content") == content
                for record in self.clipboard_history
            )
            
            if content_exists:
                # 内容已存在
                messagebox.showinfo("提示", "编辑后的内容与现有记录相同，未创建新记录", parent=window)
                self.statusbar.config(text="编辑内容与现有记录相同，未创建新记录")
            else:
                # 内容不存在，保存为新记录
                self.write_log(content)
                messagebox.showinfo("成功", "内容已保存为新记录", parent=window)
                self.statusbar.config(text="编辑内容已保存为新记录")

    @staticmethod
    def _hex_to_rgba(color_hex, default=(241, 245, 249, 255)):
        try:
            text = str(color_hex or "").lstrip("#")
            if len(text) == 6:
                return (int(text[0:2], 16), int(text[2:4], 16), int(text[4:6], 16), 255)
        except Exception:
            pass
        return default

    def _evict_offscreen_thumbnails(self, protected_paths=None):
        """淘汰超限的离屏缩略图，同时先解除 Treeview 引用，绝不淘汰当前视口内图片。"""
        protected = protected_paths or set()
        if len(self.thumbnail_cache) <= THUMBNAIL_CACHE_MAX_SIZE:
            return

        path_to_rows = getattr(self, "_path_to_row_ids", {})
        attached = getattr(self, "_attached_thumb_rows", set())
        tree = getattr(self, "tree", None)

        for candidate in list(self.thumbnail_cache.keys()):
            if len(self.thumbnail_cache) <= THUMBNAIL_CACHE_MAX_SIZE:
                break
            if candidate in protected:
                continue
            for iid in list(path_to_rows.get(candidate, ())):
                if iid in attached:
                    if tree is not None:
                        try:
                            tree.item(iid, image="")
                        except Exception:
                            pass
                    attached.discard(iid)
            self.thumbnail_cache.pop(candidate, None)

    def create_thumbnail(self, img_path, *, protected_paths=None):
        """创建图片缩略图（带主题背景色、有界 LRU 缓存与视口保护淘汰）。"""
        try:
            # 检查缓存并更新 LRU 顺序
            if img_path in self.thumbnail_cache:
                if hasattr(self.thumbnail_cache, "move_to_end"):
                    self.thumbnail_cache.move_to_end(img_path)
                return self.thumbnail_cache[img_path]

            target_w, target_h = self.thumbnail_size
            inner_size = (max(16, target_w - 8), max(16, target_h - 8))

            # 先缩放再转 RGBA，降低大图瞬时内存占用
            with Image.open(img_path) as img:
                try:
                    img.draft("RGB", (target_w * 2, target_h * 2))
                except Exception:
                    pass
                resampling = getattr(Image, "Resampling", Image).LANCZOS
                img.thumbnail(inner_size, resampling)
                thumb = img.convert("RGBA")

            theme = self.themes.get(getattr(self, "current_theme", "light"), {})
            bg_rgba = self._hex_to_rgba(theme.get("thumb_bg"))
            bg = Image.new("RGBA", (target_w, target_h), bg_rgba)

            x = (target_w - thumb.width) // 2
            y = (target_h - thumb.height) // 2
            bg.paste(thumb, (x, y), thumb)

            photo = ImageTk.PhotoImage(bg)
            self.thumbnail_cache[img_path] = photo
            protected = set(protected_paths or ())
            protected.add(img_path)
            self._evict_offscreen_thumbnails(protected)
            return photo
        except Exception as e:
            print(f"创建缩略图失败: {e}")
            return None

    def display_image_in_tree(self, item_id, img_path):
        """在Treeview的特定行显示图片（使用 Treeview 原生 image，避免叠加控件导致卡顿）"""
        try:
            thumbnail = self.create_thumbnail(img_path)
            if thumbnail:
                # Treeview 只支持在 #0（tree）列显示图片
                self.tree.item(item_id, image=thumbnail, text="")
        except Exception as e:
            print(f"在树形视图中显示图片失败: {e}")

if __name__ == "__main__":
    enable_windows_dpi_awareness()
    autostart_launch = autostart_store.AUTOSTART_FLAG in sys.argv[1:]
    root = tk.Tk()
    if autostart_launch:
        root.withdraw()
    app = ClipboardLoggerApp(root, autostart_launch=autostart_launch)
    root.mainloop()
