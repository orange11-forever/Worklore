// Only this entry point sees the input envelope. Write immutable files before
// dropping privileges. Candidate code never executes in the supervisor.
import {mkdirSync, writeFileSync, readFileSync} from "node:fs";
import {spawnSync} from "node:child_process";
import vm from "node:vm";

const input = JSON.parse(readFileSync(0, "utf8"));
if (process.argv[2] === "observe") {
  // Separate realm per case, with no import callback or host objects.
  const results = [];
  for (const {key, actions} of input) {
    const context = vm.createContext({}, {codeGeneration:{strings:false, wasm:false}});
    const steps = [];
    try {
      // Capture the primitive data fields the UI actually consumes. Do not
      // serialize a candidate's object, accessors, or custom toJSON method.
      vm.runInContext(`
        const observe = (() => {
          const {getOwnPropertyDescriptor: descriptor, create, setPrototypeOf} = Object;
          const {isArray} = Array;
          const {stringify} = JSON;
          const field = (obj, key) => {
            const d = descriptor(obj,key);
            if (!d || !("value" in d)) throw Error("non-data field");
            return d.value;
          };
          const text = value => {
            if (typeof value !== "string" || value.length > 80) throw Error("invalid field");
            return value;
          };
          return result => {
            const ids = field(result,"ids"), state = field(result,"state");
            if (!isArray(ids) || ids.length > 10) throw Error("invalid ids");
            const sample = create(null);
            sample.ids = setPrototypeOf([],null);
            for(let i=0;i<ids.length;i++) sample.ids[i] = text(field(ids,i));
            sample.state = create(null);
            sample.state.owner = text(field(state,"owner"));
            sample.state.status = text(field(state,"status"));
            return stringify(sample);
          };
        })();
      `, context);
      const mod = new vm.SourceTextModule(readFileSync("filter.mjs", "utf8"), {context});
      await mod.link(() => {throw Error("imports not allowed");});
      await mod.evaluate({timeout:1000});
      context.applyFilter = mod.namespace.applyFilter;
      context.data = readFileSync("tasks.json","utf8");
      vm.runInContext('var tasks=JSON.parse(data), state={status:"",owner:""}',context);
      for (const action of actions) {
        context.action = JSON.stringify(action);
        const text = vm.runInContext(
          'var r=applyFilter(tasks,state,JSON.parse(action)); state=r.state; observe(r)',
          context, {timeout:1000});
        if (text.length > 4096) break;
        steps.push(JSON.parse(text));
      }
    } catch { /* A missing step fails the host-side comparison. */ }
    results.push({key,steps});
  }
  process.stdout.write(JSON.stringify(results));
} else {
  mkdirSync("tests", {mode:0o755});
  for (const file of ["tasks.json","filter.mjs","tests/owner.test.mjs","index.html"]) {
    writeFileSync(file,input.files[file],{mode:0o444,flag:"wx"});
  }
  process.setgroups([]);
  process.setgid(65534);
  process.setuid(65534);
  const deadline = Math.min(Date.now()+60000,input.deadline);
  const run = (args, data="") => {
    const timeout = deadline-Date.now();
    if (!(timeout>0)) process.exit(2);
    const proc = spawnSync(process.execPath,args,{
      env:{LANG:"C.UTF-8"},encoding:"utf8",maxBuffer:240000,input:data,timeout,killSignal:"SIGKILL"
    });
    if (proc.error || Date.now()>=deadline) process.exit(2);
    return proc;
  };
  const checks = run(["--no-warnings","--experimental-vm-modules",import.meta.filename,"observe"],
                     JSON.stringify(input.probes));
  const tests = run(["--test","--test-reporter=tap","tests/owner.test.mjs"]);
  const tap = tests.stdout;
  const names = tap.split("\n").filter(line => /^ok [0-9]+ - /.test(line))
    .map(line => line.replace(/^ok [0-9]+ - /,""));
  const passed = checks.status === 0 && tests.status === 0 && /^# fail 0$/m.test(tap) &&
    /^# skipped 0$/m.test(tap) && /^# todo 0$/m.test(tap) &&
    input.names.every(name => names.filter(item => item === name).length === 1);
  let results = [];
  try { results = JSON.parse(checks.stdout); } catch { /* no valid observations */ }
  const out = JSON.stringify({results,tests_passed:passed,log:tap + tests.stderr});
  if (Buffer.byteLength(out) > 1048576) process.exit(2);
  process.stdout.write(out);
}
