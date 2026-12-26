from openpilot.cereal import log
from openpilot.common.constants import CV
from openpilot.common.realtime import DT_MDL
from openpilot.starpilot.lateral.lane_change_preferences import LaneChangePolicy, MINIMUM_SPEED_MPS, turn_signal_guidance_max

LaneChangeState = log.LaneChangeState
LaneChangeDirection = log.LaneChangeDirection

LANE_CHANGE_SPEED_MIN = 20 * CV.MPH_TO_MS
LANE_CHANGE_TIME_MAX = 10.
LANE_CHANGE_START_TIME = 0.5
# Blind spot during a lane change (0000001c rt538.2 left change, rt540.5 left BSM on while still 1.3 m from the
# line): abort back to the own lane until the car's center reaches the target line; past that, finishing is safer.
# The signal is often off before the change is done (25 of 46 changes on 12/24-25), so the abort must not need it:
# 0000001d--ccd2016557 rt262.8 kept changing for 2.7 s beside a car, 0.8-1.1 m from the line.
BSM_ABORT_DEBOUNCE_S = 0.2
BSM_ABORT_MIN_LINE_M = 0.3
# Once crossed, the model re-indexes its lines and the target line jumps to the far side of the new lane
# (0000002c rt352.8 -> 353.1: 0.20 -> 1.33 -> 2.71 m). A jump this large also latches the crossing.
LINE_REINDEX_JUMP_M = 1.5
# Steering this far is the driver turning (0000001c off ramp, -62..-80 deg), not a nudge confirming a lane change.
# A legitimate nudge on a bend reached -34 deg (00000013 rt157.7).
NUDGE_MAX_ANGLE_DEG = 45.
TURN_LANE_KEEP_MIN_M = 25.0  # closer than this to the turn, a matching signal is for the turn itself
# Automatic lane change delay. Lane evidence flickers for single frames while a turn pocket opens
# (00000022 rt371-373, 00000026 rt214.13); a bad frame takes time off the delay instead of restarting it.
# A blind spot, a blocked signal or disengaging still restarts it. The delay itself is not shortened for
# navigation-guided turns: in 00000022 rt370.6-370.95 the evidence read good for 0.4 s while the driver had just
# steered into the leftmost turn lane, so a 0.2-0.35 s delay would have started a change toward the median curb.

class DesireHelper:
  def __init__(self, policy: LaneChangePolicy | None = None):
    self.policy = policy if policy is not None else LaneChangePolicy()
    self.lane_change_state = LaneChangeState.off
    self.lane_change_direction = LaneChangeDirection.none
    self.lane_change_timer = 0.0
    self.prev_one_blinker = False
    self.lane_change_performed = False
    self.desire = log.Desire.none
    self.pre_lane_change_timer = 0.0
    self.auto_signal_blocked = False
    self.last_signal_direction = LaneChangeDirection.none
    self.auto_status = "manualRequired"
    self.blindspot_timer = 0.0
    self.line_crossed = False
    self.last_target_line_m = None
    self.bsm_aborted = False
    self.bsm_during_change = False

  @staticmethod
  def get_lane_change_direction(CS):
    return LaneChangeDirection.left if CS.leftBlinker else LaneChangeDirection.right

  def target_side(self, signal_side: int) -> int:
    """Side whose lane line a change is heading for (-1 left, 1 right, 0 none): the running change's own side, which
    outlives the signal; otherwise the signaled side."""
    if self.lane_change_state == LaneChangeState.laneChangeStarting:
      return -1 if self.lane_change_direction == LaneChangeDirection.left else 1
    return signal_side

  def lane_change_speed(self, navigation_guiding=False):
    return max(MINIMUM_SPEED_MPS, self.policy.minimum_speed_mps,
               turn_signal_guidance_max(navigation_guiding) if self.policy.turn_signal_guidance else 0.0)

  def waiting_for_lane(self, carstate, navigation_guiding=False):
    """A signal is up above lane-change speed and a lane change has not started or is still waiting for its lane."""
    return (self.policy.enabled and carstate.vEgo >= self.lane_change_speed(navigation_guiding) and
            carstate.leftBlinker != carstate.rightBlinker and
            (self.lane_change_state == LaneChangeState.preLaneChange or
             (self.lane_change_state == LaneChangeState.off and not self.prev_one_blinker)))

  def update(self, carstate, lateral_active, lane_change_prob, *, auto_evidence=False, engaged=False, navigation_turn=False,
             road_edge_blocked=False, navigation_guiding=False, target_line_m=None, turn_distance_m=None, route_turn=False):
    """target_line_m: lateral distance from the car's center to the lane line on the lane-change side (None: unknown)."""
    v_ego = carstate.vEgo
    one_blinker = carstate.leftBlinker != carstate.rightBlinker
    if not carstate.leftBlinker and not carstate.rightBlinker:
      self.lane_change_performed = False
      self.auto_signal_blocked = False
    signal_direction = self.get_lane_change_direction(carstate) if one_blinker else LaneChangeDirection.none
    if self.policy.auto_lane_change and (carstate.leftBlinker or carstate.rightBlinker) and (
      not one_blinker or not lateral_active or not engaged or
      (self.last_signal_direction not in (LaneChangeDirection.none, signal_direction))):
      self.auto_signal_blocked = True
    self.last_signal_direction = signal_direction
    self.auto_status = "manualRequired"
    self.bsm_aborted = False
    self.bsm_during_change = False
    below_lane_change_speed = v_ego < self.lane_change_speed(navigation_guiding)

    if not self.policy.enabled or not lateral_active or below_lane_change_speed or self.lane_change_timer > LANE_CHANGE_TIME_MAX:
      self.lane_change_state = LaneChangeState.off
      self.lane_change_direction = LaneChangeDirection.none
      self.lane_change_timer = 0.0
      self.pre_lane_change_timer = 0.0
    else:
      # A lane change already waiting on a turn lane that has just opened (lane evidence building) is not
      # cancelled by reaching the turn window, as long as the turn is still TURN_LANE_KEEP_MIN_M ahead
      # (00000026 rt214.7, 00000024 rt199.3: right-turn lanes opening ~40 m before the turn).
      keep_waiting = (self.lane_change_state == LaneChangeState.preLaneChange and not road_edge_blocked and
                      (auto_evidence or self.pre_lane_change_timer > 0.0) and turn_distance_m is not None and
                      turn_distance_m >= TURN_LANE_KEEP_MIN_M)
      if navigation_turn and self.lane_change_state == LaneChangeState.preLaneChange and not keep_waiting:
        self.lane_change_state = LaneChangeState.off
        self.lane_change_direction = LaneChangeDirection.none
        self.pre_lane_change_timer = 0.0
      if (self.lane_change_state == LaneChangeState.off and one_blinker and not self.prev_one_blinker and
          not below_lane_change_speed and (route_turn or not navigation_turn) and not (self.policy.one_per_signal and self.lane_change_performed)):
        self.lane_change_state = LaneChangeState.preLaneChange
        self.lane_change_timer = 0.0
        self.pre_lane_change_timer = 0.0
        # Initialize lane change direction to prevent UI alert flicker
        self.lane_change_direction = self.get_lane_change_direction(carstate)

      elif self.lane_change_state == LaneChangeState.preLaneChange:
        # Update lane change direction
        self.lane_change_direction = self.get_lane_change_direction(carstate)

        torque_applied = carstate.steeringPressed and abs(getattr(carstate, 'steeringAngleDeg', 0.)) <= NUDGE_MAX_ANGLE_DEG and \
                         ((carstate.steeringTorque > 0 and self.lane_change_direction == LaneChangeDirection.left) or
                          (carstate.steeringTorque < 0 and self.lane_change_direction == LaneChangeDirection.right))

        blindspot_detected = ((carstate.leftBlindspot and self.lane_change_direction == LaneChangeDirection.left) or
                              (carstate.rightBlindspot and self.lane_change_direction == LaneChangeDirection.right))
        # road_edge_blocked is for the signaled side: a median/curb right past the line is not a lane
        if road_edge_blocked:
          auto_evidence = False
        if not (self.policy.auto_lane_change and engaged) or blindspot_detected or self.auto_signal_blocked:
          self.pre_lane_change_timer = 0.0
        elif not auto_evidence:
          self.pre_lane_change_timer = max(0.0, self.pre_lane_change_timer - DT_MDL)
        else:
          self.pre_lane_change_timer += DT_MDL
        # Not while the wheel is turned for a turn: 0000002a rt259.75 started at -187 deg in a right turn,
        # 0000002d rt1068.3 at 51 deg. The timer keeps running, so a lane change can follow the turn.
        turning = abs(getattr(carstate, 'steeringAngleDeg', 0.)) > NUDGE_MAX_ANGLE_DEG
        auto_ready = (self.policy.auto_lane_change and engaged and auto_evidence and not self.auto_signal_blocked and
                      not turning and self.pre_lane_change_timer >= self.policy.auto_delay_s - 1e-6)
        if blindspot_detected:
          self.auto_status = "blindspotBlocked"
        elif road_edge_blocked:
          self.auto_status = "roadEdgeBlocked"  # nudges are refused too (below), unlike laneUnavailable
        elif self.policy.auto_lane_change and engaged:
          self.auto_status = "waitingForDelay" if auto_evidence and not self.auto_signal_blocked else "laneUnavailable"

        if not one_blinker or below_lane_change_speed:
          self.lane_change_state = LaneChangeState.off
          self.lane_change_direction = LaneChangeDirection.none
          self.lane_change_timer = 0.0
          self.pre_lane_change_timer = 0.0
        elif (torque_applied or auto_ready) and not blindspot_detected and not road_edge_blocked and not (self.policy.one_per_signal and self.lane_change_performed):
          self.lane_change_state = LaneChangeState.laneChangeStarting
          self.lane_change_timer = 0.0
          self.pre_lane_change_timer = 0.0
          self.blindspot_timer = 0.0
          self.line_crossed = False
          self.last_target_line_m = None
          if self.policy.one_per_signal:
            self.lane_change_performed = True

      elif self.lane_change_state == LaneChangeState.laneChangeStarting:
        self.lane_change_timer += DT_MDL
        # The target line jumps to the far side once crossed, so crossing is latched.
        if target_line_m is not None:
          if target_line_m < BSM_ABORT_MIN_LINE_M or (self.last_target_line_m is not None and
                                                    target_line_m - self.last_target_line_m > LINE_REINDEX_JUMP_M):
            self.line_crossed = True
          self.last_target_line_m = target_line_m
        target_blindspot = ((carstate.leftBlindspot and self.lane_change_direction == LaneChangeDirection.left) or
                            (carstate.rightBlindspot and self.lane_change_direction == LaneChangeDirection.right))
        self.blindspot_timer = self.blindspot_timer + DT_MDL if target_blindspot else 0.0
        self.bsm_during_change = target_blindspot

        if (self.blindspot_timer >= BSM_ABORT_DEBOUNCE_S - 1e-6 and not self.line_crossed and
            target_line_m is not None):
          # Desire none returns the car to its lane. With the signal still on that way it waits in preLaneChange: the
          # blind spot holds the restart, and a clear one restarts after the normal automatic delay or a nudge.
          # Without the signal the change is over.
          if one_blinker:
            self.lane_change_state = LaneChangeState.preLaneChange
            self.lane_change_direction = self.get_lane_change_direction(carstate)
          else:
            self.lane_change_state = LaneChangeState.off
            self.lane_change_direction = LaneChangeDirection.none
          self.lane_change_timer = 0.0
          self.pre_lane_change_timer = 0.0
          self.blindspot_timer = 0.0
          self.lane_change_performed = False
          self.bsm_aborted = True
        elif lane_change_prob < 0.02 and self.lane_change_timer >= LANE_CHANGE_START_TIME:
          self.lane_change_timer = 0.0
          if one_blinker and not route_turn and not navigation_turn and not (self.policy.one_per_signal and self.lane_change_performed):
            self.lane_change_state = LaneChangeState.preLaneChange
            self.lane_change_direction = self.get_lane_change_direction(carstate)
          else:
            self.lane_change_state = LaneChangeState.off
            self.lane_change_direction = LaneChangeDirection.none

    self.prev_one_blinker = one_blinker and lateral_active

    self.desire = log.Desire.none
    if self.lane_change_state == LaneChangeState.laneChangeStarting:
      if self.lane_change_direction == LaneChangeDirection.left:
        self.desire = log.Desire.laneChangeLeft
      elif self.lane_change_direction == LaneChangeDirection.right:
        self.desire = log.Desire.laneChangeRight
