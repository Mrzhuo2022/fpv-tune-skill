# 黑盒录制、导出与解读

## 获取日志

在飞控的 Blackbox 页面确认存储目标为板载闪存或 SD 卡。按目标频段选日志率，例如 8 kHz PID 环以 1/4 记录，约为 2 kHz。确认记录了陀螺仪、Setpoint、D 项和油门，使用双向 DShot 时也保留 eRPM。录一段能够安全复现原症状的连续飞行。

在 Betaflight App 的 Blackbox Viewer 或旧版 Blackbox Explorer 选中目标飞行，导出完整 CSV。也可以使用官方 `blackbox_decode`。分析时一次选择一段。文件存在多个段、时间戳断裂或采样过低时，重新导出单段。保留原始日志，方便用查看器复核。

[Betaflight 黑盒文档](https://betaflight.com/docs/wiki/guides/current/Black-Box-logging-and-usage) · [Blackbox Viewer](https://github.com/betaflight/blackbox-log-viewer) · [官方解码工具](https://github.com/betaflight/blackbox-tools)

## 看报告

| 字段 | 读法 |
|---|---|
| `log_info` | 先看采样率、可用字段、参与分析的轴和油门段。缺失列或无足够连续样本会少一项指标。 |
| `oscillations` | 主峰的 Hz 和相对背景的幅度。随油门漂移指向电机相关噪声，稳定峰也可能来自机架。 |
| `step_response` | 阶跃过冲和回弹用 Setpoint 与陀螺仪估计。样本少、动作差异大时先看原始曲线。 |
| `noise` | D 项高频能量占比为筛查指标。45% 是本工具提醒阈值，温度需实测。 |
| `tracking` | 跟踪误差用 °/s RMS 表示。对比时应使用同一轴和相近的动作幅度。 |
| `motor_harmonics` | 至少两个油门段的速度和主峰可同时比较时，才判断转速相关。阶次需要已知电机极数。 |
| `rpm_min_hz_advice` | 有极数及足够低油门转速样本时给出覆盖建议。使用 RPM 滤波前核对电调支持、双向 DShot 和磁极数。 |
| `chirp_analysis` | 识别候选扫频段并估计频响。先确认这段确实来自扫频测试，谐振峰也可能与机架或滤波有关。 |

[Betaflight RPM 滤波说明](https://betaflight.com/docs/wiki/guides/current/DSHOT-RPM-Filtering)

## 对比前后

同一机体、固件、日志设置、电池状态和动作下录制，尽量复现同一个症状。对比结果 `improved`、`regressed`、`mixed` 和 `unchanged` 表示已测指标的变化，`inconclusive` 表示采样或覆盖不足。共有油门段里的新频谱峰值得在查看器复核。比较用相对频谱幅度、阶跃过冲、高频能量占比及跟踪误差，结合体感、温度与原始曲线决定回退或停手。
