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

"""Exercise the adapter lifecycle with camera fixtures and timed acknowledgements."""

from pathlib import Path
from threading import Event

from adapter import Command, Feedback, View


class MockVLA:
    """Simulate phase transitions and controller evidence with no hardware."""

    def __init__(self, frames: Path, fail_skill: str | None = None) -> None:
        self._frames = {path.stem: path.read_bytes() for path in frames.glob("*.png")}
        self._image = self._frames["grind"]
        self._fail_skill = fail_skill

    def observe(self) -> View:
        """Provide the fixture image as the current mock observation."""
        return View(True, self._image, "模拟控制器已就绪", image_type="png")

    def infer(self, command: Command, cancelled: Event) -> str:
        """Wait for a simulated first chunk."""
        self._image = self._frames.get(command["skill"], self._frames["grind"])
        cancelled.wait(0.65)
        return command["skill"]

    def execute(self, command: Command, prediction: str, feedback: Feedback) -> str:
        """Send progress and one simulated native receipt."""
        for progress in (25, 50, 75, 95):
            if feedback.cancelled.wait(0.3):
                return ""
            if progress == 50 and prediction == self._fail_skill:
                raise RuntimeError(f"模拟控制器故障，技能 {prediction} 执行中断")
            feedback.progress(progress, f"模拟控制器回报 {progress}%")
        return f"模拟控制器确认 {command['task_id']} 验收通过"

    def stop(self, reason: str) -> None:
        """Acknowledge the mock motion stop."""
