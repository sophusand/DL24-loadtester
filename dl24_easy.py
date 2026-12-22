#!/usr/bin/env python3
"""Menu-app til DL24P."""

import asyncio
import json
from pathlib import Path

import dl24_cli as cli
from dl24p_control import MpptConfig

CONFIG_PATH = Path.home() / ".dl24p_easy.json"


def load_address() -> str:
    try:
        return str(json.loads(CONFIG_PATH.read_text(encoding="utf-8")).get("address", ""))
    except (OSError, ValueError, AttributeError):
        return ""


def save_address(address: str):
    CONFIG_PATH.write_text(json.dumps({"address": address}, indent=2), encoding="utf-8")
    print(f"Adresse gemt: {address}")


def ask(prompt: str, default: str = "") -> str:
    return input(f"{prompt} [{default}]: " if default else f"{prompt}: ").strip() or default


def ask_float(prompt: str, default: float) -> float:
    while True:
        try:
            return float(ask(prompt, f"{default:g}").replace(",", "."))
        except ValueError:
            print("Skriv et tal")


def run(job):
    """Kør én opgave. Ctrl+C og fejl fører tilbage til menuen."""
    try:
        return asyncio.run(job)
    except KeyboardInterrupt:
        print("\nStoppet")
    except Exception as exc:
        print(f"Fejl: {exc}")


def main():
    address = load_address()
    while True:
        print(f"\n=== DL24 v2 ===\nAdresse: {address or '(ikke sat)'}")
        print("1) Scan\n2) Skriv adresse\n3) Tænd\n4) Sluk\n5) Monitor\n6) Sæt strøm\n7) MPPT\n8) Test PX100\n9) Afslut")
        choice = ask("Vælg")

        if choice == "9":
            return
        if choice == "1":
            devices = run(cli.scan(10)) or []
            pick = ask("Brug nummer (0 = ingen)", "0") if devices else "0"
            if pick.isdigit() and 1 <= int(pick) <= len(devices):
                address = devices[int(pick) - 1][0]
                save_address(address)
        elif choice == "2":
            if new := ask("BLE-adresse"):
                address = new
                save_address(address)
        elif choice not in "345678" or not choice:
            print("Ugyldigt valg")
        elif not address:
            print("Sæt en adresse først")
        elif choice == "3":
            run(cli.output(address, True))
        elif choice == "4":
            run(cli.output(address, False))
        elif choice == "5":
            run(cli.monitor(address, ask_float("Sekunder (0 = til Ctrl+C)", 0), ask("CSV-fil (tom = ingen)") or None))
        elif choice == "6":
            run(cli.set_current(address, ask_float("Ampere", 0.5)))
        elif choice == "7":
            try:
                cfg = MpptConfig(
                    seconds=ask_float("Sekunder (0 = til Ctrl+C)", 60), step_a=ask_float("Skridt A", 0.05),
                    max_current=ask_float("Max strøm A", 5), max_power=ask_float("Max effekt W", 140),
                )
            except ValueError as exc:
                print(f"Fejl: {exc}")
                continue
            run(cli.mppt(address, cfg, ask("CSV-fil (tom = ingen)") or None))
        elif choice == "8":
            run(cli.px100_test(address, write=False))


if __name__ == "__main__":
    try:
        main()
    except (KeyboardInterrupt, EOFError):
        print("\nFarvel")
