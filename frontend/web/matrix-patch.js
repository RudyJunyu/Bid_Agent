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
  const nextDeviationStatus = values.deviationStatus || "pending_review";
  if (nextDeviationStatus !== (row.deviation_status || "pending_review")) {
    patch.deviation_status = nextDeviationStatus;
  }
  const nextDeviationDescription = (values.deviationDescription || "").trim();
  if (nextDeviationDescription !== (row.deviation_description || "").trim()) {
    patch.deviation_description = nextDeviationDescription;
  }
  return patch;
}

export function matrixRowValues(row) {
  return {
    status: row.response_status || "",
    sectionId: row.section_id || "",
    summary: row.response_summary || "",
    notes: row.notes || "",
    deviationStatus: row.deviation_status || "pending_review",
    deviationDescription: row.deviation_description || "",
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
  if ('deviation_status' in patch) {
    draft.deviationStatus = values.deviationStatus || "pending_review";
  }
  if ('deviation_description' in patch) {
    draft.deviationDescription = values.deviationDescription !== undefined ? values.deviationDescription : '';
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

  getEntry(projectId, bidVersionId, responseId) {
    const bid = this._bid(projectId, bidVersionId);
    return bid ? bid.get(responseId) || null : null;
  }

  get(projectId, bidVersionId, responseId) {
    const entry = this.getEntry(projectId, bidVersionId, responseId);
    return entry ? { ...entry.values } : null;
  }

  conflicts(projectId, bidVersionId, responseId) {
    const entry = this.getEntry(projectId, bidVersionId, responseId);
    return entry ? { ...entry.conflicts } : {};
  }

  hasConflicts(projectId, bidVersionId, responseId) {
    const entry = this.getEntry(projectId, bidVersionId, responseId);
    return Boolean(entry && Object.keys(entry.conflicts).length);
  }

  update(projectId, bidVersionId, responseId, row, values) {
    const draft = matrixRowDraft(row, values);
    const bid = this._bid(projectId, bidVersionId, true);
    if (!bid) return null;
    if (draft) {
      const baseline = matrixRowValues(row);
      bid.set(responseId, {
        values: draft,
        baseValues: baseline,
        baseUpdatedAt: row.updated_at || "",
        serverValues: { ...baseline },
        serverUpdatedAt: row.updated_at || "",
        conflicts: {},
      });
    } else {
      bid.delete(responseId);
    }
    this._cleanup(projectId, bidVersionId);
    return draft;
  }

  /**
   * Three-way reconcile retained drafts against fresh server rows:
   * local dirty field vs server value relative to last observed server value.
   * Different fields auto-merge; the same field changed on both sides becomes
   * an explicit conflict that must be resolved before saving.
   */
  reconcile(projectId, bidVersionId, rows) {
    const bid = this._bid(projectId, bidVersionId);
    if (!bid) return false;
    const byId = new Map((rows || []).map((row) => [row.id, row]));
    let hasAnyConflict = false;
    for (const [responseId, entry] of [...bid.entries()]) {
      const row = byId.get(responseId);
      if (!row) continue;
      const server = matrixRowValues(row);
      const previousServer = entry.serverValues || entry.baseValues || {};
      const conflicts = { ...(entry.conflicts || {}) };
      for (const field of Object.keys(entry.values || {})) {
        const localValue = entry.values[field] ?? "";
        const serverValue = server[field] ?? "";
        if (Object.prototype.hasOwnProperty.call(conflicts, field)) {
          if (serverValue !== (conflicts[field].server ?? "")) {
            conflicts[field] = { local: localValue, server: serverValue };
          }
          continue;
        }
        const previousServerValue = previousServer[field] ?? "";
        if (serverValue !== previousServerValue && localValue !== serverValue) {
          conflicts[field] = { local: localValue, server: serverValue };
        } else if (localValue === serverValue) {
          delete entry.values[field];
        }
      }
      entry.serverValues = server;
      entry.serverUpdatedAt = row.updated_at || "";
      entry.conflicts = conflicts;
      if (!Object.keys(conflicts).length) {
        entry.baseValues = server;
        entry.baseUpdatedAt = row.updated_at || "";
      }
      if (!Object.keys(entry.values).length && !Object.keys(conflicts).length) {
        bid.delete(responseId);
        continue;
      }
      if (Object.keys(conflicts).length) hasAnyConflict = true;
    }
    this._cleanup(projectId, bidVersionId);
    return hasAnyConflict;
  }

  resolveConflict(projectId, bidVersionId, responseId, field, choice, row) {
    const bid = this._bid(projectId, bidVersionId);
    if (!bid) return null;
    const entry = bid.get(responseId);
    if (!entry || !entry.conflicts || !entry.conflicts[field]) return entry || null;
    const server = matrixRowValues(row);
    if (choice === 'server') {
      delete entry.values[field];
    } else if (choice === 'local') {
      entry.values[field] = entry.conflicts[field].local;
    } else {
      return entry;
    }
    delete entry.conflicts[field];
    entry.serverValues = server;
    entry.serverUpdatedAt = row.updated_at || "";
    entry.baseValues = server;
    entry.baseUpdatedAt = row.updated_at || "";
    if (!Object.keys(entry.values).length && !Object.keys(entry.conflicts).length) {
      bid.delete(responseId);
    }
    this._cleanup(projectId, bidVersionId);
    return entry;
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