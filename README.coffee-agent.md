# RPent 咖啡 Agent 与 VLA 联调

这个项目基于 RPent，在咖啡场景中用本地 Qwen 核验观测、跟踪任务进度，并在 VLA 推理期间决定是否放行动作。开箱演示提供录像回放和模拟控制器。真机联调沿用现场 VLA、相机和控制器接口。部署包的源码基线是 [RLinf/RPent `a8f336f`](https://github.com/RLinf/RPent/commit/a8f336fc8b798be28f6216c9d51466dd5a8e6ed8)。

咖啡示例与 VLA 适配器源码位于 [examples/coffee_agent](examples/coffee_agent/)。2026-12-08 的单文件部署包带本地 Qwen、运行时和录像资产，可直接启动，也可为分支源码提供模型和演示数据。

[客如云接单与商品映射](examples/coffee_agent/ORDERS.md) · [Keruyun integration](examples/coffee_agent/ORDERS.en.md)

![咖啡机器人系统架构](examples/coffee_agent/architecture.png)

[查看可缩放的结构图](examples/coffee_agent/architecture.svg)

## 使用的组件

| 组件 | 用途 |
| --- | --- |
| RPent Dashboard、Session、Toolkit、EnvState | 管理任务会话、记录相机观测、发布进度和 Runtime 状态、导出执行报告 |
| RPent API Planner | 在回放的首轮核验中调用 Qwen，解析 `finish`，流式显示公开判断依据 |
| Qwen3.6-27B + llama.cpp | 本地多模态推理。迁移包使用 Unsloth 的 `UD-Q4_K_XL` GGUF 权重和 `mmproj-F16.gguf`，通过本机 OpenAI 兼容接口供 Agent 调用 |
| FFmpeg 与头部相机录像 | 在咖啡数据集录像上模拟相机采集，按时间更新画面 |
| VLA 适配器与 FastAPI | 传递技能指令、相机、设备状态和执行回执。真机模式使用现场 VLA 预测动作，用控制器执行和验收 |

## 看板功能

- 最初任务拆解按 `tasklist.json` 展示订单、子任务顺序、拆解依据和验收条件。默认拿铁含 8 项，任务清单支持多个订单。
- 整体进度显示已完成项数。中间曲线聚焦当前子任务，回放使用模拟曲线，VLA 联调使用控制器或技能上报的进度。
- CoT 展示可公开的画面观察、判断依据和处理结果。Qwen 的核验说明随生成更新，可以向上滚动回看。
- Runtime 显示视觉核验、采集和执行异常。终止报告保留结论、故障原因及证据。页面可导出 JSON。
- 回放可通过 **重新回放** 打断本轮采集和模型流。VLA 联调可通过 **停止任务** 发出停止请求，等待控制器回执。

## 使用单包启动

从项目交接处取得 `RPent-Coffee-Robot-20261208-linux-x86_64.tar`。归档约 20 GB，包含 Python 3.12、FFmpeg、模型、视觉投影器和启动脚本。目标机使用 Linux x86_64，建议预留至少 42 GB 磁盘空间。CPU 后端需要 AVX2，建议至少 32 GB 内存。包内预编译 CUDA 后端面向算力 8.9，使用目标机的兼容 NVIDIA 驱动。

```bash
tar -xf RPent-Coffee-Robot-20261208-linux-x86_64.tar
cd RPent-Coffee-Robot-20261208
./start.sh
```

打开 <http://127.0.0.1:44080/>，点击 **开始回放**。包内 Qwen 默认监听 `127.0.0.1:18077`。可用 `./configure.sh` 做本机预检。模型启动日志保存在 `runs/qwen-server.log`。切换模式前用 Ctrl+C 结束当前进程。

| 启动命令 | 用途 |
| --- | --- |
| `./start.sh` | 看板与录像回放，点击 **开始回放** |
| `./start.sh mock` | 模拟 VLA 完整链路，点击 **开始任务** |
| `./start.sh mock --mock-fail-skill tamp` | 在压粉执行中注入控制器故障，检查 Runtime、停止回执与终止报告 |
| `./start.sh live` | 连接现场适配器，再点 **核查实时观测** |
| `./start.sh live --execute` | 在接好并验收适配器后运行真机任务 |

## 从 GitHub 源码启动

准备已解压的部署包，用 `RPENT_COFFEE_BUNDLE` 指向它。启动脚本读取当前检出的 RPent 和咖啡示例源码，并使用部署包提供的 Python 依赖、Qwen 服务和相机资产。将下方路径换成实际解压目录。

```bash
git clone --branch Qwen_test --single-branch https://github.com/NoetixBrain/RPent.git RPent-Qwen_test
cd RPent-Qwen_test
export RPENT_COFFEE_BUNDLE=/path/to/RPent-Coffee-Robot-20261208
./examples/coffee_agent/start.sh
```

打开 <http://127.0.0.1:44080/>。启动脚本同样接受 `mock`、`live` 和 `live --execute`。默认报告目录为 `logs/coffee-agent/`。已有兼容的 Qwen 模型服务时，可用 `RPENT_QWEN_BASE_URL` 指定其 `/v1` 地址。使用自己的 Python 3.11–3.12 环境时，安装 `pip install -e '.[planner]'`，回放需 FFmpeg，并可用 `--video` 指定自备录像。

## 录像如何取帧、判断和切换

1. **采集画面。** 默认录像是 30 FPS，FFmpeg 每 10 个源帧采一帧，供看板按 3 Hz 更新。每项子任务只安排一次首轮核验。默认攒够开头 6 个采样帧，取首尾两张拼成带时间戳的图。短片段用阶段结束前实际采到的画面。
2. **送 Qwen 核验。** 模型收到订单、当前子任务、验收条件和两张画面。回放提示词要求 `finish` 返回 `status=observing`、公开说明 `note` 及异常字段。说明包含观察到的画面、与验收条件的关系、当下判断和下一次观察点。若模型看到异常，填 `abnormal=true` 并写出 `anomaly`。RPent 将这份证据记入 Runtime。模型请求最终未返回有效结果时，看板标为核验失败。
3. **推进阶段。** 录像的 `playlist.json` 提供每段的 `start_frame` 和 `end_frame`。回放到 `end_frame / fps` 时，程序记录当前段完成，按 `tasklist` 进入下一项。相机和标志位由采集线程推进，Qwen 核验在另一条执行路径上流式更新。画面上的进度表示录像播放进度。

以 **研磨咖啡粉** 为例，采样帧是 `0、10、20、30、40、50`，首轮核验实际使用 **第 0 帧和第 50 帧**（`0.000 s`、`1.667 s`，帧号从 0 开始）。其结束标志是 **第 889 帧**（`29.633 s`），此时回放进入压粉。首轮核验覆盖的是子任务开头这两帧。提示词随示例源码提供。 [回放核验提示词](examples/coffee_agent/demo/coffee-eight-stage-replay/prompts/review.txt)

## VLA 推理期间怎么用 Agent

```mermaid
flowchart LR
    A["Agent 下发当前技能与验收条件"] --> B["VLA 开始推理"]
    B --> C["Qwen 核验新相机帧与设备状态"]
    C -->|G 且 Runtime 检查通过| D["控制器执行"]
    C -->|H 或 Runtime 异常| S["停止并记录原因"]
    D --> E["控制器确认完成"]
    E --> F["Agent 推进到下一项"]
```

- **取哪一帧。** Agent 处理当前指令的 `inferencing` 事件后，等待一张接收时间晚于事件处理时点的头部相机帧。满足条件时取最新帧，连同控制器状态摘要和任务指令送给 Qwen。时间按桥接服务接收时刻计算。适配器默认每轮观测上报后等 0.7 秒，观测与 VLA 推理独立运行。每项只做一次推理期视觉核验。
- **怎么判异常。** Qwen 按 `integration/prompts/inference_guard.txt` 检查明显碰撞、工具掉落、液体溢出、工位阻挡和严重遮挡。输出第一行是 `G`（可放行）或 `H`（暂停），第二行是画面证据。Agent 收到 `G` 后还要通过 Runtime 检查，随后设置 `permit=true`，适配器才执行已推理的动作。模型超时或回执无效时，Agent 记录失败并触发停止。
- **怎么结束子任务。** VLA 的结束信号交给适配器核对。控制器动作完成且满足配置的验收条件后，由适配器发出 `succeeded`。Agent 校验指令 ID 与 Runtime，记录完成，再下发下一项预备指令。重复事件按 `event_id` 去重，旧指令的迟到事件会被拒绝。
- **执行中如何监控。** 进度和设备故障持续通过适配器上报。默认心跳或相机超时是 5 秒，阶段总超时是 180 秒。故障、超时或人工停止会撤销放行，向控制器请求停止。桥接保留当前指令等待停止回执，确认后才可签发新指令。

### 接入现场程序

在现场 VLA Python 环境提供 `robot_driver.py` 与 `create_driver()`。`observe()` 读取最新头部相机帧与控制器状态。 `infer()` 使用 `skill` 和 `instruction` 调用 VLA。 `execute()` 执行已放行的动作、上报进度并返回合格证据。 `stop()` 请求控制器停止并等待确认。

从迁移包目录启动 `./start.sh live`，然后在另一个终端用现场 Python 环境运行下列命令。把 `/path/to/robot/code` 换成驱动模块所在目录。

```bash
PYTHONPATH="$PWD/integration:/path/to/robot/code" \
  python integration/adapter.py --driver robot_driver:create_driver --url http://127.0.0.1:44080
```

只读联调通过后，核对现场模型的图像键、归一化、双臂与夹爪映射、动作单位和控制器回执。先在现场用单项任务清单验收正常动作与停止，再启动整单。通过 `--tasklist` 指定清单，通过 `--task-id` 选择订单。用源码启动时，从仓库根目录调用 `./examples/coffee_agent/start.sh live`，命令里的 `integration` 路径改为 `examples/coffee_agent/integration`。 [驱动契约](examples/coffee_agent/integration/README.md) · [示例驱动](examples/coffee_agent/integration/mock_vla.py)

## 对 RPent 的改动

咖啡版复用了 RPent 的任务会话、API Planner、工具调度和观测记录。框架侧主要扩展了以下路径。

| 路径 | 改动 |
| --- | --- |
| `rpent/cli/` | 为 Dashboard 加 `--task-plan` 入口，注入报告任务计划并保留环境结果 |
| `rpent/dashboard/` | 增加执行报告页、当前任务曲线、实时状态与核验草稿、JSON 导出及回放取消 |
| `rpent/planner/api_loop.py`、`rpent/tools/toolkit.py` | 把流式工具输出草稿、取消与工具异常送到报告 |
| `tests/unit_tests/rpent/` | 增加入口、看板、Planner 的契约覆盖 |

将迁移包里的 `RPent/` 与源码基线 `a8f336f` 比对，**修改 13 个既有文件，新增 6 个文件，共 +3,345 行、−35 行**。13 个既有文件中有 10 个源码文件和 3 个测试文件。场景任务清单、回放脚本、VLA 适配器、启动脚本及模型资产位于归档的其他目录，行数统计以 `RPent/` 源码和测试为范围。

源码在 `Qwen_test` 的 `91291f9` 框架基线上集成。CLI 与 API Planner 的重叠改动结合了上游的超时、停止和清理流程与咖啡版的报告、流式核验及回放打断。

## 已验证的范围

在 Linux x86_64 / RTX 4090 上，从最终单归档解压并运行包内 Qwen。模拟拿铁的 8 项均完成，日志确认每项都按「推理开始 → Agent 放行 → 执行 → 回执」推进。也验证了回放打断、故障停止、手动停止、独立适配器的只读观测与执行回执，以及重复回执和迟到回执的处理。分支源码通过 446 项相关单元测试，并使用包内 Qwen 复测了录像打断、8 项模拟 VLA 以及故障和停止回执。真机技能和现场异常识别准确率仍待现场验收。

回放报告位于 `demo/coffee-eight-stage-replay/run-*/tasks/*/`。模拟与真机报告位于 `runs/*/tasks/*/`，其中 `execution_report.json` 保存看板报告，`vla-events.jsonl` 保存对应指令、判断与控制器回执。
