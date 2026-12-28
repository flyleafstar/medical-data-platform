import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import ts from "typescript";

// Keep the same in-memory session module as the pilot. Only replace the HTTP boundary.
function moduleUrl(file, resolve = code => code) {
  const source = readFileSync(new URL(file, import.meta.url), "utf8");
  const code = ts.transpileModule(source, {
    compilerOptions: {
      target: ts.ScriptTarget.ES2022,
      module: ts.ModuleKind.ES2022,
    },
  }).outputText;
  return "data:text/javascript;base64," + Buffer.from(resolve(code)).toString("base64");
}
const pilotUrl = moduleUrl("../src/pilot/api.ts");
const pilot = await import(pilotUrl);
const { GovernanceApiClient } = await import(
  moduleUrl("../src/api/governanceClient.ts", code => code.replace("../pilot/api", pilotUrl))
);
const ok = data => Response.json({ code: 200, data });
const workspace = tenantId => ({ tenantId, workspaces: [{ tenantId }] });
let client;

test.beforeEach(() => {
  globalThis.window = new EventTarget();
  pilot.setSessionToken("synthetic-session");
  client = new GovernanceApiClient();
  client.reset("A");
});
const realFetch = globalThis.fetch;
test.afterEach(() => {
  globalThis.fetch = realFetch;
  delete globalThis.window;
  pilot.setSessionToken("");
  client.reset();
});

test("research writes and downloads use the current pilot CSRF token and workspace", async () => {
  let submission;
  globalThis.fetch = async (url, init) => {
    submission = { url, ...init };
    return ok({ status: "PUBLISHED" });
  };
  await client.updateRelease("publish", 3, "独立核对");
  assert.equal(submission.url, "/api/research/v1/release/publish");
  assert.equal(submission.method, "POST");
  assert.equal(submission.credentials, "same-origin");
  assert.equal(submission.headers["Content-Type"], "application/json");
  assert.equal(submission.headers["X-LingShu-Tenant"], "A");
  assert.equal(submission.headers["X-CSRF-Token"], "synthetic-session");
  assert.deepEqual(JSON.parse(submission.body), { version: 3, comment: "独立核对" });

  pilot.setSessionToken("second-session");
  await client.reviewExport("id", "APPROVE", "同意");
  assert.equal(submission.url, "/api/research/v1/exports/id/review");
  assert.deepEqual(JSON.parse(submission.body), { decision: "APPROVE", comment: "同意" });
  await client.reviewExport("id", "REVOKE", "更换版本");
  assert.equal(submission.url, "/api/research/v1/exports/id/revoke");
  assert.deepEqual(JSON.parse(submission.body), { reason: "更换版本" });
  // JSON error/metadata must never be saved as a CSV, even on HTTP 200.
  await assert.rejects(client.download({ id: "id", format: "csv" }), /格式异常/);
  assert.equal(submission.url, "/api/research/v1/exports/id/download");
  assert.equal(submission.method, "POST");
  assert.equal(submission.headers["X-CSRF-Token"], "second-session");
  assert.deepEqual(JSON.parse(submission.body), {});
  globalThis.fetch = async () => new Response("", { headers: { "Content-Type": "text/csv" } });
  await assert.rejects(client.download({ id: "id", format: "csv" }), /文件为空/);
});

test("workspace switch aborts a delayed response and removes the previous account's data", async () => {
  globalThis.fetch = async () => ok({ ...workspace("A"), episodes: [{ episodeId: "test-A" }] });
  await client.bootstrapFromBackend();
  assert.equal(client.getEpisodesSnapshot()[0].episodeId, "test-A");
  let finish;
  globalThis.fetch = () => new Promise(resolve => { finish = resolve; });
  const pending = client.bootstrapFromBackend();
  client.reset("B");
  assert.deepEqual(client.getEpisodesSnapshot(), []);
  finish(ok({ ...workspace("A"), episodes: [{ episodeId: "too-late" }] }));
  await assert.rejects(pending, { name: "AbortError" });
  globalThis.fetch = async () => ok(workspace("A"));
  await assert.rejects(client.bootstrapFromBackend(), /无法确认当前科研库/);
  globalThis.fetch = async () => ok(workspace("B"));
  await client.bootstrapFromBackend();
  assert.equal(client.getTenantsSnapshot()[0].tenantId, "B");
  assert.deepEqual(client.getEpisodesSnapshot(), []);
});

test("expired sessions and withdrawn source records stop the research view", async () => {
  const events = [];
  for (const name of ["pilot-session-expired", "research-access-lost"]) {
    window.addEventListener(name, () => events.push(name));
  }
  globalThis.fetch = async () => Response.json({ message: "请登录" }, { status: 401 });
  await assert.rejects(client.release(), /请登录/);
  globalThis.fetch = async () => ok({ ...workspace("A"), episodes: [{ episodeId: "test-A" }] });
  await client.bootstrapFromBackend();
  globalThis.fetch = async () => Response.json({ message: "关联的单院批次已撤回" }, { status: 409 });
  await assert.rejects(client.release(), /批次已撤回/);
  assert.deepEqual(client.getEpisodesSnapshot(), []);
  client.reset("B");
  globalThis.fetch = async () => Response.json({ message: "科研库已撤回" }, { status: 403 });
  await assert.rejects(client.listDatasets(), /科研库已撤回/);
  assert.deepEqual(events, ["pilot-session-expired", "research-access-lost", "research-access-lost"]);
});

test("network errors, rejections and malformed responses cannot create fake success", async () => {
  for (const failure of [
    () => { throw new TypeError("network down"); },
    () => new Response("<html>error</html>"),
    () => Response.json({ code: 409, message: "版本冲突", data: {} }),
    () => Response.json({ code: 200, data: null }),
    () => Response.json({ message: "无权审核" }, { status: 403 }),
  ]) {
    globalThis.fetch = failure;
    await assert.rejects(client.updateRelease("publish", 1, "测试"));
    await assert.rejects(client.bootstrapFromBackend());
    assert.deepEqual(client.getEpisodesSnapshot(), []);
  }
});

test("multipart ingestion sends the selected files without overriding the browser boundary", async () => {
  let upload;
  globalThis.fetch = async (url, init) => {
    if (url.endsWith("/bootstrap?compact=1")) return ok(workspace("A"));
    upload = init;
    return ok({ batchId: "test" });
  };
  const file = new File(["id\nsynthetic"], "synthetic.csv", { type: "text/csv" });
  await client.uploadIngestionPackage([file], { packageName: "验收" });
  assert.equal(upload.method, "POST");
  assert.equal(upload.headers["Content-Type"], undefined);
  assert.equal(upload.headers["X-CSRF-Token"], "synthetic-session");
  assert.equal(upload.body.get("files").name, "synthetic.csv");
  assert.equal(JSON.parse(upload.body.get("metadata")).packageName, "验收");
});

const { parseCsvPreview } = await import(moduleUrl("../src/pages/csvPreview.ts"));

test("CSV preview preserves BOM-prefixed quoted headers, escaped quotes and embedded line breaks", () => {
  assert.deepEqual(parseCsvPreview('\uFEFF"检查,编号",备注,结论\r\n"01,02","第一行\r\n第二行""原话""",\r\n3,4,5'), {
    headers: ["检查,编号", "备注", "结论"],
    samples: ["01,02", '第一行\r\n第二行"原话"', ""],
  });
  assert.deepEqual(parseCsvPreview('a,b\n\n,""'), { headers: ["a", "b"], samples: ["", ""] });
  assert.deepEqual(parseCsvPreview("a,b\r1,2"), { headers: ["a", "b"], samples: ["1", "2"] });
  assert.deepEqual(parseCsvPreview("a,b"), { headers: ["a", "b"], samples: [] });
});

test("CSV preview never guesses a truncated record, duplicate header or shifted value", () => {
  for (const prefix of ["a,", "a,b\n", "a,b\nx,y", 'a,b\nx,"line\n', 'a,b\nx,"closed"']) {
    assert.throws(() => parseCsvPreview(prefix, true), /没有完整/);
  }
  for (const invalid of ["", "a,,c\n1,2,3", "a, a\n1,2", "a,b\n1", 'a,b\n"1,2', 'a,b\n"1"x,2', 'a,b\n1,2"']) {
    assert.throws(() => parseCsvPreview(invalid), /CSV/);
  }
  assert.deepEqual(parseCsvPreview('a,b\nx,y\nunfinished,"', true), { headers: ["a", "b"], samples: ["x", "y"] });
});

test("project directory validates tenant and clears previously loaded clinical records", async () => {
  const urls = [];
  globalThis.fetch = async url => {
    urls.push(url);
    return ok({...workspace("A"), episodes: [{episodeId:"one"}], projects: [], assets: []});
  };
  await client.bootstrapFromBackend(false);
  assert.equal(client.getEpisodesSnapshot().length, 1);
  const overview = await client.projectOverview();
  assert.deepEqual(overview.projects, []);
  assert.equal(client.getEpisodesSnapshot().length, 0);
  await client.projectOverview(true);
  assert.deepEqual(urls, ["/api/research/v1/bootstrap?compact=1","/api/research/v1/projects",
    "/api/research/v1/projects?view=versions"]);
  globalThis.fetch = async () => ok(workspace("B"));
  await assert.rejects(client.projectOverview(), /当前科研库/);
  assert.equal(client.getTenantsSnapshot()[0].tenantId, "A");
});

test("project actions send the selected account only when one was requested", async () => {
  const calls = [];
  globalThis.fetch = async (url, init) => {
    calls.push({url, ...init});
    return ok({projectId: "p"});
  };
  const body = {projectId: "p", assigneeId: "staff", token: "revision"};
  await client.projects("dispatch", body, "staff");
  await client.projects("inspect", {taskId: "t"});
  assert.equal(calls[0].method, "POST");
  assert.equal(calls[0].headers.get("X-LingShu-Tenant"), "A");
  assert.equal(calls[0].headers.get("X-CSRF-Token"), "synthetic-session");
  assert.equal(calls[0].headers.get("X-Project-Target"), "staff");
  assert.equal(calls[1].headers.get("X-Project-Target"), null);
  assert.deepEqual(JSON.parse(calls[0].body), body);
});

test("compact quality entry includes release details without loading a second catalogue", async () => {
  const urls = [];
  client.reset("A", true);
  globalThis.fetch = async url => {
    urls.push(url);
    return ok({ ...workspace("A"), releaseDetails: { version: 3 } });
  };
  assert.deepEqual(await client.bootstrapFromBackend(false), { version: 3 });
  assert.deepEqual(urls, ["/api/research/v1/qc/catalog?compact=1"]);
});

test("leaving a tab cancels its request without cancelling the next tab", async () => {
  const controller = new AbortController();
  let finish;
  globalThis.fetch = () => new Promise(resolve => { finish = resolve; });
  const old = client.data("dashboard", { view: "visits" }, controller.signal);
  controller.abort();
  finish(ok({ view: "visits" }));
  await assert.rejects(old, { name: "AbortError" });
  globalThis.fetch = async () => ok({ view: "labs" });
  assert.equal((await client.data("dashboard", { view: "labs" })).view, "labs");
});

test("a stale image cannot replace the selected series", async () => {
  const controller = new AbortController();
  let finish;
  const image = () => new Response(new Uint8Array([1]), { headers: { "Content-Type": "image/png" } });
  globalThis.fetch = () => new Promise(resolve => { finish = resolve; });
  const stale = client.oncologyFrame("one", 1, controller.signal);
  controller.abort();
  finish(image());
  await assert.rejects(stale, { name: "AbortError" });
  globalThis.fetch = async () => image();
  assert.equal((await client.oncologyFrame("two", 1)).type, "image/png");
  globalThis.fetch = async () => ok({});
  await assert.rejects(client.oncologyFrame("two", 2), /预览格式异常/);
});


test("DICOM frames are scoped to the active workspace, including after a switch", () => {
  assert.equal(client.studyDicomUrl("SR_test", 6), "/api/research/v1/oncology/frames/SR_test/6.dcm?tenantId=A");
  client.reset("B");
  assert.equal(client.studyDicomUrl("SR_test", 6), "/api/research/v1/oncology/frames/SR_test/6.dcm?tenantId=B");
});

test("only a disconnected batch summary retries once within its original session", async () => {
  const gateway = () => Response.json({message:"连接中断"}, {status:502});
  let calls = [];
  globalThis.fetch = async (url,init) => {
    calls.push([url, init.body, init.headers]);
    return calls.length===1 ? gateway() : ok({batch:"one"});
  };
  assert.equal((await client.batches("evidence",{id:"one"})).batch,"one");
  assert.equal(calls.length,2);
  assert.deepEqual(calls[0],calls[1]);

  let n=0;
  globalThis.fetch = async () => { n++; throw new TypeError("offline"); };
  await assert.rejects(client.batches("evidence",{id:"one"}), e=>e.status===0);
  assert.equal(n,2);
  for (const [op, body] of [["evidence",{view:"rows"}], ["evidence",{view:"terms"}], ["execute",{proof:"trial"}], ["change",{action:"check"}]]) {
    n=0;
    globalThis.fetch = async () => { n++; return gateway(); };
    await assert.rejects(client.batches(op,{id:"one", ...body}), e=>e.status===502);
    assert.equal(n,1);
  }
  n=0;
  globalThis.fetch = async () => { n++; client.reset("B"); return gateway(); };
  await assert.rejects(client.batches("evidence",{id:"one"}));
  assert.equal(n,1);
});
