"""Continental ARS510 ACC-target radar, one point per radar cycle.

LAT_DIST holds the low 12 bits of the radar's 13-bit lateral distance, so a target more than 20.95 m to the left (in turns
and at junctions) reads 40.96 m too far right; ACC_TARGET_2's check byte tells when, and the 40.96 m is added back.

Adapted from ds-sebastian/ars510-radar at fb5b29c2b5999f34afeb6f7ac494a73949d66c67.
Copyright (c) 2026 ARS510 radar contributors. MIT license; see THIRD_PARTY_NOTICES.md.
"""

from math import nan

from opendbc.can import CANParser
from opendbc.car.carlog import carlog
from opendbc.car.structs import RadarData
from opendbc.car.interfaces import RadarInterfaceBase
from opendbc.car.toyota.values import ToyotaFlags

RADAR_DBC = "toyota_tss2_ars510"
TARGET_ADDRS = {0x235, 0x237, 0x239}
# ACC_TARGET_2's CHECK_BYTE is a CRC-8 over the frame's signals, linear in the payload bits: one column per bit (byte 1
# bit 7 first) and a constant 0xFE. When LAT_DIST has wrapped, the remainder is the hidden 13th bit's column 0x14.
LAT_CHECK = bytes.fromhex("0f89ca6599c261be5fa1de6fb9d269ba5d0a058c46239fc1ee77b5d46a35944a259c4e279dc06030180c06038f272c2eefef9898771d3a74")
LAT_WRAP_M = 40.96


def lat_dist_wrapped(dat: bytes) -> bool:
  crc = 0xFE ^ dat[0]
  for i, column in enumerate(LAT_CHECK):
    crc ^= column if dat[1 + i // 8] >> (7 - i % 8) & 1 else 0
  return crc == 0x14


class RadarInterface(RadarInterfaceBase):
  def __init__(self, CP):
    super().__init__(CP)
    # EVENT_STATE is not required: it carries the radar's fault flag
    self.rcp = CANParser(RADAR_DBC, [("ACC_TARGET_1", 50), ("ACC_TARGET_2", 50), ("ACC_TARGET_3", 50), ("EVENT_STATE", nan)], 1)
    self.trigger_msg = 0x237
    self.updated_messages = set()
    self.cycle = None
    self.last_record_t = None
    self.fault_cycles = 0
    self.lat_wrapped = False
    # Alpha Long (DISABLE_RADAR set): the radar is an extra lead source next to vision. A silent, faulted or invalid radar bus
    # then drops back to no points (vision-only) instead of raising radar errors, which selfdrived turns into a soft disable.
    self.advisory = bool(int(CP.flags) & ToyotaFlags.DISABLE_RADAR)
    self.degraded_reason = None

  def update(self, can_strings):
    self.frame += 1
    packets = [(nanos, [(addr, dat, src) for addr, dat, src in frames if addr not in TARGET_ADDRS or len(dat) == 8]) for nanos, frames in can_strings]
    updated = self.rcp.update(packets)
    self.updated_messages.update(updated)
    for _, frames in packets:  # CANParser keeps signals, not the payload the check byte covers
      for addr, dat, src in frames:
        if addr == self.trigger_msg and src == 1 and len(dat) == 8:
          self.lat_wrapped = lat_dist_wrapped(dat)
    if 0x196 in updated:
      # RADAR_FAULT is held while the radar declares itself blocked, and set on one cycle at power-up
      self.fault_cycles = self.fault_cycles + 1 if self.rcp.vl["EVENT_STATE"]["RADAR_FAULT"] else 0
    t = can_strings[-1][0] * 1e-9 if can_strings else None
    cycle = self.rcp.vl["ACC_TARGET_3"]["TIMESTAMP"]
    clock_seen = bool(self.rcp.ts_nanos["ACC_TARGET_3"]["TIMESTAMP"])
    target, position, clock = (self.rcp.vl[name] for name in ("ACC_TARGET_1", "ACC_TARGET_2", "ACC_TARGET_3"))
    # The three frames share a counter per 20 ms repeat and can arrive in separate batches.
    # Bound the receive-time spread so a lost frame cannot match after the counter wraps.
    timestamps = [self.rcp.ts_nanos[addr]["COUNTER"] for addr in TARGET_ADDRS]
    fresh = (TARGET_ADDRS <= self.updated_messages and
             target["COUNTER"] == position["COUNTER"] == clock["COUNTER"] and
             max(timestamps) - min(timestamps) < 100_000_000)
    if fresh and clock_seen and cycle == self.cycle:
      self.updated_messages.clear()  # a repeat of the published cycle
    if not fresh or not clock_seen or cycle == self.cycle:
      # Keep card publishing through startup or a stopped cycle clock, without erasing healthy tracks between scans.
      if t is None or self.frame % 5 != 0 or (self.last_record_t is not None and t - self.last_record_t <= 0.5):
        return None
      ret = RadarData()
      if self.last_record_t is not None:
        self._error(ret, "silent", "radarUnavailableTemporary")
      self.pts.clear()
      return ret

    self.cycle = cycle
    self.updated_messages.clear()
    self.last_record_t = t
    ret = RadarData()
    if not self.rcp.can_valid:
      self._error(ret, "can_invalid", "canError")
      self.pts.clear()
    elif self.fault_cycles >= 2:
      self._error(ret, "fault", "radarUnavailableTemporary")
      self.pts.clear()
    else:
      self._set_degraded(None)
      if target["STATE"] == 5 and position["PRESENT"]:
        # a new track for a new target or after a cycle without one; the radar's 6-bit TARGET_ID is reused
        target_id = int(target["TARGET_ID"])
        if target_id not in self.pts:
          pt = RadarData.RadarPoint()
          pt.trackId = self.track_id
          self.track_id += 1
          pt.deprecated.aRel = pt.deprecated.yvRel = nan
          pt.deprecated.measured = True
          self.pts = {target_id: pt}
        pt = self.pts[target_id]
        pt.dRel = position["LONG_DIST"]
        pt.yRel = position["LAT_DIST"] + LAT_WRAP_M * self.lat_wrapped
        pt.vRel = target["REL_SPEED"]
        pt.deprecated.aRel = target["REL_ACCEL"]  # relative longitudinal acceleration, positive = opening
      else:
        self.pts.clear()

    ret.points = list(self.pts.values())
    return ret

  def _error(self, ret, reason: str, error: str) -> None:
    """Report a radar error, or in advisory mode return no points (vision-only) and log the change once."""
    if self.advisory:
      self._set_degraded(reason)
    else:
      setattr(ret.errors, error, True)

  def _set_degraded(self, reason: str | None) -> None:
    if self.advisory and reason != self.degraded_reason:
      # error level reaches errorLogMessage, which is kept in qlogs (uploaded automatically)
      carlog.error({"event": "ars510_radar_degraded", "reason": reason, "previous": self.degraded_reason})
      self.degraded_reason = reason
