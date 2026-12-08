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

from __future__ import annotations

import json
import threading
from hashlib import sha256
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from fastapi.testclient import TestClient

from rpent.dashboard.events import RunStartedEvent, StepRecordEvent, TranscriptEvent
from rpent.dashboard.execution_report import (
    ExecutionReport,
    PlanningStep,
    ReplayReview,
    TaskPlan,
)
from rpent.dashboard.server import DashboardServer
from rpent.dashboard.spec import DashboardSpec
from rpent.dashboard.state import DashboardState
from rpent.memory import MemoryManager
from rpent.planner import check as check_mod
from rpent.planner.check import (
    STATUS_AUTH_FAILED,
    STATUS_OK,
    LlmCheckRequest,
    LlmCheckResult,
)
from rpent.session import EnvState
from rpent.tools import Toolkit, ToolResult, tool

DASHBOARD_SPEC: DashboardSpec = {
    "task": {
        "command": "/rpent-task",
        "usage": "/rpent-task <seed>",
        "fields": ({"name": "seed", "kind": "integer", "minimum": 0},),
        "display": "seed {seed}",
        "output_slug": "s{seed}",
    },
    "runtime_components": (),
    "primitives": (),
}


@pytest.fixture
def state(tmp_path: Path) -> DashboardState:
    return DashboardState(output_dir=tmp_path, dashboard_spec=DASHBOARD_SPEC)


def _server(state: DashboardState, **kwargs: Any) -> DashboardServer:
    return DashboardServer(state=state, **kwargs)


def _client(server: DashboardServer) -> TestClient:
    return TestClient(server._app)


class _CoffeeToolkit(Toolkit):
    def get_env_state(
        self,
        *,
        command: dict[str, Any],
        result: dict[str, Any],
        elapsed_s: float,
    ) -> ToolResult:
        with self.state.record_step(
            state={"cup_aligned": True},
            command=command,
            result=result,
            elapsed_s=elapsed_s,
        ):
            pass
        return ToolResult(data={"cup_aligned": True})


def test_execution_report_exports_plan_progress_and_native_failure(
    tmp_path: Path,
) -> None:
    plan = TaskPlan.model_validate(
        {
            "title": "制作咖啡",
            "subtasks": [
                {
                    "id": "cup",
                    "title": "摆放杯子",
                    "completion_condition": "杯子对准出液口",
                },
                {"id": "brew", "title": "萃取咖啡"},
            ],
        }
    )
    state = DashboardState(
        output_dir=tmp_path, dashboard_spec=DASHBOARD_SPEC, task_plan=plan
    )
    client = _client(_server(state, language="zh-cn"))
    assert 'id="transcript"' in client.get("/").text
    assert 'id="plan-list"' in client.get("/report").text
    assert client.get("/api/session/report").status_code == 404
    state.shared_services_ready()
    state.request_task({"seed": 1})
    claimed = state.wait_for_task(timeout=0)
    assert claimed is not None
    state.emit(RunStartedEvent())

    @tool
    def place_cup() -> ToolResult:
        return ToolResult(data={"moved": True})

    @tool
    def brew_coffee() -> ToolResult:
        return ToolResult(data={"error": "咖啡机未报告就绪"}, execution_uncertain=True)

    toolkit = _CoffeeToolkit(
        dashboard_events=state,
        state=EnvState(claimed.output_dir),
        memory=MemoryManager(tmp_path / "memory"),
    )
    toolkit.add_tools([place_cup, brew_coffee])
    state.bind_toolkit(toolkit)
    first = client.get("/api/session/report").json()
    assert first["initial_plan"] == plan.model_dump(mode="json")
    assert first["overall_progress"] == {"completed": 0, "total": 2, "percent": 0}
    assert not toolkit.execute_tool("place_cup", {}).is_error
    assert not toolkit.execute_tool(
        "report_subtask",
        {
            "task_id": "cup",
            "status": "completed",
            "summary": "杯子已就位",
            "evidence": "相机确认对准出液口",
        },
    ).is_error
    assert not toolkit.execute_tool(
        "report_subtask",
        {"task_id": "brew", "status": "running", "summary": "开始萃取"},
    ).is_error
    assert toolkit.execute_tool("brew_coffee", {}).execution_uncertain

    result = toolkit.execute_tool(
        "inspect_runtime",
        {
            "task_id": "brew",
            "skill": "machine_status",
            "observation": "就绪灯熄灭",
            "abnormal": True,
        },
    ).data
    assert result["runtime_check"]["status"] == "anomaly"
    assert result["skill_observation"]["reported_by_agent"] is True
    assert not toolkit.execute_tool(
        "report_subtask",
        {
            "task_id": "brew",
            "status": "failed",
            "summary": "停止萃取",
            "evidence": "就绪灯熄灭",
        },
    ).is_error
    state.unbind_toolkit(toolkit)
    toolkit.close()
    state.record_report_finish({"status": "success", "summary": "规划器结束"}, False)
    state.complete_task(state="succeeded")

    response = client.get(
        f"/api/session/report?generation={claimed.number}&download=true"
    )
    assert response.status_code == 200
    assert (
        response.headers["content-disposition"]
        == 'attachment; filename="execution_report.json"'
    )
    report = response.json()
    assert report == json.loads(
        (claimed.output_dir / "execution_report.json").read_text()
    )
    assert report["initial_plan"] == first["initial_plan"]
    assert report["overall_progress"] == {"completed": 1, "total": 2, "percent": 50}
    assert [step["status"] for step in report["subtasks"]] == ["completed", "failed"]
    assert report["decisions"][-1]["evidence"] == "就绪灯熄灭"
    assert any(
        r["execution_uncertain"] and r["source"] == "brew_coffee"
        for r in report["runtime"]
    )
    assert report["termination"]["outcome"] == "failed"
    assert report["termination"]["planner_status"] == "success"
    assert report["termination"]["native_success"] is False
    assert report["termination"]["action"] == "brew_coffee"

    state.request_task({"seed": 2})
    assert state.wait_for_task(timeout=0) is not None
    assert (
        client.get(f"/api/session/report?generation={claimed.number}").status_code
        == 404
    )
    second = client.get("/api/session/report").json()
    assert second["overall_progress"]["completed"] == 0
    assert second["runtime"] == []


def test_replay_report_serves_source_and_resets_on_the_next_run(tmp_path: Path) -> None:
    plan = TaskPlan.model_validate(
        {
            "title": "Coffee",
            "subtasks": [
                {"id": "grind", "title": "Grind beans"},
                {"id": "tamp", "title": "Press the tamper", "label": "Tamp"},
            ],
        }
    )
    video = tmp_path / "recording.mp4"
    video.write_bytes(b"original recording")
    state = DashboardState(
        output_dir=tmp_path,
        task_plan=plan,
        replay_video=video,
        dashboard_spec={
            **DASHBOARD_SPEC,
            "replay": {
                "stage_id": "tamp",
                "episode": 0,
                "camera": "observation.images.head",
                "camera_label": "Head camera",
                "frame_kind": "head",
                "duration_s": 3.0,
                "sample_times_s": (2.0,),
                "observation_tool": "observe_next_frame",
                "start_command": "/rpent-task 0",
            },
        },
    )
    client = _client(_server(state))
    page = client.get("/")
    assert 'id="plan-list"' in page.text
    assert page.headers["Cache-Control"] == "no-store"
    asset_version = sha256(
        client.get("/static/report.css").content
        + client.get("/static/report.js").content
    ).hexdigest()[:16]
    assert f'/static/report.css?v={asset_version}"' in page.text
    assert f'/static/report.js?v={asset_version}"' in page.text
    assert client.get("/report").text == page.text
    assert 'id="transcript"' in client.get("/dashboard").text
    commands = client.get("/api/commands").json()
    assert commands["task_plan"] == plan.model_dump(mode="json")
    assert commands["replay"]["stage_id"] == "tamp"
    original = client.get("/api/session/video", headers={"Range": "bytes=0-7"})
    assert original.status_code == 206
    assert original.content == b"original"

    state.shared_services_ready()
    start = {"text": commands["replay"]["start_command"]}
    assert client.post("/api/session/messages", json=start).status_code == 202
    assert client.post("/api/session/messages", json=start).status_code == 409
    run = state.wait_for_task(timeout=0)
    assert run is not None
    state.emit(RunStartedEvent())
    assert client.post("/api/session/messages", json=start).status_code == 409

    state.emit(TranscriptEvent({"type": "tool_call", "tool": "observe_next_frame"}))
    state.emit(TranscriptEvent({"type": "thinking", "text": "not report evidence"}))
    activity = client.get("/api/session/state").json()["report_activity"]
    assert activity["type"] == "tool_call"
    assert activity["tool"] == "observe_next_frame"
    assert activity["at"]

    env = EnvState(run.output_dir)
    sample = {"sample_index": 0, "frame_number": 60, "time_s": 2.0}
    with env.record_step(
        state=sample, command={"action": "observe_next_frame"}, result=sample
    ):
        env.save("head.png", np.zeros((2, 2, 3), dtype=np.uint8))
    state.emit(StepRecordEvent(record=env.get(), env_state=env))
    first = client.get(f"/api/session/report?generation={run.number}").json()
    (observation,) = first["replay"]["observations"]
    assert first["revision"] == 1
    assert observation["time_s"] == 2.0 and observation["frame_number"] == 60
    frame = f"/api/session/frame?kind=head&generation={run.number}&index={observation['step']}"
    assert client.get(frame).content == env.load_bytes("head.png")
    assert (
        client.get(
            f"/api/session/frame?kind=head&index={observation['step'] + 1}"
        ).status_code
        == 404
    )
    state.report_subtask(run.number, "tamp", "running", "Reviewing frames", "", None)
    state.complete_task(state="failed", error="Inference stopped")
    terminal = client.get(f"/api/session/report?generation={run.number}").json()
    assert terminal["subtasks"][1]["status"] == "unfinished"
    assert terminal["decisions"][-1]["status"] == "running"
    assert terminal["termination"]["error"] == "Inference stopped"

    assert client.post("/api/session/messages", json=start).status_code == 202
    second = state.wait_for_task(timeout=0)
    assert second is not None and second.number == run.number + 1
    assert client.get(frame).status_code == 404
    assert client.get("/api/session/state").json()["report_activity"] is None
    assert client.get("/api/session/report").json()["replay"]["observations"] == []
    assert client.get("/api/session/video").content == video.read_bytes()


def test_replay_review_keeps_stage_context_when_capture_moves_on(
    tmp_path: Path,
) -> None:
    plan = TaskPlan.model_validate(
        {
            "title": "Coffee",
            "subtasks": [
                {"id": "tamp", "title": "Tamp"},
                {"id": "clean", "title": "Clean"},
            ],
        }
    )
    capture = "capture_video_frame"
    report = ExecutionReport(
        plan,
        tmp_path,
        1,
        replay={
            "episode": 0,
            "camera": "head",
            "camera_label": "Head camera",
            "frame_kind": "head",
            "duration_s": 1.0,
            "sample_times_s": (0.0, 0.333, 0.667),
            "sample_rate_hz": 3,
            "preview_window_s": 2,
            "stages": (
                {"stage_id": "tamp", "start_s": 0.0, "end_s": 0.5},
                {"stage_id": "clean", "start_s": 0.5, "end_s": 1.0},
            ),
            "observation_tool": capture,
            "start_command": "/rpent-task 0",
        },
    )
    report.record_planning_step(
        PlanningStep(
            title="Plan the tamp",
            evidence="Grounds are in the portafilter.",
            reason="The grounds must be compacted before extraction.",
            summary="Tamp the grounds.",
            task_ids=("tamp",),
            narrative="Before extraction, the grounds in the portafilter need an even tamp.",
        )
    )
    for index, task_id in enumerate(("tamp", "tamp", "clean")):
        report.observe_step(
            index,
            capture,
            result={
                "stage_id": task_id,
                "sample_index": index,
                "frame_number": index * 10,
                "time_s": index / 3,
            },
            truncated=False,
        )
    result = report.inspect_runtime(
        "tamp",
        failed_components=(),
        skill="read_stage_frames",
        observation="The tamper was occluded at 0.33 seconds.",
        abnormal=True,
    )
    assert result["skill_observation"]["step"] == 1
    assert result["skill_observation"]["status"] == "anomaly"
    report.record_replay_review(
        ReplayReview("tamp", "preview", "running", (0.0, 0.333))
    )
    report.record_replay_review(
        ReplayReview("tamp", "preview", "draft", evidence="The tamper")
    )
    report.record_replay_review(
        ReplayReview(
            "tamp",
            "preview",
            "draft",
            evidence="The tamper is occluded.",
            reason="The downward press is not visible.",
            narrative="Keep watching the tamper. The downward press",
        )
    )
    live = report.snapshot()
    assert live["planning"][0]["task_ids"] == ("tamp",)
    assert (
        live["planning"][0]["reason"]
        == "The grounds must be compacted before extraction."
    )
    assert live["replay"]["review_draft"]["evidence"] == "The tamper is occluded."
    assert (
        live["replay"]["review_draft"]["reason"] == "The downward press is not visible."
    )
    assert [entry["status"] for entry in live["replay"]["review_events"]] == ["running"]
    assert (
        live["replay"]["review_draft"]["narrative"]
        == "Keep watching the tamper. The downward press"
    )
    report.record_replay_review(
        ReplayReview(
            "tamp",
            "preview",
            "finished",
            summary="Keep observing.",
            evidence="0.33 s",
            next_check="Check the next frames",
            reason="The downward press is not visible.",
            narrative="Keep watching the tamper. The downward press was obscured at 0.33 s.",
        )
    )
    assert "review_draft" not in report.snapshot()["replay"]
    update = report.update_subtask(
        "tamp", "blocked", "Occlusion", "Camera at 0.33 s", None
    )
    assert update["step"] == 1
    report.record_issue("stage_review", "Tamp inference timed out")
    clean = report.inspect_runtime(
        "clean", failed_components=(), skill="", observation="", abnormal=False
    )
    assert clean["runtime_check"]["status"] == "ok"
    report.complete("succeeded", error=None, terminated=False, truncated=False)
    snapshot = report.snapshot()
    assert snapshot["termination"]["step"] == 1
    assert snapshot["replay"]["observations"][-1]["stage_id"] == "clean"
    assert snapshot["replay"]["review_events"][-1]["narrative"].startswith(
        "Keep watching the tamper."
    )
    assert (
        snapshot["replay"]["review_events"][-1]["reason"]
        == "The downward press is not visible."
    )
    assert [
        (event["task_id"], event["status"])
        for event in snapshot["replay"]["review_events"]
    ] == [
        ("tamp", "running"),
        ("tamp", "finished"),
    ]
    assert (
        snapshot["replay"]["review_events"][-1]["next_check"] == "Check the next frames"
    )


def test_model_change_applies_at_next_task_boundary(state):
    client = _client(_server(state, planner="codex", model="gpt-5.5"))
    state.shared_services_ready()
    state.request_task({"seed": 1})
    first = state.wait_for_task(timeout=0)
    response = client.post("/api/session/config", json={"model": "gpt-6-astra"})
    assert response.status_code == 200
    assert "model" not in first.request
    state.request_task({"seed": 2})
    second = state.wait_for_task(timeout=0)
    assert second.request["model"] == "gpt-6-astra"
    assert client.post("/api/session/config", json={"model": ""}).status_code == 422
    assert (
        client.post("/api/session/config", json={"planner": "api"}).status_code == 422
    )
    assert (
        _client(_server(state, planner="flash"))
        .post("/api/session/config", json={"model": "gpt-6-astra"})
        .status_code
        == 422
    )


def _stub_check(
    monkeypatch: pytest.MonkeyPatch, result: LlmCheckResult
) -> dict[str, Any]:
    """Patch the shared check at its source and capture the request."""
    captured: dict[str, Any] = {}

    def fake_check(request: LlmCheckRequest) -> LlmCheckResult:
        captured["request"] = request
        return result

    monkeypatch.setattr(check_mod, "check_llm", fake_check)
    return captured


def test_check_route_returns_200_and_the_full_result_on_success(
    monkeypatch: pytest.MonkeyPatch, state: DashboardState
) -> None:
    result = LlmCheckResult(
        ok=True,
        status=STATUS_OK,
        planner="api",
        model="anthropic:m",
        reply="ok",
        latency_s=0.4,
    )
    _stub_check(monkeypatch, result)

    resp = _client(_server(state)).post(
        "/api/llm/check", json={"planner": "api", "model": "anthropic:m"}
    )

    assert resp.status_code == 200
    assert resp.json() == result.as_dict()


def test_a_failed_check_is_still_a_successful_request(
    monkeypatch: pytest.MonkeyPatch, state: DashboardState
) -> None:
    _stub_check(
        monkeypatch,
        LlmCheckResult(
            ok=False,
            status=STATUS_AUTH_FAILED,
            planner="api",
            detail="ModelHTTPError: status_code: 401",
        ),
    )

    resp = _client(_server(state)).post("/api/llm/check", json={"model": "anthropic:m"})

    assert resp.status_code == 200
    body = resp.json()
    assert body["ok"] is False
    assert body["status"] == STATUS_AUTH_FAILED
    assert "401" in body["detail"]


def test_server_side_base_url_is_merged_into_the_request(
    monkeypatch: pytest.MonkeyPatch, state: DashboardState
) -> None:
    captured = _stub_check(
        monkeypatch,
        LlmCheckResult(ok=True, status=STATUS_OK, planner="api"),
    )
    server = _server(state, planner="codex", base_url="https://gw.example")

    _client(server).post("/api/llm/check", json={"planner": "api", "model": "a:b"})

    request = captured["request"]
    # The request wins on planner/model; the server supplies what it cannot know.
    assert request.planner == "api"
    assert request.model == "a:b"
    assert request.base_url == "https://gw.example"


def test_the_server_planner_default_applies_when_the_form_omits_it(
    monkeypatch: pytest.MonkeyPatch, state: DashboardState
) -> None:
    captured = _stub_check(
        monkeypatch,
        LlmCheckResult(ok=True, status=STATUS_OK, planner="codex"),
    )
    server = _server(state, planner="codex")

    _client(server).post("/api/llm/check", json={})

    assert captured["request"].planner == "codex"


def test_the_run_timeout_is_never_inherited_by_the_check(
    monkeypatch: pytest.MonkeyPatch, state: DashboardState
) -> None:
    captured = _stub_check(
        monkeypatch,
        LlmCheckResult(ok=True, status=STATUS_OK, planner="api"),
    )
    server = _server(state, planner="api")

    _client(server).post("/api/llm/check", json={"model": "a:b"})

    # timeout_s stays None so the check applies its own 30s/90s defaults.
    assert captured["request"].timeout_s is None
    assert captured["request"].resolved_timeout_s() == 30


def test_a_concurrent_check_is_rejected_with_409(
    monkeypatch: pytest.MonkeyPatch, state: DashboardState
) -> None:
    entered = threading.Event()
    release = threading.Event()

    def blocking_check(request: LlmCheckRequest) -> LlmCheckResult:
        entered.set()
        release.wait(timeout=5)
        return LlmCheckResult(ok=True, status=STATUS_OK, planner="api")

    monkeypatch.setattr(check_mod, "check_llm", blocking_check)
    client = _client(_server(state))
    responses: list[int] = []

    def first_call() -> None:
        responses.append(
            client.post("/api/llm/check", json={"model": "a:b"}).status_code
        )

    worker = threading.Thread(target=first_call, daemon=True)
    worker.start()
    assert entered.wait(timeout=5), "the first check never started"

    second = client.post("/api/llm/check", json={"model": "a:b"})
    assert second.status_code == 409
    assert "already running" in second.json()["error"]

    release.set()
    worker.join(timeout=5)
    assert responses == [200]


def test_the_lock_is_released_after_a_failing_check(
    monkeypatch: pytest.MonkeyPatch, state: DashboardState
) -> None:
    def exploding_check(request: LlmCheckRequest) -> LlmCheckResult:
        raise RuntimeError("boom")

    monkeypatch.setattr(check_mod, "check_llm", exploding_check)
    server = _server(state)
    client = _client(server)

    with pytest.raises(RuntimeError):
        client.post("/api/llm/check", json={"model": "a:b"})

    # A crashed check must not wedge the endpoint for the rest of the session.
    assert server._llm_check_lock.acquire(blocking=False)
    server._llm_check_lock.release()


def test_healthz_still_reports_transport_liveness_only(state: DashboardState) -> None:
    resp = _client(_server(state)).get("/healthz")

    assert resp.status_code == 200
    assert resp.json() == {"ok": True}
