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
            records.append([report.nodeid.split("::")[-1],report.outcome])
status=pytest.main(["-q","-p","no:cacheprovider","--",*sys.argv[1:]], plugins=[Plugin()])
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
     results.push([t.name,status])
   }else results.push([t.name,'skipped'])
   if(status==='failed') process.exitCode=1
 })
stream.on('end',()=>require('node:fs').writeFileSync('/tmp/result',JSON.stringify(results)))
stream.resume()
"""


def parse(status, output):
    unknown = {"status": "unknown", "passed": [], "failed": []}
    try:
        data = json.loads(output)
        if not isinstance(data, list) or not data or len(data) > 2000 or status not in (0, 1):
            return unknown
        passed, failed = [], []
        for name, result in data:
            if (
                not isinstance(name, str)
                or not name.strip()
                or len(name) > 200
                or SECRET.search(name)
                or result not in ("passed", "failed")
            ):
                return unknown
            (passed if result == "passed" else failed).append(name)
        if bool(failed) != bool(status):
            return unknown
        return {"status": "failed" if failed else "passed", "passed": passed, "failed": failed}
    except (ValueError, TypeError):
        return unknown


def run(profile, files, paths, active):
    prefix = "" if profile.directory == "." else profile.directory + "/"
    if not paths or any(p not in files or not p.startswith(prefix) for p in paths):
        raise ValueError("授权资料缺少必需检查文件")
    script = 'cd "$1"; shift; status=0; "$@" >/dev/null 2>&1 || status=$?; cat /tmp/result; exit "$status"'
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
    )
    return parse(status, output)


def decide(base, original, extra, mapping):
    if any(r["status"] not in ("passed", "failed") for r in (base, original, extra)):
        return "environment"
    if original["status"] == "failed" or extra["status"] == "failed":
        return "repair"
    if sorted(base["passed"] + base["failed"]) != sorted(original["passed"]):
        return "environment"
    if not mapping or any(extra["passed"].count(name) != 1 for name in mapping):
        return "coverage"
    return "verified"
