export function buildMatrixPatch(row, values) {
  const patch = {};
  if (values.status !== row.response_status) {
    patch.response_status = values.status;
  }
  const originalSection = row.section_id || "";
  const nextSection = values.sectionId || "";
  if (nextSection !== originalSection) {
    patch.section_id = nextSection || null;
    patch.clear_section = !nextSection;
  }
  const nextSummary = (values.summary || "").trim();
  if (nextSummary !== (row.response_summary || "").trim()) {
    patch.response_summary = nextSummary;
  }
  const nextNotes = (values.notes || "").trim();
  if (nextNotes !== (row.notes || "").trim()) {
    patch.notes = nextNotes;
  }
  return patch;
}

export function matrixRowValues(row) {
  return {
    status: row.response_status || "",
    sectionId: row.section_id || "",
    summary: row.response_summary || "",
    notes: row.notes || "",
  };
}

export function matrixValuesWithDraft(row, draft) {
  return { ...matrixRowValues(row), ...(draft || {}) };
}

export function matrixRowDraft(row, values) {
  const patch = buildMatrixPatch(row, values);
  if (!Object.keys(patch).length) return null;
  const draft = {};
  if ('response_status' in patch) {
    draft.status = values.status !== undefined ? values.status : (row.response_status || '');
  }
  if ('section_id' in patch || 'clear_section' in patch) {
    draft.sectionId = values.sectionId !== undefined ? values.sectionId : '';
  }
  if ('response_summary' in patch) {
    draft.summary = values.summary !== undefined ? values.summary : '';
  }
  if ('notes' in patch) {
    draft.notes = values.notes !== undefined ? values.notes : '';
  }
  return draft;
}

export function matrixDraftEquals(left, right) {
  const a = left || {};
  const b = right || {};
  const keys = new Set([...Object.keys(a), ...Object.keys(b)]);
  for (const key of keys) {
    if ((a[key] ?? null) !== (b[key] ?? null)) return false;
  }
  return Boolean(left) === Boolean(right);
}

export class MatrixDraftStore {
  constructor() {
    this.rowsByProject = new Map();
  }

  _project(projectId, create = false) {
    const key = projectId || "";
    if (!this.rowsByProject.has(key) && create) this.rowsByProject.set(key, new Map());
    return this.rowsByProject.get(key) || null;
  }

  _bid(projectId, bidVersionId, create = false) {
    const project = this._project(projectId, create);
    if (!project) return null;
    const key = bidVersionId || "";
    if (!project.has(key) && create) project.set(key, new Map());
    return project.get(key) || null;
  }

  _cleanup(projectId, bidVersionId) {
    const project = this._project(projectId);
    if (!project) return;
    const bidKey = bidVersionId || "";
    const bid = project.get(bidKey);
    if (bid && !bid.size) project.delete(bidKey);
    if (!project.size) this.rowsByProject.delete(projectId || "");
  }

  get(projectId, bidVersionId, responseId) {
    const bid = this._bid(projectId, bidVersionId);
    return bid ? bid.get(responseId) || null : null;
  }

  update(projectId, bidVersionId, responseId, row, values) {
    const draft = matrixRowDraft(row, values);
    const bid = this._bid(projectId, bidVersionId, true);
    if (!bid) return null;
    if (draft) bid.set(responseId, draft);
    else bid.delete(responseId);
    this._cleanup(projectId, bidVersionId);
    return draft;
  }

  clear(projectId, bidVersionId, responseId) {
    const project = this._project(projectId);
    const bid = project?.get(bidVersionId || "");
    if (!bid) return;
    bid.delete(responseId);
    this._cleanup(projectId, bidVersionId);
  }

  clearBid(projectId, bidVersionId) {
    const project = this._project(projectId);
    if (!project) return;
    project.delete(bidVersionId || "");
    if (!project.size) this.rowsByProject.delete(projectId || "");
  }

  clearProject(projectId) {
    this.rowsByProject.delete(projectId || "");
  }

  hasForBid(projectId, bidVersionId) {
    const bid = this._bid(projectId, bidVersionId);
    return Boolean(bid && bid.size);
  }

  prune(projectId, bidVersionId, responseIds) {
    const bid = this._bid(projectId, bidVersionId);
    if (!bid) return;
    const keep = new Set(responseIds || []);
    for (const responseId of [...bid.keys()]) {
      if (!keep.has(responseId)) bid.delete(responseId);
    }
    this._cleanup(projectId, bidVersionId);
  }
}