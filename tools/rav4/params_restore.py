#!/usr/bin/env python3
"""params_restore.py - run ON the comma: put a saved settings snapshot (a JSON {param: raw string}) back into Params.

  /usr/local/venv/bin/python /data/openpilot/tools/rav4/params_restore.py /data/rav4_params_backup.json          # dry run
  /usr/local/venv/bin/python /data/openpilot/tools/rav4/params_restore.py /data/rav4_params_backup.json --apply  # write

Dry run is the default: it lists every param that would change (backup value vs current vs default) and writes nothing.
Only params that differ from the default are written; the device's own state (dongle id, pairing, calibration, learned
parameters, boot counters, updater and git bookkeeping, cache blobs) is never touched. Refuses while the car is onroad.
Unknown keys (a param this branch does not have) are skipped. Typed through the Params API, so a bad value is rejected,
not stored.
"""
import argparse
import json
import re
import sys

SKIP = re.compile(
  r"^(DongleId|HardwareSerial|Pairing\w*|PrimeType|InstallDate|HasAcceptedTerms|CompletedTrainingVersion|Version|"
  r"Git(Branch|Commit\w*|Remote|Diff)|Updater\w*|LastUpdate\w*|Last\w*|Live\w*|Calibration\w*|CarParams\w*|Athenad\w*|"
  r"BootCount|CurrentBootlog|RouteCount|Uptime\w*|Is(Engaged|Offroad|Onroad|RhdDetected|TestedBranch|ReleaseBranch)|"
  r"UbloxAvailable|SLCQualifiedHistory|DriveState\w*|ApiCache\w*|UpdateFailedCount|NAPPedalCalib\w*|CarBatteryCapacity|"
  r"LocationFilter\w*|SecOC\w*|ConnectProvider|Offroad_\w+|ExperimentalMode)$"
)


def load(path):
  with open(path) as f:
    raw = json.load(f)
  return {k: v.encode("latin1") if isinstance(v, str) else bytes(v) for k, v in raw.items()}


def plan(params, backup):
  """Rows (key, action, new, current, default). action: write | same | default | skip:<why>."""
  from openpilot.common.params import UnknownKeyName
  rows = []
  for key in sorted(backup):
    raw = backup[key]
    if SKIP.match(key):
      rows.append((key, "skip:device state", None, None, None)); continue
    if raw.startswith(b"SPCACHE") or raw == b"":
      rows.append((key, "skip:blob/empty", None, None, None)); continue
    try:
      value = params.cpp2python(key, raw)
      current = params.get(key)
      default = params.get_default_value(key)
    except UnknownKeyName:
      rows.append((key, "skip:unknown key", None, None, None)); continue
    except Exception as e:  # undecodable for its type
      rows.append((key, f"skip:{type(e).__name__}", None, None, None)); continue
    if value is None:
      rows.append((key, "skip:undecodable", None, current, default))
    elif value == current:
      rows.append((key, "same", value, current, default))
    elif value == default and current is None:
      rows.append((key, "default", value, current, default))   # unset already reads as the default
    else:
      rows.append((key, "write", value, current, default))
  return rows


def main(argv=None):
  ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
  ap.add_argument("backup")
  ap.add_argument("--apply", action="store_true", help="write the changes (default: dry run)")
  ap.add_argument("--params-dir", default="", help="params directory (default: the device's)")
  args = ap.parse_args(argv)

  from openpilot.common.params import Params
  params = Params(args.params_dir)
  if params.get("IsOffroad") is False:   # False = driving; unset (manager not running) is fine
    print("the car is onroad; park and turn it off first"); return 2
  rows = plan(params, load(args.backup))
  todo = [r for r in rows if r[1] == "write"]
  for key, action, new, cur, dflt in rows:
    if action == "write":
      short = lambda v: (repr(v) if len(repr(v)) <= 60 else repr(v)[:57] + "...")
      print(f"  set  {key}: {short(cur)} -> {short(new)}   (default {short(dflt)})")
  skipped = {}
  for r in rows:
    if r[1].startswith("skip"):
      skipped.setdefault(r[1], []).append(r[0])
  print(f"\n{len(todo)} to write, {sum(r[1] == 'same' for r in rows)} already equal, "
        f"{sum(r[1] == 'default' for r in rows)} already default")
  for why, keys in sorted(skipped.items()):
    print(f"skipped {len(keys)} ({why[5:]}): {' '.join(keys[:12])}{' ...' if len(keys) > 12 else ''}")
  if not args.apply:
    print("\ndry run: nothing written. add --apply to write."); return 0
  failed = []
  for key, _, new, _, _ in todo:
    try:
      params.put(key, new, block=True)
      if params.get(key) != new:
        failed.append(key)
    except Exception as e:
      print(f"  FAILED {key}: {e}"); failed.append(key)
  print(f"\nwrote {len(todo) - len(failed)}/{len(todo)}" + (f"; failed: {' '.join(failed)}" if failed else "")
        + "\nreboot the comma so every process re-reads its settings.")
  return 1 if failed else 0


if __name__ == "__main__":
  sys.exit(main())
