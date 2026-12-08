# VLA 与真机适配

适配器运行在现场 VLA 的 Python 环境中。Agent、Qwen 和看板使用部署包环境或当前代码的启动脚本。两端在同一台主机通过 HTTP 传输高层任务和状态，SDK 和 VLA 的关节级数据仍由现场程序处理。

## 实现现场驱动

在可导入的 Python 模块中实现下列方法，并用一个无参工厂返回驱动实例。使用包内 [模拟 VLA](mock_vla.py) 对照回执格式。[启动命令](../../../README.coffee-agent.md#接入现场程序) 会在现场环境加载该工厂。

| 方法 | 对接点 |
| --- | --- |
| `observe() -> View` | 读取实时画面、就绪状态与故障。用 `View(ready=True, frame=jpeg_bytes, detail="控制器状态")`。PNG 填 `image_type="png"`。应读取最新帧，在相机或状态采集失败时设置 `ready=False` 与 `fault` |
| `infer(command, cancelled)` | 按 `command["skill"]` 分发策略，用 `command["instruction"]` 和现场观测推理首批动作。按需检查 `cancelled.is_set()`，在 `execute()` 阶段应用动作 |
| `execute(command, prediction, feedback) -> str` | 执行已放行的动作，按回执调用 `feedback.progress(0–99, "观察或设备进度")`。缺少量化进度时传 `None`。收到 `feedback.cancelled` 后退出控制循环。通过所有验收条件后返回完成证据，执行失败时抛出异常 |
| `stop(reason) -> None` | 调用控制器停止或保持接口，返回时应已收到停止确认。该方法需要能与推理、观测和执行回调并行调用 |

观测线程默认每 0.7 秒上报，独立于推理线程和控制线程。Agent 默认等 5 秒后判心跳或相机过期，适配器在命令连接断开后也会停止当前动作。停机回执的来源是控制器的停止状态。

## 使用 HTTP 对接已有进程

已有 VLA 服务可以直接使用下列接口，Python 客户端和运行器位于 [adapter.py](adapter.py)。地址为 `http://127.0.0.1:44080/api/vla/v1`，请求和回执使用 JSON。每个适配器进程使用新的 `adapter_id`，每次事件使用新的 `event_id`，重发事件使用同一个 ID 和相同内容。

| 路由 | 请求及语义 |
| --- | --- |
| `POST /observation` | `adapter_id`、`ready`、`detail`、`fault`、可选 `image`。图像是 JPEG 或 PNG 的 data URL，最多 200 万字符 |
| `GET /command?adapter_id=...` | 返回 `command`、`permit`、`stop_reason`。空指令时持续轮询。同一指令可多次读取，收到有效新指令后执行一次推理 |
| `POST /event` | `adapter_id`、`run_id`、`command_id`、`event_id`、`phase`、`detail`、可选 `percent`。过期或乱序事件返回 409。重复事件返回 `duplicate: true` |
| `GET /status` | 查看适配器就绪、相机观测与是否等待停止确认 |
| `POST /stop` | 看板发出停止请求，请求体包含任务代数 `generation` |

命令带 `run_id`、`command_id`、`order_id`、`task_id`、`skill`、`instruction` 及 `checkpoints`。标准时序是 **inferencing → Agent 核验 → permit=true → executing → progress → succeeded**。进入 `executing` 前应取得放行。可选 `progress` 反映控制器或检查点测量结果。出现故障，用 `failed` 和具体证据结束。看到 `stop_reason` 后停止控制器，并在控制器确认时回传 `stopped`。等待停止回执期间，Agent 卡住新命令。

`succeeded` 回执可采用下方格式。

```json
{
  "adapter_id": "coffee-worker-01",
  "run_id": "填当前指令的 run_id",
  "command_id": "填当前指令的 command_id",
  "event_id": "receipt-003",
  "phase": "succeeded",
  "detail": "控制器确认压粉器抬离，手柄仍在压粉位"
}
```

更多字段可以在现场 SDK 内保留，通过 `detail` 给 Agent 提供有用的状态摘要。发跨主机消息时，让适配器通过可信网络的 SSH 隧道连接回环端口。

## 验收异常和停止

在模拟联调中触发技能故障，检查报告的 Runtime 和终止原因。接现场控制器后，查看 `vla-events.jsonl` 中对应的 `agent_decision`、`failed` 或 `stopped` 与动作回执。若停止回执仍在等待，先核对控制器实际状态和驱动连接，再恢复任务。每一步完成以现场设备回执和验收条件为准。
