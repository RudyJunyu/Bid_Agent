import { ApiClient } from "./api.js";
import { buildMatrixPatch, MatrixDraftStore, matrixDraftEquals, matrixRowValues, matrixValuesWithDraft } from "./matrix-patch.js";

const api = new ApiClient();
const $ = (id) => document.getElementById(id);
const state = {
  user: null, auth: false, projects: [], documents: [], jobs: [], projectId: "", selectedJob: "",
  result: null, refreshing: false, requirements: [], requirementsVersionId: "", requirementCategory: "overview",
  stages: [], bidVersions: [], selectedBidId: "", selectedSections: [], selectedSectionId: "",
  matrixRows: [], matrixSummary: null, matrixMissing: [], matrixBidId: "", findings: [], reviewReadiness: null,
  reviewRuns: [], auditLogs: [], findingFilter: "open", projectAssets: [], expiredAssets: [], exports: [],
  activeView: "source", refreshSerial: 0, requirementsSerial: 0, pipelineSerial: 0, eventCursor: 0,
  templatesLoaded: false, matrixError: "",
  sectionVersions: [], sectionHistoryFor: "", sectionJobResults: {}, assetFields: {},
  analysis: null, analysisBidId: "", analysisSerial: 0,
};
const changeSourceLabels = {
  manual: "人工编辑", rule_generate: "证据生成", llm_generate: "模型成章",
  restore: "版本恢复", seed_placeholder: "待补草稿", migration_backfill: "历史迁移",
};
const assetCategoryLabels = {
  qualification: "资质", personnel: "人员", financial: "财务", performance: "业绩",
  case: "案例", template: "模板", other: "其他",
};
const assetStatusLabels = {
  draft: "草稿", pending_review: "待核实", active: "有效", expired: "过期", disabled: "停用",
};
const assetFieldStatusLabels = { suggested: "待确认", confirmed: "已确认", rejected: "已忽略" };
const assetParseStatusLabels = {
  not_parsed: "未解析", queued: "排队中", running: "解析中", retry_wait: "等待重试",
  cancelling: "取消中", cancelled: "已取消", failed: "解析失败", parsed: "已解析",
};
const labels = { queued: "排队中", running: "执行中", retry_wait: "等待重试", succeeded: "已完成", failed: "失败", cancelling: "取消中", cancelled: "已取消" };
const jobKindLabels = { parse: "文档解析", requirement_refine: "要求精抽", export: "文件导出", section_generation: "章节生成", asset_parse: "资产附件解析" };
const sectionSkipReasonLabels = {
  has_body: "已有实质正文",
  human_finalized: "人工已响应或豁免",
  response_changed: "人工响应记录已变化",
  response_unlinked: "人工响应已解除关联",
  response_added: "新增人工响应关联",
  has_body_changed: "排队期间被写入正文",
  section_changed: "排队或生成期间章节被修改",
};
const stages = { queued: "等待 Worker 领取", starting: "开始处理", verifying_source: "校验原件", parsing: "解析文档", normalizing: "统一结构", requirement_refine: "规则与模型精抽", export_docx: "生成 DOCX / PDF", section_generating: "逐章生成正文", asset_verifying: "校验附件原件", asset_parsing: "解析附件正文", asset_normalizing: "整理附件结构", asset_extracting: "抽取结构化字段", asset_saving: "保存解析结果", succeeded: "完成", failed: "失败", cancelled: "已取消", cancelling: "等待当前步骤结束", retry_wait: "等待自动重试" };
const categoryLabels = {
  overview: "概览", qualification: "资格", rejection: "废标",
  commercial: "商务", technical: "技术", scoring: "评分",
};
const reviewLabels = { draft: "草稿", confirmed: "已确认", rejected: "已驳回", conflict: "待核对" };
const matrixStatusLabels = {
  uncovered: "未覆盖", mapped: "已映射", drafted: "有草稿",
  responded: "已响应", waived: "豁免", missing_material: "缺材料",
};
const deviationStatusLabels = {
  pending_review: "待核对", no_deviation: "无偏离",
  positive: "正偏离", negative: "负偏离",
};
const matrixFieldLabels = {
  status: "响应状态", sectionId: "关联章节", summary: "响应摘要",
  notes: "备注", deviationStatus: "偏离状态", deviationDescription: "偏离说明",
};
let noticeTimer;
const unsavedSections = new Map();
const matrixDrafts = new MatrixDraftStore();
const matrixSaves = new Map();
const MATRIX_VALUE_FIELDS = [
  "status", "sectionId", "summary", "notes", "deviationStatus", "deviationDescription",
];

function matrixSaveKey(projectId, bidId, responseId) {
  return `${projectId || ""}\u0000${bidId || ""}\u0000${responseId || ""}`;
}

const matrixLoadTokens = new Map();

function matrixBidKey(projectId, bidId) {
  return `${projectId || ""}\u0000${bidId || ""}`;
}

function nextMatrixLoadToken(projectId, bidId) {
  const key = matrixBidKey(projectId, bidId);
  const token = (matrixLoadTokens.get(key) || 0) + 1;
  matrixLoadTokens.set(key, token);
  return { key, token };
}

function invalidateMatrixLoads(projectId, bidId) {
  nextMatrixLoadToken(projectId, bidId);
}

function sectionSkipReasonSummary(result) {
  const items = (result && result.skipped) || [];
  if (!items.length) return "";
  const counts = new Map();
  for (const item of items) {
    const label = sectionSkipReasonLabels[item.reason] || item.reason || "已跳过";
    counts.set(label, (counts.get(label) || 0) + 1);
  }
  return Array.from(counts.entries()).map(([label, count]) => `${label} ${count} 章`).join("，");
}

function element(tag, text = "", className = "") {
  const node = document.createElement(tag);
  node.textContent = text;
  node.className = className;
  return node;
}

function notify(message, error = false) {
  clearTimeout(noticeTimer);
  $("notice").textContent = message;
  $("notice").className = `notice${error ? " error" : ""}`;
  $("notice").hidden = false;
  noticeTimer = setTimeout(() => { $("notice").hidden = true; }, error ? 12000 : 6000);
}

function action(text, handler, disabled = false) {
  const button = element("button", text);
  button.type = "button";
  button.disabled = disabled;
  button.addEventListener("click", async () => {
    button.disabled = true;
    try { await handler(); } catch (error) { handleError(error); }
    finally { button.disabled = disabled; }
  });
  return button;
}

function handleError(error) {
  if (error.status === 401) {
    state.user = null;
    $("workspace").hidden = true;
    $("loginPanel").hidden = false;
  }
  notify(error.message || "请求失败，请检查服务连接", true);
}

function selectedProject() { return state.projects.find((item) => item.id === state.projectId); }
function canEdit() { return state.user?.is_admin || ["owner", "editor"].includes(selectedProject()?.access_role); }
function formatTime(value) { return value ? new Date(value).toLocaleString("zh-CN", { timeZone: "Asia/Shanghai", hour12: false }) : ""; }
function requestKey() { return globalThis.crypto?.randomUUID?.() || `request-${Date.now()}-${Math.random().toString(36).slice(2)}`; }

const viewPanels = {
  source: ["sourcePanel", "documentsPanel", "jobsPanel", "eventsPanel"],
  result: ["resultPanel"],
  requirements: ["requirementsPanel"],
  outline: ["pipelinePanel", "outlinePanel"],
  sections: ["sectionsPanel", "matrixPanel"],
  analysis: ["analysisPanel"],
  review: ["reviewPanel"],
  export: ["exportPanel"],
  assets: ["assetsPanel"],
  settings: ["operatorPanel"],
};
let jobStream = null;
let jobStreamId = "";

function applyView() {
  const allPanels = [...new Set(Object.values(viewPanels).flat())];
  for (const id of allPanels) if ($(id)) $(id).hidden = true;
  const view = state.activeView === "settings" && !state.user?.is_admin ? "source" : state.activeView;
  state.activeView = view;
  const empty = $("viewEmpty");
  if (empty) empty.hidden = true;
  if (view === "result" && !state.result) {
    if (empty) {
      empty.textContent = "请先在「原件与任务」中打开一个成功的解析结果。";
      empty.hidden = false;
    }
  } else {
    for (const id of viewPanels[view] || []) if ($(id)) $(id).hidden = false;
    if (view === "source" && $("eventsPanel")) $("eventsPanel").hidden = !state.selectedJob;
  }
  document.querySelectorAll("#workflowNav [data-view]").forEach((button) => {
    const active = button.dataset.view === view;
    button.classList.toggle("active", active);
    if (active) button.setAttribute("aria-current", "page");
    else button.removeAttribute("aria-current");
    if (button.hasAttribute("data-admin-only")) button.hidden = !state.user?.is_admin;
  });
}

function showView(view) {
  state.activeView = view;
  applyView();
  $("workflowNav")?.scrollIntoView({ behavior: "smooth", block: "nearest" });
  if (view === "analysis" && state.projectId) loadAnalysis().catch(handleError);
}

$("workflowNav")?.addEventListener("click", (event) => {
  const button = event.target.closest("[data-view]");
  if (button) showView(button.dataset.view);
});

async function loadIdentity() {
  const status = await api.request("/auth/status");
  state.auth = status.enabled;
  if ($("oidcLogin")) $("oidcLogin").hidden = !status.oidc;
  const result = await api.request("/auth/me");
  state.user = result.user;
  $("identity").textContent = state.auth ? result.user.username : "本机单用户模式";
  $("logout").hidden = !state.auth;
  $("legacyLink").hidden = !result.user.is_admin;
  $("loginPanel").hidden = true;
  $("workspace").hidden = false;
  await loadProjects();
  await loadOperator();
}

async function loadProjects() {
  state.projects = (await api.request("/v1/projects")).projects;
  $("projectCount").textContent = state.projects.length;
  renderProjects();
  const saved = localStorage.getItem("bid.workspace.project");
  const id = state.projectId || saved;
  if (state.projects.some((item) => item.id === id)) await selectProject(id);
  else if (state.projects.length) await selectProject(state.projects[0].id);
}

function renderProjects() {
  const container = $("projectList");
  container.replaceChildren();
  for (const item of state.projects) {
    const button = action(item.project_name, () => selectProject(item.id));
    button.className = `project-button${item.id === state.projectId ? " active" : ""}`;
    button.append(element("span", `${item.document_count || 0} 份文档 · ${formatTime(item.created_at).split(" ")[0]}`));
    container.append(button);
  }
  if (!state.projects.length) container.append(element("p", "创建项目后即可上传招标原件。", "empty-list"));
}

async function selectProject(id) {
  if (state.projectId !== id) {
    state.selectedJob = "";
    state.result = null;
    state.documents = [];
    state.jobs = [];
    state.requirements = [];
    state.requirementsVersionId = "";
    state.stages = [];
    state.bidVersions = [];
    state.selectedBidId = "";
    state.selectedSections = [];
    state.selectedSectionId = "";
    state.sectionVersions = [];
    state.sectionHistoryFor = "";
    state.sectionJobResults = {};
    state.matrixRows = [];
    state.matrixSummary = null;
    state.matrixMissing = [];
    state.matrixBidId = "";
    state.matrixError = "";
    state.findings = [];
    state.reviewReadiness = null;
    state.reviewRuns = [];
    state.auditLogs = [];
    state.projectAssets = [];
    state.expiredAssets = [];
    state.assetFields = {};
    state.exports = [];
    state.eventCursor = 0;
    state.activeView = "source";
    state.refreshSerial += 1;
    closeJobStream();
    renderDocuments();
    renderJobs();
    renderRequirements();
    renderAssets();
    renderStages();
    renderBids();
    renderSectionEditor();
    renderMatrix();
    renderFindings();
    renderExports();
    applyView();
  }
  state.projectId = id;
  localStorage.setItem("bid.workspace.project", id);
  $("emptyState").hidden = true;
  $("projectContent").hidden = false;
  $("activeTitle").textContent = selectedProject()?.project_name || "项目";
  $("accessHint").textContent = canEdit() ? "可管理原件、文档版本与解析任务" : "只读成员：可查看文档、原件与解析结果";
  $("membersPanel").hidden = !state.auth || !(state.user?.is_admin || selectedProject()?.access_role === "owner");
  $("uploadButton").disabled = !canEdit();
  $("saveOperator").disabled = !state.user?.is_admin;
  $("uploadTemplate").disabled = !state.user?.is_admin;
  $("templateFile").disabled = !state.user?.is_admin;
  renderProjects();
  applyView();
  await refreshProject({ includePipeline: true });
}

async function refreshProject({ includePipeline = false } = {}) {
  if (!state.projectId) return;
  const projectId = state.projectId;
  const serial = ++state.refreshSerial;
  const previousJobs = new Map(state.jobs.map((job) => [job.id, job]));
  const [documents, jobs] = await Promise.all([
    api.request(`/v1/projects/${projectId}/documents`), api.request(`/v1/projects/${projectId}/jobs`)
  ]);
  if (projectId !== state.projectId || serial !== state.refreshSerial) return;
  const documentsChanged = JSON.stringify(state.documents) !== JSON.stringify(documents.documents);
  const jobsChanged = JSON.stringify(state.jobs) !== JSON.stringify(jobs.jobs);
  state.documents = documents.documents;
  state.jobs = jobs.jobs;
  const selected = selectedProject();
  if (selected) selected.document_count = state.documents.length;
  if (documentsChanged) { renderProjects(); renderDocuments(); }
  if (jobsChanged) { renderJobs(); renderSectionBatchStatus(); }
  if (state.selectedJob) await viewJob(state.selectedJob, true);
  const completed = state.jobs.filter((job) => {
    const previous = previousJobs.get(job.id);
    return previous && previous.status !== job.status && ["succeeded", "failed", "cancelled"].includes(job.status);
  });
  if (includePipeline || completed.length) await loadPipeline(true);
}

function renderDocuments() {
  const container = $("documents");
  container.replaceChildren();
  $("documentCount").textContent = state.documents.length;
  for (const [id, placeholder] of [["targetDocument", "新建文档"], ["parentDocument", "无关联"]]) {
    const select = $(id), previous = select.value;
    select.replaceChildren(new Option(placeholder, ""));
    for (const document of state.documents) select.add(new Option(document.title, document.id));
    select.value = previous;
    if (select.selectedIndex < 0) select.value = "";
  }
  for (const document of state.documents) {
    const card = element("article", "", "document");
    const heading = element("div", "", "document-title");
    heading.append(element("strong", document.title), element("span", { tender: "招标", clarification: "澄清", attachment: "附件" }[document.kind] || document.kind, "badge"));
    card.append(heading);
    if (document.parent_document_id) card.append(element("p", `关联文档：${state.documents.find((item) => item.id === document.parent_document_id)?.title || document.parent_document_id}`, "muted"));
    for (const version of document.versions) {
      const row = element("div", "", "version");
      const info = element("div", `v${version.version} · ${version.file_name}`, "version-info");
      info.append(element("small", `${(version.size_bytes / 1024).toFixed(1)} KB · ${formatTime(version.created_at)} · SHA-256 ${version.sha256.slice(0, 12)}…`));
      const actions = element("div", "", "actions");
      const link = element("a", "下载原件");
      link.href = `${api.base}/v1/document-versions/${version.id}/download`;
      const parsedJob = latestSucceededJobForVersion(version.id);
      actions.append(
        link,
        action("解析此版", () => startParse(version.id), !canEdit()),
        action("要求清单", () => openRequirements(version.id, parsedJob?.id), !parsedJob),
      );
      row.append(info, actions); card.append(row);
    }
    container.append(card);
  }
  if (!state.documents.length) container.append(element("p", "还没有原件。上传后会保留文件与不可覆盖的版本记录。", "empty-list"));
}

function renderJobs() {
  const container = $("jobs");
  container.replaceChildren();
  const active = state.jobs.filter((item) => !["succeeded", "failed", "cancelled"].includes(item.status));
  $("queueState").textContent = active.length ? `${active.length} 项处理中` : "暂无进行中任务";
  for (const job of state.jobs) {
    const row = element("article", "", "job");
    const main = element("div");
    const heading = element("div", "", "job-heading");
    heading.append(
      element("span", labels[job.status] || job.status, `state state-${job.status}`),
      element("span", jobKindLabels[job.kind] || job.kind || "文档解析", "badge"),
      element("span", job.id, "job-id"),
    );
    main.append(heading, element("p", `${stages[job.stage] || job.stage} · 已尝试 ${job.attempts} 次 · ${formatTime(job.created_at)}`, "muted"));
    const sectionResult = job.kind === "section_generation" ? state.sectionJobResults[job.id] : null;
    if (sectionResult && !sectionResult.loading && !sectionResult.error && sectionResult.summary) {
      const summary = sectionResult.summary;
      let summaryText = `成功 ${summary.generated} 章，跳过 ${summary.skipped} 章，失败 ${summary.failed} 章`;
      const skipDetail = sectionSkipReasonSummary(sectionResult);
      if (skipDetail) summaryText += `；跳过原因：${skipDetail}`;
      if (sectionResult.failed && sectionResult.failed.length) {
        summaryText += `（${sectionResult.failed.slice(0, 3).map((item) => `${item.title || item.section_id}：${item.error || "生成失败"}`).join("；")}）`;
      }
      main.append(element("p", summaryText, summary.failed ? "job-error" : "muted"));
    } else if (job.kind === "section_generation" && job.status === "succeeded" && !sectionResult) {
      ensureSectionJobResult(job.id).catch(() => {});
    }
    const progress = element("progress"); progress.max = 100; progress.value = job.progress; progress.setAttribute("aria-label", `${jobKindLabels[job.kind] || "任务"}进度`); main.append(progress);
    if (job.error_message) main.append(element("p", job.error_message, "job-error"));
    const actions = element("div", "", "actions");
    actions.append(action(job.status === "succeeded" && job.kind === "parse" ? "查看结果" : "查看事件", () => viewJob(job.id)));
    if (["failed", "cancelled"].includes(job.status)) actions.append(action("重试", async () => { await api.request(`/v1/jobs/${job.id}/retry`, { method: "POST" }); await refreshProject(); }, !canEdit()));
    if (["queued", "running", "retry_wait"].includes(job.status)) actions.append(action("取消", async () => { await api.request(`/v1/jobs/${job.id}/cancel`, { method: "POST" }); await refreshProject(); }, !canEdit()));
    row.append(main, actions); container.append(row);
  }
  if (!state.jobs.length) container.append(element("p", "保存原件后点击“解析此版”。任务进度与结果会保存在服务端。", "empty-list"));
}

async function startParse(versionId) {
  const options = { parse_method: $("parseMethod").value, model_version: $("parseMethod").value === "mineru_pipeline" ? "pipeline" : "vlm" };
  const result = await api.request(`/v1/document-versions/${versionId}/parse-jobs`, {
    method: "POST", headers: { "Idempotency-Key": requestKey() }, body: options
  });
  state.selectedJob = result.job.id;
  notify("解析任务已创建。可以离开或刷新页面，任务将在后台继续。");
  await refreshProject();
}

function closeJobStream() {
  if (jobStream) jobStream.close();
  jobStream = null;
  jobStreamId = "";
}

function renderEventHistory(events, append = false) {
  const nodes = events.map((event) => element("li", `${formatTime(event.created_at)} · ${labels[event.payload.status] || event.event_type}${event.payload.stage ? " · " + (stages[event.payload.stage] || event.payload.stage) : ""}${event.payload.message ? " · " + event.payload.message : ""}`));
  if (append) $("events").append(...nodes);
  else $("events").replaceChildren(...nodes);
}

function watchJob(id) {
  const job = state.jobs.find((item) => item.id === id);
  if (!job || !["queued", "running", "retry_wait", "cancelling"].includes(job.status) || jobStreamId === id) return;
  closeJobStream();
  jobStreamId = id;
  jobStream = new EventSource(`${api.base}/v1/jobs/${id}/stream?after=${state.eventCursor}`);
  jobStream.addEventListener("job", (message) => {
    if (state.selectedJob !== id) return;
    const event = JSON.parse(message.data);
    if (event.sequence <= state.eventCursor) return;
    state.eventCursor = event.sequence;
    renderEventHistory([event], true);
    const current = state.jobs.find((item) => item.id === id);
    if (current && event.payload.status) {
      current.status = event.payload.status;
      current.progress = event.payload.progress ?? current.progress;
      current.stage = event.payload.stage || current.stage;
      renderJobs();
      renderSectionBatchStatus();
    }
    if (["succeeded", "failed", "cancelled"].includes(event.payload.status)) {
      closeJobStream();
      refreshProject({ includePipeline: true }).catch(handleError);
    }
  });
  jobStream.addEventListener("access_expired", () => {
    closeJobStream();
    notify("登录或项目访问已失效，请重新登录", true);
  });
  jobStream.onerror = () => closeJobStream();
}

async function viewJob(id, quiet = false) {
  const projectId = state.projectId;
  const changed = state.selectedJob !== id;
  state.selectedJob = id;
  if (changed) state.eventCursor = 0;
  const [job, history] = await Promise.all([api.request(`/v1/jobs/${id}`), api.request(`/v1/jobs/${id}/events`)]);
  if (projectId !== state.projectId || state.selectedJob !== id) return;
  state.eventCursor = Math.max(state.eventCursor, ...history.events.map((event) => event.sequence), 0);
  renderEventHistory(history.events);
  const localJob = state.jobs.find((item) => item.id === id);
  if (localJob) Object.assign(localJob, job);
  else state.jobs.unshift(job);
  watchJob(id);

  if (job.kind !== "parse") {
    if (!quiet) showView("source");
    if (job.status === "succeeded" && job.kind === "requirement_refine") {
      await loadRequirements(job.document_version_id, true);
    }
    if (job.kind === "section_generation" && job.status === "succeeded") {
      await ensureSectionJobResult(job.id);
      renderSectionBatchStatus();
    }
    return;
  }
  if (job.status === "succeeded") {
    if (state.result?.jobId !== id) {
      const result = await api.request(`/v1/jobs/${id}/result`);
      if (projectId !== state.projectId || state.selectedJob !== id) return;
      state.result = { ...result, jobId: id };
      renderResult();
      await loadRequirements(result.document_version_id, true);
    }
    applyView();
    if (!quiet) showView("result");
  } else if (state.result?.jobId === id) {
    state.result = null;
    applyView();
  } else if (!quiet) {
    showView("source");
  }
}

function latestSucceededJobForVersion(versionId) {
  return state.jobs.find((job) => job.kind === "parse" && job.document_version_id === versionId && job.status === "succeeded");
}

async function openRequirements(versionId, jobId) {
  if (jobId) await viewJob(jobId, true);
  else if (state.result?.document_version_id !== versionId) {
    notify("请先完成该版本的解析，再打开要求清单", true);
    return;
  }
  await loadRequirements(versionId);
  showView("requirements");
}

async function loadRequirements(versionId, quiet = false) {
  if (!versionId) return;
  const projectId = state.projectId;
  const serial = ++state.requirementsSerial;
  state.requirementsVersionId = versionId;
  const data = await api.request(`/v1/document-versions/${versionId}/requirements`);
  if (projectId !== state.projectId || serial !== state.requirementsSerial || state.requirementsVersionId !== versionId) return;
  state.requirements = data.items || [];
  renderRequirements();
  applyView();
  if (!quiet && !state.requirements.length) {
    notify("尚无要求草稿。有编辑权限时可点「抽取／刷新」。");
  }
}

function filteredRequirements() {
  if (state.requirementCategory === "all") return state.requirements;
  return state.requirements.filter((item) => item.category === state.requirementCategory);
}

function renderRequirements() {
  const panel = $("requirementsPanel");
  if (!state.requirementsVersionId) {
    panel.hidden = true;
    return;
  }
  panel.hidden = false;
  $("extractRequirements").disabled = !canEdit();
  const counts = {};
  for (const item of state.requirements) counts[item.category] = (counts[item.category] || 0) + 1;
  const extractor = state.requirements[0]?.extractor_version || "";
  $("requirementsInfo").textContent = `${state.requirementsVersionId} · ${extractor || "未抽取"} · 共 ${state.requirements.length} 条 · 当前分类 ${filteredRequirements().length} 条`;
  const filters = $("requirementFilters");
  filters.replaceChildren();
  const tabs = [["overview", "概览"], ["qualification", "资格"], ["rejection", "废标"], ["commercial", "商务"], ["technical", "技术"], ["scoring", "评分"], ["all", "全部"]];
  for (const [key, label] of tabs) {
    const count = key === "all" ? state.requirements.length : (counts[key] || 0);
    const button = action(`${label} ${count}`, () => {
      state.requirementCategory = key;
      renderRequirements();
    });
    button.className = state.requirementCategory === key ? "active" : "";
    button.setAttribute("aria-pressed", state.requirementCategory === key ? "true" : "false");
    filters.append(button);
  }
  const container = $("requirements");
  container.replaceChildren();
  const rows = filteredRequirements();
  if (!rows.length) {
    container.append(element("p", canEdit() ? "此分类暂无条目。可切换分类，或点击「抽取／刷新」。" : "此分类暂无条目。", "empty-list"));
    return;
  }
  for (const item of rows) container.append(renderRequirementCard(item));
}

function renderRequirementCard(item) {
  const card = element("article", "", "requirement");
  const top = element("div", "", "requirement-top");
  const title = element("div", "", "requirement-title");
  title.textContent = item.field_key ? `${item.title}（${item.field_key}）` : item.title;
  const meta = element("div", "", "requirement-meta");
  meta.append(
    element("span", categoryLabels[item.category] || item.category, "badge"),
    element("span", reviewLabels[item.review_status] || item.review_status, `state state-${item.review_status}`),
    element("span", `置信 ${(Number(item.confidence || 0) * 100).toFixed(0)}%`, "badge"),
  );
  top.append(title, meta);
  card.append(top);
  const valueText = item.normalized_value || item.raw_text || "";
  card.append(element("div", valueText.slice(0, 600) + (valueText.length > 600 ? "…" : ""), "requirement-value"));
  if (item.review_status === "rejected" && item.review_note) {
    card.append(element("div", `驳回理由：${item.review_note}`, "notice-inline"));
  }
  if (item.pending_rejection) {
    const pending = item.pending_rejection;
    const box = element("div", `驳回待审批：${pending.reason}（申请人 ${pending.requested_by}）`, "notice-inline");
    if (canEdit()) {
      const pendingActions = element("div", "", "actions");
      pendingActions.append(
        action("批准驳回申请", () => decideRequirementRejection(pending.id, "approved")),
        action("拒绝驳回申请", () => decideRequirementRejection(pending.id, "rejected")),
      );
      box.append(pendingActions);
    }
    card.append(box);
  }

  const details = document.createElement("details");
  details.className = "requirement-details";
  details.append(element("summary", "查看证据与修正"));
  for (const ref of item.source_refs || []) {
    const evidence = element("div", "", "requirement-evidence");
    const path = (ref.section_path || []).filter(Boolean).join(" / ");
    evidence.textContent = `证据${ref.page ? ` · 第 ${ref.page} 页` : ""}${path ? ` · ${path}` : ""}\n${ref.quote || ""}`;
    details.append(evidence);
  }
  const editor = document.createElement("textarea");
  editor.className = "requirement-edit";
  editor.value = item.normalized_value || item.raw_text || "";
  editor.rows = 2;
  editor.disabled = !canEdit() || item.review_status === "confirmed";
  editor.setAttribute("aria-label", `修正 ${item.title}`);
  details.append(editor);
  const actions = element("div", "", "actions");
  if ((item.source_refs || []).length) actions.append(action("跳到原文", () => jumpToEvidence(item)));
  if (canEdit()) {
    if (item.review_status !== "confirmed") {
      actions.append(action("确认", async () => reviewRequirement(item.id, "confirmed", editor.value.trim())));
    }
    if (item.review_status !== "rejected") {
      actions.append(action("驳回", async () => {
        if (item.requires_rejection_approval) {
          await requestRequirementRejection(item);
        } else {
          await reviewRequirement(item.id, "rejected", editor.value.trim());
        }
      }));
    }
    if (item.review_status !== "draft") {
      actions.append(action("恢复草稿", async () => reviewRequirement(item.id, "draft", editor.value.trim())));
    }
  }
  details.append(actions);
  card.append(details);
  return card;
}

async function reviewRequirement(itemId, reviewStatus, normalizedValue) {
  let reviewNote = null;
  if (reviewStatus === "rejected") {
    const input = window.prompt("请填写驳回理由（必填，将记入审计记录）：");
    if (input === null) return;
    reviewNote = input.trim();
    if (!reviewNote) {
      notify("驳回理由不能为空，已取消操作", true);
      return;
    }
  }
  await api.request(`/v1/requirements/${itemId}/review`, {
    method: "POST",
    body: { review_status: reviewStatus, normalized_value: normalizedValue, review_note: reviewNote },
  });
  notify(reviewStatus === "confirmed" ? "已确认该要求" : reviewStatus === "rejected" ? "已驳回该要求" : "已恢复为草稿");
  await loadRequirements(state.requirementsVersionId, true);
}

async function requestRequirementRejection(item) {
  const input = window.prompt("该要求属于资格/强制/证明义务条款，请填写驳回申请的书面理由：");
  if (input === null) return;
  const reason = input.trim();
  if (!reason) {
    notify("驳回理由不能为空，已取消申请", true);
    return;
  }
  await api.request(`/v1/requirements/${item.id}/rejection-requests`, {
    method: "POST",
    body: { reason },
  });
  notify("已提交驳回审批申请，须由另一名项目 owner 或管理员独立审批");
  await loadRequirements(state.requirementsVersionId, true);
}

async function decideRequirementRejection(requestId, decision) {
  const label = decision === "approved" ? "批准驳回申请的备注（可选）：" : "拒绝驳回申请的理由（可选）：";
  const input = window.prompt(label);
  if (input === null) return;
  await api.request(`/v1/requirement-rejection-requests/${requestId}/decide`, {
    method: "POST",
    body: { decision, note: input.trim() },
  });
  notify(decision === "approved" ? "已独立批准驳回该要求，原审批同步失效" : "已拒绝该驳回申请，要求保持有效");
  await loadRequirements(state.requirementsVersionId, true);
}

function jumpToEvidence(item) {
  const ref = (item.source_refs || [])[0];
  if (!ref) {
    notify("该条目没有可定位证据", true);
    return;
  }
  if (!state.result || state.result.document_version_id !== state.requirementsVersionId) {
    notify("请先在「原件与任务」中打开该版本的解析结果，再跳转原文", true);
    return;
  }
  showView("result");
  const sections = [...$("sections").querySelectorAll("details")];
  let target = null;
  if (ref.section_index) {
    target = sections.find((node) => node.dataset.sectionIndex === String(ref.section_index))
      || sections[ref.section_index - 1]
      || null;
  }
  if (!target && ref.section_path?.length) {
    const title = String(ref.section_path[ref.section_path.length - 1] || "");
    target = sections.find((node) => (node.querySelector("summary")?.textContent || "").includes(title)) || null;
  }
  if (!target && ref.quote) {
    const needle = String(ref.quote).slice(0, 24);
    target = sections.find((node) => (node.textContent || "").includes(needle)) || null;
  }
  if (!target) {
    notify(`未定位到原文${ref.page ? `（约第 ${ref.page} 页）` : ""}`, true);
    return;
  }
  for (const node of sections) node.classList.remove("evidence-flash");
  target.open = true;
  target.classList.add("evidence-flash");
  target.scrollIntoView({ behavior: "smooth", block: "center" });
}

function renderResult() {
  const result = state.result;
  $("resultPanel").hidden = false;
  $("resultInfo").textContent = `${result.parse_method} · ${result.sections.length} 个章节 · ${result.document_version_id}`;
  $("resultWarnings").hidden = !result.warnings.length;
  $("resultWarnings").textContent = result.warnings.join("\n");
  $("reviewResult").hidden = !state.user?.is_admin;
  $("sections").replaceChildren(...result.sections.map((section, index) => {
    const details = element("details"); details.open = index === 0;
    details.dataset.sectionIndex = String(section.index || index + 1);
    details.append(element("summary", section.title || `章节 ${index + 1}`), element("pre", section.markdown || section.content));
    return details;
  }));
  $("structuredResult").textContent = JSON.stringify(result, null, 2);
}

$("loginForm").addEventListener("submit", async (event) => {
  event.preventDefault();
  try { await api.request("/auth/login", { method: "POST", body: { username: $("username").value, password: $("password").value } }); $("password").value = ""; await loadIdentity(); }
  catch (error) { handleError(error); }
});
$("logout").addEventListener("click", async () => { try { await api.request("/auth/logout", { method: "POST" }); location.reload(); } catch (error) { handleError(error); } });
$("projectForm").addEventListener("submit", async (event) => {
  event.preventDefault();
  try {
    const created = await api.request("/v1/projects", { method: "POST", body: { title: $("projectTitle").value.trim() } });
    state.projectId = "";
    localStorage.setItem("bid.workspace.project", created.id);
    $("projectTitle").value = "";
    await loadProjects();
    showView("source");
  }
  catch (error) { handleError(error); }
});
$("extractRequirements").addEventListener("click", async () => {
  const versionId = state.requirementsVersionId || state.result?.document_version_id;
  if (!versionId) return notify("请先打开已解析版本的结果", true);
  $("extractRequirements").disabled = true;
  try {
    const body = {
      use_llm: Boolean($("useLlmRefine").checked),
    };
    if (state.result?.jobId && state.result.document_version_id === versionId) body.job_id = state.result.jobId;
    if (body.use_llm) body.background = true;
    const data = await api.request(`/v1/document-versions/${versionId}/requirements/extract`, {
      method: "POST", body,
    });
    if (["queued", "running", "retry_wait"].includes(data.status)) {
      state.selectedJob = data.id;
      notify("精抽任务已进入后台队列，可在任务中心查看进度，完成后要求清单会刷新。");
      showView("source");
      await refreshProject();
      return;
    }
    state.requirementsVersionId = versionId;
    state.requirements = data.items || [];
    renderRequirements();
    const mode = data.use_llm ? "规则+LLM" : "规则";
    notify(`已抽取 ${state.requirements.length} 条（${mode} · ${data.extractor_version || "rule"}）`);
    showView("requirements");
  } catch (error) { handleError(error); }
  finally { $("extractRequirements").disabled = !canEdit(); }
});
$("reloadRequirements").addEventListener("click", () => {
  const versionId = state.requirementsVersionId || state.result?.document_version_id;
  if (!versionId) return notify("请先打开已解析版本", true);
  loadRequirements(versionId).catch(handleError);
});
$("memberForm").addEventListener("submit", async (event) => {
  event.preventDefault();
  try { await api.request(`/v1/projects/${state.projectId}/members`, { method: "POST", body: { username: $("memberName").value.trim(), role: $("memberRole").value } }); notify("项目成员权限已保存"); }
  catch (error) { handleError(error); }
});
$("uploadForm").addEventListener("submit", async (event) => {
  event.preventDefault();
  const file = $("documentFile").files[0];
  if (!file || !state.projectId) return;
  const projectId = state.projectId;
  const data = new FormData(); data.append("file", file); data.append("kind", $("documentKind").value);
  if ($("targetDocument").value) data.append("document_id", $("targetDocument").value);
  if ($("parentDocument").value) data.append("parent_document_id", $("parentDocument").value);
  $("uploadButton").disabled = true;
  try {
    const result = await api.request(`/v1/projects/${projectId}/documents`, { method: "POST", body: data });
    if (projectId !== state.projectId) { notify("原件已保存到原项目"); return; }
    notify(result.created ? `原件已保存为 v${result.version.version}` : "相同内容已存在，已复用原版本");
    $("documentFile").value = "";
    if ($("parseAfterUpload").checked) await startParse(result.version.id); else await refreshProject();
  } catch (error) { handleError(error); }
  finally { $("uploadButton").disabled = !canEdit(); }
});
$("parseAfterUpload").addEventListener("change", () => { $("uploadButton").textContent = $("parseAfterUpload").checked ? "保存原件并解析" : "保存原件"; });
$("refresh").addEventListener("click", () => refreshProject().catch(handleError));
$("exportMarkdown").addEventListener("click", () => {
  if (!state.result) return;
  const url = URL.createObjectURL(new Blob([state.result.markdown], { type: "text/markdown;charset=utf-8" }));
  const link = document.createElement("a"); link.href = url; link.download = `${state.result.document_version_id}.md`; link.click(); setTimeout(() => URL.revokeObjectURL(url), 1000);
});
$("reviewResult").addEventListener("click", () => {
  if (!state.result) return;
  // Carry durable identity so legacy analysis updates the same workspace project.
  const query = new URLSearchParams({
    parseJob: state.result.jobId,
    projectId: state.projectId,
    documentVersionId: state.result.document_version_id,
  });
  location.href = `./index.html?${query.toString()}`;
});

async function loadPipeline(quiet = false) {
  if (!state.projectId) return;
  const projectId = state.projectId;
  const serial = ++state.pipelineSerial;
  const [stages, bids, findings, runs, projectAssets, exports] = await Promise.all([
    api.request(`/v1/projects/${projectId}/stages`),
    api.request(`/v1/projects/${projectId}/bid-versions`),
    api.request(`/v1/projects/${projectId}/review-findings`),
    api.request(`/v1/projects/${projectId}/review-runs`),
    api.request(`/v1/projects/${projectId}/assets`),
    api.request(`/v1/projects/${projectId}/exports`),
  ]);
  if (projectId !== state.projectId || serial !== state.pipelineSerial) return;
  state.stages = stages.stages || [];
  state.reviewReadiness = stages.review_readiness || findings.readiness || null;
  state.bidVersions = bids.bid_versions || [];
  let nextBidId = state.selectedBidId;
  if (!nextBidId && state.bidVersions.length) nextBidId = state.bidVersions[0].id;
  if (nextBidId && !state.bidVersions.some((item) => item.id === nextBidId)) {
    nextBidId = state.bidVersions[0]?.id || "";
  }
  if (nextBidId !== state.selectedBidId) setSelectedBidVersion(nextBidId);
  state.findings = findings.findings || [];
  state.reviewRuns = runs.runs || [];
  state.projectAssets = projectAssets.assets || [];
  state.expiredAssets = projectAssets.expired || [];
  state.exports = exports.exports || [];
  await loadAssetFields(projectId, serial);
  if (projectId !== state.projectId || serial !== state.pipelineSerial) return;
  renderAssets();
  renderStages();
  renderBids();
  await Promise.all([
    loadSelectedBidSections(quiet, projectId, state.selectedBidId),
    loadMatrix(true, projectId, state.selectedBidId),
  ]);
  renderFindings();
  renderExports();
  if (!state.templatesLoaded || !quiet) await loadExportTemplates();
  if (state.activeView === "analysis") await loadAnalysis(true);
  applyView();
  if (!quiet) notify("已刷新资产、阶段、目录、章节、矩阵、审查与导出");
}

async function loadAssetFields(projectId = state.projectId, serial = state.pipelineSerial) {
  const targets = state.projectAssets
    .filter((item) => item.latest_version?.parse_status === "parsed")
    .map((item) => item.latest_version.id);
  const missing = targets.filter((versionId) => !(versionId in state.assetFields));
  if (!missing.length) return;
  await Promise.all(missing.map(async (versionId) => {
    try {
      const data = await api.request(`/v1/enterprise-asset-versions/${versionId}/fields`);
      state.assetFields[versionId] = data.fields || [];
    } catch (error) {
      state.assetFields[versionId] = [];
    }
  }));
  if (projectId !== state.projectId || serial !== state.pipelineSerial) return;
}

function renderAssets() {
  const list = $("assetList");
  const expiredBox = $("assetExpired");
  if (!list || !expiredBox) return;
  list.replaceChildren();
  expiredBox.replaceChildren();
  $("createAsset").disabled = !canEdit();
  const usable = state.projectAssets.filter((item) => item.usable).length;
  $("assetsInfo").textContent = `本项目关联 ${state.projectAssets.length} 项 · 可用 ${usable} · 过期 ${state.expiredAssets.length}（过期不可用于生成）`;
  if (state.expiredAssets.length) {
    expiredBox.append(element("h3", "过期／不可用关联资产"));
    for (const item of state.expiredAssets.slice(0, 10)) {
      const card = element("article", "", "asset-item expired");
      card.append(element("div", `${item.title} · 到期 ${item.expires_on || "-"}`));
      expiredBox.append(card);
    }
  }
  for (const item of state.projectAssets) {
    const card = element("article", "", `asset-item${item.usable ? "" : " expired"}`);
    card.append(element("div", item.title || "资产", "matrix-title"));
    const meta = element("div", "", "matrix-meta");
    meta.append(element("span", assetCategoryLabels[item.category] || item.category, "badge"));
    meta.append(element("span", assetStatusLabels[item.status] || item.status, `state state-${item.usable ? "confirmed" : "rejected"}`));
    meta.append(element("span", item.usable ? "可用于生成" : "不可用于生成", "muted"));
    if (item.expires_on) meta.append(element("span", `到期 ${item.expires_on}`, "muted"));
    card.append(meta);
    const latestVersion = item.latest_version;
    if (latestVersion) {
      const link = element("a", `附件 v${latestVersion.version} · ${latestVersion.file_name}`);
      link.href = `${api.base}/v1/enterprise-asset-versions/${latestVersion.id}/download`;
      card.append(link);
      const parseStatus = latestVersion.parse_status || "not_parsed";
      const parseMeta = element("div", "", "matrix-meta");
      parseMeta.append(element("span", `附件解析：${assetParseStatusLabels[parseStatus] || parseStatus}`, "badge"));
      if (latestVersion.parser_version) parseMeta.append(element("span", `解析器 ${latestVersion.parser_version}`, "muted"));
      if (latestVersion.parse_method) parseMeta.append(element("span", `方式 ${latestVersion.parse_method}`, "muted"));
      if (parseStatus === "parsed") {
        parseMeta.append(element("span", `字段 ${latestVersion.field_confirmed_count || 0}/${latestVersion.field_count || 0} 已确认`, "muted"));
        parseMeta.append(element("span", `证据块 ${latestVersion.chunk_count || 0}`, "muted"));
      }
      card.append(parseMeta);
      if (latestVersion.parse_error) card.append(element("p", `解析失败：${latestVersion.parse_error}`, "job-error"));
      const activeParse = ["queued", "running", "retry_wait", "cancelling"].includes(parseStatus);
      if (canEdit()) {
        const parseButton = action(
          activeParse ? "解析中…" : (parseStatus === "parsed" ? "重新解析附件" : "解析附件"),
          async () => {
            await api.request(`/v1/projects/${state.projectId}/assets/${item.id}/parse-jobs`, {
              method: "POST",
              headers: { "Idempotency-Key": requestKey() },
              body: { version_id: latestVersion.id, parse_method: "auto" },
            });
            delete state.assetFields[latestVersion.id];
            notify(`已提交附件解析：${item.title}，可在任务中心查看进度`);
            await refreshProject({ includePipeline: true });
          },
          activeParse,
        );
        parseButton.className = "asset-parse-button";
        card.append(parseButton);
      }
      if (parseStatus === "parsed") {
        const fields = state.assetFields[latestVersion.id];
        if (Array.isArray(fields) && fields.length) {
          const box = element("div", "", "asset-fields");
          box.append(element("div", "结构化字段（确认后写入资产信息并可作为成章证据）", "muted"));
          for (const field of fields) {
            const row = element("div", "", "asset-field");
            row.append(element("span", field.label || field.field_key, "badge"));
            const valueInput = document.createElement("input");
            valueInput.value = field.value || "";
            valueInput.maxLength = 500;
            valueInput.disabled = !canEdit() || field.status === "confirmed";
            valueInput.setAttribute("aria-label", `${field.label || field.field_key}值`);
            row.append(valueInput);
            const statusClass = field.status === "confirmed" ? "confirmed" : field.status === "rejected" ? "rejected" : "pending";
            row.append(element("span", assetFieldStatusLabels[field.status] || field.status, `state state-${statusClass} field-status`));
            const refs = field.source_refs || [];
            if (refs.length) {
              const page = refs[0].page ? `p.${refs[0].page} · ` : "";
              row.append(element("span", `${page}“${(refs[0].quote || "").slice(0, 80)}”`, "muted field-source"));
            }
            if (canEdit() && field.status !== "confirmed") {
              row.append(action("确认", async () => {
                const value = valueInput.value.trim();
                if (!value) return notify("确认字段需要填写非空值", true);
                await api.request(`/v1/enterprise-asset-fields/${field.id}`, {
                  method: "PATCH", body: { value, status: "confirmed" },
                });
                delete state.assetFields[latestVersion.id];
                notify(`已确认字段：${field.label}`);
                await loadPipeline(true);
              }));
            }
            if (canEdit() && field.status !== "rejected") {
              row.append(action("忽略", async () => {
                await api.request(`/v1/enterprise-asset-fields/${field.id}`, {
                  method: "PATCH", body: { status: "rejected" },
                });
                delete state.assetFields[latestVersion.id];
                notify(`已忽略字段：${field.label}`);
                await loadPipeline(true);
              }));
            }
            box.append(row);
          }
          card.append(box);
        } else if (Array.isArray(fields)) {
          card.append(element("div", "未识别到结构化字段，可在资产信息中手工补充。", "muted"));
        }
      }
    } else {
      card.append(element("div", "尚无附件版本", "muted"));
    }
    if (canEdit()) {
      const actions = element("div", "", "actions");
      if (item.status === "draft" || item.status === "pending_review") {
        actions.append(action("标为有效", async () => {
          await api.request(`/v1/enterprise-assets/${item.id}`, {
            method: "PATCH", body: { status: "active" },
          });
          await loadPipeline(true);
        }));
      }
      actions.append(action("取消关联", async () => {
        await api.request(`/v1/projects/${state.projectId}/assets/${item.id}`, { method: "DELETE" });
        notify("已取消关联");
        await loadPipeline(true);
      }));
      card.append(actions);
    }
    list.append(card);
  }
  if (!state.projectAssets.length) list.append(element("p", "尚未关联企业资产。可在上方创建并关联。", "empty-list"));
}

async function loadMatrix(quiet = true, projectId = state.projectId, bidId = state.selectedBidId) {
  if (!bidId) {
    clearMatrixView();
    renderMatrix();
    return;
  }
  const { key, token } = nextMatrixLoadToken(projectId, bidId);
  try {
    const data = await api.request(`/v1/bid-versions/${bidId}/response-matrix`);
    if (projectId !== state.projectId || bidId !== state.selectedBidId) return;
    if (matrixLoadTokens.get(key) !== token) return;
    state.matrixRows = data.rows || [];
    state.matrixSummary = data.summary || null;
    state.matrixMissing = data.missing_materials || [];
    state.matrixError = "";
    state.matrixBidId = bidId;
    matrixDrafts.prune(projectId, bidId, state.matrixRows.map((row) => row.id));
    const hasConflicts = matrixDrafts.reconcile(projectId, bidId, state.matrixRows);
    renderMatrix();
    if (hasConflicts) {
      notify("检测到同一字段在本地和其他标签页同时修改，请先选择保留本地或采用服务器内容", true);
    }
    return;
  } catch (error) {
    if (projectId !== state.projectId || bidId !== state.selectedBidId) return;
    if (matrixLoadTokens.get(key) !== token) return;
    if (!quiet) throw error;
    state.matrixError = state.matrixRows.length
      ? "矩阵刷新失败，当前显示上次成功加载的结果。"
      : "矩阵加载失败，请点击「刷新矩阵」重试。";
  }
  renderMatrix();
}

async function loadSelectedBidSections(quiet = true, projectId = state.projectId, bidId = state.selectedBidId) {
  if (!bidId) {
    state.selectedSections = [];
    state.selectedSectionId = "";
    renderSectionEditor();
    return;
  }
  const detail = await api.request(`/v1/bid-versions/${bidId}`);
  if (projectId !== state.projectId || bidId !== state.selectedBidId) return;
  state.selectedSections = detail.sections || [];
  $("outlinePreview").textContent = detail.outline_markdown || "";
  const stats = detail.content_stats || {};
  $("outlineInfo").textContent = `${detail.id} · 覆盖 ${((detail.score_coverage?.coverage_rate || 0) * 100).toFixed(0)}% · 正文 ${stats.filled || 0}/${stats.total || 0}`;
  if (state.selectedSectionId && !state.selectedSections.some((item) => item.id === state.selectedSectionId)) {
    state.selectedSectionId = "";
  }
  renderSectionEditor();
  if (
    state.sectionHistoryFor &&
    state.sectionHistoryFor === state.selectedSectionId &&
    $("sectionHistoryPanel") &&
    !$("sectionHistoryPanel").hidden
  ) {
    await loadSectionVersions(true).catch(() => {});
  }
}

function renderStages() {
  const container = $("stageList");
  if (!container) return;
  container.replaceChildren();
  for (const stage of state.stages) {
    const row = element("div", "", "stage-item");
    const meta = element("div", "", "stage-meta");
    meta.append(
      element("strong", stage.label || stage.stage),
      element("div", `${stage.stage} · ${stage.notes || "无备注"}`, "muted"),
    );
    const actions = element("div", "", "actions");
    actions.append(element("span", stage.status, `state state-${stage.status}`));
    if (canEdit()) {
      if (!stage.passed) {
        actions.append(action("通过", async () => {
          const body = { status: "passed", notes: "工作台确认" };
          if (stage.stage === "check" && state.reviewReadiness?.open_high_risk) {
            const ok = window.confirm(`仍有 ${state.reviewReadiness.open_high_risk} 条高风险未处理。强制通过并记备注？`);
            if (!ok) return;
            body.force_skip_high_risk = true;
            body.notes = $("reviewDecisionNotes")?.value.trim() || "工作台强制通过检查闸门";
          }
          await api.request(`/v1/projects/${state.projectId}/stages/${stage.stage}`, {
            method: "POST", body,
          });
          await loadPipeline(true);
        }));
      } else {
        actions.append(action("重置", async () => {
          await api.request(`/v1/projects/${state.projectId}/stages/${stage.stage}`, { method: "DELETE" });
          await loadPipeline(true);
        }));
      }
    }
    row.append(meta, actions);
    container.append(row);
  }
  if (!state.stages.length) container.append(element("p", "选择项目后显示阶段闸门。", "empty-list"));
}

function renderBids() {
  const container = $("bidVersions");
  if (!container) return;
  container.replaceChildren();
  $("buildOutline").disabled = !canEdit();
  for (const item of state.bidVersions) {
    const row = element("article", "", "bid-item");
    const rate = item.score_coverage?.coverage_rate;
    const filled = item.content_stats?.filled;
    const total = item.content_stats?.total;
    const fillLabel = total == null ? "" : ` · 正文 ${filled || 0}/${total}`;
    row.append(element("div", `${item.title} · ${item.id}${rate == null ? "" : ` · 覆盖 ${(Number(rate) * 100).toFixed(0)}%`}${fillLabel}`));
    const actions = element("div", "", "actions");
    actions.append(action(item.id === state.selectedBidId ? "当前版本" : "选用", async () => {
      await selectBidVersion(item.id);
    }));
    row.append(actions);
    container.append(row);
  }
  if (!state.bidVersions.length) {
    $("outlinePreview").textContent = "";
    state.selectedSections = [];
    state.selectedSectionId = "";
    renderSectionEditor();
    container.append(element("p", "尚未保存目录版本。通过要求闸门后可生成。", "empty-list"));
  }
}

function clearMatrixView() {
  state.matrixRows = [];
  state.matrixSummary = null;
  state.matrixMissing = [];
  state.matrixError = "";
  state.matrixBidId = "";
}

function setSelectedBidVersion(bidId) {
  const next = bidId || "";
  if (next === state.selectedBidId) return false;
  state.selectedBidId = next;
  state.selectedSectionId = "";
  state.selectedSections = [];
  clearMatrixView();
  renderSectionEditor();
  renderMatrix();
  renderBids();
  return true;
}

function syncMatrixSaveButtons() {
  const rowsBox = $("matrixRows");
  if (!rowsBox) return;
  const projectId = state.projectId;
  const bidId = state.selectedBidId;
  const visit = (node) => {
    if (node.tagName === "BUTTON" && node.dataset?.responseId) {
      node.disabled = !canEdit() || matrixSaves.has(matrixSaveKey(projectId, bidId, node.dataset.responseId));
    }
    for (const child of node.children || []) visit(child);
  };
  visit(rowsBox);
}

async function selectBidVersion(bidId) {
  if (!state.projectId || !bidId) return;
  const projectId = state.projectId;
  if (bidId !== state.selectedBidId) {
    const previousBidId = state.selectedBidId;
    const keptDrafts = Boolean(previousBidId && matrixDrafts.hasForBid(projectId, previousBidId));
    const previousLabel = state.bidVersions.find((item) => item.id === previousBidId)?.title || previousBidId;
    setSelectedBidVersion(bidId);
    if (keptDrafts) notify(`已保留「${previousLabel}」的未保存矩阵草稿，切回该版本可继续编辑。`);
  }
  await loadSelectedBidSections(true, projectId, bidId);
  await loadMatrix(true, projectId, bidId);
  if (state.activeView === "analysis") await loadAnalysis(true);
  if (projectId === state.projectId && bidId === state.selectedBidId) renderBids();
}

const scoringGapLabels = {
  missing_material: "缺材料", unlinked: "未映射章节", section_empty: "章节待写",
  no_evidence: "缺企业材料", drafted: "已起草",
};
const scoringGapTones = {
  missing_material: "bad", unlinked: "warn", section_empty: "warn", no_evidence: "warn", drafted: "ok",
};
const riskStatusTones = {
  matched: "ok", responded: "ok", expired_material: "bad", missing: "bad", pending: "warn",
};
const analysisCategoryLabels = {
  qualification: "资格", rejection: "废标", scoring: "评分", commercial: "商务", technical: "技术",
};
const gapPriorityLabels = { high: "高", medium: "中", low: "低" };

function analysisTag(text, tone = "") {
  return element("span", text, `analysis-tag${tone ? ` ${tone}` : ""}`);
}

function analysisDetail(parent, label, lines) {
  const items = (lines || []).filter(Boolean);
  if (!items.length) return;
  const box = element("div", "", "analysis-detail");
  box.append(element("div", label, "muted"));
  const ul = element("ul");
  for (const line of items) ul.append(element("li", String(line)));
  box.append(ul);
  parent.append(box);
}

async function loadAnalysis(quiet = false) {
  const projectId = state.projectId;
  const bidId = state.selectedBidId;
  if (!projectId) return;
  if (!bidId) {
    state.analysis = null;
    state.analysisBidId = "";
    renderAnalysis();
    return;
  }
  const serial = ++state.analysisSerial;
  const [scoring, risk, gaps] = await Promise.all([
    api.request(`/v1/bid-versions/${bidId}/scoring-analysis`),
    api.request(`/v1/bid-versions/${bidId}/risk-checklist`),
    api.request(`/v1/bid-versions/${bidId}/material-gaps`),
  ]);
  if (projectId !== state.projectId || bidId !== state.selectedBidId || serial !== state.analysisSerial) return;
  state.analysis = { bidId, scoring, risk, gaps };
  state.analysisBidId = bidId;
  renderAnalysis();
  if (!quiet) notify("投标分析已刷新");
}

function renderAnalysis() {
  const scoringBox = $("scoringItems");
  const riskBox = $("riskItems");
  const gapBox = $("gapItems");
  const assetGapBox = $("assetGapList");
  if (!scoringBox || !riskBox || !gapBox) return;
  scoringBox.replaceChildren();
  riskBox.replaceChildren();
  gapBox.replaceChildren();
  assetGapBox?.replaceChildren();
  const analysis = state.analysis;
  if (!analysis) {
    $("analysisInfo").textContent = "请先在「闸门与目录」生成并选用一个目录版本，再查看投标分析。";
    $("scoringSummary").textContent = "";
    $("riskSummary").textContent = "";
    $("gapsSummary").textContent = "";
    return;
  }
  $("analysisInfo").textContent = `当前版本 ${analysis.bidId} · 数据来自要求清单、响应矩阵与项目关联企业资产。`;

  const scoring = analysis.scoring;
  const s = scoring.summary || {};
  const scoringSource = s.source === "parsed_table" ? "评分表结构化解析" : "要求清单";
  const groupNote = (s.group_count || 0) > 1 ? ` · 共 ${s.group_count} 张评分表` : "";
  const groupTotals = (s.groups || []).filter((group) => group.group).map((group) => `${group.group} ${group.total_score || 0} 分`).join(" / ");
  const rejectedNote = (s.rejected_items || 0) > 0 ? ` · 已驳回 ${s.rejected_items} 项` : "";
  $("scoringSummary").textContent = `${scoringSource}${groupNote} · 共 ${s.total_items || 0} 项评分 · 可识别分值 ${s.total_score || 0} 分${groupTotals ? `（${groupTotals}）` : ""}${rejectedNote} · 已映射章节 ${s.covered_sections || 0} · 已起草 ${s.drafted_sections || 0} · 待处理 ${s.open_items || 0}`;
  const scoringWarnings = s.warnings || scoring.warnings || [];
  if (scoringWarnings.length) {
    const warnRow = element("article", "", "analysis-item gap-medium");
    warnRow.append(element("div", "评分表完整性提示", "analysis-title"));
    analysisDetail(warnRow, "请核对以下提示", scoringWarnings.map((warning) => warning.message || warning));
    scoringBox.append(warnRow);
  }
  if (!scoring.items?.length) {
    scoringBox.append(element("p", "未从评分表或要求清单中解析到评分项。", "empty-list"));
  }
  for (const item of scoring.items || []) {
    const row = element("article", "", "analysis-item");
    const head = element("div", "", "analysis-item-head");
    head.append(element("div", item.title, "analysis-title"));
    const meta = element("div", "", "analysis-meta");
    if (item.human_adjusted && item.original_max_score != null) {
      meta.append(analysisTag(`人工确认 ${item.max_score} 分（原表 ${item.original_max_score} 分）`, "ok"));
    } else if (item.max_score == null) {
      meta.append(analysisTag("分值未识别"));
    } else {
      meta.append(analysisTag(`满分 ${item.max_score} 分`));
      if (item.score_source === "human_confirmed") meta.append(analysisTag("人工已确认"));
    }
    if (item.review_status === "rejected") meta.append(analysisTag("已驳回"));
    if (item.review_status === "conflict") meta.append(analysisTag("待人工核对"));
    meta.append(analysisTag(scoringGapLabels[item.gap_status] || item.gap_status, scoringGapTones[item.gap_status] || ""));
    if (item.group) meta.append(analysisTag(item.group));
    if (item.dimension) meta.append(analysisTag(item.dimension));
    if (item.section_title) meta.append(analysisTag(`章节：${item.section_title}`));
    head.append(meta);
    row.append(head);
    const tierLines = (item.tiers || []).map((tier) => `${tier.kind === "deduct" ? "扣分" : "得分"} ${tier.score} 分：${tier.condition}`);
    analysisDetail(row, "评分档次／条件", tierLines);
    analysisDetail(row, "所需证明材料", item.proof_requirements || []);
    analysisDetail(row, "已匹配企业材料", (item.asset_matches || []).map((asset) => `${asset.title}${asset.expires_on ? `（有效期至 ${asset.expires_on}）` : ""}`));
    analysisDetail(row, "过期材料", (item.expired_matches || []).map((asset) => `${asset.title}（已过期 ${asset.expires_on || ""}）`));
    analysisDetail(row, "缺口／待办", [...(item.missing_materials || []), item.todo].filter(Boolean));
    if (item.criteria_raw) analysisDetail(row, "评分原文", [item.criteria_raw]);
    scoringBox.append(row);
  }
  const unmatchedScoring = scoring.unmatched_requirement_scoring || [];
  if (unmatchedScoring.length) {
    const note = element("article", "", "analysis-item");
    note.append(element("div", "要求清单中未匹配评分表的评分项（待人工核对）", "analysis-title"));
    analysisDetail(note, "可能来自其他评分表片段、旧抽取结果或人工确认修正，请确认或驳回", unmatchedScoring.map((entry) => `${entry.title || "未命名"}${entry.normalized_value ? `（${entry.normalized_value}）` : ""} · ${reviewLabels[entry.review_status] || entry.review_status || "草稿"}${entry.review_note ? ` · ${entry.review_note}` : ""}`));
    scoringBox.append(note);
  }
  const rejectedScoring = scoring.rejected_requirement_scoring || [];
  if (rejectedScoring.length) {
    const note = element("article", "", "analysis-item");
    note.append(element("div", "已驳回的评分项（不计入评分分析）", "analysis-title"));
    analysisDetail(note, "保留驳回记录，可在要求清单中恢复", rejectedScoring.map((entry) => `${entry.title || "未命名"}${entry.normalized_value ? `（${entry.normalized_value}）` : ""} · 已驳回`));
    scoringBox.append(note);
  }

  const risk = analysis.risk;
  const r = risk.summary || {};
  const rc = r.by_category || {};
  $("riskSummary").textContent = `共 ${r.total || 0} 条 · 资格 ${rc.qualification || 0}／废标 ${rc.rejection || 0} · 已匹配 ${r.matched_items || 0} · 待处理 ${r.open_items || 0}`;
  if (!risk.items?.length) {
    riskBox.append(element("p", "当前要求清单中没有资格或废标条款。", "empty-list"));
  }
  for (const item of risk.items || []) {
    const row = element("article", "", `analysis-item${item.status === "missing" || item.status === "expired_material" ? " gap-high" : ""}`);
    const head = element("div", "", "analysis-item-head");
    head.append(element("div", item.title, "analysis-title"));
    const meta = element("div", "", "analysis-meta");
    meta.append(analysisTag(analysisCategoryLabels[item.category] || item.category));
    meta.append(analysisTag(item.status_label || item.status, riskStatusTones[item.status] || ""));
    if (item.section_title) meta.append(analysisTag(`章节：${item.section_title}`));
    head.append(meta);
    row.append(head);
    analysisDetail(row, "所需材料", item.required_materials || []);
    analysisDetail(row, "已匹配材料", (item.matched_assets || []).map((asset) => asset.title));
    analysisDetail(row, "过期材料", (item.expired_assets || []).map((asset) => `${asset.title}（${asset.expires_on || "已过期"}）`));
    analysisDetail(row, "原文", [item.raw_text]);
    analysisDetail(row, "建议动作", [item.action]);
    riskBox.append(row);
  }

  const gaps = analysis.gaps;
  const g = gaps.summary || {};
  const gp = g.by_priority || {};
  $("gapsSummary").textContent = `共 ${g.total || 0} 项缺口（高 ${gp.high || 0}／中 ${gp.medium || 0}／低 ${gp.low || 0}）· 过期资产 ${g.asset_gap_count || 0} 项`;
  if ((gaps.warnings || []).length) {
    const warnRow = element("article", "", "analysis-item gap-medium");
    warnRow.append(element("div", "评分表完整性提示", "analysis-title"));
    analysisDetail(warnRow, "部分评分项可能未解析，缺口清单未必完整", gaps.warnings.map((warning) => warning.message || warning));
    gapBox.append(warnRow);
  }
  if (!gaps.gaps?.length) {
    gapBox.append(element("p", "当前没有识别到材料缺口。", "empty-list"));
  }
  for (const gap of gaps.gaps || []) {
    const row = element("article", "", `analysis-item${gap.priority === "high" ? " gap-high" : gap.priority === "medium" ? " gap-medium" : ""}`);
    const head = element("div", "", "analysis-item-head");
    head.append(element("div", gap.title, "analysis-title"));
    const meta = element("div", "", "analysis-meta");
    meta.append(analysisTag(analysisCategoryLabels[gap.category] || gap.category));
    meta.append(analysisTag(`优先级 ${gapPriorityLabels[gap.priority] || gap.priority}`, gap.priority === "high" ? "bad" : gap.priority === "medium" ? "warn" : ""));
    if (gap.section_title) meta.append(analysisTag(`章节：${gap.section_title}`));
    head.append(meta);
    row.append(head);
    analysisDetail(row, "缺口原因", gap.reasons || []);
    analysisDetail(row, "已匹配材料", (gap.asset_matches || []).map((asset) => asset.title));
    analysisDetail(row, "建议动作", [gap.todo]);
    gapBox.append(row);
  }
  for (const asset of gaps.asset_gaps || []) {
    const row = element("article", "", "analysis-item gap-high");
    row.append(element("div", `${asset.title}（${asset.status}${asset.expires_on ? ` · ${asset.expires_on}` : ""}）`, "analysis-title"));
    analysisDetail(row, "说明", asset.reasons || []);
    assetGapBox.append(row);
  }
}

function renderSectionEditor() {
  const list = $("sectionList");
  const editor = $("sectionEditor");
  if (!list || !editor) return;
  list.replaceChildren();
  $("saveSection").disabled = !canEdit();
  $("seedSection").disabled = !canEdit();
  if ($("generateEvidenceSection")) $("generateEvidenceSection").disabled = !canEdit();
  if ($("generateEmptySections")) $("generateEmptySections").disabled = !canEdit() || !state.selectedBidId;
  if ($("batchUseLlm")) $("batchUseLlm").disabled = !canEdit();
  if ($("batchOverwrite")) $("batchOverwrite").disabled = !canEdit();
  if ($("sectionHistory")) $("sectionHistory").disabled = !state.selectedSectionId;
  renderSectionBatchStatus();
  if (!state.selectedBidId) {
    $("sectionsInfo").textContent = "请先生成并选用目录版本。";
    editor.hidden = true;
    resetSectionHistory();
    list.append(element("p", "尚无目录版本。", "empty-list"));
    return;
  }
  const filled = state.selectedSections.filter((item) => (item.body_markdown || "").trim()).length;
  $("sectionsInfo").textContent = `当前版本 ${state.selectedBidId} · 已填 ${filled}/${state.selectedSections.length} 章；保存后刷新可恢复，每次保存都会保留历史版本，导出使用当前已保存正文。`;
  for (const item of state.selectedSections) {
    const row = element("article", "", `section-edit-item${item.id === state.selectedSectionId ? " active" : ""}`);
    const hasBody = Boolean((item.body_markdown || "").trim());
    const indent = Number(item.level || 1) > 1 ? "　".repeat(Number(item.level) - 1) : "";
    row.append(element("div", `${indent}${item.title}`));
    const actions = element("div", "", "actions");
    actions.append(element("span", hasBody ? "已填" : "空", `state state-${hasBody ? "confirmed" : "draft"}`));
    actions.append(action(item.id === state.selectedSectionId ? "编辑中" : "编辑", async () => {
      state.selectedSectionId = item.id;
      renderSectionEditor();
    }));
    row.append(actions);
    list.append(row);
  }
  if (!state.selectedSections.length) {
    editor.hidden = true;
    resetSectionHistory();
    list.append(element("p", "该目录版本没有章节。", "empty-list"));
    return;
  }
  const current = state.selectedSections.find((item) => item.id === state.selectedSectionId);
  if (!current) {
    editor.hidden = true;
    resetSectionHistory();
    return;
  }
  if (state.sectionHistoryFor && state.sectionHistoryFor !== state.selectedSectionId) {
    resetSectionHistory();
  }
  editor.hidden = false;
  $("sectionEditorTitle").textContent = current.title || "章节";
  $("sectionEditorMeta").textContent = `${current.section_key} · ${current.id}${current.updated_at ? ` · 更新于 ${formatTime(current.updated_at)}` : ""}${state.sectionVersions.length && state.sectionHistoryFor === current.id ? ` · 历史版本 ${state.sectionVersions.length} 个` : ""}`;
  const nextBody = unsavedSections.has(current.id) ? unsavedSections.get(current.id) : (current.body_markdown || "");
  if ($("sectionBody").value !== nextBody) $("sectionBody").value = nextBody;
  $("sectionBody").disabled = !canEdit();
  if ($("sectionHistory")) $("sectionHistory").disabled = false;
}

function resetSectionHistory() {
  state.sectionVersions = [];
  state.sectionHistoryFor = "";
  const panel = $("sectionHistoryPanel");
  if (panel) panel.hidden = true;
  const info = $("sectionHistoryInfo");
  if (info) info.textContent = "";
  const list = $("sectionHistoryList");
  if (list) list.replaceChildren();
  const diff = $("sectionDiff");
  if (diff) {
    diff.hidden = true;
    diff.replaceChildren();
  }
}

function changeSourceLabel(source) {
  return changeSourceLabels[source] || source || "未知来源";
}

async function loadSectionVersions(quiet = false) {
  const sectionId = state.selectedSectionId;
  if (!sectionId) return;
  const projectId = state.projectId;
  const data = await api.request(`/v1/bid-sections/${sectionId}/versions`);
  if (projectId !== state.projectId || sectionId !== state.selectedSectionId) return;
  state.sectionVersions = data.versions || [];
  state.sectionHistoryFor = sectionId;
  const panel = $("sectionHistoryPanel");
  if (panel) panel.hidden = false;
  renderSectionHistory();
  if (!quiet && panel && panel.scrollIntoView) {
    panel.scrollIntoView({ behavior: "smooth", block: "nearest" });
  }
  renderSectionEditor();
}

function renderSectionHistory() {
  const list = $("sectionHistoryList");
  const info = $("sectionHistoryInfo");
  const panel = $("sectionHistoryPanel");
  if (!list || !info) return;
  if (panel) panel.hidden = false;
  list.replaceChildren();
  const versions = state.sectionVersions || [];
  info.textContent = versions.length
    ? `共 ${versions.length} 个版本 · 最新版本即当前正文；恢复历史版本会生成新版本，并撤回已有审查批准。`
    : "尚无历史版本；保存、生成或恢复正文后会自动留档。";
  if (!versions.length) {
    list.append(element("p", "没有可显示的历史版本。", "empty-list"));
    return;
  }
  for (const version of versions) {
    const card = element("article", "", `section-history-item${version.is_current ? " current" : ""}`);
    const meta = element("div", "", "section-history-meta");
    meta.append(
      element("strong", `v${version.version}`),
      element("span", changeSourceLabel(version.change_source)),
      element("span", formatTime(version.created_at)),
      element("span", `${version.body_chars ?? 0} 字符`),
    );
    if (version.is_current) meta.append(element("span", "当前正文", "state state-confirmed"));
    if (version.job_id) meta.append(element("span", `任务 ${version.job_id.slice(0, 12)}`));
    card.append(meta);
    card.append(element("div", version.preview || "（空正文）", "section-history-preview"));
    const actions = element("div", "", "actions");
    actions.append(action("对比当前正文", () => showSectionVersionDiff(version)));
    if (canEdit() && !version.is_current) {
      actions.append(action("恢复此版本", async () => {
        const ok = window.confirm(`恢复到 v${version.version}？会生成新版本；若有已批准的审查，批准将失效并需重新批准。`);
        if (!ok) return;
        const sectionId = state.selectedSectionId;
        try {
          const data = await api.request(`/v1/bid-sections/${sectionId}/restore-version/${version.id}`, { method: "POST" });
          unsavedSections.delete(sectionId);
          const revoked = data.approvals_revoked ? `；已撤回 ${data.approvals_revoked} 个审查批准，请重新审查批准` : "";
          notify(data.restored ? `已恢复到 v${version.version}，生成新版本 v${data.version}${revoked}` : "当前正文已与该历史版本一致，无需恢复");
          await loadPipeline(true);
          if (state.selectedSectionId === sectionId) await loadSectionVersions(true).catch(() => {});
        } catch (error) {
          handleError(error);
        }
      }));
    }
    card.append(actions);
    list.append(card);
  }
}

async function showSectionVersionDiff(version) {
  const sectionId = state.selectedSectionId;
  if (!sectionId) return;
  try {
    const detail = await api.request(`/v1/bid-section-versions/${version.id}`);
    if (sectionId !== state.selectedSectionId) return;
    const currentSection = state.selectedSections.find((item) => item.id === sectionId);
    const savedBody = currentSection ? (currentSection.body_markdown || "") : "";
    const hasUnsaved = unsavedSections.has(sectionId);
    const currentBody = hasUnsaved ? (unsavedSections.get(sectionId) || "") : savedBody;
    renderSectionDiff(version, detail.body_markdown || "", currentBody, hasUnsaved);
  } catch (error) {
    handleError(error);
  }
}

function diffLines(oldText, newText) {
  const a = String(oldText || "").split(/\r?\n/);
  const b = String(newText || "").split(/\r?\n/);
  let start = 0;
  while (start < a.length && start < b.length && a[start] === b[start]) start += 1;
  let endA = a.length - 1;
  let endB = b.length - 1;
  while (endA >= start && endB >= start && a[endA] === b[endB]) {
    endA -= 1;
    endB -= 1;
  }
  const result = [];
  for (let i = 0; i < start; i += 1) result.push({ type: "same", text: a[i] });
  const midA = a.slice(start, endA + 1);
  const midB = b.slice(start, endB + 1);
  if (midA.length * midB.length > 250000) {
    for (const line of midA) result.push({ type: "del", text: line });
    for (const line of midB) result.push({ type: "add", text: line });
  } else if (midA.length || midB.length) {
    const n = midA.length;
    const m = midB.length;
    const dp = Array.from({ length: n + 1 }, () => new Uint32Array(m + 1));
    for (let i = n - 1; i >= 0; i -= 1) {
      for (let j = m - 1; j >= 0; j -= 1) {
        dp[i][j] = midA[i] === midB[j]
          ? dp[i + 1][j + 1] + 1
          : Math.max(dp[i + 1][j], dp[i][j + 1]);
      }
    }
    let i = 0;
    let j = 0;
    while (i < n && j < m) {
      if (midA[i] === midB[j]) {
        result.push({ type: "same", text: midA[i] });
        i += 1;
        j += 1;
      } else if (dp[i + 1][j] >= dp[i][j + 1]) {
        result.push({ type: "del", text: midA[i] });
        i += 1;
      } else {
        result.push({ type: "add", text: midB[j] });
        j += 1;
      }
    }
    while (i < n) { result.push({ type: "del", text: midA[i] }); i += 1; }
    while (j < m) { result.push({ type: "add", text: midB[j] }); j += 1; }
  }
  for (let k = endA + 1; k < a.length; k += 1) result.push({ type: "same", text: a[k] });
  return result;
}

function renderSectionDiff(version, oldBody, newBody, hasUnsaved) {
  const box = $("sectionDiff");
  if (!box) return;
  box.hidden = false;
  box.replaceChildren();
  const lines = diffLines(oldBody, newBody);
  const added = lines.filter((item) => item.type === "add").length;
  const removed = lines.filter((item) => item.type === "del").length;
  const head = element("div", "", "section-diff-head");
  head.append(
    element("span", `v${version.version}（历史） → 当前正文${hasUnsaved ? "（含未保存编辑）" : ""} · 删除 ${removed} 行 · 新增 ${added} 行`),
  );
  const close = action("关闭对比", () => {
    box.hidden = true;
    box.replaceChildren();
  });
  head.append(close);
  box.append(head);
  const body = element("div", "", "section-diff-body");
  const prefix = { same: "  ", add: "+ ", del: "- " };
  for (const line of lines) {
    body.append(element("div", prefix[line.type] + line.text, `diff-line diff-${line.type}`));
  }
  box.append(body);
}

function latestSectionJob() {
  if (!state.selectedBidId) return null;
  return state.jobs.find((job) => job.kind === "section_generation" && (job.options?.bid_version_id === state.selectedBidId || !job.options?.bid_version_id)) || null;
}

async function ensureSectionJobResult(jobId) {
  if (state.sectionJobResults[jobId]) return state.sectionJobResults[jobId];
  state.sectionJobResults[jobId] = { loading: true };
  try {
    const result = await api.request(`/v1/jobs/${jobId}/result`);
    state.sectionJobResults[jobId] = result;
  } catch (error) {
    state.sectionJobResults[jobId] = { error: error.message || "结果读取失败" };
  }
  renderJobs();
  renderSectionBatchStatus();
  return state.sectionJobResults[jobId];
}

function renderSectionBatchStatus() {
  const box = $("sectionBatchStatus");
  if (!box) return;
  const job = latestSectionJob();
  if (!job) {
    box.textContent = "尚未提交批量章节生成任务。默认只生成空章节或仅占位章节，跳过已有实质正文和人工已响应／豁免章节。";
    return;
  }
  const percent = typeof job.progress === "number" ? ` · ${job.progress}%` : "";
  const stage = job.stage ? ` · ${stages[job.stage] || job.stage}` : "";
  let text = `最近批量任务：${stages[job.status] || job.status}${stage}${percent} · ${formatTime(job.created_at)}`;
  const result = state.sectionJobResults[job.id];
  if (result && !result.loading && !result.error && result.summary) {
    text += ` · 成功 ${result.summary.generated} 章，跳过 ${result.summary.skipped} 章，失败 ${result.summary.failed} 章`;
    const skipDetail = sectionSkipReasonSummary(result);
    if (skipDetail) text += `（跳过原因：${skipDetail}）`;
    if (result.failed && result.failed.length) {
      text += `（${result.failed.slice(0, 3).map((item) => `${item.title || item.section_id}：${item.error || "生成失败"}`).join("；")}）`;
    }
    if (typeof result.generate_gate_passed === "boolean") {
      text += result.generate_gate_passed
        ? " · 章节生成闸门：已通过"
        : " · 章节生成闸门：未通过（仍有章节正文无效或含待补充）";
    }
  } else if (result && result.error) {
    text += ` · 结果读取失败：${result.error}`;
  }
  box.textContent = text;
  if (job.status === "succeeded" && !state.sectionJobResults[job.id]) {
    ensureSectionJobResult(job.id).catch(() => {});
  }
}

function renderMatrix() {
  const rowsBox = $("matrixRows");
  const missingBox = $("matrixMissing");
  if (!rowsBox || !missingBox) return;
  const projectId = state.projectId;
  const bidId = state.selectedBidId;
  if (bidId && state.matrixBidId && state.matrixBidId !== bidId) {
    clearMatrixView();
  }
  rowsBox.replaceChildren();
  missingBox.replaceChildren();
  $("rebuildMatrix").disabled = !canEdit() || !state.selectedBidId;
  if (!state.selectedBidId) {
    $("matrixInfo").textContent = "请先生成并选用目录版本，再重建响应矩阵。";
    rowsBox.append(element("p", "尚无标书版本。", "empty-list"));
    return;
  }
  const summary = state.matrixSummary;
  if (summary) {
    const percent = (value) => `${((Number(value) || 0) * 100).toFixed(1)}%`;
    const openHighRisk = state.findings.filter(
      (item) => item.decision_status === "open" && ["high", "critical"].includes(item.severity),
    ).length;
    const highRisk = state.reviewReadiness?.open_high_risk ?? openHighRisk;
    $("matrixInfo").textContent = [
      state.selectedBidId,
      `共 ${summary.total} 条`,
      `章节映射率 ${percent(summary.section_mapping_rate)}`,
      `草稿覆盖率 ${percent(summary.draft_coverage_rate)}`,
      `正式响应率 ${percent(summary.formal_response_rate)}`,
      `证据充分率 ${percent(summary.evidence_sufficient_rate)}`,
      `强制条款待闭环 ${summary.mandatory_open ?? 0}/${summary.mandatory_total ?? 0}`,
      `高风险未处理 ${highRisk}`,
    ].join(" · ");
  } else {
    $("matrixInfo").textContent = "尚未构建矩阵。通过目录闸门后点击「重建矩阵」。";
  }
  if (state.matrixError) $("matrixInfo").textContent = state.matrixError;
  if (state.matrixMissing.length) {
    missingBox.append(element("h3", "缺失材料／待办"));
    for (const item of state.matrixMissing.slice(0, 20)) {
      const card = element("article", "", "matrix-item mandatory");
      card.append(element("div", item.requirement_title || "要求", "matrix-title"));
      card.append(element("div", (item.materials || []).join("；") || "待处理", "muted"));
      missingBox.append(card);
    }
  }
  if (!state.matrixRows.length) {
    rowsBox.append(element("p", "矩阵为空。生成目录并抽取要求后，点击「重建矩阵」。", "empty-list"));
    return;
  }
  for (const row of state.matrixRows) {
    if (row.bid_version_id && row.bid_version_id !== bidId) continue;
    const card = element("article", "", `matrix-item${row.is_mandatory ? " mandatory" : ""}`);
    card.append(element("div", row.requirement_title || "要求", "matrix-title"));
    const meta = element("div", "", "matrix-meta");
    meta.append(element("span", categoryLabels[row.requirement_category] || row.requirement_category || "-", "badge"));
    if (row.is_orphan) {
      meta.append(element("span", "历史留痕（不计入汇总）", "badge"));
    }
    if (row.requirement_review_status === "rejected") {
      meta.append(element("span", "要求已驳回", "state state-skipped"));
    }
    meta.append(element("span", row.is_mandatory ? "强制" : "普通", "badge"));
    meta.append(element("span", matrixStatusLabels[row.response_status] || row.response_status, `state state-${row.response_status === "responded" || row.response_status === "drafted" ? "confirmed" : row.response_status === "waived" ? "skipped" : "draft"}`));
    meta.append(element("span", row.section_title ? `章节：${row.section_title}` : "未映射章节", "muted"));
    if (row.deviation_status && row.deviation_status !== "pending_review") {
      meta.append(element(
        "span",
        row.deviation_confirmed_by ? "偏离审批：已确认" : "偏离审批：待另一人确认",
        row.deviation_confirmed_by ? "state state-confirmed" : "state state-draft",
      ));
    }
    card.append(meta);
    if (row.section_link_warning) {
      card.append(element("div", `⚠ ${row.section_link_warning}`, "muted"));
    }
    if (!row.is_orphan && (row.missing_materials || []).length) {
      card.append(element("div", `待补：${row.missing_materials.join("；")}`, "muted"));
    }
    if (canEdit()) {
      const rowBidId = row.bid_version_id || bidId;
      const entry = matrixDrafts.getEntry(projectId, bidId, row.id);
      const draft = entry?.values || null;
      const conflicts = entry?.conflicts || {};
      const hasFieldConflict = Object.keys(conflicts).length > 0;
      const values = matrixValuesWithDraft(row, draft);
      const statusSelect = document.createElement("select");
      statusSelect.className = "matrix-select";
      for (const [value, label] of Object.entries(matrixStatusLabels)) {
        const option = document.createElement("option");
        option.value = value;
        option.textContent = label;
        if (value === values.status) option.selected = true;
        statusSelect.append(option);
      }
      const sectionSelect = document.createElement("select");
      sectionSelect.className = "matrix-select";
      const empty = document.createElement("option");
      empty.value = "";
      empty.textContent = "（不关联章节）";
      if (!values.sectionId) empty.selected = true;
      sectionSelect.append(empty);
      for (const section of state.selectedSections) {
        const option = document.createElement("option");
        option.value = section.id;
        option.textContent = `${section.title}${section.level > 1 ? "" : ""}`;
        if (section.id === values.sectionId) option.selected = true;
        sectionSelect.append(option);
      }
      const summaryInput = document.createElement("textarea");
      summaryInput.className = "matrix-notes";
      summaryInput.placeholder = "响应摘要／响应要点";
      summaryInput.value = values.summary || "";
      const notesInput = document.createElement("textarea");
      notesInput.className = "matrix-notes";
      notesInput.placeholder = "内部备注／工作草稿（不对外导出）";
      notesInput.value = values.notes || "";
      const deviationStatusSelect = document.createElement("select");
      deviationStatusSelect.className = "matrix-select";
      for (const [value, label] of Object.entries(deviationStatusLabels)) {
        const option = document.createElement("option");
        option.value = value;
        option.textContent = label;
        if (value === (values.deviationStatus || "pending_review")) option.selected = true;
        deviationStatusSelect.append(option);
      }
      const deviationDescriptionInput = document.createElement("textarea");
      deviationDescriptionInput.className = "matrix-notes";
      deviationDescriptionInput.placeholder = "对外偏离说明（仅已确认的偏离结论写入正式 Word）";
      deviationDescriptionInput.value = values.deviationDescription || "";
      const summaryField = element("label", "响应摘要");
      summaryField.append(summaryInput);
      const notesField = element("label", "内部备注（不导出）");
      notesField.append(notesInput);
      const deviationStatusField = element("label", "偏离状态");
      deviationStatusField.append(deviationStatusSelect);
      const deviationDescriptionField = element("label", "偏离说明（对外）");
      deviationDescriptionField.append(deviationDescriptionInput);
      const editableControls = [
        statusSelect, sectionSelect, summaryInput, notesInput,
        deviationStatusSelect, deviationDescriptionInput,
      ];
      for (const control of editableControls) control.disabled = hasFieldConflict;
      const saveKey = matrixSaveKey(projectId, bidId, row.id);
      const readValues = () => ({
        status: statusSelect.value,
        sectionId: sectionSelect.value,
        summary: summaryInput.value,
        notes: notesInput.value,
        deviationStatus: deviationStatusSelect.value,
        deviationDescription: deviationDescriptionInput.value,
      });
      const updateDraft = () => {
        if (matrixDrafts.hasConflicts(projectId, bidId, row.id)) return;
        const currentValues = readValues();
        const saving = matrixSaves.get(saveKey);
        if (saving) {
          saving.liveValues = currentValues;
          for (const field of MATRIX_VALUE_FIELDS) {
            if ((currentValues[field] ?? "") !== (saving.submittedValues[field] ?? "")) {
              saving.touched.add(field);
            } else {
              saving.touched.delete(field);
            }
          }
        }
        matrixDrafts.update(projectId, bidId, row.id, row, currentValues);
      };
      statusSelect.addEventListener("change", updateDraft);
      sectionSelect.addEventListener("change", updateDraft);
      summaryInput.addEventListener("input", updateDraft);
      notesInput.addEventListener("input", updateDraft);
      deviationStatusSelect.addEventListener("change", updateDraft);
      deviationDescriptionInput.addEventListener("input", updateDraft);
      const actions = element("div", "", "actions");
      const saveButton = action("保存", async () => {
        if (projectId !== state.projectId || bidId !== state.selectedBidId || rowBidId !== state.selectedBidId) {
          notify("当前标书版本已切换，已阻止保存旧版响应行", true);
          return;
        }
        if (!state.matrixRows.some((item) => item.id === row.id && (item.bid_version_id || bidId) === state.selectedBidId)) {
          notify("当前响应矩阵已刷新，该响应行不存在，请重试", true);
          return;
        }
        if (matrixDrafts.hasConflicts(projectId, bidId, row.id)) {
          notify("存在同字段冲突，请先选择保留本地或采用服务器内容", true);
          return;
        }
        if (matrixSaves.has(saveKey)) {
          notify("该响应行正在保存，请等待当前提交完成", true);
          return;
        }
        const nextValues = readValues();
        const body = buildMatrixPatch(row, nextValues);
        if (!Object.keys(body).length) {
          matrixDrafts.clear(projectId, bidId, row.id);
          notify("没有需要保存的修改");
          return;
        }
        if (row.updated_at) body.expected_updated_at = row.updated_at;
        const submittedDraft = matrixDrafts.update(projectId, bidId, row.id, row, nextValues);
        const saveState = {
          submittedValues: { ...nextValues },
          liveValues: { ...nextValues },
          touched: new Set(),
        };
        matrixSaves.set(saveKey, saveState);
        syncMatrixSaveButtons();
        let result;
        try {
          result = await api.request(`/v1/requirement-responses/${row.id}`, {
            method: "PATCH",
            body,
          });
        } catch (error) {
          if (matrixSaves.get(saveKey) === saveState) matrixSaves.delete(saveKey);
          syncMatrixSaveButtons();
          throw error;
        }
        if (matrixSaves.get(saveKey) === saveState) matrixSaves.delete(saveKey);
        const savedRow = result?.row;
        if (savedRow) {
          const baseRow = {
            response_status: savedRow.response_status !== undefined ? savedRow.response_status : row.response_status,
            section_id: savedRow.section_id !== undefined ? savedRow.section_id : row.section_id,
            response_summary: savedRow.response_summary !== undefined ? savedRow.response_summary : row.response_summary,
            notes: savedRow.notes !== undefined ? savedRow.notes : row.notes,
            deviation_status: savedRow.deviation_status !== undefined ? savedRow.deviation_status : row.deviation_status,
            deviation_description: savedRow.deviation_description !== undefined ? savedRow.deviation_description : row.deviation_description,
            updated_at: savedRow.updated_at !== undefined ? savedRow.updated_at : row.updated_at,
          };
          const mergedValues = matrixRowValues(baseRow);
          for (const field of saveState.touched) {
            mergedValues[field] = saveState.liveValues[field];
          }
          matrixDrafts.update(projectId, bidId, row.id, baseRow, mergedValues);
          row.response_status = baseRow.response_status;
          row.section_id = baseRow.section_id;
          row.response_summary = baseRow.response_summary;
          row.notes = baseRow.notes;
          row.deviation_status = baseRow.deviation_status;
          row.deviation_description = baseRow.deviation_description;
          if (savedRow.updated_at !== undefined) row.updated_at = savedRow.updated_at;
        } else if (matrixDraftEquals(matrixDrafts.get(projectId, bidId, row.id), submittedDraft)) {
          matrixDrafts.clear(projectId, bidId, row.id);
        }
        if (projectId !== state.projectId || bidId !== state.selectedBidId) return;
        // 保存成功即令此前发出的矩阵刷新失效，避免旧 GET 晚到覆盖刚保存的值。
        invalidateMatrixLoads(projectId, bidId);
        notify("响应矩阵条目已更新");
        try {
          await loadMatrix(false, projectId, bidId);
        } finally {
          syncMatrixSaveButtons();
        }
      }, matrixSaves.has(saveKey) || hasFieldConflict);
      saveButton.dataset.responseId = row.id;
      actions.append(saveButton);
      if (row.deviation_status && row.deviation_status !== "pending_review" && !row.deviation_confirmed_by) {
        const confirmDeviationButton = action("确认偏离审批", async () => {
          if (projectId !== state.projectId || bidId !== state.selectedBidId || rowBidId !== state.selectedBidId) {
            notify("当前标书版本已切换，已阻止确认旧版响应行", true);
            return;
          }
          if (matrixDrafts.hasConflicts(projectId, bidId, row.id) || matrixDrafts.getEntry(projectId, bidId, row.id)) {
            notify("请先保存或放弃该行的未保存修改，再单独确认偏离审批", true);
            return;
          }
          const body = { confirm_deviation: true };
          if (row.updated_at) body.expected_updated_at = row.updated_at;
          await api.request(`/v1/requirement-responses/${row.id}`, { method: "PATCH", body });
          notify("偏离审批已由当前用户确认");
          await loadMatrix(false, projectId, bidId);
        }, matrixSaves.has(saveKey) || hasFieldConflict);
        confirmDeviationButton.dataset.confirmDeviation = row.id;
        actions.append(confirmDeviationButton);
      }
      if (hasFieldConflict) {
        const conflictBox = element("div", "存在同字段冲突，请逐项选择要保留的内容：", "matrix-conflicts");
        for (const [field, conflict] of Object.entries(conflicts)) {
          const item = element(
            "div",
            `${matrixFieldLabels[field] || field}：本地「${conflict.local || "（空）"}」／服务器「${conflict.server || "（空）"}」`,
            "matrix-conflict-item",
          );
          const keepLocal = document.createElement("button");
          keepLocal.type = "button";
          keepLocal.textContent = "保留本地";
          keepLocal.addEventListener("click", () => {
            matrixDrafts.resolveConflict(projectId, bidId, row.id, field, "local", row);
            renderMatrix();
            notify("已保留本地内容，请确认其他字段后再保存");
          });
          const useServer = document.createElement("button");
          useServer.type = "button";
          useServer.textContent = "采用服务器";
          useServer.addEventListener("click", () => {
            matrixDrafts.resolveConflict(projectId, bidId, row.id, field, "server", row);
            renderMatrix();
            notify("已采用服务器内容");
          });
          item.append(keepLocal, useServer);
          conflictBox.append(item);
        }
        card.append(
          statusSelect, sectionSelect, summaryField, notesField,
          deviationStatusField, deviationDescriptionField,
          conflictBox, actions,
        );
      } else {
        card.append(
          statusSelect, sectionSelect, summaryField, notesField,
          deviationStatusField, deviationDescriptionField, actions,
        );
      }
    }
    rowsBox.append(card);
  }
}

function filteredFindings() {
  const filter = state.findingFilter || $("findingFilter")?.value || "open";
  if (filter === "all") return state.findings;
  if (filter === "high") {
    return state.findings.filter((item) => item.decision_status === "open" && ["high", "critical"].includes(item.severity));
  }
  return state.findings.filter((item) => item.decision_status === "open");
}

function renderFindings() {
  const container = $("reviewFindings");
  if (!container) return;
  container.replaceChildren();
  $("runReview").disabled = !canEdit();
  if ($("approveReview")) $("approveReview").disabled = !canEdit() || !state.reviewRuns.length;
  const open = state.findings.filter((item) => item.decision_status === "open");
  const openHigh = state.findings.filter((item) => item.decision_status === "open" && ["high", "critical"].includes(item.severity));
  const latest = state.reviewRuns[0];
  const approval = latest?.approval_status || "pending";
  $("reviewInfo").textContent = `共 ${state.findings.length} 条 · 待处理 ${open.length} · 高风险待闭环 ${openHigh.length} · 最近审批 ${approval}`;
  const rows = filteredFindings();
  for (const item of rows) {
    const card = element("article", "", "finding");
    card.append(element("div", `${item.title} · ${item.check_name}`, `finding-title sev-${item.severity}`));
    card.append(element("div", `${item.severity} · ${item.detail || ""}`, "muted"));
    if (item.decided_by) {
      card.append(element("div", `处理：${item.decision_status} · ${item.decision_notes || "无备注"} · ${formatTime(item.decided_at)}`, "muted"));
    }
    const actions = element("div", "", "actions");
    actions.append(element("span", item.decision_status, `state state-${item.decision_status === "open" ? "pending" : "confirmed"}`));
    if (canEdit() && item.decision_status === "open") {
      for (const status of [["accepted", "接受"], ["waived", "豁免"], ["fixed", "已修复"]]) {
        actions.append(action(status[1], async () => {
          const notes = ($("reviewDecisionNotes")?.value || "").trim();
          const needNotes = status[0] === "waived" || ["high", "critical"].includes(item.severity);
          if (needNotes && !notes) return notify("高风险处理或豁免必须填写备注", true);
          await api.request(`/v1/review-findings/${item.id}/decide`, {
            method: "POST", body: { decision_status: status[0], notes: notes || "工作台处理" },
          });
          await loadPipeline(true);
        }));
      }
    }
    actions.append(action("历程", async () => {
      const data = await api.request(`/v1/review-findings/${item.id}/history`);
      let box = card.querySelector(".finding-history");
      if (!box) {
        box = element("div", "", "finding-history");
        card.append(box);
      }
      box.replaceChildren();
      if (!(data.events || []).length) {
        box.append(element("div", "尚无处理记录"));
      } else {
        for (const event of data.events) {
          box.append(element("div", `${formatTime(event.created_at)} · ${event.from_status || "-"} → ${event.to_status} · ${event.notes || "无备注"}`));
        }
      }
    }));
    card.append(actions);
    container.append(card);
  }
  if (!state.findings.length) container.append(element("p", "尚未运行审查。", "empty-list"));
  else if (!rows.length) container.append(element("p", "当前筛选下无发现。", "empty-list"));
}

function renderAuditLogs() {
  const box = $("auditLogs");
  if (!box) return;
  box.hidden = false;
  box.replaceChildren(element("h3", "项目审计日志"));
  if (!state.auditLogs.length) {
    box.append(element("p", "暂无审计记录。", "empty-list"));
    return;
  }
  for (const item of state.auditLogs.slice(0, 30)) {
    const row = element("article", "", "audit-item");
    row.append(element("div", `${formatTime(item.created_at)} · ${item.action}`));
    row.append(element("div", `${item.summary} · ${item.object_type}/${item.object_id}`, "muted"));
    box.append(row);
  }
}

function renderExports() {
  const container = $("exportList");
  if (!container) return;
  container.replaceChildren();
  $("exportDocx").disabled = !canEdit();
  for (const item of state.exports) {
    const row = element("article", "", "export-item");
    const kind = (item.kind || "docx").toUpperCase();
    const template = item.template_id ? ` · 模板 ${item.template_id}` : "";
    row.append(element("div", `${kind} · ${item.file_name} · ${(item.size_bytes / 1024).toFixed(1)} KB${template} · ${formatTime(item.created_at)}`));
    const link = element("a", `下载 ${kind}`);
    link.href = `${api.base}/v1/exports/${item.id}/download`;
    row.append(link);
    if (item.checklist?.structure) {
      const structure = item.checklist.structure;
      row.append(element("div", `结构：目录=${structure.has_toc ? "有" : "无"} · 页码=${structure.has_page_numbers ? "有" : "无"} · 缺项附录=${structure.has_missing_appendix ? "有" : "无"}`, "muted"));
    }
    container.append(row);
  }
  if (!state.exports.length) container.append(element("p", "尚无导出物。", "empty-list"));
}

async function loadExportTemplates() {
  const select = $("exportTemplate");
  if (!select) return;
  try {
    const data = await api.request("/v1/export-templates");
    const current = select.value || "full";
    select.replaceChildren();
    for (const item of data.templates || []) {
      const option = document.createElement("option");
      option.value = item.id;
      option.textContent = `${item.label}${item.dark_bid ? "（暗标）" : ""}`;
      select.append(option);
    }
    select.value = [...select.options].some((item) => item.value === current) ? current : "full";
    state.templatesLoaded = true;
    $("exportInfo").textContent = data.pdf_converter_available
      ? `模板版本 ${data.template_version}；当前服务里可以转 PDF，不要求你的电脑另装 LibreOffice。`
      : `模板版本 ${data.template_version}；服务里还没有 LibreOffice，PDF 会跳过。`;
  } catch (error) {
    // Keep default option if templates API unavailable.
  }
}

$("uploadTemplate")?.addEventListener("click", async () => {
  const file = $("templateFile")?.files?.[0];
  if (!file) return notify("请选择 .docx 模板", true);
  const body = new FormData();
  body.append("file", file);
  body.append("label", file.name.replace(/\.docx$/i, ""));
  try {
    await api.request("/v1/export-templates", { method: "POST", body });
    notify("模板已上传");
    await loadExportTemplates();
  } catch (error) { handleError(error); }
});
$("reloadStages").addEventListener("click", () => loadPipeline().catch(handleError));
$("reloadAssets").addEventListener("click", () => loadPipeline(true).catch(handleError));
$("createAsset").addEventListener("click", async () => {
  if (!state.projectId) return notify("请先选择项目", true);
  const title = $("assetTitle").value.trim();
  if (!title) return notify("请填写资产标题", true);
  $("createAsset").disabled = true;
  try {
    const asset = await api.request("/v1/enterprise-assets", {
      method: "POST",
      body: {
        category: $("assetCategory").value,
        title,
        subject_name: $("assetSubject").value.trim(),
        certificate_no: $("assetCertNo").value.trim(),
        issuer: $("assetIssuer").value.trim(),
        issued_on: $("assetIssuedOn").value || null,
        expires_on: $("assetExpiresOn").value || null,
        status: $("assetStatus").value,
      },
    });
    const file = $("assetFile").files?.[0];
    let versionId = "";
    if (file) {
      const form = new FormData();
      form.append("file", file);
      form.append("notes", "工作台上传");
      const uploaded = await api.request(`/v1/enterprise-assets/${asset.id}/versions`, { method: "POST", body: form });
      versionId = uploaded.version?.id || "";
    }
    await api.request(`/v1/projects/${state.projectId}/assets/${asset.id}/link`, { method: "POST", body: {} });
    let parseNote = "";
    if (versionId) {
      try {
        await api.request(`/v1/projects/${state.projectId}/assets/${asset.id}/parse-jobs`, {
          method: "POST",
          headers: { "Idempotency-Key": requestKey() },
          body: { version_id: versionId, parse_method: "auto" },
        });
        parseNote = "；附件解析任务已提交";
      } catch (error) {
        parseNote = `；但解析任务提交失败：${error.message}`;
      }
    }
    $("assetTitle").value = "";
    $("assetSubject").value = "";
    $("assetCertNo").value = "";
    $("assetIssuer").value = "";
    $("assetIssuedOn").value = "";
    $("assetExpiresOn").value = "";
    $("assetFile").value = "";
    notify(`已创建并关联：${asset.title}${asset.usable ? "" : "（当前不可用于生成）"}${parseNote}`, parseNote.includes("失败"));
    await refreshProject({ includePipeline: true });
  } catch (error) { handleError(error); }
  finally { $("createAsset").disabled = !canEdit(); }
});
$("reloadBids").addEventListener("click", () => loadPipeline(true).catch(handleError));
$("reloadAnalysis")?.addEventListener("click", () => loadAnalysis(false).catch(handleError));
$("reloadSections").addEventListener("click", () => {
  if (state.selectedSectionId) unsavedSections.delete(state.selectedSectionId);
  loadSelectedBidSections(false).catch(handleError);
});
$("sectionHistory")?.addEventListener("click", () => {
  if (!state.selectedSectionId) return notify("请先选择章节", true);
  loadSectionVersions(false).catch(handleError);
});
$("closeSectionHistory")?.addEventListener("click", () => {
  const panel = $("sectionHistoryPanel");
  if (panel) panel.hidden = true;
  const diff = $("sectionDiff");
  if (diff) {
    diff.hidden = true;
    diff.replaceChildren();
  }
});
$("generateEmptySections")?.addEventListener("click", async () => {
  if (!state.selectedBidId) return notify("请先生成并选用目录版本", true);
  const overwrite = Boolean($("batchOverwrite")?.checked);
  const useLlm = Boolean($("batchUseLlm")?.checked);
  if (overwrite && !window.confirm("将使用证据重新生成并覆盖已有实质正文的章节，也可能覆盖人工已响应／豁免章节的正文。确认继续？")) return;
  $("generateEmptySections").disabled = true;
  try {
    const data = await api.request(`/v1/bid-versions/${state.selectedBidId}/section-generation-jobs`, {
      method: "POST",
      headers: { "Idempotency-Key": requestKey() },
      body: {
        scope: overwrite ? "all" : "empty_or_mapped",
        overwrite,
        use_llm: useLlm,
        mark_generate_gate: true,
      },
    });
    state.selectedJob = data.job.id;
    delete state.sectionJobResults[data.job.id];
    const skipped = (data.job.options?.skipped || []).length;
    notify(`批量章节生成任务已提交（计划 ${data.job.options?.planned_count ?? 0} 章，预跳过 ${skipped} 章）。可在任务中心查看逐章进度，章节写完会自动刷新。`);
    await refreshProject();
    await loadSelectedBidSections(true);
  } catch (error) { handleError(error); }
  finally { $("generateEmptySections").disabled = !canEdit() || !state.selectedBidId; }
});
$("reloadMatrix").addEventListener("click", () => { loadMatrix(false).catch(handleError); });
$("rebuildMatrix").addEventListener("click", async () => {
  if (!state.selectedBidId) return notify("请先选用目录版本", true);
  const projectId = state.projectId;
  const bidVersionId = state.selectedBidId;
  if (matrixDrafts.hasForBid(projectId, bidVersionId) && !window.confirm("当前标书版本有未保存的响应矩阵修改，重建矩阵会丢弃这些草稿。确认继续？")) return;
  $("rebuildMatrix").disabled = true;
  try {
    const data = await api.request(`/v1/bid-versions/${bidVersionId}/response-matrix/rebuild`, {
      method: "POST", body: {},
    });
    if (projectId !== state.projectId || bidVersionId !== state.selectedBidId) return;
    invalidateMatrixLoads(projectId, bidVersionId);
    state.matrixRows = data.rows || [];
    state.matrixSummary = data.summary || null;
    state.matrixMissing = data.missing_materials || [];
    state.matrixError = "";
    state.matrixBidId = bidVersionId;
    matrixDrafts.clearBid(projectId, bidVersionId);
    renderMatrix();
    notify(`矩阵已重建：${data.summary?.total || 0} 条，强制待闭环 ${data.summary?.mandatory_open || 0}`);
  } catch (error) { handleError(error); }
  finally { $("rebuildMatrix").disabled = !canEdit() || !state.selectedBidId; }
});
$("reloadFindings").addEventListener("click", () => loadPipeline(true).catch(handleError));
$("findingFilter")?.addEventListener("change", () => {
  state.findingFilter = $("findingFilter").value;
  renderFindings();
});
$("approveReview")?.addEventListener("click", async () => {
  const latest = state.reviewRuns[0];
  if (!latest) return notify("请先运行审查", true);
  const notes = ($("reviewDecisionNotes")?.value || "").trim();
  const openHigh = Number(state.reviewReadiness?.open_high_risk || 0);
  let body = { approval_status: "approved", notes: notes || "工作台批准", force: false };
  if (openHigh > 0) {
    if (!state.user?.is_admin) {
      return notify(`仍有 ${openHigh} 条高风险未闭环：仅管理员可强制批准，请先闭环或联系管理员`, true);
    }
    if (!window.confirm(`仍有 ${openHigh} 条高风险未闭环。强制批准会绕过常规风险闸门，是否继续？`)) return;
    const reason = typeof window.prompt === "function"
      ? window.prompt("请输入本次强制批准的具体理由（将记入审计日志）：", notes)
      : null;
    if (reason === null || !String(reason || "").trim()) {
      return notify("已取消强制批准：必须填写具体理由，未调用批准接口", true);
    }
    body = { approval_status: "approved", notes: String(reason).trim(), force: true };
  }
  $("approveReview").disabled = true;
  try {
    const approved = await api.request(`/v1/review-runs/${latest.id}/approve`, {
      method: "POST",
      body,
    });
    notify(approved.approval_status === "countersign" ? "已记录你的批准，还需要另一位成员会签" : "审查任务已批准");
    await loadPipeline(true);
  } catch (error) { handleError(error); }
  finally { $("approveReview").disabled = !canEdit() || !state.reviewRuns.length; }
});
$("reloadAudit")?.addEventListener("click", async () => {
  if (!state.projectId) return;
  try {
    const data = await api.request(`/v1/projects/${state.projectId}/audit-logs?limit=50`);
    state.auditLogs = data.logs || [];
    renderAuditLogs();
  } catch (error) { handleError(error); }
});
$("reloadExports").addEventListener("click", () => loadPipeline(true).catch(handleError));
$("sectionBody")?.addEventListener("input", () => {
  if (state.selectedSectionId) unsavedSections.set(state.selectedSectionId, $("sectionBody").value);
});
$("saveSection").addEventListener("click", async () => {
  if (!state.selectedSectionId) return notify("请先选择章节", true);
  $("saveSection").disabled = true;
  try {
    const data = await api.request(`/v1/bid-sections/${state.selectedSectionId}`, {
      method: "PATCH",
      body: {
        body_markdown: $("sectionBody").value,
        mark_generate_gate: Boolean($("markGenerateGate").checked),
      },
    });
    const savedTitle = data.section?.title || "章节";
    const filled = `${data.content_stats?.filled || 0}/${data.content_stats?.total || 0}`;
    notify(data.approvals_revoked
      ? `已保存：${savedTitle}（${filled}）。章节已变更，审查批准已失效，需重新批准后再通过审查闸门。`
      : `已保存：${savedTitle}（${filled}）`);
    unsavedSections.delete(state.selectedSectionId);
    await loadPipeline(true);
    state.selectedSectionId = data.section?.id || state.selectedSectionId;
    await loadSelectedBidSections(true);
  } catch (error) { handleError(error); }
  finally { $("saveSection").disabled = !canEdit(); }
});
$("seedSection").addEventListener("click", async () => {
  if (!state.selectedSectionId) return notify("请先选择章节", true);
  $("seedSection").disabled = true;
  try {
    const overwrite = Boolean(($("sectionBody").value || "").trim());
    const data = await api.request(`/v1/bid-sections/${state.selectedSectionId}/seed-placeholder`, {
      method: "POST",
      body: { overwrite },
    });
    state.selectedSectionId = data.section?.id || state.selectedSectionId;
    unsavedSections.delete(state.selectedSectionId);
    notify(`已写入待补草稿：${data.section?.title || "章节"}`);
    await loadPipeline(true);
  } catch (error) { handleError(error); }
  finally { $("seedSection").disabled = !canEdit(); }
});
$("generateEvidenceSection")?.addEventListener("click", async () => {
  if (!state.selectedSectionId) return notify("请先选择章节", true);
  $("generateEvidenceSection").disabled = true;
  try {
    const overwrite = Boolean(($("sectionBody").value || "").trim());
    const data = await api.request(`/v1/bid-sections/${state.selectedSectionId}/generate-from-evidence`, {
      method: "POST",
      body: {
        overwrite,
        mark_generate_gate: Boolean($("markGenerateGate").checked),
        use_llm: Boolean($("useLlmSection")?.checked),
      },
    });
    state.selectedSectionId = data.section?.id || state.selectedSectionId;
    unsavedSections.delete(state.selectedSectionId);
    notify(`证据约束成章：要求 ${data.evidence_summary?.requirement_count || 0} · 待补 ${data.evidence_summary?.pending_placeholders || 0}`);
    await loadPipeline(true);
    await loadSelectedBidSections(true);
  } catch (error) { handleError(error); }
  finally { $("generateEvidenceSection").disabled = !canEdit(); }
});
$("reloadMineru").addEventListener("click", async () => {
  try {
    const data = await api.request("/v1/integrations/mineru");
    $("mineruStatus").textContent = data.configured
      ? `MinerU：已配置（${data.token_masked}），超时 ${data.timeout}s`
      : "MinerU：未配置 token（仅影响扫描件／远程解析）";
  } catch (error) { handleError(error); }
});
$("buildOutline").addEventListener("click", async () => {
  if (!state.projectId) return;
  $("buildOutline").disabled = true;
  try {
    const body = {};
    if (state.requirementsVersionId) body.document_version_id = state.requirementsVersionId;
    const data = await api.request(`/v1/projects/${state.projectId}/outline/from-requirements`, {
      method: "POST", body,
    });
    const previousBidId = state.selectedBidId;
    const nextBidId = data.bid_version?.id || state.selectedBidId;
    let keptDraftsNote = "";
    if (nextBidId && nextBidId !== state.selectedBidId) {
      const keptDrafts = Boolean(previousBidId && matrixDrafts.hasForBid(state.projectId, previousBidId));
      const previousLabel = state.bidVersions.find((item) => item.id === previousBidId)?.title || previousBidId;
      setSelectedBidVersion(nextBidId);
      if (keptDrafts) keptDraftsNote = `；已保留「${previousLabel}」的未保存矩阵草稿`;
    }
    state.selectedSectionId = "";
    $("outlinePreview").textContent = data.outline_markdown || "";
    notify(`目录已保存，评分覆盖 ${((data.score_coverage?.coverage_rate || 0) * 100).toFixed(0)}%${keptDraftsNote}`);
    await loadPipeline(true);
  } catch (error) { handleError(error); }
  finally { $("buildOutline").disabled = !canEdit(); }
});
$("runReview").addEventListener("click", async () => {
  if (!state.projectId) return;
  $("runReview").disabled = true;
  try {
    const selectedBid = state.bidVersions.find((item) => item.id === state.selectedBidId);
    const body = {
      use_llm: Boolean($("useLlmReview").checked),
      bid_version_id: state.selectedBidId || null,
      document_version_id: state.selectedBidId
        ? selectedBid?.document_version_id || undefined
        : state.requirementsVersionId || state.result?.document_version_id || undefined,
    };
    const run = await api.request(`/v1/projects/${state.projectId}/review-runs`, { method: "POST", body });
    notify(`审查完成：${run.summary?.finding_count || 0} 条，风险 ${run.summary?.risk_level || "-"}`);
    await loadPipeline(true);
  } catch (error) { handleError(error); }
  finally { $("runReview").disabled = !canEdit(); }
});
$("exportDocx").addEventListener("click", async () => {
  if (!state.projectId || !state.selectedBidId) return notify("请先生成并选用目录版本", true);
  const projectId = state.projectId;
  const bidVersionId = state.selectedBidId;
  const selectedBid = state.bidVersions.find((item) => item.id === bidVersionId);
  $("exportDocx").disabled = true;
  try {
    const exportMode = $("exportMode")?.value || "formal";
    const data = await api.request(`/v1/projects/${projectId}/export-jobs`, {
      method: "POST",
      body: {
        bid_version_id: bidVersionId,
        document_version_id: selectedBid?.document_version_id || undefined,
        request_id: requestKey(),
        export_mode: exportMode,
        force_skip_gate: exportMode === "draft" ? false : Boolean($("forceExport").checked),
        notes: $("exportNotes").value.trim(),
        bidder_name: $("bidderName").value.trim(),
        template_id: $("exportTemplate")?.value || "full",
        convert_pdf: Boolean($("convertPdf")?.checked),
      },
    });
    if (!data.job) throw new Error("导出接口未返回任务，请刷新后检查任务中心");
    state.selectedJob = data.job.id;
    notify(exportMode === "draft"
      ? "草稿预览导出任务已提交（带草稿标识，不作为正式投标文件）。"
      : "正式导出任务已提交，可在任务中心查看进度；完成后下载记录会自动更新。");
    showView("source");
    await refreshProject();
  } catch (error) { handleError(error); }
  finally { $("exportDocx").disabled = !canEdit(); }
});

setInterval(async () => {
  const hasActiveJob = state.jobs.some((job) => ["queued", "running", "retry_wait", "cancelling"].includes(job.status));
  if (!state.user || !state.projectId || state.refreshing || document.hidden || !hasActiveJob || jobStream) return;
  state.refreshing = true;
  try { await refreshProject(); } catch (error) { handleError(error); }
  finally { state.refreshing = false; }
}, 5000);

async function loadOperator() {
  if (!$("rpoHours")) return;
  const data = await api.request("/v1/operator-settings");
  $("rpoHours").value = String(data.rpo_hours);
  $("rtoHours").value = String(data.rto_hours);
  $("approvalLevels").value = String(data.approval_levels);
  $("operatorNote").textContent = `${data.cutover_note} 对象存储：${data.object_store}。恢复点 ${data.rpo_hours} 小时，恢复时间 ${data.rto_hours} 小时。`;
}

$("saveOperator")?.addEventListener("click", async () => {
  try {
    const data = await api.request("/v1/operator-settings", {
      method: "PUT",
      body: {
        rpo_hours: Number($("rpoHours").value),
        rto_hours: Number($("rtoHours").value),
        approval_levels: Number($("approvalLevels").value),
      },
    });
    $("operatorNote").textContent = `${data.cutover_note} 对象存储：${data.object_store}。恢复点 ${data.rpo_hours} 小时，恢复时间 ${data.rto_hours} 小时。`;
    notify("已保存运行目标");
  } catch (error) { handleError(error); }
});

loadIdentity().catch(handleError);
