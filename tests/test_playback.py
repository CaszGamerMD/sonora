"""Native playback mix, transport, and route. The output device is mocked."""

from __future__ import annotations

import http.client
import json
import threading
from http.server import ThreadingHTTPServer

import numpy as np
import pytest
import soundfile as sf

import sonora_playback
from app_server import OUTPUT_DIR, SonoraHandler
from sonora_playback import NullOutput, PlaybackEngine, handle_command


@pytest.fixture()
def server():
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), SonoraHandler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    yield httpd
    httpd.shutdown()


def request(server, body):
    connection = http.client.HTTPConnection("127.0.0.1", server.server_address[1], timeout=30)
    connection.request("POST", "/api/playback", body=json.dumps(body).encode("utf-8"), headers={"Content-Type": "application/json"})
    response = connection.getresponse()
    payload = json.loads(response.read().decode("utf-8"))
    connection.close()
    return response.status, payload


def _tone(path, seconds=0.2, amplitude=0.5, rate=48000, channels=2):
    frames = int(seconds * rate)
    time_axis = np.arange(frames) / rate
    wave = (amplitude * np.sin(2 * np.pi * 440 * time_axis)).astype(np.float32)
    audio = np.column_stack([wave, wave]) if channels == 2 else wave[:, None]
    path.parent.mkdir(parents=True, exist_ok=True)
    sf.write(str(path), audio, rate)


def _engine():
    engine = PlaybackEngine(NullOutput())
    sonora_playback.set_engine(engine)
    return engine


def test_volume_seek_and_mute_shape_the_output():
    engine = _engine()
    path = OUTPUT_DIR / "playback-tone.wav"
    _tone(path)
    state = handle_command({"command": "load", "source": "song", "filename": path.name, "autoplay": True})
    assert state["playing"] is True
    assert state["duration"] == 0.2
    loud = engine.output.pull(480)
    assert float(np.max(np.abs(loud))) > 0.2
    handle_command({"command": "volume", "value": 0.0})
    silent = engine.output.pull(480)
    assert float(np.max(np.abs(silent))) == 0.0
    handle_command({"command": "seek", "seconds": 0.1})
    assert handle_command({"command": "state"})["position"] == 0.1
    handle_command({"command": "pause"})
    assert handle_command({"command": "state"})["playing"] is False


def test_stem_solo_and_mute_change_the_live_mix(tmp_path):
    engine = _engine()
    song = "stem-song.wav"
    _tone(OUTPUT_DIR / song, amplitude=0.1)
    folder = OUTPUT_DIR / "Stems" / "stem-song"
    _tone(folder / "vocals.wav", amplitude=0.8)
    _tone(folder / "drums.wav", amplitude=0.2)
    solo = handle_command({
        "command": "stems",
        "filename": song,
        "stems": [
            {"name": "vocals", "gain": 100, "mute": False, "solo": True},
            {"name": "drums", "gain": 100, "mute": False, "solo": False},
        ],
    })
    assert solo["source"] == "stems"
    solo_peak = float(np.max(np.abs(engine.output.pull(200))))
    handle_command({"command": "gains", "stems": [
        {"name": "vocals", "gain": 100, "mute": True, "solo": False},
        {"name": "drums", "gain": 100, "mute": True, "solo": False},
    ]})
    muted = engine.output.pull(200)
    assert solo_peak > 0.2
    assert float(np.max(np.abs(muted))) == 0.0


def test_playback_route_reports_errors_without_a_device(server):
    sonora_playback.set_engine(PlaybackEngine(NullOutput()))
    status, payload = request(server, {"command": "play"})
    assert status == 400
    assert "Nothing is loaded" in payload["error"]
