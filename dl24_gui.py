#!/usr/bin/env python3
"""Web-GUI til DL24P. Kører kun lokalt. Adressen vises i terminalen."""

import asyncio
import socket
import threading
import webbrowser
from collections import deque
from datetime import datetime
from pathlib import Path
from time import monotonic

from flask import Flask, jsonify, request

from dl24p_control import CsvLog, DL24Client, DL24Error, MpptConfig, run_mppt

HOST, FIRST_PORT = "127.0.0.1", 8724
app = Flask(__name__)


class Controller:
    """Ejer den ene BLE-forbindelse. Alt BLE-arbejde sker i én asyncio-tråd."""

    def __init__(self):
        self.loop = asyncio.new_event_loop()
        threading.Thread(target=self.loop.run_forever, daemon=True).start()
        self.client: DL24Client | None = None
        self.job: asyncio.Task | None = None
        self.job_name = "idle"
        self.log_lines: deque[str] = deque(maxlen=200)
        self.points: deque[dict] = deque(maxlen=600)
        self.lock = asyncio.Lock()

    def call(self, coro, timeout: float = 60):
        return asyncio.run_coroutine_threadsafe(coro, self.loop).result(timeout)

    def log(self, text: str):
        self.log_lines.append(f"[{datetime.now():%H:%M:%S}] {text}")

    @property
    def connected(self) -> bool:
        return self.client is not None and self.client.connected

    def require(self) -> DL24Client:
        if not self.connected:
            raise DL24Error("Ikke forbundet")
        return self.client

    async def scan(self):
        async with self.lock:
            return await DL24Client.scan(8)

    async def connect(self, address: str):
        if not address:
            raise DL24Error("Adresse mangler")
        async with self.lock:
            await self._disconnect()
            client = DL24Client(address)
            await client.connect()
            self.client = client
            direct = await client.probe_px100()
            self.log(f"Forbundet til {address}. Direkte styring (PX100): {'ja' if direct else 'nej'}")

    async def _disconnect(self):
        await self._stop_job()
        client, self.client = self.client, None
        if client:
            await client.close()
            self.log("Forbindelsen er lukket")

    async def disconnect(self):
        async with self.lock:
            await self._disconnect()

    async def _stop_job(self):
        if self.job and not self.job.done():
            self.job.cancel()
        if self.job:
            await asyncio.gather(self.job, return_exceptions=True)
        self.job = None

    async def stop_job(self):
        async with self.lock:
            await self._stop_job()

    async def output(self, on: bool):
        # Stop MPPT først, ellers ville den regulere videre.
        async with self.lock:
            await self._stop_job()
            await self.require().set_output(on)
            self.log("Loaden er tændt" if on else "Loaden er slukket")

    async def set_current(self, amps: float):
        async with self.lock:
            await self._stop_job()
            await self.require().set_current(amps)
            self.log(f"Strøm sat til {amps:.2f} A")

    async def start(self, name: str, cfg: MpptConfig | None, csv_path: str, buttons: bool):
        async with self.lock:
            await self._stop_job()
            client = self.require()
            log = CsvLog(csv_path) if csv_path else None
            if log:
                self.log(f"Logger til {Path(log.path).resolve()}")
            self.points.clear()
            self.job_name = name
            work = self._mppt(client, cfg, log, buttons) if cfg else self._monitor(client, log)
            self.job = asyncio.create_task(self._run(name, work, log))
            await asyncio.sleep(0)  # lad opgaven starte, så oprydningen altid kører

    async def _run(self, name: str, work, log):
        self.log(f"{name} startet")
        try:
            await work
            self.log(f"{name} færdig")
        except asyncio.CancelledError:
            self.log(f"{name} stoppet")
        except Exception as exc:
            self.log(f"FEJL: {exc}")
        finally:
            self.job_name = "idle"
            if log:
                log.close()

    def _add(self, log, t, v, a, w, temp, setpoint=None):
        self.points.append({"t": t, "v": v, "a": a, "w": w})
        if log:
            log.write(t, v, a, w, temp, setpoint)

    async def _monitor(self, client, log):
        start, seq = monotonic(), client.latest.seq if client.latest else 0
        while True:
            r = await client.next_reading(seq)
            seq = r.seq
            self._add(log, monotonic() - start, r.voltage, r.current, r.power, r.temperature)

    async def _mppt(self, client, cfg, log, buttons):
        await run_mppt(
            client, cfg,
            lambda s: self._add(log, s.t, s.voltage, s.current, s.power, s.temperature, s.setpoint),
            buttons,
        )
        self.log("Loaden er slukket")

    async def status(self):
        r = self.client.latest if self.connected else None
        reading = None
        if r and r.age < 5:  # vis aldrig gamle tal som om de er friske
            reading = {"v": r.voltage, "a": r.current, "w": r.power, "temp": r.temperature}
        return {
            "connected": self.connected, "mode": self.job_name, "reading": reading,
            "log": list(self.log_lines), "chart": list(self.points),
        }


CTL = Controller()


@app.before_request
def only_local_page():
    """Afvis andre hjemmesider, der prøver at styre loaden gennem browseren."""
    if request.host.rsplit(":", 1)[0] not in (HOST, "localhost"):
        return jsonify(ok=False, error="Ukendt host"), 403
    if request.method == "POST" and not request.is_json:
        return jsonify(ok=False, error="Kræver JSON"), 415


@app.errorhandler(Exception)
def failed(exc):
    code = getattr(exc, "code", None)
    if isinstance(code, int) and code < 500:
        return jsonify(ok=False, error=str(exc)), code
    CTL.log(f"FEJL: {exc or type(exc).__name__}")
    return jsonify(ok=False, error=str(exc) or type(exc).__name__), 400


def number(data: dict, key: str, default: float) -> float:
    value = data.get(key)
    try:
        return default if value in (None, "") else float(str(value).replace(",", "."))
    except ValueError:
        raise DL24Error(f"'{value}' er ikke et tal ({key})") from None


@app.get("/api/status")
def api_status():
    return jsonify(CTL.call(CTL.status()))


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
        CTL.call(CTL.set_current(number(data, "amps", 0)))
    elif action == "monitor":
        CTL.call(CTL.start("Monitor", None, csv_path, False))
    elif action == "mppt":
        d = MpptConfig()
        cfg = MpptConfig(
            step_a=number(data, "step", d.step_a), start_a=number(data, "start", d.start_a),
            max_current=number(data, "max_current", d.max_current),
            max_power=number(data, "max_power", d.max_power), max_temp=number(data, "max_temp", d.max_temp),
            deadband_w=number(data, "deadband", d.deadband_w),
        )
        CTL.call(CTL.start("MPPT", cfg, csv_path, bool(data.get("buttons"))))
    elif action == "stop":
        CTL.call(CTL.stop_job())
    else:
        return jsonify(ok=False, error="Ukendt handling"), 404
    return jsonify(ok=True)


@app.get("/")
def index():
    return PAGE


PAGE = """<!doctype html>
<html lang="da"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<title>DL24P v2</title>
<style>
body{font:16px system-ui,sans-serif;margin:20px auto;max-width:960px;padding:0 16px;color:#1c2430}
.card{border:1px solid #ccd3dc;border-radius:8px;padding:14px;margin:12px 0}
.row{display:flex;gap:10px;align-items:end;flex-wrap:wrap;margin:8px 0}
label{display:flex;flex-direction:column;font-size:13px;gap:3px}
label.check{flex-direction:row;align-items:center}
input,select,button{font:inherit;padding:7px 9px}input[size="6"]{width:80px}
.off{background:#b3261e;color:#fff;border:0;border-radius:6px;font-weight:600}
.big{font-size:28px;font-variant-numeric:tabular-nums;display:flex;gap:28px;flex-wrap:wrap}
canvas{width:100%;height:260px}#error{color:#b3261e;min-height:1.3em}
#log{height:170px;overflow:auto;background:#161b22;color:#dde3ea;padding:10px;border-radius:6px;white-space:pre-wrap;font:13px ui-monospace,monospace}
</style></head><body>
<h1>DL24P</h1>
<div class="card">
 <div class="row"><button data-act="scan">Scan</button><select id="devices" hidden></select>
  <label>Adresse<input id="address" size="38"></label>
  <button data-act="connect">Forbind</button><button data-act="disconnect">Afbryd</button>
  <strong id="conn">Ikke forbundet</strong></div>
 <div id="error" role="alert"></div>
</div>
<div class="card">
 <div class="big"><span id="v">- V</span><span id="a">- A</span><span id="w">- W</span><span id="temp">- °C</span></div>
 <div class="row"><button data-act="on">Tænd</button><button class="off" data-act="off">SLUK</button>
  <label>Strøm A<input id="amps" size="6" value="0.5"></label><button data-act="current">Sæt strøm</button></div>
</div>
<div class="card">
 <div class="row"><label>Skridt A<input id="step" size="6" value="0.05"></label>
  <label>Max A<input id="max_current" size="6" value="5"></label>
  <label>Max W<input id="max_power" size="6" value="140"></label>
  <label>Max °C<input id="max_temp" size="6" value="75"></label>
  <label>Deadband W<input id="deadband" size="6" value="0.05"></label>
  <label>CSV-fil<input id="csv" size="16" placeholder="fx test.csv"></label>
  <label class="check"><input type="checkbox" id="buttons">Knapstyring</label></div>
 <div class="row"><button data-act="monitor">Start monitor</button><button data-act="mppt">Start MPPT</button>
  <button data-act="stop">Stop</button><strong id="mode">idle</strong></div>
 <small>MPPT slukker loaden, når den stopper. Monitor rører den ikke.</small>
 <canvas id="chart"></canvas>
</div>
<div class="card"><div id="log"></div></div>
<script>
const $=id=>document.getElementById(id);
const fields=['address','amps','step','max_current','max_power','max_temp','deadband','csv'];
async function act(name){
  $('error').textContent=name==='scan'?'Scanner i 8 sekunder...':'';
  const body={buttons:$('buttons').checked};
  for(const f of fields)body[f]=$(f).value.trim();
  try{
    const r=await fetch('/api/'+name,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
    const j=await r.json();
    $('error').textContent=j.ok?'':j.error;
    if(j.devices){
      $('devices').replaceChildren(...j.devices.map(([a,n])=>new Option(n+' ('+a+')',a)));
      $('devices').hidden=!j.devices.length;
      if(j.devices.length)$('address').value=j.devices[0][0];
      else $('error').textContent='Ingen enheder fundet';
    }
  }catch(e){$('error').textContent='Ingen kontakt til programmet';}
}
document.querySelectorAll('[data-act]').forEach(b=>b.onclick=()=>act(b.dataset.act));
$('devices').onchange=e=>$('address').value=e.target.value;
function draw(pts){
  const c=$('chart'),k=devicePixelRatio||1,W=c.clientWidth,H=c.clientHeight;
  c.width=W*k;c.height=H*k;const g=c.getContext('2d');g.scale(k,k);g.font='13px system-ui';
  if(pts.length<2){g.fillStyle='#5b6675';g.fillText('Start monitor eller MPPT for at se en graf',10,24);return;}
  const t0=pts[0].t,t1=pts.at(-1).t,series=[['v','V','#1565c0'],['a','A','#c75300'],['w','W','#2e7d32']];
  g.strokeStyle='#dde2e8';for(let i=0;i<5;i++){const y=30+i*(H-55)/4;g.beginPath();g.moveTo(0,y);g.lineTo(W,y);g.stroke();}
  series.forEach(([key,unit,col],i)=>{
    const max=Math.max(...pts.map(p=>p[key]),0.001)*1.05;
    g.strokeStyle=g.fillStyle=col;g.lineWidth=2;g.beginPath();
    pts.forEach((p,n)=>{const x=(p.t-t0)/(t1-t0||1)*W,y=H-25-p[key]/max*(H-55);n?g.lineTo(x,y):g.moveTo(x,y);});
    g.stroke();g.fillText(unit+' (top '+max.toFixed(2)+')',8+i*130,16);});
  g.fillStyle='#5b6675';g.fillText(t0.toFixed(0)+' s',2,H-6);const e=t1.toFixed(0)+' s';g.fillText(e,W-g.measureText(e).width-2,H-6);
}
async function refresh(){
  try{
    const s=await(await fetch('/api/status')).json(),r=s.reading;
    $('conn').textContent=s.connected?'Forbundet':'Ikke forbundet';$('conn').style.color=s.connected?'#2e7d32':'#5b6675';
    $('mode').textContent=s.mode;
    $('v').textContent=(r?r.v.toFixed(1):'-')+' V';$('a').textContent=(r?r.a.toFixed(3):'-')+' A';
    $('w').textContent=(r?r.w.toFixed(2):'-')+' W';$('temp').textContent=(r?r.temp:'-')+' °C';
    draw(s.chart);
    const text=s.log.join('\\n');if($('log').textContent!==text){$('log').textContent=text;$('log').scrollTop=1e9;}
  }catch(e){$('conn').textContent='Programmet kører ikke';$('conn').style.color='#b3261e';}
  setTimeout(refresh,500);
}
refresh();
</script></body></html>
"""


def free_port() -> int:
    """Første ledige port, så GUI'en ikke rammer et andet lokalt program."""
    for port in range(FIRST_PORT, FIRST_PORT + 50):
        with socket.socket() as probe:
            probe.settimeout(0.3)
            if probe.connect_ex((HOST, port)) == 0:
                continue  # nogen svarer allerede her
        with socket.socket() as probe:
            try:
                probe.bind((HOST, port))
                return port
            except OSError:
                continue
    raise SystemExit("Fandt ingen ledig port")


def main():
    port = free_port()
    url = f"http://{HOST}:{port}"
    print(f"DL24P GUI: {url}  (Ctrl+C stopper)")
    threading.Timer(0.8, webbrowser.open, [url]).start()
    try:
        app.run(host=HOST, port=port, debug=False, threaded=True)
    finally:
        # Stopper MPPT, som slukker loaden, før forbindelsen lukkes.
        CTL.call(CTL.disconnect(), 30)


if __name__ == "__main__":
    main()
