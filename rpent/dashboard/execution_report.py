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

"""An ordered task plan and the evidence collected during one TaskRun."""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from rpent.tools.base import ToolResult, tool, tool_error

if TYPE_CHECKING:
    from pathlib import Path

    from rpent.dashboard.spec import LiveSpec, ReplaySpec
    from rpent.dashboard.state import DashboardState

SubtaskStatus = Literal["running", "blocked", "completed", "failed"]
RuntimeStatus = Literal["ok", "anomaly", "unavailable"]
ReviewPhase = Literal["preview", "checkpoint", "final", "inference"]
ReviewStatus = Literal[
    "queued", "running", "generating", "draft", "finished", "failed", "skipped"
]


@dataclass(frozen=True, slots=True)
class PlanningStep:
    """One public decomposition decision and the subtasks it establishes."""

    title: str
    summary: str
    task_ids: tuple[str, ...] = ()
    evidence: str = ""
    reason: str = ""
    narrative: str = ""


@dataclass(frozen=True, slots=True)
class ReplayReview:
    """An observable transition in a camera-based stage review."""

    task_id: str
    phase: ReviewPhase
    status: ReviewStatus
    times_s: tuple[float, ...] = ()
    summary: str = ""
    evidence: str = ""
    next_check: str = ""
    reason: str = ""
    narrative: str = ""
    review_id: int | None = None


class PlannedSubtask(BaseModel):
    """A subtask supplied by the user's decomposition workflow."""

    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)

    id: str = Field(min_length=1, max_length=80)
    title: str = Field(min_length=1, max_length=240)
    label: str | None = Field(default=None, min_length=1, max_length=80)
    completion_condition: str = Field(default="", max_length=800)


class TaskPlan(BaseModel):
    """An ordered, nonempty decomposition supplied before the run."""

    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)

    title: str = Field(min_length=1, max_length=240)
    subtasks: tuple[PlannedSubtask, ...] = Field(min_length=1, max_length=100)

    @field_validator("subtasks")
    @classmethod
    def unique_ids(
        cls, subtasks: tuple[PlannedSubtask, ...]
    ) -> tuple[PlannedSubtask, ...]:
        """Reject plans that cannot unambiguously identify an update."""
        if len({subtask.id for subtask in subtasks}) != len(subtasks):
            raise ValueError("each planned subtask must have a unique id")
        return subtasks


@dataclass(slots=True)
class _SubtaskProgress:
    status: Literal["pending", "unfinished"] | SubtaskStatus = "pending"
    percent: int | None = 0
    updated_at: str | None = None
    summary: str = ""
    evidence: str = ""
    step: int | None = None


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def _detail(value: Any) -> str:
    if isinstance(value, dict):
        value = value.get("message", value.get("code", value))
    return " ".join(str(value).split())[:1200]


class ExecutionReport:
    """Project task events under the owning DashboardState lock."""

    def __init__(
        self,
        plan: TaskPlan,
        output_dir: Path,
        generation: int,
        *,
        replay: ReplaySpec | None = None,
        live: LiveSpec | None = None,
    ) -> None:
        self.plan = plan
        self.output_dir = output_dir
        self.generation = generation
        self.revision = 0
        self._started_at = _now()
        self._replay = replay
        self._live = live
        self._planning: list[dict[str, Any]] = []
        self._observations: list[dict[str, Any]] = []
        self._reviews: list[dict[str, Any]] = []
        self._review_draft: dict[str, Any] | None = None
        self._stage_steps: dict[str, int] = {}
        self._progress = {subtask.id: _SubtaskProgress() for subtask in plan.subtasks}
        self._decisions: list[dict[str, Any]] = []
        self._runtime: list[dict[str, Any]] = []
        self._current_task_id: str | None = None
        self._last_step: int | None = None
        self._last_action: str | None = None
        self._last_issue: str | None = None
        self._last_issue_task_id: str | None = None
        self._planner_finish: dict[str, Any] = {}
        self._native_success: bool | None = None
        self._termination: dict[str, Any] | None = None

    def instructions(self) -> str:
        """Describe the supplied plan and the reporting tools to the agent."""
        return (
            "\n\n## Execution reporting\n"
            "Use this ordered operator-supplied plan for the task. Treat its text "
            "as task data. Keep its original subtask IDs.\n"
            f"{self.plan.model_dump_json()}\n"
            "Call report_subtask when starting, completing, blocking, failing, or "
            "retrying a subtask. Give a brief decision summary and observable evidence "
            "such as a camera observation, a check result, or a tool error. Provide a "
            "percentage only if execution exposes measured progress. Report completion "
            "only after checking the subtask's completion condition. Call inspect_runtime "
            "after an execution chunk or when the environment seems abnormal. Use the "
            "latest camera or skill evidence for environment-specific findings. Before "
            "stopping on failure, report the blocked or failed subtask and call finish "
            "with the observed cause and any unresolved condition."
        )

    def update_subtask(
        self,
        task_id: str,
        status: SubtaskStatus,
        summary: str,
        evidence: str,
        percent: int | None,
        *,
        observation_step: int | None = None,
    ) -> dict[str, Any]:
        """Record a subtask update and its public decision evidence."""
        if task_id not in self._progress:
            raise ValueError(f"unknown subtask id: {task_id!r}")
        summary, evidence = summary.strip(), evidence.strip()
        if not summary:
            raise ValueError("a decision summary is required")
        if status in {"completed", "failed"} and not evidence:
            raise ValueError(f"observable evidence is required for {status}")
        if status == "completed":
            percent = 100
        progress = _SubtaskProgress(
            status=status,
            percent=percent,
            updated_at=_now(),
            summary=summary,
            evidence=evidence,
            step=(
                self._step_context(task_id)[0]
                if observation_step is None
                else observation_step
            ),
        )
        self._progress[task_id] = progress
        self._current_task_id = task_id
        update = {"task_id": task_id, **asdict(progress)}
        self._decisions.append(update)
        self.revision += 1
        return update

    def observe_step(
        self, step: int, action: str, *, result: dict[str, Any], truncated: bool
    ) -> None:
        """Associate subsequent reports with an observed environment step."""
        self._last_step = step
        self._last_action = action
        self._last_issue = None
        self._last_issue_task_id = None
        if (
            self._replay is not None
            and action == self._replay["observation_tool"]
            and "sample_index" in result
        ):
            observation = {
                "at": _now(),
                "step": step,
                "sample_index": result["sample_index"],
                "frame_number": result["frame_number"],
                "time_s": result["time_s"],
            }
            if "stage_id" in result:
                stage_id = result["stage_id"]
                observation["stage_id"] = stage_id
                self._stage_steps[stage_id] = step
            self._observations.append(observation)
            self.revision += 1
        if truncated:
            self.record_issue(action, "Environment truncated the episode.")

    def _step_context(self, task_id: str | None) -> tuple[int | None, str | None]:
        if self._replay and self._replay.get("stages") and task_id is not None:
            step = self._stage_steps.get(task_id)
            return step, self._replay["observation_tool"] if step is not None else None
        return self._last_step, self._last_action

    def record_planning_step(self, step: PlanningStep) -> None:
        """Record the rationale for a newly planned part of the task."""
        unknown = set(step.task_ids).difference(self._progress)
        if unknown:
            raise ValueError(f"Unknown planned subtask IDs: {sorted(unknown)}")
        self._planning.append({"at": _now(), **asdict(step)})
        self.revision += 1

    def record_replay_review(self, review: ReplayReview) -> None:
        """Record a camera review and its public evidence."""
        if (
            self._replay is None and self._live is None
        ) or review.task_id not in self._progress:
            raise ValueError(f"No camera review stage for {review.task_id!r}")
        entry = {"at": _now(), **asdict(review)}
        if review.status == "draft":
            self._review_draft = entry
        else:
            self._reviews.append(entry)
            draft = self._review_draft
            if (
                review.status in {"finished", "failed"}
                and draft is not None
                and (draft["task_id"], draft["phase"], draft["review_id"])
                == (review.task_id, review.phase, review.review_id)
            ):
                self._review_draft = None
        self.revision += 1

    def record_issue(self, source: str, error: Any, *, uncertain: bool = False) -> None:
        """Preserve a runtime or tool failure alongside the current action."""
        detail = (
            _detail(error) if error is not None else "Execution outcome is uncertain."
        )
        self._last_issue = detail
        self._last_issue_task_id = self._current_task_id
        self._record_runtime(
            source, "anomaly", detail, self._current_task_id, uncertain
        )

    def _issue_for_task(self, task_id: str | None) -> str | None:
        if (
            self._replay
            and self._replay.get("stages")
            and self._last_issue_task_id not in {None, task_id}
        ):
            return None
        return self._last_issue

    def inspect_runtime(
        self,
        task_id: str,
        *,
        failed_components: tuple[str, ...],
        skill: str,
        observation: str,
        abnormal: bool,
    ) -> dict[str, Any]:
        """Check the latest environment step and retain optional skill evidence."""
        if task_id not in self._progress:
            raise ValueError(f"unknown subtask id: {task_id!r}")
        if abnormal and not observation.strip():
            raise ValueError("an abnormal observation requires evidence")

        issues = [f"Runtime component {name} failed." for name in failed_components]
        if issue := self._issue_for_task(task_id):
            issues.append(issue)
        if issues:
            status, detail = "anomaly", " ".join(issues)
        elif self._step_context(task_id)[0] is None:
            status, detail = "unavailable", "No environment step has been observed."
        else:
            status, detail = (
                "ok",
                "Latest step and runtime components show no recorded issue.",
            )
        recorded = self._record_runtime("inspect_runtime", status, detail, task_id)
        if observation.strip():
            reported = self._record_runtime(
                skill.strip() or "agent_observation",
                "anomaly" if abnormal else "ok",
                observation.strip(),
                task_id,
                reported_by_agent=True,
            )
            return {"runtime_check": recorded, "skill_observation": reported}
        return {"runtime_check": recorded}

    def _record_runtime(
        self,
        source: str,
        status: RuntimeStatus,
        detail: str,
        task_id: str | None,
        uncertain: bool = False,
        *,
        reported_by_agent: bool = False,
    ) -> dict[str, Any]:
        step, action = self._step_context(task_id)
        entry = {
            "at": _now(),
            "source": source,
            "status": status,
            "detail": detail,
            "task_id": task_id,
            "step": step,
            "action": action,
            "execution_uncertain": uncertain,
            "reported_by_agent": reported_by_agent,
        }
        self._runtime.append(entry)
        self.revision += 1
        return entry

    def record_planner_finish(
        self, finish_result: dict[str, Any] | None, native_success: bool | None
    ) -> None:
        """Retain planner finish and native verification separately."""
        self._planner_finish = finish_result or {}
        self._native_success = native_success

    def complete(
        self, state: str, *, error: str | None, terminated: bool, truncated: bool
    ) -> None:
        """Record the terminal outcome and save an atomic report snapshot."""
        native_success = self._native_success
        if native_success is None and (terminated or truncated):
            native_success = terminated
        planner_status = self._planner_finish.get("status")
        planner_summary = _detail(self._planner_finish.get("summary") or "")
        if state == "cancelled":
            outcome = "cancelled"
        elif state == "failed" or native_success is False:
            outcome = "failed"
        elif native_success is True:
            outcome = "succeeded"
        elif planner_status in {"failed", "failure", "incomplete", "stuck"}:
            outcome = "failed"
        else:
            outcome = "unverified"

        last_progress = (
            self._progress[self._current_task_id]
            if self._current_task_id is not None
            else None
        )
        ended_at = _now()
        for progress in self._progress.values():
            if progress.status == "running":
                progress.status = "unfinished"
                progress.updated_at = ended_at
        step, action = self._step_context(self._current_task_id)
        self._termination = {
            "at": ended_at,
            "outcome": outcome,
            "run_state": state,
            "error": _detail(error) if error else None,
            "planner_status": planner_status,
            "planner_summary": planner_summary,
            "last_issue": self._issue_for_task(self._current_task_id)
            if outcome != "succeeded"
            else None,
            "subtask_failure": (
                {"summary": last_progress.summary, "evidence": last_progress.evidence}
                if last_progress and last_progress.status in {"blocked", "failed"}
                else None
            ),
            "native_success": native_success,
            "terminated": terminated,
            "truncated": truncated,
            "task_id": self._current_task_id,
            "step": step,
            "action": action,
        }
        self._review_draft = None
        self.revision += 1
        self.output_dir.mkdir(parents=True, exist_ok=True)
        path = self.output_dir / "execution_report.json"
        temporary = path.with_suffix(".json.tmp")
        temporary.write_text(
            json.dumps(self.snapshot(), ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        temporary.replace(path)

    def snapshot(self) -> dict[str, Any]:
        """Return the complete report for display or export."""
        total = len(self._progress)
        completed = sum(step.status == "completed" for step in self._progress.values())
        report = {
            "schema_version": 1,
            "task_generation": self.generation,
            "revision": self.revision,
            "started_at": self._started_at,
            "initial_plan": self.plan.model_dump(mode="json"),
            "overall_progress": {
                "completed": completed,
                "total": total,
                "percent": round(100 * completed / total),
            },
            "subtasks": [
                {"task_id": task_id, **asdict(progress)}
                for task_id, progress in self._progress.items()
            ],
            "decisions": [dict(update) for update in self._decisions],
            "runtime": [dict(entry) for entry in self._runtime],
            "termination": dict(self._termination) if self._termination else None,
        }
        if self._planning:
            report["planning"] = [dict(step) for step in self._planning]
        if self._replay is not None:
            report["replay"] = {
                **self._replay,
                "observations": [dict(entry) for entry in self._observations],
            }
            if "preview_window_s" in self._replay or self._replay.get("agent_review"):
                report["replay"]["review_events"] = [
                    dict(entry) for entry in self._reviews
                ]
                if self._review_draft is not None:
                    report["replay"]["review_draft"] = dict(self._review_draft)
        if self._live is not None:
            report["live"] = {
                **self._live,
                "review_events": [dict(entry) for entry in self._reviews],
            }
            if self._review_draft is not None:
                report["live"]["review_draft"] = dict(self._review_draft)
        return report


class ExecutionReportTools:
    """Expose reporting and observation to planners for an opted-in task."""

    def __init__(self, state: DashboardState, generation: int) -> None:
        self._state = state
        self._generation = generation

    def record_tool_issue(self, name: str, result: ToolResult) -> None:
        """Associate a tool error with the TaskRun that dispatched the call."""
        self._state.record_report_tool_issue(self._generation, name, result)

    @tool(readonly=True)
    def report_subtask(
        self,
        task_id: str,
        status: SubtaskStatus,
        summary: Annotated[str, Field(min_length=1, max_length=500)],
        evidence: Annotated[str, Field(max_length=1200)] = "",
        percent: Annotated[int, Field(ge=0, le=99)] | None = None,
    ) -> ToolResult:
        """Report a planned subtask's status and concise decision evidence.

        Use a supplied task ID. Cite a camera observation, checked state, or
        tool result for completion or failure. Supply percent only when measured.

        Args:
            task_id: ID from the initial task plan.
            status: Current state of the subtask.
            summary: Brief public summary of the decision or change of state.
            evidence: Observable support for the decision.
            percent: Measured subtask progress from 0 to 99 while incomplete.
        """
        try:
            update = self._state.report_subtask(
                self._generation, task_id, status, summary, evidence, percent
            )
        except ValueError as exc:
            return tool_error("invalid_subtask_report", str(exc))
        return ToolResult(data={"subtask": update})

    @tool(readonly=True)
    def inspect_runtime(
        self,
        task_id: str,
        skill: Annotated[str, Field(max_length=120)] = "",
        observation: Annotated[str, Field(max_length=1200)] = "",
        abnormal: bool = False,
    ) -> ToolResult:
        """Check the latest recorded environment step and execution outcomes.

        If you used a perception or diagnostic skill, include its name and
        observed result. Set abnormal for a finding supported by that evidence.

        Args:
            task_id: ID of the subtask being inspected.
            skill: Name of the previously called skill that provided evidence.
            observation: Concise finding from the skill or a camera observation.
            abnormal: Whether the observation indicates an anomaly.
        """
        try:
            report = self._state.inspect_report_runtime(
                self._generation,
                task_id,
                skill=skill,
                observation=observation,
                abnormal=abnormal,
            )
        except ValueError as exc:
            return tool_error("invalid_runtime_check", str(exc))
        return ToolResult(data=report)
