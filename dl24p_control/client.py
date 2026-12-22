"""BLE client for the Atorch DL24P.

The device speaks two protocols over the same connection:

* Atorch: a 36-byte status report about once a second, plus "press a button".
* PX100:  set the current, switch on/off and read mV/mA directly.
"""

import asyncio
from dataclasses import dataclass, field
from time import monotonic
from typing import Optional

from bleak import BleakClient, BleakScanner

REPORT_UUID = "0000FFE1-0000-1000-8000-00805F9B34FB"
COMMAND_UUID = "0000FFE2-0000-1000-8000-00805F9B34FB"

# Below this current the load counts as off when PX100 cannot be queried.
OFF_CURRENT_A = 0.02


class DL24Error(RuntimeError):
    """Common error type for the DL24P."""


class NoReply(DL24Error):
    """The device did not answer a PX100 command."""


def packet_crc(payload_without_header_and_crc: bytes) -> int:
    return (sum(payload_without_header_and_crc) & 0xFF) ^ 0x44


@dataclass(frozen=True)
class DL24Reading:
    device_type: int
    voltage: float
    current: float
    power: float
    temperature: int
    seq: int = 0  # increments with every new report
    timestamp: float = field(default_factory=monotonic)

    @property
    def age(self) -> float:
        return monotonic() - self.timestamp


class DL24Commands:
    # From Atorch's own E-test app. The DL24P ignores 0x11 and 0x12.
    PLUS = 0x33
    MINUS = 0x34
    SETUP = 0x31
    ENTER = 0x32


class PX100:
    SET_OUTPUT = 0x01
    SET_CURRENT = 0x02
    SET_CUTOFF = 0x03
    GET_OUTPUT = 0x10
    GET_MV = 0x11
    GET_MA = 0x12
    GET_TEMP = 0x16
    GET_SET_CURRENT = 0x17
    GET_SET_CUTOFF = 0x18


def parse_report(frame: bytes, seq: int = 0) -> Optional[DL24Reading]:
    """Decode a report. Returns None if the format or checksum is wrong."""
    if len(frame) != 36 or frame[:3] != b"\xff\x55\x01":
        return None
    if packet_crc(frame[2:-1]) != frame[-1]:
        return None

    raw_v = int.from_bytes(frame[4:7], "big")
    raw_a = int.from_bytes(frame[7:10], "big")
    device_type = frame[3]
    if device_type in (0x01, 0x02):
        voltage, current = raw_v / 10, raw_a / 1000
        temperature = int.from_bytes(frame[24:26], "big")
    elif device_type == 0x03:
        voltage, current = raw_v / 100, raw_a / 100
        temperature = int.from_bytes(frame[21:23], "big")
    else:
        return None
    return DL24Reading(device_type, voltage, current, voltage * current, temperature, seq)


class StreamParser:
    """Splits the byte stream into reports and PX100 replies.

    BLE can split packets anywhere, so this searches for headers instead of
    relying on a notification starting with a new packet.
    """

    def __init__(self):
        self.buffer = bytearray()
        self.latest: Optional[DL24Reading] = None
        self.seq = 0
        self.bad_frames = 0

    def feed(self, payload: bytes) -> list[tuple[str, int]]:
        """Returns PX100 replies as ("ack", 0) or ("value", number)."""
        self.buffer.extend(payload)
        replies: list[tuple[str, int]] = []
        buf = self.buffer
        while buf:
            if buf[0] == 0x6F:
                replies.append(("ack", 0))
                del buf[0]
            elif buf[0] == 0xFF:
                if len(buf) < 3:
                    break
                size = {0x01: 36, 0x02: 8}.get(buf[2]) if buf[1] == 0x55 else None
                if size is None:
                    del buf[0]
                    continue
                if len(buf) < size:
                    break
                frame = bytes(buf[:size])
                if packet_crc(frame[2:-1]) != frame[-1]:
                    self.bad_frames += 1
                    # Bytes were lost: skip to the next header so the contents of
                    # the broken packet are not read as a reply.
                    nxt = buf.find(b"\xff\x55", 2)
                    del buf[: nxt if nxt > 0 else size]
                    continue
                if size == 36:
                    reading = parse_report(frame, self.seq + 1)
                    if reading is not None:
                        self.seq += 1
                        self.latest = reading
                del buf[:size]
            elif buf[0] == 0xCA:
                if len(buf) < 7:
                    break
                if buf[1] == 0xCB and buf[5] == 0xCE and buf[6] == 0xCF:
                    replies.append(("value", int.from_bytes(buf[2:5], "big")))
                    del buf[:7]
                else:
                    del buf[0]
            else:
                del buf[0]
        return replies


class DL24Client:
    def __init__(self, address: str, default_device_type: int = 0x02):
        self.address = address
        self.default_device_type = default_device_type
        self.px100: Optional[bool] = None  # None = not checked yet
        self._client: Optional[BleakClient] = None
        self._parser = StreamParser()
        self._replies: asyncio.Queue = asyncio.Queue()
        self._lock = asyncio.Lock()

    # --- connection ----------------------------------------------------

    @staticmethod
    async def scan(timeout: float = 8.0) -> list[tuple[str, str]]:
        devices = await BleakScanner.discover(timeout=timeout)
        return [
            (d.address, d.name)
            for d in devices
            if d.name and any(k in d.name.upper() for k in ("BLE", "ATORCH", "DL24"))
        ]

    async def connect(self):
        client = BleakClient(self.address)
        await client.connect()
        try:
            await client.start_notify(REPORT_UUID, self._on_notify)
        except BaseException:
            await client.disconnect()
            raise
        self._client = client

    async def close(self):
        client, self._client = self._client, None
        if client is None:
            return
        try:
            await client.stop_notify(REPORT_UUID)
        except Exception:
            pass
        await client.disconnect()

    async def __aenter__(self):
        await self.connect()
        return self

    async def __aexit__(self, exc_type, exc, tb):
        await self.close()

    @property
    def connected(self) -> bool:
        return self._client is not None and self._client.is_connected

    def _on_notify(self, _, payload: bytearray):
        for reply in self._parser.feed(bytes(payload)):
            self._replies.put_nowait(reply)

    # --- reading -------------------------------------------------------

    @property
    def latest(self) -> Optional[DL24Reading]:
        return self._parser.latest

    @property
    def bad_frames(self) -> int:
        return self._parser.bad_frames

    async def next_reading(self, after_seq: Optional[int] = None, timeout: float = 5.0) -> DL24Reading:
        """Wait for a new report. Old readings are never reused."""
        seq = self._parser.seq if after_seq is None else after_seq
        deadline = monotonic() + timeout
        while self._parser.seq <= seq:
            if not self.connected:
                raise DL24Error("Lost the Bluetooth connection")
            if monotonic() > deadline:
                hint = f" ({self.bad_frames} corrupt packets)" if self.bad_frames else ""
                raise DL24Error(f"No new reading for {timeout:.0f} s{hint}")
            await asyncio.sleep(0.02)
        return self._parser.latest

    # --- raw commands --------------------------------------------------

    async def _write(self, packet: bytes):
        if not self.connected:
            raise DL24Error("Not connected to the DL24P")
        await self._client.write_gatt_char(COMMAND_UUID, packet, response=False)

    def _build_packet(self, command: int, value: int = 0, device_type: Optional[int] = None) -> bytes:
        dt = self.default_device_type if device_type is None else device_type
        body = bytes([0x11, dt & 0xFF, command & 0xFF]) + (value & 0xFFFFFFFF).to_bytes(4, "big")
        return b"\xff\x55" + body + bytes([packet_crc(body)])

    async def press(self, command: int):
        """Press one of the buttons on the device."""
        async with self._lock:
            await self._write(self._build_packet(command))
            await asyncio.sleep(0.1)

    async def _px100(self, cmd: int, d1: int = 0, d2: int = 0, timeout: float = 1.5) -> int:
        kind = "ack" if cmd < 0x10 else "value"
        async with self._lock:
            while not self._replies.empty():
                self._replies.get_nowait()
            await self._write(bytes([0xB1, 0xB2, cmd, d1, d2, 0xB6]))
            deadline = monotonic() + timeout
            while (left := deadline - monotonic()) > 0:
                try:
                    got, value = await asyncio.wait_for(self._replies.get(), left)
                except asyncio.TimeoutError:
                    break
                if got == kind:
                    return value
        raise NoReply(f"No reply to PX100 command 0x{cmd:02x}")

    async def query(self, cmd: int, tries: int = 3) -> int:
        for attempt in range(tries):
            try:
                return await self._px100(cmd)
            except NoReply:
                if attempt == tries - 1:
                    raise

    async def probe_px100(self) -> bool:
        """Check (read-only) whether the device answers PX100 over BLE."""
        if self.px100 is None:
            try:
                await self.query(PX100.GET_OUTPUT)
                self.px100 = True
            except NoReply:
                self.px100 = False
        return self.px100

    async def _set_verified(self, set_cmd: int, get_cmd: int, d1: int, d2: int, expected: int, what: str):
        actual = None
        for _ in range(3):
            try:
                await self._px100(set_cmd, d1, d2)
            except NoReply:
                pass  # the read-back below decides whether it worked
            try:
                actual = await self._px100(get_cmd)
            except NoReply:
                continue
            if actual == expected:
                return
        raise DL24Error(f"Could not set {what} (wanted {expected}, read back {actual})")

    # --- control -------------------------------------------------------

    async def set_current(self, amps: float):
        """Set the CC current directly in steps of 0.01 A. Requires PX100."""
        raw = round(amps * 100)
        if not 0 <= raw <= 2500:
            raise ValueError("Current must be between 0 and 25 A")
        if not await self.probe_px100():
            raise DL24Error("The device does not answer PX100, so the current cannot be set directly")
        await self._set_verified(
            PX100.SET_CURRENT, PX100.GET_SET_CURRENT, raw // 100, raw % 100, raw, "current (10 mA units)"
        )

    async def set_output(self, on: bool):
        """Switch on or off, and verify that it happened."""
        if await self.probe_px100():
            await self._set_verified(
                PX100.SET_OUTPUT, PX100.GET_OUTPUT, int(on), 0, int(on), "output"
            )
            return

        # Without PX100 there is only a toggle button, so the state is inferred from the current.
        reading = await self.next_reading()
        for _ in range(3):
            if (reading.current > OFF_CURRENT_A) == on:
                return
            await self.press(DL24Commands.ENTER)
            # The first report may have been measured before the press took effect.
            reading = await self.next_reading()
            reading = await self.next_reading()
            if on and reading.current <= OFF_CURRENT_A:
                break  # more presses could switch it off again
        if (reading.current > OFF_CURRENT_A) != on:
            raise DL24Error(f"Could not confirm that the load is {'on' if on else 'off'}")

    async def measure(self) -> tuple[float, float]:
        """Volts and amps. PX100 gives mV resolution, the report only 0.1 V."""
        if await self.probe_px100():
            return await self.query(PX100.GET_MV) / 1000, await self.query(PX100.GET_MA) / 1000
        reading = await self.next_reading()
        return reading.voltage, reading.current
