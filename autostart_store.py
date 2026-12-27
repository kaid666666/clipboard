from __future__ import annotations

import os
import sys
from pathlib import Path

RUN_KEY_PATH = r"Software\Microsoft\Windows\CurrentVersion\Run"
APP_RUN_NAME = "ClipboardLoggerGUI"
AUTOSTART_FLAG = "--autostart"


def is_supported(*, platform: str | None = None) -> bool:
    return (platform or sys.platform) == "win32"


def build_startup_command(
    *,
    frozen: bool | None = None,
    executable: str | os.PathLike[str] | None = None,
    script_path: str | os.PathLike[str] | None = None,
) -> str:
    """构造 Windows 注册表 Run 启动命令，兼容 PyInstaller 打包版与源码运行。"""
    is_frozen = bool(getattr(sys, "frozen", False)) if frozen is None else bool(frozen)
    exe_path = Path(executable if executable is not None else sys.executable).resolve()

    if is_frozen:
        return f'"{exe_path}" {AUTOSTART_FLAG}'

    launcher = exe_path
    if exe_path.name.lower() == "python.exe":
        pythonw = exe_path.with_name("pythonw.exe")
        if pythonw.exists():
            launcher = pythonw

    target_script = Path(
        script_path
        if script_path is not None
        else Path(__file__).resolve().with_name("clipboard_logger_gui.py")
    ).resolve()
    return f'"{launcher}" "{target_script}" {AUTOSTART_FLAG}'


def _get_winreg(winreg_module=None):
    if winreg_module is not None:
        return winreg_module
    import winreg

    return winreg


def is_autostart_enabled(
    *,
    app_name: str = APP_RUN_NAME,
    platform: str | None = None,
    winreg_module=None,
) -> bool:
    """检查当前用户级 Windows 开机自启注册表项是否已启用。"""
    if not is_supported(platform=platform):
        return False
    reg = _get_winreg(winreg_module)
    try:
        with reg.OpenKey(reg.HKEY_CURRENT_USER, RUN_KEY_PATH, 0, reg.KEY_READ) as key:
            value, _reg_type = reg.QueryValueEx(key, app_name)
        return bool(str(value or "").strip())
    except FileNotFoundError:
        return False
    except OSError:
        return False


def set_autostart_enabled(
    enabled: bool,
    *,
    command: str | None = None,
    app_name: str = APP_RUN_NAME,
    platform: str | None = None,
    winreg_module=None,
) -> bool:
    """启用或禁用当前用户级 Windows 开机自启，返回最终状态。"""
    if not is_supported(platform=platform):
        raise OSError("当前系统不支持 Windows 开机自启")
    reg = _get_winreg(winreg_module)

    if enabled:
        cmd = command if command is not None else build_startup_command()
        with reg.CreateKeyEx(
            reg.HKEY_CURRENT_USER, RUN_KEY_PATH, 0, reg.KEY_SET_VALUE
        ) as key:
            reg.SetValueEx(key, app_name, 0, reg.REG_SZ, cmd)
        return True

    try:
        with reg.OpenKey(
            reg.HKEY_CURRENT_USER, RUN_KEY_PATH, 0, reg.KEY_SET_VALUE
        ) as key:
            try:
                reg.DeleteValue(key, app_name)
            except FileNotFoundError:
                pass
    except FileNotFoundError:
        pass
    return False
