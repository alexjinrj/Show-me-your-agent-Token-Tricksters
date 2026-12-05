"use strict";

// Business Coordinator demo SPA. Vanilla JS, no build step. All numeric values
// arrive as strings (Decimal) from the API and are displayed verbatim.

const state = {
  conversationId: null,
  chatBusy: false,
  processes: [],
  operationModel: null,
  snapshotMeta: null,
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
  opsMode: "actual",
  selectedInspector: null,
  highlightedPool: null,
  highlightedInventory: false,
  whatif: {
    changes: [],
    nextChangeId: 1,
    horizonDays: 14,
    seed: 42,
    baselineSessionId: null,
    altSessionId: null,
    compareResult: null,
    auditLoadedRunId: null,
  },
  playback: { timer: null, day: 0, maxDay: 0 },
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

// ---- Enterprise Flow Map & Unified Operations Workspace ----------------------

const WORKLOAD_TONES = {
  blocked: "tone-bad",
  bottleneck: "tone-warn",
  active: "tone-good",
  flowing: "tone-good",
  idle: "tone-neutral",
};

const WORKLOAD_LABELS = {
  blocked: "⛔ Blocked",
  bottleneck: "▲ Bottleneck",
  active: "● Active",
  flowing: "● Flowing",
  idle: "○ Idle",
};

function tableWriteHeaders() {
  const token = document.getElementById("data-upload-token")?.value?.trim();
  return token ? { "X-Upload-Token": token } : {};
}

async function refreshAllData() {
  await Promise.all([loadReference(), loadOverview()]);
}

function formatAsOfDate(isoValue) {
  if (!isoValue) return "Snapshot";
  const parsed = new Date(isoValue);
  if (Number.isNaN(parsed.getTime())) return String(isoValue);
  return new Intl.DateTimeFormat("en-SG", {
    dateStyle: "medium",
    timeStyle: "short",
    timeZone: "Asia/Singapore",
  }).format(parsed);
}

function getEffectivePoolCapacity(pool) {
  const baseCap = Number(pool.capacity_units || 0);
  if (state.opsMode !== "whatif") return baseCap;
  const deltaSum = state.whatif.changes
    .filter((c) => c.event_type === "resource_capacity_changed" && c.resource_type === pool.resource_type)
    .reduce((acc, c) => acc + Number(c.capacity_delta || 0), 0);
  return Math.max(1, baseCap + deltaSum);
}

function getTimelineNodeSnapshot(side, day, nodeKey) {
  const timeline = side?.node_timeline || [];
  const entry = timeline[day] || timeline[timeline.length - 1];
  return entry?.nodes?.[nodeKey] || null;
}

function getTimelinePoolSnapshot(side, day, resourceType) {
  const timeline = side?.node_timeline || [];
  const entry = timeline[day] || timeline[timeline.length - 1];
  return entry?.pools?.[resourceType] || null;
}

function findLaneAndQueue(processId, nodeId) {
  const lanes = state.operationModel?.lanes || [];
  for (const lane of lanes) {
    if (processId && lane.process_id !== processId) continue;
    const queue = (lane.queues || []).find((q) => q.node_id === nodeId);
    if (queue) return { lane, queue };
  }
  return null;
}

function renderOperationsMap() {
  const model = state.operationModel;
  if (!model) return;

  const metaEl = document.getElementById("ops-snapshot-meta");
  if (metaEl) {
    const asOfText = formatAsOfDate(model.as_of_time || state.snapshotMeta?.as_of_time);
    const snapId = (model.snapshot_id || state.snapshotMeta?.snapshot_id || "").slice(0, 8);
    metaEl.textContent = snapId ? `As of ${asOfText} · Snapshot ${snapId}` : `As of ${asOfText}`;
  }

  const datalist = document.getElementById("ops-object-datalist");
  if (datalist) {
    datalist.innerHTML = "";
    (model.objects || []).forEach((obj) => {
      const opt = el("option");
      opt.value = obj.object_number;
      opt.textContent = `${obj.object_number} · ${obj.sku} · ${humanize(obj.current_node_id)}`;
      datalist.appendChild(opt);
    });
  }

  const lanesById = new Map((model.lanes || []).map((lane) => [lane.process_id, lane]));
  renderFlowLane("ops-lane-o2c", lanesById.get("order_to_cash"), model);
  renderFlowLane("ops-lane-p2p", lanesById.get("procure_to_pay"), model);
  renderSharedResourcePools(model);
  renderSharedInventoryPool(model);
  scheduleDrawFlowConnectors();
}

function renderFlowLane(containerId, lane, model) {
  const container = document.getElementById(containerId);
  if (!container) return;
  container.innerHTML = "";
  if (!lane) return;

  const header = el("div", "flow-lane-header");
  const title = el("div", "flow-lane-title");
  title.appendChild(el("span", null, lane.label || humanize(lane.process_id)));
  if (lane.blocked_count > 0) {
    title.appendChild(el("span", "status-pill tone-bad", `${formatNumber(lane.blocked_count)} blocked`));
  }
  header.appendChild(title);
  header.appendChild(
    el(
      "div",
      "flow-lane-stats mono",
      `${formatNumber(lane.active_in_queues)} active · ${formatNumber(lane.completed_count)} completed`
    )
  );
  container.appendChild(header);

  const track = el("div", "flow-track");
  const queues = [...(lane.queues || [])].sort((a, b) => Number(a.step_index) - Number(b.step_index));
  const queueById = new Map(queues.map((q) => [q.node_id, q]));
  const maxQueue = Math.max(1, ...queues.map((q) => Number(q.queue_depth || 0)));
  const topBottleneck = model.summary?.top_bottleneck || "";
  const tracedObj = (model.objects || []).find((o) => o.object_number === state.tracedObjectNumber);
  const compare = state.opsMode === "whatif" ? state.whatif.compareResult : null;
  const playDay = state.playback.day;

  const highlightedPoolNodes = new Set();
  if (state.highlightedPool) {
    const pool = (model.resource_pools || []).find((p) => p.resource_type === state.highlightedPool);
    (pool?.assigned_nodes || []).forEach((n) => highlightedPoolNodes.add(n));
  }

  queues.forEach((queue, idx) => {
    const nodeKey = `${lane.process_id}.${queue.node_id}`;
    const statusClass = `status-${queue.workload_status || "idle"}`;
    const isTopBottleneck = topBottleneck === nodeKey;
    const isSelected =
      state.selectedInspector?.kind === "node" &&
      state.selectedInspector.processId === lane.process_id &&
      state.selectedInspector.nodeId === queue.node_id;
    const isTraced =
      tracedObj && tracedObj.process_id === lane.process_id && tracedObj.current_node_id === queue.node_id;
    const isPoolHighlighted = highlightedPoolNodes.has(nodeKey);
    const isInvHighlighted = state.highlightedInventory && queue.touches_inventory;

    const classes = ["flow-node", statusClass];
    if (isTopBottleneck) classes.push("top-bottleneck");
    if (isSelected) classes.push("selected");
    if (isTraced) classes.push("traced");
    if (isPoolHighlighted || isInvHighlighted) classes.push("highlighted");

    const nodeCard = el("div", classes.join(" "));
    nodeCard.setAttribute("role", "button");
    nodeCard.setAttribute("tabindex", "0");
    nodeCard.dataset.processId = lane.process_id;
    nodeCard.dataset.nodeId = queue.node_id;
    nodeCard.dataset.nodeKey = nodeKey;
    const weight = Math.min(1, Number(queue.queue_depth || 0) / maxQueue);
    if (nodeCard.style) nodeCard.style.setProperty("--queue-weight", weight.toFixed(2));
    nodeCard.setAttribute(
      "aria-label",
      `${queue.label}: ${queue.queue_depth} queued, ${queue.blocked_count || 0} blocked, status ${queue.workload_status}`
    );

    const openSelf = () => openNodeDrawer(lane.process_id, queue.node_id);
    nodeCard.addEventListener("click", openSelf);
    nodeCard.addEventListener("keydown", (event) => {
      if (event.key === "Enter" || event.key === " ") {
        event.preventDefault();
        openSelf();
      }
    });

    const topRow = el("div", "flow-node-top");
    topRow.appendChild(el("span", "flow-node-title", queue.label));
    if (queue.has_stock_gate) {
      const gate = el("span", "flow-node-gate", "🔒");
      gate.title = "Stock gate: waits if inventory is insufficient";
      topRow.appendChild(gate);
    } else if (queue.touches_inventory) {
      const invIcon = el("span", "flow-node-gate", "📦");
      invIcon.title = "Touches inventory pool";
      topRow.appendChild(invIcon);
    }
    nodeCard.appendChild(topRow);

    const baseNodeSnap = compare ? getTimelineNodeSnapshot(compare.baseline, playDay, nodeKey) : null;
    const altNodeSnap = compare ? getTimelineNodeSnapshot(compare.alternative, playDay, nodeKey) : null;
    const displayedQueue = altNodeSnap ? altNodeSnap.queued : Number(queue.queue_depth || 0);
    const displayedBlocked = altNodeSnap ? altNodeSnap.blocked : Number(queue.blocked_count || 0);

    const metricsRow = el("div", "flow-node-metrics");
    metricsRow.appendChild(el("span", "flow-node-depth mono", formatNumber(displayedQueue)));
    if (displayedBlocked > 0) {
      metricsRow.appendChild(el("span", "flow-node-blocked mono", `⚠ ${formatNumber(displayedBlocked)}`));
    }
    nodeCard.appendChild(metricsRow);

    if (baseNodeSnap && altNodeSnap) {
      const baseQ = Number(baseNodeSnap.queued);
      const altQ = Number(altNodeSnap.queued);
      const delta = altQ - baseQ;
      const diffClass = delta < 0 ? "improved" : delta > 0 ? "worsened" : "";
      const arrow = delta < 0 ? `▼${Math.abs(delta)}` : delta > 0 ? `▲${delta}` : "—";
      nodeCard.appendChild(
        el("div", `flow-node-diff mono ${diffClass}`.trim(), `${baseQ} → ${altQ} ${arrow}`)
      );
    }

    const footer = el("div", "flow-node-footer");
    footer.appendChild(
      el("span", "flow-node-status-tag", WORKLOAD_LABELS[queue.workload_status] || queue.workload_status)
    );
    footer.appendChild(
      el(
        "span",
        "flow-node-role",
        queue.resource_type ? humanize(queue.resource_type).replace(" Staff", "") : "Auto/Wait"
      )
    );
    nodeCard.appendChild(footer);

    if (state.opsMode === "whatif") {
      if (queue.node_id === "receive_order") {
        const addBtn = el("button", "flow-node-action", "+ Insert order");
        addBtn.type = "button";
        addBtn.addEventListener("click", (e) => {
          e.stopPropagation();
          openNodeDrawer(lane.process_id, queue.node_id);
        });
        nodeCard.appendChild(addBtn);
      } else if (queue.node_id === "wait_for_supplier_delivery") {
        const expBtn = el("button", "flow-node-action", "PO Lead -3d / +3d");
        expBtn.type = "button";
        expBtn.addEventListener("click", (e) => {
          e.stopPropagation();
          openNodeDrawer(lane.process_id, queue.node_id);
        });
        nodeCard.appendChild(expBtn);
      }
    }

    track.appendChild(nodeCard);

    const nextTargets = (queue.next || []).map((n) => n.target).filter((t) => queueById.has(t));
    if (idx < queues.length - 1 || nextTargets.length > 1) {
      const nextTargetQueue = nextTargets[0] ? queueById.get(nextTargets[0]) : queues[idx + 1];
      const arrowWrap = el(
        "div",
        `flow-step-arrow ${nextTargetQueue?.workload_status === "blocked" ? "blocked-ahead" : queue.passed_count > 0 ? "flowing" : ""}`.trim()
      );
      arrowWrap.appendChild(el("span", null, nextTargets.length > 1 ? "⑂" : "→"));
      if (queue.passed_count > 0 || queue.queue_depth > 0) {
        arrowWrap.appendChild(el("span", "flow-dot"));
      }
      track.appendChild(arrowWrap);
    }
  });

  container.appendChild(track);
}

function renderSharedResourcePools(model) {
  const container = document.getElementById("ops-resource-pools");
  if (!container) return;
  container.innerHTML = "";

  const compare = state.opsMode === "whatif" ? state.whatif.compareResult : null;
  const playDay = state.playback.day;

  (model.resource_pools || []).forEach((pool) => {
    const isActive =
      state.highlightedPool === pool.resource_type ||
      (state.selectedInspector?.kind === "pool" && state.selectedInspector.resourceType === pool.resource_type);
    const card = el("div", `resource-pool-card ${isActive ? "active" : ""}`.trim());
    card.setAttribute("role", "button");
    card.setAttribute("tabindex", "0");
    card.dataset.resourceType = pool.resource_type;

    const selectPool = () => {
      state.highlightedInventory = false;
      state.highlightedPool = pool.resource_type;
      openPoolDrawer(pool.resource_type);
      renderOperationsMap();
    };
    card.addEventListener("click", selectPool);
    card.addEventListener("keydown", (event) => {
      if (event.key === "Enter" || event.key === " ") {
        event.preventDefault();
        selectPool();
      }
    });

    const baseCap = Number(pool.capacity_units || 0);
    const effCap = getEffectivePoolCapacity(pool);
    const delta = effCap - baseCap;

    const head = el("div", "pool-card-head");
    head.appendChild(el("span", null, humanize(pool.resource_type)));
    const capLabel =
      delta !== 0
        ? `${effCap} (${delta > 0 ? `+${delta}` : delta})`
        : `${formatNumber(effCap)} staff`;
    head.appendChild(el("span", "mono", capLabel));
    card.appendChild(head);

    const simPoolSnap = compare ? getTimelinePoolSnapshot(compare.alternative, playDay, pool.resource_type) : null;
    let loadPct = 0;
    if (simPoolSnap && simPoolSnap.capacity > 0) {
      loadPct = Math.min(100, Math.round((simPoolSnap.busy / simPoolSnap.capacity) * 100));
    } else if (pool.estimated_drain_hours != null) {
      loadPct = Math.min(100, Math.max(pool.queued_objects > 0 ? 12 : 0, Math.round(Number(pool.estimated_drain_hours) * 12)));
    }

    const bar = el("div", "pool-load-bar");
    const fill = el(
      "div",
      `pool-load-fill ${pool.blocked_objects > 0 || loadPct >= 90 ? "bad" : loadPct >= 55 ? "warn" : ""}`.trim()
    );
    if (fill.style) fill.style.width = `${loadPct}%`;
    bar.appendChild(fill);
    card.appendChild(bar);

    const meta = el("div", "pool-card-meta mono");
    const drainText =
      simPoolSnap
        ? `${simPoolSnap.busy}/${simPoolSnap.capacity} busy`
        : pool.estimated_drain_hours != null
          ? `~${formatNumber(pool.estimated_drain_hours, 1)}h drain`
          : "0h";
    meta.appendChild(el("span", null, `${formatNumber(pool.queued_objects)} queued`));
    meta.appendChild(el("span", null, drainText));
    card.appendChild(meta);

    if (state.opsMode === "whatif") {
      const stepper = el("div", "pool-stepper");
      const minusBtn = el("button", null, "−");
      minusBtn.type = "button";
      minusBtn.ariaLabel = `Decrease ${humanize(pool.resource_type)} by 1`;
      minusBtn.disabled = effCap <= 1;
      minusBtn.addEventListener("click", (e) => {
        e.stopPropagation();
        adjustPoolCapacity(pool.resource_type, -1);
      });

      const plusBtn = el("button", null, "+");
      plusBtn.type = "button";
      plusBtn.ariaLabel = `Increase ${humanize(pool.resource_type)} by 1`;
      plusBtn.addEventListener("click", (e) => {
        e.stopPropagation();
        adjustPoolCapacity(pool.resource_type, 1);
      });

      stepper.appendChild(minusBtn);
      stepper.appendChild(el("span", "mono", `${effCap}`));
      stepper.appendChild(plusBtn);
      card.appendChild(stepper);
    }

    container.appendChild(card);
  });
}

function renderSharedInventoryPool(model) {
  const container = document.getElementById("ops-inventory-pool");
  if (!container) return;
  container.innerHTML = "";

  const items = model.inventory_pool || [];
  let shortage = 0;
  let low = 0;
  let healthy = 0;
  items.forEach((item) => {
    if (item.status === "shortage") shortage += 1;
    else if (item.status === "low") low += 1;
    else healthy += 1;
  });

  const isActive = state.highlightedInventory || state.selectedInspector?.kind === "inventory";
  const card = el("div", `inventory-pool-card ${isActive ? "active" : ""}`.trim());
  card.setAttribute("role", "button");
  card.setAttribute("tabindex", "0");
  card.dataset.poolKind = "inventory";

  const openInv = () => {
    state.highlightedPool = null;
    state.highlightedInventory = true;
    openInventoryDrawer();
    renderOperationsMap();
  };
  card.addEventListener("click", openInv);
  card.addEventListener("keydown", (event) => {
    if (event.key === "Enter" || event.key === " ") {
      event.preventDefault();
      openInv();
    }
  });

  const head = el("div", "pool-card-head");
  head.appendChild(el("span", null, "Inventory Pool"));
  head.appendChild(el("span", "mono", `${items.length} SKUs`));
  card.appendChild(head);

  const counts = el("div", "inventory-counts-row");
  counts.appendChild(el("span", "inv-pill shortage", `${shortage} shortage`));
  counts.appendChild(el("span", "inv-pill low", `${low} low`));
  counts.appendChild(el("span", "inv-pill healthy", `${healthy} healthy`));
  card.appendChild(counts);

  card.appendChild(
    el("div", "pool-card-meta", "Links Allocate/Ship (O2C) ↔ Receive Goods (P2P)")
  );
  container.appendChild(card);
}

function scheduleDrawFlowConnectors() {
  if (typeof window?.requestAnimationFrame === "function") {
    window.requestAnimationFrame(drawFlowConnectors);
  }
}

function drawFlowConnectors() {
  const svg = document.getElementById("ops-flow-svg");
  const canvas = document.getElementById("ops-flow-canvas");
  if (!svg || !canvas || typeof canvas.getBoundingClientRect !== "function") return;
  svg.innerHTML = "";
  const canvasRect = canvas.getBoundingClientRect();
  if (!canvasRect.width || !canvasRect.height) return;
  svg.setAttribute("viewBox", `0 0 ${canvasRect.width} ${canvasRect.height}`);

  const model = state.operationModel;
  if (!model) return;

  const nodeElMap = new Map();
  document.querySelectorAll(".flow-node[data-node-key]").forEach((nodeEl) => {
    nodeElMap.set(nodeEl.dataset.nodeKey, nodeEl);
  });

  const drawPath = (fromEl, toEl, cls) => {
    if (!fromEl || !toEl || typeof fromEl.getBoundingClientRect !== "function") return;
    const a = fromEl.getBoundingClientRect();
    const b = toEl.getBoundingClientRect();
    const x1 = a.left + a.width / 2 - canvasRect.left;
    const y1 = a.top + a.height / 2 - canvasRect.top;
    const x2 = b.left + b.width / 2 - canvasRect.left;
    const y2 = b.top + b.height / 2 - canvasRect.top;
    const midY = (y1 + y2) / 2;
    const path = document.createElementNS("http://www.w3.org/2000/svg", "path");
    path.setAttribute("d", `M ${x1} ${y1} C ${x1} ${midY}, ${x2} ${midY}, ${x2} ${y2}`);
    path.setAttribute("class", cls);
    svg.appendChild(path);
  };

  (model.resource_pools || []).forEach((pool) => {
    const poolEl = document.querySelector(`.resource-pool-card[data-resource-type="${pool.resource_type}"]`);
    const isActive = state.highlightedPool === pool.resource_type;
    (pool.assigned_nodes || []).forEach((nodeKey) => {
      const nodeEl = nodeElMap.get(nodeKey);
      if (isActive) {
        drawPath(poolEl, nodeEl, "flow-connector-line active");
      } else {
        drawPath(poolEl, nodeEl, "flow-connector-line");
      }
    });
  });

  const invEl = document.querySelector('.inventory-pool-card[data-pool-kind="inventory"]');
  const invCls = state.highlightedInventory ? "flow-connector-line inventory-line active" : "flow-connector-line inventory-line";
  (model.lanes || []).forEach((lane) => {
    (lane.queues || []).forEach((q) => {
      if (q.touches_inventory) {
        drawPath(invEl, nodeElMap.get(`${lane.process_id}.${q.node_id}`), invCls);
      }
    });
  });
}

function setDrawerShell(kicker, title, subtitle) {
  const workspaceBody = document.querySelector(".ops-workspace-body");
  const drawer = document.getElementById("ops-inspector-drawer");
  if (drawer) drawer.hidden = false;
  if (workspaceBody?.classList) workspaceBody.classList.add("drawer-open");
  const kEl = document.getElementById("ops-drawer-kicker");
  const tEl = document.getElementById("ops-drawer-title");
  const sEl = document.getElementById("ops-drawer-subtitle");
  if (kEl) kEl.textContent = kicker;
  if (tEl) tEl.textContent = title;
  if (sEl) sEl.textContent = subtitle;
  const body = document.getElementById("ops-drawer-body");
  if (body) body.innerHTML = "";
  return body;
}

function closeInspectorDrawer() {
  state.selectedInspector = null;
  state.highlightedPool = null;
  state.highlightedInventory = false;
  const drawer = document.getElementById("ops-inspector-drawer");
  const workspaceBody = document.querySelector(".ops-workspace-body");
  if (drawer) drawer.hidden = true;
  if (workspaceBody?.classList) workspaceBody.classList.remove("drawer-open");
  renderOperationsMap();
}

function openNodeDrawer(processId, nodeId) {
  const found = findLaneAndQueue(processId, nodeId);
  if (!found) return;
  const { lane, queue } = found;
  state.selectedInspector = { kind: "node", processId, nodeId };
  state.highlightedPool = queue.resource_type || null;
  state.highlightedInventory = Boolean(queue.touches_inventory);

  const body = setDrawerShell(
    `${lane.label} · ${queue.node_id}`,
    queue.label,
    `${WORKLOAD_LABELS[queue.workload_status] || queue.workload_status} · ${queue.resource_type ? humanize(queue.resource_type) : "Automated / Wait"}`
  );
  if (!body) return;

  const stats = el("div", "drawer-stat-grid");
  const drainStr = queue.estimated_drain_hours != null ? `${formatNumber(queue.estimated_drain_hours, 2)}h` : queue.duration_label;
  [
    ["Queued orders", formatNumber(queue.queue_depth)],
    ["Blocked", formatNumber(queue.blocked_count || 0)],
    ["Passed / Completed", `${formatNumber(queue.passed_count)} / ${formatNumber(queue.completed_count)}`],
    ["Estimated drain", drainStr],
  ].forEach(([label, value]) => {
    const box = el("div", "drawer-stat");
    box.appendChild(el("small", null, label));
    box.appendChild(el("strong", "mono", value));
    stats.appendChild(box);
  });
  body.appendChild(stats);

  if (state.opsMode === "whatif") {
    if (queue.node_id === "receive_order") {
      body.appendChild(buildOrderArrivalForm());
    } else if (queue.node_id === "wait_for_supplier_delivery") {
      body.appendChild(buildSupplierDelayForm());
    }
    if (queue.duration_kind === "fixed" || queue.duration_kind === "parameter") {
      body.appendChild(buildStepDurationForm(lane, queue));
    }
  }

  const orders = (state.operationModel?.objects || []).filter(
    (o) => o.process_id === lane.process_id && o.current_node_id === queue.node_id
  );
  body.appendChild(el("h4", null, `Orders at this node (${orders.length})`));

  if (orders.length) {
    const list = el("div", "drawer-order-list");
    orders.slice(0, 60).forEach((obj) => {
      const card = el("div", `drawer-order-item ${obj.object_number === state.tracedObjectNumber ? "traced" : ""}`.trim());
      const head = el("div", "drawer-order-head");
      head.appendChild(el("span", "mono", obj.object_number));
      head.appendChild(el("span", `status-pill ${statusPillTone(obj.status)}`, humanize(obj.status)));
      card.appendChild(head);
      card.appendChild(
        el(
          "div",
          "muted",
          `${obj.party_name} · ${obj.sku} × ${formatNumber(obj.quantity)} · ${formatSgd(obj.amount)}`
        )
      );
      if (obj.blocking_reason) {
        card.appendChild(el("div", "drawer-blocking-reason", obj.blocking_reason));
        if (obj.linked_pos?.length) {
          card.appendChild(el("div", "mono muted", `Linked POs: ${obj.linked_pos.join(", ")}`));
        }
      }
      list.appendChild(card);
    });
    if (orders.length > 60) {
      list.appendChild(el("p", "muted", `Showing first 60 of ${orders.length} orders at this step.`));
    }
    body.appendChild(list);
  } else {
    body.appendChild(el("p", "muted", "No orders currently sitting at this node."));
  }

  const yamlDetails = el("details");
  yamlDetails.appendChild(el("summary", null, "YAML operations & Dr/Cr accounting"));
  const opsList = el("ul", "detail-list");
  (queue.operations || []).forEach((op) => {
    const text =
      `${op.operation} ${op.target}` +
      (op.value !== undefined && op.value !== null ? ` = ${op.value}` : "") +
      (op.value_from ? ` ← ${op.value_from}` : "") +
      (op.wait_if_insufficient ? " [stock gate]" : "");
    opsList.appendChild(el("li", "mono", text));
  });
  if (!opsList.children.length) opsList.appendChild(el("li", "muted", "No state mutations"));
  yamlDetails.appendChild(opsList);

  if ((queue.financial_effects || []).length) {
    const finList = el("div", "fin-postings");
    queue.financial_effects.forEach((fx) => {
      const row = el("div", "fin-posting-row");
      row.appendChild(el("span", "fin-event", fx.event));
      row.appendChild(el("span", "fin-dr", `Dr ${humanize(fx.debit_account)}`));
      row.appendChild(el("span", "fin-cr", `Cr ${humanize(fx.credit_account)}`));
      finList.appendChild(row);
    });
    yamlDetails.appendChild(finList);
  }
  body.appendChild(yamlDetails);
  renderOperationsMap();
}

function openPoolDrawer(resourceType) {
  const pool = (state.operationModel?.resource_pools || []).find((p) => p.resource_type === resourceType);
  if (!pool) return;
  state.selectedInspector = { kind: "pool", resourceType };
  const effCap = getEffectivePoolCapacity(pool);
  const body = setDrawerShell(
    "SHARED RESOURCE POOL",
    humanize(resourceType),
    `Capacity: ${effCap} staff · Serves ${(pool.assigned_nodes || []).length} process steps`
  );
  if (!body) return;

  const stats = el("div", "drawer-stat-grid");
  [
    ["Base capacity", formatNumber(pool.capacity_units)],
    ["Queued objects", formatNumber(pool.queued_objects)],
    ["Queued work", `${formatNumber(pool.queued_work_hours, 1)}h`],
    ["Estimated drain", pool.estimated_drain_hours != null ? `${formatNumber(pool.estimated_drain_hours, 1)}h` : "—"],
  ].forEach(([label, value]) => {
    const box = el("div", "drawer-stat");
    box.appendChild(el("small", null, label));
    box.appendChild(el("strong", "mono", value));
    stats.appendChild(box);
  });
  body.appendChild(stats);

  if (state.opsMode === "whatif") {
    const form = el("div", "drawer-inline-form");
    form.appendChild(el("h4", null, "What-if Staffing Adjustment"));
    const row = el("div", "drawer-inline-row");
    const minus = el("button", null, "−1 Staff");
    minus.type = "button";
    minus.disabled = effCap <= 1;
    minus.addEventListener("click", () => adjustPoolCapacity(resourceType, -1));
    const plus = el("button", null, "+1 Staff");
    plus.type = "button";
    plus.addEventListener("click", () => adjustPoolCapacity(resourceType, 1));
    row.appendChild(minus);
    row.appendChild(plus);
    row.appendChild(el("span", "mono", `Current: ${effCap}`));
    form.appendChild(row);
    body.appendChild(form);
  }

  body.appendChild(el("h4", null, "Assigned Process Nodes"));
  const list = el("div", "drawer-order-list");
  (pool.assigned_nodes || []).forEach((nodeKey) => {
    const [pid, nid] = nodeKey.split(".");
    const found = findLaneAndQueue(pid, nid);
    const btn = el("button", "drawer-order-item");
    btn.type = "button";
    btn.appendChild(el("strong", null, found ? `${found.lane.label}: ${found.queue.label}` : nodeKey));
    if (found) {
      btn.appendChild(
        el("span", "mono muted", `${formatNumber(found.queue.queue_depth)} queued · ${found.queue.workload_status}`)
      );
    }
    btn.addEventListener("click", () => openNodeDrawer(pid, nid));
    list.appendChild(btn);
  });
  body.appendChild(list);
}

function openInventoryDrawer() {
  const model = state.operationModel;
  if (!model) return;
  state.selectedInspector = { kind: "inventory" };
  const items = [...(model.inventory_pool || [])].sort((a, b) => Number(a.net_after_queue) - Number(b.net_after_queue));
  const shortageCount = items.filter((i) => i.status === "shortage").length;
  const lowCount = items.filter((i) => i.status === "low").length;

  const body = setDrawerShell(
    "SHARED INVENTORY POOL",
    "Stock Positions & Replenishment",
    `${items.length} SKUs · ${shortageCount} shortage · ${lowCount} low`
  );
  if (!body) return;

  const list = el("div", "drawer-order-list");
  items.forEach((item) => {
    const card = el("div", "drawer-order-item");
    const head = el("div", "drawer-order-head");
    head.appendChild(el("span", "mono", `${item.sku} · ${item.item_name}`));
    const tone = item.status === "shortage" ? "tone-bad" : item.status === "low" ? "tone-warn" : "tone-good";
    head.appendChild(el("span", `status-pill ${tone}`, humanize(item.status)));
    card.appendChild(head);

    card.appendChild(
      el(
        "div",
        "mono muted",
        `On hand ${formatNumber(item.on_hand)} · Demand ${formatNumber(item.queued_o2c_demand)} · Net ${formatNumber(item.net_after_queue)} · Inbound PO ${formatNumber(item.incoming_p2p_qty)}`
      )
    );
    if (item.linked_pos?.length) {
      card.appendChild(el("div", "mono muted", `Linked POs: ${item.linked_pos.join(", ")}`));
    }

    if (state.opsMode === "whatif") {
      const row = el("div", "drawer-inline-row");
      const qtyInput = document.createElement("input");
      qtyInput.type = "number";
      qtyInput.min = "1";
      qtyInput.value = String(Math.max(10, Math.abs(Math.round(Number(item.net_after_queue || 10)))));
      qtyInput.style.width = "70px";
      qtyInput.ariaLabel = `Restock quantity for ${item.sku}`;
      const dayInput = document.createElement("input");
      dayInput.type = "number";
      dayInput.min = "0";
      dayInput.step = "1";
      dayInput.value = "1";
      dayInput.style.width = "55px";
      dayInput.ariaLabel = `Arrival day for ${item.sku}`;
      const btn = el("button", null, "Restock");
      btn.type = "button";
      btn.addEventListener("click", () => {
        const qty = Number(qtyInput.value);
        const day = Number(dayInput.value || 0);
        if (qty > 0) {
          addWhatIfChange({
            event_type: "inventory_replenishment",
            effective_day: day,
            sku: item.sku,
            quantity: qty,
            label: `Restock ${item.sku} +${qty} · Day ${day}`,
          });
        }
      });
      row.appendChild(el("span", "muted", "Qty"));
      row.appendChild(qtyInput);
      row.appendChild(el("span", "muted", "Day"));
      row.appendChild(dayInput);
      row.appendChild(btn);
      card.appendChild(row);
    }

    list.appendChild(card);
  });
  body.appendChild(list);
}

function buildOrderArrivalForm() {
  const box = el("div", "drawer-inline-form");
  box.appendChild(el("h4", null, "Insert What-if Sales Order"));
  const inv = state.operationModel?.inventory_pool || [];
  const row1 = el("div", "drawer-inline-row");
  const skuSelect = document.createElement("select");
  inv.forEach((item) => {
    const opt = document.createElement("option");
    opt.value = item.sku;
    opt.textContent = `${item.sku} (${item.item_name})`;
    skuSelect.appendChild(opt);
  });
  const qtyInput = document.createElement("input");
  qtyInput.type = "number";
  qtyInput.min = "1";
  qtyInput.value = "5";
  qtyInput.placeholder = "Qty";
  qtyInput.style.width = "68px";
  const priceInput = document.createElement("input");
  priceInput.type = "number";
  priceInput.min = "0.01";
  priceInput.step = "0.01";
  priceInput.placeholder = "Unit SGD (opt)";
  priceInput.style.width = "105px";
  const dayInput = document.createElement("input");
  dayInput.type = "number";
  dayInput.min = "0";
  dayInput.value = "0";
  dayInput.style.width = "58px";
  const addBtn = el("button", null, "Insert order");
  addBtn.type = "button";
  addBtn.addEventListener("click", () => {
    const sku = skuSelect.value;
    const qty = Number(qtyInput.value);
    const day = Number(dayInput.value || 0);
    if (!sku || qty <= 0) return;
    const change = {
      event_type: "order_arrival",
      effective_day: day,
      sku,
      quantity: qty,
      priority: 1,
      label: `Order ${sku} × ${qty} · Day ${day}`,
    };
    if (priceInput.value.trim()) change.unit_price = priceInput.value.trim();
    addWhatIfChange(change);
  });
  row1.appendChild(skuSelect);
  row1.appendChild(qtyInput);
  row1.appendChild(priceInput);
  row1.appendChild(el("span", "muted", "Day"));
  row1.appendChild(dayInput);
  row1.appendChild(addBtn);
  box.appendChild(row1);
  return box;
}

/**
 * What-if: change how many hours one unit of work takes at this step (for payment steps this is
 * the payment delay / terms). Sent as an activity_duration_changed scenario event.
 */
function buildStepDurationForm(lane, queue) {
  const box = el("div", "drawer-inline-form");
  box.appendChild(el("h4", null, "Change Step Duration"));
  const row = el("div", "drawer-inline-row");
  const hoursInput = document.createElement("input");
  hoursInput.type = "number";
  hoursInput.step = "0.25";
  hoursInput.min = "0.25";
  hoursInput.value = String(Number(queue.duration_hours || 1));
  hoursInput.style.width = "80px";
  hoursInput.setAttribute("aria-label", `Hours per order at ${queue.label}`);
  const dayInput = document.createElement("input");
  dayInput.type = "number";
  dayInput.step = "1";
  dayInput.min = "0";
  dayInput.value = "0";
  dayInput.style.width = "56px";
  dayInput.setAttribute("aria-label", "From day");
  const btn = el("button", null, "Apply");
  btn.type = "button";
  btn.addEventListener("click", () => {
    const hours = Number(hoursInput.value);
    const day = Math.max(0, Number(dayInput.value) || 0);
    if (!(hours > 0)) return;
    state.whatif.changes = state.whatif.changes.filter(
      (c) => !(c.event_type === "activity_duration_changed" && c.process_id === lane.process_id && c.activity_id === queue.node_id)
    );
    addWhatIfChange({
      event_type: "activity_duration_changed",
      effective_day: day,
      process_id: lane.process_id,
      activity_id: queue.node_id,
      hours,
      label: `${queue.label} ${formatNumber(hours, 2)}h${day ? ` · Day ${day}` : ""}`,
    });
  });
  row.appendChild(hoursInput);
  row.appendChild(el("span", "muted", `h per order (now ${queue.duration_label || "—"}) from day`));
  row.appendChild(dayInput);
  row.appendChild(btn);
  box.appendChild(row);
  return box;
}

function buildSupplierDelayForm() {
  const box = el("div", "drawer-inline-form");
  box.appendChild(el("h4", null, "Adjust Supplier Delivery Lead Time"));
  const openPos = (state.operationModel?.objects || []).filter(
    (o) => o.object_type === "purchase_order" && !o.completed
  );
  const row = el("div", "drawer-inline-row");
  const poSelect = document.createElement("select");
  const anyOpt = document.createElement("option");
  anyOpt.value = "";
  anyOpt.textContent = "Next open PO";
  poSelect.appendChild(anyOpt);
  openPos.forEach((po) => {
    const opt = document.createElement("option");
    opt.value = po.object_number;
    opt.textContent = `${po.object_number} (${po.sku})`;
    poSelect.appendChild(opt);
  });
  const daysInput = document.createElement("input");
  daysInput.type = "number";
  daysInput.step = "1";
  daysInput.value = "-3";
  daysInput.style.width = "64px";
  const btn = el("button", null, "Apply days");
  btn.type = "button";
  btn.addEventListener("click", () => {
    const delta = Number(daysInput.value);
    if (!delta) return;
    const po = poSelect.value || null;
    addWhatIfChange({
      event_type: "supplier_delivery_delayed",
      effective_day: 0,
      days_delta: delta,
      purchase_order_number: po,
      label: `${po || "Next PO"} ${delta < 0 ? `${delta}d (expedite)` : `+${delta}d (delay)`}`,
    });
  });
  row.appendChild(poSelect);
  row.appendChild(daysInput);
  row.appendChild(el("span", "muted", "days"));
  row.appendChild(btn);
  box.appendChild(row);
  return box;
}

function selectTracedObject(objectNumber) {
  state.tracedObjectNumber = objectNumber || null;
  const clearBtn = document.getElementById("ops-object-clear");
  if (clearBtn) clearBtn.hidden = !state.tracedObjectNumber;
  const obj = (state.operationModel?.objects || []).find((o) => o.object_number === objectNumber);
  if (obj) {
    openNodeDrawer(obj.process_id, obj.current_node_id);
  } else {
    renderOperationsMap();
  }
}

function renderProcesses(processesPayload, operationModel) {
  state.processes = processesPayload?.processes || [];
  state.operationModel = operationModel || null;
  renderOperationsMap();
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
  header.appendChild(el("h3", null, "What a dataset import needs"));
  header.appendChild(el("p", "muted", "One CSV per table below, imported together. Download a template to see the columns."));
  panel.appendChild(header);

  const grid = el("div", "guide-grid");
  (state.dataSchemas.canonical_tables || []).forEach((spec) => {
    const card = el("div", "guide-card");
    const top = el("div", "guide-card-top");
    top.appendChild(el("b", null, spec.label));
    card.appendChild(top);
    card.appendChild(el("p", "muted", spec.description));
    card.appendChild(el("p", "mono guide-cols", `Required: ${spec.required_columns.join(", ")}`));
    const btns = el("div", "guide-card-actions");
    const tplBtn = el("a", "mini-action-btn", "Download Template");
    tplBtn.href = `/api/v1/data/tables/${encodeURIComponent(spec.id)}/template`;
    btns.appendChild(tplBtn);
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
    head.appendChild(el("span", "dtc-cat", table.category));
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
    grid.appendChild(el("p", "inventory-empty-state", "No rows match your current filter (or the imported dataset has none)."));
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
    tbody.appendChild(tr);
  });
  tableEl.appendChild(tbody);
  grid.appendChild(tableEl);
}

async function loadDemoDataset() {
  const dataset = document.getElementById("dataset-reset-select").value;
  if (!window.confirm(`Load demo dataset "${dataset}"? This replaces all imported data.`)) {
    return;
  }
  await api("/api/v1/data/import/demo", {
    method: "POST",
    headers: tableWriteHeaders(),
    body: JSON.stringify({ dataset }),
  });
  await refreshAllData();
}

function openImportDatasetDialog() {
  const names = state.dataSchemas?.dataset_files || [];
  document.getElementById("import-dataset-form").reset();
  document.getElementById("import-dataset-names").textContent = names.map((n) => `${n}.csv`).join(", ");
  document.getElementById("import-dataset-status").textContent = "";
  document.getElementById("import-dataset-dialog").showModal();
}

async function submitDatasetImport(event) {
  event.preventDefault();
  const statusEl = document.getElementById("import-dataset-status");
  const expected = state.dataSchemas?.dataset_files || [];
  const files = {};
  for (const file of document.getElementById("import-dataset-files").files || []) {
    files[file.name.replace(/\.csv$/i, "").toLowerCase()] = await file.text();
  }
  const missing = expected.filter((name) => !(name in files));
  if (missing.length) {
    statusEl.textContent = `Missing: ${missing.map((n) => `${n}.csv`).join(", ")}`;
    return;
  }
  statusEl.textContent = "Validating all 8 files…";
  const resp = await api("/api/v1/data/import", {
    method: "POST",
    headers: tableWriteHeaders(),
    body: JSON.stringify({ files, data_origin: document.getElementById("import-dataset-origin").value }),
  });
  if (!resp.result?.imported) {
    const problems = Object.entries(resp.result?.files || {})
      .filter(([, report]) => !report.valid)
      .map(([name, report]) => `${name}.csv: ${report.issues?.[0]?.message || "invalid"}`);
    statusEl.textContent = `Nothing imported. ${problems.join(" · ")}`;
    return;
  }
  document.getElementById("import-dataset-dialog").close();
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
  state.snapshotMeta = {
    snapshot_id: snapshot.manifest.snapshot_id,
    as_of_time: snapshot.manifest.as_of_time,
  };
  renderUploadGuide();
  renderDataExplorer(tables);
  renderProcesses(processes, opModel);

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

// ---- Inline What-if Mode & Timeline Playback --------------------------------

function setOperationsMode(mode) {
  state.opsMode = mode === "whatif" ? "whatif" : "actual";
  const isWhatIf = state.opsMode === "whatif";

  document.querySelectorAll("[data-ops-mode]").forEach((btn) => {
    const active = btn.dataset.opsMode === state.opsMode;
    btn.classList.toggle("active", active);
    btn.setAttribute("aria-selected", active ? "true" : "false");
  });

  const bar = document.getElementById("whatif-bar");
  const kpiStrip = document.getElementById("whatif-kpi-strip");
  const zeroNotice = document.getElementById("whatif-zero-impact");
  const playBar = document.getElementById("ops-playback-bar");

  if (bar) bar.hidden = !isWhatIf;
  if (!isWhatIf) {
    stopPlayback();
    if (kpiStrip) kpiStrip.hidden = true;
    if (zeroNotice) zeroNotice.hidden = true;
    if (playBar) playBar.hidden = true;
  } else {
    renderWhatIfChangeChips();
    if (state.whatif.compareResult) {
      if (kpiStrip) kpiStrip.hidden = false;
      if (playBar) playBar.hidden = false;
    }
  }

  renderOperationsMap();
  if (state.selectedInspector?.kind === "node") {
    openNodeDrawer(state.selectedInspector.processId, state.selectedInspector.nodeId);
  } else if (state.selectedInspector?.kind === "pool") {
    openPoolDrawer(state.selectedInspector.resourceType);
  } else if (state.selectedInspector?.kind === "inventory") {
    openInventoryDrawer();
  }
}

function adjustPoolCapacity(resourceType, delta) {
  const pool = (state.operationModel?.resource_pools || []).find((p) => p.resource_type === resourceType);
  if (!pool) return;
  const baseCap = Number(pool.capacity_units || 1);
  const existingIdx = state.whatif.changes.findIndex(
    (c) => c.event_type === "resource_capacity_changed" && c.resource_type === resourceType && Number(c.effective_day) === 0
  );
  const currentDelta = existingIdx >= 0 ? Number(state.whatif.changes[existingIdx].capacity_delta) : 0;
  const nextDelta = currentDelta + delta;
  if (baseCap + nextDelta < 1) return;

  if (nextDelta === 0 && existingIdx >= 0) {
    state.whatif.changes.splice(existingIdx, 1);
  } else if (existingIdx >= 0) {
    const item = state.whatif.changes[existingIdx];
    item.capacity_delta = nextDelta;
    item.label = `${humanize(resourceType)} ${nextDelta > 0 ? `+${nextDelta}` : nextDelta} · Day 0`;
  } else {
    state.whatif.changes.push({
      id: state.whatif.nextChangeId++,
      event_type: "resource_capacity_changed",
      effective_day: 0,
      resource_type: resourceType,
      capacity_delta: nextDelta,
      label: `${humanize(resourceType)} ${nextDelta > 0 ? `+${nextDelta}` : nextDelta} · Day 0`,
    });
  }

  renderWhatIfChangeChips();
  renderOperationsMap();
  if (state.selectedInspector?.kind === "pool" && state.selectedInspector.resourceType === resourceType) {
    openPoolDrawer(resourceType);
  }
}

function addWhatIfChange(change) {
  if (change.event_type === "resource_capacity_changed" && Number(change.effective_day || 0) === 0) {
    adjustPoolCapacity(change.resource_type, Number(change.capacity_delta));
    return;
  }
  state.whatif.changes.push({
    id: state.whatif.nextChangeId++,
    ...change,
    effective_day: Number(change.effective_day || 0),
  });
  renderWhatIfChangeChips();
}

function removeWhatIfChange(id) {
  state.whatif.changes = state.whatif.changes.filter((c) => c.id !== id);
  renderWhatIfChangeChips();
  renderOperationsMap();
  if (state.selectedInspector?.kind === "pool") {
    openPoolDrawer(state.selectedInspector.resourceType);
  }
}

function resetWhatIf() {
  stopPlayback();
  state.whatif.changes = [];
  state.whatif.baselineSessionId = null;
  state.whatif.altSessionId = null;
  state.whatif.compareResult = null;
  state.whatif.auditLoadedRunId = null;
  state.playback.day = 0;
  state.playback.maxDay = 0;

  const kpiStrip = document.getElementById("whatif-kpi-strip");
  const zeroNotice = document.getElementById("whatif-zero-impact");
  const playBar = document.getElementById("ops-playback-bar");
  const auditDrawer = document.getElementById("ops-audit-drawer");
  if (kpiStrip) {
    kpiStrip.innerHTML = "";
    kpiStrip.hidden = true;
  }
  if (zeroNotice) {
    zeroNotice.textContent = "";
    zeroNotice.hidden = true;
  }
  if (playBar) playBar.hidden = true;
  if (auditDrawer) auditDrawer.open = false;
  ["audit-evidence", "trace-table", "accounting-table"].forEach((id) => {
    const node = document.getElementById(id);
    if (node) node.textContent = "";
  });

  renderWhatIfChangeChips();
  renderOperationsMap();
}

function renderWhatIfChangeChips() {
  const container = document.getElementById("whatif-change-chips");
  if (!container) return;
  container.innerHTML = "";
  if (!state.whatif.changes.length) {
    container.appendChild(
      el("span", "muted", "Adjust staffing (+/−), step durations, inventory restock, supplier lead time, or insert orders on the map.")
    );
    return;
  }
  state.whatif.changes.forEach((change) => {
    const chip = el("span", "whatif-chip");
    chip.appendChild(el("span", null, change.label || humanize(change.event_type)));
    const removeBtn = el("button", null, "×");
    removeBtn.type = "button";
    removeBtn.setAttribute("aria-label", `Remove ${change.label || change.event_type}`);
    removeBtn.addEventListener("click", () => removeWhatIfChange(change.id));
    chip.appendChild(removeBtn);
    container.appendChild(chip);
  });
}

function toEventRequestPayload(change) {
  const day = String(change.effective_day ?? 0);
  if (change.event_type === "resource_capacity_changed") {
    return {
      event_type: "resource_capacity_changed",
      effective_day: day,
      resource_type: change.resource_type,
      capacity_delta: Number(change.capacity_delta),
    };
  }
  if (change.event_type === "supplier_delivery_delayed") {
    const body = {
      event_type: "supplier_delivery_delayed",
      effective_day: day,
      days_delta: String(change.days_delta),
    };
    if (change.purchase_order_number) body.purchase_order_number = change.purchase_order_number;
    return body;
  }
  if (change.event_type === "activity_duration_changed") {
    return {
      event_type: "activity_duration_changed",
      effective_day: day,
      process_id: change.process_id,
      activity_id: change.activity_id,
      hours: String(change.hours),
    };
  }
  if (change.event_type === "process_parameter_changed") {
    return {
      event_type: "process_parameter_changed",
      effective_day: day,
      process_id: change.process_id,
      parameter: change.parameter,
      value: String(change.value),
    };
  }
  if (change.event_type === "inventory_replenishment") {
    return {
      event_type: "inventory_replenishment",
      effective_day: day,
      sku: change.sku,
      quantity: String(change.quantity),
    };
  }
  const orderBody = {
    event_type: "order_arrival",
    effective_day: day,
    sku: change.sku,
    quantity: String(change.quantity),
    priority: Number(change.priority ?? 0),
  };
  if (change.unit_price) orderBody.unit_price = String(change.unit_price);
  return orderBody;
}

async function runWhatIfComparison() {
  const horizonSelect = document.getElementById("whatif-horizon");
  const horizonDays = Number(horizonSelect?.value || state.whatif.horizonDays || 14);
  state.whatif.horizonDays = horizonDays;
  const seed = state.whatif.seed;

  const runBtn = document.getElementById("whatif-run-btn");
  if (runBtn) runBtn.disabled = true;

  try {
    const baseline = await api("/api/sessions", {
      method: "POST",
      body: JSON.stringify({ name: "Operations Baseline" }),
    });
    const alt = await api(`/api/sessions/${baseline.simulation_session_id}/fork`, {
      method: "POST",
      body: JSON.stringify({ name: "Operations What-if" }),
    });

    for (const change of state.whatif.changes) {
      await api(`/api/sessions/${alt.simulation_session_id}/events`, {
        method: "POST",
        body: JSON.stringify(toEventRequestPayload(change)),
      });
    }

    const compareResult = await api("/api/compare", {
      method: "POST",
      body: JSON.stringify({
        baseline: { session_id: baseline.simulation_session_id, horizon_days: horizonDays, random_seed: seed },
        alternative: { session_id: alt.simulation_session_id, horizon_days: horizonDays, random_seed: seed },
      }),
    });

    state.whatif.baselineSessionId = baseline.simulation_session_id;
    state.whatif.altSessionId = alt.simulation_session_id;
    state.whatif.compareResult = compareResult;
    state.whatif.auditLoadedRunId = null;

    const auditDrawer = document.getElementById("ops-audit-drawer");
    if (auditDrawer) auditDrawer.open = false;

    const badge = document.getElementById("whatif-safety-badge");
    if (badge && compareResult.alternative?.actual_state_unchanged) {
      badge.textContent = "Simulated What-if · Actual State unchanged";
    }

    renderWhatIfKpis(compareResult, horizonDays);
    setupPlayback(compareResult, horizonDays);
  } finally {
    if (runBtn) runBtn.disabled = false;
  }
}

const WHATIF_KPI_SPECS = [
  { key: "ending_backlog", label: "Ending Backlog", fmt: (v) => formatNumber(v), lowerIsBetter: true },
  { key: "fulfilment_rate", label: "Fulfilment Rate", fmt: (v) => formatPercent(v), lowerIsBetter: false },
  { key: "average_waiting_hours", label: "Avg Wait Hours", fmt: (v) => `${formatNumber(v, 1)}h`, lowerIsBetter: true },
  { key: "stockout_count", label: "Stockout Waits", fmt: (v) => formatNumber(v), lowerIsBetter: true },
  { key: "gross_profit", label: "Gross Profit", fmt: (v) => formatSgd(v), lowerIsBetter: false },
  { key: "ending_cash", label: "Ending Cash", fmt: (v) => formatSgd(v), lowerIsBetter: false },
  { key: "minimum_cash", label: "Minimum Cash", fmt: (v) => formatSgd(v), lowerIsBetter: false },
];

function isComparisonZeroImpact(compareResult) {
  const comp = compareResult?.comparison || {};
  const allKpisZero = Object.values(comp).every((row) => Number(row?.difference || 0) === 0);
  if (!allKpisZero) return false;
  const baseTl = compareResult?.baseline?.node_timeline || [];
  const altTl = compareResult?.alternative?.node_timeline || [];
  const baseEnd = baseTl[baseTl.length - 1]?.nodes || {};
  const altEnd = altTl[altTl.length - 1]?.nodes || {};
  for (const key of Object.keys(baseEnd)) {
    if (
      baseEnd[key]?.queued !== altEnd[key]?.queued ||
      baseEnd[key]?.blocked !== altEnd[key]?.blocked
    ) {
      return false;
    }
  }
  return true;
}

function renderWhatIfKpis(compareResult, horizonDays) {
  const strip = document.getElementById("whatif-kpi-strip");
  const zeroNotice = document.getElementById("whatif-zero-impact");
  const comp = compareResult?.comparison || {};
  if (strip) {
    strip.innerHTML = "";
    strip.hidden = false;
    WHATIF_KPI_SPECS.forEach((spec) => {
      const row = comp[spec.key];
      if (!row) return;
      const card = el("div", "whatif-kpi-card");
      card.appendChild(el("span", "whatif-kpi-label", spec.label));

      const vals = el("div", "whatif-kpi-values mono");
      vals.appendChild(el("span", "muted", spec.fmt(row.baseline)));
      vals.appendChild(el("span", null, "→"));
      vals.appendChild(el("strong", null, spec.fmt(row.alternative)));
      card.appendChild(vals);

      const diffNum = Number(row.difference || 0);
      const isZero = Number.isNaN(diffNum) || diffNum === 0;
      const isGood = !isZero && (spec.lowerIsBetter ? diffNum < 0 : diffNum > 0);
      const cls = isZero ? "delta-neutral" : isGood ? "delta-good" : "delta-bad";
      const prefix = diffNum > 0 ? "+" : "";
      const diffLabel = isZero ? "No change (0)" : `${prefix}${spec.fmt(row.difference)}`;
      card.appendChild(el("span", `whatif-kpi-delta mono ${cls}`, diffLabel));

      strip.appendChild(card);
    });
  }

  if (zeroNotice) {
    if (isComparisonZeroImpact(compareResult)) {
      const hasStockGateBlock = (state.operationModel?.summary?.blocked_objects || 0) > 0;
      const hint = hasStockGateBlock
        ? "Possible reason: orders are blocked by inventory stock shortages rather than staff capacity."
        : "Possible reason: existing capacity already clears the queue within this horizon, or events take effect after orders finish.";
      zeroNotice.textContent = `No measurable impact within ${horizonDays} days (baseline and alternative produced identical results). ${hint}`;
      zeroNotice.hidden = false;
    } else {
      zeroNotice.textContent = "";
      zeroNotice.hidden = true;
    }
  }
}

function setupPlayback(compareResult, horizonDays) {
  stopPlayback();
  const timeline = compareResult?.alternative?.node_timeline || [];
  const maxDay = Math.max(0, timeline.length - 1);
  state.playback.maxDay = maxDay;
  state.playback.day = Math.min(horizonDays, maxDay);

  const playBar = document.getElementById("ops-playback-bar");
  if (playBar) playBar.hidden = timeline.length === 0;

  const scrub = document.getElementById("scrub");
  if (scrub) {
    scrub.max = String(maxDay);
    scrub.value = String(state.playback.day);
    scrub.disabled = timeline.length === 0;
  }
  ["play", "pause", "step"].forEach((id) => {
    const btn = document.getElementById(id);
    if (btn) btn.disabled = timeline.length === 0;
  });
  applyPlaybackFrame(state.playback.day);
}

function applyPlaybackFrame(dayIndex) {
  const maxDay = state.playback.maxDay || 0;
  const bounded = Math.max(0, Math.min(Number(dayIndex || 0), maxDay));
  state.playback.day = bounded;
  const scrub = document.getElementById("scrub");
  if (scrub) scrub.value = String(bounded);
  const clock = document.getElementById("clock");
  if (clock) clock.textContent = `Day ${bounded} / ${maxDay}`;
  renderOperationsMap();
}

function stepPlayback() {
  const next = state.playback.day >= state.playback.maxDay ? 0 : state.playback.day + 1;
  applyPlaybackFrame(next);
}

function playPlayback() {
  stopPlayback();
  if (state.playback.day >= state.playback.maxDay) {
    applyPlaybackFrame(0);
  }
  state.playback.timer = window.setInterval(() => {
    if (state.playback.day >= state.playback.maxDay) {
      stopPlayback();
      return;
    }
    applyPlaybackFrame(state.playback.day + 1);
  }, 550);
}

function stopPlayback() {
  if (state.playback.timer !== null) {
    window.clearInterval(state.playback.timer);
    state.playback.timer = null;
  }
}

async function loadLazyAuditEvidence() {
  const altSessionId = state.whatif.altSessionId;
  const altRunId = state.whatif.compareResult?.alternative?.simulation_run_id;
  if (!altSessionId || !altRunId || state.whatif.auditLoadedRunId === altRunId) return;
  const result = await api(`/api/sessions/${altSessionId}/run`, {
    method: "POST",
    body: JSON.stringify({
      horizon_days: state.whatif.horizonDays,
      random_seed: state.whatif.seed,
      include_trace: true,
    }),
  });
  state.whatif.auditLoadedRunId = altRunId;
  renderAudit(result);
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

/**
 * Load consolidated BI summary in one HTTP call.
 */
async function loadOverview() {
  const payload = await api("/api/overview");
  renderOverview(payload);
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
 * Jump from an AI Evidence link into the Operations Flow Map and highlight the relevant object/node.
 */
function navigateToProcessObject(objectNumber = "", nodeId = "") {
  showFunctionPage("operations");
  setOperationsMode("actual");
  const model = state.operationModel;
  if (objectNumber && model?.objects?.some((o) => o.object_number === objectNumber)) {
    selectTracedObject(objectNumber);
  } else if (nodeId && model?.lanes) {
    for (const lane of model.lanes) {
      const q = (lane.queues || []).find((item) => item.node_id === nodeId);
      if (q) {
        openNodeDrawer(lane.process_id, q.node_id);
        break;
      }
    }
  }
  document.getElementById("processes-panel")?.scrollIntoView?.({ behavior: "smooth", block: "start" });
}

/**
 * Map run_what_if_simulation assumptions (one per change: {type, ...}) to What-if changes.
 */
function evidenceAssumptionsToChanges(assumptions) {
  const changes = [];
  for (const a of assumptions) {
    const day = Number(a.day || 0);
    const dayLabel = day ? ` · Day ${day}` : "";
    if (a.type === "staff") {
      const delta = Number(a.delta);
      changes.push({
        event_type: "resource_capacity_changed",
        effective_day: day,
        resource_type: a.resource_type,
        capacity_delta: delta,
        label: `${humanize(a.resource_type)} ${delta > 0 ? `+${delta}` : delta}${dayLabel || " · Day 0"}`,
      });
    } else if (a.type === "step_duration") {
      changes.push({
        event_type: "activity_duration_changed",
        effective_day: day,
        process_id: a.process_id,
        activity_id: a.step,
        hours: Number(a.hours),
        label: `${humanize(a.step)} ${formatNumber(a.hours, 2)}h${dayLabel}`,
      });
    } else if (a.type === "process_parameter") {
      changes.push({
        event_type: "process_parameter_changed",
        effective_day: day,
        process_id: a.process_id,
        parameter: a.parameter,
        value: Number(a.value),
        label: `${humanize(a.parameter)} = ${formatNumber(a.value, 2)}${dayLabel}`,
      });
    } else if (a.type === "supplier_delivery") {
      const days = Number(a.days);
      changes.push({
        event_type: "supplier_delivery_delayed",
        effective_day: 0,
        days_delta: days,
        purchase_order_number: a.purchase_order || null,
        label: `${a.purchase_order || "Next PO"} ${days < 0 ? `${days}d (expedite)` : `+${days}d (delay)`}`,
      });
    } else if (a.type === "stock_arrival") {
      changes.push({
        event_type: "inventory_replenishment",
        effective_day: day,
        sku: a.sku,
        quantity: Number(a.quantity),
        label: `Restock ${a.sku} +${formatNumber(a.quantity)}${dayLabel}`,
      });
    } else if (a.type === "new_order") {
      changes.push({
        event_type: "order_arrival",
        effective_day: day,
        sku: a.sku,
        quantity: Number(a.quantity),
        unit_price: a.unit_price || null,
        priority: Number(a.priority || 0),
        label: `New order ${a.sku} × ${formatNumber(a.quantity)}${dayLabel}`,
      });
    }
  }
  return changes;
}

function openWhatIfFromEvidence(data = {}) {
  showFunctionPage("operations");
  setOperationsMode("whatif");
  resetWhatIf();

  const horizon = Number(data.horizon_days || 14);
  state.whatif.horizonDays = [7, 14, 30].includes(horizon) ? horizon : 14;
  const horizonSelect = document.getElementById("whatif-horizon");
  if (horizonSelect) horizonSelect.value = String(state.whatif.horizonDays);

  for (const change of evidenceAssumptionsToChanges(data.assumptions || [])) {
    addWhatIfChange(change);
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
  if (Array.isArray(d.diagnoses)) {
    d.diagnoses.forEach((dx) => {
      const main = (dx.causes || [])[0];
      facts.push(`${humanize(String(dx.step || "").split(".").pop())}: ${main?.summary || humanize(dx.main_cause)}`);
    });
  }
  if (Array.isArray(d.step_changes) && d.step_changes.length) {
    const top = d.step_changes[0];
    facts.push(
      `${humanize(String(top.step).split(".").pop())}: ${top.queued.baseline} -> ${top.queued.alternative} orders (simulated)`
    );
  }
  if (item.state_type === "external" && Array.isArray(d.sources)) {
    facts.push(`Web search "${d.query}": ${d.sources.length} public sources (unverified)`);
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
  if (tool === "diagnose_bottleneck" && Array.isArray(d.diagnoses)) {
    d.diagnoses.slice(0, 2).forEach((dx) => {
      const nodeId = String(dx.step || "").split(".").pop();
      if (nodeId) refs.push({ label: `Open ${humanize(nodeId)} →`, kind: "process", objectNumber: "", nodeId });
    });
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
        : item.state_type === "external"
          ? "Public Web"
          : "Actual State";
    const toneClass = item.status === "error"
      ? "tone-bad"
      : item.state_type === "simulated" || item.state_type === "external"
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
    if (item.state_type === "external") {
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
        else if (ref.kind === "simulation") openWhatIfFromEvidence(item.data);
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
    description: "Inspect the imported tables (read-only) and view business signals.",
  },
  operations: {
    eyebrow: "ENTERPRISE FLOW MAP",
    title: "Operations & What-if",
    description: "Live Order-to-Cash & Procure-to-Pay flow map with shared staff/inventory pools and inline What-if simulation.",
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
  assistant: "assistant",
};

function showFunctionPage(pageId, updateHash = true) {
  let requestedMode = null;
  let targetId = pageId;
  if (pageId === "simulation") {
    targetId = "operations";
    requestedMode = "whatif";
  }
  const config = FUNCTION_PAGES[targetId] || FUNCTION_PAGES.overview;
  const resolvedId = FUNCTION_PAGES[targetId] ? targetId : "overview";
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
  if (requestedMode) {
    setOperationsMode(requestedMode);
  } else if (resolvedId === "operations") {
    scheduleDrawFlowConnectors();
  }
  document.querySelector(".app-main")?.scrollTo?.({ top: 0, behavior: "smooth" });
}

function initFunctionNavigation() {
  document.querySelectorAll("[data-page-target]").forEach((button) => {
    button.addEventListener("click", () => showFunctionPage(button.dataset.pageTarget));
  });
  const requested = window.location.hash.slice(1);
  const validInitial = requested === "simulation" || FUNCTION_PAGES[requested];
  showFunctionPage(validInitial ? requested : "overview", false);
  window.addEventListener?.("hashchange", () => {
    const pageId = window.location.hash.slice(1);
    if (pageId === "simulation" || FUNCTION_PAGES[pageId]) showFunctionPage(pageId, false);
  });
}

// ---- Wiring -----------------------------------------------------------------

function init() {
  initFunctionNavigation();

  document.getElementById("ops-mode-actual").addEventListener("click", () => setOperationsMode("actual"));
  document.getElementById("ops-mode-whatif").addEventListener("click", () => setOperationsMode("whatif"));
  document.getElementById("ops-drawer-close").addEventListener("click", closeInspectorDrawer);

  document.getElementById("ops-object-search").addEventListener("change", (e) => {
    const val = e.target.value.trim();
    if (val) selectTracedObject(val);
  });
  document.getElementById("ops-object-search").addEventListener("input", (e) => {
    const val = e.target.value.trim();
    const match = (state.operationModel?.objects || []).find(
      (o) => o.object_number.toLowerCase() === val.toLowerCase()
    );
    if (match) selectTracedObject(match.object_number);
    else if (!val) selectTracedObject("");
  });
  document.getElementById("ops-object-clear").addEventListener("click", () => {
    const input = document.getElementById("ops-object-search");
    if (input) input.value = "";
    selectTracedObject("");
  });

  document.getElementById("whatif-preset-warehouse").addEventListener("click", () => {
    adjustPoolCapacity("warehouse_staff", 1);
  });
  document.getElementById("whatif-preset-supplier").addEventListener("click", () => {
    addWhatIfChange({
      event_type: "supplier_delivery_delayed",
      effective_day: 0,
      days_delta: -3,
      purchase_order_number: null,
      label: "Next PO -3d (expedite)",
    });
  });
  document.getElementById("whatif-reset-btn").addEventListener("click", resetWhatIf);
  document.getElementById("whatif-horizon").addEventListener("change", (e) => {
    state.whatif.horizonDays = Number(e.target.value || 14);
  });
  document.getElementById("whatif-run-btn").addEventListener("click", () =>
    runAction("Running isolated What-if comparison…", runWhatIfComparison)
  );
  document.getElementById("ops-audit-drawer").addEventListener("toggle", (e) => {
    if (e.target.open) {
      runAction("Loading trace and accounting evidence…", loadLazyAuditEvidence);
    }
  });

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
    runAction("Loading demo dataset…", loadDemoDataset)
  );
  document.getElementById("open-import-dataset-btn").addEventListener("click", openImportDatasetDialog);
  document.getElementById("close-import-dataset").addEventListener("click", () =>
    document.getElementById("import-dataset-dialog").close()
  );
  document.getElementById("import-dataset-form").addEventListener("submit", (event) =>
    runAction("Importing dataset…", () => submitDatasetImport(event))
  );
  document.getElementById("toggle-upload-guide").addEventListener("click", () => {
    const p = document.getElementById("upload-guide-panel");
    p.hidden = !p.hidden;
  });
  document.getElementById("download-table-template-btn").addEventListener("click", () => {
    window.location.href = `/api/v1/data/tables/${encodeURIComponent(state.activeTableId)}/template`;
  });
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

  window.addEventListener?.("resize", scheduleDrawFlowConnectors);
  document.getElementById("assistant-verify-btn")?.addEventListener("click", () =>
    refreshAssistantStatus(true)
  );
  refreshAssistantStatus(false);
  runAction("Loading Actual State and process configuration…", loadReference);
  runAction("Loading BI overview summary…", loadOverview);
}

document.addEventListener("DOMContentLoaded", init);
