// Optional offline checks with Node's standard library. No browser dependencies.
import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import {test} from "node:test";
import vm from "node:vm";

const html = readFileSync(new URL("./integrated_backend_demo.html", import.meta.url), "utf8");
const report = JSON.parse(readFileSync(process.argv[2], "utf8"));
const script = html.match(/<script>([\s\S]+?)<\/script>/)[1];

// Only emulate the UI operations used by the viewer.
function element(tag) {
  return {
    tag, dataset:{}, children:[], addEventListener(){},
    append(...items) { this.children.push(...items); },
    replaceChildren(...items) { this.children = items; },
    text() { return [this.textContent, ...this.children.map(c => c.text())].join(" "); },
  };
}
function viewer() {
  const ids = Object.fromEntries(["notice","timeline","file","choose","empty","expand","resources"]
    .map(id => [id, element(id)]));
  const details = () => ids.timeline.children.map(li => li.children[1]);
  const context = vm.createContext({document:{
    getElementById: id => ids[id], createElement: element,
    querySelectorAll: details, querySelector: () => details().find(d => !d.open),
  }});
  vm.runInContext(script, context);
  const load = text => context.loadFile({size:text.length, text:async () => text});
  return {...ids, load, context, details};
}

test("local only, no bundled report or active markup injection", () => {
  assert.match(html, /default-src 'none'/);
  assert.doesNotMatch(html, /innerHTML|fetch\(|XMLHttpRequest|<script[^>]+src|https?:\/\//i);
  assert.equal(viewer().timeline.children.length, 0);
});

test("fresh run renders every observed stage, audit count and expected block", async () => {
  const v = viewer();
  await v.load(JSON.stringify(report));
  assert.equal(v.notice.dataset.tone, "complete");
  assert.equal(v.details().length, 19);
  assert.match(v.notice.text(), /7 HTTP requests · 4 audited turns/);
  for (const [i,row] of report.stages.entries()) {
    const detail = v.details()[i];
    for (const [key,value] of Object.entries(row)) {
      if (key !== "stage") assert.ok(detail.text().includes(key.replaceAll("_"," ")+" "+value));
    }
    assert.equal(detail.text().includes("Expected block"), row.result === "denied" || row.http >= 400);
  }
  v.expand.onclick();
  assert.ok(v.details().every(d => d.open));
  v.expand.onclick();
  assert.ok(v.details().every(d => !d.open));
});

test("all incomplete prefixes, even a late cleanup failure, stay incomplete", async () => {
  const v = viewer();
  for (let n=0; n<=19; n++) {
    await v.load(JSON.stringify({...report, complete:false, stages:report.stages.slice(0,n)}));
    assert.match(v.notice.text(), /Incomplete run/);
    assert.ok(v.notice.text().includes((19-n)+" unverified"));
    assert.equal(v.details().length,n);
  }
});

test("invalid files clear stale data and never echo rejected values", async () => {
  const v = viewer();
  const good = JSON.stringify(report);
  const bad = [
    "", "null", "{", " ".repeat(65537), good.replace('"complete":true','"complete":false,"complete":true'),
    JSON.stringify({...report, private:"secret-marker"}),
    JSON.stringify({...report, stages:report.stages.slice(1)}),
    JSON.stringify({...report, stages:report.stages.slice(0,-1)}),
    JSON.stringify({...report, stages:report.stages.toReversed()}),
  ];
  for (const [i,key,value] of [[0,"stage","<script>secret-marker"],[1,"result","secret-marker"],
    [4,"http",503],[6,"models",true],[6,"completed",-1],[6,"attempted",4],
    [6,"steps",undefined],[7,"generation",2],[14,"state","PENDING"],[16,"advice","secret-marker"]]) {
    const changed = structuredClone(report);
    changed.stages[i][key] = value;
    bad.push(JSON.stringify(changed));
  }
  for (const text of bad) {
    await v.load(good);
    await v.load(text);
    assert.match(v.notice.text(), /Invalid/);
    assert.equal(v.details().length,0);
    assert.doesNotMatch(v.notice.text(), /secret-marker/);
  }
});

test("stale file reads cannot replace newer results or expose exceptions", async () => {
  const v = viewer();
  let finish;
  const old = v.context.loadFile({size:1, text:() => new Promise(r => {finish = r;})});
  await v.context.loadFile({size:1, text:async () => {throw Error("secret-marker");}});
  finish(JSON.stringify(report));
  await old;
  assert.match(v.notice.text(), /Invalid/);
  assert.doesNotMatch(v.notice.text(), /secret-marker/);
  assert.equal(v.details().length,0);
});

// In-memory parser fixture only. Never distribute it as execution evidence.
test("controlled mode requires the exact resource checks and verified teardown", async () => {
  const v = viewer();
  const data = {mode:"controlled", complete:true, stages:[
    {stage:"kafka_persistence",records:4,committed_offset:4,alerts:1,rejections:1},
    ...report.stages.slice(1),
    {stage:"resource_checks",published:2,retrieved:1,mcp_children:1,alert_reads:3,grant_checks:11},
    {stage:"cleanup",result:"verified"}
  ]};
  await v.load(JSON.stringify(data));
  assert.match(v.notice.text(), /Complete controlled run/);
  assert.match(v.resources.text(), /pgvector/);
  assert.equal(v.details().length,21);
  assert.match(v.timeline.text(), /committed offset 4/);
  assert.match(v.timeline.text(), /MCP stdio/);
  assert.doesNotMatch(v.timeline.text(), /simulated|in-process MCP/);
  await v.load(JSON.stringify(report));
  assert.match(v.resources.text(), /Offline/);
  assert.doesNotMatch(v.timeline.text(), /pgvector|MCP stdio/);
  const bad = [{...report,mode:"controlled"},{...data,mode:"offline"},
    {...data,complete:false},{...data,stages:data.stages.slice(0,-1)}];
  for (const [i,key,value] of [[0,"committed_offset",3],[19,"mcp_children",0],
    [19,"retrieved",2],[19,"topic","secret_marker"],[20,"result","failed"]]) {
    const changed = structuredClone(data);
    changed.stages[i][key] = value;
    bad.push(changed);
  }
  for (const item of bad) {
    await v.load(JSON.stringify(data));
    await v.load(JSON.stringify(item));
    assert.equal(v.details().length,0);
    assert.match(v.notice.text(), /Invalid/);
    assert.doesNotMatch(v.resources.text(), /pgvector/);
  }
});
