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

"""Probe shared dashboard workers with a non-actuating in-memory adapter."""

import io
import time
from concurrent.futures import ThreadPoolExecutor
from threading import Event, Thread

from adapter import View, Worker
from bridge import Command
from lab import emit, laboratory, metrics
from PIL import Image


class Dummy:
    """Wait on an event during inference. Never execute a physical action."""

    def __init__(self):
        pixels = io.BytesIO()
        Image.new("RGB", (8, 8)).save(pixels, "PNG")
        self.frame = pixels.getvalue()
        self.entered = Event()
        self.stopped = Event()
        self.when = None
        self.reason = None
        self.executions = 0

    def observe(self):
        return View(True, self.frame, "lab", image_type="png")

    def infer(self, command, cancelled):
        self.entered.set()
        cancelled.wait(35)

    def execute(self, *args):
        self.executions += 1
        raise AssertionError("The lab never releases the command")

    def stop(self, reason):
        self.when = time.monotonic()
        self.reason = reason
        self.stopped.set()


def mixed(readers: int, delay_ms: int):
    """Compare the operator HTTP route to the worker's own cancellation path."""
    with laboratory(simulated_worker=True) as lab:
        lab.store.reset(1, delay_ms)
        dummy = Dummy()
        adapter = Worker(dummy, str(lab.client.base_url))
        thread = Thread(target=adapter.run, daemon=True)
        thread.start()
        try:
            until = time.monotonic() + 3
            while lab.bridge.sample()[2] and time.monotonic() < until:
                time.sleep(0.01)
            lab.bridge.offer(
                Command(
                    run_id=lab.bridge.open_run(1),
                    command_id="cmd",
                    order_id="lab",
                    task_id="demo",
                    skill="dummy",
                    instruction="wait",
                    checkpoints=("stop",),
                )
            )
            assert dummy.entered.wait(3)
            with ThreadPoolExecutor(readers + 3) as pool:
                work = [pool.submit(lab.timed) for _ in range(readers)]
                assert lab.store.begin.wait(2)
                time.sleep(0.1)
                start = time.monotonic()
                stop = pool.submit(lab.timed, "/api/vla/v1/stop", {"generation": 1})
                probe = pool.submit(lab.timed, "/api/vla/v1/status")
                code, delay, reply = stop.result(timeout=30)
                received = dummy.stopped.wait(3)
                assert received and code == 200 and dummy.executions == 0
                results = [f.result() for f in work]
                assert all(r[0] == 200 for r in results)
                time.sleep(0.4)
                _, pending = lab.bridge.termination()
                assert not pending and dummy.reason == "操作者请求停止当前任务"
                emit(
                    "mixed",
                    readers=readers,
                    orders=1,
                    delay_ms=delay_ms,
                    stop_http_ms=round(1000 * delay, 2),
                    status_ms=round(1000 * probe.result()[1], 2),
                    driver_stop_ms=round(1000 * (dummy.when - start), 2),
                    driver_reason=dummy.reason,
                    pending_on_response=reply.json()["stop_pending"],
                    pending_after_drain=pending,
                    executions=dummy.executions,
                    **metrics([x[1] for x in results]),
                )
        finally:
            adapter.shutdown.set()
            thread.join(3)
            lab.bridge.close()


if __name__ == "__main__":
    for n, ms in [
        (1, 100),
        (4, 100),
        (32, 20),
        (39, 20),
        (40, 20),
        (41, 20),
        (48, 100),
        (56, 100),
        (64, 100),
    ]:
        mixed(n, ms)
