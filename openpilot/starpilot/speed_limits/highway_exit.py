"""Navigation-confirmed freeway exits for SLC.

A held pedal speed (SLCOverrideMode "Hold the speed you reached") belongs to the freeway. Vision and dashboard
limits misread low on freeways (0000001c: 40 at 63 mph; 0000001e: 65/55 flicker), so a lower limit alone cannot end
the hold. Navigation can: an "off ramp" step that completes, followed only by ramp forks, and then a surface-street
step (turn/arrive/end of road) means the car has left the freeway (0000001c rt750, 0000001e rt932.6).

Navigation also advances when an exit is passed without taking it (0000002d rt925.6: still 52-75 mph for 40 s,
then a reroute), so the exit is only confirmed once the car slows below 40 mph within 30 s. Every real exit on
record got there within 10-20 s (1c, 1e, 2a, 2c, 2d rt973.4, 2f, 10, 13).
"""

RAMP_CHAIN = ('off ramp', 'fork')
FREEWAY_AGAIN = ('merge', 'on ramp')
COMPLETE_M = 150.
NEW_STEP_JUMP_M = 50.
CONFIRM_BELOW_MPS = 40 * 0.44704
CONFIRM_WINDOW_S = 30.


class HighwayExit:
  def __init__(self):
    self.last: tuple[str, str, float] | None = None
    self.on_exit_ramp = False
    self.pending_until_s: float | None = None

  def update(self, nav, v_ego: float = 0., now_s: float = 0.) -> bool:
    """Feed the guiding navigation state (or None), speed and a monotonic time. True once, when a navigation exit
    is confirmed by the car slowing below 40 mph within 30 s."""
    if self._step(nav):
      self.pending_until_s = now_s + CONFIRM_WINDOW_S
    if self.pending_until_s is None:
      return False
    if now_s > self.pending_until_s:
      self.pending_until_s = None
      return False
    if v_ego < CONFIRM_BELOW_MPS:
      self.pending_until_s = None
      return True
    return False

  def _step(self, nav) -> bool:
    if nav is None:
      return False
    try:
      instruction = nav.instruction
      step = (str(instruction.maneuverType), str(instruction.maneuverModifier), float(instruction.distanceMeters))
    except (AttributeError, TypeError, ValueError):
      return False
    last, self.last = self.last, step
    if last is None:
      return False
    new_step = step[:2] != last[:2] or step[2] > last[2] + NEW_STEP_JUMP_M
    if not new_step:
      return False
    completed = last[2] < COMPLETE_M
    if not completed:
      self.on_exit_ramp = False  # rerouted or skipped: the previous step was not driven
      return False
    if last[0] == 'off ramp':
      self.on_exit_ramp = True
    if not self.on_exit_ramp:
      return False
    if step[0] in RAMP_CHAIN:
      return False
    self.on_exit_ramp = False
    return step[0] not in FREEWAY_AGAIN
