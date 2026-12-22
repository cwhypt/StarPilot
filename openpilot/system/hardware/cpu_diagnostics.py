"""CPU frequency diagnostics for the per-boot slowdown seen on 12/2 (0000002b/2d/2e).

On some boots every control process used 15-30% more CPU for the same work (card 73% -> 97-99% of core 4) and
the device lagged; deviceState carries no clock information, so the cause (frequency cap, governor, cooling
device) could not be told from the logs. This reads sysfs only and never changes anything.
"""
import os

from openpilot.system.hardware.clock_report import ONROAD_CAP

CPU_ROOT = "/sys/devices/system/cpu"
THERMAL_ROOT = "/sys/class/thermal"


def _read(path: str) -> str | None:
  try:
    with open(path) as f:
      return f.read().strip()
  except OSError:
    return None


def _int(path: str) -> int | None:
  value = _read(path)
  try:
    return int(value) if value is not None else None
  except ValueError:
    return None


def snapshot(cpu_root: str = CPU_ROOT, thermal_root: str = THERMAL_ROOT) -> dict:
  cores = sorted((int(name[3:]) for name in _listdir(cpu_root) if name.startswith("cpu") and name[3:].isdigit()))
  cur, cap, hw_max, governor, online = [], [], [], [], []
  for core in cores:
    base = os.path.join(cpu_root, f"cpu{core}")
    cur.append(_int(os.path.join(base, "cpufreq", "scaling_cur_freq")))
    cap.append(_int(os.path.join(base, "cpufreq", "scaling_max_freq")))
    hw_max.append(_int(os.path.join(base, "cpufreq", "cpuinfo_max_freq")))
    governor.append(_read(os.path.join(base, "cpufreq", "scaling_governor")))
    on = _read(os.path.join(base, "online"))
    online.append(True if on is None else on == "1")
  cooling = {}
  for name in _listdir(thermal_root):
    if name.startswith("cooling_device"):
      kind = _read(os.path.join(thermal_root, name, "type"))
      state = _int(os.path.join(thermal_root, name, "cur_state"))
      if kind is not None and state:
        cooling[f"{name}:{kind}"] = state
  # AGNOS caps every core at ONROAD_CAP while onroad (hardware.py); only a lower cap is a fault.
  capped = [core for core, c, h in zip(cores, cap, hw_max, strict=True) if c is not None and h is not None and c < min(h, ONROAD_CAP)]
  return {"cur_khz": cur, "max_khz": cap, "hw_max_khz": hw_max, "governor": governor, "online": online,
          "active_cooling": cooling, "capped_cores": capped}


def _listdir(path: str) -> list[str]:
  try:
    return os.listdir(path)
  except OSError:
    return []
