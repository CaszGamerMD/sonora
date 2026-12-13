"""A second Sonora window is refused, and a bridge we own is reused or stopped."""

from __future__ import annotations

import os

import sonora_instance
from sonora_installer import install_app_folder, retire_legacy_onefile


def test_claim_replaces_a_dead_gui_and_rejects_a_live_one(monkeypatch, tmp_path):
    monkeypatch.setattr(sonora_instance.os, "name", "posix")
    monkeypatch.setattr(sonora_instance, "_user_dir", lambda: tmp_path)
    monkeypatch.setattr(sonora_instance, "pid_alive", lambda pid: pid == 4242)
    sonora_instance._write(sonora_instance.GUI_RECORD, {"pid": 111})
    assert sonora_instance.claim_gui_instance() is True
    assert sonora_instance._read(sonora_instance.GUI_RECORD)["pid"] == os.getpid()
    sonora_instance._write(sonora_instance.GUI_RECORD, {"pid": 4242})
    assert sonora_instance.claim_gui_instance() is False


def test_reclaim_reuses_a_healthy_bridge_and_kills_an_orphan(monkeypatch, tmp_path):
    monkeypatch.setattr(sonora_instance, "_user_dir", lambda: tmp_path)
    killed = []
    monkeypatch.setattr(sonora_instance, "pid_alive", lambda pid: pid == 77)
    monkeypatch.setattr(sonora_instance, "terminate_tree", lambda pid: killed.append(pid))
    sonora_instance.remember_bridge(77, 5175)

    def healthy(port):
        assert port == 5175
        return {"bridgeVersion": 17}

    reused = sonora_instance.reclaim_owned_bridge(healthy)
    assert reused["port"] == 5175
    assert killed == []

    def offline(port):
        return None

    assert sonora_instance.reclaim_owned_bridge(offline) is None
    assert killed == [77]
    assert sonora_instance._read(sonora_instance.BRIDGE_RECORD) == {}


def test_dead_bridge_record_is_cleared(monkeypatch, tmp_path):
    monkeypatch.setattr(sonora_instance, "_user_dir", lambda: tmp_path)
    monkeypatch.setattr(sonora_instance, "pid_alive", lambda pid: False)
    sonora_instance.remember_bridge(12, 5174)
    assert sonora_instance.reclaim_owned_bridge(lambda port: {"bridgeVersion": 17}) is None
    assert sonora_instance._read(sonora_instance.BRIDGE_RECORD) == {}


def test_bridge_wait_is_long_enough_to_show_the_status_line():
    import start_sonora
    assert start_sonora.BRIDGE_START_SECONDS >= 120
    assert "bridge" in start_sonora.BRIDGE_PHASE.lower()


def test_upgrade_removes_the_old_onefile_exe(tmp_path):
    legacy = tmp_path / "SonoraStudio.exe"
    legacy.write_bytes(b"onefile")
    bundled = tmp_path / "bundled"
    bundled.mkdir()
    (bundled / "SonoraStudio.exe").write_bytes(b"onedir")
    (bundled / "_internal").mkdir()
    assert retire_legacy_onefile(tmp_path) is True
    assert not legacy.exists()
    installed = install_app_folder(bundled, tmp_path)
    assert installed.read_bytes() == b"onedir"
    assert installed.parent.name == "SonoraStudio"
    assert not (tmp_path / "SonoraStudio.exe").exists()
