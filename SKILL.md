---
name: fpv-tune-skill
description: 分析 FPV 穿越机的 Betaflight 黑盒日志、PID、滤波、Rates、配置迁移和调参前后差异。适用于四轴首飞、室内小圈机、竞速、花飞、涵道电影机与长航程，以及解锁失败、飞行抖动、回弹、失联、失步、掉电、图传或飞行模式问题的排查。
license: LICENSE
metadata:
  version: "0.4.0"
---

# Betaflight 穿越机调参

## 运行工具

在本 skill 目录下用 Python 3.10 或更高版本执行 `python -B -X utf8 -m fpv_tune.cli <命令> --json`。首次使用可运行 `python -m pip install -e .`。路径含空格时加引号。需要直接读二进制黑盒时运行 `python -m pip install -e ".[bbl]"`，也可从 Betaflight 黑盒查看器导出单段 CSV。宿主若已有本 skill 的 MCP，可以调用对应工具。

## 按手头材料选命令

| 用户提供的材料或目标 | 入口 | 先读的字段 |
|---|---|---|
| 一段黑盒日志 | `analyze-blackbox <log>` | `ok`、`log_info`、`findings` |
| 改动前后两段日志 | `compare-blackbox <before> <after>` | `verdict`、`findings` |
| 飞行故障、无法解锁、遥控或图传异常 | `diagnose "<描述>"` | `stop_and_warn`、`triage_steps`、`matches`、`followup_questions` |
| 想把症状或日志转成具体调整 | `recommend --diff <当前dump> --log <log>` 或 `--symptom "<描述>"` | `stop_and_warn`、`triage_steps`、`input_warnings`、`safety`、`changes` |
| 从另一架机迁移调校 | `migrate --ref-diff <基准dump> --ref-craft "<规格>" --target-diff <目标dump> --target-craft "<规格>"` | `stripped`、`scaling_reasons`、`input_warnings`、`safety` |
| 配置识别或复查 | `parse-diff <file>` 或 `check-config --diff <file>` | `firmware`、`input_warnings` 或 `verdict`、`findings` |
| 新机起点或查参数 | `get-profile --craft "<规格>"` 或 `explain-param <name> --fw <版本>` | `notes`、`assumptions` 或 `desc_zh`、实际 CLI 名 |

规格示例 `size=5,prop=5,kv=1750,cells=6,auw=650,style=freestyle,fw=4.5.1,airframe=quad,bdshot=1`。`style` 可用 `whoop`、`cinewhoop`、`toothpick`、`freestyle`、`race`、`cinematic` 或 `longrange`。填写已确认的字段。迁移时同时收集两机的桨径、全重、电机 KV、电池节数及用途。

## 给出方案前

- 工具返回 `stop_and_warn` 时，先讲停飞、断电与硬件排查。确认症状解除前，到此为止。
- 同时提到不同事故时，先处理仍在发生的飞行故障，再排查其他症状。
- 工具返回 `triage_steps` 时按故障所属系统排查。解锁失败先看拆桨状态下读取的 `status`，漂移先区分 Acro、Angle 和保持模式，失联先核对遥控链路。
- 用户只给日志时先分析。只给症状时先诊断，再围绕相关轴、油门和动作问能改变判断的问题。
- 在 Betaflight CLI 导出当前 PID 和 Rates 档位的 `dump`，保留版本头。整机备份可另存 `dump all`，多档位文件用于备份。计划和回退使用同一架飞机的当前档位。
- `blocked` 或 `input_warnings` 有内容时，说明原因和缺失证据。只转述已确认的原值和可验证的预览。工具同时返回非空 `cli_commands` 和 `rollback_commands` 时，才展示这对命令。
- `check-config` 的结论只覆盖工具收录项。用 `checked_params` 和 `unchecked_params` 说明覆盖范围。
- 标准 Betaflight 四轴的命令映射覆盖 4.4、4.5、2025.12、2026.6 的已收录参数。固定翼、三轴、六轴、八轴、3D 与自定义混控走专项排查。INAV、ArduPilot 等按对应固件的官方资料处理。缺少机型资料时先确定机型，再建立配置基线。

## 解释和验证

先说判断和证据，再列本轮目标、原值 → 新值及原因。D 项首次提到时可解释为抑制过冲的阻尼。报告里的噪声、谐波和扫频峰用来缩小排查范围。高温、机械问题和飞行手感需要现场证据。

从输出中提取适用的 `verification_steps` 或 `first_flight_checklist`。用户在 Betaflight App 手动核对当前档位、保存备份并应用，拆桨通电确认。短时悬停稳定后再试小幅动作，出现异常立即降落。飞完停桨断电后检查温度。用相同机体、采样与飞行动作录前后两次日志。对比为 `inconclusive` 时补录，症状消失且飞行结果稳定时结束迭代。

- [黑盒录制、导出与解读](references/blackbox-analysis.md)
- [固件参数、安全校验与迁移](references/tuning-playbook.md)
- [新手沟通和高风险症状排查](references/newbie-comms.md)
