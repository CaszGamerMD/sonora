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


def test_choose_port_stops_sonora_and_skips_other_programs(monkeypatch):
    held = {5174: (60, r"C:\Windows\System32\svchost.exe"), 5175: (50, r"C:\Apps\SonoraStudio.exe")}
    killed = []

    def port_open(port):
        return port in held

    def listener(port):
        return held.get(port)

    def terminate(pid):
        killed.append(pid)
        held.pop(5175, None)

    monkeypatch.setattr(sonora_instance, "_port_is_open", port_open)
    monkeypatch.setattr(sonora_instance, "listener_on_port", listener)
    monkeypatch.setattr(sonora_instance, "terminate_tree", terminate)
    notes = []
    port = sonora_instance.choose_bridge_port(notes.append, ports=(5174, 5175, 5176))
    assert port == 5175
    assert killed == [50]
    assert any("PID 60" in note and "svchost.exe" in note for note in notes)


def test_in_process_bridge_answers_status():
    import http.client
    import json
    import app_server
    server = app_server.serve_in_background(0)
    try:
        port = server.server_address[1]
        connection = http.client.HTTPConnection("127.0.0.1", port, timeout=60)
        connection.request("GET", "/api/status")
        response = connection.getresponse()
        payload = json.loads(response.read().decode("utf-8"))
        connection.close()
        assert response.status == 200
        assert int(payload["bridgeVersion"]) >= 16
    finally:
        server.shutdown()
        server.server_close()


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
