import { requestJSON } from "./http.js";
import { createProgressPlot, simulatedProgress } from "./progress_curve.js";

const COPY = {
  en: {
    report: "Execution monitor", diagnostics: "Diagnostics", export: "Export JSON",
    start: "Start replay", restart: "Restart replay", playing: "Replaying…",
    refreshOrders: "Refresh orders", checking: "Checking orders…", nextOrder: "Start next order",
    orderActive: id => `Order ${id} is still open. Check the station before resuming.`,
    orderUncertain: "Submission pending. Refresh to check before retrying.",
    orderPartial: "Some later orders could not be verified",
    orderMissing: n => `Missing from store list: ${n}. Check manually.`,
    orderSynced: t => `Synced ${t}`,
    orderWaiting: n => `${n} awaiting checks`,
    waitingOrder: "Waiting for an eligible order", orderQueue: (total, count, next) => `Queue ${total} · Ready ${count}${next ? " · Next " + next.orderId + " · Ordered " + (next.openTime?.slice(5) ?? "") : ""}`,
    startLive: "Start task", stopLive: "Stop task", startObserve: "Review live observation",
    liveSource: { mock: "Simulated VLA", live: "Robot · Execution enabled", observe: "Robot · Read-only observations" },
    stoppingLive: "Stop requested. Waiting for the controller.",
    connecting: "Connecting…", connected: "Live connection", reconnecting: "Reconnecting…",
    overall: "Overall progress", stagesComplete: "stages verified", observationProgress: "Camera samples", frames: "frames",
    stagesPlayed: "stages replayed", marker: "Recorded marker",
    source: (camera, count, seconds) => `${camera} recording · ${count} · ${seconds} s`,
    continuous: "Continuous camera feed",
    plan: "Initial task plan", order: "Order", planningMode: "Demo planning",
    awaitPlan: "The order will arrive when the replay starts.",
    tasks: "Current task progress", awaitStage: "Waiting for a task", sampleStage: "Capturing frames",
    waitReview: "Awaiting verification", simulated: "Simulated", measured: "Reported", measuredLive: "Controller feedback",
    checkpoints: "Verified checkpoints",
    camera: "Camera observations", frame: "Agent view", video: "Source recording",
    awaitFrame: "Waiting for the first observation", frameError: "The observation frame could not be loaded.",
    seconds: (time) => `${time.toFixed(1)} s`, read: "Read", unread: "Scheduled",
    observed: (time, index) => `Recording at ${time} · Observation ${index}`,
    step: (number) => `Observation ${number}`,
    trace: "Agent decisions", follow: "Back to live", reviewPlan: "Review planning",
    awaitDecision: "The Agent’s decisions will appear here as the run starts.",
    planTrace: "Planning", stageTrace: "Stage started",
    stageObservation: (time) => `Sampling this stage from ${time}.`,
    stageGoal: (condition) => `The review will check this condition. ${condition}`,
    reviewTrace: "Qwen vision review", evidence: "Evidence", nextCheck: "Next check",
    decided: "Decision",
    modelConnectionError: "The inference service is unreachable.",
    reviewConnectionError: "The frames are ready. I’ll leave this stage pending and check them once the model connection is restored.",
    phases: { preview: "First look", checkpoint: "Progress check", final: "Final check", inference: "VLA inference review" },
    reviewStates: {
      queued: "Queued", running: "Reviewing", generating: "Writing", finished: "Reported",
      failed: "Review failed", skipped: "Merged into final review",
    },
    runtime: "Runtime checks", awaitRuntime: "Waiting for a skill check.",
    checks: (count, anomalies) => `${count} checks · ${anomalies} anomalies`,
    capture: (hz, count) => `Camera sampling · ${hz} Hz · ${count} frames`,
    termination: "Failure and stop", awaitTermination: "Waiting for the run outcome.",
    cause: "Stop cause", conclusion: "Agent conclusion", environment: "Environment verdict",
    verified: "The environment confirmed completion.", unsuccessful: "The environment reported an incomplete task.",
    noVerdict: "The goal still needs verification.",
    waiting: "Waiting to start", starting: "Starting", running: "Running", replayRunning: "Replay running",
    restarting: "Restarting replay…",
    ended: "Run ended", replayEnded: "Replay ended", interrupted: "Run interrupted",
    firstOutput: "Waiting for the Agent’s first output",
    calling: (tool) => `Calling ${tool}`, returned: (tool) => `${tool} returned`,
    bootError: "Dashboard configuration could not be loaded. Reload to retry.",
    reportError: "The report is being reloaded.", startError: "Could not start the task.",
    statuses: {
      pending: "Pending", running: "In progress", completed: "Complete", blocked: "Blocked", failed: "Failed",
      unfinished: "Unfinished", ok: "Clear", anomaly: "Anomaly", unavailable: "Unobserved",
      cancelled: "Cancelled", succeeded: "Verified", unverified: "Unverified",
      "video-verified": "Recording review complete", "replay-complete": "Playback complete",
    },
    tools: {
      observe_next_frame: "Read camera frame", report_subtask: "Report stage status",
      capture_video_frame: "Camera sampling", capture: "Camera sampling",
      read_stage_frames: "Read stage evidence", review_stage_frames: "Review stage frames",
      inspect_runtime: "Inspect runtime", finish: "Finalize report",
    },
  },
  "zh-cn": {
    report: "执行监控", diagnostics: "调试视图", export: "导出 JSON",
    refreshOrders: "刷新订单", checking: "正在核对订单池…", nextOrder: "开始下一单",
    orderActive: id => `订单 ${id} 尚未结束，请核对现场状态`,
    orderUncertain: "提交结果待确认，请刷新核对后再操作",
    orderPartial: "部分后续订单详情暂不可用",
    orderMissing: n => `${n} 单从门店列表消失，请核查`,
    orderSynced: t => `${t} 已同步`,
    orderWaiting: n => `${n} 单待核验`,
    waitingOrder: "等待符合制作条件的订单", orderQueue: (total, count, next) => `订单池 ${total} 单 · 待做 ${count} 单${next ? " · 下一单 " + next.orderId + " · " + (next.openTime?.slice(5) ?? "") + " 下单" : ""}`,
    startLive: "开始任务", stopLive: "停止任务", startObserve: "核查实时观测",
    liveSource: { mock: "模拟 VLA 联调", live: "真机 · 动作已启用", observe: "真机 · 只读观测" },
    stoppingLive: "已发出停止请求，等待控制器回执。",
    start: "开始回放", restart: "重新回放", playing: "回放中…",
    connecting: "正在连接…", connected: "实时连接", reconnecting: "正在重连…",
    overall: "整体执行进度", stagesComplete: "阶段已核验", observationProgress: "相机采样", frames: "帧",
    stagesPlayed: "子任务已回放", marker: "录像标志位",
    source: (camera, count, seconds) => `${camera}录像 · ${count} · ${seconds} 秒`,
    continuous: "连续观测",
    plan: "最初任务拆解", order: "收到的订单", planningMode: "演示拆解",
    awaitPlan: "开始回放后接收订单并拆解任务。",
    tasks: "当前任务进度", awaitStage: "等待任务开始", sampleStage: "正在采集画面",
    waitReview: "待核验", simulated: "模拟曲线", measured: "Agent 上报", measuredLive: "控制器上报",
    checkpoints: "检查点核验",
    camera: "相机观测", frame: "Agent 观测帧", video: "原始录像",
    awaitFrame: "等待相机的第一帧", frameError: "观测帧加载失败",
    seconds: (time) => `${time.toFixed(1)} 秒`, read: "已读取", unread: "待读取",
    observed: (time, index) => `录像第 ${time} · 第 ${index} 帧观测`,
    step: (number) => `第 ${number} 帧观测`,
    trace: "Agent 判断过程", follow: "回到实时", reviewPlan: "回看拆解依据",
    awaitDecision: "开始后可在这里查看接单、拆解和执行中的判断。",
    planTrace: "订单拆解", stageTrace: "进入阶段",
    stageObservation: (time) => `从录像第 ${time} 开始采集本阶段画面。`,
    stageGoal: (condition) => `接下来要确认${condition}。`,
    reviewTrace: "Qwen 画面核验", evidence: "观测", nextCheck: "下一项检查",
    decided: "决定",
    modelConnectionError: "暂时连不上推理服务。",
    reviewConnectionError: "这段画面已经采到。推理服务暂时连不上，我先把这一阶段留作待核验，等服务恢复后再检查。",
    phases: { preview: "首轮观察", checkpoint: "过程检查", final: "收尾核验", inference: "VLA 推理核验" },
    reviewStates: {
      queued: "等待核验", running: "正在核验", generating: "正在输出", finished: "已回报",
      failed: "核验失败", skipped: "转入收尾核验",
    },
    runtime: "Runtime 检查与异常", awaitRuntime: "等待技能检查。",
    checks: (count, anomalies) => `${count} 次检查 · ${anomalies} 条异常`,
    capture: (hz, count) => `录像采集 · ${hz} 帧/秒 · 已采集 ${count} 帧`,
    termination: "失败与终止判断", awaitTermination: "等待本轮核验结果。",
    cause: "停止原因", conclusion: "Agent 结论", environment: "环境判定",
    verified: "环境已确认达成目标。", unsuccessful: "环境判定目标未达成。",
    noVerdict: "任务结果仍需核验。",
    waiting: "等待开始", starting: "正在启动", running: "执行中", replayRunning: "回放进行中",
    restarting: "正在重新回放…",
    ended: "本轮执行结束", replayEnded: "本轮回放结束", interrupted: "运行中断",
    firstOutput: "等待 Agent 的首次输出",
    calling: (tool) => `正在调用 · ${tool}`, returned: (tool) => `已返回 · ${tool}`,
    bootError: "看板配置加载失败，刷新页面可重试。",
    reportError: "报告暂时读取失败，正在重试。", startError: "任务启动失败。",
    statuses: {
      pending: "待执行", running: "执行中", completed: "已完成", blocked: "受阻", failed: "失败",
      unfinished: "未结项", ok: "未发现异常", anomaly: "异常", unavailable: "待观测",
      cancelled: "已中止", succeeded: "已核验", unverified: "未能核验",
      "video-verified": "录像核验完成", "replay-complete": "回放完成",
    },
    tools: {
      observe_next_frame: "读取观测帧", report_subtask: "上报阶段进度",
      capture_video_frame: "录像采集", capture: "录像采集",
      read_stage_frames: "读取阶段画面", review_stage_frames: "核验阶段画面",
      inspect_runtime: "检查运行状态", finish: "提交终止报告",
    },
  },
};

const language = document.documentElement.lang;
const copy = COPY[language] ?? COPY.en;
const formatTime = new Intl.DateTimeFormat(language, { timeStyle: "medium", hour12: false });
const $ = (id) => document.getElementById(id);
const MODEL_CONNECTION_ERROR = /^(?:ModelAPIError|APIConnectionError): Connection error\b/i;
const video = $("video");
const cot = $("decision");
const cotList = $("cot-list");
const planJump = element("button", "follow-button", copy.reviewPlan);
const drawPlot = createProgressPlot($("progress-curve"));

let frame = $("frame");
let plan;
let replay;
let live;
let nextOrder;
let checkingOrders = false;
let snapshot;
let report;
let reportRequest;
let reportRetry;
let submittedGeneration;
let requestedFrame;
let shownFrame;
let frameError = false;
let connected = false;
let mediaView = "frame";
let planStamp;
let traceStamp;
let activeReview;
let following = true;
let traceTarget;
let automaticScroll = 0;
const tasks = new Map();
const sampleButtons = [];

function element(tag, className, value) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (value != null) node.textContent = value;
  return node;
}

function text(node, value) {
  if (node.textContent !== value) node.textContent = value;
}

function timestamp(node, value) {
  text(node, value ? formatTime.format(new Date(value)) : "");
  node.dateTime = value ?? "";
  node.title = value ? new Date(value).toLocaleString(language) : "";
}

function tag(status) {
  const node = element("span", "tag", copy.statuses[status] ?? status);
  node.dataset.status = status;
  return node;
}

function toolName(tool) {
  return Object.hasOwn(copy.tools, tool) ? copy.tools[tool] : tool;
}

function reviewKey(event) {
  return event.review_id == null
    ? `review-${event.task_id}-${event.phase}`
    : `review-${event.review_id}`;
}

function reviewData() {
  return report?.live ?? report?.replay;
}

function runStatus() {
  if (replay?.restartable && snapshot?.session_state === "switch_pending") {
    return ["starting", copy.restarting];
  }
  switch (snapshot?.state) {
    case "starting": return ["starting", copy.starting];
    case "running": return ["running", replay ? copy.replayRunning : copy.running];
    case "succeeded": return ["ok", replay ? copy.replayEnded : copy.ended];
    case "failed": return ["failed", copy.interrupted];
    case "cancelled": return ["cancelled", copy.statuses.cancelled];
    default: return ["pending", copy.waiting];
  }
}

function showFeedback(message) {
  text($("feedback"), message);
  $("feedback").hidden = !message;
}

function renderActivity() {
  const [state, label] = runStatus();
  const connection = $("connection");
  text(connection, connected ? copy.connected : copy.reconnecting);
  connection.dataset.status = connected ? "ok" : "unavailable";
  text($("run-status"), label);
  $("run-status").dataset.status = state;

  let message = label;
  let at;
  const lastPlan = report?.planning?.at(-1);
  const lastFrame = report?.replay?.observations.at(-1);
  const decision = report?.decisions.at(-1);
  const activity = snapshot?.report_activity;

  if (state === "running") {
    if (activeReview) {
      const name = tasks.get(activeReview.task_id)?.name;
      message = [name, copy.phases[activeReview.phase], copy.reviewStates[activeReview.status]].join(" · ");
      at = reviewData()?.review_draft?.at ?? activeReview.at;
    } else if (lastFrame && (replay?.stages || replay?.agent_review)) {
      const taskId = replay.agent_review ? decision?.task_id : lastFrame.stage_id;
      message = [tasks.get(taskId)?.name, copy.sampleStage].filter(Boolean).join(" · ");
      at = lastFrame.at;
    } else if (live && decision) {
      message = decision.summary;
      at = decision.updated_at;
    } else if (lastPlan && !lastFrame) {
      message = lastPlan.title;
      at = lastPlan.at;
    } else if (activity) {
      const name = toolName(activity.tool);
      message = activity.type === "tool_call" ? copy.calling(name) : copy.returned(name);
      at = activity.at;
    } else {
      message = decision?.summary || copy.firstOutput;
      at = decision?.updated_at;
    }
  }
  if (report?.termination) at = report.termination.at;
  text($("activity-text"), message);
  $("activity-text").parentElement.dataset.status = state;
  timestamp($("activity-time"), at);
  if (replay) {
    const submitting = submittedGeneration != null;
    const button = $("start");
    const active = ["task_starting", "running"].includes(snapshot?.session_state);
    const canRestart = replay.restartable && active;
    const replacing = replay.restartable && snapshot?.session_state === "switch_pending";
    button.disabled = !connected || (!canRestart && snapshot?.session_state !== "ready") || submitting;
    text(button, replacing || (canRestart && submitting) ? copy.restarting
      : canRestart ? copy.restart
      : active || submitting ? copy.playing
      : snapshot?.task_generation ? copy.restart : copy.start);
  } else if (live) {
    const active = snapshot?.session_state === "running";
    $("start").disabled = !connected || snapshot?.session_state !== "ready" || submittedGeneration != null ||
      (live.orders_url && (!nextOrder || checkingOrders || live.automatic));
    $("stop-live").disabled = !connected || !active;
  }
}

function planRow(id, scopeId) {
  const task = tasks.get(id);
  const row = element("li", "plan-row");
  row.dataset.taskId = id;
  row.dataset.scoped = id === scopeId;
  if (id === scopeId) row.setAttribute("aria-current", "step");
  row.append(element("span", "step-number", String(task.number).padStart(2, "0")));
  const description = element("div");
  description.append(element("strong", "", task.name));
  if (task.detail) description.append(element("p", "muted", task.detail));
  row.append(description);
  return row;
}

function renderPlan(scopeId) {
  const planning = report?.planning ?? [];
  const stamp = [report?.task_generation, planning.length, scopeId].join(":");
  if (planStamp === stamp) return;
  planStamp = stamp;
  const order = (live ?? replay)?.order_title;
  $("order-card").hidden = !order || !planning.length;
  $("plan-empty").hidden = !order || !!planning.length;

  const items = order || planning.length ? planning.map((step) => {
    const item = element("li", "plan-group");
    const time = element("time");
    timestamp(time, step.at);
    const heading = element("div", "plan-group-heading");
    heading.append(element("strong", "", step.title), time);
    item.append(heading, element("p", "muted", step.reason || step.summary));
    if (step.task_ids.length) {
      const list = element("ol", "plan-steps");
      list.append(...step.task_ids.map((id) => planRow(id, scopeId)));
      item.append(list);
    }
    return item;
  }) : plan.subtasks.map((task) => planRow(task.id, scopeId));

  $("plan-list").replaceChildren(...items);
}

function renderProgress(observations, scopeId, jobs) {
  const overall = report?.overall_progress ?? { completed: 0, total: plan.subtasks.length };
  text($("overall-value"), `${overall.completed} / ${overall.total}`);
  if (replay) {
    text($("observation-value"), `${observations.length} / ${replay.sample_times_s.length}`);
    const readSamples = new Set(observations.map((item) => item.sample_index));
    for (const [index, button] of sampleButtons.entries()) {
      const read = readSamples.has(index);
      button.dataset.read = read;
      text(button, `${copy.seconds(replay.sample_times_s[index])} · ${read ? copy.read : copy.unread}`);
    }
  }

  text($("scope-value"), tasks.get(scopeId)?.name ?? copy.awaitStage);
  const lastFrame = observations.at(-1);
  const current = report?.subtasks.find((task) => task.task_id === scopeId);
  const range = replay?.stages?.find((stage) => stage.stage_id === scopeId)
    ?? (replay?.stage_id === scopeId && replay ? { start_s: 0, end_s: replay.duration_s } : null);
  const review = [...jobs.values()].findLast((events) => events[0].task_id === scopeId)?.at(-1);
  const stageBadge = $("stage-status");
  stageBadge.hidden = !scopeId;
  const terminal = current && ["blocked", "failed", "completed", "unfinished"].includes(current.status);
  const reviewing = review && ["running", "generating"].includes(review.status);
  const reviewLabel = (reviewing || review?.phase === "final") && copy.reviewStates[review.status];
  const stageLabel = terminal ? copy.statuses[current.status] : reviewLabel ? reviewLabel
    : live && current?.status === "running" ? copy.running
    : report?.termination ? copy.statuses.unverified
    : (range || replay?.agent_review) && lastFrame ? copy.sampleStage : copy.waitReview;
  stageBadge.dataset.status = terminal ? current.status : reviewing || (live && current?.status === "running") ? "running" : "pending";
  text(stageBadge, replay?.marker_playback && current?.status === "completed"
    ? copy.statuses["replay-complete"] : stageLabel);

  const source = $("plot-source");
  let series = [];
  let duration = 0;
  let elapsed = 0;
  if (scopeId && range && lastFrame) {
    duration = range.end_s - range.start_s;
    elapsed = replay?.marker_playback && current?.status === "completed"
      ? duration : Math.min(duration, Math.max(0, lastFrame.time_s - range.start_s));
    series = simulatedProgress(elapsed, duration);
    text(source, copy.simulated);
  } else if (scopeId && (!replay || replay.agent_review)) {
    const updates = report?.decisions.filter((entry) => entry.task_id === scopeId && entry.percent != null) ?? [];
    if (updates.length && replay?.agent_review && lastFrame) {
      const timesByStep = new Map(observations.map((frame) => [frame.step, frame.time_s]));
      const start = timesByStep.get(updates[0].step) ?? observations[0].time_s;
      series = updates.map((entry) => {
        const observed = (timesByStep.get(entry.step) ?? start) - start;
        elapsed = Math.max(elapsed, observed);
        return [elapsed, entry.percent / 100];
      });
      if (current?.status === "running" && lastFrame.time_s - start > elapsed) {
        elapsed = lastFrame.time_s - start;
        series.push([elapsed, series.at(-1)[1]]);
      }
      duration = Math.max(1, elapsed);
      text(source, copy.checkpoints);
    } else if (updates.length && !replay) {
      const first = Date.parse(updates[0].updated_at);
      series = updates.map((entry) => [(Date.parse(entry.updated_at) - first) / 1000, entry.percent / 100]);
      elapsed = series.at(-1)[0];
      duration = Math.max(1, elapsed);
      text(source, live ? copy.measuredLive : copy.measured);
    }
  }
  source.hidden = !series.length;
  text($("plot-value"), series.length ? series.at(-1)[1].toFixed(3) : "—");
  text($("plot-time"), !series.length ? "" : replay?.agent_review ? copy.seconds(elapsed)
    : `${copy.seconds(elapsed)} / ${copy.seconds(duration)}`);
  drawPlot(series, duration);
}

function runtimeDetails(entry) {
  if (MODEL_CONNECTION_ERROR.test(entry.detail ?? "")) return copy.modelConnectionError;
  if (language === "zh-cn" && entry.source === "inspect_runtime") {
    if (entry.detail === "Latest step and runtime components show no recorded issue.") return "最近一次检查未发现异常。";
    if (entry.detail === "No environment step has been observed.") return "等待首条环境观测。";
  }
  return entry.detail;
}

function renderRuntime(observations, entries) {
  const panel = $("runtime");
  const anomalies = entries.filter((entry) => entry.status === "anomaly");
  const last = anomalies.at(-1) ?? entries.at(-1);
  panel.replaceChildren();
  if (replay?.sample_rate_hz && observations.length) {
    panel.append(element("p", "check-note", copy.capture(replay.sample_rate_hz, observations.length)));
  }
  if (!last) {
    if (!panel.childElementCount) panel.append(element("p", "muted", copy.awaitRuntime));
    return;
  }
  panel.append(element("p", "muted", copy.checks(entries.filter((entry) => entry.source === "inspect_runtime").length, anomalies.length)));
  const meta = element("div", "check-meta");
  meta.append(tag(last.status), element("strong", "", tasks.get(last.task_id)?.name ?? toolName(last.source)));
  panel.append(meta, element("p", "check-note", runtimeDetails(last)));
}

function outcomeStatus(end) {
  if (replay?.marker_playback && end.outcome === "unverified" && end.planner_status === "replay_complete") {
    return "replay-complete";
  }
  if (replay && end.outcome === "unverified" && end.planner_status === "verified_video") {
    return "video-verified";
  }
  return end.outcome;
}

function terminationFields(end, blocked) {
  const failedReview = report?.replay?.review_events?.findLast((entry) =>
    entry.task_id === blocked?.task_id && (replay?.agent_review || entry.phase === "final") && entry.next_check);
  const cause = end.error ?? (failedReview?.reason || end.subtask_failure?.summary || end.last_issue || blocked?.summary);
  const evidence = end.subtask_failure?.evidence ?? blocked?.evidence;
  return [
    [copy.cause, MODEL_CONNECTION_ERROR.test(cause ?? "") ? copy.modelConnectionError : cause],
    [copy.evidence, MODEL_CONNECTION_ERROR.test(evidence ?? "") ? copy.modelConnectionError : evidence],
    [copy.decided, failedReview?.summary],
    [copy.nextCheck, failedReview?.next_check],
    [copy.conclusion, end.planner_summary],
    [copy.environment, end.native_success == null ? "" : end.native_success ? copy.verified : copy.unsuccessful],
  ];
}

function detailList(fields, className) {
  const details = element("dl", className);
  const seen = new Set();
  for (const [label, value] of fields) {
    if (!value || seen.has(value)) continue;
    details.append(element("dt", "", label), element("dd", "", value));
    seen.add(value);
  }
  return details;
}

function decisionNarrative(entry) {
  return entry.narrative || [entry.evidence, entry.reason, entry.summary, entry.next_check].filter(Boolean).join(" ");
}

function renderTermination(end, blocked) {
  const section = $("termination");
  const link = $("outcome-link");
  link.hidden = !end;
  if (!end) {
    const error = snapshot?.state === "failed" && snapshot.error;
    section.replaceChildren(element("p", "muted", error || copy.awaitTermination));
    if (blocked) {
      const meta = element("p", "check-meta");
      meta.append(tag(blocked.status), element("strong", "", tasks.get(blocked.task_id)?.name));
      section.append(meta, element("p", "check-note", blocked.summary));
    }
    return;
  }
  const outcome = outcomeStatus(end);
  link.dataset.status = outcome;
  text(link, copy.statuses[outcome] ?? outcome);
  const meta = element("div", "check-meta");
  meta.append(tag(outcome), element("strong", "", tasks.get(blocked?.task_id ?? end.task_id)?.name));
  section.replaceChildren(meta);
  const fields = detailList(terminationFields(end, blocked), "outcome-details");
  if (fields.childElementCount) section.append(fields);
  else if (end.outcome === "unverified") section.append(element("p", "muted", copy.noVerdict));
}

function traceRow({ key, title, kind, at, status, summary, note, milestones }) {
  const item = element("li", "trace-item");
  item.dataset.key = key;
  item.dataset.kind = kind;
  if (status) item.dataset.status = status;
  const meta = element("div", "trace-meta");
  const time = element("time");
  timestamp(time, at);
  meta.append(element("span", "", kind), time);
  item.append(meta, element("h3", "", title));
  if (note) item.append(element("p", "trace-note", note));
  if (milestones?.length) {
    const row = element("div", "trace-milestones");
    for (const event of milestones) {
      const seconds = (Date.parse(event.at) - Date.parse(at)) / 1000;
      const elapsed = seconds > 0 ? ` +${seconds.toFixed(1)}s` : "";
      const mark = element("span", "", copy.reviewStates[event.status] + elapsed);
      mark.dataset.status = event.status;
      mark.title = formatTime.format(new Date(event.at));
      row.append(mark);
    }
    item.append(row);
  }
  if (summary) item.append(element("p", "trace-summary", summary));
  return item;
}

function latestScroll() {
  if (!traceTarget) return 0;
  const bottom = traceTarget.getBoundingClientRect().bottom - cot.getBoundingClientRect().top;
  const target = cot.scrollTop + bottom - cot.clientHeight + 12;
  return Math.max(0, Math.min(cot.scrollHeight - cot.clientHeight, target));
}

function scrollToLive() {
  if (!following) return;
  cot.scrollTop = latestScroll();
  automaticScroll = cot.scrollTop;
}

function revealPlanning(item, step) {
  const rate = replay?.planning_chars_per_second;
  if (!rate || window.matchMedia("(prefers-reduced-motion: reduce)").matches) return;
  const paragraph = item?.querySelector(".trace-summary");
  if (!paragraph) return;
  const characters = Array.from(paragraph.textContent);
  const elapsed = Math.max(0, Date.now() - Date.parse(step.at));
  if (elapsed >= characters.length * 1000 / rate) return;
  const started = performance.now() - elapsed;
  let shown = -1;
  function reveal() {
    if (!paragraph.isConnected) return;
    const count = Math.min(characters.length, 1 + Math.floor((performance.now() - started) * rate / 1000));
    if (count !== shown) {
      text(paragraph, characters.slice(0, count).join(""));
      shown = count;
      scrollToLive();
    }
    if (count < characters.length) requestAnimationFrame(reveal);
  }
  reveal();
}

function renderTrace(firstFrames, jobs, decisions, runtime, end, blocked) {
  const planning = report?.planning ?? [];
  const draft = reviewData()?.review_draft;
  const stamp = [
    report?.task_generation, planning.length, firstFrames.length, decisions.length, runtime.length,
    reviewData()?.review_events?.length, draft?.at, end?.at,
  ].join(":");
  if (traceStamp === stamp) return;
  traceStamp = stamp;

  const rows = planning.map((step, index) => ({
    key: `planning-${index}`, kind: copy.planTrace, mode: "plan", title: step.title, at: step.at,
    summary: decisionNarrative(step),
  }));
  for (const first of firstFrames) {
    const task = tasks.get(first.stage_id);
    rows.push({
      key: `stage-${first.stage_id}`, kind: copy.stageTrace, mode: "stage", title: task.name, at: first.at,
      summary: [copy.stageObservation(copy.seconds(first.time_s)), task.detail && copy.stageGoal(task.detail)].filter(Boolean).join(" "),
    });
  }
  for (const [key, milestones] of jobs) {
    const first = milestones[0];
    const last = milestones.at(-1);
    const source = draft && reviewKey(draft) === key ? draft : last;
    const times = source.times_s.length ? source.times_s : first.times_s;
    const note = times.length ? `${copy.video} ${copy.seconds(times[0])}–${copy.seconds(times.at(-1))}` : "";
    const unavailable = last.status === "failed" && MODEL_CONNECTION_ERROR.test(source.evidence ?? "");
    rows.push({
      key, kind: copy.reviewTrace, mode: "review", at: first.at, status: last.status, note, milestones,
      title: `${tasks.get(last.task_id)?.name} · ${copy.phases[last.phase]}`,
      summary: unavailable ? copy.reviewConnectionError : decisionNarrative(source),
    });
  }
  if (replay?.agent_review) {
    const started = new Set();
    for (const decision of decisions) {
      if (started.has(decision.task_id)) continue;
      started.add(decision.task_id);
      const task = tasks.get(decision.task_id);
      rows.push({
        key: `stage-${decision.task_id}`, kind: copy.stageTrace, mode: "stage", at: decision.updated_at,
        title: task.name, summary: [decision.summary, task.detail && copy.stageGoal(task.detail)].filter(Boolean).join(" "),
      });
    }
  } else if (!replay?.stages || replay.marker_playback) {
    for (const [index, decision] of decisions.entries()) {
      if (replay?.marker_playback && decision.status === "running") continue;
      if (live && decision.status === "running" && decision.summary === decisions[index - 1]?.summary) continue;
      rows.push({
        key: `decision-${index}`, kind: replay?.marker_playback ? copy.marker : copy.trace,
        mode: "review", at: decision.updated_at,
        status: decision.status, title: tasks.get(decision.task_id)?.name, summary: decisionNarrative(decision),
      });
    }
  }
  for (const [index, entry] of runtime.entries()) {
    if (entry.status !== "anomaly") continue;
    rows.push({
      key: `runtime-${index}`, kind: copy.runtime, mode: "runtime", at: entry.at, status: "anomaly",
      title: tasks.get(entry.task_id)?.name ?? toolName(entry.source), summary: runtimeDetails(entry),
    });
  }
  if (end) rows.push({
    key: "outcome", kind: copy.termination, mode: "outcome", at: end.at, status: outcomeStatus(end),
    title: copy.statuses[outcomeStatus(end)],
    summary: [...new Set(terminationFields(end, blocked).map(([, value]) => value).filter(Boolean))].join(" "),
  });

  const scrollTop = cot.scrollTop;
  const items = rows.sort((a, b) => a.at.localeCompare(b.at)).map((row) => {
    const item = traceRow(row);
    item.classList.add(`trace-${row.mode}`);
    return item;
  });
  cotList.replaceChildren(...items);
  $("cot-empty").hidden = items.length > 0;
  planJump.hidden = !planning.length;
  traceTarget = (activeReview && items.find((entry) => entry.dataset.key === reviewKey(activeReview))) ?? items.at(-1);
  if (following) {
    scrollToLive();
  } else {
    cot.scrollTop = scrollTop;
    automaticScroll = cot.scrollTop;
  }
  if (planning.length && !decisions.length && !end) {
    revealPlanning(items.find((item) => item.dataset.key === `planning-${planning.length - 1}`), planning.at(-1));
  }
}

function renderReport() {
  const observations = report?.replay?.observations ?? [];
  const decisions = report?.decisions ?? [];
  const runtime = report?.runtime ?? [];
  const end = report?.termination;
  const blocked = report?.subtasks.findLast((entry) => ["blocked", "failed"].includes(entry.status));
  const lastFrame = observations.at(-1);
  const scope = replay?.agent_review || replay?.marker_playback
    ? decisions.at(-1)?.task_id
    : lastFrame?.stage_id ?? (report ? replay?.stage_id ?? decisions.at(-1)?.task_id : null);
  const stages = new Map();
  for (const observation of observations) {
    if (observation.stage_id && !stages.has(observation.stage_id)) {
      stages.set(observation.stage_id, observation);
    }
  }
  const jobs = new Map();
  for (const event of reviewData()?.review_events ?? []) {
    const key = reviewKey(event);
    if (!jobs.has(key)) jobs.set(key, []);
    jobs.get(key).push(event);
  }
  activeReview = end ? null : [...jobs.values()].map((events) => events.at(-1))
    .find((entry) => ["running", "generating"].includes(entry.status));
  renderPlan(scope);
  renderProgress(observations, scope, jobs);
  renderTrace([...stages.values()], jobs, decisions, runtime, end, blocked);
  renderRuntime(observations, runtime);
  renderTermination(end, blocked);
  const download = $("export");
  download.setAttribute("aria-disabled", String(!report));
  if (report) download.href = `/api/session/report?generation=${report.task_generation}&download=true`;
  else download.removeAttribute("href");
}

function renderMedia() {
  const available = !!snapshot?.has_video;
  const showVideo = available && mediaView === "video";
  const showFrame = !showVideo && !!shownFrame;
  if (available) {
    const url = replay ? "/api/session/video" : `/api/session/video?generation=${snapshot.task_generation}`;
    if (video.getAttribute("src") !== url) video.src = url;
  } else if (video.hasAttribute("src")) {
    video.removeAttribute("src");
    video.load();
  }
  if (!showVideo && !video.hidden) video.pause();
  video.hidden = !showVideo;
  frame.hidden = !showFrame;
  const placeholder = $("camera-placeholder");
  text(placeholder, frameError ? copy.frameError : copy.awaitFrame);
  placeholder.hidden = showVideo || showFrame;
  $("media-controls").hidden = !available;
  $("view-video").setAttribute("aria-pressed", String(showVideo));
  $("view-frame").setAttribute("aria-pressed", String(!showVideo));
  for (const button of sampleButtons) button.disabled = !available;

  let caption = "";
  if (showVideo) {
    caption = replay ? `${copy.video} · ${copy.seconds(replay.duration_s)}` : copy.video;
  } else if (showFrame) {
    const observation = shownFrame.observation;
    caption = observation
      ? copy.observed(copy.seconds(observation.time_s), observation.sample_index + 1)
      : copy.step(shownFrame.index);
  }
  text($("camera-caption"), caption);
  $("camera-caption").hidden = !caption;
  $("camera-caption").parentElement.hidden = !caption && !sampleButtons.length;
}

async function refreshFrame() {
  const kind = replay?.frame_kind ?? Object.keys(snapshot?.frame_available ?? {})[0];
  if (!snapshot?.frame_available[kind]) return;
  const index = snapshot.frame_idx;
  const observation = report?.replay?.observations.at(-1);
  if (replay && observation?.step !== index) return;
  const generation = snapshot.task_generation;
  const query = new URLSearchParams({ kind, generation, index });
  const key = query.toString();
  if (requestedFrame === key) return;
  requestedFrame = key;
  frameError = false;
  const image = new Image();
  image.id = "frame";
  image.alt = replay?.camera_label ?? copy.camera;
  image.hidden = true;
  image.src = `/api/session/frame?${query}`;
  try {
    await image.decode();
  } catch {
    if (requestedFrame === key) {
      requestedFrame = null;
      frameError = true;
      renderMedia();
    }
    return;
  }
  if (requestedFrame !== key) return;
  frame.replaceWith(image);
  frame = image;
  shownFrame = { index, observation };
  renderMedia();
}

function selectMedia(view, seek) {
  mediaView = view;
  renderMedia();
  if (seek != null) video.currentTime = seek;
  if (view === "frame") refreshFrame();
}

async function refreshReport() {
  if (!connected || snapshot?.report_revision == null || report?.revision >= snapshot.report_revision || reportRequest || reportRetry) return;
  const generation = snapshot.task_generation;
  const request = Symbol();
  reportRequest = request;
  try {
    const result = await requestJSON(`/api/session/report?generation=${generation}`);
    if (reportRequest !== request) return;
    report = result;
    if (live?.orders_url && report.live) {
      setPlan(report.initial_plan);
      live = report.live;
      text($("order-title"), live.order_title);
    }
    showFeedback("");
    renderReport();
    renderActivity();
    refreshFrame();
  } catch {
    if (reportRequest !== request) return;
    showFeedback(copy.reportError);
    reportRetry = setTimeout(() => {
      reportRetry = null;
      refreshReport();
    }, 1500);
  } finally {
    if (reportRequest === request) {
      reportRequest = null;
      refreshReport();
    }
  }
}

function applySnapshot(data) {
  const changed = snapshot?.task_generation !== data.task_generation ||
    (data.report_revision ?? -1) < (snapshot?.report_revision ?? -1);
  const wasReady = snapshot?.session_state === "ready";
  snapshot = data;
  if (live?.orders_url && !live.automatic && !wasReady && data.session_state === "ready") refreshOrders();
  connected = true;
  if (changed) {
    report = reportRequest = requestedFrame = shownFrame = null;
    planStamp = traceStamp = null;
    clearTimeout(reportRetry);
    reportRetry = null;
    frameError = false;
    frame.removeAttribute("src");
    if (replay?.restartable && video.getAttribute("src")) {
      video.pause();
      video.currentTime = 0;
    }
    following = true;
    $("follow-latest").hidden = true;
    mediaView = replay && !data.task_generation ? "video" : "frame";
    showFeedback("");
    renderReport();
  }
  if (submittedGeneration !== data.task_generation ||
      ["task_starting", "switch_pending"].includes(data.session_state)) {
    submittedGeneration = null;
  }
  if (data.state === "failed" && !report?.termination) renderTermination(null, null);
  renderActivity();
  renderMedia();
  refreshFrame();
  refreshReport();
}

async function refreshOrders() {
  if (checkingOrders) return;
  checkingOrders = true;
  nextOrder = null;
  $("queue-refresh").disabled = true;
  if (!live.automatic) text($("queue-status"), copy.checking);
  renderActivity();
  try {
    if (live.automatic) {
      const data = await requestJSON("/api/orders/status");
      const notes = [data.message, data.syncError];
      if (data.lastSync) notes.push(copy.orderSynced(data.lastSync.slice(11)));
      if (data.pool?.unchecked) notes.push(copy.orderWaiting(data.pool.unchecked));
      if (data.pool?.missing) notes.push(copy.orderMissing(data.pool.missing));
      text($("queue-status"), notes.filter(Boolean).join(" · "));
    } else {
      const { orders, next, active, partial, pool } = await requestJSON(`${live.orders_url}?allow_partial=true`);
      nextOrder = next;
      const count = orders.filter(row => row.status === "pending").length;
      const message = active ? copy.orderActive(active) : copy.orderQueue(orders.length, count, next);
      const notes = [message];
      if (partial) notes.push(copy.orderPartial);
      if (pool?.missing) notes.push(copy.orderMissing(pool.missing));
      text($("queue-status"), notes.join(" · "));
      const reasons = new Map();
      for (const { reason } of orders) {
        if (reason) reasons.set(reason, (reasons.get(reason) ?? 0) + 1);
      }
      $("queue-status").title = Array.from(reasons, ([reason, total]) => `${reason} × ${total}`).join("\n");
    }
  } catch (error) {
    text($("queue-status"), error.message);
  } finally {
    checkingOrders = false;
    $("queue-refresh").disabled = false;
    renderActivity();
  }
}

async function startTask() {
  const selected = nextOrder;
  const generation = snapshot.task_generation;
  submittedGeneration = generation;
  showFeedback("");
  renderActivity();
  try {
    const command = live?.orders_url ? `/rpent-task ${selected.orderId} ${selected.itemSkuId}` : (live ?? replay).start_command;
    await requestJSON("/api/session/messages", { method: "POST", body: { text: command } });
    if (live?.orders_url) {
      nextOrder = null;
      text($("queue-status"), copy.running);
    }
  } catch (error) {
    if (snapshot.task_generation === generation && (replay?.restartable || snapshot.session_state === "ready")) {
      showFeedback(`${copy.startError} ${error.message}`);
    }
    submittedGeneration = null;
    if (live?.orders_url && selected) {
      nextOrder = null;
      text($("queue-status"), copy.orderUncertain);
      try {
        const local = await requestJSON(`/api/orders/local?order_id=${encodeURIComponent(selected.orderId)}`);
        if (local.active) text($("queue-status"), copy.orderActive(local.active));
        else if (!local.checking) refreshOrders();
      } catch {
        // Keep the start button disabled until a fresh order snapshot succeeds.
      }
    }
    renderActivity();
  }
}

async function stopLive() {
  try {
    await requestJSON("/api/vla/v1/stop", { method: "POST", body: { generation: snapshot.task_generation } });
    showFeedback(copy.stoppingLive);
  } catch (error) {
    showFeedback(error.message);
  }
}

function setPlan(value) {
  plan = value;
  tasks.clear();
  for (const [index, task] of plan.subtasks.entries()) {
    tasks.set(task.id, {
      name: task.label ?? task.title,
      detail: task.completion_condition || (task.label ? task.title : ""),
      number: index + 1,
    });
  }
  text($("title"), plan.title);
  document.title = plan.title;
}

async function boot() {
  document.querySelectorAll("[data-copy]").forEach((node) => text(node, copy[node.dataset.copy]));
  const follow = $("follow-latest");
  const cotActions = element("div", "cot-actions");
  follow.replaceWith(cotActions);
  planJump.type = "button";
  planJump.hidden = true;
  cotActions.append(planJump, follow);
  planJump.addEventListener("click", () => {
    following = false;
    follow.hidden = false;
    cot.focus({ preventScroll: true });
    cot.scrollTop = automaticScroll = 0;
  });
  cot.addEventListener("scroll", () => {
    if (Math.abs(cot.scrollTop - automaticScroll) < 2) return;
    following = Math.abs(cot.scrollTop - latestScroll()) < 8;
    follow.hidden = following;
  });
  follow.addEventListener("click", () => {
    following = true;
    follow.hidden = true;
    cot.focus({ preventScroll: true });
    scrollToLive();
  });
  new ResizeObserver(scrollToLive).observe(cot);

  try {
    const config = await requestJSON("/api/commands");
    replay = config.replay;
    live = config.live;
    setPlan(config.task_plan);
    if (replay) {
      if (replay.marker_playback) text($("overall-unit"), copy.stagesPlayed);
      const clips = replay.agent_review ? copy.continuous : replay.stages
        ? (language === "zh-cn" ? `${replay.stages.length} 个任务片段` : `${replay.stages.length} stage clips`)
        : `Episode ${String(replay.episode).padStart(6, "0")}`;
      text($("source"), copy.source(replay.camera_label, clips, replay.duration_s.toFixed(1)));
      $("source").hidden = false;
      $("observation-summary").hidden = false;
      $("start").hidden = false;
      $("start").addEventListener("click", startTask);
      if (replay.order_title) {
        text($("order-title"), replay.order_title);
        $("planning-mode").hidden = false;
      }
      if (!replay.stages && !replay.agent_review) {
        for (const time of replay.sample_times_s) {
          const row = element("li");
          const button = element("button");
          button.type = "button";
          button.disabled = true;
          button.addEventListener("click", () => selectMedia("video", time));
          row.append(button);
          $("samples").append(row);
          sampleButtons.push(button);
        }
        $("samples").hidden = false;
      }
    }
    if (live) {
      text($("source"), copy.liveSource[live.mode]);
      $("source").hidden = false;
      $("start").hidden = false;
      text($("start"), live.mode === "observe" ? copy.startObserve : copy.startLive);
      $("start").addEventListener("click", startTask);
      $("stop-live").hidden = false;
      $("stop-live").addEventListener("click", stopLive);
      text($("order-title"), live.order_title);
      if (live.orders_url) {
        $("queue").hidden = false;
        $("queue-refresh").hidden = live.automatic;
        $("queue-refresh").addEventListener("click", refreshOrders);
        $("start").hidden = live.automatic;
        if (live.mode !== "observe") text($("start"), copy.nextOrder);
        text($("plan-empty"), copy.waitingOrder);
        if (live.automatic) {
          refreshOrders();
          setInterval(refreshOrders, 2000);
        }
      }
    }
    $("view-frame").addEventListener("click", () => selectMedia("frame"));
    $("view-video").addEventListener("click", () => selectMedia("video"));
    renderReport();
    const stream = new EventSource("/api/session/stream");
    stream.onmessage = (event) => applySnapshot(JSON.parse(event.data));
    stream.onerror = () => {
      connected = false;
      renderActivity();
    };
  } catch (error) {
    showFeedback(copy.bootError);
    console.error(error);
  }
}

boot();
