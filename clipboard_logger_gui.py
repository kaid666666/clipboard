import tkinter as tk
import logging
from collections import deque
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
APP_VERSION = "6.5.0"


def enable_windows_dpi_awareness():
    """在创建首个窗口前启用 Windows Per-Monitor V2 DPI 感知。"""
    if sys.platform != "win32":
        return False
    try:
        import ctypes

        return bool(ctypes.windll.user32.SetProcessDpiAwarenessContext(-4))
    except (AttributeError, OSError):
        return False

class ClipboardLoggerApp:
    def __init__(self, root):
        self.root = root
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

        # 缩略图缓存字典
        self.thumbnail_cache = {}

        # UI 密度（非最大化更紧凑，最大化更舒展）
        self._density_after_id = None
        self._ui_density_presets = {
            "compact": {
                "thumbnail_size": (72, 44),
                "tree_row_pad": 6,
                "preview_col_extra": 14,
                "tree_font": ("Segoe UI", 9),
                "heading_font": ("Segoe UI", 9, "bold"),
                "heading_padding": (4, 1, 4, 1),
                "title_font": ("Segoe UI", 10, "bold"),
                "help_font": ("Segoe UI", 9),
                "main_paned_padx": 8,
                "main_paned_pady": 4,
                "side_inner_padx": 8,
                "side_inner_pady": 8,
                "button_frame_padx": 8,
                "button_frame_pady": 2,
            },
            "normal": {
                "thumbnail_size": (160, 100),
                "tree_row_pad": 10,
                "preview_col_extra": 20,
                "tree_font": ("Segoe UI", 10),
                "heading_font": ("Segoe UI", 10, "bold"),
                "heading_padding": (8, 2, 8, 2),
                "title_font": ("Segoe UI", 11, "bold"),
                "help_font": ("Segoe UI", 10),
                "main_paned_padx": 10,
                "main_paned_pady": 5,
                "side_inner_padx": 10,
                "side_inner_pady": 10,
                "button_frame_padx": 10,
                "button_frame_pady": 5,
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
        self.current_folder_id = None  # None 表示“全部”
        self.load_folders()

        # 创建ttk样式
        self.style = ttk.Style()
        self._default_ttk_theme = self.style.theme_use()
        
        # 定义主题颜色
        self.themes = {
            "light": {
                "bg": "#ffffff",
                "fg": "#000000",
                "button_bg": "#e1e1e1",
                "button_fg": "#000000",
                "text_bg": "#ffffff",
                "text_fg": "#000000",
                "status_bg": "#f0f0f0",
                "status_fg": "#000000",
                "primary_bg": "#2563eb",
                "primary_hover": "#1d4ed8",
                "danger_bg": "#dc2626",
                "danger_hover": "#b91c1c",
                "muted_fg": "#5f6368",
            },
            "dark": {
                "bg": "#2b2b2b",
                "fg": "#ffffff",
                "button_bg": "#3b3b3b",
                "button_fg": "#ffffff",
                "text_bg": "#1e1e1e",
                "text_fg": "#ffffff",
                "status_bg": "#1e1e1e",
                "status_fg": "#ffffff",
                "primary_bg": "#3b82f6",
                "primary_hover": "#60a5fa",
                "danger_bg": "#ef4444",
                "danger_hover": "#f87171",
                "muted_fg": "#aeb4bf",
            }
        }
        self.current_theme = self.ui_settings["theme"]

        self.is_monitoring = False
        self.previous_content = ""
        self.previous_image_hash = None
        self.monitoring_thread = None
        self.tray_icon = None
        self.clipboard_history = []
        self._refresh_tree_after_id = None
        self._refresh_folders_after_id = None
        self._event_queue: "queue.Queue[dict]" = queue.Queue()
        self._save_log_after_id = None
        self._context_menu_visible = False
        self._history_revision = 0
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

        # 产品标题与状态
        self.header_frame = tk.Frame(root, padx=10, pady=8)
        self.header_frame.pack(fill="x")
        self.header_title = tk.Label(
            self.header_frame,
            text="剪贴板记录器",
            anchor="w",
            font=("Segoe UI", 16, "bold"),
        )
        self.header_title.pack(anchor="w")
        self.header_subtitle = tk.Label(
            self.header_frame,
            text="本地保存 · 文本与图片 · 搜索分类",
            anchor="w",
            font=("Segoe UI", 9),
        )
        self.header_subtitle.pack(anchor="w", pady=(2, 0))

        self.status_label = tk.Label(root, text="监控状态：未启动", anchor="w", padx=10)
        self.status_label.pack(fill="x")

        # 按钮框架
        preset = self._ui_density_presets.get(self._ui_density, self._ui_density_presets["compact"])
        self.button_frame = tk.Frame(root, padx=preset["button_frame_padx"], pady=preset["button_frame_pady"])
        self.button_frame.pack(fill="x")

        # 开始/停止 按钮
        self.toggle_button = tk.Button(
            self.button_frame,
            text="▶ 开始监控",
            command=self.toggle_monitoring,
            font=("Segoe UI", 10, "bold"),
            padx=14,
            pady=5,
            relief="flat",
            cursor="hand2",
        )
        self.toggle_button.pack(side="left")

        # 清理日志 按钮
        self.clear_button = tk.Button(
            self.button_frame, text="清空全部记录", command=self.clear_log, state=tk.DISABLED
        )
        self.clear_button.pack(side="right")

        # 主区域：左侧列表 + 右侧说明/功能面板
        self.main_paned = tk.PanedWindow(
            root, orient=tk.HORIZONTAL, sashrelief=tk.RAISED, sashwidth=4, bd=0
        )
        self.main_paned.pack(
            padx=preset["main_paned_padx"],
            pady=preset["main_paned_pady"],
            fill="both",
            expand=True,
        )

        self.tree_frame = tk.Frame(self.main_paned)
        self.side_panel = tk.Frame(self.main_paned, width=280)
        self.main_paned.add(self.tree_frame, stretch="always")
        self.main_paned.add(self.side_panel, stretch="never", minsize=240)

        # 右侧面板（内层用于 padding）
        self.side_panel_inner = ttk.Notebook(self.side_panel)
        self.side_panel_inner.pack(
            fill="both",
            expand=True,
            padx=preset["side_inner_padx"],
            pady=preset["side_inner_pady"],
        )
        self.filter_panel = tk.Frame(self.side_panel_inner)
        self.actions_panel = tk.Frame(self.side_panel_inner)
        self.side_panel_inner.add(self.filter_panel, text="筛选与分类")
        self.side_panel_inner.add(self.actions_panel, text="记录操作")

        self.side_search_title = tk.Label(
            self.filter_panel,
            text="搜索过滤",
            anchor="w",
            font=preset["title_font"],
        )
        self.side_search_title.pack(fill="x")

        self.side_search_entry = tk.Entry(self.filter_panel, textvariable=self.search_var)
        self.side_search_entry.pack(fill="x", pady=(6, 6))
        self.search_var.trace_add("write", self._on_search_changed)
        self.side_search_controls = tk.Frame(self.filter_panel)
        self.side_search_controls.pack(fill="x", pady=(0, 12))

        self.btn_clear_search = tk.Button(
            self.side_search_controls,
            text="清空搜索",
            command=self.clear_search,
            state=tk.DISABLED,
        )
        self.btn_clear_search.pack(side="left")

        self.chk_only_pinned = tk.Checkbutton(
            self.side_search_controls,
            text="仅置顶",
            variable=self.only_pinned_var,
            command=self.refresh_tree_view,
        )
        self.chk_only_pinned.pack(side="right")

        self.sort_controls = tk.Frame(self.filter_panel)
        self.sort_controls.pack(fill="x", pady=(0, 12))
        self.sort_label = tk.Label(self.sort_controls, text="排序", anchor="w")
        self.sort_label.pack(side="left")
        self.sort_menu = tk.OptionMenu(
            self.sort_controls,
            self.sort_var,
            "置顶优先",
            "最新优先",
            "最早优先",
            command=lambda _value: self.refresh_tree_view(
                keep_selection=True, keep_yview=False
            ),
        )
        self.sort_menu.pack(side="right", fill="x", expand=True, padx=(8, 0))

        self.side_folders_title = tk.Label(
            self.filter_panel,
            text="文件夹分类",
            anchor="w",
            font=preset["title_font"],
        )
        self.side_folders_title.pack(fill="x")

        self.folder_listbox = tk.Listbox(self.filter_panel, height=5, activestyle="none")
        self.folder_listbox.pack(fill="x", pady=(6, 6))
        self.folder_listbox.bind("<<ListboxSelect>>", self.on_folder_select)

        self.folder_buttons_frame = tk.Frame(self.filter_panel)
        self.folder_buttons_frame.pack(fill="x", pady=(0, 12))

        self.btn_new_folder = tk.Button(
            self.folder_buttons_frame, text="新建", command=self.create_folder
        )
        self.btn_rename_folder = tk.Button(
            self.folder_buttons_frame, text="重命名", command=self.rename_selected_folder
        )
        self.btn_delete_folder = tk.Button(
            self.folder_buttons_frame, text="删除", command=self.delete_selected_folder
        )

        self.btn_new_folder.pack(side="left")
        self.btn_rename_folder.pack(side="left", padx=6)
        self.btn_delete_folder.pack(side="right")

        # 初始填充文件夹列表（日志加载后会刷新数量）
        self.refresh_folder_list(keep_selection=False)
        try:
            self.folder_listbox.selection_clear(0, tk.END)
            self.folder_listbox.selection_set(0)
            self.folder_listbox.activate(0)
        except Exception:
            pass

        self.side_help_title = tk.Label(
            self.actions_panel,
            text="使用说明",
            anchor="w",
            font=preset["title_font"],
        )
        self.side_help_title.pack(fill="x")

        self.side_help_body = tk.Text(
            self.actions_panel,
            height=4,
            width=1,
            wrap="char",
            bd=0,
            highlightthickness=0,
            relief="flat",
            cursor="arrow",
            takefocus=0,
        )
        try:
            self.side_help_body.configure(font=preset["help_font"])
        except Exception:
            pass
        self._set_help_text(self._get_sidebar_help_text())
        self.side_help_body.pack(fill="x", pady=(6, 12))

        ttk.Separator(self.actions_panel, orient="horizontal").pack(fill="x", pady=(0, 12))

        self.side_actions_title = tk.Label(
            self.actions_panel,
            text="快捷操作",
            anchor="w",
            font=preset["title_font"],
        )
        self.side_actions_title.pack(fill="x", pady=(0, 6))

        self.selection_context_label = tk.Label(
            self.actions_panel,
            text="未选择记录",
            anchor="w",
            justify="left",
            font=("Segoe UI", 9),
        )
        self.selection_context_label.pack(fill="x", pady=(0, 6))

        self.side_buttons_frame = tk.Frame(self.actions_panel)
        self.side_buttons_frame.pack(fill="x")

        self.btn_preview_selected = tk.Button(
            self.side_buttons_frame, text="预览选中", command=self.preview_selected
        )
        self.btn_copy_selected = tk.Button(
            self.side_buttons_frame, text="复制选中", command=self.copy_selected
        )
        self.btn_toggle_pin = tk.Button(
            self.side_buttons_frame, text="置顶选中", command=self.toggle_pin_selected
        )
        self.btn_delete_selected = tk.Button(
            self.side_buttons_frame, text="删除选中", command=self.delete_selected
        )
        self.btn_export_selected = tk.Button(
            self.side_buttons_frame, text="导出选中…", command=self.export_selected_record
        )
        self.btn_open_images_dir = tk.Button(
            self.side_buttons_frame, text="打开图片目录", command=self.open_images_dir
        )
        self.btn_open_log_file = tk.Button(
            self.side_buttons_frame, text="打开日志文件", command=self.open_log_file
        )

        for btn in (
            self.btn_preview_selected,
            self.btn_copy_selected,
            self.btn_toggle_pin,
            self.btn_delete_selected,
            self.btn_export_selected,
        ):
            btn.pack(fill="x", pady=2)
        
        self.tree_summary_label = tk.Label(
            self.tree_frame,
            text="共 0 条",
            anchor="w",
            padx=6,
            pady=3,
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
        self.tree.heading("内容", text="内容", anchor="center")
        self.tree.column(
            "#0",
            width=self.thumbnail_size[0] + preset["preview_col_extra"],
            stretch=False,
            anchor="center",
        )
        self.tree.column("类型", width=70, stretch=False, anchor="center")
        self.tree.column("时间", width=150, stretch=False, anchor="center")
        self.tree.column("内容", width=400, stretch=True, anchor="w")
        
        # 调整行高以适应图片缩略图
        self.style.configure("Treeview", rowheight=self._get_tree_rowheight())
        
        # 右侧容器：滚动条 + 顶部/底部按钮
        self.scroll_frame = tk.Frame(self.tree_frame)
        self.scroll_frame.pack(side="right", fill="y")

        # 到顶部按钮 ▲
        self.btn_scroll_top = tk.Button(
            self.scroll_frame, text="▲", width=2, command=self.scroll_to_top
        )
        self.btn_scroll_top.pack(side="top")

        # 添加滚动条
        scrollbar = ttk.Scrollbar(self.scroll_frame, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=scrollbar.set)
        scrollbar.pack(side="top", fill="y", expand=True)

        # 到底部按钮 ▼
        self.btn_scroll_bottom = tk.Button(
            self.scroll_frame, text="▼", width=2, command=self.scroll_to_bottom
        )
        self.btn_scroll_bottom.pack(side="bottom")

        # 放置Treeview
        self.tree.pack(side="left", fill="both", expand=True)
        self.empty_state_label = tk.Label(
            self.tree_frame,
            text="",
            justify="center",
            padx=20,
            pady=12,
        )
        
        # 绑定右键菜单
        self.tree.bind("<Button-3>", self.show_context_menu)
        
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

        # 状态栏
        self.statusbar = tk.Label(root, text="就绪", bd=1, relief=tk.SUNKEN, anchor="w")
        self.statusbar.pack(side=tk.BOTTOM, fill=tk.X)

        # 应用初始主题
        self.apply_theme()

        # 创建系统托盘图标
        self.create_tray_icon()

        # 绑定窗口事件
        root.protocol("WM_DELETE_WINDOW", self.on_closing)
        root.bind("<Unmap>", self.on_minimize)
        root.bind("<Configure>", self._on_root_configure_density, add="+")

        # 加载日志和图像缩略图
        self.load_log()

        # 启动自检去重：后台执行，避免影响正常使用
        self.root.after(200, self._start_startup_dedup_if_needed)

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
        try:
            img = pil_img.convert("RGBA")
            w, h = img.size
            payload = img.tobytes()
            hsh = hashlib.sha256()
            hsh.update(f"{w}x{h}".encode("utf-8"))
            hsh.update(payload)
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
        try:
            while True:
                event = self._event_queue.get_nowait()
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
                    self.status_label.config(text="监控状态：剪贴板访问错误，请重试")
                    messagebox.showerror("错误", message, parent=self.root)

                elif event_type == "tray_show":
                    self.root.deiconify()
                    self.root.lift()
                    try:
                        self.root.focus_force()
                    except Exception:
                        pass

                elif event_type == "tray_toggle":
                    try:
                        state = self.root.state()
                    except Exception:
                        state = "normal"

                    if state in ("withdrawn", "iconic"):
                        self.root.deiconify()
                        self.root.lift()
                        try:
                            self.root.focus_force()
                        except Exception:
                            pass
                    else:
                        self.root.withdraw()

                elif event_type == "tray_quit":
                    self._request_quit()

                else:
                    print(f"Unknown event: {event}")

        except queue.Empty:
            pass
        finally:
            self.root.after(100, self._process_event_queue)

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
            # 我们用一个不可见的默认菜单项实现“左键切换显示/隐藏”，右键菜单只保留“退出”。
            menu = (
                pystray.MenuItem(
                    "切换显示/隐藏",
                    self.toggle_window,
                    default=True,
                    visible=False,
                ),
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

    def on_minimize(self, event):
        if event.widget == self.root:
            self.root.withdraw()

    def on_closing(self):
        self.root.withdraw()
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
        self.current_theme = theme_name
        if hasattr(self, "theme_var"):
            self.theme_var.set(theme_name)
        self.apply_theme()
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
        if event is not None and event.widget == self.root:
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
        self.thumbnail_cache = {}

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
            getattr(self, "side_search_title", None),
            getattr(self, "side_folders_title", None),
            getattr(self, "side_help_title", None),
            getattr(self, "side_actions_title", None),
        ):
            if not title:
                continue
            try:
                title.configure(font=preset.get("title_font"))
            except Exception:
                pass

        try:
            self.side_help_body.configure(font=preset.get("help_font"))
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

    def apply_theme(self):
        theme = self.themes[self.current_theme]
        preset = self._get_ui_preset()

        # Windows 的 vista 主题对 Treeview 的空白区域（fieldbackground）支持有限；
        # 暗色主题切换到 clam，保证列表空白区域也能正确显示为暗色。
        try:
            if self.current_theme == "dark":
                self.style.theme_use("clam")
            else:
                self.style.theme_use(self._default_ttk_theme)
        except Exception:
            pass
        
        self.root.configure(bg=theme["bg"])
        try:
            self.header_frame.configure(bg=theme["bg"])
            self.header_title.configure(bg=theme["bg"], fg=theme["fg"])
            self.header_subtitle.configure(bg=theme["bg"], fg=theme["muted_fg"])
        except Exception:
            pass
        try:
            self.main_paned.configure(bg=theme["bg"])
        except Exception:
            pass
        try:
            self.button_frame.configure(bg=theme["bg"])
        except Exception:
            pass
        try:
            self.tree_frame.configure(bg=theme["bg"])
            self.scroll_frame.configure(bg=theme["bg"])
            self.tree_summary_label.configure(bg=theme["status_bg"], fg=theme["status_fg"])
            self.empty_state_label.configure(bg=theme["bg"], fg=theme["fg"])
        except Exception:
            pass
        try:
            self.side_panel.configure(bg=theme["bg"])
            self.filter_panel.configure(bg=theme["bg"])
            self.actions_panel.configure(bg=theme["bg"])
            self.side_buttons_frame.configure(bg=theme["bg"])
            self.side_search_controls.configure(bg=theme["bg"])
            self.sort_controls.configure(bg=theme["bg"])
            self.folder_buttons_frame.configure(bg=theme["bg"])
        except Exception:
            pass
        
        self.status_label.configure(
            bg=theme["bg"],
            fg=theme["fg"]
        )
        
        self._apply_monitor_button_style()
        self.clear_button.configure(
            bg=theme["button_bg"],
            fg=theme["button_fg"],
            activebackground=theme["button_bg"],
            activeforeground=theme["button_fg"],
        )

        for widget in (
            self.side_search_title,
            self.side_folders_title,
            self.side_help_title,
            self.side_actions_title,
            self.selection_context_label,
            self.sort_label,
            self.side_help_body,
        ):
            try:
                widget.configure(bg=theme["bg"], fg=theme["fg"])
            except Exception:
                pass

        try:
            self.side_search_entry.configure(
                bg=theme["text_bg"],
                fg=theme["text_fg"],
                insertbackground=theme["fg"],
            )
        except Exception:
            pass
        try:
            self.chk_only_pinned.configure(
                bg=theme["bg"],
                fg=theme["fg"],
                activebackground=theme["bg"],
                activeforeground=theme["fg"],
                selectcolor=theme["bg"],
            )
        except Exception:
            pass

        try:
            self.folder_listbox.configure(
                bg=theme["text_bg"],
                fg=theme["text_fg"],
                selectbackground=theme["button_bg"],
                selectforeground=theme["button_fg"],
                highlightbackground=theme["bg"],
                relief="solid",
                bd=1,
            )
        except Exception:
            pass

        for btn in (
            self.btn_clear_search,
            self.btn_new_folder,
            self.btn_rename_folder,
            self.btn_delete_folder,
            self.btn_preview_selected,
            self.btn_copy_selected,
            self.btn_toggle_pin,
            self.btn_delete_selected,
            self.btn_export_selected,
            self.btn_open_images_dir,
            self.btn_open_log_file,
            self.btn_scroll_top,
            self.btn_scroll_bottom,
            self.sort_menu,
        ):
            try:
                btn.configure(
                    bg=theme["button_bg"],
                    fg=theme["button_fg"],
                    activebackground=theme["button_bg"],
                    activeforeground=theme["button_fg"],
                )
            except Exception:
                pass
        
        # 使用ttk样式设置Treeview
        self.style.configure("Treeview", 
            rowheight=self._get_tree_rowheight(),
            background=theme["text_bg"],
            foreground=theme["text_fg"],
            fieldbackground=theme["text_bg"],
            font=preset.get("tree_font"),
        )
        self.style.map("Treeview",
            background=[('selected', theme["button_bg"])],
            foreground=[('selected', theme["button_fg"])]
        )

        try:
            pinned_bg = "#fff4cc" if self.current_theme == "light" else "#2f3b52"
            self.tree.tag_configure("pinned", background=pinned_bg, foreground=theme["text_fg"])
        except Exception:
            pass

        self.style.configure(
            "Treeview.Heading",
            background=theme["button_bg"],
            foreground=theme["button_fg"],
            font=preset.get("heading_font"),
            padding=preset.get("heading_padding"),
        )

        self.statusbar.configure(
            bg=theme["status_bg"],
            fg=theme["status_fg"]
        )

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

    def toggle_monitoring(self):
        if not self.is_monitoring:
            self.start_monitoring()
        else:
            self.stop_monitoring()

    def start_monitoring(self):
        if self.is_monitoring:
            return
        self.previous_content = None
        self.previous_image_hash = None
        self.is_monitoring = True
        self.toggle_button.config(text="■ 停止监控")
        self._apply_monitor_button_style()
        self.status_label.config(text="监控状态：正在监控")
        self.monitoring_thread = threading.Thread(target=self._monitor_clipboard, daemon=True)
        self.monitoring_thread.start()
        self._start_background_full_dedup(reason="开始监控自检")

    def stop_monitoring(self):
        if not self.is_monitoring:
            return
        self.is_monitoring = False
        self.toggle_button.config(text="▶ 开始监控")
        self._apply_monitor_button_style()
        self.status_label.config(text="监控状态：已停止")
        if not self._quit_requested:
            self._start_background_full_dedup(reason="停止监控自检")

    def _monitor_clipboard(self):
        consecutive_errors = 0  # 连续错误计数

        while self.is_monitoring:
            try:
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
                    else:
                        timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                        self._enqueue_event("status", text=f"最后检查时间: {timestamp} (图片未更改)")
                    consecutive_errors = 0  # 成功后重置计数
                else:
                    # 如果剪贴板中没有图片，检查文本
                    current_content = pyperclip.paste()
                    if self.previous_content is not None and current_content != self.previous_content:
                        timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                        self.previous_content = current_content
                        self._enqueue_event("new_text", content=current_content)
                        self._enqueue_event("status", text=f"最后更新: {timestamp}")
                    else:
                        if self.previous_content is None:
                            self.previous_content = current_content
                        timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                        self._enqueue_event("status", text=f"最后检查时间: {timestamp} (内容未更改)")
                    consecutive_errors = 0  # 成功后重置计数
            except pyperclip.PyperclipException as e:
                consecutive_errors += 1
                # 静默处理：只在状态栏提示，不停止监控
                timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                self._enqueue_event("status", text=f"{timestamp} 剪贴板忙，等待中... (已跳过{consecutive_errors}次)")
            except Exception as e:
                consecutive_errors += 1
                timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                self._enqueue_event("status", text=f"{timestamp} 剪贴板忙，等待中...")
            time.sleep(1)
    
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
        result = dedupe_rules.apply_new_text(
            self.clipboard_history,
            content=str(content),
            now_ts=now_ts,
            uuid_fn=lambda: str(uuid.uuid4()),
        )
        self.clipboard_history = result.history
        self.refresh_folder_list(keep_selection=True)
        self.refresh_tree_view(keep_selection=False, keep_yview=True)
        self._bump_history_revision()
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
            "- 右键：打开安全操作菜单\n"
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

    def save_folders(self):
        try:
            folder_store.save_folders(self.folders_file, self.folders)
        except Exception as e:
            logger.exception("保存文件夹失败")
            messagebox.showerror("错误", f"保存文件夹失败: {e}", parent=self.root)

    def get_folder_name(self, folder_id):
        if not folder_id:
            return None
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
        pinned = [r for r in self.clipboard_history if r.get("pinned")]
        others = [r for r in self.clipboard_history if not r.get("pinned")]
        sort_mode = self.sort_var.get() if hasattr(self, "sort_var") else "置顶优先"
        if sort_mode in {"最新优先", "最早优先"}:
            reverse = sort_mode == "最新优先"
            key = lambda record: str(record.get("timestamp", ""))
            pinned = sorted(pinned, key=key, reverse=reverse)
            others = sorted(others, key=key, reverse=reverse)
        return pinned + others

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
            return f"{prefix}点击预览图片"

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

    def _insert_record_row(self, record):
        if not record:
            return
        record_id = record.get("id")
        if not record_id:
            return

        query = self._get_filter_query()
        if not self._is_record_visible(record, query=query):
            return

        tags = ("pinned",) if record.get("pinned") else ()
        timestamp = record.get("timestamp", "")
        record_type = record.get("type", "text")
        type_label = self._format_record_type(record)

        if record_type == "image":
            img_filename = record.get("content", "")
            img_path = self._resolve_image_path(img_filename)
            img_exists = bool(img_path and os.path.exists(img_path))
            display_text = self._format_record_display_text(record, image_exists=img_exists)
            thumbnail = self.create_thumbnail(img_path) if img_exists else None
            self.tree.insert(
                "",
                "end",
                iid=record_id,
                text="",
                image=thumbnail or "",
                values=(type_label, timestamp, display_text),
                tags=tags,
            )
            return

        display_text = self._format_record_display_text(record)
        self.tree.insert(
            "",
            "end",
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
            "双击记录可以预览；拖动记录到右侧文件夹可以归类。"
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

    def show_about(self):
        messagebox.showinfo(
            "关于剪贴板记录器",
            f"剪贴板记录器 v{APP_VERSION}\n\n"
            "本地优先的文本与图片剪贴板历史管理工具。\n"
            "开源协议：MIT License",
            parent=self.root,
        )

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

        query = self._get_filter_query()
        visible_records = [
            record
            for record in self._iter_records_in_view_order()
            if self._is_record_visible(record, query=query)
        ]
        for record in visible_records:
            self._insert_record_row(record)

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

        self._update_tree_overview(len(visible_records))
        self._update_pin_ui()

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
                ghost = tk.Toplevel(self.root)
                ghost.overrideredirect(True)
                ghost.attributes("-topmost", True)
                label = tk.Label(ghost, text="拖动到右侧文件夹以归类", padx=8, pady=4)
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

    def scroll_to_bottom(self):
        """滚动列表到底部"""
        children = self.tree.get_children()
        if children:
            self.tree.see(children[-1])
            self.tree.yview_moveto(1)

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

    def _hide_context_menu(self, event=None):
        if not self._context_menu_visible:
            return
        try:
            self.context_menu.unpost()
        except Exception:
            pass
        self._context_menu_visible = False

    def show_context_menu(self, event):
        row_id = self.tree.identify_row(event.y)
        if not row_id:
            self._hide_context_menu()
            return "break"

        self.tree.selection_set(row_id)
        self.tree.focus(row_id)
        self._update_pin_ui()
        self._show_context_menu_now(event.x_root, event.y_root)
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
        self.refresh_folder_list(keep_selection=True)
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
        """预览图片记录"""
        img_filename = record['content']
        img_path = self._resolve_image_path(img_filename)
        
        if not img_path or not os.path.exists(img_path):
            messagebox.showerror("错误", f"图片文件未找到: {img_path}", parent=self.root)
            return
            
        # 创建预览窗口
        preview_window = tk.Toplevel(self.root)
        preview_window.title("图片预览")
        preview_window.geometry("600x500")
        
        # 确保窗口支持调整大小和最大化
        preview_window.resizable(True, True)
        
        # 在Windows系统上，明确设置窗口样式以显示最大化按钮
        if os.name == 'nt':
            try:
                import ctypes
                hwnd = ctypes.windll.user32.GetParent(preview_window.winfo_id())
                style = ctypes.windll.user32.GetWindowLongW(hwnd, -16)  # GWL_STYLE
                style |= 0x00010000  # WS_MAXIMIZEBOX
                ctypes.windll.user32.SetWindowLongW(hwnd, -16, style)
            except Exception as e:
                print(f"设置窗口最大化按钮失败: {e}")
        
        # 设置预览窗口图标
        try:
            preview_window.iconbitmap(self.icon_path)
            if hasattr(self, 'icon_photo'):
                preview_window.iconphoto(True, self.icon_photo)
        except Exception as e:
            print(f"设置预览窗口图标失败: {e}")
        
        # 创建滚动视图以支持大图片
        canvas = tk.Canvas(preview_window)
        scrollbar_y = ttk.Scrollbar(preview_window, orient="vertical", command=canvas.yview)
        scrollbar_x = ttk.Scrollbar(preview_window, orient="horizontal", command=canvas.xview)
        
        # 配置画布滚动
        canvas.configure(yscrollcommand=scrollbar_y.set, xscrollcommand=scrollbar_x.set)
        canvas.bind('<Configure>', lambda e: canvas.configure(scrollregion=canvas.bbox("all")))
        
        # 放置滚动条和画布
        scrollbar_y.pack(side="right", fill="y")
        scrollbar_x.pack(side="bottom", fill="x")
        canvas.pack(side="left", fill="both", expand=True)
        
        # 加载图片
        try:
            with Image.open(img_path) as image:
                image_copy = image.copy()
            # 获取图片尺寸
            img_width, img_height = image_copy.size
            
            # 创建PhotoImage
            photo = ImageTk.PhotoImage(image_copy)
            
            # 在画布上显示图片
            canvas.create_image(0, 0, image=photo, anchor="nw")
            # 设置滚动区域为图片大小
            canvas.config(scrollregion=(0, 0, img_width, img_height))
            
            # 需要保留对PhotoImage的引用，否则会被垃圾回收
            canvas.image = photo
            
            # 创建按钮框架
            button_frame = tk.Frame(preview_window)
            button_frame.pack(fill=tk.X, padx=10, pady=10)
            
            # 复制按钮
            copy_button = tk.Button(
                button_frame,
                text="复制到剪贴板",
                command=lambda: self.copy_image_to_clipboard(img_path, preview_window)
            )
            copy_button.pack(side=tk.LEFT)
            
            # 关闭按钮
            close_button = tk.Button(button_frame, text="关闭", command=preview_window.destroy)
            close_button.pack(side=tk.RIGHT)
            
        except Exception as e:
            messagebox.showerror("错误", f"无法加载图片: {e}", parent=preview_window)
    
    def preview_text(self, record):
        """预览文本记录"""
        content = record['content']
        
        # 创建预览窗口
        preview_window = tk.Toplevel(self.root)
        preview_window.title("内容预览")
        preview_window.geometry("500x400")
        
        # 确保窗口支持调整大小和最大化
        preview_window.resizable(True, True)
        
        # 在Windows系统上，明确设置窗口样式以显示最大化按钮
        if os.name == 'nt':
            try:
                import ctypes
                # 获取窗口句柄
                hwnd = ctypes.windll.user32.GetParent(preview_window.winfo_id())
                # 设置窗口样式 - 添加最大化按钮
                style = ctypes.windll.user32.GetWindowLongW(hwnd, -16)  # GWL_STYLE
                style |= 0x00010000  # WS_MAXIMIZEBOX
                ctypes.windll.user32.SetWindowLongW(hwnd, -16, style)
            except Exception as e:
                print(f"设置窗口最大化按钮失败: {e}")
        
        # 设置预览窗口图标
        try:
            preview_window.iconbitmap(self.icon_path)
            # 使用iconphoto设置预览窗口图标
            if hasattr(self, 'icon_photo'):
                preview_window.iconphoto(True, self.icon_photo)
        except Exception as e:
            print(f"设置预览窗口图标失败: {e}")
        
        # 创建文本框
        text_widget = scrolledtext.ScrolledText(preview_window, wrap=tk.WORD)
        text_widget.pack(fill=tk.BOTH, expand=True, padx=10, pady=10)
        
        # 显示内容
        text_widget.insert(tk.END, content)
        
        # 创建按钮框架
        button_frame = tk.Frame(preview_window)
        button_frame.pack(fill=tk.X, padx=10, pady=10)
        
        # 复制按钮
        copy_button = tk.Button(
            button_frame, 
            text="复制到剪贴板", 
            command=lambda: self.copy_to_clipboard(text_widget.get("1.0", tk.END).strip(), preview_window)
        )
        copy_button.pack(side=tk.LEFT)
        
        # 保存编辑后的内容按钮
        save_button = tk.Button(
            button_frame,
            text="保存为新记录",
            command=lambda: self.save_edited_content(text_widget.get("1.0", tk.END).strip(), preview_window)
        )
        save_button.pack(side=tk.LEFT, padx=5)
        
        # 关闭按钮
        close_button = tk.Button(button_frame, text="关闭", command=preview_window.destroy)
        close_button.pack(side=tk.RIGHT)
        
        # 应用当前主题
        theme = self.themes[self.current_theme]
        text_widget.config(
            bg=theme["text_bg"],
            fg=theme["text_fg"],
            insertbackground=theme["fg"]  # 设置光标颜色与前景色相同
        )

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
        # 从历史记录中删除
        self.clipboard_history = [record for record in self.clipboard_history 
                                if record.get("id") != record_id]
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

        self._save_log_after_id = self.root.after(500, self._write_log_file_atomic)

    def _write_log_file_atomic(self):
        self._save_log_after_id = None
        try:
            history_store.save_json_atomic(self.log_file, self.clipboard_history)
        except Exception as e:
            logger.exception("保存历史日志失败")
            messagebox.showerror("错误", f"保存日志文件失败: {e}", parent=self.root)

    def load_log(self):
        try:
            history, migrated = history_store.load_history(
                self.log_file,
                uuid_fn=lambda: str(uuid.uuid4()),
            )
            self.clipboard_history = history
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
                self._cleanup_removed_image_files(image_filenames)
                self.thumbnail_cache = {}
                self.tree.delete(*self.tree.get_children())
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

        def worker():
            self._enqueue_event("image_ingest_progress", suffix="图片处理中…")

            try:
                stream = BytesIO(image_data)
                with Image.open(stream) as img:
                    img_copy = img.copy()

                incoming_hash = self._compute_image_hash_from_pil(img_copy)
                if not incoming_hash:
                    raise RuntimeError("image hash failed")

                buf = BytesIO()
                img_copy.save(buf, format="PNG")
                png_bytes = buf.getvalue()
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
        previous_history = self.clipboard_history
        result = dedupe_rules.apply_new_image_hash(
            self.clipboard_history,
            image_hash=str(incoming_hash),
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
        self._cleanup_removed_image_files(result.removed_image_filenames)

        self.refresh_folder_list(keep_selection=True)
        self.refresh_tree_view(keep_selection=False, keep_yview=True)
        self._bump_history_revision()
        self.save_log()

    def _start_background_full_dedup(self, *, reason: str):
        self._full_dedup_generation += 1
        generation = self._full_dedup_generation
        revision = int(getattr(self, "_history_revision", 0) or 0)
        images_dir = self.images_dir
        self._set_status_suffix(f"{reason}…")

        snapshot = [
            (idx, dict(rec))
            for idx, rec in enumerate(list(self.clipboard_history))
            if isinstance(rec, dict)
        ]

        def worker():
            record_hashes = {}
            try:
                image_items = []
                for _, rec in snapshot:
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
                snapshot_history = []
                for _, rec in snapshot:
                    rid = rec.get("id")
                    if rid and rid in record_hashes:
                        rec["image_hash"] = record_hashes[rid]
                    snapshot_history.append(rec)

                deduped = dedupe_rules.dedupe_all(snapshot_history)
                new_history = deduped.history
                removed_image_files = deduped.removed_image_filenames
            except Exception:
                logger.exception("全量去重计算失败")
                new_history = [rec for _, rec in snapshot]
                removed_image_files = []

            self._enqueue_event(
                "full_dedup_apply",
                reason=reason,
                generation=generation,
                revision=revision,
                history=new_history,
                removed_image_files=removed_image_files,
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

        self.clipboard_history = [dict(r) for r in new_history if isinstance(r, dict)]
        self._cleanup_removed_image_files(removed_image_files)

        self.refresh_tree_view(keep_selection=False, keep_yview=True)
        self.refresh_folder_list(keep_selection=True)
        self._bump_history_revision()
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
        self._cleanup_removed_image_files(deduped.removed_image_filenames)

        self._bump_history_revision()
        self._set_status_suffix("")

    def save_edited_content(self, content, window):
        """保存编辑后的内容为新记录"""
        if content:
            # 检查编辑后的内容是否与任何现有记录相同
            content_exists = False
            for record in self.clipboard_history:
                if record['content'] == content:
                    content_exists = True
                    break
            
            if content_exists:
                # 内容已存在
                messagebox.showinfo("提示", "编辑后的内容与现有记录相同，未创建新记录", parent=window)
                self.statusbar.config(text="编辑内容与现有记录相同，未创建新记录")
            else:
                # 内容不存在，保存为新记录
                self.write_log(content)
                messagebox.showinfo("成功", "内容已保存为新记录", parent=window)
                self.statusbar.config(text="编辑内容已保存为新记录")

    def create_thumbnail(self, img_path):
        """创建图片缩略图"""
        try:
            # 检查缓存
            if img_path in self.thumbnail_cache:
                return self.thumbnail_cache[img_path]
                
            # 加载图片
            with Image.open(img_path) as img:
                img = img.convert('RGBA')
            
            # 创建白色背景图像
            bg = Image.new('RGBA', self.thumbnail_size, (255, 255, 255, 255))
            
            # 调整图片大小，保持宽高比
            img.thumbnail((self.thumbnail_size[0]-10, self.thumbnail_size[1]-10))
            
            # 计算居中位置
            x = (self.thumbnail_size[0] - img.width) // 2
            y = (self.thumbnail_size[1] - img.height) // 2
            
            # 将图片贴到白色背景上
            bg.paste(img, (x, y), img)
            
            # 转换为PhotoImage对象
            photo = ImageTk.PhotoImage(bg)
            
            # 缓存并返回
            self.thumbnail_cache[img_path] = photo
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
    root = tk.Tk()
    app = ClipboardLoggerApp(root)
    root.mainloop()
