import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const webDir = path.join(root, "frontend", "web");

class FakeElement {
  constructor(tag) {
    this.tagName = String(tag).toUpperCase();
    this.children = [];
    this.parent = null;
    this._text = "";
    this.className = "";
    this.id = "";
    this.hidden = false;
    this.disabled = false;
    this.checked = false;
    this.placeholder = "";
    this.type = "";
    this.href = "";
    this.download = "";
    this.dataset = {};
    this.style = {};
    this.listeners = new Map();
    this._value = undefined;
    this.selected = false;
    this.classList = { toggle() {}, add() {}, remove() {} };
  }

  get textContent() {
    return this._text + this.children.map((child) => child.textContent).join("");
  }

  set textContent(value) {
    this._text = String(value ?? "");
    this.children = [];
  }

  get value() {
    if (this.tagName === "SELECT") {
      if (this._value !== undefined) return this._value;
      const selected = this.children.find((child) => child.tagName === "OPTION" && child.selected);
      return selected ? String(selected.value ?? "") : "";
    }
    return this._value !== undefined ? this._value : this._text;
  }

  set value(value) {
    const next = String(value ?? "");
    if (this.tagName === "SELECT") {
      let found = false;
      for (const child of this.children) {
        if (child.tagName !== "OPTION") continue;
        const match = String(child.value ?? "") === next;
        child.selected = match;
        if (match) found = true;
      }
      this._value = found ? next : "";
      return;
    }
    this._value = next;
  }

  append(...nodes) {
    for (const node of nodes) {
      if (node === null || node === undefined) continue;
      if (typeof node === "string") {
        this._text += node;
        continue;
      }
      node.parent = this;
      this.children.push(node);
      if (this.tagName === "SELECT" && node.tagName === "OPTION" && node.selected && this._value === undefined) {
        this._value = String(node.value ?? "");
      }
    }
  }

  add(...nodes) {
    this.append(...nodes);
  }

  replaceChildren(...nodes) {
    this.children = [];
    this._text = "";
    if (this.tagName === "SELECT") this._value = undefined;
    this.append(...nodes);
  }

  addEventListener(type, handler) {
    if (!this.listeners.has(type)) this.listeners.set(type, []);
    this.listeners.get(type).push(handler);
  }

  dispatch(type) {
    let result;
    for (const handler of this.listeners.get(type) || []) result = handler({ target: this });
    return result;
  }

  click() {
    let result;
    for (const handler of this.listeners.get("click") || []) result = handler({ target: this });
    return result;
  }

  setAttribute() {}
  removeAttribute() {}
  hasAttribute() { return false; }
  querySelector() { return null; }
  querySelectorAll() { return []; }
  closest() { return null; }
  scrollIntoView() {}
}

const elements = new Map();
const fakeDocument = {
  hidden: false,
  getElementById(id) {
    if (!elements.has(id)) {
      const node = new FakeElement("div");
      node.id = id;
      elements.set(id, node);
    }
    return elements.get(id);
  },
  createElement(tag) { return new FakeElement(tag); },
  querySelectorAll() { return []; },
  querySelector() { return null; },
};

const storage = new Map();
globalThis.document = fakeDocument;
globalThis.window = { confirm: () => true, prompt: () => "" };
globalThis.location = { origin: "http://workspace.test" };
globalThis.localStorage = {
  getItem: (key) => storage.get(key) ?? null,
  setItem: (key, value) => storage.set(key, String(value)),
};
globalThis.setTimeout = () => 0;
globalThis.clearTimeout = () => {};
globalThis.setInterval = () => 0;
globalThis.Option = class Option extends FakeElement {
  constructor(text, value) {
    super("option");
    this.textContent = text;
    this.value = value;
  }
};

const requests = [];
let failNextPatch = false;
let holdNextPatch = false;
let pendingPatchRelease = null;
let holdNextMatrixGet = false;
let pendingMatrixGetRelease = null;
let afterPatchHook = null;
let handler = (pathname, method) => {
  if (pathname === "/auth/status") return { enabled: false, oidc: false };
  if (pathname === "/auth/me") return { user: { username: "tester", is_admin: true } };
  if (pathname === "/v1/projects") return { projects: [] };
  if (pathname === "/v1/operator-settings") {
    return { rpo_hours: 24, rto_hours: 4, approval_levels: 1, cutover_note: "", object_store: "local" };
  }
  throw new Error(`未预期的请求 ${method} ${pathname}`);
};

globalThis.fetch = async (url, options = {}) => {
  const pathname = String(url).replace("http://workspace.test/api", "");
  const method = options.method || "GET";
  const body = typeof options.body === "string" && options.body ? JSON.parse(options.body) : null;
  requests.push({ pathname, method, body });
  if (method === "PATCH" && failNextPatch) {
    failNextPatch = false;
    return {
      ok: false,
      status: 500,
      text: async () => JSON.stringify({ detail: "模拟保存失败" }),
    };
  }
  if (method === "PATCH" && holdNextPatch) {
    holdNextPatch = false;
    await new Promise((resolve) => { pendingPatchRelease = resolve; });
  }
  if (method === "GET" && holdNextMatrixGet && pathname.endsWith("/response-matrix")) {
    holdNextMatrixGet = false;
    // 立即按当前服务端数据生成响应并挂起，模拟旧刷新读取旧值后延迟返回。
    const stalePayload = await handler(pathname, method, body);
    await new Promise((resolve) => { pendingMatrixGetRelease = resolve; });
    return {
      ok: true,
      status: 200,
      text: async () => JSON.stringify(stalePayload),
    };
  }
  const payload = await handler(pathname, method, body);
  if (method === "PATCH" && afterPatchHook) {
    const hook = afterPatchHook;
    afterPatchHook = null;
    hook();
  }
  return {
    ok: true,
    status: 200,
    text: async () => JSON.stringify(payload),
  };
};

// Copy the browser ES modules to a temporary directory as .mjs so Node can
// import them regardless of package.json module detection settings.
const tempDir = fs.mkdtempSync(path.join(root, ".tmp-workspace-matrix-"));
const copyModule = (name, targetName, extra = "") => {
  const source = fs.readFileSync(path.join(webDir, name), "utf-8")
    .replaceAll('"./api.js"', '"./api.mjs"')
    .replaceAll('"./matrix-patch.js"', '"./matrix-patch.mjs"')
    .replaceAll('"./legacy-session.js"', '"./legacy-session.mjs"');
  fs.writeFileSync(path.join(tempDir, targetName), source + extra, "utf-8");
};
copyModule("api.js", "api.mjs");
copyModule("matrix-patch.js", "matrix-patch.mjs");
copyModule(
  "workspace.js",
  "workspace.mjs",
  "\nexport { state, matrixDrafts, renderMatrix, renderBids, loadMatrix, selectBidVersion };\n",
);

try {
  const workspace = await import(pathToFileURL(path.join(tempDir, "workspace.mjs")).href);
  for (let attempt = 0; attempt < 50; attempt += 1) {
    if (requests.some((item) => item.pathname === "/v1/operator-settings")) break;
    await new Promise((resolve) => setImmediate(resolve));
  }

  const { state, matrixDrafts, renderMatrix, renderBids, loadMatrix, selectBidVersion } = workspace;
  const byId = (id) => fakeDocument.getElementById(id);
  const descendants = (node, predicate, found = []) => {
    if (predicate(node)) found.push(node);
    for (const child of node.children || []) descendants(child, predicate, found);
    return found;
  };
  const textareas = (card) => descendants(card, (node) => node.tagName === "TEXTAREA");
  const saveButton = (card) => descendants(card, (node) => node.tagName === "BUTTON" && node.textContent === "保存")[0];
  const cardFor = (title) => byId("matrixRows").children.find((card) => card.children[0]?.textContent.includes(title));
  const input = (node, value) => { node.value = value; node.dispatch("input"); };
  const patchRequests = () => requests.filter((item) => item.method === "PATCH" && item.pathname.startsWith("/v1/requirement-responses/"));
  const clone = (value) => JSON.parse(JSON.stringify(value));

  const sectionsA = [
    { id: "sA1", title: "业绩", level: 2 },
    { id: "sA2", title: "商务", level: 2 },
  ];
  const sectionsB = [{ id: "sB1", title: "B章节", level: 2 }];
  const baseRow = (id, bid, title, sectionId, summary) => ({
    id,
    bid_version_id: bid,
    requirement_title: title,
    requirement_category: "scoring",
    requirement_raw_text: title,
    response_status: "drafted",
    section_id: sectionId,
    section_title: sectionId,
    response_summary: summary,
    notes: "",
    is_mandatory: true,
    missing_materials: [],
    section_link_warning: "",
  });
  const rowsByBid = {
    A: [
      baseRow("A1", "A", "A1业绩", "sA1", "原摘要A1"),
      baseRow("A2", "A", "A2价格", "sA2", "原摘要A2"),
      baseRow("A3", "A", "A3服务", "sA2", "原摘要A3"),
    ],
    B: [baseRow("B1", "B", "B1响应", "sB1", "B摘要")],
  };
  handler = (pathname, method, body) => {
    if (pathname === "/v1/bid-versions/A/response-matrix" || pathname === "/v1/bid-versions/B/response-matrix") {
      const bid = pathname.split("/")[3];
      const rows = rowsByBid[bid];
      return {
        bid_version_id: bid,
        rows: clone(rows),
        summary: { total: rows.length, mandatory_open: 0, mandatory_total: rows.length, coverage_rate: 0 },
        missing_materials: [],
        warnings: [],
      };
    }
    if (pathname.startsWith("/v1/bid-versions/") && method === "GET") {
      const bid = pathname.split("/")[3];
      return {
        id: bid,
        outline_markdown: "",
        content_stats: { filled: 0, total: 2 },
        score_coverage: { coverage_rate: 0 },
        sections: clone(bid === "A" ? sectionsA : sectionsB),
      };
    }
    const patchMatch = pathname.match(/^\/v1\/requirement-responses\/(.+)$/);
    if (patchMatch && method === "PATCH") {
      const rowId = patchMatch[1];
      const bid = rowId.startsWith("A") ? "A" : "B";
      const row = rowsByBid[bid].find((item) => item.id === rowId);
      assert.ok(row, `未找到服务端响应行 ${rowId}`);
      if (body.response_status !== undefined) row.response_status = body.response_status;
      if (body.clear_section) row.section_id = null;
      else if (body.section_id !== undefined) row.section_id = body.section_id;
      if (body.response_summary !== undefined) row.response_summary = body.response_summary;
      if (body.notes !== undefined) row.notes = body.notes;
      if (body.deviation_status !== undefined) row.deviation_status = body.deviation_status;
      if (body.deviation_description !== undefined) row.deviation_description = body.deviation_description;
      return { row: clone(row), summary: { total: rowsByBid[bid].length } };
    }
    throw new Error(`未预期的请求 ${method} ${pathname}`);
  };

  state.user = { username: "tester", is_admin: true };
  state.projects = [{ id: "p1", project_name: "P1", access_role: "owner" }];
  state.projectId = "p1";
  state.selectedBidId = "A";
  state.bidVersions = [{ id: "A", title: "标书A" }, { id: "B", title: "标书B" }];
  state.selectedSections = clone(sectionsA);
  state.matrixRows = clone(rowsByBid.A);
  state.matrixBidId = "A";
  state.matrixSummary = { total: 3, mandatory_open: 0, mandatory_total: 3, coverage_rate: 0 };
  state.matrixMissing = [];
  state.matrixError = "";
  renderBids();
  renderMatrix();

  // 1) 编辑后恢复原值：草稿解除，保存不发请求。
  let cardA1 = cardFor("A1业绩");
  let [summaryA1, notesA1] = textareas(cardA1);
  input(notesA1, "临时备注");
  assert.equal(matrixDrafts.hasForBid("p1", "A"), true);
  input(notesA1, "");
  assert.equal(matrixDrafts.hasForBid("p1", "A"), false);
  const beforeEmptySave = patchRequests().length;
  await saveButton(cardA1).click();
  assert.equal(patchRequests().length, beforeEmptySave);
  assert.match(byId("notice").textContent, /没有需要保存的修改/);

  // 2) 切换标书版本：旧行退出页面，旧保存事件禁止写错版本。
  const staleA1Save = saveButton(cardA1);
  state.selectedSections = clone(sectionsA);
  const bidBPanel = byId("bidVersions");
  const selectB = descendants(bidBPanel, (node) => node.tagName === "BUTTON" && node.textContent === "选用")[0];
  assert.ok(selectB, "应找到切换 B 版本的选用按钮");
  await selectB.click();
  assert.equal(state.selectedBidId, "B");
  assert.equal(state.matrixBidId, "B");
  assert.equal(byId("matrixRows").textContent.includes("A1业绩"), false);
  assert.equal(byId("matrixRows").textContent.includes("B1响应"), true);
  const beforeStaleSave = patchRequests().length;
  await staleA1Save.click();
  assert.equal(patchRequests().length, beforeStaleSave);
  assert.match(byId("notice").textContent, /已阻止保存旧版响应行/);

  // 3) 多行草稿：保存一行不清除其他行输入；后台刷新不覆盖草稿。
  state.selectedSections = clone(sectionsB);
  let cardB1 = cardFor("B1响应");
  let [, notesB1] = textareas(cardB1);
  input(notesB1, "B新备注");
  await saveButton(cardB1).click();
  const bPatches = patchRequests();
  assert.equal(bPatches.at(-1).pathname, "/v1/requirement-responses/B1");
  assert.deepEqual(bPatches.at(-1).body, { notes: "B新备注" });

  await selectBidVersion("A");
  state.selectedSections = clone(sectionsA);
  renderMatrix();
  cardA1 = cardFor("A1业绩");
  const cardA2 = cardFor("A2价格");
  const cardA3 = cardFor("A3服务");
  input(textareas(cardA1)[1], "one");
  input(textareas(cardA2)[1], "two");
  input(textareas(cardA3)[1], "three");
  const beforeSaveOne = patchRequests().length;
  await saveButton(cardA1).click();
  assert.equal(patchRequests().length, beforeSaveOne + 1);
  assert.equal(patchRequests().at(-1).pathname, "/v1/requirement-responses/A1");
  assert.equal(textareas(cardFor("A1业绩"))[1].value, "one");
  assert.equal(textareas(cardFor("A2价格"))[1].value, "two");
  assert.equal(textareas(cardFor("A3服务"))[1].value, "three");

  await loadMatrix(true, "p1", "A");
  assert.equal(textareas(cardFor("A1业绩"))[1].value, "one");
  assert.equal(textareas(cardFor("A2价格"))[1].value, "two");
  assert.equal(textareas(cardFor("A3服务"))[1].value, "three");

  // 3b) 字段级草稿：仅改备注后后台刷新摘要，再保存不能覆盖服务器新摘要。
  const serverA1 = rowsByBid.A.find((item) => item.id === "A1");
  input(textareas(cardFor("A1业绩"))[1], "仅改备注A1");
  assert.deepEqual(matrixDrafts.get("p1", "A", "A1"), { notes: "仅改备注A1" });
  serverA1.response_summary = "后台更新摘要A1";
  await loadMatrix(true, "p1", "A");
  const refreshedA1Card = cardFor("A1业绩");
  assert.equal(textareas(refreshedA1Card)[0].value, "后台更新摘要A1");
  assert.equal(textareas(refreshedA1Card)[1].value, "仅改备注A1");
  const beforeFieldSave = patchRequests().length;
  await saveButton(refreshedA1Card).click();
  assert.equal(patchRequests().length, beforeFieldSave + 1);
  assert.deepEqual(patchRequests().at(-1).body, { notes: "仅改备注A1" });
  assert.equal(serverA1.response_summary, "后台更新摘要A1");
  assert.equal(textareas(cardFor("A1业绩"))[0].value, "后台更新摘要A1");

  // 3c) 保存备注期间继续编辑摘要，随后其他人更新备注：二次保存不能覆盖其他人的备注。
  holdNextPatch = true;
  const savingSummaryCard = cardFor("A1业绩");
  input(textareas(savingSummaryCard)[1], "用户新备注A1");
  const savingSummary = saveButton(savingSummaryCard).click();
  for (let attempt = 0; attempt < 50 && !pendingPatchRelease; attempt += 1) {
    await new Promise((resolve) => setImmediate(resolve));
  }
  assert.ok(pendingPatchRelease, "PATCH 请求应处于挂起状态");
  assert.deepEqual(patchRequests().at(-1).body, { notes: "用户新备注A1" });
  input(textareas(savingSummaryCard)[0], "期间编辑摘要A1");
  afterPatchHook = () => { serverA1.notes = "其他人更新备注A1"; };
  const releaseSummaryPatch = pendingPatchRelease;
  pendingPatchRelease = null;
  releaseSummaryPatch();
  await savingSummary;
  assert.equal(serverA1.notes, "其他人更新备注A1");
  const mergedA1Card = cardFor("A1业绩");
  assert.equal(textareas(mergedA1Card)[0].value, "期间编辑摘要A1");
  assert.equal(textareas(mergedA1Card)[1].value, "其他人更新备注A1");
  assert.deepEqual(matrixDrafts.get("p1", "A", "A1"), { summary: "期间编辑摘要A1" });
  const beforeMergedSave = patchRequests().length;
  await saveButton(mergedA1Card).click();
  assert.equal(patchRequests().length, beforeMergedSave + 1);
  assert.deepEqual(patchRequests().at(-1).body, { response_summary: "期间编辑摘要A1" });
  assert.equal(serverA1.notes, "其他人更新备注A1");
  assert.equal(serverA1.response_summary, "期间编辑摘要A1");

  // 4) 保存失败保留输入与草稿，可再次提交。
  failNextPatch = true;
  const failedCardA2 = cardFor("A2价格");
  input(textareas(failedCardA2)[1], "two-retry");
  const beforeFailure = patchRequests().length;
  await saveButton(failedCardA2).click();
  assert.equal(patchRequests().length, beforeFailure + 1);
  assert.match(byId("notice").textContent, /模拟保存失败/);
  assert.equal(textareas(cardFor("A2价格"))[1].value, "two-retry");
  assert.equal(matrixDrafts.get("p1", "A", "A2").notes, "two-retry");
  await saveButton(cardFor("A2价格")).click();
  assert.equal(patchRequests().length, beforeFailure + 2);
  assert.equal(textareas(cardFor("A2价格"))[1].value, "two-retry");
  assert.equal(textareas(cardFor("A3服务"))[1].value, "three");

  // 4b) 保存请求期间继续编辑：请求返回后不清除新草稿，刷新后保留后续输入。
  holdNextPatch = true;
  const savingCardA2 = cardFor("A2价格");
  input(textareas(savingCardA2)[1], "保存中首次值");
  const saving = saveButton(savingCardA2).click();
  for (let attempt = 0; attempt < 50 && !pendingPatchRelease; attempt += 1) {
    await new Promise((resolve) => setImmediate(resolve));
  }
  assert.ok(pendingPatchRelease, "PATCH 请求应处于挂起状态");
  assert.equal(patchRequests().at(-1).body.notes, "保存中首次值");
  input(textareas(savingCardA2)[1], "保存期间继续输入");
  assert.equal(matrixDrafts.get("p1", "A", "A2").notes, "保存期间继续输入");
  const releasePatch = pendingPatchRelease;
  pendingPatchRelease = null;
  releasePatch();
  await saving;
  assert.equal(rowsByBid.A.find((item) => item.id === "A2").notes, "保存中首次值");
  assert.equal(textareas(cardFor("A2价格"))[1].value, "保存期间继续输入");
  assert.equal(matrixDrafts.get("p1", "A", "A2").notes, "保存期间继续输入");
  await saveButton(cardFor("A2价格")).click();
  assert.equal(patchRequests().at(-1).body.notes, "保存期间继续输入");
  assert.equal(textareas(cardFor("A2价格"))[1].value, "保存期间继续输入");
  assert.equal(matrixDrafts.get("p1", "A", "A2"), null);

  // 4c) 保存期间将备注改回提交前原值：请求返回后仍保留撤销后的草稿。
  holdNextPatch = true;
  const revertCardA2 = cardFor("A2价格");
  input(textareas(revertCardA2)[1], "提交中的备注A2");
  const savingRevert = saveButton(revertCardA2).click();
  for (let attempt = 0; attempt < 50 && !pendingPatchRelease; attempt += 1) {
    await new Promise((resolve) => setImmediate(resolve));
  }
  assert.ok(pendingPatchRelease, "PATCH 请求应处于挂起状态");
  assert.deepEqual(patchRequests().at(-1).body, { notes: "提交中的备注A2" });
  input(textareas(revertCardA2)[1], "保存期间继续输入");
  assert.equal(matrixDrafts.get("p1", "A", "A2"), null);
  const releaseRevertPatch = pendingPatchRelease;
  pendingPatchRelease = null;
  releaseRevertPatch();
  await savingRevert;
  assert.equal(rowsByBid.A.find((item) => item.id === "A2").notes, "提交中的备注A2");
  assert.equal(textareas(cardFor("A2价格"))[1].value, "保存期间继续输入");
  assert.deepEqual(matrixDrafts.get("p1", "A", "A2"), { notes: "保存期间继续输入" });
  const beforeRevertSave = patchRequests().length;
  await saveButton(cardFor("A2价格")).click();
  assert.equal(patchRequests().length, beforeRevertSave + 1);
  assert.deepEqual(patchRequests().at(-1).body, { notes: "保存期间继续输入" });
  assert.equal(rowsByBid.A.find((item) => item.id === "A2").notes, "保存期间继续输入");
  assert.equal(matrixDrafts.get("p1", "A", "A2"), null);

  // 4d) 同行保存互斥：保存期间刷新矩阵，新按钮禁用且重复提交被拦截，仍可继续编辑。
  holdNextPatch = true;
  const firstConcurrentCard = cardFor("A2价格");
  input(textareas(firstConcurrentCard)[1], "first");
  const firstConcurrentSave = saveButton(firstConcurrentCard).click();
  for (let attempt = 0; attempt < 50 && !pendingPatchRelease; attempt += 1) {
    await new Promise((resolve) => setImmediate(resolve));
  }
  assert.ok(pendingPatchRelease, "首个 PATCH 请求应处于挂起状态");
  assert.deepEqual(patchRequests().at(-1).body, { notes: "first" });
  await loadMatrix(true, "p1", "A");
  const refreshedConcurrentCard = cardFor("A2价格");
  assert.equal(textareas(refreshedConcurrentCard)[1].value, "first");
  const refreshedSave = saveButton(refreshedConcurrentCard);
  assert.equal(refreshedSave.disabled, true);
  const beforeDuplicate = patchRequests().length;
  await refreshedSave.click();
  assert.equal(patchRequests().length, beforeDuplicate);
  assert.match(byId("notice").textContent, /正在保存/);
  input(textareas(refreshedConcurrentCard)[1], "second");
  assert.equal(textareas(refreshedConcurrentCard)[1].value, "second");
  const releaseConcurrentPatch = pendingPatchRelease;
  pendingPatchRelease = null;
  releaseConcurrentPatch();
  await firstConcurrentSave;
  assert.equal(rowsByBid.A.find((item) => item.id === "A2").notes, "first");
  const afterFirstCard = cardFor("A2价格");
  assert.equal(textareas(afterFirstCard)[1].value, "second");
  assert.equal(saveButton(afterFirstCard).disabled, false);
  await saveButton(afterFirstCard).click();
  assert.deepEqual(patchRequests().at(-1).body, { notes: "second" });
  assert.equal(rowsByBid.A.find((item) => item.id === "A2").notes, "second");
  assert.equal(textareas(cardFor("A2价格"))[1].value, "second");

  // 4e) 刷新矩阵 GET 乱序：保存成功后此前发出的旧刷新最后返回，不得把界面覆盖回旧值。
  const staleServerA2 = rowsByBid.A.find((item) => item.id === "A2");
  assert.equal(staleServerA2.notes, "second");
  holdNextMatrixGet = true;
  const staleRefresh = loadMatrix(true, "p1", "A");
  for (let attempt = 0; attempt < 50 && !pendingMatrixGetRelease; attempt += 1) {
    await new Promise((resolve) => setImmediate(resolve));
  }
  assert.ok(pendingMatrixGetRelease, "旧矩阵刷新 GET 应处于挂起状态");
  input(textareas(cardFor("A2价格"))[1], "fresh-1");
  await saveButton(cardFor("A2价格")).click();
  assert.equal(staleServerA2.notes, "fresh-1");
  assert.equal(textareas(cardFor("A2价格"))[1].value, "fresh-1");
  input(textareas(cardFor("A2价格"))[1], "fresh-2");
  await saveButton(cardFor("A2价格")).click();
  assert.equal(staleServerA2.notes, "fresh-2");
  assert.equal(textareas(cardFor("A2价格"))[1].value, "fresh-2");
  const releaseStaleMatrixGet = pendingMatrixGetRelease;
  pendingMatrixGetRelease = null;
  releaseStaleMatrixGet();
  await staleRefresh;
  assert.equal(textareas(cardFor("A2价格"))[1].value, "fresh-2");
  assert.equal(matrixDrafts.get("p1", "A", "A2"), null);

  // 4f) 三方合并：本地保留旧基准草稿，刷新时同字段服务器也变化必须提示冲突并阻断保存；
  // 用户明确选择「采用服务器」或「保留本地」后才更新保存基准。
  const conflictServerA3 = rowsByBid.A.find((item) => item.id === "A3");
  // 清除此前测试遗留的 A3 本地草稿，再从服务端 v1 开始编辑。
  input(textareas(cardFor("A3服务"))[1], "");
  conflictServerA3.updated_at = "v1";
  assert.equal(conflictServerA3.notes, "");
  await loadMatrix(true, "p1", "A");
  input(textareas(cardFor("A3服务"))[1], "local draft");
  const entryBeforeConflict = matrixDrafts.getEntry("p1", "A", "A3");
  assert.equal(entryBeforeConflict.baseUpdatedAt, "v1");
  assert.equal(entryBeforeConflict.baseValues.notes, "");
  conflictServerA3.notes = "server v2";
  conflictServerA3.updated_at = "v2";
  await loadMatrix(true, "p1", "A");
  const conflictedCard = cardFor("A3服务");
  assert.equal(textareas(conflictedCard)[1].value, "local draft");
  assert.equal(saveButton(conflictedCard).disabled, true);
  assert.deepEqual(matrixDrafts.conflicts("p1", "A", "A3").notes, {
    local: "local draft",
    server: "server v2",
  });
  const beforeConflictSave = patchRequests().length;
  await saveButton(conflictedCard).click();
  assert.equal(patchRequests().length, beforeConflictSave);
  assert.match(byId("notice").textContent, /同字段冲突/);
  const conflictButtons = (card) => descendants(card, (node) => node.tagName === "BUTTON");
  const useServerButton = conflictButtons(conflictedCard).find((node) => node.textContent === "采用服务器");
  assert.ok(useServerButton, "应提供采用服务器按钮");
  useServerButton.click();
  assert.equal(textareas(cardFor("A3服务"))[1].value, "server v2");
  assert.equal(matrixDrafts.get("p1", "A", "A3"), null);
  assert.equal(saveButton(cardFor("A3服务")).disabled, false);

  input(textareas(cardFor("A3服务"))[1], "local v2");
  conflictServerA3.notes = "server v3";
  conflictServerA3.updated_at = "v3";
  await loadMatrix(true, "p1", "A");
  const conflictedCard2 = cardFor("A3服务");
  assert.equal(textareas(conflictedCard2)[1].value, "local v2");
  assert.equal(saveButton(conflictedCard2).disabled, true);
  const keepLocalButton = conflictButtons(conflictedCard2).find((node) => node.textContent === "保留本地");
  assert.ok(keepLocalButton, "应提供保留本地按钮");
  keepLocalButton.click();
  const resolvedCard = cardFor("A3服务");
  assert.equal(textareas(resolvedCard)[1].value, "local v2");
  assert.equal(saveButton(resolvedCard).disabled, false);
  const resolvedEntry = matrixDrafts.getEntry("p1", "A", "A3");
  assert.equal(resolvedEntry.baseUpdatedAt, "v3");
  assert.equal(resolvedEntry.serverValues.notes, "server v3");
  await saveButton(resolvedCard).click();
  assert.deepEqual(patchRequests().at(-1).body, {
    notes: "local v2",
    expected_updated_at: "v3",
  });
  assert.equal(conflictServerA3.notes, "local v2");

  // 4g) 偏离状态与对外偏离说明独立提交，内部备注不出现在偏离字段中。
  const deviationCard = cardFor("A2价格");
  const deviationSelects = descendants(deviationCard, (node) => node.tagName === "SELECT");
  assert.equal(deviationSelects.length, 3);
  deviationSelects[2].value = "negative";
  deviationSelects[2].dispatch("change");
  input(textareas(deviationCard)[2], "交付周期晚5个工作日，负偏离");
  await saveButton(deviationCard).click();
  assert.equal(patchRequests().at(-1).body.deviation_status, "negative");
  assert.equal(
    patchRequests().at(-1).body.deviation_description,
    "交付周期晚5个工作日，负偏离",
  );
  assert.equal(rowsByBid.A.find((item) => item.id === "A2").deviation_status, "negative");

  // 5) 未保存草稿随版本隔离：切走保留提示，切回恢复输入。
  input(textareas(cardFor("A3服务"))[1], "three");
  const beforeSwitch = requests.length;
  await selectBidVersion("B");
  assert.equal(state.selectedBidId, "B");
  assert.equal(state.matrixBidId, "B");
  assert.match(byId("notice").textContent, /已保留「标书A」的未保存矩阵草稿/);
  assert.equal(byId("matrixRows").textContent.includes("B1响应"), true);
  assert.equal(byId("matrixRows").textContent.includes("A3服务"), false);
  await selectBidVersion("A");
  state.selectedSections = clone(sectionsA);
  renderMatrix();
  assert.equal(textareas(cardFor("A3服务"))[1].value, "three");
  assert.ok(requests.length > beforeSwitch);

  // 6) 工作台抽取 / 审查 / 导出 / 强制批准的版本一致性与显式确认。
  const prevProjectId = state.projectId;
  const prevBidId = state.selectedBidId;
  const prevBidVersions = state.bidVersions;
  const prevReqVersionId = state.requirementsVersionId;
  const prevResult = state.result;
  const prevReviewRuns = state.reviewRuns;
  const prevReviewReadiness = state.reviewReadiness;
  const prevUser = state.user;

  handler = (pathname, method, body) => {
    if (pathname === "/v1/document-versions/DV_REQ/requirements/extract") {
      return { items: [], use_llm: Boolean(body.use_llm), extractor_version: "b07-rule-test" };
    }
    if (pathname === "/v1/projects/PROJ_X/review-runs") {
      return { id: "RUN_X", summary: { finding_count: 0, risk_level: "low" }, ...body };
    }
    if (pathname === "/v1/projects/PROJ_X/export-jobs") {
      return { job: { id: "EXPJOB_X", status: "queued" } };
    }
    if (pathname === "/v1/review-runs/RUN_1/approve") {
      return { id: "RUN_1", approval_status: "approved" };
    }
    if (pathname.startsWith("/v1/")) return {};
    throw new Error(`未预期的请求 ${method} ${pathname}`);
  };

  const resetBidState = () => {
    state.projectId = "PROJ_X";
    state.selectedBidId = "BID_X";
    state.bidVersions = [{ id: "BID_X", title: "标书X", document_version_id: "DV_BID_X" }];
  };
  const resetReviewState = (openHigh) => {
    state.projectId = "PROJ_X";
    state.reviewRuns = [{ id: "RUN_1" }];
    state.reviewReadiness = { open_high_risk: openHigh };
  };

  resetBidState();
  state.requirementsVersionId = "DV_REQ";
  await byId("extractRequirements").click();
  const extractReq = requests.filter((item) => item.method === "POST" && item.pathname === "/v1/document-versions/DV_REQ/requirements/extract").at(-1);
  assert.ok(extractReq, "extractRequirements 应发出请求");
  assert.equal("llm_vendor" in extractReq.body, false, "抽取请求不应硬编码 llm_vendor");
  assert.equal("llm_model" in extractReq.body, false, "抽取请求不应硬编码 llm_model");

  resetBidState();
  await byId("runReview").click();
  const reviewReq = requests.filter((item) => item.method === "POST" && item.pathname === "/v1/projects/PROJ_X/review-runs").at(-1);
  assert.ok(reviewReq, "runReview 应发出创建审查请求");
  assert.equal(reviewReq.body.bid_version_id, "BID_X");
  assert.equal(reviewReq.body.document_version_id, "DV_BID_X", "选中标书审查时必须使用标书绑定的文档版本");

  resetBidState();
  state.requirementsVersionId = "DV_OTHER";
  await byId("exportDocx").click();
  const exportReq = requests.filter((item) => item.method === "POST" && item.pathname === "/v1/projects/PROJ_X/export-jobs").at(-1);
  assert.ok(exportReq, "exportDocx 应发出导出任务请求");
  assert.equal(exportReq.body.bid_version_id, "BID_X");
  assert.equal(exportReq.body.document_version_id, "DV_BID_X", "导出任务必须使用标书绑定文档版本而非 requirementsVersionId");

  const approvePath = "/v1/review-runs/RUN_1/approve";
  const approveCalls = () => requests.filter((item) => item.method === "POST" && item.pathname === approvePath);
  const approveBaseline = approveCalls().length;

  resetReviewState(0);
  state.user = { username: "normal", is_admin: false };
  await byId("approveReview").click();
  assert.equal(approveCalls().length, approveBaseline + 1, `无高风险应批准，实际提示：${byId("notice").textContent}`);
  assert.equal(approveCalls().at(-1).body.force, false, "无高风险时不应自动 force");

  resetReviewState(2);
  state.user = { username: "normal", is_admin: false };
  byId("reviewDecisionNotes").value = "备注理由";
  await byId("approveReview").click();
  assert.equal(approveCalls().length, approveBaseline + 1, "非管理员遇高风险不得发起强制批准");
  assert.match(byId("notice").textContent, /仅管理员可强制批准/);

  state.user = { username: "admin", is_admin: true };
  resetReviewState(2);
  globalThis.window.confirm = () => false;
  await byId("approveReview").click();
  assert.equal(approveCalls().length, approveBaseline + 1, "管理员未确认风险时不得发起强制批准");

  resetReviewState(2);
  globalThis.window.confirm = () => true;
  globalThis.window.prompt = () => "   ";
  await byId("approveReview").click();
  assert.equal(approveCalls().length, approveBaseline + 1, "强制批准理由为空白时不得调用接口");
  assert.match(byId("notice").textContent, /必须填写具体理由/);

  resetReviewState(2);
  globalThis.window.prompt = () => "客户确认接受该偏离，附会议纪要编号预设-001";
  await byId("approveReview").click();
  assert.equal(approveCalls().length, approveBaseline + 2, `管理员确认并填写理由后应强制批准，实际提示：${byId("notice").textContent}`);
  assert.equal(approveCalls().at(-1).body.force, true);
  assert.equal(approveCalls().at(-1).body.notes, "客户确认接受该偏离，附会议纪要编号预设-001");

  state.projectId = prevProjectId;
  state.selectedBidId = prevBidId;
  state.bidVersions = prevBidVersions;
  state.requirementsVersionId = prevReqVersionId;
  state.result = prevResult;
  state.reviewRuns = prevReviewRuns;
  state.reviewReadiness = prevReviewReadiness;
  state.user = prevUser;


  console.log(JSON.stringify({ ok: true, patches: patchRequests().length }));
} finally {
  fs.rmSync(tempDir, { recursive: true, force: true });
}