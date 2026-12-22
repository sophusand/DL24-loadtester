"""BLE-klient til Atorch DL24P.

Enheden taler to protokoller på samme forbindelse:

* Atorch: en 36-byte statusrapport ca. hvert sekund, plus "tryk på knap".
* PX100:  sæt strøm, tænd/sluk og aflæs mV/mA direkte.
"""

import asyncio
from dataclasses import dataclass, field
from time import monotonic
from typing import Optional

from bleak import BleakClient, BleakScanner

REPORT_UUID = "0000FFE1-0000-1000-8000-00805F9B34FB"
COMMAND_UUID = "0000FFE2-0000-1000-8000-00805F9B34FB"

# Under denne strøm regner vi loaden som slukket, når PX100 ikke kan spørges.
OFF_CURRENT_A = 0.02


class DL24Error(RuntimeError):
    """Fælles fejltype for DL24P."""


class NoReply(DL24Error):
    """Enheden svarede ikke på en PX100-kommando."""


def packet_crc(payload_without_header_and_crc: bytes) -> int:
    return (sum(payload_without_header_and_crc) & 0xFF) ^ 0x44


@dataclass(frozen=True)
class DL24Reading:
    device_type: int
    voltage: float
    current: float
    power: float
    temperature: int
    seq: int = 0  # tæller op for hver ny rapport
    timestamp: float = field(default_factory=monotonic)

    @property
    def age(self) -> float:
        return monotonic() - self.timestamp


class DL24Commands:
    # Fra Atorchs egen E-test-app. DL24P ignorerer 0x11 og 0x12.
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
    """Oversæt en rapport. Returnerer None ved forkert format eller checksum."""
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
    """Deler byte-strømmen op i rapporter og PX100-svar.

    BLE kan dele pakker hvor som helst, så der søges efter headere i stedet
    for at stole på, at en notifikation starter med en ny pakke.
    """

    def __init__(self):
        self.buffer = bytearray()
        self.latest: Optional[DL24Reading] = None
        self.seq = 0
        self.bad_frames = 0

    def feed(self, payload: bytes) -> list[tuple[str, int]]:
        """Returnerer PX100-svar som ("ack", 0) eller ("value", tal)."""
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
                    # Bytes er tabt: spring til næste header, så indholdet af
                    # den ødelagte pakke ikke læses som et svar.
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
        self.px100: Optional[bool] = None  # None = ikke undersøgt endnu
        self._client: Optional[BleakClient] = None
        self._parser = StreamParser()
        self._replies: asyncio.Queue = asyncio.Queue()
        self._lock = asyncio.Lock()

    # --- forbindelse ---------------------------------------------------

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

    # --- aflæsning -----------------------------------------------------

    @property
    def latest(self) -> Optional[DL24Reading]:
        return self._parser.latest

    @property
    def bad_frames(self) -> int:
        return self._parser.bad_frames

    async def next_reading(self, after_seq: Optional[int] = None, timeout: float = 5.0) -> DL24Reading:
        """Vent på en ny rapport. Gamle målinger bliver aldrig genbrugt."""
        seq = self._parser.seq if after_seq is None else after_seq
        deadline = monotonic() + timeout
        while self._parser.seq <= seq:
            if not self.connected:
                raise DL24Error("Mistede Bluetooth-forbindelsen")
            if monotonic() > deadline:
                hint = f" ({self.bad_frames} ødelagte pakker)" if self.bad_frames else ""
                raise DL24Error(f"Ingen ny måling i {timeout:.0f} s{hint}")
            await asyncio.sleep(0.02)
        return self._parser.latest

    # --- rå kommandoer -------------------------------------------------

    async def _write(self, packet: bytes):
        if not self.connected:
            raise DL24Error("Ikke forbundet til DL24P")
        await self._client.write_gatt_char(COMMAND_UUID, packet, response=False)

    def _build_packet(self, command: int, value: int = 0, device_type: Optional[int] = None) -> bytes:
        dt = self.default_device_type if device_type is None else device_type
        body = bytes([0x11, dt & 0xFF, command & 0xFF]) + (value & 0xFFFFFFFF).to_bytes(4, "big")
        return b"\xff\x55" + body + bytes([packet_crc(body)])

    async def press(self, command: int):
        """Tryk på en af enhedens knapper."""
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
        raise NoReply(f"Intet svar på PX100-kommando 0x{cmd:02x}")

    async def query(self, cmd: int, tries: int = 3) -> int:
        for attempt in range(tries):
            try:
                return await self._px100(cmd)
            except NoReply:
                if attempt == tries - 1:
                    raise

    async def probe_px100(self) -> bool:
        """Undersøg (kun aflæsning) om enheden svarer på PX100 over BLE."""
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
                pass  # aflæsningen herunder afgør, om det lykkedes
            try:
                actual = await self._px100(get_cmd)
            except NoReply:
                continue
            if actual == expected:
                return
        raise DL24Error(f"Kunne ikke sætte {what} (ønsket {expected}, aflæst {actual})")

    # --- styring -------------------------------------------------------

    async def set_current(self, amps: float):
        """Sæt CC-strømmen direkte i trin på 0,01 A. Kræver PX100."""
        raw = round(amps * 100)
        if not 0 <= raw <= 2500:
            raise ValueError("Strømmen skal være mellem 0 og 25 A")
        if not await self.probe_px100():
            raise DL24Error("Enheden svarer ikke på PX100, så strømmen kan ikke sættes direkte")
        await self._set_verified(
            PX100.SET_CURRENT, PX100.GET_SET_CURRENT, raw // 100, raw % 100, raw, "strøm (10 mA)"
        )

    async def set_output(self, on: bool):
        """Tænd eller sluk, og kontrollér at det skete."""
        if await self.probe_px100():
            await self._set_verified(
                PX100.SET_OUTPUT, PX100.GET_OUTPUT, int(on), 0, int(on), "output"
            )
            return

        # Uden PX100 findes kun en toggle-knap. Så må tilstanden aflæses på strømmen.
        reading = await self.next_reading()
        for _ in range(3):
            if (reading.current > OFF_CURRENT_A) == on:
                return
            await self.press(DL24Commands.ENTER)
            # Første rapport kan være målt før trykket virkede.
            reading = await self.next_reading()
            reading = await self.next_reading()
            if on and reading.current <= OFF_CURRENT_A:
                break  # flere tryk kunne slukke igen
        if (reading.current > OFF_CURRENT_A) != on:
            raise DL24Error(f"Kunne ikke bekræfte at loaden er {'tændt' if on else 'slukket'}")

    async def measure(self) -> tuple[float, float]:
        """Volt og ampere. PX100 giver mV-opløsning, rapporten kun 0,1 V."""
        if await self.probe_px100():
            return await self.query(PX100.GET_MV) / 1000, await self.query(PX100.GET_MA) / 1000
        reading = await self.next_reading()
        return reading.voltage, reading.current
