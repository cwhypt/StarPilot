#!/usr/bin/env python3
"""Compare driving models across drives: driver interventions per engaged hour, grouped by model.

usage: model_compare.py <drive dir> [<drive dir> ...]
  a drive dir holds <route>--<n>/qlog.zst segment folders (as phone_pull tars unpack), e.g.
  ~/Downloads/comma_routes/00000022--bb249683d1, or a <folder>/<route> prefix when one folder holds the
  segments of several drives (e.g. comma_routes/drives-17_18/00000010--b3003372f8)

Per drive (from qlogs): model (modeld.loaded), engaged minutes and miles (openpilot steering and speed both
active), and counts while engaged: driver brake takeovers, driver hard brakes (< -2.5 m/s^2), openpilot hard
brakes (< -2.5 m/s^2 with no pedal), gas overrides, steering saturation alerts, TAKE CONTROL alerts.
The per-model table divides by engaged hours. Few drives per model or very different routes make it noisy:
it is a screening aid, not a verdict.
"""
import collections
import glob
import json
import os
import sys

from openpilot.tools.lib.logreader import _LogFileReader

HARD_BRAKE = -2.5
MPH = 0.44704


def segments(drive_dir):
  pattern = os.path.join(drive_dir, "*--*") if os.path.isdir(drive_dir) else drive_dir.rstrip("/") + "--*"
  segs = [d for d in glob.glob(pattern) if os.path.isdir(d) and d.rsplit("--", 1)[1].isdigit()]
  return sorted(segs, key=lambda d: int(d.rsplit("--", 1)[1]))


def events(drive_dir):
  t0 = None
  for seg in segments(drive_dir):
    path = next((p for p in (os.path.join(seg, "qlog.zst"), os.path.join(seg, "qlog.bz2"), os.path.join(seg, "qlog"))
                 if os.path.exists(p)), None)
    if path is None:
      continue
    try:
      it = iter(_LogFileReader(path))
    except Exception:
      continue
    while True:
      try:
        ev = next(it)
        which = ev.which()
      except StopIteration:
        break
      except Exception:
        break  # truncated tail of a segment
      if t0 is None:
        t0 = ev.logMonoTime
      yield (ev.logMonoTime - t0) / 1e9, which, ev


def analyse(drive_dir):
  out = collections.Counter()
  models = collections.Counter()
  engaged = False
  last_t = None
  prev = {"brake": False, "gas": False, "alert": "", "lat": False}
  v = 0.0
  for t, which, ev in events(drive_dir):
    if which in ("logMessage", "errorLogMessage"):
      raw = getattr(ev, which)
      if "modeld.loaded" in raw:
        try:
          models[json.loads(raw)["msg"].get("modelId") or "?"] += 1
        except (ValueError, KeyError, AttributeError):
          pass
    elif which == "carControl":
      cc = ev.carControl
      engaged = bool(cc.latActive and cc.longActive)
      if last_t is not None and engaged and 0 < t - last_t < 1.0:
        out["engaged_s"] += t - last_t
        out["engaged_m"] += v * (t - last_t)
      last_t = t
    elif which == "carState":
      cs = ev.carState
      v = max(cs.vEgo, 0.0)
      active = prev["lat"]
      if cs.brakePressed and not prev["brake"] and active:
        out["driver_brake"] += 1
      if cs.gasPressed and not prev["gas"] and active:
        out["gas_override"] += 1
      if cs.aEgo < HARD_BRAKE and v > 2.0:
        if cs.brakePressed:
          out["driver_hard_brake_frames"] += 1
        elif active:
          out["op_hard_brake_frames"] += 1
      prev["brake"], prev["gas"] = cs.brakePressed, cs.gasPressed
      prev["lat"] = engaged
    elif which == "selfdriveState":
      alert = ev.selfdriveState.alertType
      if alert != prev["alert"]:
        if alert.startswith("steerSaturated"):
          out["steer_saturated"] += 1
        if prev["lat"] and ("immediateDisable" in alert or "TakeControl" in alert or alert.startswith("controlsMismatch")):
          out["take_control"] += 1  # only while openpilot was steering (a start-up mismatch is not the model's)
      prev["alert"] = alert
  model = models.most_common(1)[0][0] if models else "?"
  return model, out


def main(dirs):
  per_model = collections.defaultdict(collections.Counter)
  drives = collections.Counter()
  print(f"{'drive':24s} {'model':20s} {'eng min':>7s} {'eng mi':>6s} {'brake':>5s} {'gas':>4s} {'sat':>4s} {'TAKE':>4s} {'drvHB':>5s} {'opHB':>4s}")
  for d in dirs:
    model, c = analyse(d)
    drives[model] += 1
    per_model[model].update(c)
    print(f"{os.path.basename(os.path.normpath(d)):24s} {model:20s} {c['engaged_s'] / 60:7.1f} {c['engaged_m'] / 1609.34:6.1f} "
          f"{c['driver_brake']:5d} {c['gas_override']:4d} {c['steer_saturated']:4d} {c['take_control']:4d} "
          f"{c['driver_hard_brake_frames'] // 10:5d} {c['op_hard_brake_frames'] // 10:4d}")
  print("\nper engaged hour (drvHB/opHB: seconds below -2.5 m/s^2)")
  print(f"{'model':20s} {'drives':>6s} {'eng h':>6s} {'brake/h':>8s} {'gas/h':>6s} {'sat/h':>6s} {'TAKE/h':>7s} {'drvHB/h':>8s} {'opHB/h':>7s}")
  for model, c in sorted(per_model.items(), key=lambda kv: -kv[1]["engaged_s"]):
    h = c["engaged_s"] / 3600
    if h <= 0:
      print(f"{model:20s} {drives[model]:6d}   (never engaged)")
      continue
    print(f"{model:20s} {drives[model]:6d} {h:6.2f} {c['driver_brake'] / h:8.1f} {c['gas_override'] / h:6.1f} {c['steer_saturated'] / h:6.1f} "
          f"{c['take_control'] / h:7.1f} {c['driver_hard_brake_frames'] / 10 / h:8.1f} {c['op_hard_brake_frames'] / 10 / h:7.1f}")


if __name__ == "__main__":
  if len(sys.argv) < 2:
    print(__doc__)
    sys.exit(1)
  main(sys.argv[1:])
