const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const test = require("node:test");

function harness(fetch) {
  function node(tag = "div") {
    return {
      tagName: tag.toUpperCase(),
      children: [],
      value: "",
      disabled: false,
      dataset: {},
      attributes: {},
      _ownText: "",
      listeners: {},
      setAttribute(name, value) { this.attributes[name] = value; },
      removeAttribute(name) { delete this.attributes[name]; },
      addEventListener(event, callback) { this.listeners[event] = callback; },
      appendChild(child) { this.children.push(child); },
      insertBefore(newNode, refNode) {
        const idx = this.children.indexOf(refNode);
        if (idx === -1) this.children.push(newNode);
        else this.children.splice(idx, 0, newNode);
      },
      get innerHTML() { return this.textContent; },
      set innerHTML(value) {
        if (!value) {
          this.children = [];
          this._ownText = "";
        }
      },
      get textContent() {
        if (this.children.length === 0) return this._ownText;
        return this.children.map((c) => c.textContent ?? "").join("");
      },
      set textContent(value) {
        this._ownText = String(value ?? "");
        this.children = [];
      },
      classList: {
        _classes: new Set(),
        add(c) { this._classes.add(c); },
        toggle(c, force) {
          if (force === undefined) {
            if (this._classes.has(c)) this._classes.delete(c);
            else this._classes.add(c);
          } else if (force) this._classes.add(c);
          else this._classes.delete(c);
        },
        remove(c) { this._classes.delete(c); },
        contains(c) { return this._classes.has(c); },
      },
    };
  }
  const elements = new Map();
  const get = (id) => {
    if (!elements.has(id)) elements.set(id, node());
    return elements.get(id);
  };
  const sandbox = vm.createContext({
    fetch,
    console,
    URL,
    TextDecoder,
    TextEncoder,
    window: {
      location: { hash: "#assistant" },
      history: { replaceState() {} },
    },
    document: {
      getElementById: get,
      querySelector: () => get("button"),
      querySelectorAll: () => [],
      createElement: (tag) => node(tag),
      createTextNode: (text) => {
        const t = node("#text");
        t.textContent = text;
        return t;
      },
      addEventListener() {},
    },
  });
  vm.runInContext(fs.readFileSync(path.join(__dirname, "../../frontend/app.js"), "utf8"), sandbox);
  return { sandbox, get, send: () => vm.runInContext("sendChat({preventDefault() {}})", sandbox) };
}

function collectByTag(root, tag) {
  const out = [];
  if (root.tagName === tag.toUpperCase()) out.push(root);
  for (const child of root.children || []) out.push(...collectByTag(child, tag));
  return out;
}

test("assistant streams live tool calls and Markdown safely without HTML/XSS execution", async () => {
  const bodies = [];
  const urls = [];
  const encoder = new TextEncoder();
  const app = harness(async (url, options) => {
    urls.push(url);
    bodies.push(JSON.parse(options.body));
    const replyText = [
      "### Summary",
      "",
      "Total **12 orders**, with `2` blocked; <script>not executable</script>",
      "",
      "- See [Safe Docs](https://example.com/docs)",
      "- Ignore [Bad Link](javascript:alert(1))",
      "",
      "| SKU | Gap |",
      "| --- | --- |",
      "| HP-ANC | 8 |",
    ].join("\n");
    const sseFrames = [
      { type: "status", stage: "thinking", round: 1 },
      { type: "tool_start", round: 1, call_id: "c1", tool_name: "get_actual_state_summary", arguments: { snapshot_id: "snap-1" } },
      { type: "tool_result", round: 1, call_id: "c1", tool_name: "get_actual_state_summary", status: "ok", state_type: "actual" },
      { type: "status", stage: "thinking", round: 2 },
      { type: "token", round: 2, delta: "### Summary\n\nTotal **12 orders**" },
      { type: "token", round: 2, delta: replyText.slice("### Summary\n\nTotal **12 orders**".length) },
      {
        type: "done",
        payload: {
          reply: replyText,
          status: "completed",
          snapshot_id: "snap-1234567890",
          conversation_id: "conversation-1",
          agent_run_id: "run-1",
          evidence: [
            {
              tool_call_id: "evidence-abcdef12",
              tool_name: "inspect_snapshot",
              status: "ok",
              state_type: "actual",
              data: { summary: { sales_order_count: 12, backlog_count: 2 } },
            },
            {
              tool_call_id: "evidence-order-1",
              tool_name: "query_snapshot_records",
              status: "ok",
              state_type: "actual",
              data: {
                table: "sales_orders",
                matched_count: 1,
                returned_count: 1,
                records: [{ object_number: "SO-2026-011" }],
              },
            },
          ],
        },
      },
    ];
    let idx = 0;
    return {
      ok: true,
      headers: { get: () => "text/event-stream" },
      body: {
        getReader() {
          return {
            async read() {
              if (idx >= sseFrames.length) return { done: true, value: undefined };
              const chunk = `event: ${sseFrames[idx].type}\ndata: ${JSON.stringify(sseFrames[idx])}\n\n`;
              idx += 1;
              return { done: false, value: encoder.encode(chunk) };
            },
          };
        },
      },
    };
  });

  for (const message of ["first", "follow-up"]) {
    app.get("chat-input").value = message;
    await app.send();
    assert.equal(app.get("button").disabled, false);
  }
  assert.equal(urls[0], "/api/assistant/stream");
  assert.equal(bodies[0].conversation_id, null);
  assert.equal(bodies[1].conversation_id, "conversation-1");

  const toolBox = app.get("chat-log").children[1];
  assert.match(toolBox.textContent, /Called 1 tool/);
  assert.match(toolBox.textContent, /Get Actual State Summary/);

  const assistantMsg = app.get("chat-log").children[2];
  assert.equal(assistantMsg.dataset.status, "completed");
  assert.equal(assistantMsg.classList.contains("streaming"), false);
  assert.equal(collectByTag(assistantMsg, "h3")[0].textContent, "Summary");
  assert.equal(collectByTag(assistantMsg, "strong")[0].textContent, "12 orders");
  assert.equal(collectByTag(assistantMsg, "code")[0].textContent, "2");
  assert.equal(collectByTag(assistantMsg, "table").length, 1);
  assert.match(assistantMsg.textContent, /<script>not executable<\/script>/);
  const links = collectByTag(assistantMsg, "a");
  assert.equal(links.length, 1);
  assert.equal(links[0].href, "https://example.com/docs");

  const evidencePanel = app.get("chat-log").children[3];
  assert.match(evidencePanel.textContent, /Evidence · 2 references/);
  assert.match(evidencePanel.textContent, /Orders: 12 total, 2 in backlog/);
  assert.match(evidencePanel.textContent, /View Sales Orders →/);
  assert.match(evidencePanel.textContent, /Trace SO-2026-011 →/);
  assert.match(evidencePanel.textContent, /Raw audit JSON/);
});

test("stream_reset clears partial primary output before rendering fallback reply", async () => {
  const encoder = new TextEncoder();
  const frames = [
    { type: "status", stage: "thinking", round: 1 },
    { type: "token", round: 1, delta: "Half-baked primary..." },
    { type: "stream_reset", reason: "fallback_retry", round: 1 },
    { type: "token", round: 1, delta: "Clean fallback answer." },
    {
      type: "done",
      payload: {
        reply: "Clean fallback answer.",
        status: "completed",
        snapshot_id: "snap-fb",
        conversation_id: "conv-fb",
        agent_run_id: "run-fb",
        evidence: [
          {
            tool_call_id: "sim-1",
            tool_name: "run_what_if_simulation",
            status: "ok",
            state_type: "simulated",
            data: {
              verdict: "material_change",
              comparison: { ending_backlog: { baseline: "10", alternative: "3" } },
            },
          },
        ],
      },
    },
  ];
  let idx = 0;
  const app = harness(async () => ({
    ok: true,
    headers: { get: () => "text/event-stream" },
    body: {
      getReader() {
        return {
          async read() {
            if (idx >= frames.length) return { done: true, value: undefined };
            const chunk = `event: ${frames[idx].type}\ndata: ${JSON.stringify(frames[idx])}\n\n`;
            idx += 1;
            return { done: false, value: encoder.encode(chunk) };
          },
        };
      },
    },
  }));
  app.get("chat-input").value = "Run fallback test";
  await app.send();
  const assistantMsg = app.get("chat-log").children[1];
  assert.equal(assistantMsg.textContent, "Clean fallback answer.");
  assert.ok(!assistantMsg.textContent.includes("Half-baked primary"));
  const evidencePanel = app.get("chat-log").children[2];
  assert.match(evidencePanel.textContent, /Backlog: 10 -> 3/);
  assert.match(evidencePanel.textContent, /Open Scenario Lab →/);
});

test("assistant starter fills the composer without submitting a request", () => {
  let requestCount = 0;
  const app = harness(async () => { requestCount += 1; });
  vm.runInContext("fillAssistantPrompt('Which inventory items need review?')", app.sandbox);
  assert.equal(app.get("chat-input").value, "Which inventory items need review?");
  assert.equal(requestCount, 0);
});

test("assistant failure unlocks chat and exposes a visible error", async () => {
  const app = harness(async () => ({ ok: false, status: 409, text: async () => "busy" }));
  app.get("chat-input").value = "hello";
  await assert.rejects(app.send(), /409: busy/);
  assert.equal(app.get("button").disabled, false);
  assert.equal(vm.runInContext("state.chatBusy", app.sandbox), false);
  assert.match(app.get("chat-log").children[1].textContent, /Request failed/);
});

test("external evidence links are safe and visibly distinct", async () => {
  const app = harness(async () => ({
    ok: true,
    json: async () => ({
      reply: "Possible event correlation",
      status: "completed",
      agent_run_id: "run-ext",
      evidence: [
        {
          tool_call_id: "ext-1234",
          tool_name: "web_search",
          status: "ok",
          state_type: "external",
          data: {
            query: "orders rise",
            sources: [
              { title: "<img onerror=alert(1)>", url: "https://example.com/source" },
              { title: "Unsafe", url: "javascript:alert(1)" },
            ],
          },
        },
      ],
    }),
  }));
  app.get("chat-input").value = "Why did orders rise?";
  await app.send();
  const evidencePanel = app.get("chat-log").children[2];
  const anchors = collectByTag(evidencePanel, "a");
  const webLink = anchors.find((a) => a.href === "https://example.com/source");
  assert.ok(webLink);
  assert.equal(webLink.textContent, "<img onerror=alert(1)>");
  assert.equal(webLink.rel, "noopener noreferrer");
  assert.ok(!anchors.some((a) => String(a.href).startsWith("javascript:")));
});

test("refreshAssistantStatus displays connected, fallback, and error states", async () => {
  let payload = {
    enabled: true,
    model: "gpt-4o-mini",
    fallback_model: "gpt-4o",
    health: { status: "connected", latency_ms: 42 },
  };
  const urls = [];
  const app = harness(async (url) => {
    urls.push(url);
    return { ok: true, json: async () => payload };
  });
  await vm.runInContext("refreshAssistantStatus(true)", app.sandbox);
  assert.equal(urls[0], "/api/assistant/status?verify=true");
  assert.match(app.get("assistant-badge").textContent, /connected \(42ms\)/);

  payload = {
    enabled: true,
    model: "gpt-4o-mini",
    fallback_model: "gpt-4o",
    health: { status: "degraded_fallback", fallback_model: "gpt-4o", error: "primary 503" },
  };
  await vm.runInContext("refreshAssistantStatus(false)", app.sandbox);
  assert.equal(app.get("assistant-badge").textContent, "fallback: gpt-4o");
});
