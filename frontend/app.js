"use strict";

// Business Coordinator demo SPA. Vanilla JS, no build step. All numeric values
// arrive as strings (Decimal) from the API and are displayed verbatim.

const state = {
  conversationId: null,
  chatBusy: false,
  processes: [],
  operationModel: null,
  simulationLevers: null,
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
  overviewPayload: null,
  opsMode: "actual",
  selectedInspector: null,
  highlightedRole: null,
  highlightedInventory: false,
  whatif: {
    changes: [],
    nextChangeId: 1,
    horizonDays: 14,
    seed: 42,
    viewSide: "alternative",
    baselineSessionId: null,
    altSessionId: null,
    compareResult: null,
    auditLoadedRunId: null,
  },
  canvas: {
    panX: 18,
    panY: 16,
    zoom: 1,
    positions: {},
    initialized: false,
    suppressClickUntil: 0,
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

// ---- Interactive Enterprise Flow Canvas & Live What-if Operation Model ------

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

const CANVAS_NODE_W = 174;
const CANVAS_NODE_H = 128;
const CANVAS_INV_W = 280;
const CANVAS_INV_H = 114;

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

function getStagedOverrides() {
  const staffDeltas = {};
  const durationOverrides = {};
  const paramOverrides = {};
  for (const ch of state.whatif.changes) {
    if (ch.event_type === "resource_capacity_changed") {
      staffDeltas[ch.resource_type] = (staffDeltas[ch.resource_type] || 0) + Number(ch.capacity_delta || 0);
    } else if (ch.event_type === "activity_duration_changed") {
      durationOverrides[`${ch.process_id}.${ch.activity_id}`] = Number(ch.hours);
    } else if (ch.event_type === "process_parameter_changed") {
      paramOverrides[`${ch.process_id}.${ch.parameter}`] = Number(ch.value);
    }
  }
  return { staffDeltas, durationOverrides, paramOverrides };
}

function getEffectiveRoleCapacity(resourceType, baseCap) {
  const base = Number(baseCap || 0);
  if (state.opsMode !== "whatif" || !resourceType) return base;
  const { staffDeltas } = getStagedOverrides();
  return Math.max(1, base + (staffDeltas[resourceType] || 0));
}

function getParameterNameForQueue(processId, queue) {
  const lever = (state.simulationLevers?.step_durations || []).find(
    (s) => s.process_id === processId && s.step === queue.node_id
  );
  if (lever?.set_by_parameter) return lever.set_by_parameter;
  const known = {
    "order_to_cash.collect_customer_payment": "customer_payment_delay_hours",
    "procure_to_pay.pay_supplier": "supplier_payment_terms_hours",
  };
  return known[`${processId}.${queue.node_id}`] || null;
}

function computeCumulativeCompleted(timeline, upToDay, nodeKey) {
  let sum = 0;
  for (let d = 0; d <= upToDay && d < timeline.length; d++) {
    sum += Number(timeline[d]?.nodes?.[nodeKey]?.completed_today || 0);
  }
  return sum;
}

function deriveSimulatedWorkloadStatus(blocked, drainHours, queued, inProgress, movedOn) {
  if (blocked > 0) return "blocked";
  if (drainHours != null && Number(drainHours) >= 4) return "bottleneck";
  if (queued > 0 || inProgress > 0) return "active";
  return movedOn > 0 ? "flowing" : "idle";
}

/**
 * Project the base OperationModel with either staged What-if parameters or live
 * simulation results from compareResult.node_timeline[day], directly updating
 * node queues, blocked counts, staffing, drain hours, statuses, and inventory.
 */
function buildDisplayedModel() {
  const base = state.operationModel;
  if (!base) return null;

  const { staffDeltas, durationOverrides, paramOverrides } = getStagedOverrides();
  const isWhatIf = state.opsMode === "whatif";
  const compare = isWhatIf ? state.whatif.compareResult : null;
  const viewSide = state.whatif.viewSide === "baseline" ? "baseline" : "alternative";

  if (!compare) {
    const lanes = (base.lanes || []).map((lane) => ({
      ...lane,
      queues: (lane.queues || []).map((q) => {
        const nodeKey = `${lane.process_id}.${q.node_id}`;
        const baseCap = Number(q.capacity_units || 0);
        const effCap = getEffectiveRoleCapacity(q.resource_type, baseCap);
        const paramName = getParameterNameForQueue(lane.process_id, q);
        const paramVal = paramName ? paramOverrides[`${lane.process_id}.${paramName}`] : undefined;
        const overriddenHours =
          durationOverrides[nodeKey] !== undefined ? durationOverrides[nodeKey] : paramVal;
        return {
          ...q,
          staged_capacity_units: isWhatIf && q.resource_type ? effCap : baseCap,
          staged_duration_hours: isWhatIf && overriddenHours !== undefined ? overriddenHours : q.duration_hours,
          has_staged_change:
            isWhatIf &&
            ((q.resource_type && (staffDeltas[q.resource_type] || 0) !== 0) || overriddenHours !== undefined),
        };
      }),
    }));
    return {
      ...base,
      lanes,
      isSimulatedView: false,
      simDay: 0,
      simViewSide: null,
      simulated_inventory: null,
      baseline_inventory: null,
    };
  }

  const sideObj = compare[viewSide] || compare.alternative;
  const sideTimeline = sideObj?.node_timeline || [];
  const baseTimeline = compare.baseline?.node_timeline || [];
  const altTimeline = compare.alternative?.node_timeline || [];
  const day = Math.max(0, Math.min(state.playback.day || 0, Math.max(0, sideTimeline.length - 1)));
  const dayEntry = sideTimeline[day] || sideTimeline[sideTimeline.length - 1] || {};
  const baseEntry = baseTimeline[day] || baseTimeline[baseTimeline.length - 1] || {};
  const altEntry = altTimeline[day] || altTimeline[altTimeline.length - 1] || {};

  let bestBottleneckKey = null;
  let bestBottleneckScore = [-1, -1];

  const lanes = (base.lanes || []).map((lane) => {
    let laneActive = 0;
    let laneBlocked = 0;
    let laneTerminalDone = 0;

    const queues = (lane.queues || []).map((q) => {
      const nodeKey = `${lane.process_id}.${q.node_id}`;
      const nodeSnap = dayEntry.nodes?.[nodeKey];
      const baseSnap = baseEntry.nodes?.[nodeKey];
      const altSnap = altEntry.nodes?.[nodeKey];
      const poolSnap = q.resource_type ? dayEntry.pools?.[q.resource_type] : null;

      const queued = nodeSnap ? Number(nodeSnap.queued || 0) : Number(q.queue_depth || 0);
      const blocked = nodeSnap ? Number(nodeSnap.blocked || 0) : Number(q.blocked_count || 0);
      const inProgress = nodeSnap ? Number(nodeSnap.in_progress || 0) : 0;
      const completedToday = nodeSnap ? Number(nodeSnap.completed_today || 0) : 0;
      const completedCumulative = nodeSnap
        ? computeCumulativeCompleted(sideTimeline, day, nodeKey)
        : 0;

      const cap = poolSnap ? Number(poolSnap.capacity || 0) : Number(q.capacity_units || 0);
      const busy = poolSnap ? Number(poolSnap.busy || 0) : 0;

      const paramName = getParameterNameForQueue(lane.process_id, q);
      const paramVal =
        viewSide === "alternative" && paramName
          ? paramOverrides[`${lane.process_id}.${paramName}`]
          : undefined;
      const overrideDur =
        viewSide === "alternative"
          ? (durationOverrides[nodeKey] !== undefined ? durationOverrides[nodeKey] : paramVal)
          : undefined;
      const effDuration =
        overrideDur !== undefined
          ? overrideDur
          : q.duration_hours != null
            ? Number(q.duration_hours)
            : null;
      const drainHours =
        cap > 0 && effDuration != null ? ((queued * effDuration) / cap).toFixed(2) : null;

      const movedOn = completedCumulative + Number(q.passed_count || 0);
      const workloadStatus = deriveSimulatedWorkloadStatus(
        blocked,
        drainHours,
        queued,
        inProgress,
        movedOn
      );

      laneActive += queued;
      laneBlocked += blocked;
      if (!(q.next && q.next.length)) {
        laneTerminalDone += Number(q.completed_count || 0) + completedCumulative;
      }

      if (queued > 0) {
        if (
          blocked > bestBottleneckScore[0] ||
          (blocked === bestBottleneckScore[0] && queued > bestBottleneckScore[1])
        ) {
          bestBottleneckScore = [blocked, queued];
          bestBottleneckKey = nodeKey;
        }
      }

      const simBaseQ = baseSnap ? Number(baseSnap.queued || 0) : queued;
      const simAltQ = altSnap ? Number(altSnap.queued || 0) : queued;

      return {
        ...q,
        queue_depth: queued,
        blocked_count: blocked,
        in_progress: inProgress,
        completed_today: completedToday,
        completed_cumulative: completedCumulative,
        capacity_units: cap,
        busy_units: busy,
        staged_capacity_units: cap,
        staged_duration_hours: effDuration,
        estimated_drain_hours: drainHours,
        workload_status: workloadStatus,
        sim_baseline_queued: simBaseQ,
        sim_alt_queued: simAltQ,
        sim_delta: simAltQ - simBaseQ,
        has_staged_change: overrideDur !== undefined || (viewSide === "alternative" && q.resource_type && (staffDeltas[q.resource_type] || 0) !== 0),
      };
    });

    return {
      ...lane,
      active_in_queues: laneActive,
      blocked_count: laneBlocked,
      completed_count: laneTerminalDone || lane.completed_count,
      queues,
    };
  });

  return {
    ...base,
    summary: {
      ...(base.summary || {}),
      top_bottleneck: bestBottleneckKey,
    },
    lanes,
    isSimulatedView: true,
    simDay: day,
    simViewSide: viewSide,
    simulated_inventory: dayEntry.inventory || null,
    baseline_inventory: baseEntry.inventory || null,
  };
}

function findLaneAndQueue(processId, nodeId, modelOverride = null) {
  const lanes = (modelOverride || state.operationModel)?.lanes || [];
  for (const lane of lanes) {
    if (processId && lane.process_id !== processId) continue;
    const queue = (lane.queues || []).find((q) => q.node_id === nodeId);
    if (queue) return { lane, queue };
  }
  return null;
}

function computeDefaultPositions(model) {
  const positions = {};
  const o2c = (model.lanes || []).find((l) => l.process_id === "order_to_cash");
  const p2p = (model.lanes || []).find((l) => l.process_id === "procure_to_pay");
  const o2cQueues = [...(o2c?.queues || [])].sort((a, b) => Number(a.step_index) - Number(b.step_index));
  const p2pQueues = [...(p2p?.queues || [])].sort((a, b) => Number(a.step_index) - Number(b.step_index));

  o2cQueues.forEach((q, idx) => {
    positions[`order_to_cash.${q.node_id}`] = { x: 42 + idx * 214, y: 78, w: CANVAS_NODE_W, h: CANVAS_NODE_H };
  });
  positions.inventory_pool = { x: 750, y: 262, w: CANVAS_INV_W, h: CANVAS_INV_H };
  p2pQueues.forEach((q, idx) => {
    positions[`procure_to_pay.${q.node_id}`] = { x: 256 + idx * 214, y: 452, w: CANVAS_NODE_W, h: CANVAS_NODE_H };
  });
  return positions;
}

function ensureCanvasPositions(model) {
  const defaults = computeDefaultPositions(model);
  if (!state.canvas.initialized) {
    state.canvas.positions = defaults;
    state.canvas.initialized = true;
    return;
  }
  for (const [key, box] of Object.entries(defaults)) {
    if (!state.canvas.positions[key]) {
      state.canvas.positions[key] = box;
    }
  }
}

function applyCanvasTransform() {
  const world = document.getElementById("ops-canvas-world");
  if (world?.style) {
    world.style.transform = `translate(${state.canvas.panX}px, ${state.canvas.panY}px) scale(${state.canvas.zoom})`;
  }
  const zoomLabel = document.getElementById("canvas-zoom-label");
  if (zoomLabel) {
    zoomLabel.textContent = `${Math.round(state.canvas.zoom * 100)}%`;
  }
}

function setCanvasZoom(nextZoom, anchorX = null, anchorY = null) {
  const prevZoom = state.canvas.zoom;
  const clamped = Math.max(0.45, Math.min(1.65, Number(nextZoom.toFixed(2))));
  if (anchorX !== null && anchorY !== null) {
    const worldX = (anchorX - state.canvas.panX) / prevZoom;
    const worldY = (anchorY - state.canvas.panY) / prevZoom;
    state.canvas.panX = anchorX - worldX * clamped;
    state.canvas.panY = anchorY - worldY * clamped;
  }
  state.canvas.zoom = clamped;
  applyCanvasTransform();
}

function fitCanvasView() {
  const canvas = document.getElementById("ops-flow-canvas");
  const boxes = Object.values(state.canvas.positions);
  if (!canvas || !boxes.length || typeof canvas.getBoundingClientRect !== "function") {
    applyCanvasTransform();
    return;
  }
  const rect = canvas.getBoundingClientRect();
  if (!rect.width || !rect.height) return;
  const minX = Math.min(...boxes.map((b) => b.x)) - 26;
  const minY = Math.min(...boxes.map((b) => b.y)) - 52;
  const maxX = Math.max(...boxes.map((b) => b.x + b.w)) + 26;
  const maxY = Math.max(...boxes.map((b) => b.y + b.h)) + 44;
  const worldW = Math.max(400, maxX - minX);
  const worldH = Math.max(300, maxY - minY);
  const zoom = Math.max(0.48, Math.min(1.08, Math.min(rect.width / worldW, rect.height / worldH)));
  state.canvas.zoom = Number(zoom.toFixed(2));
  state.canvas.panX = Math.round((rect.width - worldW * state.canvas.zoom) / 2 - minX * state.canvas.zoom);
  state.canvas.panY = Math.round((rect.height - worldH * state.canvas.zoom) / 2 - minY * state.canvas.zoom);
  applyCanvasTransform();
}

function resetCanvasLayout() {
  if (!state.operationModel) return;
  state.canvas.positions = computeDefaultPositions(state.operationModel);
  state.canvas.initialized = true;
  state.canvas.zoom = 1;
  state.canvas.panX = 18;
  state.canvas.panY = 16;
  renderOperationsMap();
  fitCanvasView();
}

function renderLaneBandHeader(containerId, lane, isSimulated) {
  const band = document.getElementById(containerId);
  if (!band) return;
  band.innerHTML = "";
  if (!lane) return;
  const header = el("div", "flow-lane-header");
  const title = el("div", "flow-lane-title");
  title.appendChild(el("span", null, lane.label || humanize(lane.process_id)));
  if (lane.blocked_count > 0) {
    title.appendChild(el("span", "status-pill tone-bad", `${formatNumber(lane.blocked_count)} blocked`));
  }
  if (isSimulated) {
    title.appendChild(el("span", "status-pill tone-info", "Simulated"));
  }
  header.appendChild(title);
  header.appendChild(
    el(
      "div",
      "flow-lane-stats mono",
      `${formatNumber(lane.active_in_queues)} active · ${formatNumber(lane.completed_count)} completed`
    )
  );
  band.appendChild(header);
}

function renderOperationsMap() {
  const displayed = buildDisplayedModel();
  if (!displayed) return;
  state.__lastDisplayedModel = displayed;

  ensureCanvasPositions(displayed);

  const metaEl = document.getElementById("ops-snapshot-meta");
  if (metaEl) {
    const asOfText = formatAsOfDate(displayed.as_of_time || state.snapshotMeta?.as_of_time);
    const snapId = (displayed.snapshot_id || state.snapshotMeta?.snapshot_id || "").slice(0, 8);
    if (displayed.isSimulatedView) {
      const sideText = displayed.simViewSide === "baseline" ? "Baseline" : "Simulated";
      metaEl.textContent = `${sideText} Day ${displayed.simDay} · Base snapshot ${snapId}`;
    } else {
      metaEl.textContent = snapId ? `As of ${asOfText} · Snapshot ${snapId}` : `As of ${asOfText}`;
    }
  }

  const datalist = document.getElementById("ops-object-datalist");
  if (datalist) {
    datalist.innerHTML = "";
    (displayed.objects || []).forEach((obj) => {
      const opt = el("option");
      opt.value = obj.object_number;
      opt.textContent = `${obj.object_number} · ${obj.sku} · ${humanize(obj.current_node_id)}`;
      datalist.appendChild(opt);
    });
  }

  const lanesById = new Map((displayed.lanes || []).map((lane) => [lane.process_id, lane]));
  renderLaneBandHeader("ops-lane-band-o2c", lanesById.get("order_to_cash"), displayed.isSimulatedView);
  renderLaneBandHeader("ops-lane-band-p2p", lanesById.get("procure_to_pay"), displayed.isSimulatedView);

  const nodesLayer = document.getElementById("ops-canvas-nodes");
  if (!nodesLayer) return;
  nodesLayer.innerHTML = "";

  const topBottleneck = displayed.summary?.top_bottleneck || "";
  const tracedObj = (displayed.objects || []).find((o) => o.object_number === state.tracedObjectNumber);

  (displayed.lanes || []).forEach((lane) => {
    const queues = [...(lane.queues || [])].sort((a, b) => Number(a.step_index) - Number(b.step_index));
    queues.forEach((queue) => {
      const nodeKey = `${lane.process_id}.${queue.node_id}`;
      const pos = state.canvas.positions[nodeKey] || { x: 40, y: 80, w: CANVAS_NODE_W, h: CANVAS_NODE_H };
      const statusClass = `status-${queue.workload_status || "idle"}`;
      const isTopBottleneck = topBottleneck === nodeKey;
      const isSelected =
        state.selectedInspector?.kind === "node" &&
        state.selectedInspector.processId === lane.process_id &&
        state.selectedInspector.nodeId === queue.node_id;
      const isTraced =
        tracedObj && tracedObj.process_id === lane.process_id && tracedObj.current_node_id === queue.node_id;
      const isRoleHighlighted = state.highlightedRole && queue.resource_type === state.highlightedRole;
      const isInvHighlighted = state.highlightedInventory && queue.touches_inventory;

      const classes = ["flow-node", statusClass];
      if (isTopBottleneck) classes.push("top-bottleneck");
      if (isSelected) classes.push("selected");
      if (isTraced) classes.push("traced");
      if (isRoleHighlighted || isInvHighlighted) classes.push("highlighted");
      if (displayed.isSimulatedView) classes.push("simulated-updated");

      const nodeCard = el("div", classes.join(" "));
      nodeCard.setAttribute("role", "button");
      nodeCard.setAttribute("tabindex", "0");
      nodeCard.dataset.processId = lane.process_id;
      nodeCard.dataset.nodeId = queue.node_id;
      nodeCard.dataset.nodeKey = nodeKey;
      if (nodeCard.style) {
        nodeCard.style.left = `${pos.x}px`;
        nodeCard.style.top = `${pos.y}px`;
      }
      nodeCard.setAttribute(
        "aria-label",
        `${queue.label}: ${queue.queue_depth} queued, ${queue.blocked_count || 0} blocked, status ${queue.workload_status}`
      );

      const openSelf = () => {
        if (Date.now() < (state.canvas.suppressClickUntil || 0)) return;
        openNodeDrawer(lane.process_id, queue.node_id);
      };
      nodeCard.addEventListener("click", openSelf);
      nodeCard.addEventListener("keydown", (event) => {
        if (event.key === "Enter" || event.key === " ") {
          event.preventDefault();
          openSelf();
        }
      });

      // Top row: Title + stock gate / duration badge
      const topRow = el("div", "flow-node-top");
      topRow.appendChild(el("span", "flow-node-title", queue.label));
      const badges = el("span", "flow-node-badges");
      if (queue.has_stock_gate) {
        const gate = el("span", "flow-node-gate", "🔒");
        gate.title = "Stock gate: waits if inventory is insufficient";
        badges.appendChild(gate);
      } else if (queue.touches_inventory) {
        const invIcon = el("span", "flow-node-gate", "📦");
        invIcon.title = "Touches inventory pool";
        badges.appendChild(invIcon);
      }
      const durText =
        queue.staged_duration_hours != null
          ? `${formatNumber(queue.staged_duration_hours, 1)}h`
          : queue.duration_kind === "until_field"
            ? "Due"
            : "—";
      const durChanged =
        queue.staged_duration_hours != null &&
        queue.duration_hours != null &&
        Number(queue.staged_duration_hours) !== Number(queue.duration_hours);
      badges.appendChild(
        el("span", `flow-node-duration mono ${durChanged ? "overridden" : ""}`.trim(), durText)
      );
      topRow.appendChild(badges);
      nodeCard.appendChild(topRow);

      // Metrics row: live queue_depth + blocked_count
      const metricsRow = el("div", "flow-node-metrics");
      metricsRow.appendChild(el("span", "flow-node-depth mono", formatNumber(queue.queue_depth)));
      if (Number(queue.blocked_count || 0) > 0) {
        metricsRow.appendChild(
          el("span", "flow-node-blocked mono", `⚠ ${formatNumber(queue.blocked_count)}`)
        );
      }
      nodeCard.appendChild(metricsRow);

      // Baseline vs Simulated delta pill when simulation ran
      if (displayed.isSimulatedView && queue.sim_baseline_queued !== undefined) {
        const delta = Number(queue.sim_delta || 0);
        const diffClass = delta < 0 ? "improved" : delta > 0 ? "worsened" : "";
        const arrow = delta < 0 ? `▼${Math.abs(delta)}` : delta > 0 ? `▲${delta}` : "—";
        const label =
          displayed.simViewSide === "baseline"
            ? `Alt: ${queue.sim_alt_queued}`
            : `vs Base ${queue.sim_baseline_queued} (${arrow})`;
        nodeCard.appendChild(el("div", `flow-node-diff mono ${diffClass}`.trim(), label));
      }

      // On-node Staff Row (replaces separate Shared Staff Pools!)
      if (queue.resource_type) {
        const baseCap = Number(queue.capacity_units || 0);
        const effCap = Number(queue.staged_capacity_units ?? baseCap);
        const roleShort = humanize(queue.resource_type).replace(" Staff", "");
        const modified = !displayed.isSimulatedView && effCap !== baseCap;
        const staffRow = el("div", `flow-node-staff-row ${modified ? "modified" : ""}`.trim());
        const staffText = displayed.isSimulatedView
          ? `👥 ${roleShort} ${queue.busy_units ?? 0}/${effCap}`
          : modified
            ? `👥 ${roleShort} ${baseCap}→${effCap}`
            : `👥 ${roleShort} · ${effCap}`;
        staffRow.appendChild(el("span", "mono", staffText));

        if (state.opsMode === "whatif") {
          const stepper = el("div", "node-staff-stepper");
          const minusBtn = el("button", null, "−");
          minusBtn.type = "button";
          minusBtn.dataset.staffAction = "dec";
          minusBtn.dataset.resourceType = queue.resource_type;
          minusBtn.setAttribute("aria-label", `Decrease ${humanize(queue.resource_type)} by 1`);
          minusBtn.disabled = effCap <= 1;
          minusBtn.addEventListener("click", (e) => {
            e.stopPropagation();
            adjustPoolCapacity(queue.resource_type, -1);
          });

          const plusBtn = el("button", null, "+");
          plusBtn.type = "button";
          plusBtn.dataset.staffAction = "inc";
          plusBtn.dataset.resourceType = queue.resource_type;
          plusBtn.setAttribute("aria-label", `Increase ${humanize(queue.resource_type)} by 1`);
          plusBtn.addEventListener("click", (e) => {
            e.stopPropagation();
            adjustPoolCapacity(queue.resource_type, 1);
          });

          stepper.appendChild(minusBtn);
          stepper.appendChild(plusBtn);
          staffRow.appendChild(stepper);
        }
        nodeCard.appendChild(staffRow);
      } else {
        const autoRow = el("div", "flow-node-staff-row auto");
        autoRow.appendChild(el("span", null, "⚙ Automated / Wait"));
        nodeCard.appendChild(autoRow);
      }

      // Footer: status label + quick What-if action where relevant
      const footer = el("div", "flow-node-footer");
      footer.appendChild(
        el("span", "flow-node-status-tag", WORKLOAD_LABELS[queue.workload_status] || queue.workload_status)
      );
      if (state.opsMode === "whatif") {
        if (queue.node_id === "receive_order") {
          const addBtn = el("button", "flow-node-action", "+ Order");
          addBtn.type = "button";
          addBtn.addEventListener("click", (e) => {
            e.stopPropagation();
            openNodeDrawer(lane.process_id, queue.node_id);
          });
          footer.appendChild(addBtn);
        } else if (queue.node_id === "wait_for_supplier_delivery") {
          const expBtn = el("button", "flow-node-action", "Lead ±d");
          expBtn.type = "button";
          expBtn.addEventListener("click", (e) => {
            e.stopPropagation();
            openNodeDrawer(lane.process_id, queue.node_id);
          });
          footer.appendChild(expBtn);
        }
      }
      nodeCard.appendChild(footer);

      nodesLayer.appendChild(nodeCard);
    });
  });

  renderInventoryHubNode(displayed, nodesLayer);
  renderCanvasEdges(displayed);
  applyCanvasTransform();
}

function renderInventoryHubNode(displayed, nodesLayer) {
  const items = displayed.inventory_pool || [];
  let shortage = 0;
  let low = 0;
  let healthy = 0;
  let totalOnHand = 0;

  if (displayed.simulated_inventory) {
    shortage = Number(displayed.simulated_inventory.shortage || 0);
    low = Number(displayed.simulated_inventory.low || 0);
    healthy = Number(displayed.simulated_inventory.healthy || 0);
    totalOnHand = Number(displayed.simulated_inventory.total_on_hand || 0);
  } else {
    items.forEach((item) => {
      if (item.status === "shortage") shortage += 1;
      else if (item.status === "low") low += 1;
      else healthy += 1;
      totalOnHand += Number(item.on_hand || 0);
    });
  }

  const pos = state.canvas.positions.inventory_pool || { x: 750, y: 262, w: CANVAS_INV_W, h: CANVAS_INV_H };
  const isActive = state.highlightedInventory || state.selectedInspector?.kind === "inventory";
  const hub = el(
    "div",
    `inventory-hub-node ${isActive ? "active selected" : ""} ${displayed.isSimulatedView ? "simulated-updated" : ""}`.trim()
  );
  hub.setAttribute("role", "button");
  hub.setAttribute("tabindex", "0");
  hub.dataset.poolKind = "inventory";
  hub.dataset.nodeKey = "inventory_pool";
  if (hub.style) {
    hub.style.left = `${pos.x}px`;
    hub.style.top = `${pos.y}px`;
  }

  const openInv = () => {
    if (Date.now() < (state.canvas.suppressClickUntil || 0)) return;
    state.highlightedRole = null;
    state.highlightedInventory = true;
    openInventoryDrawer();
    renderOperationsMap();
  };
  hub.addEventListener("click", openInv);
  hub.addEventListener("keydown", (event) => {
    if (event.key === "Enter" || event.key === " ") {
      event.preventDefault();
      openInv();
    }
  });

  const head = el("div", "pool-card-head");
  head.appendChild(el("span", null, "Shared Inventory Pool"));
  head.appendChild(
    el("span", "mono", `${items.length} SKUs · ${formatNumber(totalOnHand)} units`)
  );
  hub.appendChild(head);

  const counts = el("div", "inventory-counts-row");
  counts.appendChild(el("span", "inv-pill shortage", `${shortage} shortage`));
  counts.appendChild(el("span", "inv-pill low", `${low} low`));
  counts.appendChild(el("span", "inv-pill healthy", `${healthy} healthy`));
  hub.appendChild(counts);

  const sub = displayed.isSimulatedView
    ? `Simulated Day ${displayed.simDay} stock posture · click to restock`
    : "Receive Goods (P2P) → Stock → Allocate & Ship (O2C)";
  hub.appendChild(el("div", "pool-card-meta", sub));
  nodesLayer.appendChild(hub);
}

function makeSvgElement(tag) {
  if (typeof document.createElementNS === "function") {
    return document.createElementNS("http://www.w3.org/2000/svg", tag);
  }
  return el(tag);
}

function addArrowMarkers(svg) {
  const defs = makeSvgElement("defs");
  const specs = [
    ["arrow-flow", "#00338d"],
    ["arrow-idle", "#94a3b8"],
    ["arrow-blocked", "#b83f4c"],
    ["arrow-replenish", "#15803d"],
    ["arrow-consume", "#d97706"],
  ];
  specs.forEach(([id, color]) => {
    const marker = makeSvgElement("marker");
    marker.setAttribute("id", id);
    marker.setAttribute("viewBox", "0 0 10 10");
    marker.setAttribute("refX", "8.5");
    marker.setAttribute("refY", "5");
    marker.setAttribute("markerWidth", "7");
    marker.setAttribute("markerHeight", "7");
    marker.setAttribute("orient", "auto-start-reverse");
    const poly = makeSvgElement("path");
    poly.setAttribute("d", "M 0 1.5 L 9 5 L 0 8.5 z");
    poly.setAttribute("fill", color);
    marker.appendChild(poly);
    defs.appendChild(marker);
  });
  svg.appendChild(defs);
}

function chooseEdgePorts(a, b) {
  const axCenter = a.x + a.w / 2;
  const ayCenter = a.y + a.h / 2;
  const bxCenter = b.x + b.w / 2;
  const byCenter = b.y + b.h / 2;
  const dx = bxCenter - axCenter;
  const dy = byCenter - ayCenter;

  if (Math.abs(dy) > Math.abs(dx) * 0.95 && Math.abs(dy) > 85) {
    if (dy > 0) {
      return {
        x1: axCenter,
        y1: a.y + a.h,
        x2: bxCenter,
        y2: b.y,
        vertical: true,
      };
    }
    return {
      x1: axCenter,
      y1: a.y,
      x2: bxCenter,
      y2: b.y + b.h,
      vertical: true,
    };
  }
  if (dx >= -20) {
    return {
      x1: a.x + a.w,
      y1: ayCenter,
      x2: b.x,
      y2: byCenter,
      vertical: false,
    };
  }
  return {
    x1: a.x,
    y1: ayCenter,
    x2: b.x + b.w,
    y2: byCenter,
    vertical: false,
  };
}

function renderCanvasEdges(displayed) {
  const svg = document.getElementById("ops-flow-svg");
  const labelsLayer = document.getElementById("ops-canvas-edge-labels");
  if (!svg) return;
  svg.innerHTML = "";
  if (labelsLayer) labelsLayer.innerHTML = "";
  addArrowMarkers(svg);

  const positions = state.canvas.positions;
  const queueByKey = new Map();
  (displayed.lanes || []).forEach((lane) => {
    (lane.queues || []).forEach((q) => {
      queueByKey.set(`${lane.process_id}.${q.node_id}`, { lane, q });
    });
  });

  const drawEdge = (fromKey, toKey, cls, markerId, pillText, pillTone, labelBias = 0) => {
    const a = positions[fromKey];
    const b = positions[toKey];
    if (!a || !b) return;
    const pts = chooseEdgePorts(a, b);
    let dStr;
    if (pts.vertical) {
      const midY = (pts.y1 + pts.y2) / 2;
      dStr = `M ${pts.x1} ${pts.y1} C ${pts.x1} ${midY}, ${pts.x2} ${midY}, ${pts.x2} ${pts.y2}`;
    } else {
      const span = Math.max(36, Math.abs(pts.x2 - pts.x1) * 0.45);
      const dir = pts.x2 >= pts.x1 ? 1 : -1;
      dStr = `M ${pts.x1} ${pts.y1} C ${pts.x1 + span * dir} ${pts.y1}, ${pts.x2 - span * dir} ${pts.y2}, ${pts.x2} ${pts.y2}`;
    }

    const path = makeSvgElement("path");
    path.setAttribute("d", dStr);
    path.setAttribute("class", `edge-path ${cls}`);
    path.setAttribute("marker-end", `url(#${markerId})`);
    svg.appendChild(path);

    if (labelsLayer && pillText) {
      const pill = el("div", `edge-pill mono ${pillTone}`, pillText);
      const midX = (pts.x1 + pts.x2) / 2;
      const midY = (pts.y1 + pts.y2) / 2 + labelBias;
      if (pill.style) {
        pill.style.left = `${midX}px`;
        pill.style.top = `${midY}px`;
      }
      labelsLayer.appendChild(pill);
    }
  };

  // 1. Process step transitions (from YAML next[].target)
  (displayed.lanes || []).forEach((lane) => {
    (lane.queues || []).forEach((q) => {
      const fromKey = `${lane.process_id}.${q.node_id}`;
      (q.next || []).forEach((edge, idx) => {
        const toKey = `${lane.process_id}.${edge.target}`;
        const targetEntry = queueByKey.get(toKey);
        if (!targetEntry) return;
        const targetQ = targetEntry.q;

        const targetBlocked = Number(targetQ.blocked_count || 0) > 0;
        let cls = "edge-idle";
        let marker = "arrow-idle";
        let tone = "idle";
        let label = "0";

        if (targetBlocked) {
          cls = "edge-blocked";
          marker = "arrow-blocked";
          tone = "blocked";
          label = `⛔ ${targetQ.blocked_count} blocked`;
        } else if (displayed.isSimulatedView) {
          const doneToday = Number(q.completed_today || 0);
          const doneCum = Number(q.completed_cumulative || 0);
          if (doneToday > 0 || doneCum > 0) {
            cls = "edge-flow edge-animated";
            marker = "arrow-flow";
            tone = "flow";
            label = doneToday > 0 ? `+${doneToday}/d · ${doneCum}` : `${doneCum} done`;
          }
        } else {
          const passed = Number(q.passed_count || 0);
          if (passed > 0) {
            cls = "edge-flow edge-animated";
            marker = "arrow-flow";
            tone = "flow";
            label = `${passed} passed`;
          }
        }

        drawEdge(fromKey, toKey, cls, marker, label, tone, idx * 18);
      });
    });
  });

  // 2. Semantic inventory flow edges (P2P replenish -> Inventory -> O2C reserve & ship)
  const receiveGoods = queueByKey.get("procure_to_pay.receive_goods")?.q;
  const replenishRate =
    displayed.isSimulatedView && Number(receiveGoods?.completed_today || 0) > 0
      ? `↑ Replenish (+${receiveGoods.completed_today}/d)`
      : "↑ Replenish Stock";
  drawEdge(
    "procure_to_pay.receive_goods",
    "inventory_pool",
    "edge-replenish edge-animated",
    "arrow-replenish",
    replenishRate,
    "replenish",
    0
  );

  const allocQ = queueByKey.get("order_to_cash.allocate_inventory")?.q;
  const allocBlocked = Number(allocQ?.blocked_count || 0) > 0;
  drawEdge(
    "inventory_pool",
    "order_to_cash.allocate_inventory",
    allocBlocked ? "edge-consume edge-blocked" : "edge-consume",
    allocBlocked ? "arrow-blocked" : "arrow-consume",
    allocBlocked ? `⛔ Shortage (${allocQ.blocked_count})` : "🔒 Reserve / Gate",
    allocBlocked ? "blocked" : "consume",
    -10
  );

  drawEdge(
    "inventory_pool",
    "order_to_cash.ship_goods",
    "edge-consume edge-animated",
    "arrow-consume",
    "↓ Deduct Stock",
    "consume",
    10
  );
}

function initCanvasInteractions() {
  const canvas = document.getElementById("ops-flow-canvas");
  if (!canvas || typeof window?.addEventListener !== "function") return;

  let mode = null; // "pan" | "drag"
  let dragKey = null;
  let dragEl = null;
  let startX = 0;
  let startY = 0;
  let origX = 0;
  let origY = 0;
  let movedDist = 0;

  canvas.addEventListener("pointerdown", (e) => {
    if (e.button !== undefined && e.button !== 0) return;
    if (e.target.closest?.(".ops-canvas-controls, .ops-canvas-legend, button, input, select, a")) {
      return;
    }
    const nodeEl = e.target.closest?.("[data-node-key]");
    if (nodeEl) {
      mode = "drag";
      dragKey = nodeEl.dataset.nodeKey;
      dragEl = nodeEl;
      const pos = state.canvas.positions[dragKey] || { x: 0, y: 0, w: CANVAS_NODE_W, h: CANVAS_NODE_H };
      origX = pos.x;
      origY = pos.y;
      startX = e.clientX;
      startY = e.clientY;
      movedDist = 0;
      nodeEl.classList?.add("dragging");
      return;
    }
    mode = "pan";
    origX = state.canvas.panX;
    origY = state.canvas.panY;
    startX = e.clientX;
    startY = e.clientY;
    canvas.classList?.add("panning");
  });

  window.addEventListener("pointermove", (e) => {
    if (!mode) return;
    const dx = e.clientX - startX;
    const dy = e.clientY - startY;
    movedDist = Math.max(movedDist, Math.hypot(dx, dy));
    if (mode === "pan") {
      state.canvas.panX = origX + dx;
      state.canvas.panY = origY + dy;
      applyCanvasTransform();
    } else if (mode === "drag" && dragKey) {
      const nextX = Math.round(origX + dx / state.canvas.zoom);
      const nextY = Math.round(origY + dy / state.canvas.zoom);
      const prev = state.canvas.positions[dragKey] || { w: CANVAS_NODE_W, h: CANVAS_NODE_H };
      state.canvas.positions[dragKey] = { ...prev, x: nextX, y: nextY };
      if (dragEl?.style) {
        dragEl.style.left = `${nextX}px`;
        dragEl.style.top = `${nextY}px`;
      }
      if (state.__lastDisplayedModel) {
        renderCanvasEdges(state.__lastDisplayedModel);
      }
    }
  });

  window.addEventListener("pointerup", () => {
    if (mode === "drag" && movedDist > 5) {
      state.canvas.suppressClickUntil = Date.now() + 140;
    }
    dragEl?.classList?.remove("dragging");
    canvas.classList?.remove("panning");
    mode = null;
    dragKey = null;
    dragEl = null;
  });

  canvas.addEventListener(
    "wheel",
    (e) => {
      e.preventDefault();
      const rect = canvas.getBoundingClientRect?.();
      const anchorX = rect ? e.clientX - rect.left : null;
      const anchorY = rect ? e.clientY - rect.top : null;
      const factor = e.deltaY < 0 ? 1.09 : 0.92;
      setCanvasZoom(state.canvas.zoom * factor, anchorX, anchorY);
    },
    { passive: false }
  );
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
  state.highlightedRole = null;
  state.highlightedInventory = false;
  const drawer = document.getElementById("ops-inspector-drawer");
  const workspaceBody = document.querySelector(".ops-workspace-body");
  if (drawer) drawer.hidden = true;
  if (workspaceBody?.classList) workspaceBody.classList.remove("drawer-open");
  renderOperationsMap();
}

function openNodeDrawer(processId, nodeId) {
  const displayed = buildDisplayedModel() || state.operationModel;
  const found = findLaneAndQueue(processId, nodeId, displayed);
  if (!found) return;
  const { lane, queue } = found;
  state.selectedInspector = { kind: "node", processId, nodeId };
  state.highlightedRole = queue.resource_type || null;
  state.highlightedInventory = Boolean(queue.touches_inventory);

  const staffText = queue.resource_type
    ? displayed.isSimulatedView
      ? `${humanize(queue.resource_type)} (${queue.busy_units ?? 0}/${queue.capacity_units} busy)`
      : `${humanize(queue.resource_type)} (${queue.staged_capacity_units ?? queue.capacity_units} staff)`
    : "Automated / Wait";

  const body = setDrawerShell(
    `${lane.label} · ${queue.node_id}`,
    queue.label,
    `${WORKLOAD_LABELS[queue.workload_status] || queue.workload_status} · ${staffText}`
  );
  if (!body) return;

  const stats = el("div", "drawer-stat-grid");
  const drainStr =
    queue.estimated_drain_hours != null
      ? `${formatNumber(queue.estimated_drain_hours, 2)}h`
      : queue.duration_label;
  const statItems = displayed.isSimulatedView
    ? [
        ["Simulated queue", `${formatNumber(queue.queue_depth)} (Day ${displayed.simDay})`],
        ["Blocked", formatNumber(queue.blocked_count || 0)],
        ["Completed (today / total)", `${formatNumber(queue.completed_today || 0)} / ${formatNumber(queue.completed_cumulative || 0)}`],
        ["Estimated drain", drainStr],
      ]
    : [
        ["Queued orders", formatNumber(queue.queue_depth)],
        ["Blocked", formatNumber(queue.blocked_count || 0)],
        ["Passed / Completed", `${formatNumber(queue.passed_count)} / ${formatNumber(queue.completed_count)}`],
        ["Estimated drain", drainStr],
      ];
  statItems.forEach(([label, value]) => {
    const box = el("div", "drawer-stat");
    box.appendChild(el("small", null, label));
    box.appendChild(el("strong", "mono", value));
    stats.appendChild(box);
  });
  body.appendChild(stats);

  if (state.opsMode === "whatif") {
    if (queue.resource_type) {
      body.appendChild(buildNodeStaffingForm(queue, displayed));
    }
    if (queue.node_id === "receive_order") {
      body.appendChild(buildOrderArrivalForm());
    } else if (queue.node_id === "wait_for_supplier_delivery") {
      body.appendChild(buildSupplierDelayForm());
    }
    if (queue.duration_kind === "fixed") {
      body.appendChild(buildStepDurationForm(lane, queue));
    } else if (queue.duration_kind === "parameter") {
      body.appendChild(buildProcessParameterForm(lane, queue));
    }
  }

  const orders = (state.operationModel?.objects || []).filter(
    (o) => o.process_id === lane.process_id && o.current_node_id === queue.node_id
  );
  const ordersHeading = displayed.isSimulatedView
    ? `Initial snapshot orders at this step (${orders.length})`
    : `Orders at this node (${orders.length})`;
  body.appendChild(el("h4", null, ordersHeading));

  if (orders.length) {
    const list = el("div", "drawer-order-list");
    orders.slice(0, 60).forEach((obj) => {
      const card = el(
        "div",
        `drawer-order-item ${obj.object_number === state.tracedObjectNumber ? "traced" : ""}`.trim()
      );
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

function buildNodeStaffingForm(queue, displayed) {
  const resourceType = queue.resource_type;
  const effCap = getEffectiveRoleCapacity(resourceType, queue.capacity_units);
  const box = el("div", "drawer-inline-form");
  box.appendChild(el("h4", null, `Staffing · ${humanize(resourceType)}`));

  const siblings = [];
  (displayed.lanes || []).forEach((l) => {
    (l.queues || []).forEach((q) => {
      if (q.resource_type === resourceType) siblings.push(q.label);
    });
  });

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
  box.appendChild(row);
  if (siblings.length > 1) {
    box.appendChild(el("small", "muted", `Shared across: ${siblings.join(", ")}`));
  }
  return box;
}

function openInventoryDrawer() {
  const displayed = buildDisplayedModel() || state.operationModel;
  if (!displayed) return;
  state.selectedInspector = { kind: "inventory" };
  const items = [...(displayed.inventory_pool || [])].sort(
    (a, b) => Number(a.net_after_queue) - Number(b.net_after_queue)
  );
  const simInv = displayed.simulated_inventory;
  const shortageCount = simInv ? simInv.shortage : items.filter((i) => i.status === "shortage").length;
  const lowCount = simInv ? simInv.low : items.filter((i) => i.status === "low").length;

  const body = setDrawerShell(
    "SHARED INVENTORY POOL",
    "Stock Positions & Replenishment",
    `${items.length} SKUs · ${shortageCount} shortage · ${lowCount} low`
  );
  if (!body) return;

  if (simInv) {
    body.appendChild(
      el(
        "div",
        "drawer-blocking-reason",
        `Simulated Day ${displayed.simDay}: ${simInv.shortage} shortage · ${simInv.low} low · ${simInv.healthy} healthy · Total on hand ${formatNumber(simInv.total_on_hand)} units`
      )
    );
  }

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
    renderOperationsMap();
  });
  row.appendChild(hoursInput);
  row.appendChild(el("span", "muted", `h per order (now ${queue.duration_label || "—"}) from day`));
  row.appendChild(dayInput);
  row.appendChild(btn);
  box.appendChild(row);
  return box;
}

/**
 * What-if: override a YAML process parameter (e.g. customer_payment_delay_hours or supplier_payment_terms_hours).
 */
function buildProcessParameterForm(lane, queue) {
  const paramName = getParameterNameForQueue(lane.process_id, queue);
  if (!paramName) return buildStepDurationForm(lane, queue);
  const leverParam = (state.simulationLevers?.process_parameters || []).find(
    (p) => p.process_id === lane.process_id && p.parameter === paramName
  );
  const currentVal = Number(queue.staged_duration_hours ?? leverParam?.current_value ?? 168);

  const box = el("div", "drawer-inline-form");
  box.appendChild(el("h4", null, `Parameter · ${humanize(paramName)}`));
  const row = el("div", "drawer-inline-row");
  const valInput = document.createElement("input");
  valInput.type = "number";
  valInput.step = "1";
  valInput.min = "1";
  valInput.value = String(currentVal);
  valInput.style.width = "82px";
  valInput.setAttribute("aria-label", `${humanize(paramName)} hours`);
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
    const val = Number(valInput.value);
    const day = Math.max(0, Number(dayInput.value) || 0);
    if (!(val > 0)) return;
    state.whatif.changes = state.whatif.changes.filter(
      (c) => !(c.event_type === "process_parameter_changed" && c.process_id === lane.process_id && c.parameter === paramName)
    );
    addWhatIfChange({
      event_type: "process_parameter_changed",
      effective_day: day,
      process_id: lane.process_id,
      parameter: paramName,
      value: val,
      label: `${humanize(paramName)} = ${formatNumber(val, 0)}h${day ? ` · Day ${day}` : ""}`,
    });
    renderOperationsMap();
  });
  row.appendChild(valInput);
  row.appendChild(el("span", "muted", `h (now ${formatNumber(currentVal, 0)}h) from day`));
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
  const [processes, snapshot, tables, schemas, opModel, levers] = await Promise.all([
    api("/api/processes"),
    api("/api/snapshot"),
    api("/api/v1/data/tables"),
    api("/api/v1/data/schemas"),
    api("/api/v1/operation-model"),
    api("/api/v1/simulation/levers").catch(() => null),
  ]);
  state.dataSchemas = schemas;
  state.simulationLevers = levers;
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
  const viewToggle = document.getElementById("whatif-view-toggle");

  if (bar) bar.hidden = !isWhatIf;
  if (!isWhatIf) {
    stopPlayback();
    if (kpiStrip) kpiStrip.hidden = true;
    if (zeroNotice) zeroNotice.hidden = true;
    if (playBar) playBar.hidden = true;
    if (viewToggle) viewToggle.hidden = true;
  } else {
    renderWhatIfChangeChips();
    if (state.whatif.compareResult) {
      if (kpiStrip) kpiStrip.hidden = false;
      if (playBar) playBar.hidden = false;
      if (viewToggle) viewToggle.hidden = false;
    }
  }

  renderOperationsMap();
  if (state.selectedInspector?.kind === "node") {
    openNodeDrawer(state.selectedInspector.processId, state.selectedInspector.nodeId);
  } else if (state.selectedInspector?.kind === "inventory") {
    openInventoryDrawer();
  }
}

function setWhatIfViewSide(side) {
  state.whatif.viewSide = side === "baseline" ? "baseline" : "alternative";
  document.querySelectorAll("[data-sim-view]").forEach((btn) => {
    const active = btn.dataset.simView === state.whatif.viewSide;
    btn.classList.toggle("active", active);
    btn.setAttribute("aria-selected", active ? "true" : "false");
  });
  renderOperationsMap();
  if (state.selectedInspector?.kind === "node") {
    openNodeDrawer(state.selectedInspector.processId, state.selectedInspector.nodeId);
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
  if (state.selectedInspector?.kind === "node") {
    openNodeDrawer(state.selectedInspector.processId, state.selectedInspector.nodeId);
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
  renderOperationsMap();
}

function removeWhatIfChange(id) {
  state.whatif.changes = state.whatif.changes.filter((c) => c.id !== id);
  renderWhatIfChangeChips();
  renderOperationsMap();
  if (state.selectedInspector?.kind === "node") {
    openNodeDrawer(state.selectedInspector.processId, state.selectedInspector.nodeId);
  }
}

function resetWhatIf() {
  stopPlayback();
  state.whatif.changes = [];
  state.whatif.viewSide = "alternative";
  state.whatif.baselineSessionId = null;
  state.whatif.altSessionId = null;
  state.whatif.compareResult = null;
  state.whatif.auditLoadedRunId = null;
  state.playback.day = 0;
  state.playback.maxDay = 0;

  const kpiStrip = document.getElementById("whatif-kpi-strip");
  const zeroNotice = document.getElementById("whatif-zero-impact");
  const playBar = document.getElementById("ops-playback-bar");
  const viewToggle = document.getElementById("whatif-view-toggle");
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
  if (viewToggle) viewToggle.hidden = true;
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
    state.whatif.viewSide = "alternative";
    state.whatif.auditLoadedRunId = null;

    const viewToggle = document.getElementById("whatif-view-toggle");
    if (viewToggle) viewToggle.hidden = false;
    document.querySelectorAll("[data-sim-view]").forEach((btn) => {
      const active = btn.dataset.simView === "alternative";
      btn.classList.toggle("active", active);
      btn.setAttribute("aria-selected", active ? "true" : "false");
    });

    const auditDrawer = document.getElementById("ops-audit-drawer");
    if (auditDrawer) auditDrawer.open = false;

    const badge = document.getElementById("whatif-safety-badge");
    if (badge && compareResult.alternative?.actual_state_unchanged) {
      badge.textContent = "Simulated What-if · Actual State unchanged";
    }

    renderWhatIfKpis(compareResult, horizonDays);
    setupPlayback(compareResult, horizonDays);
    if (state.selectedInspector?.kind === "node") {
      openNodeDrawer(state.selectedInspector.processId, state.selectedInspector.nodeId);
    } else if (state.selectedInspector?.kind === "inventory") {
      openInventoryDrawer();
    }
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
  if (state.selectedInspector?.kind === "node") {
    openNodeDrawer(state.selectedInspector.processId, state.selectedInspector.nodeId);
  } else if (state.selectedInspector?.kind === "inventory") {
    openInventoryDrawer();
  }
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

// ---- Data & BI: key metrics and trend charts --------------------------------

// Chart series colours (KPMG brand family; validated for colour-blind separation).
const BI_COLORS = {
  revenue: "#1e49e2",
  gross_profit: "#00b8f5",
  fulfilled: "#1e49e2",
  in_progress: "#00b8f5",
  backlog: "#7213ea",
};

const BI_CHART_HEIGHT = 250;
const BI_PAD = { left: 56, right: 18, top: 14, bottom: 30 };

function formatCompactSgd(value) {
  const compact = new Intl.NumberFormat("en-SG", { notation: "compact", maximumFractionDigits: 1 });
  return `$${compact.format(Number(value))}`;
}

function parseIsoDay(iso) {
  const [y, m, d] = String(iso).slice(0, 10).split("-").map(Number);
  return new Date(Date.UTC(y, (m || 1) - 1, d || 1));
}

function formatPeriodLabel(iso, granularity) {
  const options =
    granularity === "month"
      ? { month: "short", year: "numeric", timeZone: "UTC" }
      : { day: "numeric", month: "short", timeZone: "UTC" };
  const label = new Intl.DateTimeFormat("en-SG", options).format(parseIsoDay(iso));
  return granularity === "week" ? `Wk of ${label}` : label;
}

/** Top of a 4-gridline axis whose steps are round numbers (whole numbers for counts). */
function niceCeiling(value, integer = false) {
  if (!(value > 0)) return 4;
  const raw = value / 4;
  const exponent = 10 ** Math.floor(Math.log10(raw));
  const fraction = raw / exponent;
  let step = (fraction <= 1 ? 1 : fraction <= 2 ? 2 : fraction <= 2.5 ? 2.5 : fraction <= 5 ? 5 : 10) * exponent;
  if (integer) step = Math.max(1, Math.ceil(step));
  return step * 4;
}

function svgNode(tag, attrs = {}, text) {
  const node = makeSvgElement(tag);
  Object.entries(attrs).forEach(([key, value]) => node.setAttribute?.(key, String(value)));
  if (text !== undefined) node.textContent = text;
  return node;
}

function renderBiLegend(containerId, series) {
  const legend = document.getElementById(containerId);
  if (!legend) return;
  legend.innerHTML = "";
  series.forEach((s) => {
    const item = el("span", "bi-legend-item");
    const swatch = el("i", `bi-legend-swatch ${s.kind || ""}`.trim());
    if (swatch.style) swatch.style.background = s.color;
    item.appendChild(swatch);
    item.appendChild(el("span", null, s.name));
    legend.appendChild(item);
  });
}

/** Shared frame: SVG sized to the container, y grid + labels, x labels, and a tooltip node. */
function biChartFrame(container, labels, yMax, yFormat) {
  container.innerHTML = "";
  const width = Math.max(320, Number(container.clientWidth) || 640);
  const height = BI_CHART_HEIGHT;
  const plotW = width - BI_PAD.left - BI_PAD.right;
  const plotH = height - BI_PAD.top - BI_PAD.bottom;
  const svg = svgNode("svg", { width, height, viewBox: `0 0 ${width} ${height}`, class: "bi-svg" });
  const y = (value) => BI_PAD.top + plotH - (Number(value) / yMax) * plotH;

  for (let i = 0; i <= 4; i++) {
    const value = (yMax / 4) * i;
    const yy = y(value);
    svg.appendChild(svgNode("line", { x1: BI_PAD.left, x2: width - BI_PAD.right, y1: yy, y2: yy, class: i === 0 ? "bi-axis" : "bi-gridline" }));
    svg.appendChild(svgNode("text", { x: BI_PAD.left - 8, y: yy + 4, "text-anchor": "end", class: "bi-tick" }, yFormat(value)));
  }

  const tooltip = el("div", "bi-tooltip");
  tooltip.hidden = true;
  container.appendChild(svg);
  container.appendChild(tooltip);
  return { svg, tooltip, width, height, plotW, plotH, y };
}

function drawXLabels(frame, labels, xOf) {
  const every = Math.max(1, Math.ceil(labels.length / Math.max(1, Math.floor(frame.plotW / 74))));
  labels.forEach((label, i) => {
    if (i % every !== 0 && i !== labels.length - 1) return;
    if (i !== labels.length - 1 && labels.length - 1 - i < every && i % every === 0 && i !== 0) return;
    frame.svg.appendChild(
      svgNode("text", { x: xOf(i), y: frame.height - 8, "text-anchor": "middle", class: "bi-tick" }, label)
    );
  });
}

function showBiTooltip(frame, x, title, rows) {
  const tip = frame.tooltip;
  tip.innerHTML = "";
  tip.appendChild(el("b", null, title));
  rows.forEach(([color, name, value]) => {
    const row = el("div", "bi-tooltip-row");
    const swatch = el("i", "bi-legend-swatch");
    if (swatch.style && color) swatch.style.background = color;
    if (color) row.appendChild(swatch);
    row.appendChild(el("span", null, name));
    row.appendChild(el("strong", null, value));
    tip.appendChild(row);
  });
  tip.hidden = false;
  if (tip.style) {
    const left = Math.min(Math.max(x + 12, 0), frame.width - 190);
    tip.style.left = `${x > frame.width - 200 ? x - 200 : left}px`;
    tip.style.top = `${BI_PAD.top}px`;
  }
}

/** Multi-series line chart on one SGD axis, with a crosshair tooltip. */
function renderBiLineChart(containerId, labels, series, valueFormat) {
  const container = document.getElementById(containerId);
  if (!container) return;
  const all = series.flatMap((s) => s.values.map(Number));
  if (!labels.length || all.every((v) => v === 0)) {
    container.innerHTML = "";
    container.appendChild(el("p", "bi-empty", "No orders in this period."));
    return;
  }
  const yMax = niceCeiling(Math.max(...all));
  const frame = biChartFrame(container, labels, yMax, formatCompactSgd);
  const n = labels.length;
  const xOf = (i) => BI_PAD.left + (n === 1 ? frame.plotW / 2 : (i / (n - 1)) * frame.plotW);
  drawXLabels(frame, labels, xOf);

  series.forEach((s) => {
    const d = s.values.map((v, i) => `${i ? "L" : "M"} ${xOf(i).toFixed(1)} ${frame.y(v).toFixed(1)}`).join(" ");
    frame.svg.appendChild(svgNode("path", { d, class: "bi-line", stroke: s.color }));
  });

  const cursor = svgNode("line", { y1: BI_PAD.top, y2: BI_PAD.top + frame.plotH, class: "bi-crosshair", visibility: "hidden" });
  frame.svg.appendChild(cursor);
  const dots = series.map((s) => {
    const dot = svgNode("circle", { r: 4.5, class: "bi-dot", fill: s.color, visibility: "hidden" });
    frame.svg.appendChild(dot);
    return dot;
  });
  const hit = svgNode("rect", { x: BI_PAD.left, y: BI_PAD.top, width: frame.plotW, height: frame.plotH, class: "bi-hit" });
  frame.svg.appendChild(hit);
  hit.addEventListener?.("pointermove", (event) => {
    const rect = frame.svg.getBoundingClientRect?.();
    const px = rect ? event.clientX - rect.left : 0;
    const i = n === 1 ? 0 : Math.max(0, Math.min(n - 1, Math.round(((px - BI_PAD.left) / frame.plotW) * (n - 1))));
    const x = xOf(i);
    cursor.setAttribute("x1", x);
    cursor.setAttribute("x2", x);
    cursor.setAttribute("visibility", "visible");
    series.forEach((s, k) => {
      dots[k].setAttribute("cx", x);
      dots[k].setAttribute("cy", frame.y(s.values[i]));
      dots[k].setAttribute("visibility", "visible");
    });
    showBiTooltip(frame, x, labels[i], series.map((s) => [s.color, s.name, valueFormat(s.values[i])]));
  });
  hit.addEventListener?.("pointerleave", () => {
    cursor.setAttribute("visibility", "hidden");
    dots.forEach((dot) => dot.setAttribute("visibility", "hidden"));
    frame.tooltip.hidden = true;
  });
}

/** Stacked columns (one column per period) with a 2px surface gap between segments. */
function renderBiStackedColumns(containerId, labels, series) {
  const container = document.getElementById(containerId);
  if (!container) return;
  const totals = labels.map((_, i) => series.reduce((sum, s) => sum + Number(s.values[i] || 0), 0));
  if (!labels.length || totals.every((t) => t === 0)) {
    container.innerHTML = "";
    container.appendChild(el("p", "bi-empty", "No orders in this period."));
    return;
  }
  const yMax = niceCeiling(Math.max(...totals), true);
  const frame = biChartFrame(container, labels, yMax, (v) => formatNumber(v));
  const band = frame.plotW / labels.length;
  const barW = Math.max(4, Math.min(30, band * 0.64));
  const xOf = (i) => BI_PAD.left + band * i + band / 2;
  drawXLabels(frame, labels, xOf);

  labels.forEach((label, i) => {
    let base = 0;
    series.forEach((s) => {
      const value = Number(s.values[i] || 0);
      if (!value) return;
      const yTop = frame.y(base + value);
      const h = frame.y(base) - yTop;
      frame.svg.appendChild(
        svgNode("rect", {
          x: xOf(i) - barW / 2,
          y: yTop,
          width: barW,
          height: Math.max(1, h - (base > 0 ? 2 : 0)),
          rx: 2,
          fill: s.color,
          class: "bi-bar",
        })
      );
      base += value;
    });
    const hit = svgNode("rect", { x: xOf(i) - band / 2, y: BI_PAD.top, width: band, height: frame.plotH, class: "bi-hit" });
    hit.addEventListener?.("pointerenter", () => {
      showBiTooltip(frame, xOf(i), label, [
        ...series.map((s) => [s.color, s.name, formatNumber(s.values[i] || 0)]),
        [null, "Total", formatNumber(totals[i])],
      ]);
    });
    hit.addEventListener?.("pointerleave", () => {
      frame.tooltip.hidden = true;
    });
    frame.svg.appendChild(hit);
  });
}

function renderTopSkuBars(containerId, rows) {
  const container = document.getElementById(containerId);
  if (!container) return;
  container.innerHTML = "";
  if (!rows.length) {
    container.appendChild(el("p", "bi-empty", "No sales in this period."));
    return;
  }
  const maximum = Math.max(...rows.map((r) => Number(r.revenue)), 1);
  rows.forEach((row) => {
    const item = el("div", "bi-sku-row");
    item.title = `${row.sku} · ${row.name}\nSales ${formatSgd(row.revenue)} · gross profit ${formatSgd(row.gross_profit)} · ${formatNumber(row.units)} units`;
    const copy = el("div", "bi-sku-copy");
    const name = el("span", "bi-sku-name");
    name.appendChild(el("b", "mono", row.sku));
    name.appendChild(el("small", null, row.name));
    copy.appendChild(name);
    const margin = row.gross_margin === null || row.gross_margin === undefined ? "—" : formatPercent(row.gross_margin);
    copy.appendChild(el("span", "bi-sku-value mono", `${formatSgd(row.revenue)} · ${margin}`));
    item.appendChild(copy);
    const track = el("div", "bi-sku-track");
    const fill = el("div", "bi-sku-fill");
    if (fill.style) fill.style.width = `${Math.max(3, (Number(row.revenue) / maximum) * 100)}%`;
    track.appendChild(fill);
    item.appendChild(track);
    container.appendChild(item);
  });
}

function renderBiKpis(payload) {
  const container = document.getElementById("overview-kpis");
  if (!container) return;
  container.classList?.remove("loading-block");
  container.innerHTML = "";
  const k = payload.performance?.kpis || {};
  const defs = payload.performance?.definitions || {};
  const period = payload.performance?.period || {};
  const sales = payload.sales || {};
  const acct = payload.accounting || {};
  const tiles = [
    {
      label: "Sales",
      value: formatSgd(k.revenue || 0),
      sub: `${formatNumber(sales.order_count || 0)} orders · ${formatNumber(period.days || 0)} days`,
      hint: defs.revenue,
    },
    {
      label: "Gross margin",
      value: k.gross_margin === null || k.gross_margin === undefined ? "—" : formatPercent(k.gross_margin),
      sub: `Gross profit ${formatSgd(k.gross_profit || 0)}`,
      hint: defs.gross_margin,
    },
    {
      label: "Inventory turnover",
      value: k.inventory_turnover === null || k.inventory_turnover === undefined ? "—" : `${formatNumber(k.inventory_turnover, 2)}× / yr`,
      sub:
        k.days_inventory_on_hand === null || k.days_inventory_on_hand === undefined
          ? `Stock ${formatSgd(k.inventory_value || 0)}`
          : `≈ ${formatNumber(k.days_inventory_on_hand)} days on hand · stock ${formatCompactSgd(k.inventory_value || 0)}`,
      hint: `${defs.inventory_turnover || ""} ${defs.days_inventory_on_hand || ""}`.trim(),
    },
    {
      label: "Fulfilment rate",
      value: formatPercent(sales.fulfilment_rate || 0),
      sub: `${formatNumber(sales.fulfilled_order_count || 0)} of ${formatNumber(sales.order_count || 0)} shipped or paid`,
      hint: "Share of sales orders that are shipped or paid.",
    },
    {
      label: "Open backlog",
      value: formatNumber(sales.backlog_count || 0),
      sub: `${formatSgd(sales.backlog_value || 0)} · ${formatNumber(sales.overdue_orders || 0)} overdue`,
      hint: "Sales orders waiting in backlog, and open orders past their due date.",
      tone: Number(sales.overdue_orders || 0) > 0 ? "attention" : "",
    },
    {
      label: "Cash",
      value: formatSgd(acct.cash || 0),
      sub: `Working capital ${formatSgd(acct.working_capital || 0)}`,
      hint: "Opening balance of the imported dataset. Working capital = cash + receivables + inventory − payables.",
    },
  ];
  tiles.forEach((tile) => {
    const card = el("div", `bi-kpi ${tile.tone || ""}`.trim());
    if (tile.hint) card.title = tile.hint;
    card.appendChild(el("span", "bi-kpi-label", tile.label));
    card.appendChild(el("strong", "bi-kpi-value", tile.value));
    card.appendChild(el("small", "bi-kpi-sub", tile.sub));
    container.appendChild(card);
  });
}

function renderBiCharts() {
  const perf = state.overviewPayload?.performance;
  if (!perf) return;
  const granularity = perf.period?.granularity || "day";
  const labels = (perf.trend || []).map((row) => formatPeriodLabel(row.period_start, granularity));
  const per = { day: "per day", week: "per week", month: "per month" }[granularity];

  const salesSeries = [
    { name: "Sales", color: BI_COLORS.revenue, values: perf.trend.map((r) => Number(r.revenue)) },
    { name: "Gross profit", color: BI_COLORS.gross_profit, values: perf.trend.map((r) => Number(r.gross_profit)) },
  ];
  const sales = document.getElementById("trend-sales-unit");
  if (sales) sales.textContent = `SGD ${per}`;
  renderBiLegend("trend-sales-legend", salesSeries.map((s) => ({ ...s, kind: "line" })));
  renderBiLineChart("trend-sales", labels, salesSeries, (v) => formatSgd(v));

  const orderSeries = [
    { name: "Shipped or paid", color: BI_COLORS.fulfilled, values: perf.trend.map((r) => r.fulfilled) },
    { name: "In progress", color: BI_COLORS.in_progress, values: perf.trend.map((r) => r.in_progress) },
    { name: "Backlog", color: BI_COLORS.backlog, values: perf.trend.map((r) => r.backlog) },
  ];
  const orders = document.getElementById("trend-orders-unit");
  if (orders) orders.textContent = `Orders ${per}`;
  renderBiLegend("trend-orders-legend", orderSeries);
  renderBiStackedColumns("trend-orders", labels, orderSeries);

  renderTopSkuBars("top-skus", perf.top_skus || []);
}

/**
 * Render the Data & BI key metrics and trend charts from GET /api/overview.
 */
function renderOverview(payload) {
  state.overviewPayload = payload;
  renderBiKpis(payload);
  const period = payload.performance?.period;
  const badge = document.getElementById("bi-period-badge");
  if (badge && period) {
    const fmt = new Intl.DateTimeFormat("en-SG", { day: "numeric", month: "short", year: "numeric", timeZone: "UTC" });
    badge.textContent = `${fmt.format(parseIsoDay(period.start))} – ${fmt.format(parseIsoDay(period.end))} · ${period.days} days`;
  }
  renderBiCharts();
}

let biResizeTimer = null;
function scheduleBiChartRedraw() {
  if (biResizeTimer !== null) window.clearTimeout?.(biResizeTimer);
  biResizeTimer = window.setTimeout?.(() => {
    biResizeTimer = null;
    renderBiCharts();
  }, 120);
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

const SIDEBAR_AI_LABELS = {
  connected: ["AI · connected", "Model reachable"],
  degraded_fallback: ["AI · fallback model", "Primary model unavailable"],
  unverified: ["AI · not yet tested", "Click to test the connection"],
  error: ["AI · disconnected", "Click to retry"],
  disabled: ["AI · not configured", "Set OPENAI_API_KEY in .env"],
  checking: ["AI · checking…", "Model connection"],
};

/** Sidebar connection light: green connected, amber fallback/untested, red error/off. */
function renderSidebarAiStatus(status, runtime = null) {
  const box = document.getElementById("sidebar-ai-status");
  if (!box) return;
  const known = SIDEBAR_AI_LABELS[status] ? status : "error";
  const [label, detail] = SIDEBAR_AI_LABELS[known];
  if (box.dataset) box.dataset.health = known;
  const labelEl = document.getElementById("sidebar-ai-label");
  const detailEl = document.getElementById("sidebar-ai-detail");
  if (labelEl) labelEl.textContent = label;
  if (detailEl) {
    const model = runtime?.model;
    detailEl.textContent = known === "connected" && model ? model : detail;
  }
  const error = runtime?.health?.error;
  box.title = error ? `${label} — ${error}` : `${label}. Click to test the connection.`;
  box.setAttribute?.("aria-label", label);
}

async function refreshAssistantStatus(verify = false) {
  const badge = document.getElementById("assistant-badge");
  const pill = document.querySelector(".assistant-status");
  if (verify && badge) badge.textContent = "Testing connection…";
  if (verify) renderSidebarAiStatus("checking");
  try {
    const runtime = await api(`/api/assistant/status${verify ? "?verify=true" : ""}`);
    const health = runtime.health || {};
    const status = health.status || (runtime.enabled ? "unverified" : "disabled");
    if (pill?.dataset) pill.dataset.health = status;
    renderSidebarAiStatus(status, runtime);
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
    renderSidebarAiStatus("error");
    badge.textContent = "unavailable";
    return null;
  }
}

// ---- Page navigation --------------------------------------------------------

const FUNCTION_PAGES = {
  overview: {
    eyebrow: "POWER BI DATA WORKSPACE",
    title: "Data & BI",
    description: "Key metrics and trends from the imported data, with a preview of every table.",
  },
  operations: {
    eyebrow: "OPERATING MODEL",
    title: "Operating Model",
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
  document.title = `${config.title} · Alex`;
  if (updateHash && window.location.hash !== `#${resolvedId}`) {
    window.history.replaceState(null, "", `#${resolvedId}`);
  }
  if (requestedMode) {
    setOperationsMode(requestedMode);
    fitCanvasView();
  } else if (resolvedId === "operations") {
    fitCanvasView();
  } else if (resolvedId === "overview") {
    renderBiCharts();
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

  document.getElementById("sim-view-alt")?.addEventListener("click", () => setWhatIfViewSide("alternative"));
  document.getElementById("sim-view-base")?.addEventListener("click", () => setWhatIfViewSide("baseline"));
  document.getElementById("canvas-zoom-in")?.addEventListener("click", () => setCanvasZoom(state.canvas.zoom + 0.15));
  document.getElementById("canvas-zoom-out")?.addEventListener("click", () => setCanvasZoom(state.canvas.zoom - 0.15));
  document.getElementById("canvas-fit-btn")?.addEventListener("click", fitCanvasView);
  document.getElementById("canvas-reset-layout-btn")?.addEventListener("click", resetCanvasLayout);
  initCanvasInteractions();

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

  window.addEventListener?.("resize", fitCanvasView);
  document.getElementById("assistant-verify-btn")?.addEventListener("click", () =>
    refreshAssistantStatus(true)
  );
  refreshAssistantStatus(false);
  document.getElementById("sidebar-ai-status")?.addEventListener("click", () => refreshAssistantStatus(true));
  window.addEventListener?.("resize", scheduleBiChartRedraw);
  runAction("Loading Actual State and process configuration…", loadReference);
  runAction("Loading BI overview summary…", loadOverview);
}

document.addEventListener("DOMContentLoaded", init);
