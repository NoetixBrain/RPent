# Copyright 2026 The RPent Authors.
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     https://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Run RPent's coffee dashboard against live observations and VLA receipts."""

from __future__ import annotations

import argparse
import asyncio
import base64
import io
import json
import math
import os
import signal
import sqlite3
import sys
from contextlib import suppress
from datetime import datetime, timezone
from pathlib import Path
from threading import Thread
from time import monotonic
from uuid import uuid4

import httpx
import numpy as np
from adapter import Worker
from bridge import (
    Bridge,
    BridgeConflict,
    CameraSample,
    Command,
    Observation,
    router_for,
)
from fastapi import FastAPI
from mock_vla import MockVLA
from order_dashboard import OrderDashboard
from orders import (
    DEFAULT_CONFIG,
    DEFAULT_DB,
    HERE,
    Keruyun,
    Order,
    OrderQueue,
    SyncPolicy,
)
from PIL import Image
from qwen_review import MODEL, Review, analyze_order, review_inference
from tasklist import ReplaySubtask, ReplayTask, load_task

from rpent.dashboard.events import RunStartedEvent, RuntimeStatusEvent, StepRecordEvent
from rpent.dashboard.execution_report import PlanningStep, ReplayReview, ReviewStatus
from rpent.dashboard.server import DashboardServer
from rpent.dashboard.session import DashboardSessionController
from rpent.dashboard.state import ClaimedTask, DashboardState
from rpent.session import EnvState
from rpent.utils.logging import get_logger, init_output_dir

ROOT = Path(__file__).resolve().parent.parent
DEMO = ROOT / "demo/coffee-eight-stage-replay"
logger = get_logger("coffee_live_agent")


class LiveServer(DashboardServer):
    """Mount the VLA transport on the same loopback address as the dashboard."""

    def __init__(self, bridge: Bridge, **kwargs) -> None:
        self._bridge = bridge
        super().__init__(**kwargs)

    def _build_app(self) -> FastAPI:
        app = super()._build_app()
        app.include_router(router_for(self._bridge))
        if isinstance(self._state, OrderDashboard):
            app.include_router(self._state.router())
        return app


def audit(run: ClaimedTask, kind: str, **payload: object) -> None:
    """Persist correlated inputs, decisions, and receipts for the exported run."""
    event = {"at": datetime.now(timezone.utc).isoformat(), "type": kind, **payload}
    with (run.output_dir / "vla-events.jsonl").open("a", encoding="utf-8") as file:
        file.write(json.dumps(event, ensure_ascii=False) + "\n")


class LiveFailure(RuntimeError):
    """A documented reason to block the order and stop its active command."""


class Supervisor:
    """Drive ordered VLA inference and report the Agent's release decision."""

    def __init__(
        self,
        state: DashboardState,
        bridge: Bridge,
        run: ClaimedTask,
        task: ReplayTask,
        args: argparse.Namespace,
    ) -> None:
        self.state = state
        self.bridge = bridge
        self.run = run
        self.task = task
        self.args = args
        self.env = EnvState(run.output_dir)
        self.received_at = 0.0
        self.current = task.subtasks[0]
        self.mode = "mock" if args.mock else "live" if args.execute else "observe"

    def check_interruption(self) -> None:
        """Surface an operator stop or a controller-reported fault."""
        reason, _ = self.bridge.termination()
        if reason:
            raise LiveFailure(reason)

    def capture(self, observation: Observation, camera: CameraSample) -> None:
        """Save a fresh observation and project its camera frame to the page."""
        if self.received_at == camera.received_at:
            return
        payload = base64.b64decode(camera.image.partition(",")[2], validate=True)
        with Image.open(io.BytesIO(payload)) as image:
            if image.width * image.height > 4_194_304:
                raise ValueError("Agent 相机帧超过 419 万像素")
            image.thumbnail((960, 720), Image.Resampling.LANCZOS)
            pixels = np.asarray(image.convert("RGB"))
        sample = {
            "task_id": self.current.id,
            "adapter_id": observation.adapter_id,
            "controller": observation.detail,
            "ready": observation.ready,
        }
        with self.env.record_step(
            state=sample,
            command={"action": "observe_robot"},
            result=sample,
        ) as step:
            self.env.save("head.png", pixels)
        self.state.emit(StepRecordEvent(record=self.env.get(step), env_state=self.env))
        self.received_at = camera.received_at

    async def wait_for_camera(self) -> tuple[Observation, CameraSample]:
        """Wait for the adapter to report ready with a recent frame."""
        deadline = monotonic() + self.args.connect_timeout
        while True:
            self.check_interruption()
            observation, camera, error = self.bridge.sample()
            if not error:
                assert observation is not None and camera is not None
                self.capture(observation, camera)
                return observation, camera
            if observation is not None and observation.fault:
                raise LiveFailure(observation.fault)
            if monotonic() >= deadline:
                raise LiveFailure(error)
            await asyncio.sleep(0.1)

    async def review(
        self,
        subtask: ReplaySubtask,
        observation: Observation,
        camera: CameraSample,
    ) -> Review:
        """Publish the publicly visible camera judgement as Qwen generates it."""
        phase = "inference" if self.bridge.execute else "preview"
        latest = 0.0

        def publish(status: ReviewStatus, note: str = "", summary: str = "") -> None:
            self.state.record_replay_review(
                self.run.number,
                ReplayReview(
                    subtask.id,
                    phase,
                    status,
                    summary=summary,
                    evidence=note,
                    narrative=note,
                ),
            )

        def draft(note: str) -> None:
            nonlocal latest
            now = monotonic()
            if now - latest >= 0.12:
                publish("draft", note)
                latest = now

        publish("running", summary="正在核对现场相机和控制器状态")
        self.state.emit(RuntimeStatusEvent("review", "starting"))
        try:
            result = await review_inference(
                self.args.base_url,
                camera.image,
                {
                    "订单": self.task.order,
                    "当前技能": subtask.name,
                    "控制器": observation.detail,
                    "当前意图": subtask.instruction or subtask.name,
                    "运行模式": "模拟联调" if self.args.mock else "现场观测",
                },
                self.args.review_timeout,
                draft,
            )
        except (httpx.HTTPError, TimeoutError, ValueError) as exc:
            note = f"Qwen 核验未得到有效回执：{exc or type(exc).__name__}"
            publish("failed", note)
            self.state.emit(RuntimeStatusEvent("review", "failed", note))
            raise LiveFailure(note) from exc
        publish(
            "finished",
            result.note,
            summary="允许执行当前技能" if result.permit else "暂停当前技能，等待复核",
        )
        self.state.emit(RuntimeStatusEvent("review", "ready"))
        return result

    def inspect(self, skill: str, detail: str, *, abnormal: bool = False) -> dict:
        """Invoke the RPent Runtime check and record evidence for the active stage."""
        return self.state.inspect_report_runtime(
            self.run.number,
            self.current.id,
            skill=skill,
            observation=detail,
            abnormal=abnormal,
        )

    def update(
        self,
        summary: str,
        evidence: str = "",
        percent: int | None = None,
    ) -> None:
        """Report current VLA activity and any measured completion fraction."""
        self.state.report_subtask(
            self.run.number, self.current.id, "running", summary, evidence, percent
        )

    async def execute_skill(self, run_id: str, subtask: ReplaySubtask) -> None:
        """Gate execution while inference runs and advance on the native receipt."""
        await self.wait_for_camera()
        command = Command(
            run_id=run_id,
            command_id=uuid4().hex,
            order_id=self.task.id,
            task_id=subtask.id,
            skill=subtask.skill or subtask.id,
            instruction=subtask.instruction or subtask.name,
            checkpoints=subtask.checkpoints,
        )
        self.bridge.offer(command)
        audit(self.run, "command", **command.model_dump())
        self.update("Agent 已把当前技能交给 VLA", command.instruction)
        deadline = monotonic() + self.args.stage_timeout
        review: asyncio.Task[Review] | None = None
        inference_started: float | None = None
        try:
            while True:
                self.check_interruption()
                observation, camera, error = self.bridge.sample()
                if error:
                    raise LiveFailure(error)
                assert observation is not None and camera is not None
                self.capture(observation, camera)
                if monotonic() >= deadline:
                    raise LiveFailure(f"{subtask.name}等待控制器回执超时")
                events = self.bridge.drain()
                # Persist the whole batch before handling an event that ends the run.
                for event in events:
                    audit(self.run, "controller_event", **event.model_dump())
                for event in events:
                    if event.phase == "inferencing":
                        self.update("VLA 推理中，Agent 正在核查现场", event.detail)
                        inference_started = monotonic()
                    elif event.phase == "executing":
                        self.update("控制器正在执行", event.detail)
                    elif event.phase == "progress":
                        self.update("控制器正在执行", event.detail, event.percent)
                    elif event.phase == "succeeded":
                        inspection = self.inspect("controller_receipt", event.detail)
                        if inspection["runtime_check"]["status"] != "ok":
                            raise LiveFailure("收到完成回执，但 Runtime 检查需要复核")
                        self.bridge.complete(command)
                        self.state.report_subtask(
                            self.run.number,
                            subtask.id,
                            "completed",
                            "控制器验收通过，Agent 确认本步完成",
                            event.detail,
                            100,
                        )
                        return
                    elif event.phase in {"failed", "stopped"}:
                        raise LiveFailure(event.detail)
                if (
                    inference_started is not None
                    and camera.received_at > inference_started
                ):
                    review = asyncio.create_task(
                        self.review(subtask, observation, camera)
                    )
                    inference_started = None
                if review is not None and review.done():
                    verdict = review.result()
                    review = None
                    inspected = self.inspect(
                        "qwen_inference_guard",
                        verdict.note,
                        abnormal=not verdict.permit,
                    )
                    audit(
                        self.run,
                        "agent_decision",
                        command_id=command.command_id,
                        permit=verdict.permit,
                        observation=verdict.note,
                    )
                    if (
                        not verdict.permit
                        or inspected["runtime_check"]["status"] != "ok"
                    ):
                        raise LiveFailure(f"Agent 暂停放行。{verdict.note}")
                    self.bridge.release(command)
                    self.update("Agent 已放行当前动作", verdict.note)
                await asyncio.sleep(0.08)
        finally:
            if review is not None:
                review.cancel()
                with suppress(asyncio.CancelledError, LiveFailure):
                    await review

    async def observe_only(self) -> None:
        """Verify the observation path without sending an inference command."""
        observation, camera = await self.wait_for_camera()
        self.update("只读观测已接入，正在核查首帧", observation.detail)
        review = asyncio.create_task(self.review(self.current, observation, camera))
        try:
            while not review.done():
                self.check_interruption()
                sample, frame, error = self.bridge.sample()
                if error:
                    raise LiveFailure(error)
                assert sample is not None and frame is not None
                self.capture(sample, frame)
                await asyncio.sleep(0.1)
            result = review.result()
            self.inspect(
                "qwen_inference_guard", result.note, abnormal=not result.permit
            )
            self.state.record_report_finish(
                {
                    "status": "observation_complete",
                    "summary": f"已核查实时相机与控制器状态。{result.note}",
                },
                None,
            )
        finally:
            if not review.done():
                review.cancel()
                with suppress(asyncio.CancelledError):
                    await review

    async def fail(self, reason: str) -> str:
        """Stop active motion before recording a blocked run."""
        self.bridge.stop(reason)
        self.state.emit(RuntimeStatusEvent("vla", "failed", reason))
        self.inspect("stop_request", reason, abnormal=True)
        self.state.report_subtask(
            self.run.number,
            self.current.id,
            "blocked",
            "Agent 停止本轮，等待复核",
            reason,
            None,
        )
        deadline = monotonic() + 5
        _, pending = self.bridge.termination()
        while pending and monotonic() < deadline:
            await asyncio.sleep(0.1)
            _, pending = self.bridge.termination()
        for event in self.bridge.drain():
            audit(self.run, "controller_event", **event.model_dump())
        detail = f"{reason}。停止回执仍在等待。" if pending else reason
        audit(
            self.run, "termination", reason=reason, stop_pending=pending, mode=self.mode
        )
        self.state.record_report_finish({"status": "failed", "summary": detail}, False)
        return detail

    async def plan_order(self, opening: PlanningStep) -> None:
        """Give Qwen the selected steps and publish its operator-facing summary."""
        context = {
            "orderId": self.task.id,
            "itemSkuId": self.run.request["sku"],
            "tasklistId": self.run.request["template"],
            "工序": [
                {"步骤": step.name, "验收": step.checkpoints}
                for step in self.task.subtasks
            ],
        }
        audit(self.run, "order_selected", **context)
        self.state.record_planning_step(self.run.number, opening)
        analysis = asyncio.create_task(
            analyze_order(self.args.base_url, context, self.args.review_timeout)
        )
        try:
            while not analysis.done():
                self.check_interruption()
                await asyncio.sleep(0.1)
            note = analysis.result()
        except (httpx.HTTPError, TimeoutError, ValueError) as exc:
            raise LiveFailure(
                f"Qwen 订单分析失败，未下发技能。{exc or type(exc).__name__}"
            ) from exc
        finally:
            if not analysis.done():
                analysis.cancel()
                with suppress(asyncio.CancelledError):
                    await analysis
        self.state.record_planning_step(
            self.run.number,
            PlanningStep(
                title="Qwen 工序分析",
                summary=note,
                reason=note,
                narrative=note,
                evidence=f"商品 {context['itemSkuId']} · {context['tasklistId']}",
            ),
        )
        audit(self.run, "order_analysis", summary=note)

    async def run_order(self) -> str | None:
        """Carry out one selected tasklist with isolated run IDs."""
        self.state.begin_planner_session()
        self.state.emit(RunStartedEvent())
        self.state.emit(RuntimeStatusEvent("vla", "starting"))
        try:
            run_id = self.bridge.open_run(self.run.number)
        except BridgeConflict as exc:
            return str(exc)
        try:
            audit(
                self.run,
                "run_started",
                run_id=run_id,
                mode=self.mode,
                order_id=self.task.id,
            )
            steps = self.task.planning_steps()
            if isinstance(self.state, OrderDashboard):
                await self.plan_order(steps[0])
                steps = steps[1:]
            for step in steps:
                self.state.record_planning_step(self.run.number, step)
            await self.wait_for_camera()
            self.state.emit(RuntimeStatusEvent("vla", "ready"))
            if self.bridge.execute:
                if isinstance(self.state, OrderDashboard) and not self.args.mock:
                    await asyncio.to_thread(
                        self.state.queue.recheck,
                        self.task.id,
                        self.run.request["sku"],
                        self.run.request["open_time"],
                    )
                    self.check_interruption()
                for subtask in self.task.subtasks:
                    self.current = subtask
                    await self.execute_skill(run_id, subtask)
                actor = "模拟控制器" if self.args.mock else "控制器"
                self.state.record_report_finish(
                    {
                        "status": f"{self.mode}_complete",
                        "summary": f"{actor}已确认 {len(self.task.subtasks)} 项子任务完成。",
                    },
                    True,
                )
            else:
                await self.observe_only()
        except (LiveFailure, BridgeConflict, OSError, ValueError) as exc:
            return await self.fail(str(exc))
        finally:
            self.bridge.close()
        return None


def run_selected(
    state: DashboardState,
    bridge: Bridge,
    run: ClaimedTask,
    default_task: ReplayTask,
    args: argparse.Namespace,
) -> str | None:
    """Bind a fresh supervisor and persist success only after the final receipt."""
    if not isinstance(state, OrderDashboard):
        return asyncio.run(
            Supervisor(state, bridge, run, default_task, args).run_order()
        )
    order = Order(
        run.request["task_id"], run.request["sku"], "running", run.request["template"]
    )
    success = False
    try:
        task = state.queue.task(order)
        error = asyncio.run(Supervisor(state, bridge, run, task, args).run_order())
        report = state.execution_report(run.number)
        success = (
            error is None
            and not state.task_finalization_cancelled
            and report is not None
            and all(row["status"] == "completed" for row in report["subtasks"])
        )
        return error
    finally:
        state.finish_order(order, success)


def main() -> None:
    """Start a live or mock dashboard using a selected order from tasklist."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default="http://127.0.0.1:18077/v1")
    parser.add_argument("--keruyun", action="store_true", help="同步客如云订单")
    parser.add_argument("--keruyun-config", type=Path, default=DEFAULT_CONFIG)
    parser.add_argument("--sku-map", type=Path, default=HERE / "sku_map.json")
    parser.add_argument("--orders-db", type=Path, default=DEFAULT_DB)
    parser.add_argument(
        "--order-window-hours", type=float, default=2, help="滚动查询范围，默认 2 小时"
    )
    parser.add_argument(
        "--order-sync-seconds",
        type=float,
        default=5,
        help="两次订单同步间隔，默认 5 秒",
    )
    parser.add_argument(
        "--order-reconcile-minutes",
        type=float,
        default=30,
        help="完整对账间隔，默认 30 分钟",
    )
    parser.add_argument(
        "--auto-orders", action="store_true", help="空闲时自动领取下一单"
    )
    parser.add_argument(
        "--list-orders", action="store_true", help="同步并查询订单池后退出，不领取"
    )
    parser.add_argument("--port", type=int, default=44080)
    parser.add_argument("--tasklist", type=Path, default=DEMO / "tasklist.json")
    parser.add_argument("--task-id")
    parser.add_argument("--output-dir", type=Path, default=ROOT / "runs")
    parser.add_argument("--review-timeout", type=float, default=115)
    parser.add_argument("--stage-timeout", type=float, default=180)
    parser.add_argument("--heartbeat-timeout", type=float, default=5)
    parser.add_argument("--connect-timeout", type=float, default=20)
    parser.add_argument(
        "--execute", action="store_true", help="Permit VLA actuation after Agent review"
    )
    parser.add_argument(
        "--mock", action="store_true", help="Use the bundled simulated VLA"
    )
    parser.add_argument(
        "--mock-fail-skill", help="Inject a controller failure in this mock skill"
    )
    fixture_root = Path(os.environ.get("RPENT_COFFEE_BUNDLE") or ROOT)
    parser.add_argument(
        "--mock-frames", type=Path, default=fixture_root / "integration/mock-frames"
    )
    args = parser.parse_args()
    for name in (
        "review_timeout",
        "stage_timeout",
        "heartbeat_timeout",
        "connect_timeout",
    ):
        value = vars(args)[name]
        if value <= 0 or not math.isfinite(value):
            parser.error(f"--{name.replace('_', '-')} needs a positive finite value")
    if args.mock and not (args.mock_frames / "grind.png").is_file():
        parser.error("Mock camera assets require RPENT_COFFEE_BUNDLE or --mock-frames")
    if args.mock_fail_skill and not args.mock:
        parser.error("--mock-fail-skill requires mock mode")
    if args.mock and args.execute:
        parser.error("--mock and --execute cannot be combined")
    if args.auto_orders and not (args.mock or args.execute):
        parser.error("--auto-orders requires mock or live --execute")
    if (args.keruyun or args.list_orders or args.auto_orders) and args.task_id:
        parser.error("客如云模式按 SKU 选模板，不能指定 --task-id")
    mode = "mock" if args.mock else "live" if args.execute else "observe"
    queue = None
    try:
        if args.keruyun or args.list_orders or args.auto_orders:
            queue = OrderQueue(
                Keruyun(args.keruyun_config),
                args.orders_db,
                mode,
                args.tasklist,
                args.sku_map,
                policy=SyncPolicy(
                    args.order_window_hours,
                    args.order_sync_seconds,
                    args.order_reconcile_minutes,
                ),
            )
            if args.list_orders:
                sys.stdout.write(
                    json.dumps(queue.snapshot(), ensure_ascii=False, indent=2) + "\n"
                )
                return
            task = next(iter(queue.templates.values()))
        else:
            task = load_task(args.tasklist, args.task_id)
    except (OSError, ValueError, sqlite3.Error) as exc:
        parser.error(str(exc))
    execute = args.mock or args.execute
    if execute and any(not subtask.instruction for subtask in task.subtasks):
        parser.error("VLA execution requires instruction on every subtask")
    output = args.output_dir / f"{mode}-{datetime.now().astimezone():%Y%m%d-%H%M%S-%f}"
    init_output_dir(output)
    bridge = Bridge(timeout=args.heartbeat_timeout, execute=execute)
    spec = {
        "task": {
            "command": "/rpent-task",
            "usage": "/rpent-task <task_id>",
            "fields": ({"name": "task_id", "choices": (task.id,)},),
            "display": task.title.replace("{", "{{").replace("}", "}}"),
            "output_slug": "{task_id}",
        },
        "runtime_components": (
            {"name": "vla", "label": "VLA 与控制器", "scope": "unique"},
            {"name": "review", "label": "Qwen 核验", "scope": "unique"},
        ),
        "primitives": (),
        "live": {
            "mode": mode,
            "order_title": "等待客如云订单" if queue else task.order,
            "start_command": f"/rpent-task {task.id}",
        },
    }
    options = {
        "output_dir": output,
        "task_plan": task.dashboard_plan(),
        "dashboard_spec": spec,
    }
    state = (
        OrderDashboard(queue, args.auto_orders, **options)
        if queue
        else DashboardState(**options)
    )
    server = LiveServer(
        bridge,
        state=state,
        language="zh-cn",
        planner="api",
        model=f"openai-chat:{MODEL}",
        base_url=args.base_url,
        port=args.port,
    )
    url = server.start()
    logger.info("Dashboard %s | artifacts %s", url, output)
    worker = (
        Worker(MockVLA(args.mock_frames, args.mock_fail_skill), url)
        if args.mock
        else None
    )
    thread = None
    if worker is not None:
        thread = Thread(target=worker.run, daemon=True)
        thread.start()

    def shutdown(*_args) -> None:
        if isinstance(state, OrderDashboard):
            state.stopped.set()
        bridge.stop("Agent 进程退出")
        state.request_shutdown()

    signal.signal(signal.SIGTERM, shutdown)
    signal.signal(signal.SIGINT, shutdown)
    controller = DashboardSessionController(
        state=state,
        start_shared=lambda: ([], {}),
        run_task=lambda run, _shared: run_selected(state, bridge, run, task, args),
    )
    sync_thread = None
    if isinstance(state, OrderDashboard):
        sync_thread = Thread(target=state.poll, name="coffee-order-sync", daemon=True)
        sync_thread.start()
    try:
        controller.run()
    finally:
        if isinstance(state, OrderDashboard):
            state.stopped.set()
        if worker is not None and thread is not None:
            worker.shutdown.set()
            thread.join(timeout=2)
        if sync_thread is not None:
            sync_thread.join(timeout=2)


if __name__ == "__main__":
    main()
