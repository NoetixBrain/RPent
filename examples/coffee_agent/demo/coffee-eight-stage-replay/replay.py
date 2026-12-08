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

"""Replay marked camera footage with optional RPent vision commentary."""

from __future__ import annotations

import argparse
import io
import json
import math
import os
import re
import signal
import subprocess
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from fractions import Fraction
from pathlib import Path
from queue import Queue
from threading import Event, Thread
from typing import Annotated, Any, Literal

import numpy as np
from PIL import Image, ImageDraw
from pydantic import Field
from pydantic_ai import CancellationToken
from tasklist import ReplaySubtask, ReplayTask, StageMarker, load_task

from rpent.dashboard.events import RunStartedEvent, RuntimeStatusEvent, StepRecordEvent
from rpent.dashboard.execution_report import ReplayReview, ReviewStatus
from rpent.dashboard.server import DashboardServer
from rpent.dashboard.session import DashboardSessionController
from rpent.dashboard.state import ClaimedTask, DashboardState
from rpent.memory import MemoryManager
from rpent.planner.base import build_planner
from rpent.session import EnvState
from rpent.tools import Tool, Toolkit, ToolResult, tool, tool_error
from rpent.utils.logging import get_logger, init_output_dir

MODEL = "openai-chat:Qwen/Qwen3.6-27B"
CAPTURE_ACTION = "capture_video_frame"
EVIDENCE_TOOL = "review_stage_frames"
REVIEW_INTERVAL_S = 2
PREVIEW_FRAMES = 2
logger = get_logger("coffee_sequence_replay")


@dataclass(frozen=True)
class VideoSource:
    """Constant-rate recording and its camera sampling schedule."""

    path: Path
    fps: Fraction
    stride: int
    total_frames: int
    width: int
    height: int

    @classmethod
    def from_task(cls, task: ReplayTask) -> VideoSource:
        """Use supplied source metadata, with ffprobe for new recordings."""
        path = task.video
        if path is None or not path.is_file():
            raise ValueError(
                f"Expected a readable recording for order {task.id!r}, got {path}"
            )
        metadata = task.video_metadata
        if metadata is not None:
            fps = Fraction(metadata.fps)
            total, width, height = (
                metadata.total_frames,
                metadata.width,
                metadata.height,
            )
        else:
            fps, total, width, height = cls._probe(path)
        if task.sample_rate_hz > fps:
            raise ValueError(
                f"Sample rate {task.sample_rate_hz} Hz exceeds source FPS {fps}"
            )
        return cls(path, fps, round(fps / task.sample_rate_hz), total, width, height)

    @staticmethod
    def _probe(path: Path) -> tuple[Fraction, int, int, int]:
        probe = subprocess.run(
            [
                "ffprobe",
                "-v",
                "error",
                "-select_streams",
                "v:0",
                "-show_entries",
                "stream=width,height,avg_frame_rate,r_frame_rate,nb_frames",
                "-of",
                "json",
                str(path),
            ],
            check=True,
            capture_output=True,
            text=True,
            timeout=15,
        )
        try:
            (stream,) = json.loads(probe.stdout)["streams"]
            fps = Fraction(stream["avg_frame_rate"])
            reported_fps = Fraction(stream["r_frame_rate"])
            total = int(stream["nb_frames"])
            width, height = int(stream["width"]), int(stream["height"])
        except (KeyError, ValueError, ZeroDivisionError) as exc:
            raise ValueError(
                f"Expected a video with a known frame count at {path}"
            ) from exc
        if fps <= 0 or fps != reported_fps or min(total, height, width) <= 0:
            raise ValueError(f"Expected a constant-rate video with frames at {path}")
        return fps, total, width, height

    @property
    def sample_hz(self) -> float:
        return float(self.fps / self.stride)

    @property
    def frame_numbers(self) -> range:
        return range(0, self.total_frames, self.stride)


@dataclass(frozen=True)
class CapturedFrame:
    """A camera sample with its sequence index and video timestamp."""

    index: int
    step: int
    time_s: float


@dataclass(frozen=True)
class ReviewWindow:
    """A set of captured frames for commentary on one marked segment."""

    stage_id: str
    review_id: int
    frames: tuple[CapturedFrame, ...]


ReviewQueue = Queue[ReviewWindow | Exception | None]


def capture_frames(
    source: VideoSource,
    task: ReplayTask,
    markers: tuple[StageMarker, ...],
    env: EnvState,
    state: DashboardState,
    generation: int,
    ready: ReviewQueue,
    review_enabled: bool,
    stop: Event,
) -> None:
    """Publish camera frames and project frame markers onto the tasklist."""
    stages = iter(zip(markers, task.subtasks, strict=True))
    current = next(stages, None)
    frames: list[CapturedFrame] = []
    review_id = 0
    preview_sent = False
    started = 0.0
    preview_samples = max(2, math.ceil(REVIEW_INTERVAL_S * source.sample_hz))

    def enqueue_preview(stage_id: str) -> None:
        nonlocal review_id, preview_sent
        if not review_enabled or preview_sent or not frames or stop.is_set():
            return
        preview_sent = True
        review_id += 1
        state.record_replay_review(
            generation,
            ReplayReview(
                stage_id,
                "preview",
                "queued",
                (frames[0].time_s, frames[-1].time_s),
                review_id=review_id,
            ),
        )
        ready.put(ReviewWindow(stage_id, review_id, tuple(frames)))

    def begin_stage(mark: StageMarker, subtask: ReplaySubtask) -> None:
        start_s = float(mark.start_frame / source.fps)
        state.report_subtask(
            generation,
            subtask.id,
            "running",
            f"开始回放{subtask.name}。",
            f"录像标志位 · {start_s:.3f} 秒",
            0,
        )

    def wait_at(number: int) -> bool:
        seconds = float(number / source.fps)
        return stop.wait(max(0.0, started + seconds - time.monotonic()))

    def publish_markers(up_to: int) -> bool:
        nonlocal current, preview_sent
        while current is not None and current[0].end_frame <= up_to:
            mark, subtask = current
            if wait_at(mark.end_frame):
                return False
            end_s = float(mark.end_frame / source.fps)
            evidence = f"录像结束标志位 · {end_s:.3f} 秒（帧 {mark.end_frame}）。"
            state.report_subtask(
                generation,
                subtask.id,
                "completed",
                f"已到达{subtask.name}的结束标志位。",
                evidence,
                None,
            )
            enqueue_preview(subtask.id)
            frames.clear()
            preview_sent = False
            current = next(stages, None)
            if current is not None:
                begin_stage(*current)
        return True

    try:
        with subprocess.Popen(
            [
                "ffmpeg",
                "-nostdin",
                "-v",
                "error",
                "-threads",
                "2",
                "-i",
                str(source.path),
                "-map",
                "0:v:0",
                "-an",
                "-vf",
                f"select=not(mod(n\\,{source.stride}))",
                "-vsync",
                "0",
                "-pix_fmt",
                "rgb24",
                "-threads",
                "1",
                "-f",
                "rawvideo",
                "-",
            ],
            stdout=subprocess.PIPE,
        ) as decoder:
            try:
                assert decoder.stdout is not None
                frame_size = source.width * source.height * 3
                for index, number in enumerate(source.frame_numbers):
                    raw = decoder.stdout.read(frame_size)
                    if len(raw) != frame_size:
                        raise RuntimeError(
                            f"Camera decode ended at source frame {number}"
                        )
                    if index == 0:
                        if stop.is_set():
                            return
                        started = time.monotonic()
                        state.emit(RuntimeStatusEvent("capture", "ready"))
                        assert current is not None
                        begin_stage(*current)
                    if not publish_markers(number) or wait_at(number):
                        return
                    assert current is not None
                    _, subtask = current
                    sample = {
                        "sample_index": index,
                        "frame_number": number,
                        "time_s": round(float(number / source.fps), 3),
                        "stage_id": subtask.id,
                    }
                    with env.record_step(
                        state=sample, command={"action": CAPTURE_ACTION}, result=sample
                    ) as step:
                        env.save(
                            "head.png",
                            np.frombuffer(raw, dtype=np.uint8).reshape(
                                source.height, source.width, 3
                            ),
                        )
                    state.emit(StepRecordEvent(record=env.get(step), env_state=env))
                    if review_enabled and not preview_sent:
                        frames.append(CapturedFrame(index, step, sample["time_s"]))
                        if len(frames) >= preview_samples:
                            enqueue_preview(subtask.id)
                if decoder.wait(timeout=10):
                    raise RuntimeError(f"Camera decoder returned {decoder.returncode}")
                publish_markers(source.total_frames)
            finally:
                if decoder.poll() is None:
                    if stop.is_set():
                        decoder.kill()
                    else:
                        decoder.terminate()
                    try:
                        decoder.wait(timeout=3)
                    except subprocess.TimeoutExpired:
                        decoder.kill()
                        decoder.wait()
    except Exception as exc:
        if not stop.is_set():
            state.emit(RuntimeStatusEvent("capture", "failed", exc))
            ready.put(exc)
    finally:
        ready.put(None)


def make_evidence(
    env: EnvState, frames: tuple[CapturedFrame, ...]
) -> tuple[bytes, tuple[CapturedFrame, ...]]:
    """Render a bounded set of camera samples with numbered evidence tiles."""
    count = min(PREVIEW_FRAMES, len(frames))
    samples = (
        tuple(frames[round(i * (len(frames) - 1) / (count - 1))] for i in range(count))
        if count > 1
        else frames
    )
    width, picture_height, tile_height = 232, 132, 153
    columns = count
    sheet = Image.new(
        "RGB", (width * columns, tile_height * math.ceil(count / columns)), "#16242e"
    )
    draw = ImageDraw.Draw(sheet)
    for index, frame in enumerate(samples):
        x = (index % columns) * width
        y = (index // columns) * tile_height
        with Image.open(
            io.BytesIO(env.load_bytes("head.png", step=frame.step))
        ) as image:
            image.thumbnail((width - 4, picture_height - 4), Image.Resampling.LANCZOS)
            sheet.paste(image, (x + 2, y + 2))
        draw.text(
            (x + 6, y + picture_height),
            f"{index + 1}   {frame.time_s:.3f} s",
            fill="white",
        )
    output = io.BytesIO()
    sheet.save(output, format="PNG")
    return output.getvalue(), samples


REVIEW_FIELDS = {"O": "evidence", "R": "reason", "D": "summary", "N": "next_check"}
REVIEW_MARKER = re.compile(r"\[([ORDN])\]")
PARTIAL_REVIEW_MARKER = re.compile(r"\[[ORDN]?$")


def _review_text(note: str) -> dict[str, str]:
    segments = REVIEW_MARKER.split(PARTIAL_REVIEW_MARKER.sub("", note))
    excerpts: dict[str, list[str]] = {}
    narrative: list[str] = []
    for kind, segment in zip(segments[1::2], segments[2::2], strict=True):
        text = segment.strip()
        if text:
            excerpts.setdefault(REVIEW_FIELDS[kind], []).append(text)
            narrative.append(text)
    fields = {field: " ".join(parts) for field, parts in excerpts.items()}
    if narrative:
        fields["narrative"] = " ".join(narrative)
    return fields


class StageReviewToolkit(Toolkit):
    """Accept the public conclusion of one review window."""

    def __init__(
        self,
        *,
        env: EnvState,
        memory: MemoryManager,
        dashboard_events: DashboardState,
    ) -> None:
        super().__init__(state=env, memory=memory, dashboard_events=dashboard_events)
        self.add_tool(self.finish, replace=True)

    def list_tools(self) -> tuple[Tool, ...]:
        """Expose the review result schema to the planner."""
        return tuple(t for t in super().list_tools() if t.name == "finish")

    @tool(readonly=True)
    def finish(
        self,
        note: Annotated[
            str,
            Field(
                min_length=1,
                max_length=600,
                description="按阅读顺序书写的核验叙述，包含四类标记及对应内容",
            ),
        ],
        status: Literal["observing"] = "observing",
        abnormal: bool = False,
        anomaly: Annotated[str, Field(max_length=150)] = "",
    ) -> ToolResult:
        """Submit a short decision narrative grounded in the recorded frames."""
        fields = _review_text(note)
        missing = [
            f"[{kind}]" for kind, field in REVIEW_FIELDS.items() if field not in fields
        ]
        if missing:
            return tool_error(
                "incomplete_review", f"Include text for {', '.join(missing)}"
            )
        if abnormal and not anomaly.strip():
            return tool_error(
                "missing_anomaly", "An abnormal result needs a short cause"
            )
        return ToolResult(
            data={
                "_finish": True,
                "status": status,
                "abnormal": abnormal,
                "anomaly": anomaly,
                **fields,
            }
        )


def review_window(
    run: ClaimedTask,
    state: DashboardState,
    env: EnvState,
    base_url: str,
    review_timeout: float,
    prompt: str,
    order: str,
    subtask: ReplaySubtask,
    frames: tuple[CapturedFrame, ...],
    review_id: int,
    cancellation_token: CancellationToken,
) -> dict[str, Any] | None:
    """Review fresh observations with the current subtask and its evidence so far."""
    image, samples = make_evidence(env, frames)
    times = tuple(frame.time_s for frame in samples)
    evidence_path = run.output_dir / "evidence" / f"review-{review_id:04d}.png"
    evidence_path.parent.mkdir(exist_ok=True)
    evidence_path.write_bytes(image)
    toolkit = StageReviewToolkit(
        env=env,
        memory=MemoryManager(run.output_dir / "memory"),
        dashboard_events=state,
    )
    inputs = {
        "订单": order,
        "当前子任务": subtask.name,
        "验收条件": "；".join(subtask.checkpoints),
        "画面范围": "首轮观测",
        "画面编号和录像秒数": dict(enumerate(times, 1)),
    }
    last_draft_at = 0.0

    def publish(status: ReviewStatus, **fields: str) -> None:
        if cancellation_token.cancelled:
            return
        state.record_replay_review(
            run.number,
            ReplayReview(
                subtask.id, "preview", status, times, review_id=review_id, **fields
            ),
        )

    def publish_draft(arguments: dict[str, Any]) -> None:
        nonlocal last_draft_at
        now = time.monotonic()
        if now - last_draft_at < 0.1:
            return
        note = arguments.get("note")
        fields = _review_text(note) if isinstance(note, str) else {}
        if fields:
            last_draft_at = now
            publish("draft", **fields)

    try:
        state.bind_toolkit(toolkit)
        planner = build_planner(
            "api",
            output_dir=run.output_dir,
            recipe_tag=f"review-{review_id:04d}",
            robot_name="coffee-video-replay",
            model=run.request.get("model", MODEL),
            base_url=base_url,
            max_tokens=260,
            planner_timeout_s=review_timeout,
            dashboard_events=state,
        )
        publish("running")
        started = time.monotonic()
        result = planner.solve(
            system_prompt=prompt,
            user_message=json.dumps(inputs, ensure_ascii=False),
            toolkit=toolkit,
            max_turns=3,
            initial_images=(image,),
            on_first_output=lambda: publish("generating"),
            on_finish_draft=publish_draft,
            include_standard_instructions=False,
            require_finish=True,
            allow_image_lookup=False,
            cancellation_token=cancellation_token,
        )
    finally:
        state.unbind_toolkit(toolkit)
        toolkit.close()

    if cancellation_token.cancelled:
        return None
    elapsed_s = round(time.monotonic() - started, 3)
    verdict = result.finish_result
    error = None
    if verdict is None:
        error = (result.error or result.stop_reason or "Qwen 未返回有效核验")[:500]
        verdict = {
            "status": "error",
            "summary": "模型未提交有效核验，本片段的视觉结果待核验。",
            "evidence": error,
            "reason": "画面已采集，当前子任务缺少有效的模型结论。",
            "next_check": "检查模型服务及核验日志后重新运行。",
            "narrative": "这一段画面已经采到。本次视觉核验暂未收到有效结果，可以检查模型服务和核验日志。",
        }
    publish(
        "failed" if error else "finished",
        **{field: verdict[field] for field in (*REVIEW_FIELDS.values(), "narrative")},
    )
    logger.info(
        "Reviewed %s window %d (%.3f-%.3fs) in %.1fs: %s",
        subtask.id,
        review_id,
        times[0],
        times[-1],
        elapsed_s,
        verdict["status"],
    )
    return {
        "stage_id": subtask.id,
        "phase": "preview",
        "review_id": review_id,
        "reviewed_times_s": times,
        "review_elapsed_s": elapsed_s,
        "evidence_image": str(evidence_path.relative_to(run.output_dir)),
        **verdict,
    }


def collect_reviews(
    task: ReplayTask,
    run: ClaimedTask,
    state: DashboardState,
    env: EnvState,
    ready: ReviewQueue,
    stop: Event,
    cancellation_token: CancellationToken,
    base_url: str,
    prompt: str,
    review_timeout: float,
) -> list[dict[str, Any]]:
    """Stream Qwen observations while capture owns the playback stage state."""
    subtasks = {subtask.id: subtask for subtask in task.subtasks}
    reviews = []
    path = run.output_dir / "stage_reviews.json"
    temporary = path.with_suffix(".json.tmp")

    while not stop.is_set():
        item = ready.get()
        if item is None or stop.is_set():
            break
        if isinstance(item, Exception):
            raise item

        review = review_window(
            run,
            state,
            env,
            base_url,
            review_timeout,
            prompt,
            task.order,
            subtasks[item.stage_id],
            item.frames,
            item.review_id,
            cancellation_token,
        )
        if review is None or stop.is_set():
            break
        reviews.append(review)
        temporary.write_text(
            json.dumps(reviews, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        temporary.replace(path)
        if review["status"] == "error":
            state.emit(RuntimeStatusEvent("review", "failed", review["evidence"]))
            continue

        state.emit(RuntimeStatusEvent("review", "ready"))
        if review["abnormal"]:
            state.inspect_report_runtime(
                run.number,
                item.stage_id,
                skill=EVIDENCE_TOOL,
                observation=review["anomaly"] or review["evidence"],
                abnormal=review["abnormal"],
            )

    return reviews


def main() -> None:
    """Start a dashboard for one order selected from the supplied tasklist."""
    root = Path(__file__).resolve().parent
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", required=True, help="Local Qwen /v1 URL")
    parser.add_argument("--port", default=0, type=int, help="Dashboard port")
    parser.add_argument("--tasklist", type=Path, default=root / "tasklist.json")
    parser.add_argument(
        "--video", type=Path, help="Override the recording in the tasklist"
    )
    parser.add_argument("--output-dir", type=Path, default=root)
    parser.add_argument(
        "--task-id", help="Task ID to load (default: first in tasklist)"
    )
    parser.add_argument("--planning-chars-per-second", type=float, default=50)
    parser.add_argument("--review-timeout", type=float, default=115)
    parser.add_argument(
        "--no-qwen", action="store_true", help="Replay locally without model commentary"
    )
    args = parser.parse_args()
    speed = args.planning_chars_per_second
    if not math.isfinite(speed) or speed <= 0:
        parser.error("--planning-chars-per-second must be a positive finite number")
    if not math.isfinite(args.review_timeout) or args.review_timeout <= 0:
        parser.error("--review-timeout must be a positive finite number")
    try:
        task = load_task(args.tasklist, args.task_id)
        video = args.video
        if video is None and args.tasklist.resolve() == root / "tasklist.json":
            bundle = os.environ.get("RPENT_COFFEE_BUNDLE")
            if bundle and task.video is not None and not task.video.is_file():
                video = (
                    Path(bundle) / "demo/coffee-eight-stage-replay" / task.video.name
                )
        if video is not None:
            task = task.model_copy(update={"video": video.resolve()})
        source = VideoSource.from_task(task)
        markers = task.load_markers(
            fps=float(source.fps), total_frames=source.total_frames
        )
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        parser.error(str(exc))

    prompt = (root / "prompts" / "review.txt").read_text(encoding="utf-8")
    planning_steps = task.planning_steps()
    output = args.output_dir / datetime.now(timezone.utc).strftime(
        "run-%Y%m%d-%H%M%S-%f"
    )
    init_output_dir(output)
    state = DashboardState(
        output_dir=output,
        task_plan=task.dashboard_plan(),
        replay_video=source.path,
        dashboard_spec={
            "task": {
                "command": "/rpent-task",
                "usage": "/rpent-task <task_id>",
                "fields": ({"name": "task_id", "choices": (task.id,)},),
                "display": task.title.replace("{", "{{").replace("}", "}}"),
                "output_slug": "{task_id}",
            },
            "runtime_components": (
                {"name": "capture", "label": "录像采集", "scope": "unique"},
                *(
                    ()
                    if args.no_qwen
                    else ({"name": "review", "label": "Agent 核验", "scope": "unique"},)
                ),
            ),
            "primitives": (),
            "replay": {
                "episode": task.episode,
                "camera": task.camera,
                "camera_label": task.camera_label,
                "frame_kind": "head",
                "duration_s": float(source.total_frames / source.fps),
                "sample_rate_hz": source.sample_hz,
                "marker_playback": True,
                "restartable": True,
                "preview_window_s": REVIEW_INTERVAL_S,
                "planning_chars_per_second": speed,
                "stages": tuple(
                    {
                        "stage_id": stage.stage_id,
                        "start_s": float(stage.start_frame / source.fps),
                        "end_s": float(stage.end_frame / source.fps),
                    }
                    for stage in markers
                ),
                "order_title": task.order,
                "sample_times_s": tuple(
                    round(float(number / source.fps), 3)
                    for number in source.frame_numbers
                ),
                "observation_tool": CAPTURE_ACTION,
                "start_command": f"/rpent-task {task.id}",
            },
        },
    )
    os.environ.setdefault("OPENAI_API_KEY", "local-test")
    for key in ("NO_PROXY", "no_proxy"):
        entries = os.environ.get(key, "").split(",")
        os.environ[key] = ",".join(
            dict.fromkeys([*filter(None, entries), "127.0.0.1", "localhost"])
        )
    os.environ["PYDANTIC_AI_NO_BANNER"] = "1"

    def run_task(run: ClaimedTask, _shared: dict[str, Any]) -> None:
        stop = Event()
        cancellation_token = CancellationToken()

        def cancel() -> None:
            stop.set()
            cancellation_token.cancel()

        state.set_replay_cancel_callback(run.number, cancel)
        if stop.is_set():
            return
        state.begin_planner_session()
        state.emit(RunStartedEvent())
        for step in planning_steps:
            if stop.is_set():
                return
            state.record_planning_step(run.number, step)
            if stop.wait(len(step.narrative) / speed + 0.25):
                return
        state.emit(RuntimeStatusEvent("capture", "starting"))
        if not args.no_qwen:
            state.emit(RuntimeStatusEvent("review", "starting"))
        env = EnvState(run.output_dir)
        ready: ReviewQueue = Queue()
        capture = Thread(
            target=capture_frames,
            args=(
                source,
                task,
                markers,
                env,
                state,
                run.number,
                ready,
                not args.no_qwen,
                stop,
            ),
        )
        capture.start()
        try:
            reviews = collect_reviews(
                task,
                run,
                state,
                env,
                ready,
                stop,
                cancellation_token,
                args.base_url,
                prompt,
                args.review_timeout,
            )
        finally:
            cancel()
            capture.join()
        if state.task_finalization_cancelled:
            return
        summary = f"已按录像标志位回放 {len(markers)} 项子任务。"
        if not args.no_qwen:
            observed = sum(item["status"] == "observing" for item in reviews)
            summary += f"Qwen 已输出 {observed} 次首轮画面判断。"
        state.record_report_finish(
            {"status": "replay_complete", "summary": summary}, None
        )

    server = DashboardServer(
        state=state,
        language="zh-cn",
        planner="api",
        model=MODEL,
        base_url=args.base_url,
        port=args.port,
    )
    logger.info("Dashboard %s", server.start())
    logger.info("Artifacts %s", output)
    controller = DashboardSessionController(
        state=state, start_shared=lambda: ([], {}), run_task=run_task
    )
    signal.signal(signal.SIGTERM, lambda *_args: state.request_shutdown())
    try:
        controller.run()
    except KeyboardInterrupt:
        state.request_shutdown()


if __name__ == "__main__":
    main()
