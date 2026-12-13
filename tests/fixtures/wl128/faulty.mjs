export function applyFilter(tasks, state, action) {
  const next = {...state};
  if (action.type === "status") next.status = action.value;
  if (action.type === "owner") next.owner = action.value;
  if (action.type === "clear_owner") Object.assign(next, {owner:"", status:""});
  const visible = tasks.filter(t =>
    (!next.status || t.status === next.status) &&
    (!next.owner || (t.owner ?? "未分配") === next.owner)
  );
  return {state: next, ids: visible.map(t => t.id)};
}
