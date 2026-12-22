#!/usr/bin/env python3
"""Desktop app for the DL24P. Everything runs locally.

    python dl24_gui.py            open the app in its own window
    python dl24_gui.py --browser  open it in the web browser instead
    python dl24_gui.py --demo     use a simulated DL24P with a solar panel
"""

import argparse
import asyncio
import csv
import logging
import socket
import threading
import webbrowser
from collections import deque
from datetime import datetime
from pathlib import Path
from time import monotonic

from flask import Flask, jsonify, request
from werkzeug.serving import make_server

import dl24p_control.client as client_module
from dl24p_control import CsvLog, DL24Client, DL24Error, MpptConfig, run_mppt

HOST, FIRST_PORT = "127.0.0.1", 8724
app = Flask(__name__, static_folder="webui", static_url_path="/static")


class Controller:
    """Owns the single BLE connection. All BLE work happens in one asyncio thread."""

    def __init__(self):
        self.loop = asyncio.new_event_loop()
        threading.Thread(target=self.loop.run_forever, daemon=True).start()
        self.client: DL24Client | None = None
        self.job: asyncio.Task | None = None
        self.job_name = "idle"
        self.demo = False
        self.alarm = ""  # set when the load could not be confirmed off
        self.log_lines: deque[str] = deque(maxlen=200)
        self.lock = asyncio.Lock()
        self.run_id = 0
        self._reset_run()

    def _reset_run(self):
        self.run_id += 1
        self.points: deque[dict] = deque(maxlen=7200)
        self.energy_wh = self.charge_ah = 0.0
        self.peak: dict | None = None
        self.csv_path = ""

    def call(self, coro, timeout: float = 60):
        return asyncio.run_coroutine_threadsafe(coro, self.loop).result(timeout)

    def log(self, text: str):
        self.log_lines.append(f"[{datetime.now():%H:%M:%S}] {text}")

    @property
    def connected(self) -> bool:
        return self.client is not None and self.client.connected

    def require(self) -> DL24Client:
        if not self.connected:
            raise DL24Error("Not connected")
        return self.client

    async def scan(self):
        async with self.lock:
            return await DL24Client.scan(8)

    async def connect(self, address: str):
        if not address:
            raise DL24Error("Address is missing")
        async with self.lock:
            await self._disconnect()
            client = DL24Client(address)
            await client.connect()
            self.client = client
            direct = await client.probe_px100()
            self.log(f"Connected to {address}. Direct control (PX100): {'yes' if direct else 'no'}")

    async def _disconnect(self):
        await self._stop_job()
        client, self.client = self.client, None
        if client:
            await client.close()
            self.log("Disconnected")

    async def disconnect(self):
        async with self.lock:
            await self._disconnect()

    async def _stop_job(self):
        if self.job and not self.job.done():
            self.job.cancel()
        if self.job:
            await asyncio.gather(self.job, return_exceptions=True)
        self.job = None

    async def _stop_mppt(self):
        """MPPT must stop before manual control, or it would keep regulating. Monitor may continue."""
        if self.job_name == "MPPT":
            await self._stop_job()

    async def stop_job(self):
        async with self.lock:
            await self._stop_job()

    async def output(self, on: bool):
        async with self.lock:
            await self._stop_mppt()
            await self.require().set_output(on)
            self.alarm = ""  # the state is now verified
            self.log("The load is on" if on else "The load is off")

    async def set_current(self, amps: float):
        async with self.lock:
            await self._stop_mppt()
            await self.require().set_current(amps)
            self.log(f"Current set to {amps:.2f} A")

    async def start(self, name: str, cfg: MpptConfig | None, csv_path: str, buttons: bool):
        async with self.lock:
            await self._stop_job()
            client = self.require()
            log = CsvLog(csv_path) if csv_path else None
            self._reset_run()
            if log:
                self.csv_path = str(Path(log.path).resolve())
                self.log(f"Logging to {self.csv_path}")
            self.job_name = name
            work = self._mppt(client, cfg, log, buttons) if cfg else self._monitor(client, log)
            self.job = asyncio.create_task(self._run(name, work, log))
            await asyncio.sleep(0)  # let the job start, so its cleanup always runs

    async def _run(self, name: str, work, log):
        self.log(f"{name} started")
        try:
            await work
            self.log(f"{name} finished")
        except asyncio.CancelledError:
            self.log(f"{name} stopped")
        except Exception as exc:
            self.log(f"ERROR: {exc}")
            if name == "MPPT":
                self.alarm = str(exc)
        finally:
            self.job_name = "idle"
            if log:
                log.close()

    def _add(self, log, t, v, a, w, temp, setpoint=None):
        if self.points:
            last = self.points[-1]
            hours = (t - last["t"]) / 3600
            self.energy_wh += (w + last["w"]) / 2 * hours
            self.charge_ah += (a + last["a"]) / 2 * hours
        point = {"i": self.points[-1]["i"] + 1 if self.points else 0,
                 "t": t, "v": v, "a": a, "w": w, "temp": temp, "set": setpoint}
        self.points.append(point)
        if self.peak is None or w > self.peak["w"]:
            self.peak = point
        if log:
            log.write(t, v, a, w, temp, setpoint)

    async def export(self) -> str:
        """Save the readings on screen to Downloads. Works in the app window and the browser."""
        if not self.points:
            raise DL24Error("There are no readings to export")
        folder = Path.home() / "Downloads"
        path = (folder if folder.is_dir() else Path.home()) / f"dl24p-{datetime.now():%Y-%m-%d-%H%M%S}.csv"
        with path.open("x", newline="", encoding="utf-8") as file:
            out = csv.writer(file)
            out.writerow(["t_s", "voltage_v", "current_a", "power_w", "temp_c", "setpoint_a"])
            for p in self.points:
                out.writerow([*(f"{p[k]:.3f}" for k in "tvaw"), p["temp"], "" if p["set"] is None else p["set"]])
        self.log(f"Exported {len(self.points)} readings to {path}")
        return str(path)

    async def _monitor(self, client, log):
        start, seq = monotonic(), client.latest.seq if client.latest else 0
        while True:
            r = await client.next_reading(seq)
            seq = r.seq
            self._add(log, monotonic() - start, r.voltage, r.current, r.power, r.temperature)

    async def _mppt(self, client, cfg, log, buttons):
        self.alarm = ""
        await run_mppt(
            client, cfg,
            lambda s: self._add(log, s.t, s.voltage, s.current, s.power, s.temperature, s.setpoint),
            buttons,
        )
        self.log("The load is off")

    async def status(self, run: int = -1, since: int = -1):
        """Points after `since` in the given run, or all points if the run has changed."""
        r = self.client.latest if self.connected else None
        reading = None
        if r and r.age < 5:  # never show old numbers as if they were fresh
            reading = {"v": r.voltage, "a": r.current, "w": r.power, "temp": r.temperature,
                       "drawing": r.current > client_module.OFF_CURRENT_A}
        return {
            "connected": self.connected, "address": self.client.address if self.connected else "",
            "direct": self.client.px100 if self.connected else None,
            "mode": self.job_name, "reading": reading, "alarm": self.alarm, "demo": self.demo,
            "log": list(self.log_lines), "run": self.run_id, "csv": self.csv_path,
            "stats": {"wh": self.energy_wh, "ah": self.charge_ah, "peak": self.peak},
            "chart": [p for p in self.points if run != self.run_id or p["i"] > since],
        }


CTL = Controller()


@app.before_request
def only_local_page():
    """Reject other websites trying to control the load through the browser."""
    if request.host.rsplit(":", 1)[0] not in (HOST, "localhost"):
        return jsonify(ok=False, error="Unknown host"), 403
    if request.method == "POST" and not request.is_json:
        return jsonify(ok=False, error="JSON required"), 415


@app.errorhandler(Exception)
def failed(exc):
    code = getattr(exc, "code", None)
    if isinstance(code, int) and code < 500:
        return jsonify(ok=False, error=str(exc)), code
    CTL.log(f"ERROR: {exc or type(exc).__name__}")
    return jsonify(ok=False, error=str(exc) or type(exc).__name__), 400


def number(data: dict, key: str, default: float | None) -> float | None:
    value = data.get(key)
    try:
        return default if value in (None, "") else float(str(value).replace(",", "."))
    except ValueError:
        raise DL24Error(f"'{value}' is not a number ({key})") from None


@app.get("/api/status")
def api_status():
    run, since = (request.args.get(k, -1, type=int) for k in ("run", "since"))
    return jsonify(CTL.call(CTL.status(run, since)))


@app.post("/api/<action>")
def api_action(action: str):
    data = request.get_json()
    csv_path = str(data.get("csv") or "").strip()
    if action == "scan":
        return jsonify(ok=True, devices=CTL.call(CTL.scan()))
    if action == "connect":
        CTL.call(CTL.connect(str(data.get("address") or "").strip()))
    elif action == "disconnect":
        CTL.call(CTL.disconnect())
    elif action in ("on", "off"):
        CTL.call(CTL.output(action == "on"))
    elif action == "current":
        amps = number(data, "amps", None)
        if amps is None:
            raise DL24Error("Enter a current")
        CTL.call(CTL.set_current(amps))
    elif action == "monitor":
        CTL.call(CTL.start("Monitor", None, csv_path, False))
    elif action == "mppt":
        d = MpptConfig()
        cfg = MpptConfig(
            step_a=number(data, "step", d.step_a), start_a=number(data, "start", d.start_a),
            max_current=number(data, "max_current", d.max_current),
            max_power=number(data, "max_power", d.max_power), max_temp=number(data, "max_temp", d.max_temp),
            min_voltage=number(data, "min_voltage", d.min_voltage),
            deadband_w=number(data, "deadband", d.deadband_w), seconds=number(data, "seconds", d.seconds),
        )
        CTL.call(CTL.start("MPPT", cfg, csv_path, bool(data.get("buttons"))))
    elif action == "export":
        return jsonify(ok=True, path=CTL.call(CTL.export()))
    elif action == "stop":
        CTL.call(CTL.stop_job())
    else:
        return jsonify(ok=False, error="Unknown action"), 404
    return jsonify(ok=True)


@app.get("/")
def index():
    return app.send_static_file("index.html")


def free_port() -> int:
    """First free port, so the app does not collide with another local program."""
    for port in range(FIRST_PORT, FIRST_PORT + 50):
        with socket.socket() as probe:
            probe.settimeout(0.3)
            if probe.connect_ex((HOST, port)) == 0:
                continue  # something already answers here
        with socket.socket() as probe:
            try:
                probe.bind((HOST, port))
                return port
            except OSError:
                continue
    raise SystemExit("Found no free port")


def use_demo():
    """Replace Bluetooth with a simulated DL24P."""
    from dl24p_control.simulator import FakeDL24

    async def scan(timeout: float = 8.0):
        await asyncio.sleep(1)
        return [("DEMO-0001", "DL24P simulator")]

    client_module.BleakClient = FakeDL24(period=1.0).bleak_client
    DL24Client.scan = staticmethod(scan)
    CTL.demo = True


def on_window_closing():
    """Stop MPPT, which switches the load off, before the window goes away.

    This must happen here: Cmd+Q on macOS ends the process without returning
    from webview.start(). Returning False keeps the window open, so a warning
    that the load may still be on is not lost. Closing again then quits.
    """
    before = CTL.alarm
    try:
        CTL.call(CTL.disconnect(), 30)
    except Exception as exc:
        CTL.alarm = CTL.alarm or f"Could not disconnect cleanly. Check the load! ({exc or type(exc).__name__})"
    return False if CTL.alarm and CTL.alarm != before else None


def open_window(url: str) -> bool:
    """Show the app in its own window. False if pywebview cannot be used here."""
    try:
        import webview
        window = webview.create_window("DL24P", url, width=1280, height=860, min_size=(760, 560))
        window.events.closing += on_window_closing
        # private_mode=False keeps the saved address and settings between launches.
        webview.start(private_mode=False)
        return True
    except Exception as exc:
        print(f"No app window ({exc}). Using the browser instead.")
        return False


def main():
    parser = argparse.ArgumentParser(description="DL24P desktop app")
    parser.add_argument("--browser", action="store_true", help="open in the web browser instead of a window")
    parser.add_argument("--demo", action="store_true", help="use a simulated DL24P, no hardware needed")
    args = parser.parse_args()
    if args.demo:
        use_demo()

    logging.getLogger("werkzeug").setLevel(logging.ERROR)
    port = free_port()
    url = f"http://{HOST}:{port}"
    server = make_server(HOST, port, app, threaded=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    print(f"DL24P app: {url}  (Ctrl+C stops)", flush=True)
    try:
        if args.browser or not open_window(url):
            webbrowser.open(url)
            while thread.is_alive():
                thread.join(1)
    except KeyboardInterrupt:
        print("\nStopped")
    finally:
        # Stops MPPT, which switches the load off, before the connection closes.
        CTL.call(CTL.disconnect(), 30)
        if CTL.alarm:
            print(f"WARNING: {CTL.alarm}")


if __name__ == "__main__":
    main()
