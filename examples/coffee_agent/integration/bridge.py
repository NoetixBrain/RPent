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

"""Versioned loopback transport for coffee VLA adapters."""

from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass, field
from threading import RLock
from time import monotonic
from typing import Annotated, Literal
from uuid import uuid4

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field, model_validator

PREFIX = "/api/vla/v1"
Identifier = Annotated[str, Field(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,79}$")]
Detail = Annotated[str, Field(max_length=500)]
Phase = Literal[
    "inferencing", "executing", "progress", "succeeded", "failed", "stopped"
]


class WireModel(BaseModel):
    """Immutable, strictly named fields exchanged with an adapter."""

    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)


class Command(WireModel):
    """A subtask instruction and its native completion criteria."""

    run_id: Identifier
    command_id: Identifier
    order_id: Identifier
    task_id: Identifier
    skill: Identifier
    instruction: Annotated[str, Field(min_length=1, max_length=500)]
    checkpoints: tuple[str, ...]


class Observation(WireModel):
    """Latest camera sample and controller health from one adapter."""

    adapter_id: Identifier
    ready: bool
    fault: Detail = ""
    detail: Detail = ""
    image: (
        Annotated[
            str, Field(pattern=r"^data:image/(jpeg|png);base64,", max_length=2_000_000)
        ]
        | None
    ) = None


class WorkerEvent(WireModel):
    """Correlated inference, execution, or stop acknowledgement."""

    adapter_id: Identifier
    run_id: Identifier
    command_id: Identifier
    event_id: Identifier
    phase: Phase
    percent: Annotated[int, Field(ge=0, le=99)] | None = None
    detail: Detail = ""

    @model_validator(mode="after")
    def check_evidence(self) -> WorkerEvent:
        """Require observable details with terminal events."""
        if self.phase in {"succeeded", "failed", "stopped"} and not self.detail:
            raise ValueError("Terminal events require receipt or failure evidence")
        if self.percent is not None and self.phase != "progress":
            raise ValueError("Percent belongs to progress events")
        return self


class StopRequest(WireModel):
    """Target the run visible in the operator's page."""

    generation: Annotated[int, Field(ge=1)]


class BridgeConflict(ValueError):
    """A request conflicts with the current command lifecycle."""


@dataclass(frozen=True)
class CameraSample:
    """A frame and its local receipt time."""

    image: str
    received_at: float


@dataclass
class _Active:
    command: Command
    adapter_id: str
    phase: str = "offered"
    permit: bool = False
    stop_reason: str = ""
    events: list[WorkerEvent] = field(default_factory=list)


class Bridge:
    """Serialize adapter events, command delivery, and Agent release decisions."""

    def __init__(self, *, timeout: float, execute: bool) -> None:
        self.timeout = timeout
        self.execute = execute
        self._lock = RLock()
        self._generation: int | None = None
        self._run_id: str | None = None
        self._active: _Active | None = None
        self._observation: Observation | None = None
        self._observation_at = 0.0
        self._camera: CameraSample | None = None
        self._abort = ""
        self._receipts: OrderedDict[str, WorkerEvent] = OrderedDict()

    def open_run(self, generation: int) -> str:
        """Reserve one run while any preceding stop has been acknowledged."""
        with self._lock:
            if self._active is not None or self._run_id is not None:
                raise BridgeConflict("上一条指令仍在运行或等待停止回执")
            self._run_id = uuid4().hex
            self._generation = generation
            self._abort = ""
            return self._run_id

    def observe(self, observation: Observation) -> None:
        """Accept the owner's current camera and controller state."""
        with self._lock:
            if (
                self._active is not None
                and self._active.adapter_id != observation.adapter_id
            ):
                raise BridgeConflict("当前指令属于另一个适配器")
            now = monotonic()
            if (
                self._observation is None
                or observation.adapter_id != self._observation.adapter_id
            ):
                self._camera = None
            self._observation = observation
            self._observation_at = now
            if observation.image is not None:
                self._camera = CameraSample(observation.image, now)
            if self._active is not None and (
                observation.fault or not observation.ready
            ):
                self.stop(observation.fault or "控制器已退出就绪状态")

    def sample(self) -> tuple[Observation | None, CameraSample | None, str]:
        """Return current data and a health error when data is unavailable."""
        with self._lock:
            now = monotonic()
            observation = self._observation
            camera = self._camera
            if observation is None or now - self._observation_at > self.timeout:
                error = "适配器心跳超时"
            elif observation.fault or not observation.ready:
                error = observation.fault or "控制器未就绪"
            elif camera is None or now - camera.received_at > self.timeout:
                error = "相机观测超时"
            else:
                error = ""
            return observation, camera, error

    def offer(self, command: Command) -> None:
        """Offer one inference command for the current ready adapter."""
        with self._lock:
            observation, _, error = self.sample()
            if self._abort or error:
                raise BridgeConflict(self._abort or error)
            if (
                not self.execute
                or self._run_id != command.run_id
                or self._active is not None
            ):
                raise BridgeConflict("当前会话无法签发 VLA 指令")
            assert observation is not None
            self._active = _Active(command, observation.adapter_id)

    def poll(self, adapter_id: str) -> dict:
        """Return this adapter's command and execution permission."""
        with self._lock:
            active = self._active
            if active is None or active.adapter_id != adapter_id:
                return {"command": None, "permit": False, "stop_reason": ""}
            if active.phase not in {"succeeded", "stopped"}:
                _, _, error = self.sample()
                if error:
                    self.stop(error)
            return {
                "command": active.command.model_dump(),
                "permit": active.permit
                and not active.stop_reason
                and active.phase in {"inferencing", "executing"},
                "stop_reason": active.stop_reason if active.phase != "stopped" else "",
                "phase": active.phase,
            }

    def event(self, event: WorkerEvent) -> bool:
        """Apply an event once and return whether it was a duplicate."""
        with self._lock:
            if existing := self._receipts.get(event.event_id):
                if existing != event:
                    raise BridgeConflict("同一 event_id 的内容发生变化")
                return True
            active = self._active
            if (
                active is None
                or event.adapter_id != active.adapter_id
                or event.run_id != active.command.run_id
                or event.command_id != active.command.command_id
            ):
                raise BridgeConflict("事件与当前 VLA 指令不匹配")
            if event.phase in {"inferencing", "executing", "succeeded"}:
                _, _, error = self.sample()
                if error:
                    self.stop(error)
                    raise BridgeConflict(error)
            previous = active.phase
            if event.phase != "stopped" and (
                active.stop_reason or previous in {"failed", "stopped", "succeeded"}
            ):
                raise BridgeConflict("指令已经关闭，等待控制器停止回执")
            legal = {
                "inferencing": previous == "offered",
                "executing": previous == "inferencing" and active.permit,
                "progress": previous == "executing" and active.permit,
                "succeeded": previous == "executing" and active.permit,
                "failed": True,
                "stopped": previous not in {"succeeded", "stopped"},
            }
            if not legal[event.phase]:
                raise BridgeConflict(f"不能从 {previous} 接收 {event.phase}")
            active.events.append(event)
            if event.phase != "progress":
                active.phase = event.phase
            self._receipts[event.event_id] = event
            if len(self._receipts) > 4096:
                self._receipts.popitem(last=False)
            if event.phase == "stopped" and self._run_id is None:
                self._active = None
            return False

    def drain(self) -> tuple[WorkerEvent, ...]:
        """Move pending events to the supervising run."""
        with self._lock:
            if self._active is None:
                return ()
            events = tuple(self._active.events)
            self._active.events.clear()
            return events

    def release(self, command: Command) -> None:
        """Allow the accepted command to enter physical execution."""
        with self._lock:
            active = self._active
            _, _, error = self.sample()
            if self._abort or error:
                raise BridgeConflict(self._abort or error)
            if (
                active is None
                or active.command != command
                or active.phase != "inferencing"
            ):
                raise BridgeConflict("当前指令尚未进入 VLA 推理")
            active.permit = True

    def complete(self, command: Command) -> None:
        """Close a command after its controller success receipt."""
        with self._lock:
            active = self._active
            if (
                active is None
                or active.command != command
                or active.phase != "succeeded"
            ):
                raise BridgeConflict("找不到控制器成功回执")
            if self._abort:
                raise BridgeConflict(self._abort)
            self._active = None

    def stop(self, reason: str, generation: int | None = None) -> bool:
        """Withdraw physical execution permission and request a stop."""
        with self._lock:
            if generation is not None and self._generation != generation:
                raise BridgeConflict("停止请求来自旧的任务页面")
            if self._run_id is None:
                return False
            if not self._abort:
                self._abort = reason
            active = self._active
            if active is not None and active.phase not in {"succeeded", "stopped"}:
                active.stop_reason = self._abort
                active.permit = False
                return True
            return False

    def termination(self) -> tuple[str, bool]:
        """Return the interruption reason and whether a stop is still pending."""
        with self._lock:
            active = self._active
            pending = bool(active and active.stop_reason and active.phase != "stopped")
            return self._abort, pending

    def close(self) -> None:
        """Release the run while retaining an unacknowledged stop command."""
        with self._lock:
            if self._active is not None and self._active.phase not in {
                "succeeded",
                "stopped",
            }:
                self.stop("Agent 会话关闭")
            else:
                self._active = None
            self._run_id = self._generation = None


def router_for(bridge: Bridge) -> APIRouter:
    """Expose the worker and operator endpoints on the loopback dashboard."""
    router = APIRouter(prefix=PREFIX)

    @router.post("/observation")
    def report_observation(observation: Observation) -> dict:
        try:
            bridge.observe(observation)
        except BridgeConflict as exc:
            raise HTTPException(409, str(exc)) from exc
        return {"ok": True}

    @router.get("/command")
    def fetch_command(adapter_id: Identifier) -> dict:
        return bridge.poll(adapter_id)

    @router.post("/event")
    def report_event(event: WorkerEvent) -> dict:
        try:
            duplicate = bridge.event(event)
        except BridgeConflict as exc:
            raise HTTPException(409, str(exc)) from exc
        return {"ok": True, "duplicate": duplicate}

    @router.get("/status")
    def status() -> dict:
        observation, camera, error = bridge.sample()
        reason, pending = bridge.termination()
        return {
            "ready": not error,
            "observe_only": not bridge.execute,
            "adapter_id": observation.adapter_id if observation else None,
            "camera_received": camera is not None,
            "detail": error or (observation.detail if observation else ""),
            "stop_reason": reason,
            "stop_pending": pending,
        }

    @router.post("/stop")
    def stop(request: StopRequest) -> dict:
        try:
            pending = bridge.stop("操作者请求停止当前任务", request.generation)
        except BridgeConflict as exc:
            raise HTTPException(409, str(exc)) from exc
        return {"ok": True, "stop_pending": pending}

    return router
