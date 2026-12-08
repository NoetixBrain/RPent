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

"""Load an order, its reference decomposition, and its observation source."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, PositiveInt, TypeAdapter

from rpent.dashboard.execution_report import PlannedSubtask, PlanningStep, TaskPlan


class ReplaySubtask(PlannedSubtask):
    """Reference step with individually observable completion criteria."""

    checkpoints: tuple[Annotated[str, Field(min_length=1, max_length=150)], ...] = (
        Field(min_length=1, max_length=5)
    )
    why: str = Field(default="", max_length=240)
    instruction: str | None = Field(default=None, min_length=1, max_length=500)
    skill: str | None = Field(
        default=None, pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,79}$"
    )

    @property
    def name(self) -> str:
        return self.label or self.title


class VideoMetadata(BaseModel):
    """Recording metadata for hosts with only an FFmpeg decoder."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    fps: PositiveInt
    total_frames: PositiveInt
    width: PositiveInt
    height: PositiveInt


class StageMarker(BaseModel):
    """A video's half-open frame range for one tasklist entry."""

    stage_id: str
    start_frame: int = Field(ge=0)
    end_frame: PositiveInt


class ReplayMarkers(BaseModel):
    """The video metadata and stage ranges in a replay playlist."""

    source_fps: PositiveInt
    total_frames: PositiveInt
    stages: tuple[StageMarker, ...] = Field(min_length=1)


class ReplayTask(TaskPlan):
    """One selectable order and its continuous camera recording."""

    id: str = Field(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,79}$")
    order: str = Field(min_length=1, max_length=120)
    planning_context: str = Field(default="", max_length=240)
    subtasks: tuple[ReplaySubtask, ...] = Field(min_length=1, max_length=100)
    video: Path | None = None
    markers: Path = Path("playlist.json")
    video_metadata: VideoMetadata | None = None
    episode: int = Field(default=0, ge=0)
    camera: str = "observation.images.head"
    camera_label: str = "头部相机"
    sample_rate_hz: int = Field(default=3, gt=0)

    def dashboard_plan(self) -> TaskPlan:
        """Publish the supplied order and observable conditions as an RPent plan."""
        return TaskPlan(
            title=self.title,
            subtasks=tuple(
                PlannedSubtask(
                    id=subtask.id,
                    title=subtask.title,
                    label=subtask.label,
                    completion_condition="；".join(subtask.checkpoints),
                )
                for subtask in self.subtasks
            ),
        )

    def planning_steps(self) -> tuple[PlanningStep, ...]:
        """Build the demo's public planning narrative from the selected tasklist."""
        opening = self.planning_context or "我先按这份任务清单确认步骤顺序和验收条件。"
        return (
            PlanningStep(
                title="接到订单",
                evidence=self.order,
                reason=opening,
                summary="按任务清单确认步骤和验收条件。",
                narrative=f"收到「{self.order}」。{opening}",
            ),
            *(
                PlanningStep(
                    title=subtask.name,
                    task_ids=(subtask.id,),
                    evidence="；".join(subtask.checkpoints),
                    reason=subtask.why or f"验收时确认{subtask.checkpoints[-1]}。",
                    summary=f"安排{subtask.name}。",
                    narrative=(
                        subtask.why
                        or f"我会把{subtask.name}单独验收，确认{subtask.checkpoints[-1]}后再继续。"
                    ),
                )
                for subtask in self.subtasks
            ),
        )

    def load_markers(self, *, fps: float, total_frames: int) -> tuple[StageMarker, ...]:
        """Check that the marker file covers the source and the supplied task order."""
        markers = ReplayMarkers.model_validate_json(self.markers.read_bytes())
        if (markers.source_fps, markers.total_frames) != (fps, total_frames):
            raise ValueError(f"Video frame metadata does not match {self.markers}")
        if tuple(item.stage_id for item in markers.stages) != tuple(
            item.id for item in self.subtasks
        ):
            raise ValueError(
                f"Stage IDs in {self.markers} must match the tasklist order"
            )
        cursor = 0
        for stage in markers.stages:
            if stage.start_frame != cursor or stage.end_frame <= cursor:
                raise ValueError(
                    f"{stage.stage_id} needs a contiguous frame range starting at {cursor}"
                )
            cursor = stage.end_frame
        if cursor != total_frames:
            raise ValueError(
                f"Final marker ends at {cursor}; video has {total_frames} frames"
            )
        return markers.stages


def load_task(path: Path, task_id: str | None) -> ReplayTask:
    """Load a selected task, defaulting to the first entry in the tasklist."""
    tasks = TypeAdapter(Annotated[tuple[ReplayTask, ...], Field(min_length=1)])
    entries = tasks.validate_json(path.read_bytes())
    by_id = {entry.id: entry for entry in entries}
    if len(by_id) != len(entries):
        raise ValueError(f"{path} has duplicate task IDs")
    selected_id = task_id or entries[0].id
    if selected_id not in by_id:
        raise ValueError(
            f"Unknown task ID {selected_id!r}. Available IDs: {', '.join(by_id)}"
        )
    selected = by_id[selected_id]
    return selected.model_copy(
        update={
            "video": (path.parent / selected.video).resolve()
            if selected.video is not None
            else None,
            "markers": (path.parent / selected.markers).resolve(),
        }
    )
