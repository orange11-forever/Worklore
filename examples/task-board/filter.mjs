// applyFilter(tasks, {status,owner}, {type,value}) returns {state,ids}.
// "" means all. Use "未分配" for owner=null. Actions: status, owner, clear_owner.
export function applyFilter(tasks, state, action) {
  const next = {...state};
  if (action.type === "status") next.status = action.value;
  const visible = tasks.filter(t => !next.status || t.status === next.status);
  return {state: next, ids: visible.map(t => t.id)};
}
