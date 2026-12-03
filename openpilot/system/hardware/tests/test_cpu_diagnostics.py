from openpilot.system.hardware.cpu_diagnostics import snapshot


def write(path, text):
  path.parent.mkdir(parents=True, exist_ok=True)
  path.write_text(text)


def test_snapshot_reports_clocks_caps_and_cooling(tmp_path):
  cpu, thermal = tmp_path / "cpu", tmp_path / "thermal"
  for core, (cur, cap, hw) in enumerate([(1700000, 1785600, 1785600), (2400000, 2400000, 2803200)]):
    base = cpu / f"cpu{core}" / "cpufreq"
    write(base / "scaling_cur_freq", f"{cur}\n"); write(base / "scaling_max_freq", f"{cap}\n")
    write(base / "cpuinfo_max_freq", f"{hw}\n"); write(base / "scaling_governor", "schedutil\n")
    write(cpu / f"cpu{core}" / "online", "1\n")
  write(cpu / "cpufreq" / "policy0", "")  # not a core
  write(thermal / "cooling_device3" / "type", "cpu-cluster1\n"); write(thermal / "cooling_device3" / "cur_state", "2\n")
  write(thermal / "cooling_device4" / "type", "fan\n"); write(thermal / "cooling_device4" / "cur_state", "0\n")
  s = snapshot(str(cpu), str(thermal))
  assert s["cur_khz"] == [1700000, 2400000]
  assert s["capped_cores"] == [1]
  assert s["governor"] == ["schedutil", "schedutil"]
  assert s["active_cooling"] == {"cooling_device3:cpu-cluster1": 2}


def test_snapshot_survives_missing_sysfs(tmp_path):
  s = snapshot(str(tmp_path / "nope"), str(tmp_path / "nope2"))
  assert s["cur_khz"] == [] and s["capped_cores"] == [] and s["active_cooling"] == {}
