# 交接：把 Process Model 和 Scenario Lab 合并成「企业流转图」

> 面向：接手前端的开发者。读完这份文档，应该不需要再去问原作者就能开工。
> 仓库约定和整体架构见 [README.md](../README.md)、[ARCHITECTURE.md](ARCHITECTURE.md)。

## 1. 为什么要改

现在有两个独立的页面：

- **02 Process Model**：信息都对，但展现形式是"一栏一栏的卡片和表格"，看不出企业在流转。
- **03 Scenario Lab**：一套"按钮 + 表单 + 表格"的工作台。用户点"+1 仓库人员"后只能看到一组汇总数字，不知道是**哪个环节**变好了。

产品方向（来自产品负责人）：

1. Process Model 要做成一张好看、直观的**流转图**，一眼看出哪里卡住了、每个节点上有多少单子。
2. 模拟不应该是另一个页面，而是**在这张图上**直接做：在图上调整一个条件，然后在同一张图上看到每个节点的变化。

## 2. 目标设计

### 2.1 一个页面、两种模式

把 `data-page="operations"` 和 `data-page="simulation"` 合成一个页面，暂定叫 **Operations**。页面顶部有一个模式切换：

```
[ 实际状态 Actual ]  [ 模拟 What-if ]                      数据截至 2026-09-12 · 快照 f4a2bb35
```

- **Actual** 模式：只读，展示当前快照。
- **What-if** 模式：同一张图，上面多出可以调整的控件和结果对比。顶部有一条明显的色条或标签，比如"模拟中，不影响真实数据"，让用户不会把模拟数字当成真实数字。

### 2.2 流转图的布局

```
 ORDER TO CASH
 ┌──────┐   ┌──────┐   ┌──────┐   ┌────────────┐   ┌──────┐   ┌──────┐   ┌──────┐   ┌──────┐
 │接单   │──►│信用审核│──►│审批   │──►│分配库存 🔒 │──►│拣货包装│──►│发货   │──►│开票   │──►│收款   │
 │  0   │   │  0   │   │  0   │   │ 100  ⚠43   │   │  0   │   │ 132  │   │  0   │   │  0   │
 └──────┘   └──────┘   └──────┘   └────────────┘   └──────┘   └──────┘   └──────┘   └──────┘
                                        ▲ 被库存卡住              ▲ 占用
               ┌──────────── 共享资源 ──────────────────────────────────────────────┐
               │  仓库 2人 ██████████ 满负荷   财务 2人 ██░░░   销售 3人 █░░░   采购 2人 ███░ │
               │  库存池：40 个 SKU · 3 个缺货 · 5 个偏低                              │
               └──────────────────────────────────────────────────────────────────┘
                                        ▼ 补货
 PROCURE TO PAY
 ┌──────┐   ┌──────┐   ┌──────────┐   ┌──────┐   ┌──────┐   ┌──────┐
 │评估补货│──►│下采购单│──►│等待供应商  │──►│收货入库│──►│供应商发票│──►│付款   │
 │  0   │   │  10  │   │    0     │   │  40  │   │  0   │   │  0   │
 └──────┘   └──────┘   └──────────┘   └──────┘   └──────┘   └──────┘
```

要点：

- **两条泳道**，一条流程一条，节点从左到右按 `step_index` 排列，用 `next[].target` 画箭头。现在每个节点只有一个后继，但请按"可能有多个后继"来写，YAML 以后可能会出现分支。
- **节点**显示步骤名、队列数（`queue_depth`）、阻塞数（`blocked_count`，有才显示）和负责的人员池（`resource_type`）。`has_stock_gate=true` 的节点加一个"库存闸门"图标。
- **节点颜色**直接用后端算好的 `workload_status`，前端不要自己重新判断阈值：

  | `workload_status` | 含义 | 建议颜色（`styles.css` 现有变量） |
  | :--- | :--- | :--- |
  | `idle` | 空闲 | `--muted` |
  | `flowing` | 正常流动 | `--good` |
  | `bottleneck` | 积压 | `--warning` |
  | `blocked` | 被卡住（通常是缺货） | `--bad` |

- **节点大小或粗细**可以按 `queue_depth` 做轻微缩放，让最堵的节点最显眼。`summary.top_bottleneck`（格式是 `process_id.node_id`）对应的节点加强调（比如外发光）。
- **中间的共享资源带**把两条流程连起来，这是"企业在流转"的关键：
  - **人员池**（`resource_pools`）：每个池显示人数（`capacity_units`）和负载条（按 `queued_work_hours` / `estimated_drain_hours` 画），并用细线连到它服务的节点（`assigned_nodes`）。
  - **库存池**（`inventory_pool`）：显示缺货、偏低、正常的数量（按 `status` 为 `shortage` / `low` / `healthy` 统计）。用连线表示分配库存、发货从库存取货（`touches_inventory=true`），收货入库往库存补货。
- **动效**（可选，做完主功能再加）：箭头上有缓慢移动的小点，密度和流量成正比；`blocked` 节点前的点会堆积。用 CSS 动画实现，并遵守 `prefers-reduced-motion`。

### 2.3 交互（Actual 模式）

- **点击节点**：右侧抽屉显示这个节点的订单列表（从 `objects` 里按 `process_id` + `current_node_id` 筛选）、卡住的原因、所属人员池、YAML 定义的操作和会计分录。现有 `renderNodeDetail` 里的内容可以搬过来。
- **点击人员池**：高亮它服务的所有节点，显示人数和负载。
- **点击库存池**：列出缺货和偏低的 SKU，以及关联的采购单（`linked_pos`）。
- **搜索订单号**：在图上定位这张单所在的节点并高亮。现有 `renderOopObjectTracer` 和 `selectTracedObject` 有这个逻辑，可以复用。

### 2.4 What-if 模式

用户在图上直接调整，而不是填表单：

| 在哪里调整 | 控件 | 对应的后端事件 |
| :--- | :--- | :--- |
| 人员池上 | `−` / `+` 人数步进器 | `resource_capacity_changed`（`resource_type`, `capacity_delta`） |
| 「等待供应商」节点或某张采购单上 | 交期 `−N` / `+N` 天 | `supplier_delivery_delayed`（`days_delta`，负数表示提前；可选 `purchase_order_number`） |
| 库存池里某个 SKU 上 | "补货 N 件"（第 N 天到货） | `inventory_replenishment`（后端已有，见 §4.3） |
| 「接单」节点上 | "插入一张订单"（SKU、数量、单价） | `order_arrival`（`sku`, `quantity`, `unit_price`, `priority`） |

- 每次调整在顶部生成一个"改动"标签（例如 `仓库 +1 人 · 第 0 天`），可以删除。
- 一个"模拟 N 天"按钮，默认 14 天，可以选 7 / 14 / 30 天。
- 跑完以后：
  1. **每个节点显示对比**：`132 → 87 ▼45`，变好用绿色，变差用红色。
  2. **顶部指标条**对比基线和模拟：期末积压、履约率、平均等待小时、缺货次数、毛利、期末现金、最低现金。数据在 `/api/compare` 的 `comparison` 字段里，结构是 `{baseline, alternative, difference}`。
  3. **时间轴**：拖动到第 d 天，图上的数字变成那一天的状态（依赖 §3 的后端补充）。
  4. **审计抽屉**（默认折叠）：事件流水和会计分录，也就是现在的 "Trace and audit evidence"。
- 必须处理"没有变化"的结果。我用 `synthetic_sme` 测试时，"仓库 +1 人、14 天"的对比结果全是 0，这时应该明确告诉用户"这个改动在 14 天内没有影响"，并提示可能的原因，比如"瓶颈是缺货，不是人手"，而不是显示一排 0。

### 2.5 从 AI 跳转过来

AI 回答里的证据卡片会跳转到这个页面，下面这些入口必须继续可用（都在 `frontend/app.js`）：

- `navigateToProcessObject(objectNumber, nodeId)`：定位到某张单或某个节点。
- `evidenceTargetRefs` 里的 `"Open Scenario Lab →"`（`kind: "simulation"`）：改成打开同一页面的 What-if 模式。理想情况下把 AI 那次模拟的改动预先填好，AI 工具 `run_what_if_simulation` 的参数就在证据卡片的数据里。

## 3. 前置的后端工作（需要先做，或者和前端并行做）

**现状**：一次模拟（`POST /api/sessions/{id}/run`）只返回整体指标、事件流水和每天的 checkpoint，**没有"每个节点每天有多少单"**。checkpoint 里只有逐条的原始变更记录。在 AdventureWorks 数据上跑 14 天，返回大约 **1.2 MB**，不应该让前端去解析它。

**需要新增**：在 `SimulationRunResult` 里增加一个轻量的节点时间线（在 `src/domain/simulation/` 中由引擎直接统计）：

```json
"node_timeline": [
  {
    "day": 0,
    "nodes": {
      "order_to_cash.allocate_inventory": {"queued": 100, "in_progress": 0, "blocked": 43, "completed_today": 0},
      "order_to_cash.ship_goods":         {"queued": 132, "in_progress": 2, "blocked": 0,  "completed_today": 5}
    },
    "pools": {
      "warehouse_staff": {"capacity": 2, "busy": 2}
    }
  }
]
```

建议同时：

- `run` 和 `compare` 默认**不返回** `event_trace`、`checkpoints`、`accounting_impacts`，加一个参数 `include_trace=true` 时才返回，审计抽屉打开时再单独请求。
- `compare` 的返回里同时带上两边的 `node_timeline`，前端就能直接画"节点 a → b"。
- 第 0 天的节点数字应该和 `/api/v1/operation-model` 的 `queue_depth` 一致，可以写一个测试保证这一点。

后端负责人可以在 `tests/simulation/` 下补测试。架构约束：模拟只拿到 `DataSnapshot`，绝不能写业务表（见 ARCHITECTURE.md 第 2 节）。

## 4. 数据接口

以下字段都来自真实返回结果（`adventureworks_demo` 数据集）。

### 4.1 流转图：`GET /api/v1/operation-model`

```text
summary        total_objects, active_in_queues, blocked_objects, completed_objects,
               total_queued_work_hours, total_queued_value_sgd, top_bottleneck
lanes[]        process_id, label, object_count, active_in_queues, completed_count, blocked_count,
  queues[]     node_id, label, step_index, next[{target, conditions}], resource_type (可能为 null),
               capacity_units, queue_depth, blocked_count, backlog_count, passed_count,
               workload_status, has_stock_gate, touches_inventory, queued_value_sgd,
               required_work_hours, estimated_drain_hours, duration_label,
               operations, financial_effects, inputs, on_start, on_complete
resource_pools[]  resource_type, capacity_units, assigned_nodes[], queued_objects,
                  blocked_objects, queued_work_hours, estimated_drain_hours
inventory_pool[]  sku, item_name, warehouse, on_hand, reorder_point, queued_o2c_demand,
                  net_after_queue, incoming_p2p_qty, linked_pos[], status (shortage|low|healthy)
objects[]      object_number, object_type, process_id, current_node_id, status, completed,
               party_name, sku, item_name, quantity, amount, priority
```

当前的两条流程：

- `order_to_cash`：receive_order → review_credit → approve_order → allocate_inventory → pick_and_pack → ship_goods → record_customer_invoice → collect_customer_payment
- `procure_to_pay`：evaluate_reorder → place_purchase_order → wait_for_supplier_delivery → receive_goods → record_supplier_invoice → pay_supplier

人员池有 `sales_staff`、`finance_staff`、`warehouse_staff`、`purchasing_staff`。部分节点的 `resource_type` 是 `null`，表示这个节点不需要人，比如等待供应商。

注意：数值字段是**字符串形式的十进制数**（如 `"2.0000"`），显示前用现有的 `formatNumber` / `formatSgd` 处理。

### 4.2 模拟

```text
POST /api/sessions                      {name, description?}              → {simulation_session_id, ...}
POST /api/sessions/{id}/fork            {name}                            → 新会话（继承父会话的事件）
POST /api/sessions/{id}/events          一个事件（见下）                    → 会话
POST /api/sessions/{id}/run             {horizon_days: 14, random_seed: 42} → 运行结果
POST /api/compare                       {baseline: {session_id, horizon_days},
                                         alternative: {session_id, horizon_days}}
                                        → {baseline, alternative, comparison}
```

推荐流程：

1. 进入 What-if 模式时，建一个**基线会话**（不加任何事件）。
2. 用户每次调整，就在一个从基线 fork 出来的**方案会话**上追加事件。
3. 点击"模拟"时调用一次 `/api/compare`。

同样的 `horizon_days` 和 `random_seed` 会得到同样的结果。

事件请求体（`src/api/schemas.py`）：

```json
{"event_type": "resource_capacity_changed", "effective_day": 0, "resource_type": "warehouse_staff", "capacity_delta": 1}
{"event_type": "supplier_delivery_delayed", "effective_day": 0, "days_delta": -3, "purchase_order_number": "PO3453"}
{"event_type": "order_arrival", "effective_day": 2, "sku": "TI-M267", "quantity": 10, "unit_price": 18, "priority": 1}
```

### 4.3 需要确认的一点

后端 `domain/simulation/scenarios.py` 里有 `inventory_replenishment` 事件，但 HTTP 接口的 `EventRequest` 目前**没有暴露它**。要做"给某个 SKU 补货"，需要后端在 `src/api/schemas.py` 里加一个对应的请求模型。

## 5. 现有代码：哪些要替换，哪些要保留

全部在 `frontend/`，原生 JS，**没有构建步骤**，请继续保持。不要引入 React 或打包工具。可以写原生 SVG；如果确实需要库，只能用不需要构建的单文件库，并先和负责人确认。

| 现有代码（`frontend/app.js`） | 处理 |
| :--- | :--- |
| `renderOperationModelSummary`, `renderProcesses`, `renderNodeDetail`, `selectProcessNode` | 用流转图替换；`renderNodeDetail` 的内容搬进节点抽屉 |
| `renderOopObjectTracer`, `selectTracedObject` | 保留逻辑，改成在图上高亮 |
| `renderOperations`（下方的统计表格） | 删除，信息已经在图上 |
| `resetScenarioLab`, `createSession`, `addEvent`, `addPreset`, `runSimulation`, `pinBaseline`, `runComparison`, `quickComparePreset`, `renderComparison`, `renderMetrics`, `renderUtilization`, `renderEventFields`, `collectEventPayload`, `renderEvents`, `updateScenarioStepper` | 改写为 What-if 模式；API 调用部分可以复用 |
| `setupPlayback`, `applyPlaybackFrame`, `stepPlayback`, `playPlayback`, `stopPlayback` | 改成驱动时间轴（读 `node_timeline`） |
| `renderAudit` | 搬进审计抽屉 |
| `FUNCTION_PAGES`, `OUTER_PAGE`, `showFunctionPage` | 合并成一个页面；**旧的 `#simulation` 链接要跳转到新页面的 What-if 模式** |
| `navigateToProcessObject`, `evidenceTargetRefs` | 保留并适配（见 §2.5） |

`frontend/index.html` 第 186–290 行左右是这两个页面的 HTML；`frontend/styles.css` 顶部有颜色变量（`--good`、`--bad`、`--warning`、`--accent` 等），新样式请沿用。

## 6. 约束

- **不能改真实数据**：这个页面只读快照。模拟永远在会话里进行，后端会返回 `actual_state_unchanged: true`，可以在 UI 上展示这一点。
- **快照的时间**：页面上显示的是"数据截至 `as_of_time`"，不是今天。
- **性能**：AdventureWorks 有 550 个对象和 14 个节点，渲染图不应该超过 100ms。不要在每次切换模式时重新请求事件流水（见 §3）。
- **可访问性**：节点要能用键盘聚焦（`tabindex`，回车打开抽屉），颜色以外还要有文字或图标表示状态，并遵守 `prefers-reduced-motion`。
- **安全**：所有来自数据的文字用 `textContent`，不要用 `innerHTML`。现有的 `el()` 辅助函数已经这样做了。

## 7. 测试

- 后端和页面结构测试：`tests/api/test_spa.py`。现有测试 `test_index_has_four_core_pages_and_separated_scenario_lab` **断言了两个独立页面**，合并后要相应改写。
- 前端测试：`node --test tests/frontend/*.test.cjs`，用的是一个无浏览器的测试工具（看 `tests/frontend/assistant.test.cjs` 里的 `harness`）。请至少覆盖：
  - 节点颜色对应 `workload_status`；
  - 点击节点打开抽屉，显示正确的订单；
  - 在人员池上 +1，再点模拟，会发出正确的事件和 compare 请求，节点显示 `a → b`；
  - 全零结果显示"没有影响"的提示；
  - 旧链接 `#simulation` 能打开 What-if 模式。
- 完整检查（提交前都要通过）：

  ```bash
  .venv/bin/python -m ruff check src tests datasets/generators
  .venv/bin/python -m mypy src
  .venv/bin/python -m pytest -q -p no:warnings
  node --check frontend/app.js
  node --test tests/frontend/*.test.cjs
  ```

- 本地运行：`uv run app serve`，打开 `http://127.0.0.1:8000/#operations`。Data & BI 页有 "Load demo" 按钮，可以在 `synthetic_sme`（小，18 单）、`northwind_mini`、`adventureworks_demo`（大，550 单）之间切换，三套都要看一下。

## 8. 建议的分步计划和验收标准

| 步骤 | 内容 | 完成的标准 |
| :--- | :--- | :--- |
| 0（后端） | `node_timeline` + 默认不返回事件流水 + `inventory_replenishment` 接口 | 第 0 天和 operation-model 一致；compare 返回大小 < 100 KB |
| 1 | Actual 模式流转图：泳道、节点、箭头、颜色、资源带 | 三套数据都能正确显示；`top_bottleneck` 一眼可见 |
| 2 | 节点、人员池、库存池的抽屉；订单搜索定位 | 现有 Process Model 能看到的信息，新页面都能看到 |
| 3 | What-if 模式：在图上调整 → 改动标签 → 模拟 → 节点 a → b + 顶部指标对比 | "+1 仓库人员" 和 "供应商提前 3 天" 两个场景能完整跑通；全零结果有提示 |
| 4 | 时间轴回放 + 审计抽屉 | 拖动到第 d 天，节点数字和 `node_timeline[d]` 一致 |
| 5 | 删除旧页面和死代码；AI 跳转适配；测试 | 没有残留的旧 HTML 和函数；完整检查全部通过 |
| 6（可选） | 流动动效、视觉打磨 | 开启 reduced-motion 时没有动画 |

## 9. 有问题找谁

- 产品方向（交互是否合理）：产品负责人。
- 模拟结果是否合理（比如为什么 +1 人没有效果）：后端或模拟引擎负责人，代码在 `src/domain/simulation/engine.py`。
