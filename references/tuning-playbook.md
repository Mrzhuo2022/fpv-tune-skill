# Betaflight 调参方法

## 固件差异

`roll_p_gain` 等字段是工具内部参数 ID。Betaflight CLI 的命令使用 `p_roll` 等固件名。以横滚为例：

| 语义 | Betaflight 4.4、4.5 | 2025.12、2026.6 |
|---|---|---|
| P | `p_roll` | `p_roll` |
| 基础 D | `d_min_roll` | `d_roll` |
| 峰值 D | `d_roll` | `d_max_roll` |

俯仰和偏航同理。检查特定参数时使用 `explain-param <name> --fw <版本>`，必要时在飞控 CLI 用 `get` 核对编译后的可用命令和值域。内置参考值可能与机型、官方预设或实际飞控不同。

[Betaflight 动态 D](https://betaflight.com/docs/wiki/guides/current/Dynamic-D) · [官方参考预设](https://github.com/betaflight/firmware-presets)

## 判断方向

| 现象 | 优先检查 |
|---|---|
| 电机或电调发烫、焦味、失控自旋 | 停飞、断电，检查桨、轴承、机架、接线和运行方向。 |
| 翻滚回弹或打杆过冲 | 确认轴和动作，结合 Setpoint/陀螺仪曲线区分 D 阻尼、P 或前馈。 |
| 高频抖动、嘶叫 | 核对机械振动与 D 项噪声，有飞行依据后再检查滤波。 |
| 只在高油门抖 | 同时看 RPM 和频谱覆盖，再排查机架、电机或 TPA（油门升高时降低控制增益）。 |
| 慢晃或漂移 | 先区分飞行模式和实际反馈，检查姿态校准与飞控减震。 |

低通截止频率下降会增强对高频的衰减，也会增加延迟。D 项高频能量偏高时先查振动和滤波。调参方案把一轮试验限定在一组相关参数。遇到夹紧或组合告警时，用实际参数重新核对，观察改动前后的输出与电机温度。

## 配置与跨机迁移

`dump` 提供当前档位的实际配置，`dump all` 适合另存整机备份。在目标机用同一档位应用和回退。迁移只考虑知识库中的调参项，按桨径、相对重量、KV × 电池节数和用途估算。各系数是启发式起点。资源、接收机、校准、电机方向和端口应以目标机配置为准。Rates 系统相同才比较数值，RPM 项依赖确认双向 DShot。

[Betaflight PID 与 Rates 档位](https://betaflight.com/docs/wiki/guides/current/Profiles)
