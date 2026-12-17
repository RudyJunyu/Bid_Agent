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