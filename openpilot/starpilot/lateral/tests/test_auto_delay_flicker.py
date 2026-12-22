"""Automatic lane change delay: single-frame evidence flicker is tolerated."""
from types import SimpleNamespace

from openpilot.cereal import log
from openpilot.selfdrive.controls.lib.desire_helper import DesireHelper
from openpilot.starpilot.lateral.lane_change_preferences import LaneChangePolicy

LCS = log.LaneChangeState


def cs(**kw):
  base = dict(vEgo=12., leftBlinker=True, rightBlinker=False, steeringPressed=False, steeringTorque=0.,
              steeringAngleDeg=0., leftBlindspot=False, rightBlindspot=False)
  base.update(kw)
  return SimpleNamespace(**base)


def helper(delay=0.5):
  dh = DesireHelper(LaneChangePolicy(auto_lane_change=True, auto_delay_s=delay))
  dh.update(cs(), True, 0.5, auto_evidence=True, engaged=True)
  assert dh.lane_change_state == LCS.preLaneChange
  return dh


def feed(dh, pattern, **kw):
  """pattern: string of '1' (evidence) / '0' (none) / 'e' (road edge) / 'b' (blind spot), one per 50 ms frame."""
  for i, c in enumerate(pattern):
    dh.update(cs(leftBlindspot=c == 'b'), True, 0.5, auto_evidence=c == '1', engaged=True, road_edge_blocked=c == 'e', **kw)
    if dh.lane_change_state == LCS.laneChangeStarting:
      return i
  return None


def test_single_frame_flicker_no_longer_restarts_the_delay():
  # 00000026 rt214.03-214.68: evidence, one bad frame, evidence again; the old reset missed by a frame
  assert feed(helper(), '11' + '0' + '111111111') == 11


def test_edge_flicker_is_tolerated_like_missing_evidence():
  assert feed(helper(), '111' + 'e' + '11111111') == 11


def test_consistently_missing_lane_never_starts():
  # curbs/medians (0b, 0f, 013, 014) read bad on nearly every frame
  assert feed(helper(), '0' * 60) is None
  assert feed(helper(), ('e' * 3 + '1') * 15) is None


def test_bad_frames_take_time_off():
  # 4 good, 4 bad leaves ~0: needs the full delay again
  assert feed(helper(), '1111' + '0000' + '1111111111') == 17


def test_blind_spot_still_restarts_the_delay():
  assert feed(helper(), '11111111' + 'b' + '1111') is None


def test_recorded_00000022_short_evidence_beside_the_median_does_not_start():
  # rt370.55: evidence 370.6-370.95 (0.4 s) as the car enters the leftmost turn lane, then laneUnavailable/
  # roadEdgeBlocked beside the median curb; the change must not start in the first 0.4 s window
  assert feed(helper(), '1' * 8 + '0' * 4 + 'e' * 6 + '0e0e0e' + '0' * 8 + '1' * 10) == 41
