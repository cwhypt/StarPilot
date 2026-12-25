"""Lane changes toward a road edge just past the lane line (drive 0000000b: median, curb strike)."""
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from openpilot.cereal import log
from openpilot.selfdrive.controls.lib.desire_helper import DesireHelper
from openpilot.selfdrive.modeld.constants import ModelConstants
from openpilot.starpilot.lateral.adjacent_lane_evidence import (
  ROAD_EDGE_GUIDED_MIN_CLEARANCE_M, ROAD_EDGE_MIN_CLEARANCE_M, adjacent_lane_available, road_edge_too_close,
)
from openpilot.starpilot.lateral.lane_change_preferences import LaneChangePolicy

LCS = log.LaneChangeState


def line(y):
  return SimpleNamespace(x=list(ModelConstants.X_IDXS), y=[y] * ModelConstants.IDX_N)


def model(left_edge=-6.2, right_edge=6.2):
  return SimpleNamespace(laneLines=[line(-5.5), line(-1.8), line(1.8), line(5.5)],
                         laneLineProbs=[0.95, 0.95, 0.95, 0.95], laneLineStds=[0.1] * 4,
                         roadEdges=[line(left_edge), line(right_edge)], roadEdgeStds=[0.5] * 2)


def test_recorded_clearances():
  # drive b bad starts: 0.92 / 1.35 / 0.79 m. drive d good starts: 3.56 / 5.49 / 7.05 m.
  for clearance in (0.54, 0.79, 0.92, 1.35, 1.72):
    assert road_edge_too_close(model(left_edge=-1.8 - clearance), -1)
    assert road_edge_too_close(model(right_edge=1.8 + clearance), 1)
  for clearance in (3.56, 5.49, 7.05):
    assert not road_edge_too_close(model(left_edge=-1.8 - clearance), -1)
    assert not road_edge_too_close(model(right_edge=1.8 + clearance), 1)


def test_only_the_signaled_side_matters():
  frame = model(left_edge=-2.5)
  assert road_edge_too_close(frame, -1)
  assert not road_edge_too_close(frame, 1)
  assert not road_edge_too_close(frame, 0)


def test_bad_model_data_does_not_block():
  frame = model(left_edge=-2.5)
  frame.roadEdges[0].y[3] = float("nan")
  assert not road_edge_too_close(frame, -1)
  frame = model(left_edge=-2.5)
  frame.roadEdges.pop()
  assert not road_edge_too_close(frame, -1)


def test_auto_evidence_refuses_close_edge_with_zero_minimum_width():
  assert adjacent_lane_available(model(), -1, 0.0)
  assert not adjacent_lane_available(model(left_edge=-1.8 - (ROAD_EDGE_MIN_CLEARANCE_M - 0.1)), -1, 0.0)


def carstate(*, left=True, torque=0., pressed=False):
  return SimpleNamespace(vEgo=15., leftBlinker=left, rightBlinker=False, steeringPressed=pressed,
                         steeringTorque=torque, leftBlindspot=False, rightBlindspot=False)


def run(dh, cs, steps, **kw):
  for _ in range(steps):
    dh.update(cs, True, 0.5, **kw)


def test_driver_nudge_is_held_while_edge_is_close_then_allowed():
  dh = DesireHelper(LaneChangePolicy())
  run(dh, carstate(), 2)
  assert dh.lane_change_state == LCS.preLaneChange
  run(dh, carstate(torque=150., pressed=True), 5, road_edge_blocked=True)
  assert dh.lane_change_state == LCS.preLaneChange
  assert dh.auto_status == "roadEdgeBlocked"
  run(dh, carstate(torque=150., pressed=True), 1, road_edge_blocked=False)
  assert dh.lane_change_state == LCS.laneChangeStarting


def test_auto_lane_change_is_held_while_edge_is_close():
  dh = DesireHelper(LaneChangePolicy(auto_lane_change=True, auto_delay_s=0.0))
  run(dh, carstate(), 1, auto_evidence=True, engaged=True)
  run(dh, carstate(), 30, auto_evidence=True, engaged=True, road_edge_blocked=True)
  assert dh.lane_change_state == LCS.preLaneChange
  run(dh, carstate(), 2, auto_evidence=True, engaged=True)
  assert dh.lane_change_state == LCS.laneChangeStarting


def test_guided_threshold_admits_new_turn_lane_but_not_recorded_curbs():
  from openpilot.starpilot.lateral.adjacent_lane_evidence import ROAD_EDGE_GUIDED_MIN_CLEARANCE_M as GUIDED
  # 0000001e rt951-955: ramp add-lane to a right-turn pocket read 1.9-2.6 m most frames
  for clearance in (1.9, 2.0, 2.3):
    assert road_edge_too_close(model(right_edge=1.8 + clearance), 1)
    assert not road_edge_too_close(model(right_edge=1.8 + clearance), 1, GUIDED)
  # guided curbs/walls 00000013 rt343-351 and 00000014 rt970-977, and drive b medians, stay refused
  for clearance in (0.2, 0.4, 0.7, 1.0, 1.4, 1.72):
    assert road_edge_too_close(model(right_edge=1.8 + clearance), 1, GUIDED)


RECORDED = json.loads((Path(__file__).parent / "data/recorded_change_starts.json").read_text())


@pytest.mark.parametrize("start", RECORDED, ids=lambda s: f"{s['route'][:8]}-rt{s['rt']}")
def test_recorded_starts_beside_a_curb_are_refused_and_real_lanes_are_not(start):
  """Line and road edge of the signaled side at the frame each change started on the road."""
  frame, side = model(), start["direction"]
  frame.laneLines[1 if side == -1 else 2].y = start["line_y"]
  frame.roadEdges[0 if side == -1 else 1].y = start["edge_y"]
  assert road_edge_too_close(frame, side, ROAD_EDGE_GUIDED_MIN_CLEARANCE_M) == start["blocked"]
