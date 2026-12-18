#!/usr/bin/env python3
"""Review recorded drives (qlogs): why the driver pressed the pedals, where problems repeat, how fast the
driver takes each navigation turn, and what the curve speed controller (CSC) did.

usage: drive_review.py pedals    <drive> [<drive> ...]
       drive_review.py spots     <drive> [<drive> ...] [--out candidates.json]
       drive_review.py turns     <drive> [<drive> ...] [--out rav4_turn_speeds.json]
       drive_review.py csc       <drive> [<drive> ...]
  <drive>: a folder with <route>--<n>/qlog.zst segments, or a <folder>/<route> prefix (see model_compare.py).

pedals  every gas / brake press while openpilot was engaged, sorted into situations
spots   positions (GPS) of driver brake takeovers, hard brakes, TAKE CONTROL and steering-limit alerts,
        clustered across drives; clusters seen in two or more drives are hotspot candidates
turns   for every navigation left/right turn the car actually made: the driver's speed entering the turn,
        grouped per intersection (GPS); --out writes the per-intersection table for rav4_hotspotd
csc     curve speed controller: configured / learning progress / when it limited speed
--out files contain GPS coordinates: keep them private (never commit them).
"""
from __future__ import annotations

import collections
import glob
import json
import math
import os
import statistics
import sys

from openpilot.tools.lib.logreader import _LogFileReader

MPH = 0.44704
HARD_BRAKE = -2.5
MOVING_TURN_MPH = 3.0   # entry speeds below this are turns from a standstill (red light, stop sign)
LEARN_MIN_TURNS = 2     # an intersection needs this many moving turns before its speed is written


# ---------------------------------------------------------------- log reading
def segments(drive):
  pattern = os.path.join(drive, "*--*") if os.path.isdir(drive) else drive.rstrip("/") + "--*"
  segs = [d for d in glob.glob(pattern) if os.path.isdir(d) and d.rsplit("--", 1)[1].isdigit()]
  return sorted(segs, key=lambda d: int(d.rsplit("--", 1)[1]))


def drive_name(drive):
  return os.path.basename(os.path.normpath(drive))


def events(drive):
  t0 = None
  for seg in segments(drive):
    path = next((p for p in (os.path.join(seg, n) for n in ("qlog.zst", "qlog.bz2", "qlog")) if os.path.exists(p)), None)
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
        break
      if t0 is None:
        t0 = ev.logMonoTime
      yield (ev.logMonoTime - t0) / 1e9, which, ev


class State:
  """Latest value of each input while walking a drive."""
  def __init__(self):
    self.cs = None
    self.enabled = False
    self.lat = False
    self.long = False
    self.lead = None          # (dRel, vLead) of a confident radar/vision lead
    self.nav = None           # (type, modifier, distance)
    self.gps = None           # (lat, lon, bearing, accuracy)
    self.should_stop = False
    self.curve = None
    self.alert = ""
    self.last_big_angle_t = -99.0

  def feed(self, t, which, ev):
    if which == "carState":
      self.cs = ev.carState
      if abs(self.cs.steeringAngleDeg) > 60:
        self.last_big_angle_t = t
    elif which == "selfdriveState":
      self.enabled = ev.selfdriveState.enabled
      self.alert = ev.selfdriveState.alertType
    elif which == "carControl":
      self.lat, self.long = ev.carControl.latActive, ev.carControl.longActive
    elif which == "radarState":
      lo = ev.radarState.leadOne
      self.lead = (lo.dRel, lo.vLead) if lo.present else None
    elif which == "starpilotNavigation":
      n = ev.starpilotNavigation.navigation
      i = n.instruction
      self.nav = (i.maneuverType, i.maneuverModifier, float(i.distanceMeters)) if n.enabled and n.status == "guiding" else None
    elif which == "gpsLocationExternal":
      g = ev.gpsLocationExternal
      self.gps = (g.latitude, g.longitude, g.bearingDeg, g.horizontalAccuracy) if g.horizontalAccuracy < 15 else None
    elif which == "longitudinalPlan":
      self.should_stop = bool(ev.longitudinalPlan.shouldStop)
    elif which == "slcState":
      self.curve = ev.slcState.curve


def side(modifier):
  m = str(modifier).replace(" ", "").lower()
  return "left" if "left" in m else "right" if "right" in m else None


# ---------------------------------------------------------------- pedals
def situation(st, t, pedal):
  cs = st.cs
  v = cs.vEgo
  set_mps = cs.vCruise / 3.6 if 0 < cs.vCruise < 250 else None
  lead = st.lead
  nav = st.nav
  turn_ahead = nav is not None and nav[0] == "turn" and side(nav[1]) and 0 <= nav[2] <= 80
  if v < 0.5:
    if pedal == "gas":
      return "起步：前车已开走" if lead and lead[1] > 1.0 else "起步：前方无车（绿灯/停车标志后）"
    return "停着时踩刹车"
  if abs(cs.steeringAngleDeg) > 45 or t - st.last_big_angle_t < 3.0:
    return "路口转弯中/刚出弯"
  if turn_ahead:
    return "导航转弯前 80 m 内"
  if lead and lead[0] < 60:
    if pedal == "gas":
      return "跟车：嫌跟得远/慢"
    return "跟车：嫌跟得近/刹得晚"
  if st.curve is not None and st.curve.applied:
    return "弯道限速生效时"
  if pedal == "gas":
    if set_mps is not None and v < set_mps - 3 * MPH:
      return "无前车，低于设定速度（嫌加速慢）"
    if set_mps is not None and v >= set_mps - 1 * MPH:
      return "无前车，已到设定速度（想更快）"
    return "无前车，其它"
  if st.should_stop:
    return "openpilot 已打算停车（嫌停得晚）"
  if v < 4.0:
    return "低速（<9 mph）挪车/让行"
  return "无前车、openpilot 没打算停（漏看红灯/路口/障碍？）"


def cmd_pedals(drives):
  totals = {"gas": collections.Counter(), "brake": collections.Counter()}
  examples = collections.defaultdict(list)
  for d in drives:
    st, prev_gas, prev_brake = State(), False, False
    for t, which, ev in events(d):
      st.feed(t, which, ev)
      if which != "carState" or st.cs is None:
        continue
      engaged = st.enabled and (st.lat or st.long)
      for pedal, now, before in (("gas", st.cs.gasPressed, prev_gas), ("brake", st.cs.brakePressed, prev_brake)):
        if now and not before and engaged:
          s = situation(st, t, pedal)
          totals[pedal][s] += 1
          if len(examples[(pedal, s)]) < 4:
            examples[(pedal, s)].append(f"{drive_name(d)[:8]} rt{t:.0f}")
      prev_gas, prev_brake = st.cs.gasPressed, st.cs.brakePressed
  for pedal, title in (("gas", "踩油门"), ("brake", "踩刹车")):
    n = sum(totals[pedal].values())
    print(f"\n== {title}（openpilot 接管中）共 {n} 次")
    for s, c in totals[pedal].most_common():
      print(f"  {c:4d}  {100 * c / max(n, 1):4.0f}%  {s:34s}  例：{', '.join(examples[(pedal, s)])}")


# ---------------------------------------------------------------- spots
def distance_m(a, b):
  r = 6371000.0
  p1, p2 = math.radians(a[0]), math.radians(b[0])
  dp, dl = p2 - p1, math.radians(b[1] - a[1])
  h = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
  return 2 * r * math.asin(min(1.0, math.sqrt(h)))


def angle_diff(a, b):
  return abs((a - b + 180.0) % 360.0 - 180.0)


def cluster(points, radius=40.0, heading_tol=45.0):
  clusters = []
  for p in points:
    for c in clusters:
      if distance_m((p["lat"], p["lon"]), (c["lat"], c["lon"])) <= radius and angle_diff(p["heading"], c["heading"]) <= heading_tol:
        c["items"].append(p)
        n = len(c["items"])
        c["lat"] += (p["lat"] - c["lat"]) / n
        c["lon"] += (p["lon"] - c["lon"]) / n
        break
    else:
      clusters.append({"lat": p["lat"], "lon": p["lon"], "heading": p["heading"], "items": [p]})
  return clusters


def cmd_spots(drives, out=None):
  points = []
  for d in drives:
    st, prev_brake, prev_alert, last_hard = State(), False, "", -99.0
    for t, which, ev in events(d):
      st.feed(t, which, ev)
      if st.gps is None:
        continue
      kind = None
      if which == "carState":
        cs = st.cs
        engaged = st.enabled and (st.lat or st.long)
        if cs.brakePressed and not prev_brake and engaged and cs.vEgo > 2.0:
          kind = "刹车接手"
        elif cs.brakePressed and cs.aEgo < HARD_BRAKE and cs.vEgo > 2.0 and t - last_hard > 5:
          kind, last_hard = "急刹", t
        prev_brake = cs.brakePressed
      elif which == "selfdriveState" and st.alert != prev_alert:
        a = st.alert
        if a.startswith("steerSaturated"):
          kind = "转向超限"
        elif "immediateDisable" in a and not a.startswith("controlsMismatch"):
          kind = "TAKE CONTROL"
        prev_alert = a
      if kind:
        points.append({"drive": drive_name(d)[:8], "rt": round(t), "kind": kind, "lat": st.gps[0], "lon": st.gps[1],
                       "heading": st.gps[2], "mph": round(st.cs.vEgo / MPH) if st.cs else None,
                       "nav": None if st.nav is None else f"{st.nav[0]} {st.nav[1]} {st.nav[2]:.0f}m"})
  clusters = sorted(cluster(points), key=lambda c: -len({i["drive"] for i in c["items"]}))
  repeated = [c for c in clusters if len({i["drive"] for i in c["items"]}) >= 2]
  print(f"{len(points)} 个事件，{len(clusters)} 个位置，其中 {len(repeated)} 个在 2 趟以上出现（热点候选）")
  for n, c in enumerate(repeated, 1):
    kinds = collections.Counter(i["kind"] for i in c["items"])
    print(f"  C{n:02d} 朝向 {c['heading']:3.0f}°  {len({i['drive'] for i in c['items']})} 趟 {dict(kinds)}")
    for i in c["items"]:
      print(f"        {i['drive']} rt{i['rt']} {i['kind']} {i['mph']} mph  导航 {i['nav']}")
  if out:
    with open(out, "w", encoding="utf-8") as f:
      json.dump([{"id": f"C{n:02d}", "lat": round(c["lat"], 6), "lon": round(c["lon"], 6), "heading": round(c["heading"]),
                  "drives": sorted({i["drive"] for i in c["items"]}), "events": c["items"]} for n, c in enumerate(repeated, 1)],
                f, ensure_ascii=False, indent=1)
    print(f"写入 {out}（含坐标，只放本地）")


# ---------------------------------------------------------------- turns
def cmd_turns(drives, out=None):
  turns = []
  for d in drives:
    st = State()
    pending = None   # nav turn we are approaching: (side, start_t)
    in_turn = False
    hist = collections.deque(maxlen=60)  # (t, v) about 6 s of carState
    for t, which, ev in events(d):
      st.feed(t, which, ev)
      if which != "carState" or st.cs is None:
        continue
      cs = st.cs
      hist.append((t, cs.vEgo))
      nav = st.nav
      if nav is not None and nav[0] == "turn" and side(nav[1]) and nav[2] <= 60:
        pending = (side(nav[1]), t, st.gps)
      big = abs(cs.steeringAngleDeg) > 90
      if big and not in_turn and pending is not None and t - pending[1] < 15 and st.gps is not None:
        turn_side = "left" if cs.steeringAngleDeg > 0 else "right"
        if turn_side == pending[0]:
          entry = min(v for (tt, v) in hist if t - tt <= 2.0)   # slowest point just before the wheel goes past 90 deg
          approach = pending[2] or st.gps
          turns.append({"drive": drive_name(d)[:8], "rt": round(t), "side": turn_side, "entry_mph": round(entry / MPH, 1),
                        "lat": st.gps[0], "lon": st.gps[1], "heading": approach[2],
                        "driver": bool(cs.steeringPressed), "engaged": bool(st.enabled)})
        pending = None
      in_turn = big
  clusters = cluster(turns, radius=35.0, heading_tol=50.0)
  print(f"{len(turns)} 次导航转弯，{len(clusters)} 个路口；导航默认转弯目标：左/右转 14 mph，急转 10 mph")
  rows = []
  for n, c in enumerate(sorted(clusters, key=lambda c: -len(c["items"])), 1):
    speeds = [i["entry_mph"] for i in c["items"]]
    moving = [v for v in speeds if v >= MOVING_TURN_MPH]   # turns started from a stop say nothing about speed
    med = statistics.median(moving) if moving else None
    row = {"id": f"T{n:02d}", "side": c["items"][0]["side"], "lat": round(c["lat"], 6), "lon": round(c["lon"], 6),
           "heading": round(c["heading"]), "count": len(moving), "entry_mph": speeds}
    if med is not None and len(moving) >= LEARN_MIN_TURNS:
      row["target_mph"] = round(med)
      rows.append(row)
    print(f"  T{n:02d} {c['items'][0]['side']:5s} {len(speeds)} 次  你的入弯速度 {speeds} mph"
          + (f" → 行进中 {len(moving)} 次，中位数 {med:.0f}" if med is not None else " → 都是停车后起步转弯")
          + ("（写入）" if "target_mph" in row else ""))
  allv = [i["entry_mph"] for i in turns if i["entry_mph"] >= MOVING_TURN_MPH]
  if allv:
    print(f"行进中转弯 {len(allv)} 次：入弯速度中位数 {statistics.median(allv):.1f} mph，低于 14 mph 的占 "
          f"{100 * sum(v < 14 for v in allv) / len(allv):.0f}%；写入 {len(rows)} 个路口")
  if out:
    with open(out, "w", encoding="utf-8") as f:
      json.dump({"version": 1, "turns": rows}, f, ensure_ascii=False, indent=1)
    print(f"写入 {out}（含坐标，只放本地）")


# ---------------------------------------------------------------- csc
def cmd_csc(drives):
  for d in drives:
    st = State()
    n = configured = training = applied = controlling = 0
    progress = []
    reasons = collections.Counter()
    applied_at = []
    last_applied = False
    for t, which, ev in events(d):
      if which != "slcState":
        st.feed(t, which, ev)
        continue
      c = ev.slcState.curve
      n += 1
      configured += c.configured
      training += c.training
      if c.calibrationProgress:
        progress.append(c.calibrationProgress)
      if c.applied:
        applied += 1
        if not last_applied:
          applied_at.append(f"rt{t:.0f}@{c.ceilingMps / MPH:.0f}mph")
      controlling += c.controlling
      last_applied = c.applied
      if c.reason:
        reasons[c.reason] += 1
    if n == 0:
      print(f"{drive_name(d)[:8]}: 没有 slcState")
      continue
    prog = f"{min(progress):.0f}→{max(progress):.0f}%" if progress else "-"
    print(f"{drive_name(d)[:8]}: 开启 {100 * configured / n:3.0f}%  学习中 {100 * training / n:3.0f}%  进度 {prog:9s} "
          f"限速生效 {applied / 2:5.0f}s（{len(applied_at)} 次）  原因 {dict(reasons.most_common(3))}")
    if applied_at:
      print(f"        生效：{', '.join(applied_at[:8])}")


def main(argv):
  if len(argv) < 2 or argv[0] not in ("pedals", "spots", "turns", "csc"):
    print(__doc__)
    return 1
  out = None
  if "--out" in argv:
    i = argv.index("--out")
    out = argv[i + 1]
    argv = argv[:i] + argv[i + 2:]
  cmd, drives = argv[0], argv[1:]
  {"pedals": lambda: cmd_pedals(drives), "spots": lambda: cmd_spots(drives, out),
   "turns": lambda: cmd_turns(drives, out), "csc": lambda: cmd_csc(drives)}[cmd]()
  return 0


if __name__ == "__main__":
  sys.exit(main(sys.argv[1:]))
