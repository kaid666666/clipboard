# -*- mode: python ; coding: utf-8 -*-
"""生产级精简 Windows 单文件打包配置（禁用 UPX 以避免杀软误报）。"""

import os
import re

ROOT_DIR = os.path.abspath(os.path.join(SPECPATH, ".."))
ICON_PATH = os.path.join(ROOT_DIR, "clipboard.ico")

# 明确排除本项目未使用的重型标准库、三方包与非 Windows 后端
EXCLUDED_MODULES = [
    # 打包/构建工具链（常被间接入图）
    "setuptools",
    "pkg_resources",
    "distutils",
    "pip",
    "wheel",
    "packaging",
    # 测试与调试工具
    "unittest",
    "pytest",
    "doctest",
    "pdb",
    "pydoc",
    "pydoc_data",
    "test",
    "_pyrepl",
    "idlelib",
    "tkinter.test",
    "tkinter.tix",
    "turtle",
    "turtledemo",
    # 网络/邮件/异步/多进程/数据库（本项目纯本地离线）
    "asyncio",
    "multiprocessing",
    "concurrent.futures",
    "sqlite3",
    "ssl",
    "_ssl",
    "_hashlib",
    "http",
    "urllib",
    "urllib3",
    "email",
    "ftplib",
    "smtplib",
    "poplib",
    "imaplib",
    "xmlrpc",
    "xml",
    "xml.etree",
    "pyexpat",
    "html",
    "webbrowser",
    # 未使用的编解码与数学库
    "difflib",
    "decimal",
    "_decimal",
    "fractions",
    "statistics",
    "tomllib",
    "tarfile",
    "gzip",
    "csv",
    "venv",
    "ensurepip",
    "curses",
    # Pillow 未使用的字体渲染/色彩管理/冷门图像格式插件（仅保留 PNG/BMP/ICO/DIB/JPEG/GIF）
    "PIL.ImageFont",
    "PIL.ImageCms",
    "PIL._imagingft",
    "PIL._imagingcms",
    "PIL._webp",
    "PIL.WebPImagePlugin",
    "PIL.TiffImagePlugin",
    "PIL.PdfImagePlugin",
    "PIL.PsdImagePlugin",
    "PIL.Jpeg2KImagePlugin",
    "PIL.FpxImagePlugin",
    "PIL.MicImagePlugin",
    "PIL.MspImagePlugin",
    "PIL.PcdImagePlugin",
    "PIL.PcxImagePlugin",
    "PIL.SgiImagePlugin",
    "PIL.SunImagePlugin",
    "PIL.TgaImagePlugin",
    "PIL.XbmImagePlugin",
    "PIL.XpmImagePlugin",
    "PIL.BlpImagePlugin",
    "PIL.CurImagePlugin",
    "PIL.DcxImagePlugin",
    "PIL.DdsImagePlugin",
    "PIL.EpsImagePlugin",
    "PIL.FitsImagePlugin",
    "PIL.FliImagePlugin",
    "PIL.GbrImagePlugin",
    "PIL.GdImageFile",
    "PIL.Hdf5StubImagePlugin",
    "PIL.IcnsImagePlugin",
    "PIL.ImImagePlugin",
    "PIL.ImtImagePlugin",
    "PIL.IptcImagePlugin",
    "PIL.McIdasImagePlugin",
    "PIL.MpegImagePlugin",
    "PIL.PalmImagePlugin",
    "PIL.PixarImagePlugin",
    "PIL.QoiImagePlugin",
    "PIL.SpiderImagePlugin",
    "PIL.WmfImagePlugin",
    "PIL.XVThumbImagePlugin",
    # pystray 非 Windows 后端
    "pystray._appindicator",
    "pystray._darwin",
    "pystray._gtk",
    "pystray._xorg",
    "pystray._uiview",
    "gi",
    "AppKit",
    "Xlib",
]

# 明确过滤的二进制 DLL/PYD（SHA-256 走 Python 3.13 内置 _sha2，无需 OpenSSL）
DROP_BINARY_PATTERNS = (
    "libcrypto-3",
    "libssl-3",
    "_ssl.",
    "_hashlib.",
    "_imagingft",
    "_imagingcms",
    "_webp",
    "pyexpat",
    "_elementtree",
    "_decimal",
)

KEEP_TCL_ENCODINGS = {
    "ascii.enc",
    "utf-8.enc",
    "utf-16.enc",
    "unicode.enc",
    "iso8859-1.enc",
    "cp1252.enc",
    "cp936.enc",
    "gb2312.enc",
    "gb2312-raw.enc",
    "gb12345.enc",
    "gb1988.enc",
    "euc-cn.enc",
    "big5.enc",
    "shiftjis.enc",
}

KEEP_TCL_MSG_RE = re.compile(r"^(root|en.*|zh.*)\.msg$", re.I)


def _keep_binary(entry):
    name = entry[0].lower().replace("\\", "/")
    return not any(pat in name for pat in DROP_BINARY_PATTERNS)


def _keep_data(entry):
    name = entry[0].lower().replace("\\", "/")
    if name.startswith("_tcl_data/tzdata/"):
        return False
    if name.startswith("_tk_data/demos/") or name.startswith("_tk_data/images/"):
        return False
    if name.startswith("_tcl_data/encoding/"):
        return os.path.basename(name) in KEEP_TCL_ENCODINGS
    if name.startswith("_tcl_data/msgs/") or name.startswith("_tk_data/msgs/"):
        return bool(KEEP_TCL_MSG_RE.match(os.path.basename(name)))
    return True


app_version = "6.8.0"
with open(os.path.join(ROOT_DIR, "clipboard_logger_gui.py"), "r", encoding="utf-8") as _f:
    _m = re.search(r'^APP_VERSION\s*=\s*"([^"]+)"', _f.read(), re.M)
    if _m:
        app_version = _m.group(1)

a = Analysis(
    [os.path.join(ROOT_DIR, "clipboard_logger_gui.py")],
    pathex=[ROOT_DIR],
    binaries=[],
    datas=[(ICON_PATH, ".")],
    hiddenimports=["win32clipboard", "_sha2"],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=EXCLUDED_MODULES,
    noarchive=False,
    optimize=2,
)

a.binaries = [b for b in a.binaries if _keep_binary(b)]
a.datas = [d for d in a.datas if _keep_data(d)]

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name=f"ClipboardLogger-{app_version}-win64",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=ICON_PATH,
)
