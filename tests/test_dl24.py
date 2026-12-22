import asyncio
import os
import signal
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

import dl24_cli
import dl24p_control.client as client_module
from dl24p_control import CsvLog, DL24Client, DL24Error, MpptConfig, PerturbObserve, run_mppt
from dl24p_control.client import StreamParser, packet_crc, parse_report
from dl24p_control.simulator import FakeDL24

ROOT = Path(__file__).parent.parent
# Real packet recorded from a DL24 (from esphome-atorch-dl24)
REAL = bytes.fromhex("ff550102000020004e200013fa00000011000000000000000025000221 1a3c0000000009".replace(" ", ""))
FAST = dict(settle_s=0.0, seconds=1.5)


@pytest.fixture
def use(monkeypatch):
    def install(**kw):
        dev = FakeDL24(**kw)
        monkeypatch.setattr(client_module, "BleakClient", dev.bleak_client)
        return dev
    return install


def with_client(job):
    async def go():
        async with DL24Client("x") as c:
            return await job(c)
    return asyncio.run(go())


def test_real_frame():
    r = parse_report(REAL)
    assert (r.voltage, r.current, r.temperature) == (3.2, 20.0, 37)


def test_bad_checksum_is_rejected():
    bad = bytearray(REAL)
    bad[5] ^= 1
    p = StreamParser()
    p.feed(bytes(bad) + REAL)
    assert p.seq == 1 and p.bad_frames == 1 and p.latest.voltage == 3.2


@pytest.mark.parametrize("chunk", [1, 7, 20, 200])
def test_parser_any_chunking(chunk):
    stream = b"\x00\x11" + REAL + b"\x6f" + REAL + b"\xca\xcb\x00\x6f\xff\xce\xcf" + b"\xff\x55\x02\x01\x01\x00\x00\x40" + REAL
    p, replies = StreamParser(), []
    for i in range(0, len(stream), chunk):
        replies += p.feed(stream[i : i + chunk])
    assert p.seq == 3 and replies == [("ack", 0), ("value", 0x6FFF)]


def test_lost_bytes_resync():
    p = StreamParser()
    p.feed(REAL[:20])
    p.feed(REAL)
    p.feed(REAL)
    assert p.seq >= 1 and p.latest.voltage == 3.2


@pytest.mark.parametrize("px100", [True, False])
@pytest.mark.parametrize("before", [True, False])
@pytest.mark.parametrize("wanted", [True, False])
def test_output_is_not_a_toggle(use, px100, before, wanted):
    dev = use(px100=px100, on=before)
    asyncio.run(dl24_cli.output("x", wanted))
    assert dev.on is wanted


def test_set_current(use):
    dev = use()
    with_client(lambda c: c.set_current(1.29))
    assert dev.iset == 1.29


@pytest.mark.parametrize("step", [0.02, 0.05, 0.1])
def test_mppt_finds_maximum_and_turns_off(use, step):
    dev, out = use(), []
    with_client(lambda c: run_mppt(c, MpptConfig(step_a=step, max_current=6, settle_s=0, seconds=4), out.append))
    tail = [s.power for s in out[-20:]]
    assert sum(tail) / len(tail) > 0.95 * 82.84
    assert not dev.on


def test_mppt_buttons(use):
    dev, out = use(px100=False, period=0.01), []
    with_client(lambda c: run_mppt(c, MpptConfig(max_current=6, settle_s=0, seconds=9), out.append, buttons=True))
    assert max(s.power for s in out) > 0.95 * 82.84
    assert not dev.on


def test_mppt_resistive_source():
    """Generator-like source: 20 V behind 5 ohm peaks at 20 W at 2 A."""
    algo = PerturbObserve(MpptConfig(), 6.0)
    i = algo.setpoint
    for _ in range(200):
        i = algo.update(20 - 5 * i, i)
    assert abs(i - 2) < 0.25


def test_small_steps_inside_deadband_do_not_drift():
    algo = PerturbObserve(MpptConfig(step_a=0.01, deadband_w=0.5), 6.0)
    i, seen = algo.setpoint, []
    for _ in range(1500):
        i = algo.update(20 - 5 * i, i)
        seen.append(i * (20 - 5 * i))
    assert min(seen[500:]) > 18.5


def test_limits(use):
    dev, out = use(), []
    with_client(lambda c: run_mppt(c, MpptConfig(max_current=1.0, **FAST), out.append))
    assert max(s.current for s in out) <= 1.0
    dev, out = use(), []
    with_client(lambda c: run_mppt(c, MpptConfig(max_power=20, **FAST), out.append))
    assert max(s.power for s in out) < 22


@pytest.mark.parametrize("bad", [dict(step_a=0), dict(max_current=99), dict(max_power=float("nan")), dict(max_temp=200)])
def test_config_rejects(bad):
    with pytest.raises(ValueError):
        MpptConfig(**bad)


def test_over_temperature_turns_off(use):
    dev = use()
    dev.temp = 80
    with pytest.raises(DL24Error, match="Too hot"):
        with_client(lambda c: run_mppt(c, MpptConfig(**FAST), lambda s: None))
    assert not dev.on


def test_stale_data_is_an_error(use):
    dev = use()

    async def job(c):
        await c.next_reading()
        dev.silent = True
        await c.next_reading(timeout=0.2)
        await c.next_reading(timeout=0.2)
    with pytest.raises(DL24Error, match="No new reading"):
        with_client(job)


def test_lost_connection_warns(use):
    dev = use()

    def cut(sample):
        dev.lost = True
    with pytest.raises(DL24Error, match="STILL BE ON"):
        with_client(lambda c: run_mppt(c, MpptConfig(**FAST), cut))


def test_csv_never_overwrites(tmp_path):
    for _ in range(2):
        log = CsvLog(str(tmp_path / "a.csv"))
        log.write(1, 2, 3, 6, 30)
        log.close()
    assert sorted(p.name for p in tmp_path.iterdir()) == ["a-1.csv", "a.csv"]


def test_ctrl_c_turns_off_and_returns_to_menu():
    code = textwrap.dedent("""
        import builtins, sys
        sys.path.insert(0, '.')
        import dl24p_control.client as c, dl24_easy as e
        from dl24p_control.simulator import FakeDL24
        d = FakeDL24(); c.BleakClient = d.bleak_client
        a = iter(['7', '0', '', '', '', '', '9'])
        builtins.input = lambda p='': next(a)
        e.load_address = lambda: 'x'
        e.main(); print('MENU OK', 'on =', d.on)
    """)
    p = subprocess.Popen([sys.executable, "-u", "-c", code], cwd=ROOT, stdout=subprocess.PIPE, text=True,
                         env={**os.environ, "PYTHONIOENCODING": "utf-8"})
    seen = ""
    while "target" not in seen:
        line = p.stdout.readline()
        assert line, seen
        seen += line
    p.send_signal(signal.SIGINT)
    assert "MENU OK on = False" in p.communicate(timeout=15)[0]
