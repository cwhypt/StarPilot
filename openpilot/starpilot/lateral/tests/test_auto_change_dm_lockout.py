"""No automatic lane change while driver monitoring has locked the driver out (00000009--3e75cf79c8 rt5050-5065)."""
from types import SimpleNamespace as NS

import pytest

from openpilot.starpilot.lateral.auto_lane_change import auto_trigger_engaged
from openpilot.starpilot.lateral.lane_change_preferences import LaneChangePolicy


@pytest.mark.parametrize('lockout,always_on,expected', [(False, False, True), (True, False, False), (False, True, False)])
def test_lockout_blocks_the_automatic_start(lockout, always_on, expected):
  sm = {'carControl': NS(latActive=True, enabled=False), 'driverMonitoringState': NS(lockout=lockout, alwaysOnLockout=always_on)}
  assert auto_trigger_engaged(sm, LaneChangePolicy(auto_lane_change=True), openpilot_longitudinal=True, now_mono_ns=1) is expected


def test_missing_monitoring_keeps_the_previous_behavior():
  sm = {'carControl': NS(latActive=True, enabled=True)}
  assert auto_trigger_engaged(sm, LaneChangePolicy(auto_lane_change=True), openpilot_longitudinal=True, now_mono_ns=1)
