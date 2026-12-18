# 33 移植到官方 stable (2026-12-16, ca8a590ed6)

原因：新 comma four (AGNOS 20.8.3) 上 UI 进程因旧版图形栈崩溃（`Failed to get EGL display` / `Torque bar shader unavailable`），
官方 12/16 的 stable 已带软件渲染路径。我们的分支原来基于 11/23 的 stable (404ef33a96)，所以把我们这条分支的全部改动
（70 个提交、93 个文件）重新放到当前官方 stable 上。

## 取舍

| 项目 | 处理 |
|---|---|
| ARS510 雷达接收 `ars510_acc_target.py` | 用官方版本为底，保留我们的三项：转弯时 LAT_DIST 回绕修正（`LAT_CHECK`/`LAT_WRAP_M`）、`aRel`、Alpha Long 下雷达静默/故障/CAN 无效时返回无点（纯视觉）而不是报错 |
| `ToyotaRadarMode` 开关 | 取消。官方已对所有受支持车型默认保留雷达（`configure_radar`），设置页行、参数读取、说明文字一并移除（`params_keys.h` 里的键保留，不影响） |
| 雷达 PCS 报警→FCW、`radarBusSilent`/`radarNoData`/`radarNoTarget` | 保留；`radarNoData`/`radarNoTarget` 事件序号由 105/106 改为 107/108（官方占用了 105/106）。旧 rlog 里这两个事件的数字会对不上 |
| radard | 官方的 `_update_tracks` 为底，加入 `dedupe_radar`（16 Hz 雷达去重）、`radar_accel`（`aRel`→a_lead）、无目标诊断、B cap 日志 |
| 变道 / 路沿保护 / 转弯车道保持 | 保留我们的版本。官方新增的 `route_turn`/`waiting_for_lane`（把“与导航转弯同向的转向灯”当作变道）与我们“窗口内的同向转向灯就是转弯本身”的逻辑相反，所以 `route_turn` 参数保留但不传，`TurnIntent.select` 里不再扣住转弯 desire |
| 起步加速 | 官方的 Tesla 判断 + 我们的 `takeoff_window_s` 窗口同时生效 |
| 导航转弯速度 | 官方新增的 `slowdown_percent`/`traveled` 保留 |
| 限速 | 官方 set-speed 规则 + 我们的 `highway_exit` |
| AGNOS 20.8.3 / 启动脚本 | 与官方一致 |
| cereal | 重新用 `capnpc` 生成 `gen/cpp`（与官方的生成结果逐字节一致，已验证）；`libcereal.a` 等二进制仍是官方的（Python 侧直接读 .capnp，不受影响） |

## 设备更新

`bash /data/openpilot/tools/rav4/gh_update.sh update`（或手动 fetch/checkout，见 new-comma-setup-runbook）。
