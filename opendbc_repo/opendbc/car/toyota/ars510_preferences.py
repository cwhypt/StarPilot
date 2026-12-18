"""Automatic supported-vehicle radar selection; never changes ECU or native safety permissions."""

from opendbc.car import structs
from opendbc.car.toyota.values import ARS510_RADAR_CAR, ToyotaFlags


def supported(cp):
  return bool(
    cp.brand == "toyota"
    and cp.carFingerprint in ARS510_RADAR_CAR
    and not cp.passive
    and not cp.dashcamOnly
    and not cp.notCar
    and len(cp.safetyConfigs) == 1
    and cp.safetyConfigs[0].safetyModel == structs.CarParams.SafetyModel.toyota
  )


def configure_radar(cp):
  """Select the ARS510 ACC-target receiver for every supported car, with or without Alpha Long.

  Alpha Long's UDS disable (DISABLE_RADAR) only stops the radar's car-bus (bus 0) output; the ACC target on the radar bus (bus 1)
  keeps running, so it stays a lead source. If the bus goes silent or faults, the receiver drops back to vision-only (see
  ars510_acc_target.RadarInterface.advisory) instead of raising a radar error.
  """
  if not supported(cp):
    return False
  cp.flags &= ~int(ToyotaFlags.ARS510_RADAR)
  cp.flags |= int(ToyotaFlags.ARS510_RADAR)
  cp.radarUnavailable = False
  return True


def radar_pcs_fcw(cp):
  """True when the radar's own PCS alarm (private bus) must stand in for the silenced car-bus FCW (PCS_HUD)."""
  # flag bits are per-brand: only Toyota's mean ARS510_RADAR / DISABLE_RADAR
  return bool(cp.brand == "toyota" and cp.flags & ToyotaFlags.ARS510_RADAR and cp.flags & ToyotaFlags.DISABLE_RADAR)
