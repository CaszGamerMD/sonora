"""Helpers for the frozen Windows executables.

PyInstaller's onefile splash is shown by the bootloader, before this module
runs. ``close_boot_splash`` hides it once a real window is on screen. Outside
a frozen build, or when the splash was already closed, it does nothing.
"""

from __future__ import annotations

import sys


def close_boot_splash() -> None:
    if not getattr(sys, "frozen", False):
        return
    try:
        import pyi_splash
    except ImportError:
        return
    try:
        if not pyi_splash.is_alive():
            return
        pyi_splash.close()
    except Exception:
        return
