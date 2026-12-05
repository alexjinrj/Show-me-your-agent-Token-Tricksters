const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const test = require("node:test");

function createOpsHarness(fetchImpl, initialHash = "#operations") {
  function node(tag = "div") {
    const el = {
      tagName: tag.toUpperCase(),
      id: "",
      children: [],
      value: "",
      disabled: false,
      hidden: false,
      open: false,
      dataset: {},
      attributes: {},
      style: { setProperty() {} },
      _ownText: "",
      listeners: {},
      setAttribute(name, value) {
        this.attributes[name] = value;
      },
      removeAttribute(name) {
        delete this.attributes[name];
      },
      addEventListener(event, callback) {
        this.listeners[event] = callback;
      },
      click() {
        if (this.listeners.click) {
          this.listeners.click({ stopPropagation() {}, preventDefault() {}, target: this });
        }
      },
      appendChild(child) {
        this.children.push(child);
        return child;
      },
      insertBefore(newNode, refNode) {
        const idx = this.children.indexOf(refNode);
        if (idx === -1) this.children.push(newNode);
        else this.children.splice(idx, 0, newNode);
      },
      get innerHTML() {
        return this.textContent;
      },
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
        add(...cs) {
          cs.filter(Boolean).forEach((c) => this._classes.add(c));
        },
        toggle(c, force) {
          if (force === undefined) {
            if (this._classes.has(c)) this._classes.delete(c);
            else this._classes.add(c);
          } else if (force) this._classes.add(c);
          else this._classes.delete(c);
        },
        remove(c) {
          this._classes.delete(c);
        },
        contains(c) {
          return this._classes.has(c);
        },
      },
    };
    Object.defineProperty(el, "className", {
      get() {
        return Array.from(el.classList._classes).join(" ");
      },
      set(val) {
        el.classList._classes = new Set(String(val || "").split(/\s+/).filter(Boolean));
      },
    });
    return el;
  }

  const elements = new Map();
  const get = (id) => {
    if (!elements.has(id)) {
      const n = node();
      n.id = id;
      elements.set(id, n);
    }
    return elements.get(id);
  };

  // Pre-seed mode buttons and page sections for selector queries.
  const modeActual = get("ops-mode-actual");
  modeActual.dataset.opsMode = "actual";
  const modeWhatIf = get("ops-mode-whatif");
  modeWhatIf.dataset.opsMode = "whatif";

  const pages = ["overview", "operations", "assistant"].map((name) => {
    const p = node("section");
    p.dataset.page = name;
    return p;
  });

  const navBtns = ["overview", "operations", "assistant"].map((name) => {
    const b = node("button");
    b.dataset.pageTarget = name;
    return b;
  });

  const sandbox = vm.createContext({
    fetch: fetchImpl,
    console,
    URL,
    TextDecoder,
    TextEncoder,
    window: {
      location: { hash: initialHash },
      history: { replaceState() {} },
      addEventListener() {},
      setInterval: () => 1,
      clearInterval() {},
    },
    document: {
      getElementById: get,
      querySelector: (sel) => {
        if (sel === ".ops-workspace-body") return get("__ops-workspace-body");
        if (sel === ".app-main") return get("__app-main");
        return get("__query_fallback");
      },
      querySelectorAll: (sel) => {
        if (sel === "[data-ops-mode]") return [modeActual, modeWhatIf];
        if (sel === "[data-page]") return pages;
        if (sel === "[data-page-target]") return navBtns;
        return [];
      },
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
  return {
    sandbox,
    get,
    modeActual,
    modeWhatIf,
    pages,
    setModel(model) {
      sandbox.__model = model;
      vm.runInContext("state.operationModel = __model", sandbox);
    },
    getState(expr) {
      return vm.runInContext(`state.${expr}`, sandbox);
    },
  };
}

function findNodes(root, predicate) {
  const out = [];
  if (predicate(root)) out.push(root);
  for (const child of root.children || []) {
    out.push(...findNodes(child, predicate));
  }
  return out;
}

const SAMPLE_OPERATION_MODEL = {
  schema_version: "operation-model-v1",
  snapshot_id: "f4a2bb35-0000-0000-0000-000000000001",
  as_of_time: "2026-09-12T23:59:00+08:00",
  summary: {
    total_objects: 3,
    active_in_queues: 3,
    blocked_objects: 1,
    completed_objects: 0,
    total_queued_work_hours: "2.50",
    total_queued_value_sgd: "350.00",
    top_bottleneck: "order_to_cash.allocate_inventory",
  },
  lanes: [
    {
      process_id: "order_to_cash",
      label: "Order to Cash",
      active_in_queues: 2,
      completed_count: 0,
      blocked_count: 1,
      queues: [
        {
          process_id: "order_to_cash",
          node_id: "receive_order",
          label: "Receive Order",
          step_index: 0,
          resource_type: "sales_staff",
          capacity_units: "3",
          queue_depth: 0,
          blocked_count: 0,
          passed_count: 2,
          completed_count: 0,
          workload_status: "flowing",
          has_stock_gate: false,
          touches_inventory: false,
          duration_label: "0.5h fixed",
          next: [{ target: "allocate_inventory", conditions: [] }],
          operations: [],
          financial_effects: [],
        },
        {
          process_id: "order_to_cash",
          node_id: "allocate_inventory",
          label: "Allocate Inventory",
          step_index: 1,
          resource_type: "warehouse_staff",
          capacity_units: "2",
          queue_depth: 1,
          blocked_count: 1,
          passed_count: 1,
          completed_count: 0,
          workload_status: "blocked",
          has_stock_gate: true,
          touches_inventory: true,
          duration_label: "0.25h fixed",
          estimated_drain_hours: "0.13",
          next: [{ target: "ship_goods", conditions: [] }],
          operations: [{ operation: "decrease", target: "inventory.quantity_available", wait_if_insufficient: true }],
          financial_effects: [],
        },
        {
          process_id: "order_to_cash",
          node_id: "ship_goods",
          label: "Ship Goods",
          step_index: 2,
          resource_type: "warehouse_staff",
          capacity_units: "2",
          queue_depth: 1,
          blocked_count: 0,
          passed_count: 0,
          completed_count: 0,
          workload_status: "bottleneck",
          has_stock_gate: false,
          touches_inventory: true,
          duration_label: "0.5h fixed",
          estimated_drain_hours: "4.50",
          next: [],
          operations: [],
          financial_effects: [{ event: "goods_shipped", debit_account: "cost_of_goods_sold", credit_account: "inventory" }],
        },
      ],
    },
    {
      process_id: "procure_to_pay",
      label: "Procure to Pay",
      active_in_queues: 1,
      completed_count: 0,
      blocked_count: 0,
      queues: [
        {
          process_id: "procure_to_pay",
          node_id: "wait_for_supplier_delivery",
          label: "Wait for Supplier Delivery",
          step_index: 0,
          resource_type: null,
          capacity_units: "0",
          queue_depth: 1,
          blocked_count: 0,
          passed_count: 0,
          completed_count: 0,
          workload_status: "active",
          has_stock_gate: false,
          touches_inventory: false,
          duration_label: "until subject.due_at",
          next: [],
          operations: [],
          financial_effects: [],
        },
      ],
    },
  ],
  resource_pools: [
    {
      resource_type: "warehouse_staff",
      capacity_units: "2",
      assigned_nodes: ["order_to_cash.allocate_inventory", "order_to_cash.ship_goods"],
      queued_objects: 2,
      blocked_objects: 1,
      queued_work_hours: "1.50",
      estimated_drain_hours: "0.75",
    },
  ],
  inventory_pool: [
    {
      sku: "TI-M267",
      item_name: "M267 Tire",
      on_hand: "2",
      queued_o2c_demand: "10",
      net_after_queue: "-8",
      incoming_p2p_qty: "20",
      linked_pos: ["PO-101"],
      status: "shortage",
    },
  ],
  objects: [
    {
      object_number: "SO-101",
      object_type: "sales_order",
      process_id: "order_to_cash",
      current_node_id: "allocate_inventory",
      status: "backlog",
      completed: false,
      party_name: "Acme Bike",
      sku: "TI-M267",
      quantity: "10",
      amount: "180.00",
      blocking_reason: "Stock gate shortfall on TI-M267",
      linked_pos: ["PO-101"],
    },
    {
      object_number: "SO-102",
      object_type: "sales_order",
      process_id: "order_to_cash",
      current_node_id: "ship_goods",
      status: "open",
      completed: false,
      party_name: "Metro Cycles",
      sku: "TI-M267",
      quantity: "2",
      amount: "170.00",
      blocking_reason: null,
      linked_pos: [],
    },
    {
      object_number: "PO-101",
      object_type: "purchase_order",
      process_id: "procure_to_pay",
      current_node_id: "wait_for_supplier_delivery",
      status: "ordered",
      completed: false,
      party_name: "Tire Co",
      sku: "TI-M267",
      quantity: "20",
      amount: "100.00",
      blocking_reason: null,
      linked_pos: [],
    },
  ],
};

test("flow nodes map workload_status classes, top_bottleneck, and open node drawer with filtered orders", () => {
  const app = createOpsHarness(async () => ({ ok: true, json: async () => ({}) }));
  app.setModel(SAMPLE_OPERATION_MODEL);
  vm.runInContext("renderOperationsMap()", app.sandbox);

  const o2c = app.get("ops-lane-o2c");
  const allocNode = findNodes(o2c, (n) => n.dataset?.nodeId === "allocate_inventory")[0];
  const shipNode = findNodes(o2c, (n) => n.dataset?.nodeId === "ship_goods")[0];
  const receiveNode = findNodes(o2c, (n) => n.dataset?.nodeId === "receive_order")[0];

  assert.ok(allocNode.classList.contains("status-blocked"));
  assert.ok(allocNode.classList.contains("top-bottleneck"));
  assert.ok(shipNode.classList.contains("status-bottleneck"));
  assert.ok(receiveNode.classList.contains("status-flowing"));

  allocNode.click();
  assert.equal(app.get("ops-inspector-drawer").hidden, false);
  assert.equal(app.get("ops-drawer-title").textContent, "Allocate Inventory");
  const drawerText = app.get("ops-drawer-body").textContent;
  assert.match(drawerText, /SO-101/);
  assert.match(drawerText, /Stock gate shortfall on TI-M267/);
  assert.ok(!drawerText.includes("SO-102"));
});

test("What-if pool +1 stepper sends session, fork, event, compare and renders node a -> b diff", async () => {
  const calls = [];
  const app = createOpsHarness(async (url, opts) => {
    const body = opts?.body ? JSON.parse(opts.body) : null;
    calls.push({ url, method: opts?.method || "GET", body });
    if (url === "/api/sessions") {
      return { ok: true, json: async () => ({ simulation_session_id: "base-sess-1" }) };
    }
    if (url === "/api/sessions/base-sess-1/fork") {
      return { ok: true, json: async () => ({ simulation_session_id: "alt-sess-1" }) };
    }
    if (url === "/api/sessions/alt-sess-1/events") {
      return { ok: true, json: async () => ({ simulation_session_id: "alt-sess-1" }) };
    }
    if (url === "/api/compare") {
      return {
        ok: true,
        json: async () => ({
          baseline: {
            simulation_run_id: "run-base",
            actual_state_unchanged: true,
            node_timeline: [
              { day: 0, nodes: { "order_to_cash.ship_goods": { queued: 10, blocked: 0 } }, pools: { warehouse_staff: { capacity: 2, busy: 0 } } },
              { day: 1, nodes: { "order_to_cash.ship_goods": { queued: 8, blocked: 0 } }, pools: { warehouse_staff: { capacity: 2, busy: 2 } } },
            ],
          },
          alternative: {
            simulation_run_id: "run-alt",
            actual_state_unchanged: true,
            node_timeline: [
              { day: 0, nodes: { "order_to_cash.ship_goods": { queued: 10, blocked: 0 } }, pools: { warehouse_staff: { capacity: 3, busy: 0 } } },
              { day: 1, nodes: { "order_to_cash.ship_goods": { queued: 3, blocked: 0 } }, pools: { warehouse_staff: { capacity: 3, busy: 2 } } },
            ],
          },
          comparison: {
            ending_backlog: { baseline: "8", alternative: "3", difference: "-5" },
            fulfilment_rate: { baseline: "0.50", alternative: "0.85", difference: "0.35" },
            average_waiting_hours: { baseline: "12.0", alternative: "6.0", difference: "-6.0" },
            stockout_count: { baseline: "1", alternative: "1", difference: "0" },
            gross_profit: { baseline: "100", alternative: "250", difference: "150" },
            ending_cash: { baseline: "500", alternative: "650", difference: "150" },
            minimum_cash: { baseline: "400", alternative: "450", difference: "50" },
          },
        }),
      };
    }
    return { ok: true, json: async () => ({}) };
  });

  app.setModel(SAMPLE_OPERATION_MODEL);
  vm.runInContext("setOperationsMode('whatif')", app.sandbox);
  assert.equal(app.get("whatif-bar").hidden, false);

  const poolsContainer = app.get("ops-resource-pools");
  const plusBtn = findNodes(poolsContainer, (n) => n.tagName === "BUTTON" && n.textContent === "+")[0];
  assert.ok(plusBtn, "Expected + stepper button on resource pool");
  plusBtn.click();

  assert.match(app.get("whatif-change-chips").textContent, /Warehouse Staff \+1/);

  app.get("whatif-horizon").value = "1";
  await vm.runInContext("runWhatIfComparison()", app.sandbox);

  const eventCall = calls.find((c) => c.url === "/api/sessions/alt-sess-1/events");
  assert.deepEqual(eventCall.body, {
    event_type: "resource_capacity_changed",
    effective_day: "0",
    resource_type: "warehouse_staff",
    capacity_delta: 1,
  });
  const compareCall = calls.find((c) => c.url === "/api/compare");
  assert.equal(compareCall.body.baseline.session_id, "base-sess-1");
  assert.equal(compareCall.body.alternative.session_id, "alt-sess-1");

  const shipNode = findNodes(app.get("ops-lane-o2c"), (n) => n.dataset?.nodeId === "ship_goods")[0];
  assert.match(shipNode.textContent, /8 → 3 ▼5/);
  assert.equal(app.get("whatif-zero-impact").hidden, true);

  // Scrubbing timeline back to Day 0 updates node numbers to Day 0 snapshot.
  vm.runInContext("applyPlaybackFrame(0)", app.sandbox);
  const shipDay0 = findNodes(app.get("ops-lane-o2c"), (n) => n.dataset?.nodeId === "ship_goods")[0];
  assert.match(shipDay0.textContent, /10 → 10 —/);
});

test("all-zero comparison displays no-impact notice with bottleneck hint", async () => {
  const app = createOpsHarness(async (url) => {
    if (url === "/api/sessions") return { ok: true, json: async () => ({ simulation_session_id: "b1" }) };
    if (url === "/api/sessions/b1/fork") return { ok: true, json: async () => ({ simulation_session_id: "a1" }) };
    if (url === "/api/compare") {
      return {
        ok: true,
        json: async () => ({
          baseline: {
            simulation_run_id: "r1",
            actual_state_unchanged: true,
            node_timeline: [{ day: 0, nodes: { "order_to_cash.allocate_inventory": { queued: 1, blocked: 1 } }, pools: {} }],
          },
          alternative: {
            simulation_run_id: "r2",
            actual_state_unchanged: true,
            node_timeline: [{ day: 0, nodes: { "order_to_cash.allocate_inventory": { queued: 1, blocked: 1 } }, pools: {} }],
          },
          comparison: {
            ending_backlog: { baseline: "1", alternative: "1", difference: "0" },
            gross_profit: { baseline: "0", alternative: "0", difference: "0" },
          },
        }),
      };
    }
    return { ok: true, json: async () => ({}) };
  });

  app.setModel(SAMPLE_OPERATION_MODEL);
  vm.runInContext("setOperationsMode('whatif')", app.sandbox);
  await vm.runInContext("runWhatIfComparison()", app.sandbox);

  const notice = app.get("whatif-zero-impact");
  assert.equal(notice.hidden, false);
  assert.match(notice.textContent, /No measurable impact/);
  assert.match(notice.textContent, /stock shortages/);
});

test("legacy #simulation hash routes to Operations page in What-if mode", () => {
  const app = createOpsHarness(async () => ({ ok: true, json: async () => ({}) }), "#simulation");
  vm.runInContext("initFunctionNavigation()", app.sandbox);

  const opsPage = app.pages.find((p) => p.dataset.page === "operations");
  assert.equal(opsPage.hidden, false);
  assert.equal(app.getState("opsMode"), "whatif");
  assert.equal(app.get("whatif-bar").hidden, false);
});

test("AI simulation assumptions of every lever type pre-fill What-if changes and request bodies", () => {
  const app = createOpsHarness(async () => ({ ok: true, json: async () => ({}) }));
  const assumptions = [
    { type: "staff", resource_type: "warehouse_staff", delta: 1, day: 0 },
    { type: "step_duration", process_id: "order_to_cash", step: "pick_and_pack", hours: "4", day: 2 },
    { type: "process_parameter", process_id: "order_to_cash", parameter: "customer_payment_delay_hours", value: "72", day: 0 },
    { type: "supplier_delivery", days: -3, purchase_order: "PO-1" },
    { type: "stock_arrival", sku: "SKU-1", quantity: "10", day: 1 },
    { type: "new_order", sku: "SKU-1", quantity: "2", unit_price: "18", priority: 1, day: 3 },
  ];
  app.sandbox.__assumptions = assumptions;
  const bodies = JSON.parse(
    vm.runInContext(
      "JSON.stringify(evidenceAssumptionsToChanges(__assumptions).map(toEventRequestPayload))",
      app.sandbox
    )
  );
  assert.deepEqual(
    bodies.map((b) => b.event_type),
    [
      "resource_capacity_changed",
      "activity_duration_changed",
      "process_parameter_changed",
      "supplier_delivery_delayed",
      "inventory_replenishment",
      "order_arrival",
    ]
  );
  assert.deepEqual(bodies[1], {
    event_type: "activity_duration_changed",
    effective_day: "2",
    process_id: "order_to_cash",
    activity_id: "pick_and_pack",
    hours: "4",
  });
  assert.deepEqual(bodies[2], {
    event_type: "process_parameter_changed",
    effective_day: "0",
    process_id: "order_to_cash",
    parameter: "customer_payment_delay_hours",
    value: "72",
  });
  assert.equal(bodies[3].days_delta, "-3");
  assert.equal(bodies[3].purchase_order_number, "PO-1");
  assert.equal(bodies[5].unit_price, "18");
});
