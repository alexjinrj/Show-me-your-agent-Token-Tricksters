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
      get textContent() {
        if (this.children.length === 0) return this._ownText;
        return this.children.map((c) => c.textContent ?? "").join("");
      },
      set textContent(value) {
        this._ownText = String(value ?? "");
        this.children = [];
      },
      classList: { toggle() {}, remove() {} },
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

test("assistant renders Markdown safely without HTML/XSS execution and preserves evidence links", async () => {
  const bodies = [];
  const app = harness(async (url, options) => {
    assert.equal(url, "/api/assistant");
    bodies.push(JSON.parse(options.body));
    return {
      ok: true,
      json: async () => ({
        reply: [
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
        ].join("\n"),
        status: "completed",
        snapshot_id: "snap-1234567890",
        conversation_id: "conversation-1",
        agent_run_id: "run-1",
        evidence: [
          {
            tool_call_id: "evidence-abcdef12",
            tool_name: "get_actual_state_summary",
            status: "ok",
            state_type: "actual",
            data: { sales_order_count: 12, backlog_count: 2 },
          },
          {
            tool_call_id: "evidence-order-1",
            tool_name: "trace_business_object",
            status: "ok",
            state_type: "actual",
            data: { order_number: "SO-2026-011", current_node_id: "allocate_inventory" },
          },
        ],
      }),
    };
  });

  for (const message of ["first", "follow-up"]) {
    app.get("chat-input").value = message;
    await app.send();
    assert.equal(app.get("button").disabled, false);
  }
  assert.equal(bodies[0].conversation_id, null);
  assert.equal(bodies[1].conversation_id, "conversation-1");

  const assistantMsg = app.get("chat-log").children[1];
  assert.equal(assistantMsg.dataset.status, "completed");
  assert.equal(collectByTag(assistantMsg, "h3")[0].textContent, "Summary");
  assert.equal(collectByTag(assistantMsg, "strong")[0].textContent, "12 orders");
  assert.equal(collectByTag(assistantMsg, "code")[0].textContent, "2");
  assert.equal(collectByTag(assistantMsg, "table").length, 1);
  assert.match(assistantMsg.textContent, /<script>not executable<\/script>/);
  const links = collectByTag(assistantMsg, "a");
  assert.equal(links.length, 1);
  assert.equal(links[0].href, "https://example.com/docs");

  const evidencePanel = app.get("chat-log").children[2];
  assert.match(evidencePanel.textContent, /Evidence · 2 references/);
  assert.match(evidencePanel.textContent, /Orders: 12 total, 2 in backlog/);
  assert.match(evidencePanel.textContent, /View Sales Orders →/);
  assert.match(evidencePanel.textContent, /Trace SO-2026-011 →/);
  assert.match(evidencePanel.textContent, /Raw audit JSON/);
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
          tool_name: "search_public_events",
          status: "ok",
          data: {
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
