"""Run original and independent tests separately in fresh offline containers."""

import json

from worklore.sources.content import SECRET

from .execution import sandbox

PYTHON = """
import json,sys,pytest
assert sys.version_info[:2]==(3,12)
sys.path.insert(0,'.')
records=[]
class Plugin:
    def pytest_runtest_logreport(self,report):
        if report.when=="call" or report.failed or report.skipped:
            records.append([report.nodeid.split("::")[0],report.nodeid.split("::")[-1],report.outcome])
status=pytest.main(["-q","--rootdir=.","-p","no:cacheprovider","--",*sys.argv[1:]], plugins=[Plugin()])
if status in (0,1):
    with open("/tmp/result","w") as f: json.dump(records,f)
sys.exit(status)
"""
NODE = """
if(process.versions.node.split('.')[0]!=='22')process.exit(2)
const files=process.argv.slice(2)
const results=[]
const stream=require('node:test').run({files,execArgv:[]})
for(const [event,status] of [['test:pass','passed'],['test:fail','failed']])
 stream.on(event,t=>{
   if(!t.skip&&!t.todo&&!files.some(f=>t.name===f||t.name.endsWith('/'+f))){
     results.push([require('node:path').relative('.',t.file||''),t.name,status])
   }else results.push(['',t.name,'skipped'])
   if(status==='failed') process.exitCode=1
 })
stream.on('end',()=>require('node:fs').writeFileSync('/tmp/result',JSON.stringify(results)))
stream.resume()
"""


def parse(status, output, paths=()):
    unknown = {"status": "unknown", "passed": [], "failed": [], "reason": "invalid_output"}
    if status in (124, 137):
        return unknown | {"reason": "timeout"}
    if not output:
        return unknown | {
            "reason": {5: "no_cases", 2: "collection", 125: "container", 127: "runtime"}.get(
                status, "missing_output"
            )
        }
    try:
        data = json.loads(output)
        if not isinstance(data, list) or not data or len(data) > 2000 or status not in (0, 1):
            return unknown
        passed, failed, identities = [], [], []
        for record in data:
            if not isinstance(record, list) or len(record) != 3:
                return unknown
            path, name, result = record
            if (
                path not in paths
                or not isinstance(name, str)
                or not name.strip()
                or len(name) > 200
                or SECRET.search(name)
                or result not in ("passed", "failed")
            ):
                return unknown
            (passed if result == "passed" else failed).append(name)
            identities.append([path, name])
        if set(paths) != {p for p, _ in identities}:
            return unknown | {"reason": "no_cases"}
        if bool(failed) != bool(status):
            return unknown
        return {
            "status": "failed" if failed else "passed",
            "passed": passed,
            "failed": failed,
            "cases": sorted(identities),
        }
    except (ValueError, TypeError):
        return unknown


def run(profile, files, paths, active):
    prefix = "" if profile.directory == "." else profile.directory + "/"
    if not paths or any(p not in files or not p.startswith(prefix) for p in paths):
        raise ValueError("授权资料缺少必需检查文件")
    script = 'cd "$1"; shift; status=0; "$@" >/dev/null 2>&1 || status=$?; if test -f /tmp/result; then cat /tmp/result; fi; exit "$status"'
    command = (
        ["python", "-I", "-B", "-c", PYTHON] if profile.stack == "python312" else ["node", "/tmp/driver.cjs"]
    )
    status, output = sandbox(
        profile.image,
        script,
        [profile.directory, *command, *[p[len(prefix) :] for p in paths]],
        {"job/" + k: v for k, v in files.items()} | {"driver.cjs": NODE},
        profile.timeout,
        active,
        operation=getattr(active, "operation", None),
    )
    return parse(status, output, [p[len(prefix) :] for p in paths])


def decide(base, original, extra, mapping, *, before):
    if any(r["status"] not in ("passed", "failed") for r in (base, before, original, extra)):
        return "environment"
    if original["status"] == "failed" or extra["status"] == "failed":
        return "repair"
    for previous, current in ((base, original), (before, extra)):
        if sorted(previous["passed"] + previous["failed"]) != sorted(current["passed"]) or previous.get(
            "cases"
        ) != current.get("cases"):
            return "environment"
    if not mapping or any(extra["passed"].count(name) != 1 for name in mapping):
        return "coverage"
    return "verified"
