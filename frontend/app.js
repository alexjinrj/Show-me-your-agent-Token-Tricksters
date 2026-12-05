"use strict";

// Business Coordinator demo SPA. Vanilla JS, no build step. All numeric values
// arrive as strings (Decimal) from the API and are displayed verbatim.

const state = {
  sessionId: null,
  conversationId: null,
  chatBusy: false,
  events: [],
  processes: [],
  operationModel: null,
  tracedObjectNumber: null,
  dataTables: [],
  dataSchemas: null,
  activeTableId: "sales_orders",
  tableSearch: "",
  tableFilter: "",
  tableSortKey: null,
  tableSortDir: "asc",
  tablePage: 1,
  tablePageSize: "15",
  biView: "both",
  nodeObjects: {},
  resourceCapacities: {},
  selectedProcessId: null,
  selectedNodeId: null,
  editingRowKey: null,
  editingTableId: null,
  lastRun: null,
  baselineSessionId: null,
  baselineRunId: null,
  playback: { timer: null, index: 0, trace: [], hours: [] },
};

async function api(path, options) {
  const requestOptions = options || {};
  const response = await fetch(path, {
    ...requestOptions,
    headers: { "Content-Type": "application/json", ...(requestOptions.headers || {}) },
  });
  if (!response.ok) {
    const detail = await response.text();
    throw new Error(`${response.status}: ${detail}`);
  }
  return response.json();
}

function setStatus(message, isError = false) {
  const status = document.getElementById("status-message");
  status.textContent = message;
  status.classList.toggle("error", isError);
}

async function runAction(message, action) {
  setStatus(message);
  try {
    await action();
    setStatus("");
  } catch (error) {
    setStatus(`Error: ${error.message}`, true);
  }
}

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

// ---- OOP Process Operation Model (Queues, Pools & Object Journeys) -----------

const ROLE_TONES = {
  sales_staff: "role-sales",
  finance_staff: "role-finance",
  warehouse_staff: "role-warehouse",
  purchasing_staff: "role-purchasing",
};

const WORKLOAD_TONES = {
  blocked: "tone-bad",
  bottleneck: "tone-warn",
  active: "tone-good",
  flowing: "tone-info",
  idle: "tone-neutral",
};

function tableWriteHeaders() {
  const token = document.getElementById("data-upload-token")?.value?.trim();
  return token ? { "X-Upload-Token": token } : {};
}

async function refreshAllData() {
  await Promise.all([loadReference(), loadOverview()]);
}

function renderOperationModelSummary(model) {
  const container = document.getElementById("operation-model-summary");
  if (!container || !model) return;
  container.innerHTML = "";
  const s = model.summary || {};

  const metricsStrip = el("div", "op-model-metrics");
  [
    ["OOP Objects", formatNumber(s.total_objects || 0)],
    ["In Active Queues", formatNumber(s.active_in_queues || 0)],
    ["Blocked at Gates", formatNumber(s.blocked_objects || 0), s.blocked_objects ? "critical" : ""],
    ["Completed", formatNumber(s.completed_objects || 0)],
    ["Queued Work Hours", `${formatNumber(s.total_queued_work_hours || 0, 1)}h`],
    ["Top Bottleneck", s.top_bottleneck ? humanize(s.top_bottleneck.split(".").pop()) : "None"],
  ].forEach(([label, value, tone = ""]) => {
    const stat = el("div", `op-model-stat ${tone}`.trim());
    stat.appendChild(el("strong", null, value));
    stat.appendChild(el("span", null, label));
    metricsStrip.appendChild(stat);
  });
  container.appendChild(metricsStrip);

  // Shared Resource Pools & Shared Inventory Gate Bridge
  const poolsGrid = el("div", "op-pools-grid");

  const resCard = el("section", "op-pool-card");
  resCard.appendChild(el("h4", null, "Shared Resource Pool Load (Across Processes)"));
  const resBars = el("div", "op-pool-list");
  (model.resource_pools || []).forEach((pool) => {
    const row = el("div", "op-pool-row");
    const head = el("div", "op-pool-head");
    head.appendChild(el("b", null, `${humanize(pool.resource_type)} (${formatNumber(pool.capacity_units)} units)`));
    const drainTxt = pool.estimated_drain_hours != null
      ? `~${formatNumber(pool.estimated_drain_hours, 1)}h drain`
      : "No capacity";
    head.appendChild(el("span", "mono muted", `${formatNumber(pool.queued_objects)} queued · ${formatNumber(pool.queued_work_hours, 1)}h work · ${drainTxt}`));
    row.appendChild(head);
    const track = el("div", "distribution-track");
    const fill = el("div", `distribution-fill ${pool.blocked_objects ? "critical" : ""}`.trim());
    const pct = pool.estimated_drain_hours != null ? Math.min(100, Math.max(4, Number(pool.estimated_drain_hours) * 12)) : 0;
    fill.style.width = `${pct}%`;
    track.appendChild(fill);
    row.appendChild(track);
    resBars.appendChild(row);
  });
  resCard.appendChild(resBars);
  poolsGrid.appendChild(resCard);

  const invCard = el("section", "op-pool-card");
  invCard.appendChild(el("h4", null, "Shared Inventory Stock Gate (O2C Demand vs P2P Supply)"));
  const invList = el("div", "op-inv-gate-list");
  const sortedInv = [...(model.inventory_pool || [])].sort((a, b) => Number(a.net_after_queue) - Number(b.net_after_queue));
  sortedInv.slice(0, 8).forEach((item) => {
    const row = el("div", `op-inv-gate-row status-${item.status}`);
    const left = el("div", "op-inv-gate-left");
    left.appendChild(el("b", "mono", item.sku));
    left.appendChild(el("span", "muted", item.item_name));
    row.appendChild(left);
    const right = el("div", "op-inv-gate-right mono");
    const netNum = Number(item.net_after_queue);
    const netLabel = netNum < 0 ? `SHORT ${formatNumber(Math.abs(netNum))}` : `Net +${formatNumber(netNum)}`;
    right.appendChild(el("span", null, `Stock ${formatNumber(item.on_hand)} · Queued ${formatNumber(item.queued_o2c_demand)}`));
    const pill = el("span", `status-pill ${item.status === "shortage" ? "tone-bad" : item.status === "low" ? "tone-warn" : "tone-good"}`, netLabel);
    right.appendChild(pill);
    row.appendChild(right);
    invList.appendChild(row);
  });
  invCard.appendChild(invList);
  poolsGrid.appendChild(invCard);

  container.appendChild(poolsGrid);
}

function renderOopObjectTracer(model) {
  const container = document.getElementById("oop-object-tracer");
  if (!container || !model) return;
  container.innerHTML = "";
  const objects = model.objects || [];
  if (!objects.length) {
    container.appendChild(el("p", "muted", "No Sales Order or Purchase Order OOP objects loaded."));
    return;
  }

  if (!state.tracedObjectNumber || !objects.some((o) => o.object_number === state.tracedObjectNumber)) {
    const blockedOrBacklog = objects.find((o) => o.blocking_reason || o.status === "backlog");
    state.tracedObjectNumber = (blockedOrBacklog || objects[0]).object_number;
  }
  const activeObj = objects.find((o) => o.object_number === state.tracedObjectNumber);

  const bar = el("div", "tracer-bar");
  const selectWrap = el("label", "tracer-select-label");
  selectWrap.appendChild(el("span", null, "Trace OOP Object Journey"));
  const select = document.createElement("select");
  select.id = "oop-tracer-select";
  objects.forEach((obj) => {
    const opt = document.createElement("option");
    opt.value = obj.object_number;
    const flag = obj.blocking_reason ? " [BLOCKED]" : obj.status === "backlog" ? " [BACKLOG]" : "";
    opt.textContent = `${obj.object_number} · ${obj.sku} × ${formatNumber(obj.quantity)} · ${obj.current_node_id}${flag}`;
    if (obj.object_number === state.tracedObjectNumber) opt.selected = true;
    select.appendChild(opt);
  });
  select.addEventListener("change", (e) => selectTracedObject(e.target.value));
  selectWrap.appendChild(select);
  bar.appendChild(selectWrap);

  if (activeObj) {
    const meta = el("div", "tracer-object-card");
    meta.appendChild(el("span", "status-pill tone-neutral", humanize(activeObj.object_type)));
    meta.appendChild(el("b", "mono", activeObj.object_number));
    meta.appendChild(el("span", null, `${activeObj.party_name} · ${activeObj.sku} × ${formatNumber(activeObj.quantity)} (${formatSgd(activeObj.amount)})`));
    meta.appendChild(el("span", `status-pill ${statusPillTone(activeObj.status)}`, `${humanize(activeObj.status)} @ ${activeObj.current_node_id}`));
    if (activeObj.blocking_reason) {
      meta.appendChild(el("span", "status-pill tone-bad", activeObj.blocking_reason));
    }
    if (activeObj.linked_pos?.length) {
      meta.appendChild(el("span", "status-pill tone-info", `PO: ${activeObj.linked_pos.join(", ")}`));
    }
    const moveBtn = el("button", "secondary-button-dark", "Move / Edit Order");
    moveBtn.type = "button";
    moveBtn.addEventListener("click", () => openObjectEditorByNumber(activeObj));
    meta.appendChild(moveBtn);
    bar.appendChild(meta);
  }
  container.appendChild(bar);
}

function selectTracedObject(objectNumber) {
  state.tracedObjectNumber = objectNumber;
  renderOopObjectTracer(state.operationModel);
  applyTracedObjectHighlights();
  const obj = (state.operationModel?.objects || []).find((o) => o.object_number === objectNumber);
  if (obj) {
    const lane = (state.operationModel?.lanes || []).find((l) => l.process_id === obj.process_id);
    const queue = lane?.queues?.find((q) => q.node_id === obj.current_node_id);
    if (lane && queue) selectProcessNode(lane, queue);
  }
}

function applyTracedObjectHighlights() {
  const obj = (state.operationModel?.objects || []).find((o) => o.object_number === state.tracedObjectNumber);
  const statuses = obj?.step_statuses || {};
  document.querySelectorAll(".node-chain").forEach((chain) => {
    const isTargetProcess = obj && chain.dataset.processId === obj.process_id;
    chain.querySelectorAll(".node").forEach((btn) => {
      const st = isTargetProcess ? statuses[btn.dataset.nodeId] : null;
      btn.classList.toggle("trace-completed", st === "completed");
      btn.classList.toggle("trace-queued", st === "queued");
      btn.classList.toggle("trace-blocked", st === "blocked");
      btn.classList.toggle("trace-upcoming", st === "upcoming");
    });
  });
}

function openObjectEditorByNumber(obj) {
  const tableId = obj.object_type === "sales_order" ? "sales_orders" : "purchase_orders";
  const table = state.dataTables.find((t) => t.id === tableId);
  const row = table?.rows?.find((r) => r.order_number === obj.object_number);
  if (table && row) {
    openRowEditor(table, row);
  }
}

function selectProcessNode(lane, queue) {
  state.selectedProcessId = lane.process_id;
  state.selectedNodeId = queue.node_id;
  document.querySelectorAll(".node-chain .node").forEach((btn) => {
    const isSelected =
      btn.dataset.nodeId === queue.node_id &&
      btn.closest?.(".node-chain")?.dataset.processId === lane.process_id;
    btn.classList.toggle("selected", Boolean(isSelected));
  });
  renderNodeDetail(lane, queue);
}

function renderProcesses(processesPayload, operationModel) {
  state.processes = processesPayload?.processes || [];
  state.operationModel = operationModel || null;
  renderOperationModelSummary(operationModel);
  renderOopObjectTracer(operationModel);

  const container = document.getElementById("process-flows");
  container.innerHTML = "";
  let defaultSelection = null;

  const lanes = operationModel?.lanes || [];
  for (const lane of lanes) {
    const wrap = el("details", "process-flow");
    wrap.open = true;
    const queues = lane.queues || [];

    const summary = el("summary", "process-summary");
    const summaryCopy = el("span", "process-summary-copy");
    summaryCopy.appendChild(el("b", null, lane.label));
    summaryCopy.appendChild(
      el(
        "small",
        null,
        `${lane.process_id} · object: ${lane.primary_object_type} · ${formatNumber(lane.object_count)} total objects · ${formatNumber(lane.active_in_queues)} in queues · ${formatNumber(lane.completed_count)} completed`
      )
    );
    summary.appendChild(summaryCopy);

    const summaryBadges = el("span", "process-summary-badges");
    summaryBadges.appendChild(el("span", "process-count", `${queues.length} nodes`));
    if (lane.blocked_count > 0) {
      summaryBadges.appendChild(el("span", "status-pill tone-bad", `${lane.blocked_count} blocked`));
    }
    if (lane.active_in_queues > 0) {
      summaryBadges.appendChild(el("span", "process-live-pill", `${formatNumber(lane.active_in_queues)} queued`));
    }
    summary.appendChild(summaryBadges);
    wrap.appendChild(summary);

    const chain = el("div", "node-chain");
    chain.dataset.processId = lane.process_id;

    queues.forEach((queue, index) => {
      if (!defaultSelection && (queue.blocked_count > 0 || queue.queue_depth > 0)) {
        defaultSelection = { lane, queue };
      }
      if (
        state.selectedProcessId === lane.process_id &&
        state.selectedNodeId === queue.node_id
      ) {
        defaultSelection = { lane, queue };
      }

      const roleTone = ROLE_TONES[queue.resource_type] || "role-auto";
      const nodeEl = el("button", `node ${roleTone} workload-${queue.workload_status}`);
      nodeEl.type = "button";
      nodeEl.dataset.nodeId = queue.node_id;

      const topRow = el("div", "node-top-row");
      topRow.appendChild(el("span", "node-step-num", String(index + 1).padStart(2, "0")));
      topRow.appendChild(
        el("span", `status-pill ${WORKLOAD_TONES[queue.workload_status] || "tone-neutral"}`, queue.workload_status.toUpperCase())
      );
      nodeEl.appendChild(topRow);

      nodeEl.appendChild(el("div", "node-label", queue.label));
      nodeEl.appendChild(el("div", "node-id mono", queue.node_id));

      // Queue & Throughput Box
      const qBox = el("div", "node-queue-box");
      const qRow1 = el("div", "nq-row");
      qRow1.appendChild(el("span", null, `Queue: ${formatNumber(queue.queue_depth)}`));
      qRow1.appendChild(el("span", "muted", `Passed: ${formatNumber(queue.passed_count)}`));
      qBox.appendChild(qRow1);

      const qRow2 = el("div", "nq-row mono");
      if (queue.queue_depth > 0) {
        const drainTxt = queue.estimated_drain_hours != null ? `Drain ~${formatNumber(queue.estimated_drain_hours, 1)}h` : queue.duration_label;
        qRow2.appendChild(el("span", null, formatSgd(queue.queued_value_sgd)));
        qRow2.appendChild(el("span", null, drainTxt));
      } else if (queue.completed_count > 0) {
        qRow2.appendChild(el("span", null, `Completed: ${formatNumber(queue.completed_count)}`));
      } else {
        qRow2.appendChild(el("span", "muted", queue.duration_label));
      }
      qBox.appendChild(qRow2);
      nodeEl.appendChild(qBox);

      // Mini OOP queue chips right inside the node
      if ((queue.queued_objects || []).length > 0) {
        const stack = el("div", "node-mini-stack");
        queue.queued_objects.slice(0, 3).forEach((obj) => {
          stack.appendChild(
            el(
              "span",
              `mini-q-chip mono ${obj.blocking_reason ? "blocked" : obj.status === "backlog" ? "backlog" : ""}`.trim(),
              `${obj.object_number} (${formatNumber(obj.quantity)})`
            )
          );
        });
        if (queue.queued_objects.length > 3) {
          stack.appendChild(el("span", "mini-q-more", `+${queue.queued_objects.length - 3}`));
        }
        nodeEl.appendChild(stack);
      }

      const resourceText = queue.resource_type
        ? `${humanize(queue.resource_type)} · ${formatNumber(queue.capacity_units)}u`
        : "Automated / Wait";
      nodeEl.appendChild(el("div", "node-resource", resourceText));

      const tags = el("div", "node-tags");
      if (queue.touches_inventory) tags.appendChild(el("span", "node-tag tag-inv", "Inventory"));
      if (queue.has_stock_gate) tags.appendChild(el("span", "node-tag tag-wait", "Stock Gate"));
      if ((queue.financial_effects || []).length > 0) {
        tags.appendChild(el("span", "node-tag tag-fin", "Dr/Cr Ledger"));
      }
      if (tags.children.length > 0) nodeEl.appendChild(tags);

      nodeEl.addEventListener("click", () => selectProcessNode(lane, queue));
      chain.appendChild(nodeEl);

      if (index < queues.length - 1) {
        const connector = el("div", "node-connector");
        connector.appendChild(el("span", "arrow", "→"));
        const flowCount = queue.passed_count;
        if (flowCount > 0) {
          connector.appendChild(el("small", "connector-flow mono", String(flowCount)));
        }
        chain.appendChild(connector);
      }
    });
    wrap.appendChild(chain);
    container.appendChild(wrap);
  }

  if (!defaultSelection && lanes[0]?.queues?.[0]) {
    defaultSelection = { lane: lanes[0], queue: lanes[0].queues[0] };
  }
  if (defaultSelection) {
    selectProcessNode(defaultSelection.lane, defaultSelection.queue);
  }
  applyTracedObjectHighlights();
}

function renderNodeDetail(lane, queue) {
  const container = document.getElementById("node-detail");
  container.innerHTML = "";
  container.classList.remove("muted");

  const header = el("div", "node-detail-header");
  const titleWrap = el("div");
  titleWrap.appendChild(el("p", "module-kicker", `${lane.label} · ${queue.node_id}`));
  titleWrap.appendChild(el("h3", null, `${queue.label} — Node Queue & YAML Rules`));
  header.appendChild(titleWrap);

  const pills = el("div", "node-detail-pills");
  pills.appendChild(
    el("span", `status-pill ${WORKLOAD_TONES[queue.workload_status] || "tone-neutral"}`, queue.workload_status.toUpperCase())
  );
  pills.appendChild(
    el(
      "span",
      "badge",
      queue.resource_type
        ? `${humanize(queue.resource_type)} · ${formatNumber(queue.capacity_units)} units`
        : "No constrained resource"
    )
  );
  pills.appendChild(el("span", "badge", queue.duration_label));
  header.appendChild(pills);
  container.appendChild(header);

  // Full-width Active OOP Queue Table
  const queueSection = el("section", "node-detail-card node-queue-panel");
  const drainDesc = queue.estimated_drain_hours != null
    ? `${formatNumber(queue.queue_depth)} queued × ${queue.duration_hours}h ÷ ${formatNumber(queue.capacity_units)} units = ~${formatNumber(queue.estimated_drain_hours, 2)}h drain`
    : `${formatNumber(queue.queue_depth)} queued · ${formatNumber(queue.passed_count)} passed upstream · ${formatNumber(queue.completed_count)} completed`;
  queueSection.appendChild(el("h4", null, `Active OOP Object Queue (${queue.queue_depth}) · ${drainDesc}`));

  if ((queue.queued_objects || []).length) {
    const tableWrap = el("div", "scroll-table");
    const tbl = el("table", "bi-grid-table");
    const thead = document.createElement("thead");
    const htr = document.createElement("tr");
    ["Object #", "Party", "SKU", "Qty", "Amount", "Status", "Gate / Blockage", "Actions"].forEach((h) =>
      htr.appendChild(el("th", null, h))
    );
    thead.appendChild(htr);
    tbl.appendChild(thead);
    const tbody = document.createElement("tbody");
    queue.queued_objects.forEach((obj) => {
      const tr = document.createElement("tr");
      tr.appendChild(el("td", "mono", obj.object_number));
      tr.appendChild(el("td", null, obj.party_name));
      tr.appendChild(el("td", "mono", obj.sku));
      tr.appendChild(el("td", "mono", formatNumber(obj.quantity)));
      tr.appendChild(el("td", "mono", formatSgd(obj.amount)));
      const stTd = el("td");
      stTd.appendChild(el("span", `status-pill ${statusPillTone(obj.status)}`, humanize(obj.status)));
      tr.appendChild(stTd);
      const blkTd = el("td");
      if (obj.blocking_reason) {
        blkTd.appendChild(el("span", "status-pill tone-bad", obj.blocking_reason));
        if (obj.linked_pos?.length) {
          blkTd.appendChild(el("small", "muted mono", ` (PO: ${obj.linked_pos.join(", ")})`));
        }
      } else if (Number(obj.overdue_hours) > 0) {
        blkTd.appendChild(el("span", "status-pill tone-warn", `${formatNumber(obj.overdue_hours, 1)}h overdue`));
      } else {
        blkTd.appendChild(el("span", "muted", "Ready"));
      }
      tr.appendChild(blkTd);

      const actTd = el("td", "row-actions-cell");
      const traceBtn = el("button", "mini-action-btn", "Trace");
      traceBtn.type = "button";
      traceBtn.addEventListener("click", () => selectTracedObject(obj.object_number));
      actTd.appendChild(traceBtn);
      const editBtn = el("button", "mini-action-btn", "Move/Edit");
      editBtn.type = "button";
      editBtn.addEventListener("click", () => openObjectEditorByNumber(obj));
      actTd.appendChild(editBtn);
      tr.appendChild(actTd);

      tbody.appendChild(tr);
    });
    tbl.appendChild(tbody);
    tableWrap.appendChild(tbl);
    queueSection.appendChild(tableWrap);
  } else {
    queueSection.appendChild(
      el(
        "p",
        "muted",
        queue.passed_count > 0
          ? `0 queued here now — ${formatNumber(queue.passed_count)} OOP objects already passed through this node.`
          : queue.completed_count > 0
            ? `${formatNumber(queue.completed_count)} OOP objects completed at this terminal node.`
            : "No OOP objects currently queued at this node."
      )
    );
  }
  container.appendChild(queueSection);

  const grid = el("div", "node-detail-grid");

  // Card 1: Inputs & State Operations
  const opsCard = el("section", "node-detail-card");
  opsCard.appendChild(el("h4", null, "YAML Inputs & State Operations"));
  const inputsList = (queue.inputs || []).map((i) => `${i.alias}: ${i.object_type} (${i.source})`).join(" · ");
  opsCard.appendChild(el("p", "muted", inputsList || "None"));
  const opsUl = el("ul", "detail-list");
  if ((queue.operations || []).length) {
    queue.operations.forEach((op) => {
      const text = `${op.operation} ${op.target}` +
        (op.value !== undefined && op.value !== null ? ` = ${op.value}` : "") +
        (op.value_from ? ` ← ${op.value_from}` : "") +
        (op.wait_if_insufficient ? " [waits if stock insufficient]" : "");
      opsUl.appendChild(el("li", "mono", text));
    });
  } else {
    opsUl.appendChild(el("li", "muted", "No state mutation"));
  }
  opsCard.appendChild(opsUl);
  grid.appendChild(opsCard);

  // Card 2: Events, Transitions & Financial Dr/Cr
  const finCard = el("section", "node-detail-card");
  finCard.appendChild(el("h4", null, "Events & Financial Journal Postings"));
  const transitions = queue.next?.length
    ? queue.next.map((item) => item.target).join(", ")
    : "Terminal activity";
  const flowUl = el("ul", "detail-list");
  flowUl.appendChild(el("li", null, `Start: ${queue.on_start ? queue.on_start.event_type : "none"} · Complete: ${queue.on_complete?.event_type || "none"}`));
  flowUl.appendChild(el("li", null, `Next: ${transitions} · Metrics: ${(queue.operational_metrics || []).join(", ") || "none"}`));
  finCard.appendChild(flowUl);
  if ((queue.financial_effects || []).length) {
    const finList = el("div", "fin-postings");
    queue.financial_effects.forEach((fx) => {
      const row = el("div", "fin-posting-row");
      row.appendChild(el("span", "fin-event", fx.event));
      row.appendChild(el("span", "fin-dr", `Dr ${humanize(fx.debit_account)}`));
      row.appendChild(el("span", "fin-cr", `Cr ${humanize(fx.credit_account)}`));
      finList.appendChild(row);
    });
    finCard.appendChild(finList);
  }
  grid.appendChild(finCard);

  container.appendChild(grid);
}

// ---- Power BI Data Explorer & Full Table Management -------------------------

function formatCellValue(value, colType) {
  if (value === null || value === undefined || value === "") return "—";
  if (colType === "sgd") return formatSgd(value);
  if (colType === "number") return formatNumber(value, String(value).includes(".") ? 2 : 0);
  if (colType === "boolean") return value ? "Active" : "Inactive";
  if (colType === "date") {
    const d = new Date(String(value));
    if (!Number.isNaN(d.getTime())) {
      return new Intl.DateTimeFormat("en-SG", {
        dateStyle: "medium",
        timeZone: "Asia/Singapore",
      }).format(d);
    }
  }
  return String(value);
}

function statusPillTone(value) {
  const val = String(value || "").toLowerCase();
  if (["backlog", "low_stock", "critical", "high", "synthetic", "credit_review", "picking"].includes(val)) return "tone-warn";
  if (["out_of_stock", "rejected", "error"].includes(val)) return "tone-bad";
  if (["paid", "shipped", "received", "healthy", "source", "approved", "invoiced"].includes(val)) return "tone-good";
  return "tone-neutral";
}

function setBiView(view) {
  state.biView = view;
  const charts = document.getElementById("bi-charts-section");
  const explorer = document.getElementById("data-explorer-panel");
  if (charts) charts.hidden = view === "tables";
  if (explorer) explorer.hidden = view === "charts";
  document.querySelectorAll("[data-bi-view]").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.biView === view);
  });
}

function renderUploadGuide() {
  const panel = document.getElementById("upload-guide-panel");
  if (!panel || !state.dataSchemas) return;
  panel.innerHTML = "";
  const header = el("div", "guide-header");
  header.appendChild(el("h3", null, "What Can You Upload?"));
  header.appendChild(el("p", "muted", state.dataSchemas.custom_table_rules?.note || ""));
  panel.appendChild(header);

  const grid = el("div", "guide-grid");
  (state.dataSchemas.canonical_tables || []).forEach((spec) => {
    const card = el("div", "guide-card");
    const top = el("div", "guide-card-top");
    top.appendChild(el("b", null, spec.label));
    top.appendChild(el("span", "status-pill tone-good", "Feeds Operation Model"));
    card.appendChild(top);
    card.appendChild(el("p", "muted", spec.description));
    card.appendChild(el("p", "mono guide-cols", `Required: ${spec.required_columns.join(", ")}`));
    const btns = el("div", "guide-card-actions");
    const tplBtn = el("a", "mini-action-btn", "Download Template");
    tplBtn.href = `/api/v1/data/tables/${encodeURIComponent(spec.id)}/template`;
    btns.appendChild(tplBtn);
    const repBtn = el("button", "mini-action-btn", "Replace CSV");
    repBtn.type = "button";
    repBtn.addEventListener("click", () => {
      selectDataTable(spec.id);
      openReplaceTableDialog();
    });
    btns.appendChild(repBtn);
    card.appendChild(btns);
    grid.appendChild(card);
  });
  panel.appendChild(grid);
}

function getFilteredSortedRows(table) {
  const query = state.tableSearch.trim().toLowerCase();
  const filterVal = state.tableFilter;
  const filterKey = table.filter_field;

  let rows = (table.rows || []).filter((row) => {
    if (filterVal && filterKey && String(row[filterKey] ?? "") !== filterVal) return false;
    if (!query) return true;
    return table.columns.some((col) =>
      String(row[col.key] ?? "").toLowerCase().includes(query)
    );
  });

  if (state.tableSortKey) {
    const col = table.columns.find((c) => c.key === state.tableSortKey);
    const dir = state.tableSortDir === "desc" ? -1 : 1;
    rows = [...rows].sort((a, b) => {
      const av = a[state.tableSortKey];
      const bv = b[state.tableSortKey];
      if (col && (col.type === "number" || col.type === "sgd")) {
        return (Number(av || 0) - Number(bv || 0)) * dir;
      }
      return String(av ?? "").localeCompare(String(bv ?? ""), undefined, { numeric: true }) * dir;
    });
  }
  return rows;
}

function renderDataExplorer(payload) {
  state.dataTables = payload.tables || [];
  state.nodeObjects = payload.node_objects || {};
  state.resourceCapacities = payload.resource_capacities || {};

  const pill = document.getElementById("bi-dataset-pill");
  const rowsPill = document.getElementById("bi-total-rows-pill");
  if (pill) pill.textContent = `${payload.dataset_name || "Loaded Dataset"} · ${payload.company_id}`;
  if (rowsPill) rowsPill.textContent = `${formatNumber(payload.total_rows)} records · ${state.dataTables.length} tables`;

  const cards = document.getElementById("data-table-cards");
  if (!cards) return;
  cards.innerHTML = "";
  state.dataTables.forEach((table) => {
    const btn = el("button", `data-table-card ${table.id === state.activeTableId ? "active" : ""}`.trim());
    btn.type = "button";
    btn.dataset.tableId = table.id;
    const head = el("div", "dtc-top");
    head.appendChild(el("span", "dtc-cat", table.is_custom ? "CUSTOM BI" : table.category));
    head.appendChild(el("span", "dtc-count mono", `${formatNumber(table.row_count)} rows`));
    btn.appendChild(head);
    btn.appendChild(el("strong", null, table.label));
    const hl = table.headline || {};
    const hlText = hl.format === "sgd"
      ? `${hl.label}: ${formatSgd(hl.value)}`
      : hl.format === "number"
        ? `${hl.label}: ${formatNumber(hl.value)}`
        : `${hl.label}: ${hl.value}`;
    btn.appendChild(el("small", "mono", hlText));
    btn.addEventListener("click", () => selectDataTable(table.id));
    cards.appendChild(btn);
  });

  if (!state.dataTables.some((t) => t.id === state.activeTableId) && state.dataTables.length) {
    state.activeTableId = state.dataTables[0].id;
  }
  renderActiveDataTable();
}

function selectDataTable(tableId) {
  state.activeTableId = tableId;
  state.tableSearch = "";
  state.tableFilter = "";
  state.tableSortKey = null;
  state.tableSortDir = "asc";
  state.tablePage = 1;
  const searchEl = document.getElementById("data-table-search");
  if (searchEl) searchEl.value = "";
  document.querySelectorAll(".data-table-card").forEach((card) => {
    card.classList.toggle("active", card.dataset.tableId === tableId);
  });
  renderActiveDataTable();
}

function renderActiveDataTable() {
  const table = state.dataTables.find((t) => t.id === state.activeTableId);
  if (!table) return;

  document.getElementById("data-table-title").textContent = `${table.label} (${formatNumber(table.row_count)} rows)`;
  document.getElementById("data-table-subtitle").textContent = table.description;

  const replaceBtn = document.getElementById("replace-table-csv-btn");
  const tplBtn = document.getElementById("download-table-template-btn");
  const delBtn = document.getElementById("delete-table-btn");
  if (replaceBtn) replaceBtn.hidden = Boolean(table.is_custom);
  if (tplBtn) tplBtn.hidden = Boolean(table.is_custom);
  if (delBtn) delBtn.textContent = table.is_custom ? "Delete Table" : "Clear Table";

  const originsEl = document.getElementById("data-table-origins");
  originsEl.innerHTML = "";
  Object.entries(table.origins || {}).forEach(([origin, count]) => {
    originsEl.appendChild(el("span", `status-pill ${statusPillTone(origin)}`, `${origin}: ${formatNumber(count)}`));
  });

  const kpisEl = document.getElementById("data-table-kpis");
  kpisEl.innerHTML = "";
  (table.kpis || []).forEach((kpi) => {
    const card = el("div", `module-stat ${kpi.tone || ""}`.trim());
    const val = kpi.format === "sgd"
      ? formatSgd(kpi.value)
      : kpi.format === "number"
        ? formatNumber(kpi.value)
        : String(kpi.value);
    card.appendChild(el("strong", null, val));
    card.appendChild(el("span", null, kpi.label));
    kpisEl.appendChild(card);
  });

  const bd = table.breakdown || { title: "Breakdown", format: "number", items: [] };
  document.getElementById("data-table-chart-title").textContent = bd.title;
  renderValueBars(
    "data-table-chart",
    (bd.items || []).map((item) => [humanize(item.label), item.value, item.tone || ""]),
    bd.format === "sgd" ? formatSgd : (v) => formatNumber(v)
  );

  // Populate filter dropdown options
  const filterSelect = document.getElementById("data-table-filter");
  const filterKey = table.filter_field;
  const distinctValues = filterKey
    ? [...new Set((table.rows || []).map((r) => String(r[filterKey] ?? "")).filter(Boolean))].sort()
    : [];
  filterSelect.innerHTML = "";
  const allOpt = document.createElement("option");
  allOpt.value = "";
  allOpt.textContent = filterKey ? `All ${humanize(filterKey)}` : "All values";
  filterSelect.appendChild(allOpt);
  distinctValues.forEach((v) => {
    const opt = document.createElement("option");
    opt.value = v;
    opt.textContent = humanize(v);
    if (v === state.tableFilter) opt.selected = true;
    filterSelect.appendChild(opt);
  });

  const filtered = getFilteredSortedRows(table);
  const pageSize = state.tablePageSize === "all" ? Math.max(filtered.length, 1) : Number(state.tablePageSize);
  const totalPages = Math.max(1, Math.ceil(filtered.length / pageSize));
  state.tablePage = Math.max(1, Math.min(state.tablePage, totalPages));
  const start = (state.tablePage - 1) * pageSize;
  const pageRows = filtered.slice(start, start + pageSize);

  document.getElementById("data-table-meta").textContent =
    `${formatNumber(filtered.length)} matching · page ${state.tablePage}/${totalPages}`;
  document.getElementById("data-table-prev").disabled = state.tablePage <= 1;
  document.getElementById("data-table-next").disabled = state.tablePage >= totalPages;

  const grid = document.getElementById("data-table-grid");
  grid.innerHTML = "";
  if (!pageRows.length) {
    grid.appendChild(el("p", "inventory-empty-state", "No rows match your current filter (or table is empty). Click '+ Add Row' or 'Replace CSV' to populate."));
    return;
  }

  const tableEl = el("table", "bi-grid-table");
  const thead = document.createElement("thead");
  const headTr = document.createElement("tr");
  table.columns.forEach((col) => {
    const isNum = col.type === "number" || col.type === "sgd";
    const th = el("th", isNum ? "num-col" : "");
    const sortBtn = el("button", "sort-header-btn", col.label);
    sortBtn.type = "button";
    if (state.tableSortKey === col.key) {
      sortBtn.appendChild(el("span", "sort-ind", state.tableSortDir === "asc" ? " ▲" : " ▼"));
    }
    sortBtn.addEventListener("click", () => {
      if (state.tableSortKey === col.key) {
        state.tableSortDir = state.tableSortDir === "asc" ? "desc" : "asc";
      } else {
        state.tableSortKey = col.key;
        state.tableSortDir = isNum ? "desc" : "asc";
      }
      renderActiveDataTable();
    });
    th.appendChild(sortBtn);
    headTr.appendChild(th);
  });
  headTr.appendChild(el("th", null, "Actions"));
  thead.appendChild(headTr);
  tableEl.appendChild(thead);

  const tbody = document.createElement("tbody");
  pageRows.forEach((row) => {
    const tr = document.createElement("tr");
    table.columns.forEach((col) => {
      const raw = row[col.key];
      const isNum = col.type === "number" || col.type === "sgd";
      const td = el("td", isNum ? "mono num-col" : "");
      if (col.type === "status") {
        td.appendChild(el("span", `status-pill ${statusPillTone(raw)}`, humanize(raw)));
      } else if (col.type === "boolean") {
        td.appendChild(el("span", `status-pill ${raw ? "tone-good" : "tone-neutral"}`, raw ? "Active" : "Inactive"));
      } else {
        td.textContent = formatCellValue(raw, col.type);
      }
      tr.appendChild(td);
    });
    const actTd = el("td", "row-actions-cell");
    const editBtn = el("button", "mini-action-btn", "Edit");
    editBtn.type = "button";
    editBtn.addEventListener("click", () => openRowEditor(table, row));
    actTd.appendChild(editBtn);
    const delRowBtn = el("button", "mini-action-btn danger", "Del");
    delRowBtn.type = "button";
    delRowBtn.addEventListener("click", () =>
      runAction(`Deleting row ${row.row_key}…`, () => deleteTableRow(table.id, row.row_key))
    );
    actTd.appendChild(delRowBtn);
    tr.appendChild(actTd);
    tbody.appendChild(tr);
  });
  tableEl.appendChild(tbody);
  grid.appendChild(tableEl);
}

function editableFieldsForTable(table) {
  if (table.is_custom) {
    return table.columns.map((c) => ({ key: c.key, label: c.label, kind: c.type }));
  }
  const map = {
    sales_orders: [
      { key: "order_number", label: "Order #", pk: true },
      { key: "customer_number", label: "Customer #" },
      { key: "sku", label: "SKU" },
      { key: "quantity", label: "Quantity", kind: "number" },
      { key: "unit_price", label: "Unit Price (SGD)", kind: "number" },
      { key: "status", label: "Process Status (Node)", options: state.dataSchemas?.sales_statuses || ["open", "backlog", "shipped", "paid"] },
      { key: "priority", label: "Priority", kind: "number", default: "0" },
      { key: "order_date", label: "Order Date (ISO)" },
      { key: "due_date", label: "Due Date (ISO)" },
      { key: "data_origin", label: "Origin", options: ["source", "synthetic", "derived"] },
    ],
    purchase_orders: [
      { key: "order_number", label: "PO #", pk: true },
      { key: "supplier_number", label: "Supplier #" },
      { key: "sku", label: "SKU" },
      { key: "quantity", label: "Quantity", kind: "number" },
      { key: "unit_cost", label: "Unit Cost (SGD)", kind: "number" },
      { key: "status", label: "Process Status (Node)", options: state.dataSchemas?.purchase_statuses || ["open", "ordered", "received", "paid"] },
      { key: "priority", label: "Priority", kind: "number", default: "0" },
      { key: "order_date", label: "Order Date (ISO)" },
      { key: "due_date", label: "Due Date (ISO)" },
      { key: "data_origin", label: "Origin", options: ["source", "synthetic", "derived"] },
    ],
    inventory: [
      { key: "sku", label: "SKU", pk: true },
      { key: "warehouse", label: "Warehouse", pk: true, default: "SG-WH-01" },
      { key: "quantity", label: "On-Hand Quantity", kind: "number" },
      { key: "data_origin", label: "Origin", options: ["source", "synthetic", "derived"] },
    ],
    items: [
      { key: "sku", label: "SKU", pk: true },
      { key: "name", label: "Product Name" },
      { key: "standard_cost", label: "Standard Cost", kind: "number" },
      { key: "list_price", label: "List Price", kind: "number" },
      { key: "reorder_point", label: "Reorder Point", kind: "number" },
      { key: "active", label: "Active", options: ["true", "false"] },
      { key: "data_origin", label: "Origin", options: ["source", "synthetic", "derived"] },
    ],
    customers: [
      { key: "customer_number", label: "Customer #", pk: true },
      { key: "name", label: "Name" },
      { key: "active", label: "Active", options: ["true", "false"] },
      { key: "data_origin", label: "Origin", options: ["source", "synthetic", "derived"] },
    ],
    suppliers: [
      { key: "supplier_number", label: "Supplier #", pk: true },
      { key: "name", label: "Name" },
      { key: "active", label: "Active", options: ["true", "false"] },
      { key: "data_origin", label: "Origin", options: ["source", "synthetic", "derived"] },
    ],
    resources: [
      { key: "resource_type", label: "Resource Role", pk: true, options: ["sales_staff", "warehouse_staff", "finance_staff", "purchasing_staff"] },
      { key: "process_id", label: "Process", options: ["order_to_cash", "procure_to_pay"] },
      { key: "node_id", label: "Activity Node ID", pk: true },
      { key: "capacity_units", label: "Capacity Units", kind: "number" },
      { key: "effective_at", label: "Effective At (ISO)" },
      { key: "data_origin", label: "Origin", options: ["source", "synthetic", "derived"] },
    ],
    opening_balances: [
      { key: "account_code", label: "Account Code", pk: true },
      { key: "amount", label: "Amount (SGD)", kind: "number" },
      { key: "currency", label: "Currency", default: "SGD" },
      { key: "data_origin", label: "Origin", options: ["source", "synthetic", "derived"] },
    ],
  };
  return map[table.id] || [];
}

function openRowEditor(table, existingRow = null) {
  state.editingTableId = table.id;
  state.editingRowKey = existingRow ? existingRow.row_key : null;
  document.getElementById("row-editor-title").textContent = existingRow
    ? `Edit ${table.label} · ${existingRow.row_key}`
    : `Add Row to ${table.label}`;
  document.getElementById("row-editor-status").textContent = "";

  const fieldsWrap = document.getElementById("row-editor-fields");
  fieldsWrap.innerHTML = "";
  const fields = editableFieldsForTable(table);
  fields.forEach((f) => {
    const label = el("label", null, f.label);
    const val = existingRow ? existingRow[f.key] : (f.default ?? "");
    if (f.options) {
      const sel = document.createElement("select");
      sel.dataset.fieldKey = f.key;
      f.options.forEach((optVal) => {
        const opt = document.createElement("option");
        opt.value = optVal;
        opt.textContent = optVal;
        if (String(val) === String(optVal)) opt.selected = true;
        sel.appendChild(opt);
      });
      if (existingRow && f.pk) sel.disabled = true;
      label.appendChild(sel);
    } else {
      const inp = document.createElement("input");
      inp.dataset.fieldKey = f.key;
      inp.value = val !== undefined && val !== null ? String(val) : "";
      if (f.kind === "number") inp.step = "any";
      if (existingRow && f.pk) inp.disabled = true;
      label.appendChild(inp);
    }
    fieldsWrap.appendChild(label);
  });
  document.getElementById("row-editor-dialog").showModal();
}

async function saveRowEditor(event) {
  event.preventDefault();
  const tableId = state.editingTableId;
  if (!tableId) return;
  const rowPayload = {};
  document.querySelectorAll("#row-editor-fields [data-field-key]").forEach((elNode) => {
    const val = elNode.value.trim();
    if (val !== "") rowPayload[elNode.dataset.fieldKey] = val;
  });
  const statusEl = document.getElementById("row-editor-status");
  statusEl.textContent = "Saving row and refreshing snapshot…";
  const path = state.editingRowKey
    ? `/api/v1/data/tables/${encodeURIComponent(tableId)}/rows/${encodeURIComponent(state.editingRowKey)}`
    : `/api/v1/data/tables/${encodeURIComponent(tableId)}/rows`;
  await api(path, {
    method: state.editingRowKey ? "PUT" : "POST",
    headers: tableWriteHeaders(),
    body: JSON.stringify({ row: rowPayload }),
  });
  document.getElementById("row-editor-dialog").close();
  await refreshAllData();
}

async function deleteTableRow(tableId, rowKey) {
  await api(
    `/api/v1/data/tables/${encodeURIComponent(tableId)}/rows/${encodeURIComponent(rowKey)}`,
    { method: "DELETE", headers: tableWriteHeaders() }
  );
  await refreshAllData();
}

function openReplaceTableDialog() {
  const table = state.dataTables.find((t) => t.id === state.activeTableId);
  if (!table || table.is_custom) return;
  document.getElementById("replace-table-target").textContent = `${table.label} (${table.id})`;
  document.getElementById("replace-table-file").value = "";
  document.getElementById("replace-table-cascade").checked = false;
  document.getElementById("replace-table-status").textContent = "Select a valid CSV file matching this table's schema.";
  document.getElementById("replace-table-dialog").showModal();
}

async function submitReplaceTableCsv(event) {
  event.preventDefault();
  const tableId = state.activeTableId;
  const file = document.getElementById("replace-table-file").files?.[0];
  if (!file) throw new Error("Choose a CSV file");
  const csvText = await file.text();
  const origin = document.getElementById("replace-table-origin").value;
  const cascade = document.getElementById("replace-table-cascade").checked;
  const statusEl = document.getElementById("replace-table-status");
  statusEl.textContent = "Validating and replacing table…";
  const resp = await api(`/api/v1/data/tables/${encodeURIComponent(tableId)}/csv`, {
    method: "PUT",
    headers: tableWriteHeaders(),
    body: JSON.stringify({ csv_text: csvText, data_origin: origin, cascade }),
  });
  if (!resp.result?.replaced) {
    const issue = resp.result?.validation?.issues?.[0];
    statusEl.textContent = `Rejected: ${issue?.message || "validation failed"}`;
    return;
  }
  document.getElementById("replace-table-dialog").close();
  await refreshAllData();
}

async function submitCustomTable(event) {
  event.preventDefault();
  const tableId = document.getElementById("custom-table-id").value.trim();
  const label = document.getElementById("custom-table-label").value.trim();
  const desc = document.getElementById("custom-table-desc").value.trim();
  const file = document.getElementById("custom-table-file").files?.[0];
  if (!file) throw new Error("Choose a CSV file");
  const csvText = await file.text();
  const statusEl = document.getElementById("custom-table-status");
  statusEl.textContent = "Creating custom table…";
  const resp = await api("/api/v1/data/tables/custom", {
    method: "POST",
    headers: tableWriteHeaders(),
    body: JSON.stringify({ table_id: tableId, label, description: desc, csv_text: csvText }),
  });
  state.activeTableId = resp.result.table_id;
  document.getElementById("custom-table-dialog").close();
  await refreshAllData();
}

async function confirmClearOrDeleteTable() {
  const table = state.dataTables.find((t) => t.id === state.activeTableId);
  if (!table) return;
  const promptText = table.is_custom
    ? `Delete custom table "${table.label}" permanently?`
    : `Clear all ${table.row_count} rows from "${table.label}"?`;
  if (!window.confirm(promptText)) return;
  try {
    await api(`/api/v1/data/tables/${encodeURIComponent(table.id)}`, {
      method: "DELETE",
      headers: tableWriteHeaders(),
    });
  } catch (err) {
    if (String(err.message).includes("cascade=true") && window.confirm(`${err.message}\n\nClear dependent tables (cascade) as well?`)) {
      await api(`/api/v1/data/tables/${encodeURIComponent(table.id)}?cascade=true`, {
        method: "DELETE",
        headers: tableWriteHeaders(),
      });
    } else {
      throw err;
    }
  }
  await refreshAllData();
}

async function resetDemoDataset() {
  const dataset = document.getElementById("dataset-reset-select").value;
  if (!window.confirm(`Load built-in dataset "${dataset}"? This replaces the 8 canonical tables.`)) {
    return;
  }
  await api("/api/v1/data/reset", {
    method: "POST",
    headers: tableWriteHeaders(),
    body: JSON.stringify({ dataset }),
  });
  await refreshAllData();
}

function exportActiveTableCsv() {
  const table = state.dataTables.find((t) => t.id === state.activeTableId);
  if (!table) return;
  const rows = getFilteredSortedRows(table);
  const escape = (val) => {
    const text = String(val ?? "");
    return /[",\n]/.test(text) ? `"${text.replaceAll('"', '""')}"` : text;
  };
  const header = table.columns.map((c) => escape(c.key)).join(",");
  const lines = rows.map((row) => table.columns.map((c) => escape(row[c.key])).join(","));
  const blob = new Blob([[header, ...lines].join("\n")], { type: "text/csv;charset=utf-8;" });
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = `${table.id}.csv`;
  document.body.appendChild(link);
  link.click();
  link.remove();
  URL.revokeObjectURL(url);
}

async function loadReference() {
  const [processes, snapshot, tables, schemas, opModel] = await Promise.all([
    api("/api/processes"),
    api("/api/snapshot"),
    api("/api/v1/data/tables"),
    api("/api/v1/data/schemas"),
    api("/api/v1/operation-model"),
  ]);
  state.dataSchemas = schemas;
  renderUploadGuide();
  renderDataExplorer(tables);
  renderProcesses(processes, opModel);

  const itemsTable = (tables.tables || []).find((t) => t.id === "items");
  const firstSku = itemsTable?.rows?.[0]?.sku;
  if (firstSku) {
    EVENT_FIELDS.order_arrival[0].value = firstSku;
    if (!document.getElementById("field-sku")?.dataset.dirty) {
      renderEventFields();
    }
  }

  const summary = document.getElementById("snapshot-summary");
  const source = snapshot.source_manifest || {};
  const asOf = new Date(snapshot.manifest.as_of_time);
  const singaporeTime = new Intl.DateTimeFormat("en-SG", {
    dateStyle: "medium",
    timeStyle: "short",
    timeZone: "Asia/Singapore",
  }).format(asOf);
  const backlogCount = source?.embedded_exception?.backlog_orders;
  const backlogNote = backlogCount != null ? `${backlogCount} embedded backlog orders · ` : "";
  summary.textContent =
    `DataSnapshot · ${snapshot.manifest.company_id} · snapshot ${snapshot.manifest.snapshot_id.slice(0, 8)} · ` +
    `${snapshot.counts.business_objects} objects · ${singaporeTime} Singapore ` +
    `(${asOf.toISOString()} UTC) · ${source.dataset || "Loaded dataset"} · ` +
    `source/derived/synthetic provenance retained · ${backlogNote}` +
    `snapshot hash ${snapshot.manifest.content_hash.slice(0, 12)}… · ` +
    `process hash ${processes.content_hash.slice(0, 12)}…`;
}

// ---- Scenario builder (Task 8) ----------------------------------------------

const EVENT_FIELDS = {
  order_arrival: [
    { id: "sku", label: "Known SKU", value: "WB-H098" },
    { id: "quantity", label: "Quantity", value: "5" },
    { id: "unit_price", label: "Unit price (optional)", value: "" },
    { id: "priority", label: "Priority", value: "0", type: "number" },
  ],
  resource_capacity_changed: [
    { id: "resource_type", label: "Resource type", value: "warehouse_staff" },
    { id: "capacity_delta", label: "Capacity delta", value: "1", type: "number" },
  ],
  supplier_delivery_delayed: [
    { id: "days_delta", label: "Days delta", value: "-3" },
    { id: "purchase_order_number", label: "PO number (optional)", value: "" },
  ],
};

function renderEventFields() {
  const type = document.getElementById("event-type").value;
  const container = document.getElementById("event-fields");
  container.innerHTML = "";
  for (const field of EVENT_FIELDS[type]) {
    const label = el("label", null, field.label);
    const input = document.createElement("input");
    input.id = `field-${field.id}`;
    input.value = field.value;
    if (field.type) input.type = field.type;
    label.appendChild(input);
    container.appendChild(label);
  }
}

function collectEventPayload() {
  const type = document.getElementById("event-type").value;
  const payload = {
    event_type: type,
    effective_day: document.getElementById("event-day").value.trim(),
  };
  for (const field of EVENT_FIELDS[type]) {
    const value = document.getElementById(`field-${field.id}`).value.trim();
    if (value === "") continue;
    if (field.id === "priority" || field.id === "capacity_delta") {
      payload[field.id] = Number(value);
    } else {
      payload[field.id] = value;
    }
  }
  return payload;
}

function renderEvents() {
  const list = document.getElementById("event-list");
  list.innerHTML = "";
  state.events.forEach((event) => {
    list.appendChild(
      el("li", null, `${event.event_type} · ${JSON.stringify(event.payload)}`)
    );
  });
}

function updateScenarioStepper() {
  const stepper = document.getElementById("scenario-stepper");
  if (!stepper) return;
  const chips = {
    baseline: stepper.querySelector('[data-step="baseline"]'),
    events: stepper.querySelector('[data-step="events"]'),
    compare: stepper.querySelector('[data-step="compare"]'),
  };
  const hasSession = Boolean(state.sessionId);
  const hasAlternative = Boolean(state.baselineSessionId);
  const hasCompare = Boolean(document.getElementById("comparison-table")?.querySelector("table"));

  if (chips.baseline) {
    chips.baseline.classList.toggle("done", hasSession);
    chips.baseline.classList.toggle("active", !hasSession || (!hasAlternative && !state.lastRun));
  }
  if (chips.events) {
    chips.events.classList.toggle("done", hasAlternative || state.events.length > 0);
    chips.events.classList.toggle("active", hasSession && (hasAlternative || Boolean(state.lastRun)) && !hasCompare);
  }
  if (chips.compare) {
    chips.compare.classList.toggle("done", hasCompare);
    chips.compare.classList.toggle("active", hasAlternative && !hasCompare);
  }
}

function resetScenarioLab() {
  stopPlayback();
  state.sessionId = null;
  state.baselineSessionId = null;
  state.baselineRunId = null;
  state.lastRun = null;
  state.events = [];
  state.playback = { timer: null, index: 0, trace: [], hours: [] };
  const eventForm = document.getElementById("event-form");
  const runForm = document.getElementById("run-form");
  if (eventForm) eventForm.hidden = true;
  if (runForm) runForm.hidden = true;
  const info = document.getElementById("session-info");
  if (info) info.textContent = "No active session yet — click a 1-click template above or Create session.";
  const setBaseline = document.getElementById("set-baseline");
  const runCompare = document.getElementById("run-compare");
  if (setBaseline) setBaseline.disabled = true;
  if (runCompare) runCompare.disabled = true;
  ["comparison-table", "run-metrics", "utilization", "audit-evidence", "trace-table", "accounting-table"].forEach((id) => {
    const node = document.getElementById(id);
    if (node) node.textContent = "";
  });
  const spotlight = document.getElementById("playback-spotlight");
  if (spotlight) spotlight.textContent = "Run any simulation above to inspect step-by-step events, resource utilization, and accounting impacts.";
  const clock = document.getElementById("clock");
  if (clock) clock.textContent = "hour 0";
  const scrub = document.getElementById("scrub");
  if (scrub) {
    scrub.max = "0";
    scrub.value = "0";
    scrub.disabled = true;
  }
  ["play", "pause", "step"].forEach((id) => {
    const btn = document.getElementById(id);
    if (btn) btn.disabled = true;
  });
  renderEvents();
  updateScenarioStepper();
}

async function createSession(event) {
  event.preventDefault();
  const name = document.getElementById("session-name").value;
  const session = await api("/api/sessions", {
    method: "POST",
    body: JSON.stringify({ name }),
  });
  state.sessionId = session.simulation_session_id;
  state.baselineSessionId = null;
  state.baselineRunId = null;
  state.lastRun = null;
  state.events = session.scenario_events;
  document.getElementById("session-info").textContent =
    `Baseline session ${state.sessionId.slice(0, 8)}… ready — run it first or add baseline events.`;
  document.getElementById("event-form").hidden = false;
  document.getElementById("run-form").hidden = false;
  document.getElementById("set-baseline").disabled = true;
  document.getElementById("run-compare").disabled = true;
  document.getElementById("comparison-table").textContent = "";
  document.getElementById("run-metrics").textContent = "";
  document.getElementById("audit-evidence").textContent = "";
  document.getElementById("trace-table").textContent = "";
  document.getElementById("accounting-table").textContent = "";
  renderEvents();
  updateScenarioStepper();
}

async function addEvent(event) {
  event.preventDefault();
  const session = await api(`/api/sessions/${state.sessionId}/events`, {
    method: "POST",
    body: JSON.stringify(collectEventPayload()),
  });
  state.events = session.scenario_events;
  renderEvents();
  updateScenarioStepper();
}

async function addPreset(preset) {
  const session = await api(`/api/sessions/${state.sessionId}/events/preset`, {
    method: "POST",
    body: JSON.stringify({ preset }),
  });
  state.events = session.scenario_events;
  renderEvents();
  updateScenarioStepper();
}

// ---- Run + metrics (Task 8) -------------------------------------------------

function renderMetrics(metrics) {
  const container = document.getElementById("run-metrics");
  container.innerHTML = "";
  const table = el("table");
  for (const [key, value] of Object.entries(metrics)) {
    if (key === "resource_utilization") continue;
    const tr = el("tr");
    tr.appendChild(el("td", null, humanize(key)));
    tr.appendChild(el("td", "mono", String(value)));
    table.appendChild(tr);
  }
  container.appendChild(table);
}

async function runSimulation(event) {
  event.preventDefault();
  const horizon_days = Number(document.getElementById("horizon").value);
  const random_seed = Number(document.getElementById("seed").value);
  const result = await api(`/api/sessions/${state.sessionId}/run`, {
    method: "POST",
    body: JSON.stringify({ horizon_days, random_seed }),
  });
  state.lastRun = result;
  renderMetrics(result.summary_metrics);
  setupPlayback(result);
  renderAudit(result);
  document.getElementById("set-baseline").disabled = state.baselineSessionId !== null;
  document.getElementById("run-compare").disabled = state.baselineSessionId === null;
  updateScenarioStepper();
}

// ---- Comparison panel (Task 8) ----------------------------------------------

async function pinBaseline() {
  state.baselineSessionId = state.sessionId;
  state.baselineRunId = state.lastRun ? state.lastRun.simulation_run_id : null;
  const child = await api(`/api/sessions/${state.baselineSessionId}/fork`, {
    method: "POST",
    body: JSON.stringify({ name: "Alternative scenario" }),
  });
  state.sessionId = child.simulation_session_id;
  state.lastRun = null;
  state.events = child.scenario_events;
  renderEvents();
  document.getElementById("session-info").textContent =
    `Baseline ${state.baselineSessionId.slice(0, 8)}… pinned · ` +
    `editing Alternative ${state.sessionId.slice(0, 8)}…`;
  document.getElementById("event-form").hidden = false;
  document.getElementById("run-form").hidden = false;
  document.getElementById("run-compare").disabled = false;
  document.getElementById("set-baseline").disabled = true;
  document.getElementById("comparison-table").textContent =
    `Baseline pinned (${state.baselineSessionId.slice(0, 8)}…). Add events on the left, then click "Compare with baseline".`;
  updateScenarioStepper();
}

async function runComparison() {
  const horizon_days = Number(document.getElementById("horizon").value);
  const random_seed = Number(document.getElementById("seed").value);
  const body = {
    baseline: { session_id: state.baselineSessionId, horizon_days, random_seed },
    alternative: { session_id: state.sessionId, horizon_days, random_seed },
  };
  const result = await api("/api/compare", {
    method: "POST",
    body: JSON.stringify(body),
  });
  renderComparison(result.comparison);
  updateScenarioStepper();
}

/**
 * Execute a full 1-click baseline vs alternative comparison directly in Scenario Lab.
 */
async function quickComparePreset(presetKind) {
  const horizon_days = Number(document.getElementById("horizon")?.value || 30);
  const random_seed = Number(document.getElementById("seed")?.value || 42);

  // Step 1: Create a clean Baseline session matching the current DataSnapshot.
  const baseline = await api("/api/sessions", {
    method: "POST",
    body: JSON.stringify({ name: "Baseline (Current Capacity)" }),
  });
  state.baselineSessionId = baseline.simulation_session_id;
  state.baselineRunId = null;

  // Step 2: Fork an isolated Alternative session and inject the selected intervention.
  const altLabels = {
    warehouse_1: "Alternative (+1 Warehouse Worker)",
    warehouse_2: "Alternative (+2 Warehouse Workers)",
    supplier: "Alternative (Expedite Supplier -3d)",
  };
  const child = await api(`/api/sessions/${state.baselineSessionId}/fork`, {
    method: "POST",
    body: JSON.stringify({ name: altLabels[presetKind] || "Alternative scenario" }),
  });
  state.sessionId = child.simulation_session_id;

  let updatedAlt;
  if (presetKind === "warehouse_2") {
    updatedAlt = await api(`/api/sessions/${state.sessionId}/events`, {
      method: "POST",
      body: JSON.stringify({
        event_type: "resource_capacity_changed",
        effective_day: "0",
        resource_type: "warehouse_staff",
        capacity_delta: 2,
      }),
    });
  } else {
    const presetName = presetKind === "supplier" ? "expedited_supplier_delivery" : "warehouse_capacity_increase";
    updatedAlt = await api(`/api/sessions/${state.sessionId}/events/preset`, {
      method: "POST",
      body: JSON.stringify({ preset: presetName }),
    });
  }
  state.events = updatedAlt.scenario_events || [];

  // Step 3: Reveal custom forms & update state so user can tweak further if desired.
  const eventForm = document.getElementById("event-form");
  const runForm = document.getElementById("run-form");
  if (eventForm) eventForm.hidden = false;
  if (runForm) runForm.hidden = false;
  document.getElementById("session-info").textContent =
    `Quick Compare active · Baseline ${state.baselineSessionId.slice(0, 8)}… vs ${altLabels[presetKind] || "Alternative"} (${state.sessionId.slice(0, 8)}…)`;
  document.getElementById("set-baseline").disabled = true;
  document.getElementById("run-compare").disabled = false;
  renderEvents();

  // Step 4: Execute matched Baseline vs Alternative compare + full alternative trace run.
  const [compareResult, altRun] = await Promise.all([
    api("/api/compare", {
      method: "POST",
      body: JSON.stringify({
        baseline: { session_id: state.baselineSessionId, horizon_days, random_seed },
        alternative: { session_id: state.sessionId, horizon_days, random_seed },
      }),
    }),
    api(`/api/sessions/${state.sessionId}/run`, {
      method: "POST",
      body: JSON.stringify({ horizon_days, random_seed }),
    }),
  ]);

  state.lastRun = altRun;
  renderComparison(compareResult.comparison);
  renderMetrics(altRun.summary_metrics);
  setupPlayback(altRun);
  renderAudit(altRun);
  updateScenarioStepper();
}

function renderComparison(comparison) {
  const container = document.getElementById("comparison-table");
  container.innerHTML = "";
  const table = el("table");
  const head = el("tr");
  ["Metric", "Baseline", "Alternative", "Delta"].forEach((h) =>
    head.appendChild(el("th", null, h))
  );
  table.appendChild(head);
  for (const [key, row] of Object.entries(comparison)) {
    const tr = el("tr");
    tr.appendChild(el("td", null, humanize(key)));
    tr.appendChild(el("td", "mono", row.baseline));
    tr.appendChild(el("td", "mono", row.alternative));
    const diffNum = Number(row.difference);
    const diffClass = Number.isNaN(diffNum) || diffNum === 0
      ? "mono delta-neutral"
      : diffNum > 0
        ? "mono delta-pos"
        : "mono delta-neg";
    const diffText = diffNum > 0 && !String(row.difference).startsWith("+")
      ? `+${row.difference}`
      : String(row.difference);
    tr.appendChild(el("td", diffClass, diffText));
    table.appendChild(tr);
  }
  container.appendChild(table);
}

// ---- Trace playback (Task 9) ------------------------------------------------

function setupPlayback(result) {
  stopPlayback();
  const trace = result.event_trace;
  state.playback.trace = trace;
  state.playback.index = 0;
  state.playback.hours = trace.map((t) => Number(t.simulated_hour));
  const scrub = document.getElementById("scrub");
  scrub.max = String(Math.max(trace.length - 1, 0));
  scrub.value = "0";
  scrub.disabled = trace.length === 0;
  document.getElementById("play").disabled = trace.length === 0;
  document.getElementById("pause").disabled = trace.length === 0;
  document.getElementById("step").disabled = trace.length === 0;
  renderUtilization(result.summary_metrics.resource_utilization);
  applyPlaybackFrame(0);
}

function clearActiveNodes() {
  document.querySelectorAll(".node.active").forEach((n) => n.classList.remove("active"));
}

function applyPlaybackFrame(index) {
  const trace = state.playback.trace;
  if (trace.length === 0) return;
  const bounded = Math.max(0, Math.min(index, trace.length - 1));
  state.playback.index = bounded;
  const event = trace[bounded];
  clearActiveNodes();
  const nodeId = event.node_id;
  if (nodeId) {
    const chain = document.querySelector(`.node-chain[data-process-id="${event.process_id}"]`);
    if (chain) {
      const processDetails = chain.closest("details.process-flow");
      if (processDetails) processDetails.open = true;
      const node = chain.querySelector(`.node[data-node-id="${nodeId}"]`);
      if (node) node.classList.add("active");
    }
  }
  document.getElementById("scrub").value = String(bounded);
  document.getElementById("clock").textContent =
    `hour ${event.simulated_hour} · seq ${event.sequence} · ${event.event_type}`;
  const spotlight = document.getElementById("playback-spotlight");
  if (spotlight) {
    spotlight.innerHTML = "";
    spotlight.classList.remove("muted");
    spotlight.appendChild(el("span", "status-pill tone-info", `Seq #${event.sequence}`));
    spotlight.appendChild(el("span", "mono", `Hour ${event.simulated_hour}`));
    spotlight.appendChild(el("b", null, humanize(event.event_type)));
    if (event.process_id) spotlight.appendChild(el("span", "muted", humanize(event.process_id)));
    if (event.node_id) spotlight.appendChild(el("span", "mono status-pill tone-neutral", event.node_id));
    if (event.object_id) spotlight.appendChild(el("span", "mono", `Object: ${event.object_id}`));
  }
}

function stepPlayback() {
  applyPlaybackFrame(state.playback.index + 1);
}

function playPlayback() {
  stopPlayback();
  state.playback.timer = window.setInterval(() => {
    if (state.playback.index >= state.playback.trace.length - 1) {
      stopPlayback();
      return;
    }
    applyPlaybackFrame(state.playback.index + 1);
  }, 400);
}

function stopPlayback() {
  if (state.playback.timer !== null) {
    window.clearInterval(state.playback.timer);
    state.playback.timer = null;
  }
}

function renderUtilization(utilization) {
  const container = document.getElementById("utilization");
  container.innerHTML = "";
  for (const [resource, value] of Object.entries(utilization || {})) {
    const meter = el("div", "utilization-meter");
    meter.appendChild(el("div", "muted", `${resource}: ${value}`));
    const bar = el("div", "utilization-bar");
    const fill = el("div", "utilization-fill");
    const pct = Math.max(0, Math.min(100, Number(value) * 100));
    fill.style.width = `${pct}%`;
    bar.appendChild(fill);
    meter.appendChild(bar);
    container.appendChild(meter);
  }
}

function renderTable(containerId, headers, rows) {
  const container = document.getElementById(containerId);
  container.innerHTML = "";
  const table = el("table");
  const head = el("tr");
  headers.forEach((header) => head.appendChild(el("th", null, header)));
  table.appendChild(head);
  rows.forEach((row) => {
    const tr = el("tr");
    row.forEach((value) => tr.appendChild(el("td", "mono", String(value))));
    table.appendChild(tr);
  });
  container.appendChild(table);
}

function renderAudit(result) {
  const evidence = document.getElementById("audit-evidence");
  evidence.textContent =
    `Simulated State · snapshot ${result.snapshot_hash} · process ${result.process_definition_hash} · ` +
    `scenario ${result.scenario_event_hash} · result ${result.result_hash} · ` +
    `horizon ${result.horizon_days} days · seed ${result.random_seed} · ` +
    `Actual State unchanged: ${result.actual_state_unchanged}`;
  renderTable(
    "trace-table",
    ["seq", "hour", "process", "node", "event", "object"],
    result.event_trace.slice(0, 100).map((event) => [
      event.sequence,
      event.simulated_hour,
      event.process_id,
      event.node_id || "system",
      event.event_type,
      event.object_id,
    ])
  );
  renderTable(
    "accounting-table",
    ["hour", "event", "object", "balanced lines"],
    result.accounting_impacts.slice(0, 100).map((impact) => [
      impact.simulated_hour,
      impact.event_type,
      impact.object_id,
      impact.lines
        .map((line) => `${line.account}: Dr ${line.debit} / Cr ${line.credit}`)
        .join("; "),
    ])
  );
}

// ---- Business module views -------------------------------------------------

function moduleData(envelope) {
  if (!envelope || envelope.schema_version !== "business-modules-v1") {
    throw new Error("Unsupported business module response contract");
  }
  return envelope.data;
}

function formatSgd(value) {
  return new Intl.NumberFormat("en-SG", {
    style: "currency",
    currency: "SGD",
    maximumFractionDigits: 0,
  }).format(Number(value));
}

function formatNumber(value, maximumFractionDigits = 0) {
  return new Intl.NumberFormat("en-SG", { maximumFractionDigits }).format(Number(value));
}

function formatPercent(value) {
  return `${(Number(value) * 100).toFixed(1)}%`;
}

function humanize(value) {
  return String(value)
    .replaceAll("_", " ")
    .replace(/\b\w/g, (letter) => letter.toUpperCase());
}

function renderModuleStats(containerId, entries) {
  const container = document.getElementById(containerId);
  container.classList.remove("loading-block");
  container.innerHTML = "";
  entries.forEach(([label, value, tone = ""]) => {
    const card = el("div", `module-stat ${tone}`.trim());
    card.appendChild(el("strong", null, String(value)));
    card.appendChild(el("span", null, label));
    container.appendChild(card);
  });
}

function renderDistribution(containerId, rows, total) {
  const container = document.getElementById(containerId);
  container.innerHTML = "";
  rows.forEach(([label, value, tone = ""]) => {
    const row = el("div", "distribution-row");
    const heading = el("div", "distribution-label");
    heading.appendChild(el("span", null, humanize(label)));
    heading.appendChild(el("b", null, String(value)));
    row.appendChild(heading);
    const track = el("div", "distribution-track");
    const fill = el("div", `distribution-fill ${tone}`.trim());
    fill.style.width = `${total ? Math.max(2, Number(value) / total * 100) : 0}%`;
    track.appendChild(fill);
    row.appendChild(track);
    container.appendChild(row);
  });
}

function renderValueBars(containerId, rows, formatter = (value) => String(value)) {
  const container = document.getElementById(containerId);
  container.innerHTML = "";
  const maximum = Math.max(...rows.map(([, value]) => Math.abs(Number(value))), 1);
  rows.forEach(([label, value, tone = ""]) => {
    const row = el("div", "value-bar-row");
    const copy = el("div", "value-bar-copy");
    copy.appendChild(el("span", null, label));
    copy.appendChild(el("b", null, formatter(value)));
    row.appendChild(copy);
    const track = el("div", "value-bar-track");
    const fill = el("div", `value-bar-fill ${tone}`.trim());
    fill.style.width = `${Math.max(4, Math.abs(Number(value)) / maximum * 100)}%`;
    track.appendChild(fill);
    row.appendChild(track);
    container.appendChild(row);
  });
}

/**
 * Render the Data & BI executive KPI cards and 4 summary charts from GET /api/overview.
 */
function renderOverview(payload) {
  // Step 1: Populate top headline KPIs from the consolidated snapshot summary.
  const h = payload.headline;
  renderModuleStats("overview-kpis", [
    ["Current order value", formatSgd(h.current_order_value)],
    ["Sales backlog", formatNumber(h.backlog_count), "attention"],
    ["Reorder candidates", formatNumber(h.reorder_candidate_count), "attention"],
    ["Cash balance", formatSgd(h.cash)],
    ["Fulfilment rate", formatPercent(h.fulfilment_rate)],
    ["Overdue orders", formatNumber(h.overdue_orders), "critical"],
  ]);

  // Step 2: Render order pipeline and inventory risk distribution bars.
  const c = payload.charts;
  renderDistribution(
    "overview-order-status",
    Object.entries(c.order_status.counts),
    c.order_status.total,
  );
  const riskOrder = ["critical", "high", "medium", "low"];
  renderDistribution(
    "overview-inventory-risk",
    riskOrder
      .filter((risk) => Object.hasOwn(c.inventory_risk.counts, risk))
      .map((risk) => [risk, c.inventory_risk.counts[risk], risk]),
    c.inventory_risk.total,
  );

  // Step 3: Render financial position and process workload value bars.
  const f = c.financial_position;
  renderValueBars("overview-financial-position", [
    ["Cash", f.cash],
    ["Receivables", f.accounts_receivable],
    ["Payables", f.accounts_payable, "attention"],
    ["Working capital", f.working_capital],
  ], formatSgd);
  renderValueBars(
    "overview-process-workload",
    Object.entries(c.process_workload).map(([label, value]) => [humanize(label), value]),
    (value) => formatNumber(value),
  );
}

function renderOperations(data) {
  const s = data.summary;
  renderModuleStats("operations-kpis", [
    ["Business objects", formatNumber(s.business_object_count)],
    ["Processes", formatNumber(s.process_count)],
    ["Active steps", formatNumber(s.active_node_count)],
    ["Resource pools", formatNumber(s.resource_count)],
    ["Order to cash", formatNumber(s.order_to_cash_objects)],
    ["Procure to pay", formatNumber(s.procure_to_pay_objects)],
  ]);
  renderTable(
    "operations-nodes",
    ["Current process step", "Objects"],
    data.objects_by_current_node.map((row) => [humanize(row.node_id), row.object_count])
  );
  renderTable(
    "operations-resources",
    ["Process", "Step", "Resource", "Capacity", "Origin"],
    data.resources.map((row) => [
      humanize(row.process_id),
      humanize(row.node_id),
      humanize(row.resource_type),
      formatNumber(row.capacity_units),
      humanize(row.data_origin),
    ])
  );
  document.getElementById("operations-note").textContent = data.measurement_note;
}

/**
 * Load consolidated BI summary and Operations snapshot metrics in one HTTP call.
 */
async function loadOverview() {
  const payload = await api("/api/overview");
  renderOverview(payload);
  renderOperations(payload.operations);
}

// ---- Assistant chat (Task 10) -----------------------------------------------

function appendTextNode(parent, text) {
  if (!text) return;
  if (typeof document.createTextNode === "function") {
    parent.appendChild(document.createTextNode(text));
  } else {
    parent.appendChild(el("span", null, text));
  }
}

/**
 * Render inline Markdown (**bold**, *italic*, `code`, [label](https://...)) using safe DOM nodes.
 */
function renderInlineMarkdown(parent, text) {
  const tokenPattern = /(\*\*[^*\n]+\*\*|`[^`\n]+`|\[[^\]\n]+\]\([^)\s]+\)|\*[^*\n]+\*)/g;
  let lastIndex = 0;
  let match;
  while ((match = tokenPattern.exec(text)) !== null) {
    if (match.index > lastIndex) {
      appendTextNode(parent, text.slice(lastIndex, match.index));
    }
    const token = match[0];
    if (token.startsWith("**") && token.endsWith("**")) {
      parent.appendChild(el("strong", null, token.slice(2, -2)));
    } else if (token.startsWith("`") && token.endsWith("`")) {
      parent.appendChild(el("code", "md-inline-code", token.slice(1, -1)));
    } else if (token.startsWith("*") && token.endsWith("*")) {
      parent.appendChild(el("em", null, token.slice(1, -1)));
    } else if (token.startsWith("[")) {
      const splitIdx = token.indexOf("](");
      const label = token.slice(1, splitIdx);
      const rawUrl = token.slice(splitIdx + 2, -1);
      let parsedUrl = null;
      try {
        parsedUrl = new URL(rawUrl);
      } catch {
        parsedUrl = null;
      }
      if (parsedUrl && ["http:", "https:"].includes(parsedUrl.protocol)) {
        const anchor = el("a", "md-link", label);
        anchor.href = parsedUrl.href;
        anchor.target = "_blank";
        anchor.rel = "noopener noreferrer";
        parent.appendChild(anchor);
      } else {
        appendTextNode(parent, token);
      }
    }
    lastIndex = tokenPattern.lastIndex;
  }
  if (lastIndex < text.length) {
    appendTextNode(parent, text.slice(lastIndex));
  }
}

/**
 * Safely convert Markdown text to semantic DOM elements (headings, tables, lists, code, quotes).
 * Uses textContent/createElement only — never innerHTML — so model output cannot inject HTML/XSS.
 */
function renderMarkdownInto(container, markdownText) {
  const normalized = String(markdownText || "").replace(/\r\n/g, "\n");
  const lines = normalized.split("\n");
  let i = 0;

  const isTableSeparator = (line) => /^\s*\|?(\s*:?-{2,}:?\s*\|)+\s*:?-{2,}:?\s*\|?\s*$/.test(line);
  const splitCells = (line) =>
    line.trim().replace(/^\|/, "").replace(/\|$/, "").split("|").map((c) => c.trim());

  while (i < lines.length) {
    const line = lines[i];
    if (!line.trim()) {
      i += 1;
      continue;
    }

    // Step 1: Fenced code block (``` ... ```).
    if (line.trim().startsWith("```")) {
      const codeLines = [];
      i += 1;
      while (i < lines.length && !lines[i].trim().startsWith("```")) {
        codeLines.push(lines[i]);
        i += 1;
      }
      if (i < lines.length) i += 1;
      const pre = el("pre", "md-code-block");
      pre.appendChild(el("code", null, codeLines.join("\n")));
      container.appendChild(pre);
      continue;
    }

    // Step 2: ATX headings (# .. ####).
    const headingMatch = line.match(/^(#{1,4})\s+(.+)$/);
    if (headingMatch) {
      const level = headingMatch[1].length;
      const heading = el(`h${Math.min(4, Math.max(1, level))}`, "md-heading");
      renderInlineMarkdown(heading, headingMatch[2].trim());
      container.appendChild(heading);
      i += 1;
      continue;
    }

    // Step 3: Markdown pipe table (header + --- separator + body rows).
    if (line.includes("|") && i + 1 < lines.length && isTableSeparator(lines[i + 1])) {
      const table = el("table", "md-table");
      const thead = el("thead");
      const headerRow = el("tr");
      splitCells(line).forEach((cell) => {
        const th = el("th");
        renderInlineMarkdown(th, cell);
        headerRow.appendChild(th);
      });
      thead.appendChild(headerRow);
      table.appendChild(thead);
      i += 2;
      const tbody = el("tbody");
      while (i < lines.length && lines[i].includes("|") && lines[i].trim()) {
        const tr = el("tr");
        splitCells(lines[i]).forEach((cell) => {
          const td = el("td");
          renderInlineMarkdown(td, cell);
          tr.appendChild(td);
        });
        tbody.appendChild(tr);
        i += 1;
      }
      table.appendChild(tbody);
      container.appendChild(table);
      continue;
    }

    // Step 4: Blockquote (> ...).
    if (/^\s*>\s?/.test(line)) {
      const quote = el("blockquote", "md-quote");
      const parts = [];
      while (i < lines.length && /^\s*>\s?/.test(lines[i])) {
        parts.push(lines[i].replace(/^\s*>\s?/, ""));
        i += 1;
      }
      renderInlineMarkdown(quote, parts.join(" "));
      container.appendChild(quote);
      continue;
    }

    // Step 5: Unordered (- / *) or ordered (1.) lists.
    if (/^\s*[-*]\s+/.test(line)) {
      const ul = el("ul", "md-list");
      while (i < lines.length && /^\s*[-*]\s+/.test(lines[i])) {
        const li = el("li");
        renderInlineMarkdown(li, lines[i].replace(/^\s*[-*]\s+/, ""));
        ul.appendChild(li);
        i += 1;
      }
      container.appendChild(ul);
      continue;
    }
    if (/^\s*\d+\.\s+/.test(line)) {
      const ol = el("ol", "md-list");
      while (i < lines.length && /^\s*\d+\.\s+/.test(lines[i])) {
        const li = el("li");
        renderInlineMarkdown(li, lines[i].replace(/^\s*\d+\.\s+/, ""));
        ol.appendChild(li);
        i += 1;
      }
      container.appendChild(ol);
      continue;
    }

    // Step 6: Horizontal rule.
    if (/^\s*([-*_])\1{2,}\s*$/.test(line)) {
      container.appendChild(el("hr", "md-hr"));
      i += 1;
      continue;
    }

    // Step 7: Regular paragraph collecting contiguous non-block lines.
    const paraLines = [];
    while (
      i < lines.length &&
      lines[i].trim() &&
      !lines[i].trim().startsWith("```") &&
      !/^(#{1,4})\s+/.test(lines[i]) &&
      !/^\s*[-*]\s+/.test(lines[i]) &&
      !/^\s*\d+\.\s+/.test(lines[i]) &&
      !/^\s*>\s?/.test(lines[i]) &&
      !(lines[i].includes("|") && i + 1 < lines.length && isTableSeparator(lines[i + 1]))
    ) {
      paraLines.push(lines[i].trim());
      i += 1;
    }
    const p = el("p", "md-paragraph");
    renderInlineMarkdown(p, paraLines.join(" "));
    container.appendChild(p);
  }
}

function appendChat(role, text) {
  document.getElementById("assistant-welcome").hidden = true;
  const log = document.getElementById("chat-log");
  const msg = el("div", `chat-message ${role}`);
  msg.dataset.rawText = text;
  if (role === "assistant") {
    renderMarkdownInto(msg, text);
  } else {
    msg.textContent = text;
  }
  msg.setAttribute?.("aria-label", role === "user" ? "You" : "Business Coordinator");
  log.appendChild(msg);
  document.querySelector(".assistant-conversation")?.scrollTo?.({ top: log.scrollHeight, behavior: "smooth" });
  return msg;
}

/**
 * Jump directly from an AI Evidence link into the Data & BI Table Explorer pre-filtered to source rows.
 */
function navigateToDataTable(tableId, searchQuery = "") {
  showFunctionPage("overview");
  setBiView("tables");
  state.tableSearch = searchQuery || "";
  const searchInput = document.getElementById("data-table-search");
  if (searchInput) searchInput.value = state.tableSearch;
  if (tableId && state.dataTables.some((t) => t.id === tableId)) {
    selectDataTable(tableId);
  } else {
    renderActiveDataTable();
  }
  document.getElementById("data-explorer-panel")?.scrollIntoView?.({ behavior: "smooth", block: "start" });
}

/**
 * Jump from an AI Evidence link into the Process Operation Model and highlight the relevant object/node.
 */
function navigateToProcessObject(objectNumber = "", nodeId = "") {
  showFunctionPage("operations");
  const model = state.operationModel;
  if (objectNumber && model?.objects?.some((o) => o.object_number === objectNumber)) {
    selectTracedObject(objectNumber);
  } else if (nodeId && model?.lanes) {
    for (const lane of model.lanes) {
      const q = (lane.queues || []).find((item) => item.node_id === nodeId);
      if (q) {
        selectProcessNode(lane, q);
        break;
      }
    }
  }
  document.getElementById("processes-panel")?.scrollIntoView?.({ behavior: "smooth", block: "start" });
}

function summarizeEvidenceItem(item) {
  const facts = [];
  if (item.status === "error") {
    facts.push(item.error_message || item.error_code || "Tool execution error");
    return facts;
  }
  const d = item.data || {};
  const s = d.summary || {};
  if (s.sales_order_count !== undefined) {
    facts.push(`Orders: ${s.sales_order_count} total, ${s.backlog_count ?? 0} in backlog`);
  }
  if (s.low_stock_sku_count !== undefined) {
    facts.push(`Low-stock SKUs: ${s.low_stock_sku_count}`);
  }
  if (d.sales_order_count !== undefined) {
    facts.push(`Orders: ${d.sales_order_count} total, ${d.backlog_count ?? 0} in backlog`);
  }
  if (d.activated_skill) {
    const unlocked = Array.isArray(d.unlocked_tools) && d.unlocked_tools.length
      ? ` -> unlocked ${d.unlocked_tools.join(", ")}`
      : "";
    facts.push(`Activated skill: ${d.activated_skill}${unlocked}`);
  }
  if (Array.isArray(d.tables)) {
    facts.push(`Data catalog: ${d.tables.map((t) => humanize(t.table)).join(", ")}`);
  }
  if (d.matched_count !== undefined && d.table) {
    facts.push(`${humanize(d.table)}: ${d.matched_count} matched (${d.returned_count ?? d.groups?.length ?? 0} shown)`);
  } else if (d.records && Array.isArray(d.records)) {
    facts.push(`Matched records: ${d.records.length}`);
  }
  if (d.verdict && d.comparison?.ending_backlog) {
    facts.push(
      `Backlog: ${d.comparison.ending_backlog.baseline} -> ${d.comparison.ending_backlog.alternative} (${humanize(d.verdict)})`
    );
  } else if (d.simulation_comparison?.metrics?.ending_backlog) {
    const eb = d.simulation_comparison.metrics.ending_backlog;
    facts.push(`Backlog: ${eb.baseline} -> ${eb.alternative} (simulated)`);
  }
  return facts;
}

// AI datasets computed by the operation model (no Data & BI table of their own).
const OPERATION_MODEL_VIEWS = new Set(["process_orders", "process_steps", "resource_pools", "stock_positions"]);

function evidenceTargetRefs(item) {
  const refs = [];
  const d = item.data || {};
  const tool = item.tool_name || "";

  // Map tool family and payload identifiers to exact Data & BI table, Process Model, or Scenario Lab deep links.
  if (tool === "inspect_snapshot") {
    refs.push({ label: "View Sales Orders →", kind: "table", tableId: "sales_orders", query: "" });
    refs.push({ label: "Open Process Model →", kind: "process", objectNumber: "", nodeId: "" });
  }
  if (tool === "query_snapshot_records") {
    const tbl = d.table || d.dataset || "sales_orders";
    if (OPERATION_MODEL_VIEWS.has(tbl)) {
      refs.push({ label: "Open Process Model →", kind: "process", objectNumber: "", nodeId: "" });
    } else {
      refs.push({ label: `View ${humanize(tbl)} →`, kind: "table", tableId: tbl, query: "" });
    }
    const firstOrder = Array.isArray(d.records)
      ? d.records.map((r) => r.object_number || r.order_number).find(Boolean) || ""
      : "";
    if (firstOrder) {
      refs.push({ label: `Trace ${firstOrder} →`, kind: "process", objectNumber: firstOrder, nodeId: "" });
    }
  }
  if (item.state_type === "simulated" || tool === "run_what_if_simulation") {
    refs.push({ label: "Open Scenario Lab →", kind: "simulation" });
  }
  const seen = new Set();
  return refs.filter((r) => {
    const k = `${r.kind}:${r.tableId || ""}:${r.objectNumber || ""}:${r.query || ""}`;
    if (seen.has(k)) return false;
    seen.add(k);
    return true;
  });
}

/**
 * Render readable Evidence Cards with clickable data/process references and collapsible raw audit JSON.
 */
function renderEvidencePanel(reply) {
  const trace = el("details", "chat-evidence");
  const snapShort = reply.snapshot_id ? ` · Snapshot ${String(reply.snapshot_id).slice(0, 8)}` : "";
  trace.appendChild(el("summary", null, `Evidence · ${reply.evidence.length} references${snapShort}`));

  // Step 1: Build readable Evidence Cards for each tool call and expose source data links.
  const cards = el("div", "evidence-cards");
  for (const item of reply.evidence) {
    const card = el("div", "evidence-card");
    const head = el("div", "evidence-card-head");
    head.appendChild(el("strong", null, humanize(item.tool_name || "tool")));
    const scopeLabel = item.status === "error"
      ? "Error"
      : item.state_type === "simulated"
        ? "Simulated"
        : "Actual State";
    const toneClass = item.status === "error"
      ? "tone-bad"
      : item.state_type === "simulated"
        ? "tone-warn"
        : "tone-good";
    head.appendChild(el("span", `status-pill ${toneClass}`, scopeLabel));
    if (item.tool_call_id) {
      head.appendChild(el("span", "mono muted evidence-ref-id", `ref:${String(item.tool_call_id).slice(0, 8)}`));
    }
    card.appendChild(head);

    const facts = summarizeEvidenceItem(item);
    if (facts.length) {
      const factList = el("ul", "evidence-facts");
      facts.forEach((line) => factList.appendChild(el("li", null, line)));
      card.appendChild(factList);
    }

    // Step 2: External web search sources (preserving safe HTTPS-only anchor verification).
    if (item.tool_name === "search_public_events") {
      for (const source of item.data?.sources || []) {
        let url;
        try { url = new URL(source.url); } catch { continue; }
        if (!["http:", "https:"].includes(url.protocol)) continue;
        const link = el("a", null, source.title || source.url);
        link.href = url.href;
        link.target = "_blank";
        link.rel = "noopener noreferrer";
        const row = el("p", "evidence-web-source");
        row.appendChild(link);
        card.appendChild(row);
      }
    }

    // Step 3: Internal deep-link chips pointing to Data Tables, Process Tracer, or full JSON audit.
    const linkRow = el("div", "evidence-links");
    evidenceTargetRefs(item).forEach((ref) => {
      const btn = el("button", "evidence-link-btn", ref.label);
      btn.type = "button";
      btn.addEventListener("click", () => {
        if (ref.kind === "table") navigateToDataTable(ref.tableId, ref.query);
        else if (ref.kind === "simulation") showFunctionPage("simulation");
        else navigateToProcessObject(ref.objectNumber, ref.nodeId);
      });
      linkRow.appendChild(btn);
    });
    if (reply.agent_run_id) {
      const apiLink = el("a", "evidence-link-btn evidence-api-link", "Run JSON ↗");
      apiLink.href = `/api/assistant/runs/${encodeURIComponent(reply.agent_run_id)}`;
      apiLink.target = "_blank";
      apiLink.rel = "noopener noreferrer";
      linkRow.appendChild(apiLink);
    }
    if (linkRow.children.length) card.appendChild(linkRow);
    cards.appendChild(card);
  }
  trace.appendChild(cards);

  // Step 4: Tuck full raw JSON inside a secondary developer disclosure so cards stay clean.
  const rawDetails = el("details", "raw-evidence-json");
  rawDetails.appendChild(el("summary", null, "Raw audit JSON (developer view)"));
  rawDetails.appendChild(el("pre", null, JSON.stringify({
    agent_run_id: reply.agent_run_id,
    tool_calls: reply.evidence,
  }, null, 2)));
  trace.appendChild(rawDetails);
  return trace;
}

function fillAssistantPrompt(prompt) {
  const input = document.getElementById("chat-input");
  input.value = prompt;
  input.focus?.();
}

function handleAssistantComposerKeydown(event) {
  if (event.key !== "Enter" || event.shiftKey || event.isComposing) return;
  event.preventDefault();
  document.getElementById("chat-form").requestSubmit?.();
}

/**
 * Format tool arguments cleanly for live tool-call indicators (hiding internal UUID noise).
 */
function formatToolArgsBrief(args) {
  if (!args || typeof args !== "object") return "";
  const parts = [];
  for (const [key, val] of Object.entries(args)) {
    if (key === "snapshot_id" || val === null || val === undefined || val === "") continue;
    const raw = typeof val === "object" ? JSON.stringify(val) : String(val);
    const shortVal = raw.length > 36 ? `${raw.slice(0, 33)}…` : raw;
    parts.push(`${key}=${shortVal}`);
    if (parts.length >= 3) break;
  }
  return parts.join(" · ");
}

/**
 * Create a live collapsible tool-call strip inside the AI chat log while a turn streams.
 */
function createToolActivityBox() {
  const details = el("details", "chat-tool-activity");
  details.open = true;
  const summary = el("summary", "tool-activity-summary", "Running tools…");
  const list = el("div", "tool-activity-list");
  details.appendChild(summary);
  details.appendChild(list);
  return { details, summary, list, items: new Map(), ordered: [] };
}

/**
 * Insert or update one live tool execution pill as `tool_start` / `tool_result` SSE arrive.
 */
function upsertToolActivityItem(box, event) {
  const key = event.call_id || `${event.tool_name}-${box.ordered.length}`;
  let entry = box.items.get(key);
  if (!entry) {
    const row = el("div", "tool-activity-item running");
    const badge = el("span", "tool-activity-state", "Running");
    const nameEl = el("strong", null, humanize(event.tool_name || "tool"));
    const argBrief = formatToolArgsBrief(event.arguments);
    const argsEl = el("span", "mono muted tool-activity-args", argBrief);
    row.appendChild(badge);
    row.appendChild(nameEl);
    if (argBrief) row.appendChild(argsEl);
    box.list.appendChild(row);
    entry = { row, badge, status: "running" };
    box.items.set(key, entry);
    box.ordered.push(entry);
  }
  if (event.type === "tool_result") {
    const ok = event.status !== "error";
    entry.status = ok ? "done" : "error";
    entry.row.classList.toggle("running", false);
    entry.row.classList.toggle("done", ok);
    entry.row.classList.toggle("error", !ok);
    entry.badge.textContent = ok ? "Done" : "Error";
  }
  const doneCount = box.ordered.filter((item) => item.status !== "running").length;
  const runningCount = box.ordered.length - doneCount;
  box.summary.textContent = runningCount > 0
    ? `Running ${humanize(event.tool_name || "tool")} (${doneCount}/${box.ordered.length} done)…`
    : `Called ${box.ordered.length} ${box.ordered.length === 1 ? "tool" : "tools"}`;
}

/**
 * Parse a Server-Sent Events (SSE) ReadableStream from `/api/assistant/stream` and dispatch handlers.
 */
async function consumeAssistantSseStream(response, handlers) {
  const reader = response.body.getReader();
  const decoder = typeof TextDecoder === "function" ? new TextDecoder("utf-8") : null;
  let buffer = "";

  const dispatchFrame = (rawFrame) => {
    const dataLines = rawFrame
      .split(/\r?\n/)
      .filter((line) => line.startsWith("data:"))
      .map((line) => line.slice(5).trimStart());
    if (!dataLines.length) return;
    const payload = JSON.parse(dataLines.join("\n"));
    handlers.onEvent?.(payload);
  };

  while (true) {
    const { done, value } = await reader.read();
    if (done) break;
    buffer += decoder ? decoder.decode(value, { stream: true }) : String(value || "");
    const frames = buffer.split(/\r?\n\r?\n/);
    buffer = frames.pop() ?? "";
    for (const frame of frames) {
      if (frame.trim()) dispatchFrame(frame);
    }
  }
  if (buffer.trim()) {
    dispatchFrame(buffer);
  }
}

async function sendChat(event) {
  event.preventDefault();
  const input = document.getElementById("chat-input");
  const message = input.value.trim();
  if (!message || state.chatBusy) return;
  appendChat("user", message);
  input.value = "";
  state.chatBusy = true;
  const button = document.querySelector("#chat-form button");
  button.disabled = true;
  button.setAttribute?.("aria-label", "Coordinator is working");

  const log = document.getElementById("chat-log");
  const convBox = document.querySelector(".assistant-conversation");
  let activityBox = null;
  let liveMessage = null;
  let streamedText = "";

  try {
    // Step 1: Request SSE stream from /api/assistant/stream (fallback cleanly if non-SSE JSON).
    const response = await fetch("/api/assistant/stream", {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        Accept: "text/event-stream",
      },
      body: JSON.stringify({
        message,
        conversation_id: state.conversationId,
        session_id: state.sessionId,
        run_id: state.lastRun ? state.lastRun.simulation_run_id : null,
      }),
    });
    if (!response.ok) {
      const detail = await response.text();
      throw new Error(`${response.status}: ${detail}`);
    }

    const contentType = response.headers?.get?.("content-type") || "";
    const canStream = Boolean(response.body && typeof response.body.getReader === "function")
      && !contentType.includes("application/json");

    if (!canStream) {
      // Fallback for test mocks or non-streaming JSON responses.
      const reply = await response.json();
      const responseMessage = appendChat("assistant", reply.reply);
      responseMessage.dataset.status = reply.status;
      state.conversationId = reply.conversation_id;
      if (Array.isArray(reply.evidence) && reply.evidence.length) {
        log.appendChild(renderEvidencePanel(reply));
      }
      return;
    }

    // Step 2: Create the live assistant bubble immediately so thinking/tool progress is visible.
    liveMessage = appendChat("assistant", "");
    liveMessage.classList.add("streaming");
    liveMessage.appendChild(el("p", "md-paragraph muted", "Thinking…"));

    let finalPayload = null;
    let streamError = null;

    // Step 3: Process live SSE frames (status, tool_start, tool_result, token, done, error).
    await consumeAssistantSseStream(response, {
      onEvent(ev) {
        if (ev.type === "status" && !streamedText && !activityBox) {
          liveMessage.innerHTML = "";
          liveMessage.appendChild(el("p", "md-paragraph muted", `Analysing (round ${ev.round || 1})…`));
        } else if (ev.type === "tool_start" || ev.type === "tool_result") {
          if (!activityBox) {
            activityBox = createToolActivityBox();
            log.insertBefore ? log.insertBefore(activityBox.details, liveMessage) : log.appendChild(activityBox.details);
          }
          upsertToolActivityItem(activityBox, ev);
          // Reset pre-tool scratch text if the model switches to tool calls before final answer.
          if (ev.type === "tool_start" && streamedText) {
            streamedText = "";
          }
          convBox?.scrollTo?.({ top: log.scrollHeight, behavior: "smooth" });
        } else if (ev.type === "stream_reset") {
          // Primary LLM aborted after partial output; reset bubble before streaming fallback reply.
          streamedText = "";
          liveMessage.innerHTML = "";
          liveMessage.dataset.rawText = "";
          liveMessage.appendChild(el("p", "md-paragraph muted", "Switching to fallback model…"));
          convBox?.scrollTo?.({ top: log.scrollHeight, behavior: "smooth" });
        } else if (ev.type === "token" && ev.delta) {
          streamedText += ev.delta;
          liveMessage.innerHTML = "";
          liveMessage.dataset.rawText = streamedText;
          renderMarkdownInto(liveMessage, streamedText);
          convBox?.scrollTo?.({ top: log.scrollHeight, behavior: "smooth" });
        } else if (ev.type === "done") {
          finalPayload = ev.payload;
        } else if (ev.type === "error") {
          streamError = ev.detail || "Streaming failed";
        }
      },
    });

    if (streamError) {
      throw new Error(streamError);
    }
    if (!finalPayload) {
      throw new Error("Stream ended without a final response payload");
    }

    // Step 4: Finalize bubble with persisted Markdown reply, collapse tool strip, and attach Evidence cards.
    liveMessage.classList.remove("streaming");
    liveMessage.innerHTML = "";
    liveMessage.dataset.rawText = finalPayload.reply || "";
    liveMessage.dataset.status = finalPayload.status;
    renderMarkdownInto(liveMessage, finalPayload.reply || "");
    if (activityBox) {
      activityBox.details.open = false;
    }
    state.conversationId = finalPayload.conversation_id;
    if (Array.isArray(finalPayload.evidence) && finalPayload.evidence.length) {
      log.appendChild(renderEvidencePanel(finalPayload));
    }
    convBox?.scrollTo?.({ top: log.scrollHeight, behavior: "smooth" });
  } catch (error) {
    if (liveMessage) {
      liveMessage.classList.remove("streaming");
      liveMessage.innerHTML = "";
      liveMessage.textContent = `Request failed: ${error.message}`;
    } else {
      appendChat("assistant", `Request failed: ${error.message}`);
    }
    throw error;
  } finally {
    state.chatBusy = false;
    button.disabled = false;
    button.setAttribute?.("aria-label", "Send message");
  }
}

async function refreshAssistantStatus(verify = false) {
  const badge = document.getElementById("assistant-badge");
  const pill = document.querySelector(".assistant-status");
  if (verify && badge) badge.textContent = "Testing connection…";
  try {
    const runtime = await api(`/api/assistant/status${verify ? "?verify=true" : ""}`);
    const health = runtime.health || {};
    const status = health.status || (runtime.enabled ? "unverified" : "disabled");
    if (pill?.dataset) pill.dataset.health = status;
    if (status === "connected") {
      const lat = typeof health.latency_ms === "number" ? ` (${health.latency_ms}ms)` : "";
      const fb = runtime.fallback_model ? ` · fb: ${runtime.fallback_model}` : "";
      badge.textContent = `${runtime.model || "OpenAI"} · connected${lat}${fb}`;
    } else if (status === "degraded_fallback") {
      badge.textContent = `fallback: ${health.fallback_model || runtime.fallback_model}`;
    } else if (status === "error") {
      badge.textContent = `${runtime.model || "LLM"} · error`;
    } else if (status === "unverified") {
      badge.textContent = `${runtime.model || "OpenAI"} · unverified`;
    } else {
      badge.textContent = "not configured";
    }
    if (pill && health.error) pill.title = health.error;
    else if (pill) pill.title = `Model: ${runtime.model || "none"} · Status: ${status}`;
    return runtime;
  } catch {
    if (pill?.dataset) pill.dataset.health = "error";
    badge.textContent = "unavailable";
    return null;
  }
}

// ---- Page navigation --------------------------------------------------------

const FUNCTION_PAGES = {
  overview: {
    eyebrow: "POWER BI DATA WORKSPACE",
    title: "Data & BI Overview",
    description: "Inspect uploaded tables, manage rows/schemas, and view business signals.",
  },
  operations: {
    eyebrow: "YAML OPERATION MODEL",
    title: "Process Operation Model",
    description: "Interactive Order-to-Cash & Procure-to-Pay queues, shared pools, and object journeys.",
  },
  simulation: {
    eyebrow: "ISOLATED WHAT-IF SANDBOX",
    title: "Scenario Lab",
    description: "Test staffing or supplier scenarios standalone, compare baselines, and replay execution traces.",
  },
  assistant: {
    eyebrow: "GROUNDED STREAMING ANALYSIS",
    title: "AI Insights",
    description: "Stream grounded answers, live tool calls, and clickable evidence references.",
  },
};

const OUTER_PAGE = {
  overview: "overview",
  operations: "operations",
  simulation: "simulation",
  assistant: "assistant",
};

function showFunctionPage(pageId, updateHash = true) {
  const config = FUNCTION_PAGES[pageId] || FUNCTION_PAGES.overview;
  const resolvedId = FUNCTION_PAGES[pageId] ? pageId : "overview";
  document.querySelectorAll("[data-page]").forEach((view) => {
    const active = view.dataset.page === resolvedId;
    view.hidden = !active;
    view.classList.toggle("active", active);
  });
  document.querySelectorAll("[data-page-target]").forEach((button) => {
    const active = button.dataset.pageTarget === OUTER_PAGE[resolvedId];
    button.classList.toggle("active", active);
    if (active) button.setAttribute("aria-current", "page");
    else button.removeAttribute("aria-current");
  });
  document.getElementById("page-eyebrow").textContent = config.eyebrow;
  document.getElementById("page-title").textContent = config.title;
  document.getElementById("page-description").textContent = config.description;
  document.querySelector(".app-main")?.classList.toggle("assistant-mode", resolvedId === "assistant");
  document.title = `${config.title} · HomeNest`;
  if (updateHash && window.location.hash !== `#${resolvedId}`) {
    window.history.replaceState(null, "", `#${resolvedId}`);
  }
  document.querySelector(".app-main")?.scrollTo?.({ top: 0, behavior: "smooth" });
}

function initFunctionNavigation() {
  document.querySelectorAll("[data-page-target]").forEach((button) => {
    button.addEventListener("click", () => showFunctionPage(button.dataset.pageTarget));
  });
  const requested = window.location.hash.slice(1);
  showFunctionPage(FUNCTION_PAGES[requested] ? requested : "overview", false);
  window.addEventListener("hashchange", () => {
    const pageId = window.location.hash.slice(1);
    if (FUNCTION_PAGES[pageId]) showFunctionPage(pageId, false);
  });
}

// ---- Wiring -----------------------------------------------------------------

function init() {
  initFunctionNavigation();
  document.getElementById("session-form").addEventListener("submit", (event) =>
    runAction("Creating session…", () => createSession(event))
  );
  document.getElementById("event-form").addEventListener("submit", (event) =>
    runAction("Adding scenario event…", () => addEvent(event))
  );
  document.getElementById("event-type").addEventListener("change", renderEventFields);
  document
    .getElementById("preset-warehouse")
    .addEventListener("click", () =>
      runAction("Adding warehouse preset…", () => addPreset("warehouse_capacity_increase"))
    );
  document
    .getElementById("preset-supplier")
    .addEventListener("click", () =>
      runAction("Adding supplier preset…", () => addPreset("expedited_supplier_delivery"))
    );
  document.getElementById("run-form").addEventListener("submit", (event) =>
    runAction("Running deterministic simulation…", () => runSimulation(event))
  );
  document.getElementById("set-baseline").addEventListener("click", () =>
    runAction("Forking an isolated alternative…", pinBaseline)
  );
  document.getElementById("run-compare").addEventListener("click", () =>
    runAction("Comparing isolated sessions…", runComparison)
  );
  document.getElementById("quick-compare-warehouse")?.addEventListener("click", () =>
    runAction("Comparing +1 warehouse worker vs baseline…", () => quickComparePreset("warehouse_1"))
  );
  document.getElementById("quick-compare-warehouse-2")?.addEventListener("click", () =>
    runAction("Comparing +2 warehouse workers vs baseline…", () => quickComparePreset("warehouse_2"))
  );
  document.getElementById("quick-compare-supplier")?.addEventListener("click", () =>
    runAction("Comparing expedited supplier delivery vs baseline…", () => quickComparePreset("supplier"))
  );
  document.getElementById("reset-scenario-btn")?.addEventListener("click", resetScenarioLab);
  document.getElementById("play").addEventListener("click", playPlayback);
  document.getElementById("pause").addEventListener("click", stopPlayback);
  document.getElementById("step").addEventListener("click", stepPlayback);
  document
    .getElementById("scrub")
    .addEventListener("input", (e) => applyPlaybackFrame(Number(e.target.value)));
  document.getElementById("chat-form").addEventListener("submit", (event) =>
    runAction("AI Assistant is analysing…", () => sendChat(event))
  );
  document.getElementById("chat-input").addEventListener("keydown", handleAssistantComposerKeydown);
  document.querySelectorAll("[data-assistant-prompt]").forEach((button) =>
    button.addEventListener("click", () => fillAssistantPrompt(button.dataset.assistantPrompt))
  );
  document.getElementById("export-table-csv").addEventListener("click", exportActiveTableCsv);
  document.getElementById("dataset-reset-btn").addEventListener("click", () =>
    runAction("Loading dataset…", resetDemoDataset)
  );
  document.getElementById("toggle-upload-guide").addEventListener("click", () => {
    const p = document.getElementById("upload-guide-panel");
    p.hidden = !p.hidden;
  });
  document.getElementById("open-custom-table-btn").addEventListener("click", () => {
    document.getElementById("custom-table-form").reset();
    document.getElementById("custom-table-status").textContent = "Choose any CSV with a header row.";
    document.getElementById("custom-table-dialog").showModal();
  });
  document.getElementById("close-custom-table").addEventListener("click", () =>
    document.getElementById("custom-table-dialog").close()
  );
  document.getElementById("custom-table-form").addEventListener("submit", (event) =>
    runAction("Uploading custom table…", () => submitCustomTable(event))
  );
  document.getElementById("add-table-row-btn").addEventListener("click", () => {
    const tbl = state.dataTables.find((t) => t.id === state.activeTableId);
    if (tbl) openRowEditor(tbl, null);
  });
  document.getElementById("replace-table-csv-btn").addEventListener("click", openReplaceTableDialog);
  document.getElementById("close-replace-table").addEventListener("click", () =>
    document.getElementById("replace-table-dialog").close()
  );
  document.getElementById("replace-table-form").addEventListener("submit", (event) =>
    runAction("Replacing table CSV…", () => submitReplaceTableCsv(event))
  );
  document.getElementById("download-table-template-btn").addEventListener("click", () => {
    window.location.href = `/api/v1/data/tables/${encodeURIComponent(state.activeTableId)}/template`;
  });
  document.getElementById("delete-table-btn").addEventListener("click", () =>
    runAction("Updating table…", confirmClearOrDeleteTable)
  );
  document.getElementById("close-row-editor").addEventListener("click", () =>
    document.getElementById("row-editor-dialog").close()
  );
  document.getElementById("row-editor-form").addEventListener("submit", (event) =>
    runAction("Saving row…", () => saveRowEditor(event))
  );
  document.querySelectorAll("[data-bi-view]").forEach((btn) =>
    btn.addEventListener("click", () => setBiView(btn.dataset.biView))
  );
  document.getElementById("data-table-search").addEventListener("input", (e) => {
    state.tableSearch = e.target.value;
    state.tablePage = 1;
    renderActiveDataTable();
  });
  document.getElementById("data-table-filter").addEventListener("change", (e) => {
    state.tableFilter = e.target.value;
    state.tablePage = 1;
    renderActiveDataTable();
  });
  document.getElementById("data-table-page-size").addEventListener("change", (e) => {
    state.tablePageSize = e.target.value;
    state.tablePage = 1;
    renderActiveDataTable();
  });
  document.getElementById("data-table-prev").addEventListener("click", () => {
    state.tablePage = Math.max(1, state.tablePage - 1);
    renderActiveDataTable();
  });
  document.getElementById("data-table-next").addEventListener("click", () => {
    state.tablePage += 1;
    renderActiveDataTable();
  });

  renderEventFields();
  document.getElementById("assistant-verify-btn")?.addEventListener("click", () =>
    refreshAssistantStatus(true)
  );
  refreshAssistantStatus(false);
  runAction("Loading Actual State and process configuration…", loadReference);
  runAction("Loading BI overview summary…", loadOverview);
}

document.addEventListener("DOMContentLoaded", init);
