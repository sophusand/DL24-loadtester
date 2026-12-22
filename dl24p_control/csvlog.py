import csv
from datetime import datetime
from pathlib import Path


class CsvLog:
    """Skriver målinger til en ny fil. Overskriver eller blander aldrig gamle data."""

    HEADER = ["time", "t_s", "voltage_v", "current_a", "power_w", "temp_c", "setpoint_a"]

    def __init__(self, path: str):
        wanted = Path(path).expanduser()
        self.path, n = wanted, 1
        while True:
            try:
                self._file = self.path.open("x", newline="", encoding="utf-8")
                break
            except FileExistsError:
                self.path = wanted.with_name(f"{wanted.stem}-{n}{wanted.suffix}")
                n += 1
        self._writer = csv.writer(self._file)
        self._writer.writerow(self.HEADER)

    def write(self, t, voltage, current, power, temperature, setpoint=None):
        self._writer.writerow(
            [datetime.now().isoformat(timespec="milliseconds"), f"{t:.3f}", f"{voltage:.3f}",
             f"{current:.3f}", f"{power:.3f}", temperature, "" if setpoint is None else f"{setpoint:.2f}"]
        )
        self._file.flush()

    def close(self):
        self._file.close()
