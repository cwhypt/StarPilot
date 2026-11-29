"""A lane change waiting on a just-opened turn lane survives entering the navigation turn window
(00000026 rt214.7, 00000024 rt199.3); a fresh signal inside the window is still the turn itself."""
from types import SimpleNamespace

from openpilot.cereal import log
from openpilot.selfdrive.controls.lib.desire_helper import TURN_LANE_KEEP_MIN_M, DesireHelper
from openpilot.starpilot.lateral.lane_change_preferences import LaneChangePolicy

LCS = log.LaneChangeState


def cs(right=True):
  return SimpleNamespace(vEgo=11., leftBlinker=False, rightBlinker=right, steeringPressed=False, steeringTorque=0.,
                         steeringAngleDeg=0., leftBlindspot=False, rightBlindspot=False)


def run(dh, steps, **kw):
  for _ in range(steps):
    dh.update(cs(), True, 0.0, engaged=True, **kw)


def helper(delay=0.5):
  return DesireHelper(LaneChangePolicy(auto_lane_change=True, auto_delay_s=delay))


def test_waiting_with_lane_evidence_is_kept_and_starts():
  dh = helper()
  run(dh, 2, auto_evidence=False)                                   # signal on, turn lane not open yet
  assert dh.lane_change_state == LCS.preLaneChange
  run(dh, 2, auto_evidence=True)                                    # lane opens: delay starts
  run(dh, 1, auto_evidence=True, navigation_turn=True, turn_distance_m=40.)  # enters the turn window
  assert dh.lane_change_state == LCS.preLaneChange
  states = []
  for _ in range(20):
    run(dh, 1, auto_evidence=True, navigation_turn=True, turn_distance_m=38.)
    states.append(dh.lane_change_state)
  assert LCS.laneChangeStarting in states and LCS.off not in states[:states.index(LCS.laneChangeStarting)]


def test_without_evidence_or_too_close_it_is_cancelled_like_before():
  dh = helper()
  run(dh, 2, auto_evidence=False)
  run(dh, 1, auto_evidence=False, navigation_turn=True, turn_distance_m=40.)
  assert dh.lane_change_state == LCS.off                            # no lane opening: the signal is the turn
  dh = helper()
  run(dh, 2, auto_evidence=False)
  run(dh, 2, auto_evidence=True)
  run(dh, 1, auto_evidence=True, navigation_turn=True, turn_distance_m=TURN_LANE_KEEP_MIN_M - 1)
  assert dh.lane_change_state == LCS.off                            # at the corner: it is the turn
  dh = helper()
  run(dh, 2, auto_evidence=False)
  run(dh, 2, auto_evidence=True)
  run(dh, 1, auto_evidence=True, navigation_turn=True, turn_distance_m=40., road_edge_blocked=True)
  assert dh.lane_change_state == LCS.off                            # curb on that side
  dh = helper()
  run(dh, 2, auto_evidence=True, navigation_turn=True, turn_distance_m=40.)
  assert dh.lane_change_state == LCS.off                            # signal first inside the window: the turn


def test_distance_unknown_keeps_old_behaviour():
  dh = helper()
  run(dh, 2, auto_evidence=False)
  run(dh, 2, auto_evidence=True)
  run(dh, 1, auto_evidence=True, navigation_turn=True)
  assert dh.lane_change_state == LCS.off
