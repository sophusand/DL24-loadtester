import threading
import time

import pytest

import dl24p_control.client as client_module
from dl24p_control.simulator import FakeDL24


@pytest.fixture
def gui(monkeypatch):
    import dl24_gui
    dev = FakeDL24()
    monkeypatch.setattr(client_module, "BleakClient", dev.bleak_client)
    http = dl24_gui.app.test_client()
    base = "http://127.0.0.1:8765"
    post = lambda name, **body: http.post(f"/api/{name}", json=body, base_url=base)
    status = lambda: http.get("/api/status", base_url=base).json
    yield dev, post, status, http
    dl24_gui.CTL.call(dl24_gui.CTL.disconnect())


def test_mppt_stop_turns_off(gui):
    dev, post, status, _ = gui
    assert post("connect", address="x").json["ok"]
    assert post("mppt").json["ok"]
    time.sleep(1.5)
    s = status()
    assert s["mode"] == "MPPT" and len(s["chart"]) > 0 and dev.on
    post("stop")
    assert not dev.on and status()["mode"] == "idle"
    post("disconnect")
    s = status()
    assert not s["connected"] and s["reading"] is None


def test_rapid_clicks_use_one_connection(gui):
    dev, post, status, _ = gui
    dev.connect_delay = 0.5
    import dl24_gui
    base = "http://127.0.0.1:8765"
    def click():
        dl24_gui.app.test_client().post("/api/connect", json={"address": "x"}, base_url=base)
    threads = [threading.Thread(target=click) for _ in range(3)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    post("monitor")
    post("mppt")
    assert dev.max_connections == 1


def test_errors_and_foreign_pages(gui):
    dev, post, status, http = gui
    assert post("on").status_code == 400
    assert post("connect", address="x").json["ok"]
    assert "is not a number" in post("mppt", step="abc").json["error"]
    assert not dev.on
    assert http.post("/api/on", data="x", base_url="http://127.0.0.1:8765").status_code == 415
    assert http.post("/api/on", json={}, base_url="http://evil.example").status_code == 403


def test_busy_port_is_skipped():
    import socket
    import dl24_gui
    first = dl24_gui.free_port()
    with socket.socket() as other:
        other.bind(("127.0.0.1", first))
        other.listen()
        assert dl24_gui.free_port() > first


def test_manual_control_keeps_monitor_running(gui):
    dev, post, status, _ = gui
    post("connect", address="x")
    post("monitor")
    assert post("current", amps="1,5").json["ok"] and post("on").json["ok"]
    assert dev.iset == 1.5 and dev.on and status()["mode"] == "Monitor"
    post("mppt")
    assert post("current", amps="1").json["ok"]
    assert status()["mode"] == "idle" and not dev.on  # MPPT must not regulate on


def test_status_sends_only_new_points(gui):
    _, post, status, http = gui
    post("connect", address="x")
    post("monitor")
    time.sleep(0.5)
    s = status()
    last = s["chart"][-1]["i"]
    url = f"/api/status?run={s['run']}&since={last}"
    new = http.get(url, base_url="http://127.0.0.1:8765").json["chart"]
    assert all(p["i"] > last for p in new)
    post("monitor")
    assert status()["run"] != s["run"]


def test_energy_and_peak():
    import dl24_gui
    ctl = dl24_gui.Controller()
    ctl._add(None, 0, 10, 2, 20, 30)
    ctl._add(None, 1800, 10, 4, 40, 30)
    assert ctl.energy_wh == pytest.approx(15) and ctl.charge_ah == pytest.approx(1.5)
    assert ctl.peak["w"] == 40


def test_export(gui, tmp_path, monkeypatch):
    _, post, _, _ = gui
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    post("connect", address="x")
    post("monitor")
    time.sleep(0.3)
    lines = open(post("export").json["path"], encoding="utf-8").read().splitlines()
    assert lines[0].startswith("t_s,voltage_v") and len(lines) > 2


def test_closing_window_turns_off(gui):
    import dl24_gui
    dev, post, _, _ = gui
    post("connect", address="x")
    post("mppt")
    time.sleep(0.5)
    assert dev.on
    assert dl24_gui.on_window_closing() is None
    assert not dev.on and not dl24_gui.CTL.connected


def test_closing_window_waits_if_load_may_be_on(gui):
    import dl24_gui
    dev, post, status, _ = gui
    post("connect", address="x")
    post("mppt")
    time.sleep(0.5)
    dev.lost = True
    assert dl24_gui.on_window_closing() is False
    assert "STILL BE ON" in status()["alarm"]
    assert dl24_gui.on_window_closing() is None  # the second attempt quits
    dl24_gui.CTL.alarm = ""
