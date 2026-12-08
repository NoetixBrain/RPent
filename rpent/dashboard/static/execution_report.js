import { requestJSON } from "./http.js";

const COPY = {
  en: {
    exportJson: "Export JSON",
    overall: "Overall progress",
    completed: (done, total) => `${done}/${total} subtasks complete`,
    anomalies: (count) => `${count} anomaly events`,
    plan: "Initial plan and subtask progress",
    condition: "Done when",
    decisions: "Decision summaries",
    runtime: "Runtime checks and anomalies",
    termination: "Run outcome",
    loading: "Loading report…",
    unavailableReport: "The report could not be loaded.",
    retry: "Retry",
    agentObservation: "Agent-reported observation",
    uncertain: "Execution outcome uncertain",
    step: (number) => `Step ${number}`,
    nativeSuccess: { true: "Environment confirmed success", false: "Environment did not meet the goal", null: "No native verdict recorded" },
    statuses: {
      pending: "Pending", running: "Running", completed: "Complete", blocked: "Blocked",
      failed: "Failed", unfinished: "Unfinished", ok: "Clear", anomaly: "Anomaly", unavailable: "Unobserved",
      cancelled: "Cancelled", succeeded: "Succeeded", unverified: "Unverified",
    },
    noEntries: "No entries yet.",
  },
  "zh-cn": {
    exportJson: "导出 JSON",
    overall: "整体进度",
    completed: (done, total) => `已完成 ${done}/${total} 个子任务`,
    anomalies: (count) => `${count} 条异常记录`,
    plan: "初始任务拆解与逐项进度",
    condition: "完成条件",
    decisions: "决策摘要",
    runtime: "运行时检查与异常",
    termination: "执行结果与终止原因",
    loading: "正在加载报告…",
    unavailableReport: "报告加载失败。",
    retry: "重试",
    agentObservation: "智能体上报的观测",
    uncertain: "执行结果不确定",
    step: (number) => `步骤 ${number}`,
    nativeSuccess: { true: "环境已确认达成目标", false: "环境判定目标未达成", null: "暂无环境判定" },
    statuses: {
      pending: "待执行", running: "执行中", completed: "已完成", blocked: "受阻",
      failed: "失败", unfinished: "未结项", ok: "未发现异常", anomaly: "异常", unavailable: "待观测",
      cancelled: "已中止", succeeded: "成功", unverified: "待核验",
    },
    noEntries: "暂无记录。",
  },
};

function element(tag, className, content) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (content != null) node.textContent = content;
  return node;
}

function statusTag(status, copy) {
  const node = element("span", "report-status", copy.statuses[status]);
  node.dataset.status = status;
  return node;
}

function progressBar(value, label) {
  const node = element("progress", "report-progress");
  node.max = 100;
  node.value = value;
  node.setAttribute("aria-label", label);
  return node;
}

function reportRow(title, status, copy) {
  const node = element("li", "report-row");
  const heading = element("div", "report-row-heading");
  heading.append(element("strong", "", title), statusTag(status, copy));
  node.append(heading);
  return node;
}

function recordTime(timestamp, language) {
  const node = element("time", "meta", new Date(timestamp).toLocaleTimeString(language));
  node.dateTime = timestamp;
  return node;
}

function historySection(title, rows, copy, expanded) {
  const section = element("details", "report-section");
  section.open = expanded;
  section.append(element("summary", "", title));
  if (rows.length) {
    const list = element("ul", "report-list");
    list.append(...rows);
    section.append(list);
  } else {
    section.append(element("p", "meta", copy.noEntries));
  }
  return section;
}

function renderReport(report, body, progressSummary, copy, viewState, language) {
  const { initial_plan: plan, overall_progress: overall, termination } = report;
  const names = new Map(plan.subtasks.map((task) => [task.id, task.title]));
  const anomalyCount = report.runtime.filter((entry) => entry.status === "anomaly").length;
  const progress = copy.completed(overall.completed, overall.total);
  progressSummary.textContent = anomalyCount ? `${progress} · ${copy.anomalies(anomalyCount)}` : progress;
  const overview = element("div", "report-overview");
  const download = element("a", "report-download", copy.exportJson);
  download.href = `/api/session/report?generation=${report.task_generation}&download=true`;
  download.download = "execution_report.json";
  overview.append(element("h2", "", plan.title), download);

  const planSection = element("section", "report-section");
  const taskList = element("ol", "report-list report-task-list");
  const states = new Map(report.subtasks.map((task) => [task.task_id, task]));
  for (const task of plan.subtasks) {
    const state = states.get(task.id);
    const row = reportRow(task.title, state.status, copy);
    row.firstElementChild.prepend(element("code", "meta", task.id));
    if (task.completion_condition) {
      row.append(element("p", "meta", `${copy.condition} · ${task.completion_condition}`));
    }
    if (state.summary) row.append(element("p", "", state.summary));
    if (state.percent != null && state.status !== "pending") {
      row.firstElementChild.append(element("span", "meta", `${state.percent}%`));
      row.append(progressBar(state.percent, `${task.title} ${state.percent}%`));
    }
    taskList.append(row);
  }
  planSection.append(element("h3", "", copy.plan), taskList);

  const decisions = report.decisions.slice().reverse().map((entry) => {
    const row = reportRow(names.get(entry.task_id), entry.status, copy);
    row.firstElementChild.append(recordTime(entry.updated_at, language));
    row.append(element("p", "", entry.summary));
    if (entry.evidence) row.append(element("p", "meta", entry.evidence));
    if (entry.step != null) row.append(element("span", "meta", copy.step(entry.step)));
    return row;
  });
  const runtime = report.runtime.slice().reverse().map((entry) => {
    const row = reportRow(entry.source, entry.status, copy);
    row.firstElementChild.append(recordTime(entry.at, language));
    row.append(element("p", "", entry.detail));
    const context = [
      names.get(entry.task_id),
      entry.step == null ? null : copy.step(entry.step),
      entry.reported_by_agent ? copy.agentObservation : null,
      entry.execution_uncertain ? copy.uncertain : null,
    ].filter(Boolean);
    if (context.length) row.append(element("p", "meta", context.join(" · ")));
    return row;
  });

  const sections = [overview, progressBar(overall.percent, copy.overall)];
  if (termination) {
    const outcome = element("section", "report-section report-termination");
    outcome.append(element("h3", "", copy.termination), statusTag(termination.outcome, copy));
    outcome.append(element("p", "meta", copy.nativeSuccess[termination.native_success]));
    const reasons = new Set([
      termination.error,
      termination.subtask_failure?.summary,
      termination.subtask_failure?.evidence,
      termination.last_issue,
      termination.planner_summary,
    ].filter(Boolean));
    for (const reason of reasons) outcome.append(element("p", "", reason));
    const context = [
      names.get(termination.task_id),
      termination.step == null ? null : copy.step(termination.step),
      termination.action,
    ].filter(Boolean);
    if (context.length) outcome.append(element("p", "meta", context.join(" · ")));
    sections.push(outcome);
  }
  const decisionSection = historySection(copy.decisions, decisions, copy, viewState.decisions);
  const runtimeSection = historySection(copy.runtime, runtime, copy, viewState.runtime);
  decisionSection.addEventListener("toggle", () => { viewState.decisions = decisionSection.open; });
  runtimeSection.addEventListener("toggle", () => { viewState.runtime = runtimeSection.open; });
  body.replaceChildren(...sections, planSection, decisionSection, runtimeSection);
}

export function createExecutionReport({ language, panel, body, progressSummary }) {
  const copy = COPY[language];
  const viewState = { decisions: false, runtime: true };
  let requested = null;
  let generation = null;

  async function applySnapshot(snapshot) {
    if (snapshot.report_revision == null) {
      requested = generation = null;
      panel.hidden = true;
      return;
    }
    const taskGeneration = snapshot.task_generation;
    const request = `${taskGeneration}:${snapshot.report_revision}`;
    if (request === requested) return;
    requested = request;
    if (taskGeneration !== generation) {
      generation = taskGeneration;
      progressSummary.textContent = "";
      body.replaceChildren(element("p", "meta", copy.loading));
    }
    panel.hidden = false;
    try {
      const report = await requestJSON(`/api/session/report?generation=${taskGeneration}`);
      if (requested === request) renderReport(report, body, progressSummary, copy, viewState, language);
    } catch {
      if (requested !== request) return;
      const retry = element("button", "", copy.retry);
      retry.type = "button";
      retry.addEventListener("click", () => {
        requested = null;
        applySnapshot(snapshot);
      });
      body.replaceChildren(element("p", "meta", copy.unavailableReport), retry);
    }
  }

  return { applySnapshot };
}
