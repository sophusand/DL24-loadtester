"""MPPT (perturb & observe) oven på DL24P i CC-mode."""

import asyncio
from dataclasses import dataclass
from time import monotonic
from typing import Callable, Optional

from .client import DL24Client, DL24Commands, DL24Error


@dataclass
class MpptConfig:
    step_a: float = 0.05
    start_a: float = 0.10
    max_current: float = 5.0
    max_power: float = 140.0
    max_temp: float = 75.0
    min_voltage: Optional[float] = None  # None = 30 % af tomgangsspændingen
    deadband_w: float = 0.05
    settle_s: float = 0.5
    seconds: float = 0.0  # 0 = indtil stop

    def __post_init__(self):
        if not 0.01 <= self.step_a <= 1:
            raise ValueError("step skal være mellem 0,01 og 1 A")
        if not 0 < self.start_a <= self.max_current <= 25:
            raise ValueError("Kræver 0 < start-strøm <= max-strøm <= 25 A")
        if not 0 < self.max_power <= 180:
            raise ValueError("max-effekt skal være mellem 0 og 180 W")
        if not 0 < self.max_temp <= 90:
            raise ValueError("max-temperatur skal være mellem 0 og 90 C")
        if not (self.deadband_w >= 0 and self.settle_s >= 0 and self.seconds >= 0):
            raise ValueError("deadband, settle og sekunder må ikke være negative")
        if self.min_voltage is not None and not self.min_voltage >= 0:
            raise ValueError("min-spænding må ikke være negativ")


class PerturbObserve:
    """Selve algoritmen, uden hardware, så den kan testes for sig."""

    def __init__(self, cfg: MpptConfig, min_voltage: float):
        self.cfg = cfg
        self.min_voltage = min_voltage
        self.setpoint = cfg.start_a
        self.direction = 1
        self.reference_w: Optional[float] = None

    def update(self, voltage: float, current: float) -> float:
        cfg, power = self.cfg, voltage * current

        if voltage < self.min_voltage or power > cfg.max_power:
            # Kilden er kollapset (eller for meget effekt): hurtigt ned igen.
            self.direction = -1
            self.reference_w = None
            self.setpoint = min(self.setpoint * 0.8, self.setpoint - cfg.step_a)
        else:
            if self.reference_w is None:
                self.reference_w = power
            elif abs(power - self.reference_w) > cfg.deadband_w:
                if power < self.reference_w:
                    self.direction *= -1
                self.reference_w = power
            # Der tages altid et skridt. Deadband afgør kun, om vi vender.
            self.setpoint += self.direction * cfg.step_a

        if self.setpoint >= cfg.max_current:
            self.setpoint, self.direction = cfg.max_current, -1
        elif self.setpoint <= 0.01:
            self.setpoint, self.direction = 0.01, 1
        self.setpoint = round(self.setpoint, 2)
        return self.setpoint


@dataclass(frozen=True)
class MpptSample:
    t: float
    voltage: float
    current: float
    power: float
    temperature: int
    setpoint: Optional[float]  # None ved knapstyring


async def safe_off(client: DL24Client):
    """Sluk loaden, også selvom opgaven er ved at blive afbrudt."""
    try:
        await asyncio.shield(asyncio.wait_for(client.set_output(False), 15))
    except Exception as exc:
        raise DL24Error(f"LOADEN ER MÅSKE STADIG TÆNDT, sluk den på knappen! ({exc})") from exc


async def run_mppt(
    client: DL24Client,
    cfg: MpptConfig,
    on_sample: Callable[[MpptSample], None],
    buttons: bool = False,
):
    """Kør MPPT og sluk altid loaden bagefter.

    buttons=True styrer med plus/minus-knapperne. Så er skridtet det ciffer,
    markøren står på, og max-strøm kontrolleres kun på den målte strøm.
    """
    if not buttons and not await client.probe_px100():
        raise DL24Error("DL24P svarer ikke på PX100 over BLE. Prøv knapstyring (--buttons).")

    try:
        await client.set_output(False)
        report = await client.next_reading()
        report = await client.next_reading()
        open_voltage = report.voltage
        if open_voltage < 1:
            raise DL24Error(f"Ingen kilde tilsluttet (måler {open_voltage:.1f} V)")
        min_v = cfg.min_voltage if cfg.min_voltage is not None else 0.3 * open_voltage

        algo = PerturbObserve(cfg, min_v)
        if not buttons:
            await client.set_current(cfg.start_a)
        await client.set_output(True)
        start = monotonic()

        while not cfg.seconds or monotonic() - start < cfg.seconds:
            if buttons:
                # Rapport nr. 2 er med sikkerhed målt efter sidste skridt.
                await client.next_reading()
                report = await client.next_reading()
                voltage, current = report.voltage, report.current
            else:
                await asyncio.sleep(cfg.settle_s)
                voltage, current = await client.measure()
                report = client.latest
                if report is None or report.age > 5:
                    report = await client.next_reading()  # temperaturen skal være frisk

            if report.temperature >= cfg.max_temp:
                raise DL24Error(f"For varm: {report.temperature} C")
            if current > cfg.max_current * 1.1 + 0.05:
                raise DL24Error(f"For høj strøm: {current:.2f} A")

            on_sample(
                MpptSample(
                    monotonic() - start, voltage, current, voltage * current,
                    report.temperature, None if buttons else algo.setpoint,
                )
            )

            if buttons:
                algo.setpoint = current
                target = algo.update(voltage, current)
                presses = 3 if voltage < min_v or voltage * current > cfg.max_power else 1
                command = DL24Commands.PLUS if target > current else DL24Commands.MINUS
                for _ in range(presses):
                    await client.press(command)
            else:
                await client.set_current(algo.update(voltage, current))
    finally:
        await safe_off(client)
