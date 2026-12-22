import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import ts from "typescript";

// Exercise the real browser client at its HTTP boundary without a server or real patient data.
const source = readFileSync(
  new URL("../src/pilot/api.ts", import.meta.url),
  "utf8",
);
const compiled = ts.transpileModule(source, {
  compilerOptions: {
    target: ts.ScriptTarget.ES2022,
    module: ts.ModuleKind.ES2022,
  },
}).outputText;
const client = await import(
  `data:text/javascript;base64,${Buffer.from(compiled).toString("base64")}`
);
const realFetch = globalThis.fetch;
const browserEvents = [];
globalThis.window = {
  dispatchEvent: (event) => {
    browserEvents.push(event.type);
  },
  setTimeout,
};
test.afterEach(() => {
  globalThis.fetch = realFetch;
  client.setSessionToken("");
  browserEvents.length = 0;
});

test("a rejected write stays a rejected write and preserves the server reason", async () => {
  globalThis.fetch = async () =>
    new Response(
      JSON.stringify({
        code: 403,
        message: "申请人不能审核自己的申请",
        data: null,
      }),
      { status: 403 },
    );
  await assert.rejects(
    client.post("/exports/x/review", { decision: "APPROVE" }),
    (error) =>
      error.status === 403 && error.message === "申请人不能审核自己的申请",
  );
});
test("a network failure cannot manufacture a successful upload", async () => {
  globalThis.fetch = async () => {
    throw new TypeError("network down");
  };
  await assert.rejects(
    client.post("/batches/a/process", { mapping: {} }),
    /无法连接服务/,
  );
});
test("nonzero business codes and invalid envelopes cannot masquerade as success", async () => {
  for (const body of [
    { code: 409, message: "数据版本已变化", data: {} },
    null,
    { code: 0 },
  ]) {
    globalThis.fetch = async () =>
      new Response(JSON.stringify(body), { status: 200 });
    await assert.rejects(client.get("/batches"));
  }
});
test("write requests attach in-memory CSRF and same-origin cookies", async () => {
  client.setSessionToken("test-csrf");
  globalThis.fetch = async (url, options) => {
    assert.equal(url, "/api/pilot/v1/batches/b/review");
    assert.equal(options.credentials, "same-origin");
    assert.equal(options.headers.get("X-CSRF-Token"), "test-csrf");
    assert.equal(options.headers.get("Content-Type"), "application/json");
    assert.equal(JSON.parse(options.body).decision, "APPROVE");
    return new Response(
      JSON.stringify({ code: 0, data: { status: "PUBLISHED" } }),
    );
  };
  assert.equal(
    (await client.post("/batches/b/review", { decision: "APPROVE" })).status,
    "PUBLISHED",
  );
});
test("multipart uploads leave the content-type boundary to the browser", async () => {
  const form = new FormData();
  form.set("name", "synthetic");
  client.setSessionToken("csrf");
  globalThis.fetch = async (_, options) => {
    assert.equal(options.headers.has("Content-Type"), false);
    assert.equal(options.headers.get("X-CSRF-Token"), "csrf");
    assert.equal(options.body, form);
    return new Response(JSON.stringify({ code: 0, data: { id: "batch" } }));
  };
  await client.request("/batches", { method: "POST", body: form });
});
test("expired sessions notify the shell, while an ordinary login failure does not", async () => {
  globalThis.fetch = async () =>
    new Response(JSON.stringify({ code: 401, message: "请登录", data: null }), {
      status: 401,
    });
  await assert.rejects(
    client.post("/auth/login", { username: "a", password: "x" }),
  );
  assert.deepEqual(browserEvents, []);
  await assert.rejects(client.get("/records"));
  assert.deepEqual(browserEvents, ["pilot-session-expired"]);
});
test("a denied download surfaces the reason and creates no download artifact", async () => {
  client.setSessionToken("download-csrf");
  globalThis.fetch = async (_, options) => {
    assert.equal(options.credentials, "same-origin");
    assert.equal(options.headers["X-CSRF-Token"], "download-csrf");
    return new Response(
      JSON.stringify({ code: 403, message: "下载次数已用完", data: null }),
      { status: 403 },
    );
  };
  await assert.rejects(client.downloadExport("request"), /下载次数已用完/);
});
test("a successful HTTP response that is not CSV cannot become a downloaded file", async () => {
  globalThis.fetch = async () =>
    new Response("<html>not a file</html>", {
      status: 200,
      headers: { "content-type": "text/html" },
    });
  await assert.rejects(client.downloadExport("request"), /未返回 CSV 文件/);
});
test("caller cancellation remains an AbortError rather than a fabricated result", async () => {
  globalThis.fetch = async () => {
    throw new DOMException("cancelled", "AbortError");
  };
  await assert.rejects(
    client.get("/records"),
    (error) => error.name === "AbortError",
  );
});
