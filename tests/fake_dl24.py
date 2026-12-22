"""Simuleret DL24P med et solpanel (Voc 21 V, Isc 5 A, ca. 83 W)."""

import asyncio
import math

from dl24p_control.client import packet_crc


class FakeDL24:
    def __init__(self, px100=True, on=False, period=0.03, connect_delay=0.0, chunk=20):
        self.px100, self.on, self.period = px100, on, period
        self.connect_delay, self.chunk = connect_delay, chunk
        self.iset, self.button_step, self.temp = 0.5, 0.1, 30
        self.voc, self.isc = 21.0, 5.0
        self.connections = self.max_connections = 0
        self.lost = self.silent = False
        self.sent = []

    def output(self):
        i = min(self.iset, self.isc) if self.on else 0.0
        if i >= self.isc:
            return 0.0, self.isc
        return max(self.voc + 1.2 * math.log(1 - i / self.isc), 0), i

    @property
    def power(self):
        v, i = self.output()
        return v * i

    def report(self):
        v, i = self.output()
        f = bytearray(36)
        f[:4] = b"\xff\x55\x01\x02"
        f[4:7] = round(v * 10).to_bytes(3, "big")
        f[7:10] = round(i * 1000).to_bytes(3, "big")
        f[24:26] = self.temp.to_bytes(2, "big")
        f[35] = packet_crc(f[2:35])
        return bytes(f)

    def handle(self, p):
        self.sent.append(bytes(p))
        if p[:2] == b"\xff\x55":
            if p[4] == 0x32:
                self.on = not self.on
            elif p[4] in (0x33, 0x34):
                self.iset = round(max(0, self.iset + (self.button_step if p[4] == 0x33 else -self.button_step)), 2)
            return b"\xff\x55\x02\x01\x01\x00\x00\x40"
        if not self.px100:
            return b""
        cmd, d1, d2 = p[2:5]
        if cmd == 1:
            self.on = bool(d1)
        elif cmd == 2:
            self.iset = d1 + d2 / 100
        if cmd < 0x10:
            return b"\x6f"
        v, i = self.output()
        value = {0x10: int(self.on), 0x11: round(v * 1000), 0x12: round(i * 1000),
                 0x16: self.temp, 0x17: round(self.iset * 100), 0x18: 0}[cmd]
        return b"\xca\xcb" + value.to_bytes(3, "big") + b"\xce\xcf"

    def bleak_client(self, address):
        return _FakeBleak(self)


class _FakeBleak:
    def __init__(self, dev):
        self.dev, self.up, self.cb, self.task = dev, False, None, None

    @property
    def is_connected(self):
        return self.up and not self.dev.lost

    async def connect(self):
        await asyncio.sleep(self.dev.connect_delay)
        self.up = True
        self.dev.connections += 1
        self.dev.max_connections = max(self.dev.max_connections, self.dev.connections)

    async def start_notify(self, uuid, cb):
        self.cb = cb
        self.task = asyncio.create_task(self._reports())

    async def _reports(self):
        while True:
            if not self.dev.lost and not self.dev.silent:
                self._notify(self.dev.report())
            await asyncio.sleep(self.dev.period)

    def _notify(self, data):
        for i in range(0, len(data), self.dev.chunk):
            self.cb(None, bytearray(data[i : i + self.dev.chunk]))

    async def stop_notify(self, uuid):
        self.task.cancel()

    async def disconnect(self):
        if self.up:
            self.up = False
            self.dev.connections -= 1

    async def write_gatt_char(self, uuid, packet, response):
        if self.dev.lost:
            raise OSError("disconnected")
        if reply := self.dev.handle(packet):
            asyncio.get_running_loop().call_soon(self._notify, reply)
