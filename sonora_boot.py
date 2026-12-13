"""Helpers for the frozen Windows executables.

PyInstaller's onefile splash is shown by the bootloader, before this module
runs. ``close_boot_splash`` hides it once a real window is on screen. Outside
a frozen build, or when the splash was already closed, it does nothing.
"""

from __future__ import annotations

import os
import sys


def close_boot_splash() -> None:
    """Hide a PyInstaller onefile splash. No-op without the bootloader IPC variable."""
    if not getattr(sys, "frozen", False):
        return
    # Importing pyi_splash without this variable logs a KeyError and can block.
    # Child processes, including a bridge, never have the splash server.
    if "_PYI_SPLASH_IPC" not in os.environ:
        return
    try:
        import pyi_splash
    except Exception:
        return
    try:
        if not pyi_splash.is_alive():
            return
        pyi_splash.close()
    except Exception:
        return
