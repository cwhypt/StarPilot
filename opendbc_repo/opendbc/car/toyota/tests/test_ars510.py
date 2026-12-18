from math import isfinite, isnan

import pytest

from opendbc.can import CANPacker
from opendbc.car import gen_empty_fingerprint, structs
from opendbc.car.toyota.ars510_acc_target import LAT_CHECK, RadarInterface as AccRadarInterface, RADAR_DBC
from opendbc.car.toyota.interface import CarInterface
from opendbc.car.toyota.radar_interface import RadarInterface
from opendbc.car.toyota.values import ARS510_RADAR_CAR, CAR, ToyotaFlags


def test_every_radar_acc_car_has_the_continental_radar():
  # same rule as commaai/opendbc#3860: every radar-ACC Toyota (RAV4 2022-25, C-HR, Yaris) carries the ARS510
  assert ARS510_RADAR_CAR == {CAR.TOYOTA_RAV4_TSS2_2022, CAR.TOYOTA_RAV4_TSS2_2023, CAR.TOYOTA_CHR_TSS2, CAR.TOYOTA_YARIS}


@pytest.mark.parametrize('candidate', list(CAR))
@pytest.mark.parametrize('alpha_long,can_filter', [(False, False), (True, False), (True, True)])
def test_factory_selects_only_live_supported_continental_radar(candidate, alpha_long, can_filter):
  fingerprint = gen_empty_fingerprint()
  if can_filter:
    fingerprint[0][0x2AA] = 8
  cp = CarInterface.get_params(candidate, fingerprint, [], alpha_long, False, False)
  if candidate in ARS510_RADAR_CAR:
    # with or without alpha long's radar disable: the disable leaves the radar bus running
    assert cp.flags & ToyotaFlags.ARS510_RADAR, 'AUTOMATIC_CONTINENTAL_RADAR'
    assert not cp.radarUnavailable
    assert isinstance(RadarInterface(cp).ars510, AccRadarInterface)
  else:
    assert not cp.flags & ToyotaFlags.ARS510_RADAR


def with_check_byte(frame):
  """ACC_TARGET_2 with the radar's check byte in byte 0, as every recorded frame has (LAT_DIST not wrapped)."""
  crc = 0xFE
  for i, column in enumerate(LAT_CHECK):
    crc ^= column if frame[1 + i // 8] >> (7 - i % 8) & 1 else 0
  return bytes([crc]) + frame[1:]


def acc_frames(packer, counter, cycle, present=True, distance=35, relative_speed=-2, target_id=3, relative_accel=-1.5):
  """ACC_TARGET_1-3 as the radar sends them; ACC_TARGET_2 carries its check byte, as every recorded frame does."""
  return [
    (a, with_check_byte(d) if a == 0x237 else d, b)
    for a, d, b in (
      packer.make_can_msg(name, 1, values | {"COUNTER": counter % 16})
      for name, values in (
        ("ACC_TARGET_1", {"STATE": 5 if present else 1, "TARGET_ID": target_id, "REL_SPEED": relative_speed,
                           "REL_ACCEL": relative_accel}),
        ("ACC_TARGET_2", {"PRESENT": int(present), "LONG_DIST": distance, "LAT_DIST": 0.25}),
        ("ACC_TARGET_3", {"TIMESTAMP": cycle}),
      )
    )
  ]


def test_acc_target_decodes_one_lead_once_per_cycle_and_clears_no_target():
  radar = AccRadarInterface(structs.CarParams())
  packer = CANPacker(RADAR_DBC)
  results = []
  for i in range(30):
    results.append(radar.update([(1_000_000_000 + i * 20_000_000, acc_frames(packer, i, 60000 * (1 + i // 3)))]))
  reports = [result for result in results if result is not None]
  assert len(reports) == 10
  for result in reports:
    assert not result.errors.canError
    (pt,) = result.points
    assert pt.trackId == reports[0].points[0].trackId
    assert (pt.dRel, pt.yRel, pt.vRel) == pytest.approx((35, 0.25, -2))
    assert pt.deprecated.measured and isfinite(pt.vRel)
    assert pt.deprecated.aRel == pytest.approx(-1.5) and isnan(pt.deprecated.yvRel)
  ret = radar.update([(1_600_000_000, acc_frames(packer, 30, 660000, present=False))])
  assert not ret.points and not ret.errors.canError


def test_acc_target_reports_unavailable_while_the_radar_fault_flag_is_held():
  radar, packer, reports = AccRadarInterface(structs.CarParams()), CANPacker(RADAR_DBC), []
  for i in range(90):  # one set cycle at cycle 5 (power-up-like), held over cycles 10-19
    c = i // 3
    frames = acc_frames(packer, i, 60000 * (1 + c)) + [packer.make_can_msg("EVENT_STATE", 1, {"RADAR_FAULT": int(c == 5 or 10 <= c < 20)})]
    ret = radar.update([(1_000_000_000 + i * 20_000_000, frames)])
    if ret is not None:
      reports.append((c, ret))
  assert not any(r.errors.radarUnavailableTemporary for c, r in reports if c < 10)
  held = [r for c, r in reports if 11 <= c < 20]
  assert held and all(r.errors.radarUnavailableTemporary and not r.points for r in held)
  assert all(r.points and not r.errors.radarUnavailableTemporary for c, r in reports if c >= 21)


def test_acc_target_unwraps_a_wrapped_lateral_distance():
  # A recorded ACC_TARGET_2 whose check byte carries the hidden 13th lateral bit: LAT_DIST reads -19.70 m, the target is
  # 21.26 m to the left.
  packer = CANPacker(RADAR_DBC)
  wrapped = (0x237, bytes.fromhex("AD026580F2E8C550"), 1)
  present = (0x235, bytes.fromhex("EA056C81CBDFAA1B"), 1)
  radar, reports = AccRadarInterface(structs.CarParams()), []
  for i in range(1, 11):
    clock = packer.make_can_msg("ACC_TARGET_3", 1, {"TIMESTAMP": 60000 * i})
    ret = radar.update([(1_000_000_000 + i * 60_000_000, [present, wrapped, clock])])
    if ret is not None and ret.points:
      reports.append(ret)
  (pt,) = reports[-1].points
  assert pt.yRel == pytest.approx(-19.70 + 40.96)


def test_acc_target_decodes_captured_rav4_hybrid_frame_bank():
  # Stock RAV4 Hybrid 2022 route 2475fb3eb2ffcc2e/2022-04-29--12-46-23, segment 0.
  frames = [(0x235, bytes.fromhex("af4563802b24040e"), 1), (0x237, bytes.fromhex("ff404cc3c10a9550"), 1), (0x239, bytes.fromhex("2a464008061677c8"), 1)]
  radar = AccRadarInterface(structs.CarParams())
  ret = radar.update([(1_000_000_000, frames)])
  (pt,) = ret.points
  assert not ret.errors.canError
  assert radar.rcp.vl["ACC_TARGET_1"]["TARGET_ID"] == 14
  assert (pt.dRel, pt.yRel, pt.vRel) == pytest.approx((3.825, 1.68, 0.125))


@pytest.mark.parametrize("bus,length", [(1, 7), (1, 9), (0, 8), (2, 8), (129, 8)])
def test_acc_target_ignores_malformed_frames_and_non_native_copies(bus, length):
  radar = AccRadarInterface(structs.CarParams())
  frames = [(addr, bytes(length), bus) for addr in (0x235, 0x237, 0x239)]
  assert radar.update([(1_000_000_000, frames)]) is None
  assert radar.last_record_t is None


@pytest.mark.parametrize("silent_clock", [False, True])
def test_acc_target_reports_silence_or_a_stuck_clock_without_stale_points(silent_clock):
  radar = AccRadarInterface(structs.CarParams())
  packer = CANPacker(RADAR_DBC)
  assert radar.update([(1_000_000_000, acc_frames(packer, 0, 60000))]).points
  outputs = []
  for i in range(1, 51):
    frames = acc_frames(packer, i, 60000) if silent_clock else []
    outputs.append(radar.update([(1_000_000_000 + i * 20_000_000, frames)]))
  assert any(r is not None and r.errors.radarUnavailableTemporary and not r.points for r in outputs)


def test_rav4_startup_wait_does_not_stall_live_tracks():
  CP = CarInterface.get_params(CAR.TOYOTA_RAV4_TSS2_2023, gen_empty_fingerprint(), [], False, False, False)
  radar = RadarInterface(CP)
  outputs = [radar.update([(1_000_000_000 + i * 10_000_000, [])]) for i in range(700)]
  assert sum(r is not None for r in outputs) == 140
  assert all(not r.points and not r.errors.radarUnavailableTemporary for r in outputs if r is not None)


def test_acc_target_reports_unavailable_while_the_fault_flag_is_held():
  # EVENT_STATE RADAR_FAULT: one set cycle (power-up) is ignored, two or more report radarUnavailableTemporary
  radar = AccRadarInterface(structs.CarParams())
  packer = CANPacker(RADAR_DBC)
  reports = []
  for i, fault in enumerate((True, False, True, True, True, False)):
    frames = [packer.make_can_msg("EVENT_STATE", 1, {"RADAR_FAULT": int(fault)})] + acc_frames(packer, i, 60000 * (i + 1))
    ret = radar.update([(1_000_000_000 + i * 60_000_000, frames)])
    reports.append((ret.errors.radarUnavailableTemporary, len(ret.points)))
  assert reports == [(False, 1), (False, 1), (False, 1), (True, 0), (True, 0), (False, 1)]


@pytest.mark.parametrize('candidate', sorted(ARS510_RADAR_CAR))
def test_pcs_alarm_sets_stock_fcw_on_ars510_cars(candidate):
  from opendbc.can import CANParser
  from opendbc.car import Bus
  from opendbc.car.toyota.carstate import CarState
  cp = CarInterface.get_params(candidate, gen_empty_fingerprint(), [], True, False, False)
  cs = CarState(cp)
  parsers = CarState.get_can_parsers(cp)
  radar = parsers[Bus.radar]
  assert isinstance(radar, CANParser) and radar.bus == 1
  packer = CANPacker(RADAR_DBC)
  seen = []
  for i, values in enumerate(({"PCS_ALARM": 1, "POWER_UP": 255}, {"PCS_ALARM": 0}, {"PCS_ALARM": 1})):
    radar.update([(1_000_000_000 + i * 100_000_000, [packer.make_can_msg("PCS_STATE", 1, values)])])
    seen.append(cs.update(parsers).stockFcw)
  assert seen == [False, False, True] and radar.can_valid and not radar.bus_timeout
  for tick in range(1, 51):
    radar.update([(1_200_000_000 + tick * 10_000_000, [])])
    assert cs.update(parsers).stockFcw == (tick < 50)


def test_acc_target_track_ids_are_not_reused():
  # the radar reuses its 6-bit TARGET_ID: 7, no target, 7 again and then 9 are three different tracks
  radar = AccRadarInterface(structs.CarParams())
  packer = CANPacker(RADAR_DBC)
  ids = []
  for k, (present, target_id) in enumerate([(True, 7)] * 3 + [(False, 7)] * 2 + [(True, 7)] * 3 + [(True, 9)] * 2):
    for j in range(3):
      i = 3 * k + j
      ret = radar.update([(1_000_000_000 + i * 20_000_000, acc_frames(packer, i, 60000 * (k + 1), present=present, target_id=target_id))])
      if ret is not None and not ret.errors.radarUnavailableTemporary:
        ids.append(ret.points[0].trackId if ret.points else None)
  a, b, c = ids[0], ids[5], ids[8]
  assert ids == [a] * 3 + [None] * 2 + [b] * 3 + [c] * 2 and len({a, b, c}) == 3


def test_acc_target_waits_for_the_cycles_own_position_frame():
  # the clock advances but this cycle's ACC_TARGET_2 is missing: no report pairing the new target with the old position
  radar = AccRadarInterface(structs.CarParams())
  packer = CANPacker(RADAR_DBC)
  for i in range(5):
    radar.update([(1_000_000_000 + i * 20_000_000, acc_frames(packer, i, 60000 * (1 + i // 3), distance=40))])
  # A leftover position from the preceding repeat cannot satisfy the new cycle.
  previous_position = [f for f in acc_frames(packer, 5, 120000, distance=40) if f[0] == 0x237]
  assert radar.update([(1_100_000_000, previous_position)]) is None
  frames = [f for f in acc_frames(packer, 6, 180000, distance=20, target_id=9) if f[0] != 0x237]
  first = radar.update([(1_120_000_000, frames)])
  assert first is None or not first.points
  ret = radar.update([(1_140_000_000, acc_frames(packer, 7, 180000, distance=20, target_id=9))])
  (pt,) = ret.points
  assert pt.dRel == pytest.approx(20)


def advisory_radar():
  """The Alpha Long receiver: DISABLE_RADAR set and ARS510_RADAR on (advisory: vision-only fallback)."""
  CP = structs.CarParams()
  CP.flags = int(ToyotaFlags.DISABLE_RADAR | ToyotaFlags.ARS510_RADAR)
  return AccRadarInterface(CP)


@pytest.mark.parametrize("silent_clock", [False, True])
def test_alpha_long_drops_to_vision_only_when_the_radar_goes_silent(silent_clock):
  radar, packer = advisory_radar(), CANPacker(RADAR_DBC)
  assert radar.update([(1_000_000_000, acc_frames(packer, 0, 60000))]).points
  outputs = []
  for i in range(1, 51):
    frames = acc_frames(packer, i, 60000) if silent_clock else []
    outputs.append(radar.update([(1_000_000_000 + i * 20_000_000, frames)]))
  reports = [r for r in outputs if r is not None]
  # keeps publishing (radard and selfdrived see a live radarTracks), but with no points and no error to soft disable on
  assert reports and all(not r.points and not any(r.errors.to_dict().values()) for r in reports)
  assert radar.degraded_reason == "silent"
  # the radar comes back: points again, degraded state cleared
  ret = radar.update([(2_100_000_000, acc_frames(packer, 51, 120000))])
  assert ret.points and not any(ret.errors.to_dict().values()) and radar.degraded_reason is None


def test_alpha_long_drops_to_vision_only_while_the_radar_fault_flag_is_held():
  radar, packer, reports = advisory_radar(), CANPacker(RADAR_DBC), []
  for i in range(90):
    c = i // 3
    frames = acc_frames(packer, i, 60000 * (1 + c)) + [packer.make_can_msg("EVENT_STATE", 1, {"RADAR_FAULT": int(10 <= c < 20)})]
    ret = radar.update([(1_000_000_000 + i * 20_000_000, frames)])
    if ret is not None:
      reports.append((c, ret))
  assert not any(any(r.errors.to_dict().values()) for _, r in reports)
  held = [r for c, r in reports if 11 <= c < 20]
  assert held and all(not r.points for r in held)
  assert all(r.points for c, r in reports if c >= 21)


def test_alpha_long_never_reports_can_error(monkeypatch):
  radar, packer = advisory_radar(), CANPacker(RADAR_DBC)
  radar.update([(1_000_000_000, acc_frames(packer, 0, 60000))])
  monkeypatch.setattr(type(radar.rcp), "can_valid", property(lambda self: False))
  ret = radar.update([(1_060_000_000, acc_frames(packer, 1, 120000))])
  assert ret is not None and not ret.points and not ret.errors.canError
  assert radar.degraded_reason == "can_invalid"


def test_stock_receiver_still_reports_radar_errors():
  # Without DISABLE_RADAR (stock long or a radar CAN filter) 7.0's behaviour is unchanged: errors still reach selfdrived.
  CP = structs.CarParams()
  CP.flags = int(ToyotaFlags.ARS510_RADAR)
  radar, packer = AccRadarInterface(CP), CANPacker(RADAR_DBC)
  assert not radar.advisory
  radar.update([(1_000_000_000, acc_frames(packer, 0, 60000))])
  outputs = [radar.update([(1_000_000_000 + i * 20_000_000, [])]) for i in range(1, 51)]
  assert any(r is not None and r.errors.radarUnavailableTemporary for r in outputs)
