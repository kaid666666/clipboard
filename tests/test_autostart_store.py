from pathlib import Path

import pytest

import autostart_store


class FakeKey:
    def __init__(self, store, path):
        self.store = store
        self.path = path

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


class FakeWinReg:
    HKEY_CURRENT_USER = "HKCU"
    KEY_READ = 1
    KEY_SET_VALUE = 2
    REG_SZ = 1

    def __init__(self):
        self.values = {}

    def OpenKey(self, root, subkey, reserved, access):
        if subkey not in self.values:
            raise FileNotFoundError(subkey)
        return FakeKey(self.values[subkey], subkey)

    def CreateKeyEx(self, root, subkey, reserved, access):
        self.values.setdefault(subkey, {})
        return FakeKey(self.values[subkey], subkey)

    def QueryValueEx(self, key, name):
        if name not in key.store:
            raise FileNotFoundError(name)
        return key.store[name], self.REG_SZ

    def SetValueEx(self, key, name, reserved, reg_type, value):
        key.store[name] = value

    def DeleteValue(self, key, name):
        if name not in key.store:
            raise FileNotFoundError(name)
        del key.store[name]


def test_build_startup_command_for_frozen_exe(tmp_path):
    exe = tmp_path / "ClipboardLogger.exe"
    cmd = autostart_store.build_startup_command(frozen=True, executable=exe)
    assert cmd == f'"{exe.resolve()}" --autostart'


def test_build_startup_command_prefers_pythonw_for_source(tmp_path):
    python_exe = tmp_path / "python.exe"
    pythonw_exe = tmp_path / "pythonw.exe"
    script = tmp_path / "clipboard_logger_gui.py"
    python_exe.write_text("", encoding="utf-8")
    pythonw_exe.write_text("", encoding="utf-8")
    script.write_text("", encoding="utf-8")

    cmd = autostart_store.build_startup_command(
        frozen=False, executable=python_exe, script_path=script
    )
    assert cmd == f'"{pythonw_exe.resolve()}" "{script.resolve()}" --autostart'


def test_enable_and_disable_autostart_round_trip():
    reg = FakeWinReg()
    assert autostart_store.is_autostart_enabled(platform="win32", winreg_module=reg) is False

    result = autostart_store.set_autostart_enabled(
        True,
        command='"C:\\App\\ClipboardLogger.exe" --autostart',
        platform="win32",
        winreg_module=reg,
    )
    assert result is True
    assert autostart_store.is_autostart_enabled(platform="win32", winreg_module=reg) is True
    assert (
        reg.values[autostart_store.RUN_KEY_PATH][autostart_store.APP_RUN_NAME]
        == '"C:\\App\\ClipboardLogger.exe" --autostart'
    )

    result = autostart_store.set_autostart_enabled(False, platform="win32", winreg_module=reg)
    assert result is False
    assert autostart_store.is_autostart_enabled(platform="win32", winreg_module=reg) is False

    # 重复关闭应幂等不报错
    assert autostart_store.set_autostart_enabled(False, platform="win32", winreg_module=reg) is False


def test_non_windows_platform_reports_unsupported():
    assert autostart_store.is_supported(platform="linux") is False
    assert autostart_store.is_autostart_enabled(platform="linux") is False
    with pytest.raises(OSError):
        autostart_store.set_autostart_enabled(True, platform="linux")
