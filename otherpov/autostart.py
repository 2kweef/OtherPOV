"""Start with Windows, for the current user only."""

from __future__ import annotations

import sys

KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
NAME = "OtherPOV"


def available() -> bool:
    return sys.platform == "win32" and bool(getattr(sys, "frozen", False))


def enabled() -> bool:
    if not available():
        return False
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, KEY) as key:
            return bool(winreg.QueryValueEx(key, NAME)[0])
    except OSError:
        return False


def set_enabled(on: bool) -> None:
    import winreg

    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, KEY) as key:
        if on:
            winreg.SetValueEx(key, NAME, 0, winreg.REG_SZ, f'"{sys.executable}" --hidden')
            return
        try:
            winreg.DeleteValue(key, NAME)
        except FileNotFoundError:
            pass
