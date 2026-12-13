"""Managed engine install and startup. Subprocess and HTTP are mocked."""

from __future__ import annotations

import http.client
import json
import threading
from http.server import ThreadingHTTPServer

import pytest

import sonora_runtime
from app_server import SonoraHandler
from sonora_engines import EngineError, friendly_connection_message


@pytest.fixture()
def server():
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), SonoraHandler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    yield httpd
    httpd.shutdown()


def request(server, method, path, body=None):
    connection = http.client.HTTPConnection("127.0.0.1", server.server_address[1], timeout=30)
    data = json.dumps(body or {}).encode("utf-8")
    connection.request(method, path, body=data, headers={"Content-Type": "application/json"})
    response = connection.getresponse()
    payload = json.loads(response.read().decode("utf-8"))
    connection.close()
    return response.status, payload


def test_connection_refused_is_a_plain_sentence():
    message = friendly_connection_message(
        "http://127.0.0.1:8001/release_task",
        OSError("<urlopen error [WinError 10061] No connection could be made because the target machine actively refused it>"),
    )
    assert message == "ACE-Step isn't running."
    assert "WinError" not in message
    assert "urlopen" not in message


def test_acestep_command_uses_small_lm_and_offload(tmp_path):
    root = tmp_path / "ACE-Step-1.5"
    python = root / "python_embeded" / "python.exe"
    command = sonora_runtime.acestep_command(root, python, 8002)
    assert command[:3] == [str(python), str(root / "acestep" / "api_server.py"), "--host"]
    assert "--init-llm" in command
    assert command[command.index("--lm-model-path") + 1] == "acestep-5Hz-lm-0.6B"
    assert "--port" in command and "8002" in command
    env = sonora_runtime.acestep_environment()
    assert env["ACESTEP_OFFLOAD_TO_CPU"] == "true"
    assert env["ACESTEP_LM_MODEL_PATH"] == "acestep-5Hz-lm-0.6B"
    assert env["ACESTEP_CONFIG_PATH"] == "acestep-v15-turbo"
    assert env["ACESTEP_DOWNLOAD_SOURCE"] == "huggingface"


def test_busy_port_moves_to_the_next_free_one(monkeypatch):
    def open_port(port):
        return port == 8001

    monkeypatch.setattr(sonora_runtime, "port_is_open", open_port)
    monkeypatch.setattr(sonora_runtime, "acestep_is_ready", lambda port: False)
    port, should_start = sonora_runtime.choose_acestep_port()
    assert port == 8002
    assert should_start is True


def test_existing_acestep_is_reused(monkeypatch):
    monkeypatch.setattr(sonora_runtime, "port_is_open", lambda port: port == 8001)
    monkeypatch.setattr(sonora_runtime, "acestep_is_ready", lambda port: port == 8001)
    port, should_start = sonora_runtime.choose_acestep_port()
    assert port == 8001
    assert should_start is False


def test_setup_downloads_the_official_package_and_not_weights(monkeypatch, tmp_path):
    seen = {}

    def fake_download(destination, progress):
        seen["url_constant"] = sonora_runtime.ACE_PACKAGE_URL
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(b"not-a-real-archive")
        progress(10, 10)

    def fake_extract(archive, destination):
        package = destination / "ACE-Step-1.5"
        (package / "acestep").mkdir(parents=True)
        (package / "acestep" / "api_server.py").write_text("print('api')\n", encoding="utf-8")
        (package / "python_embeded").mkdir()
        (package / "python_embeded" / "python.exe").write_bytes(b"")

    monkeypatch.setattr(sonora_runtime, "download_official_package", fake_download)
    monkeypatch.setattr(sonora_runtime, "extract_archive", fake_extract)
    monkeypatch.setattr(sonora_runtime, "USER_DATA_DIR", tmp_path)
    job = {"stage": "", "status": "running", "received": 0, "total": 0}
    root = sonora_runtime.setup_acestep(job)
    assert sonora_runtime.ACE_PACKAGE_URL == "https://files.acemusic.ai/acemusic/win/ACE-Step-1.5.7z"
    assert "huggingface.co" not in sonora_runtime.ACE_PACKAGE_URL
    assert (root / "acestep" / "api_server.py").is_file()
    assert job["status"] == "succeeded"
    assert seen["url_constant"].endswith("ACE-Step-1.5.7z")


def test_flash_plan_never_downloads_the_cli(tmp_path):
    exe = tmp_path / "acemusic.exe"
    exe.write_bytes(b"")
    plan = sonora_runtime.flash_start_plan(exe, models_ready=True)
    assert plan == [[str(exe), "service", "start", "--models", str(sonora_runtime.MODEL_DIR), "--out", str(sonora_runtime.USER_DATA_DIR / "flash-sessions"), "--staged"]]
    flat = " ".join(" ".join(command) for command in sonora_runtime.flash_start_plan(exe, models_ready=False))
    assert "http" not in flat
    assert "files.acemusic.ai" not in flat
    assert "setup" in flat and "download" in flat


def test_generation_falls_back_to_a_running_flash(monkeypatch):
    monkeypatch.setattr(sonora_runtime, "active_engine_id", lambda: "acestep")
    monkeypatch.setattr(sonora_runtime, "describe_engines", lambda: {
        "active": "acestep",
        "suggestion": "Flash is already running.",
        "job": None,
        "actions": [{"id": "switch_flash", "label": "Switch to Flash"}],
        "acestep": {"installed": False, "ready": False, "host": "", "error": "ACE-Step isn't running."},
        "flash": {"installed": True, "ready": True, "host": "http://127.0.0.1:23765", "error": ""},
    })
    switched = {}
    monkeypatch.setattr(sonora_runtime, "write_settings", lambda updates: switched.update(updates))
    assert sonora_runtime.prepare_for_generation() == "flash"
    assert switched["engine"] == "flash"
    assert switched["flash_host"] == "http://127.0.0.1:23765"


def test_generation_reports_a_friendly_start_when_acestep_is_installed(monkeypatch):
    monkeypatch.setattr(sonora_runtime, "describe_engines", lambda: {
        "active": "acestep",
        "suggestion": "",
        "job": None,
        "actions": [{"id": "start", "label": "Start ACE-Step"}, {"id": "setup", "label": "Set up ACE-Step"}],
        "acestep": {"installed": True, "ready": False, "host": "", "error": "ACE-Step isn't running."},
        "flash": {"installed": False, "ready": False, "host": "", "error": ""},
    })
    monkeypatch.setattr(sonora_runtime, "begin_start", lambda engine: {"id": "job", "status": "running"})
    with pytest.raises(EngineError) as caught:
        sonora_runtime.prepare_for_generation()
    assert str(caught.value) == "ACE-Step isn't running. Sonora is starting it. The log is on this page."
    assert "WinError" not in str(caught.value)
    assert caught.value.code == "engine_starting"
    assert any(action["id"] == "start" for action in caught.value.actions)


def test_pointing_at_an_existing_folder_skips_the_download(monkeypatch, tmp_path):
    root = tmp_path / "existing"
    (root / "acestep").mkdir(parents=True)
    (root / "acestep" / "api_server.py").write_text("# api\n", encoding="utf-8")
    saved = {}
    monkeypatch.setattr(sonora_runtime, "write_settings", lambda updates: saved.update(updates))
    monkeypatch.setattr(sonora_runtime, "download_official_package", lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("downloaded")))
    job = {"stage": "", "status": "running"}
    assert sonora_runtime.setup_acestep(job, root=root) == root
    assert saved["ace_root"] == str(root)
    assert job["status"] == "succeeded"


def test_start_route_is_friendly_when_nothing_is_installed(server, monkeypatch):
    import sonora_studio
    monkeypatch.setattr(sonora_studio, "get_engine", lambda engine_id=None: type("Down", (), {
        "id": "acestep",
        "display_name": "ACE-Step 1.5",
        "limits": __import__("sonora_engines").ACESTEP_LIMITS,
        "health": lambda self: {"ok": False, "error": "ACE-Step isn't running.", "engineName": "ACE-Step 1.5", "models": []},
    })())
    monkeypatch.setattr("sonora_runtime.prepare_for_generation", lambda: (_ for _ in ()).throw(EngineError(
        "ACE-Step isn't running.",
        409,
        code="engine_offline",
        actions=[{"id": "setup", "label": "Set up ACE-Step"}, {"id": "switch_flash", "label": "Switch to Flash"}],
    )))
    status, payload = request(server, "POST", "/api/generate", {
        "title": "Hello",
        "lyrics": "line",
        "vocals": "Female vocals",
        "bpm": 90,
        "takeCount": 1,
    })
    assert status == 409
    assert payload["error"] == "ACE-Step isn't running."
    assert "urlopen" not in payload["error"]
    assert {item["id"] for item in payload["actions"]} == {"setup", "switch_flash"}
    assert payload["code"] == "engine_offline"
