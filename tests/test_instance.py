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
    import time
    import app_server
    server = app_server.serve_in_background(0)
    try:
        port = server.server_address[1]
        connection = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        started = time.perf_counter()
        connection.request("GET", "/api/ping")
        response = connection.getresponse()
        ping = json.loads(response.read().decode("utf-8"))
        connection.close()
        assert time.perf_counter() - started < 2
        assert response.status == 200
        assert int(ping["bridgeVersion"]) >= 16
        connection = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        started = time.perf_counter()
        connection.request("GET", "/api/status")
        response = connection.getresponse()
        payload = json.loads(response.read().decode("utf-8"))
        connection.close()
        assert time.perf_counter() - started < 2
        assert response.status == 200
        assert int(payload["bridgeVersion"]) >= 16
    finally:
        server.shutdown()
        server.server_close()


def test_status_request_does_not_wait_for_a_blocked_refresh():
    import http.client
    import json
    import threading
    import time
    from http.server import ThreadingHTTPServer

    import sonora_studio
    from app_server import SonoraHandler

    release = threading.Event()
    entered = threading.Event()

    def blocked(timings=None):
        if threading.current_thread().name not in {"sonora-status", "test-refresh"}:
            raise AssertionError(f"status was built on {threading.current_thread().name}")
        entered.set()
        release.wait(5)
        return {"bridgeVersion": 17, "ok": False, "readiness": "offline", "engine": "background"}

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), SonoraHandler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    original = sonora_studio.build_status_payload
    sonora_studio._STATUS_STATE["hold"] = True
    sonora_studio.build_status_payload = blocked
    try:
        with sonora_studio._STATUS_LOCK:
            sonora_studio._STATUS_STATE["cache"] = {}
        threading.Thread(target=sonora_studio.refresh_status_cache, name="test-refresh", daemon=True).start()
        assert entered.wait(2)
        with sonora_studio._STATUS_LOCK:
            sonora_studio._STATUS_STATE["cache"] = {}
        port = httpd.server_address[1]
        started = time.perf_counter()
        connection = http.client.HTTPConnection("127.0.0.1", port, timeout=2)
        connection.request("GET", "/api/ping")
        response = connection.getresponse()
        ping = json.loads(response.read().decode("utf-8"))
        connection.close()
        assert response.status == 200
        assert ping["bridgeVersion"] == 17
        connection = http.client.HTTPConnection("127.0.0.1", port, timeout=2)
        connection.request("GET", "/api/status")
        response = connection.getresponse()
        payload = json.loads(response.read().decode("utf-8"))
        connection.close()
        assert time.perf_counter() - started < 1
        assert response.status == 200
        assert payload["readiness"] == "starting"
        assert payload["bridgeVersion"] == 17
    finally:
        release.set()
        sonora_studio._STATUS_STATE["hold"] = False
        sonora_studio.build_status_payload = original
        httpd.shutdown()
        httpd.server_close()


def test_status_refresh_logs_phase_timings(monkeypatch):
    import sonora_audio
    import sonora_runtime
    import sonora_studio
    from sonora_engines import ACESTEP_LIMITS

    notes = []
    monkeypatch.setattr("sonora_instance.append_bridge_log", notes.append)

    class Engine:
        id = "acestep"
        display_name = "ACE-Step 1.5"
        limits = ACESTEP_LIMITS

        def health(self):
            return {"ok": False, "error": "offline", "engineName": self.display_name, "models": []}

    monkeypatch.setattr(sonora_studio, "get_engine", lambda engine_id=None: Engine())
    monkeypatch.setattr(sonora_audio, "demucs_available", lambda: False)
    monkeypatch.setattr(sonora_runtime, "describe_engines", lambda: {
        "acestep": {"error": "ACE-Step isn't running.", "log": ""},
        "flash": {},
        "actions": [],
        "suggestion": "",
        "job": None,
    })
    sonora_studio._STATUS_STATE["logged"] = False
    payload = sonora_studio.refresh_status_cache()
    text = "\n".join(notes)
    assert payload["readiness"] == "offline"
    assert payload["bridgeVersion"] == 17
    for name in ("health", "stems", "runtime", "total"):
        assert name in text


def test_disconnected_client_does_not_escape(monkeypatch):
    from http.server import BaseHTTPRequestHandler

    import sonora_studio
    from app_server import SonoraHandler

    class Closed:
        def write(self, data):
            raise ConnectionResetError(10054, "forcibly closed")

    class Handler:
        wfile = Closed()

    assert sonora_studio.write_response_body(Handler(), b"{}") is False

    def explode(self):
        raise BrokenPipeError("pipe")

    monkeypatch.setattr(BaseHTTPRequestHandler, "handle_one_request", explode)
    handler = SonoraHandler.__new__(SonoraHandler)
    handler.handle_one_request()


def test_bridge_wait_keeps_the_window_alive_past_twenty_seconds(monkeypatch):
    import start_sonora

    clock = {"now": 1000.0}
    notes = []
    monkeypatch.setattr(start_sonora.time, "monotonic", lambda: clock["now"])
    monkeypatch.setattr(start_sonora.time, "sleep", lambda seconds: clock.__setitem__("now", clock["now"] + seconds))
    monkeypatch.setattr("sonora_instance.append_bridge_log", notes.append)

    class Window:
        def __init__(self):
            self.updates = 0
            self.cancelled = False

        def set_phase(self, step, log_name=""):
            assert "bridge" in step.lower()

        def update(self):
            self.updates += 1
            return True

    def get_json(url, timeout=2.0):
        assert url.endswith("/api/ping")
        assert timeout <= 0.5
        if clock["now"] < 1025:
            return None
        return {"ok": True, "bridgeVersion": 17, "service": "sonora"}

    monkeypatch.setattr(start_sonora, "get_json", get_json)
    window = Window()
    result = start_sonora.wait_for_bridge("http://127.0.0.1:5175/", window, timeout=120)
    assert result["bridgeVersion"] == 17
    assert clock["now"] >= 1025
    assert window.updates > 1
    assert any("/api/ping" in note for note in notes)


def test_bridge_wait_uses_the_full_timeout(monkeypatch):
    import start_sonora

    clock = {"now": 500.0}
    monkeypatch.setattr(start_sonora.time, "monotonic", lambda: clock["now"])
    monkeypatch.setattr(start_sonora.time, "sleep", lambda seconds: clock.__setitem__("now", clock["now"] + seconds))
    monkeypatch.setattr("sonora_instance.append_bridge_log", lambda message: None)
    monkeypatch.setattr(start_sonora, "get_json", lambda url, timeout=2.0: None)

    class Window:
        cancelled = False

        def set_phase(self, step, log_name=""):
            return None

        def update(self):
            return True

    assert start_sonora.wait_for_bridge("http://127.0.0.1:5175", Window(), timeout=120) is None
    assert clock["now"] >= 620


def test_bridge_wait_stops_when_the_window_closes(monkeypatch):
    import start_sonora

    clock = {"now": 10.0}
    monkeypatch.setattr(start_sonora.time, "monotonic", lambda: clock["now"])
    monkeypatch.setattr(start_sonora.time, "sleep", lambda seconds: clock.__setitem__("now", clock["now"] + seconds))
    monkeypatch.setattr("sonora_instance.append_bridge_log", lambda message: None)
    monkeypatch.setattr(start_sonora, "get_json", lambda url, timeout=2.0: None)

    class Window:
        cancelled = True

        def set_phase(self, step, log_name=""):
            return None

        def update(self):
            return False

    assert start_sonora.wait_for_bridge("http://127.0.0.1:5175/", Window(), timeout=120) is None
    assert clock["now"] < 20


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
