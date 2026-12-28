"""Calculate device power using the supplied Pantherlake, Cadmus and Heracles formulas."""

import argparse
import csv
import math
from pathlib import Path
import sys


def calculate_power(
    csv_file: str | Path, device_name: str,
) -> tuple[float | None, float | None, float | None, float | None]:
    data: dict[str, float] = {}
    with Path(csv_file).open(encoding="utf-8-sig", newline="") as stream:
        for row in csv.reader(stream):
            if not row:
                continue
            if len(row) < 2 or not row[0].strip():
                raise ValueError(f"Invalid power rail row: {row}")
            key = row[0].strip()
            if not data and key.casefold() in {"rail", "metric", "name"} and row[1].strip().casefold() == "value":
                continue
            if key in data:
                raise ValueError(f"Duplicate power rail: {key}")
            value = float(row[1])
            if not math.isfinite(value):
                raise ValueError(f"Nonfinite power value for {key}")
            data[key] = value
    if not data:
        raise ValueError("Power rail CSV contains no measurements.")

    def sum_required(*names: str) -> float | None:
        return sum(data[name] for name in names) if all(name in data for name in names) else None

    device = device_name.casefold()
    if "pantherlake" in device:
        cpu = [value for key, value in data.items() if key.startswith("pm_emi_cpu_")]
        soc = sum(cpu) if cpu else None
        total = data.get("pm_emi_system", data.get("pm_emi_system_bat"))
        memory = data.get("pm_emi_memory_vdd2h")
        display = sum_required("pm_emi_display_backlight", "pm_emi_display_3p3v_panel")
        return soc, total, memory, display

    if "cadmus" in device:
        system_rails = sum_required("pm_emi_sys_1a", "pm_emi_sys_1b")
        memory = data.get("pm_emi_lpddr_vdd2h_1p08v")
        soc = system_rails * 0.88 - memory * 1.12 if system_rails is not None and memory is not None else None
        total = data.get("pm_emi_sys")
        display = sum_required("pm_emi_display_bklt", "pm_emi_display_panel_3p3v")
        return soc, total, memory, display

    if "heracles" in device:
        return data.get("pm_emi_soc"), data.get("pm_emi_system"), None, None

    raise ValueError("Unknown device type. Use Pantherlake, Cadmus, or Heracles.")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("csv_file", type=Path)
    parser.add_argument("device_name")
    args = parser.parse_args()
    try:
        values = calculate_power(args.csv_file, args.device_name)
    except (OSError, ValueError, csv.Error) as error:
        print(f" ERROR - Power calculation failed: {error}", file=sys.stderr)
        return 1
    unavailable = False
    for name, value in zip(("SoC Power", "Total Power", "Memory Power", "Display Power"), values):
        if value is None and "heracles" in args.device_name.casefold() and name in {"Memory Power", "Display Power"}:
            continue
        if value is None:
            print(f" ERROR - {name} unavailable: required power rails are missing.", file=sys.stderr)
            unavailable = True
        else:
            print(f"{name} = {value}")
    return 1 if unavailable else 0


if __name__ == "__main__":
    raise SystemExit(main())
