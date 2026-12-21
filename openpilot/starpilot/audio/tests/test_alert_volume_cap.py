import pytest

from openpilot.starpilot.audio import alert_volume


def test_critical_cap_is_half_amplitude():
  assert alert_volume.CRITICAL_GAIN_CAP == 0.5
  assert alert_volume.cap_critical_gain(1.0) == 0.5
  assert alert_volume.cap_critical_gain(0.3) == 0.3


def test_critical_cap_applies_to_ramped_warning_and_critical_max(monkeypatch):
  from openpilot.selfdrive.ui import soundd
  assert soundd.cap_critical_gain is alert_volume.cap_critical_gain
  # the ramp target stays 1.0; only the output gain is limited
  assert soundd.MAX_VOLUME == 1.0
  assert alert_volume.cap_critical_gain(soundd.MAX_VOLUME) == pytest.approx(0.5)
