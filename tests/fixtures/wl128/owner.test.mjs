import test from "node:test";
import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import {applyFilter} from "../filter.mjs";

const tasks = JSON.parse(readFileSync("tasks.json","utf8"));
const run = (...actions) => actions.reduce((previous,[type,value]) =>
  applyFilter(tasks,previous.state,{type,value}), {state:{owner:"",status:""}}).ids.sort();
test("owner", () => assert.deepEqual(run(["owner","陈舟"]),["T1","T2"]));
test("unassigned", () => assert.deepEqual(run(["owner","未分配"]),["T4","T5"]));
test("combined", () => {
  assert.deepEqual(run(["status","进行中"],["owner","陈舟"]),["T1"]);
  assert.deepEqual(run(["status","已完成"],["owner","林悦"]),[]);
});
test("clear_owner", () => assert.deepEqual(run(["status","进行中"],["owner","陈舟"],["clear_owner"]),
  ["T1","T3","T4"]));
