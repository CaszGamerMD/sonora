"""The frozen executables name themselves and can close a bootloader splash."""

from __future__ import annotations

import struct
import sys
from pathlib import Path

import sonora_boot

ROOT = Path(__file__).resolve().parents[1]


def test_close_boot_splash_does_nothing_when_not_frozen(monkeypatch):
    monkeypatch.delattr(sonora_boot.sys, "frozen", raising=False)
    sonora_boot.close_boot_splash()


def test_close_boot_splash_closes_a_live_splash_once(monkeypatch):
    closed = []

    class FakeSplash:
        @staticmethod
        def is_alive():
            return not closed

        @staticmethod
        def close():
            closed.append(True)

    monkeypatch.setattr(sonora_boot.sys, "frozen", True, raising=False)
    monkeypatch.setenv("_PYI_SPLASH_IPC", "51234")
    monkeypatch.setitem(sys.modules, "pyi_splash", FakeSplash)
    sonora_boot.close_boot_splash()
    sonora_boot.close_boot_splash()
    assert closed == [True]


def test_close_boot_splash_ignores_a_frozen_app_without_splash_ipc(monkeypatch):
    imported = []
    real_import = __import__

    def tracking_import(name, *args, **kwargs):
        if name == "pyi_splash":
            imported.append(name)
            raise KeyError("_PYI_SPLASH_IPC")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(sonora_boot.sys, "frozen", True, raising=False)
    monkeypatch.delenv("_PYI_SPLASH_IPC", raising=False)
    monkeypatch.setattr("builtins.__import__", tracking_import)
    sonora_boot.close_boot_splash()
    assert imported == []


def test_close_boot_splash_swallows_a_broken_splash_module(monkeypatch):
    real_import = __import__

    def broken_import(name, *args, **kwargs):
        if name == "pyi_splash":
            raise KeyError("_PYI_SPLASH_IPC")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(sonora_boot.sys, "frozen", True, raising=False)
    monkeypatch.setenv("_PYI_SPLASH_IPC", "1")
    monkeypatch.setattr("builtins.__import__", broken_import)
    sonora_boot.close_boot_splash()


def test_splash_images_carry_the_startup_sentence():
    expected = {
        "sonora-setup-splash.png": "Starting Sonora setup…",
        "sonora-studio-splash.png": "Starting Sonora Studio…",
    }
    for name, sentence in expected.items():
        data = (ROOT / "assets" / name).read_bytes()
        assert data.startswith(b"\x89PNG\r\n\x1a\n")
        width, height = struct.unpack(">II", data[16:24])
        assert width <= 760 and height <= 480
        assert sentence.encode("utf-8") in data


def test_specs_splash_and_version_resources():
    setup_spec = (ROOT / "sonora_setup_installer.spec").read_text(encoding="utf-8")
    studio_spec = (ROOT / "sonora.spec").read_text(encoding="utf-8")
    assert "Splash(" in setup_spec and "sonora-setup-splash.png" in setup_spec
    assert "sonora_setup_version.txt" in setup_spec
    assert "exclude_binaries=True" in studio_spec and "COLLECT(" in studio_spec
    assert "splash = Splash" not in studio_spec
    assert "sonora_studio_version.txt" in studio_spec
    setup_version = (ROOT / "assets" / "sonora_setup_version.txt").read_text(encoding="utf-8")
    studio_version = (ROOT / "assets" / "sonora_studio_version.txt").read_text(encoding="utf-8")
    assert "FileDescription', 'Sonora Setup'" in setup_version
    assert "ProductName', 'Sonora Setup'" in setup_version
    assert "FileDescription', 'Sonora Studio'" in studio_version
    assert "ProductName', 'Sonora Studio'" in studio_version
