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

"""Run a VLA and robot driver in its own Python environment."""

from __future__ import annotations

import argparse
import base64
import json
import logging
import signal
from dataclasses import dataclass, field
from importlib import import_module
from threading import Event, Thread
from time import monotonic
from typing import Any, Protocol, TypedDict
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import ProxyHandler, Request, build_opener
from uuid import uuid4

logger = logging.getLogger("vla_adapter")


class Command(TypedDict):
    """The instruction supplied to the policy and the native verifier."""

    run_id: str
    command_id: str
    order_id: str
    task_id: str
    skill: str
    instruction: str
    checkpoints: list[str]


@dataclass(frozen=True)
class View:
    """One freshly captured head image and the controller's current status."""

    ready: bool
    frame: bytes | None = None
    detail: str = ""
    fault: str = ""
    image_type: str = "jpeg"


class Driver(Protocol):
    """Policy and controller calls provided by the robot host."""

    def observe(self) -> View:
        """Read a fresh frame and the controller health without motion."""
        ...

    def infer(self, command: Command, cancelled: Event) -> Any:
        """Predict the first action chunk without applying it."""
        ...

    def execute(self, command: Command, prediction: Any, feedback: Feedback) -> str:
        """Execute the permitted skill and return verified completion evidence."""
        ...

    def stop(self, reason: str) -> None:
        """Stop or hold the controller and return after it acknowledges."""
        ...


class AdapterClient:
    """Correlate HTTP feedback with the Agent's current command."""

    def __init__(self, url: str) -> None:
        self.base = url.rstrip("/") + "/api/vla/v1"
        self.adapter_id = uuid4().hex
        self.http = build_opener(ProxyHandler({}))

    def _request(self, resource: str, payload: dict | None = None) -> dict:
        request = Request(
            self.base + resource,
            data=json.dumps(payload).encode() if payload is not None else None,
            headers={"Content-Type": "application/json"},
        )
        with self.http.open(request, timeout=1.5) as response:
            return json.load(response)

    def observe(self, view: View) -> None:
        """Send fresh telemetry from the existing controller process."""
        payload = {
            "adapter_id": self.adapter_id,
            "ready": view.ready,
            "detail": view.detail[:500],
            "fault": view.fault[:500],
        }
        if view.frame is not None:
            encoded = base64.b64encode(view.frame).decode("ascii")
            payload["image"] = f"data:image/{view.image_type};base64,{encoded}"
        self._request("/observation", payload)

    def poll(self) -> dict:
        """Get the command, permission, and any stop request for this worker."""
        return self._request("/command?" + urlencode({"adapter_id": self.adapter_id}))

    def event(
        self,
        command: Command,
        phase: str,
        detail: str = "",
        percent: int | None = None,
    ) -> None:
        """Send one event with the same ID on transport retry."""
        payload = {
            "adapter_id": self.adapter_id,
            "run_id": command["run_id"],
            "command_id": command["command_id"],
            "event_id": uuid4().hex,
            "phase": phase,
            "detail": detail[:500],
            "percent": percent,
        }
        for attempt in range(2):
            try:
                self._request("/event", payload)
                return
            except HTTPError:
                raise
            except OSError:
                if attempt:
                    raise


@dataclass
class _Work:
    command: Command
    cancel: Event = field(default_factory=Event)
    permit: Event = field(default_factory=Event)
    verified: Event = field(default_factory=Event)
    error: str = ""
    thread: Thread | None = None


class Feedback:
    """Progress and cancellation handle for the controller loop."""

    def __init__(self, client: AdapterClient, work: _Work) -> None:
        self._client = client
        self._work = work

    @property
    def cancelled(self) -> Event:
        """Check this event between action chunks and while waiting for state."""
        return self._work.cancel

    def progress(self, percent: int | None, detail: str) -> None:
        """Publish progress measured by the controller or the skill verifier."""
        if not self.cancelled.is_set():
            self._client.event(self._work.command, "progress", detail, percent)


class Worker:
    """Keep observation and stop polling active during VLA inference."""

    def __init__(self, driver: Driver, url: str, *, heartbeat_s: float = 0.7) -> None:
        self.driver = driver
        self.client = AdapterClient(url)
        self.heartbeat_s = heartbeat_s
        self.shutdown = Event()
        self._work: _Work | None = None
        self._last_command: str | None = None
        self._stopped: str | None = None
        self._stop_error = ""

    def _observe(self) -> None:
        while not self.shutdown.is_set():
            try:
                view = self.driver.observe()
            except Exception as exc:
                view = View(False, fault=f"读取真机观测失败：{exc}")
            if self._stop_error:
                view = View(
                    False,
                    view.frame,
                    fault=self._stop_error,
                    image_type=view.image_type,
                )
            try:
                self.client.observe(view)
            except (OSError, ValueError):
                logger.debug("Agent observation link is unavailable", exc_info=True)
            self.shutdown.wait(self.heartbeat_s)

    def _run_command(self, work: _Work) -> None:
        command = work.command
        try:
            self.client.event(command, "inferencing", "VLA 已收到指令，开始推理")
            prediction = self.driver.infer(command, work.cancel)
            while not work.permit.wait(0.1):
                if work.cancel.is_set():
                    return
            if work.cancel.is_set():
                return
            self.client.event(command, "executing", "控制器开始执行已放行的动作")
            evidence = self.driver.execute(
                command, prediction, Feedback(self.client, work)
            )
            if work.cancel.is_set():
                return
            if not evidence or not evidence.strip():
                raise ValueError("执行接口必须返回非空的完成回执")
            work.verified.set()
            self.client.event(command, "succeeded", evidence)
        except Exception as exc:
            if not work.cancel.is_set():
                work.error = f"{type(exc).__name__}: {exc}"
                logger.error("Command %s failed: %s", command["command_id"], work.error)
                try:
                    self.client.event(command, "failed", work.error)
                except OSError:
                    logger.debug(
                        "Agent did not receive the failure event", exc_info=True
                    )

    def _stop(self, command: Command, reason: str, *, report: bool) -> None:
        key = command["command_id"]
        if self._work is not None and self._work.command["command_id"] == key:
            self._work.cancel.set()
        if key != self._stopped:
            try:
                self.driver.stop(reason)
            except Exception as exc:
                self._stop_error = f"控制器停止失败：{exc}"
                logger.error("%s", self._stop_error)
                return
            self._stopped = key
            self._stop_error = ""
        if report:
            try:
                self.client.event(command, "stopped", f"控制器确认停止。{reason}")
            except OSError:
                logger.debug("Agent stop acknowledgement pending", exc_info=True)

    def run(self) -> None:
        """Poll until shutdown, stopping active motion on communication loss."""
        Thread(target=self._observe, name="robot-observation", daemon=True).start()
        last_poll = monotonic()
        try:
            while not self.shutdown.is_set():
                work = self._work
                try:
                    control = self.client.poll()
                    last_poll = monotonic()
                except (OSError, ValueError):
                    if work is not None and monotonic() - last_poll >= 3:
                        self._stop(work.command, "Agent 指令连接中断", report=False)
                    self.shutdown.wait(0.15)
                    continue
                command = control["command"]
                if command is not None and control["stop_reason"]:
                    self._stop(command, control["stop_reason"], report=True)
                elif work is not None and work.error:
                    self._stop(work.command, work.error, report=True)
                elif (
                    work is not None
                    and command != work.command
                    and not work.verified.is_set()
                ):
                    self._stop(
                        work.command, "Agent 已丢失当前指令，停止动作", report=False
                    )
                elif (
                    work is not None
                    and work.cancel.is_set()
                    and command == work.command
                ):
                    self._stop(work.command, "适配器已中止执行", report=True)
                elif work is not None and command == work.command and control["permit"]:
                    work.permit.set()

                if (
                    work is not None
                    and work.thread is not None
                    and not work.thread.is_alive()
                ):
                    self._work = None
                if (
                    self._work is None
                    and command is not None
                    and control["phase"] == "offered"
                    and not control["stop_reason"]
                    and command["command_id"] != self._last_command
                ):
                    self._last_command = command["command_id"]
                    work = _Work(command)
                    work.thread = Thread(
                        target=self._run_command, args=(work,), daemon=True
                    )
                    self._work = work
                    work.thread.start()
                self.shutdown.wait(0.15)
        finally:
            if self._work is not None:
                self._stop(self._work.command, "适配器进程退出", report=True)


def main() -> None:
    """Bring an SDK-specific factory into the generic adapter process."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--driver", required=True, help="Importable module:factory")
    parser.add_argument("--url", default="http://127.0.0.1:44080")
    args = parser.parse_args()
    module, delimiter, factory = args.driver.partition(":")
    if not module or not delimiter or not factory:
        parser.error("--driver expects module:factory")
    logging.basicConfig(
        format="%(asctime)s %(levelname)s %(message)s", level=logging.INFO
    )
    driver = getattr(import_module(module), factory)()
    worker = Worker(driver, args.url)
    signal.signal(signal.SIGTERM, lambda *_: worker.shutdown.set())
    signal.signal(signal.SIGINT, lambda *_: worker.shutdown.set())
    logger.info("VLA adapter %s", worker.client.adapter_id)
    worker.run()


if __name__ == "__main__":
    main()
