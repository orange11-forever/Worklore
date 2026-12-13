"""Independent observations and expected values for the WL-128 contract."""
from dataclasses import dataclass

VERSION = "wl128-v1"
PROBES = {
    "owner": [("owner", "陈舟", ["T1", "T2"])],
    "unassigned": [("owner", "未分配", ["T4", "T5"])],
    "combined": [("status", "进行中", ["T1", "T3", "T4"]), ("owner", "陈舟", ["T1"]),
                 ("status", "已完成", ["T2"]), ("owner", "林悦", [])],
    "clear_owner": [("status", "进行中", ["T1", "T3", "T4"]), ("owner", "陈舟", ["T1"]),
                    ("clear_owner", "", ["T1", "T3", "T4"])],
}


def probes():
    return [{"key": k, "actions": [{"type": t} if t == "clear_owner" else {"type": t, "value": v}
                                    for t, v, _ in steps]}
            for k, steps in PROBES.items()]


@dataclass(frozen=True)
class CheckSet:
    items: dict

    @property
    def passed(self):
        return sum(row["passed"] for row in self.items.values())


def _observation(value):
    # Never carry arbitrary JavaScript objects (unsafe text, huge numbers,
    # extra properties or nested structures) into model inputs or PostgreSQL.
    if not isinstance(value, dict) or value.keys() != {"ids", "state"}:
        return None
    ids, state = value["ids"], value["state"]
    if (not isinstance(ids, list) or len(ids) > 10 or not isinstance(state, dict)
            or state.keys() != {"owner", "status"}):
        return None
    if any(not isinstance(x, str) or len(x)>80 or not x.isprintable() for x in [*ids,*state.values()]):
        return None
    return value


def grade_wl128(run) -> CheckSet:
    # Reject the entire response if any case is missing, duplicated or unknown.
    results = run.results
    if (not isinstance(results, list) or len(results) != len(PROBES)
            or not all(isinstance(r, dict) and isinstance(r.get("key"), str) for r in results)
            or {r["key"] for r in results} != PROBES.keys()):
        results = []
    observed = {r["key"]: r.get("steps") for r in results}
    items = {}
    for key, spec in PROBES.items():
        state = {"owner": "", "status": ""}
        steps = observed.get(key)
        valid = isinstance(steps, list) and len(steps) == len(spec)
        failure = None
        observations = []
        actual = None
        for i, (action, value, ids) in enumerate(spec):
            state["owner" if action == "clear_owner" else action] = value
            actual = _observation(steps[i]) if isinstance(steps, list) and i < len(steps) else None
            observations.append(actual)
            got = actual.get("ids") if isinstance(actual, dict) else None
            if (not isinstance(got, list) or not all(isinstance(t, str) for t in got)
                    or sorted(got) != ids or actual.get("state") != state):
                valid = False
                if failure is None:
                    failure = {"step": i + 1, "expected": {"ids": ids, "state": state.copy()}, "actual": actual}
        items[key] = {"passed": valid, "actual": actual, "failure": failure, "observations": observations}
    return CheckSet(items)
