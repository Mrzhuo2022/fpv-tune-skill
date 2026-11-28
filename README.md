# fpv-tune-skill

面向 Betaflight 穿越机的 Agent Skill 和离线命令行工具。可分析黑盒日志，对比调参前后的飞行表现，排查口语描述的故障，校验配置和迁移参数。具备实际原值并通过校验时，会同时生成应用与回退命令。

## 直接把仓库链接发给 Agent

复制下面这段话给能读取仓库的 Agent，把症状改成自己的。有日志或飞控配置就一起提供。仓库的工作流入口是 [SKILL.md](SKILL.md)。

```text
请使用下面仓库里的穿越机调参 Skill。
https://github.com/Mrzhuo2022/fpv-tune-skill

先读仓库根目录的 SKILL.md，再按里面的流程帮我排查。我的 5 寸 Betaflight 四轴在翻滚结束后会回弹。我会附上黑盒日志和当前档位的 CLI dump，请先分析证据，有可验证的改动时给出应用和回退命令。
```

能访问网络和终端的 Agent 可以克隆仓库并运行分析。仓库已在本地时，可直接给 Agent 本地目录和文件路径。想让客户端自动发现这个 Skill，可把整个目录复制或链接到客户端的 skills 目录，并保留 `fpv-tune-skill` 这个目录名。

手头只有症状也可以开始。告诉 Agent 机型、固件版本、异常出现的动作和油门区间。做参数方案时，再从 Betaflight CLI 导出保留版本头的当前档位 `dump`。

## 克隆到本地运行

需要 Git 和 Python 3.10 或更高版本。Windows、macOS 和 Linux 都可以运行。若系统使用 `python3` 命令，下文统一替换为 `python3`。

```sh
git clone https://github.com/Mrzhuo2022/fpv-tune-skill.git
cd fpv-tune-skill
python -m pip install -e .
```

安装后，可以用自带脚本生成合成日志并试跑。

```sh
python -B scripts/generate_synth_log.py "fpv-demo.csv"
python -B -X utf8 -m fpv_tune.cli analyze-blackbox "fpv-demo.csv" --json
python -B -X utf8 -m fpv_tune.cli recommend --log "fpv-demo.csv" --diff "assets/samples/diff_5inch_freestyle_45.txt" --json
```

`fpv-tune` 和 `python -m fpv_tune.cli` 是同一个入口。`--json` 便于 Agent 和脚本读取。

### 可选组件

- **直接读取单段 `.bbl` 或 `.bfl`**。运行 `python -m pip install -e ".[bbl]"`。遇到多段文件，可在 Betaflight 黑盒查看器里选择一次飞行并导出 CSV。
- **接入 MCP 客户端**。运行 `python -m pip install -e ".[mcp]"`，使用 `fpv-tune-mcp` 或 `python -m fpv_tune.mcp_server` 启动。[MCP 配置示例](mcp-config.example.json)

## 命令

| 用途 | 命令 |
|---|---|
| 分析黑盒 | `fpv-tune analyze-blackbox flight.csv` |
| 对比改动前后 | `fpv-tune compare-blackbox before.csv after.csv` |
| 口语诊断与专项排查 | `fpv-tune diagnose "翻滚结束后会弹回来"`、`fpv-tune diagnose "遥控失联"` |
| 综合建议 | `fpv-tune recommend --diff current.txt --log flight.csv --symptom "大油门会抖"` |
| 跨机迁移 | `fpv-tune migrate --ref-diff ref.txt --ref-craft "size=5,kv=1750,cells=6,auw=650" --target-diff target.txt --target-craft "size=7,kv=1300,cells=6,auw=1100,style=longrange"` |
| 查看或检查配置 | `fpv-tune parse-diff current.txt`、`fpv-tune check-config --diff current.txt` |
| 机型参考 | `fpv-tune get-profile --craft "size=5,style=freestyle"` |
| 查询固件参数 | `fpv-tune explain-param d_roll --fw 2026.6` |

## 场景和应用边界

支持标准 Betaflight 四轴的黑盒分析与配置建议。机型档案覆盖室内小圈、牙签、涵道电影机、小尺寸四轴、花飞、竞速、开放桨航拍、长航程和重载。机型不明时先提供通用检查。

本工具生成供用户在 Betaflight App 中运行的命令。建议使用当前档位的 `dump`（含固件版本头）作为原值来源。保存应用前的备份，保留 PID 和 Rates 档位。工具在档位混杂、固件不符、校验拦截或原值缺失时收起可执行命令。可验证的计划同时包含应用和回退块。

参数映射覆盖 Betaflight 4.4、4.5、2025.12 和 2026.6 的已收录项目。特殊混控、3D 飞行、固定翼和其他固件使用各自的配置流程，可按 [专项排查指南](references/newbie-comms.md) 收集证据。定量阈值和机型档案为经验参考，结合机械状态和实飞结果判断。

## 验证

```text
python -m pip install -e ".[dev,mcp,bbl]"
python -B -m pytest -q -p no:cacheprovider
python -B tests/mcp_e2e_check.py
skills-ref validate .
```

`assets/samples` 保存两份示例配置。合成日志由 [生成脚本](scripts/generate_synth_log.py) 按需生成，含 80 Hz 振荡、转速相关噪声、阶跃过冲和 D 项高频能量。测试把这些日志写到临时目录。

按问题深读 [黑盒分析](references/blackbox-analysis.md)、[调参方法](references/tuning-playbook.md) 或 [故障沟通](references/newbie-comms.md)。
