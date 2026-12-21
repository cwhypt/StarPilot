import pytest


@pytest.fixture(autouse=True)
def full_critical_gain(request, monkeypatch):
  """Existing tests compare critical waveforms at unity gain; the 50% cap has its own tests (names containing critical_cap)."""
  if "critical_cap" not in request.node.name:
    from openpilot.starpilot.audio import alert_volume
    monkeypatch.setattr(alert_volume, "CRITICAL_GAIN_CAP", 1.0)
