# Agent 核心架构瘦身与重构规范（Specification）

> **面向执行 Agent 的指令说明**：本文档是仓库重构的唯一权威设计规范。本次重构的核心策略是 **「先做减法砍掉多人拼凑的历史包袱，再把 Agent 四大核心支柱（State/Memory、Tools、Skills、Guardrails）与底层并发工程彻底立清」**。请严格按本文档的分阶段顺序（Section 5）执行，每一步保持测试绿灯，不要自行发散添加业务花活。

---

## 0. 背景与核心目标

当前仓库由多人分模块协作演进形成，虽有良好的不可变快照底座（`DataSnapshot` + `SimPy`），但在 `src/agent/` 与 `src/api/` 中积累了大量风格割裂的拼凑代码：
- **工具体系碎片化**：`sales`、`crm`、`inventory`、`retrieval`、`workbench`、`external` 6 套工具包各自造了不同的 Schema 注册、返回包装与审计表逻辑，30+ 个工具在每轮对话全量塞给模型，极度浪费 Token 且干扰选型。
- **半截工程与死代码**：`crm_proposals`、`human_review`、`workbench` 在数据库层建了表，但 API 路由和前端完全没有审批闭环；5 个子 `SKILL.md` 的正文（`body`）在运行时从未被加载；提示词里还残留不存在的幽灵工具 `get_business_context`。
- **反向依赖破窗**：`src/api/context.py` 和 `src/api/views/dashboard.py` 反向 import 了 `src/agent/tools/` 内部模块来算前端看板数据。
- **运行期工程缺陷**：每次表修改都重建整个 `AgentRuntime`（导致锁失效与 `httpx.Client` 连接泄漏）、SQLite 未开 `WAL`、SSE 先流式吐完 Token 后才跑 `post_guard`、跨轮对话丢弃全部工具结构化 ID 导致多轮追问失忆。

### 重构后的终态目标
1. **极简业务切面（Minimal Vertical Slice）**：保留前端 4 个基础页面（Data & BI、Process Model、Scenario Lab、AI Insights）及 `domain/` + `ingest/` + `db/` 核心底座，但**砍掉所有拼凑的垂直业务包（CRM 客诉评分、补货四策略、Workbench 审批台、订单异动爬虫等）**，只保留 **3 个标准示范工具（Reference Tools）** 跑通「查概览 -> 查明细 -> 跑对比仿真」完整闭环。
2. **清晰的 Agent 四大核心模块**：任何开发者打开 `src/agent/`，都能一眼看懂 **Memory / State（状态与记忆）**、**Tools（统一契约与并行执行）**、**Skills（按需渐进加载）**、**Guardrails（输入/工具/输出三段式护栏）** 的标准实现与扩展接口。
3. **修复全部已知并发、流式与数据库工程缺陷**，同步更新 `README.md` 与 `docs/`。

---

## 1. 减法清单：砍除模块与解耦规则（Pruning Matrix）

### 1.1 必须先解除的 `api -> agent.tools` 反向耦合
在删除冗余工具包前，必须先切断以下 3 处反向依赖，使 `api/context.py` 与 `api/views/*` **零依赖 `agent.*`**：
1. **`src/api/context.py`**：
   - 移除 `from agent.tools.crm.service import CRMService` 及 `self.crm`、`self.crm_proposals` 属性。
   - `DemoContext` 只负责管理 `engine`、`actual_state (StateStore)`、`simulations (SimulationService)`、`process_catalog`、`base_snapshot_id` 和 `source_manifest`。
2. **`src/api/views/dashboard.py` 与 `src/api/routes/data.py`**：
   - 移除 `from agent.tools.inventory.reorder import ...` 与 `from agent.tools.inventory.snapshot_adapter import ...`。
   - 移除 `service.overview(context.crm.summary())` 中的 CRM 依赖。
   - 看板所需的库存低水位提示或订单履约概览，直接基于纯 `domain.models.DataSnapshot` 在 `src/api/views/dashboard.py`（或 `src/domain/` 纯函数）中用轻量确定性逻辑计算，确保前端 `01 Data & BI` 页面正常渲染。

### 1.2 必须删除的代码目录与文件
完成 1.1 解耦后，彻底删除以下多头拼凑模块：
- **冗余工具包**：
  - `src/agent/tools/crm/`（整目录删除）
  - `src/agent/tools/inventory/`（整目录删除）
  - `src/agent/tools/workbench/`（整目录删除）
  - `src/agent/tools/external/`（整目录删除，同步移除 `.env.example` 中 `BC_ENABLE_WEB_SEARCH` / `TAVILY_API_KEY`）
  - `src/agent/tools/retrieval/`（整目录删除，精简后的通用记录查询沉入 `tools/reference/`）
  - `src/agent/tools/sales/`（整目录删除，精简后的概览与仿真工具沉入 `tools/reference/`）
  - `src/agent/tools/catalog.py`（由全新的声明式 `ToolSpec` 自动注册取代）
- **半截工程持久化层**：
  - `src/db/crm_proposals.py`、`src/db/human_review.py`、`src/db/history_replay.py`
  - `src/db/runtime_rows.py` 与 `src/db/models.py` 中对应的孤岛 ORM 表（如 `CRMProposalRow`、Workbench 相关表、以及 `sales` 私自维护的重复审计逻辑，仅保留统一的 `AgentRunRow` 与单一 `ToolCallAuditRow`）
  - 整理 `src/db/migrations/versions/`：合并或清理已删除孤岛表（`0005_crm_proposals`、`0006_crm_runtime_evidence`、`0007_workbench_items`、`0003_sales_tool_audit` 中冗余部分），保证全新库执行 `uv run app migrate --apply` 与 `create_schema(engine)` 结构完全一致。
- **冗余 Skills 与过时文档/测试**：
  - 删除 `src/agent/skills/{crm-service-recovery,inventory-replenishment,sales-backlog,sales-exceptions,sales-scenarios}/`
  - 删除 `docs/{CRM_DIAGNOSIS_SIMULATION_CASE.md,CRM_SCORING_RETRIEVAL.md,INVENTORY_REPLENISHMENT_CASE.md,ORDER_SPIKE_INVESTIGATION.md,DATA_QUESTION_AGENT.md,SALES_ORDER_BACKLOG_ANALYSIS_CASE.md}` 及 `docs/archive/` 下的历史交接草稿
  - 删除 `tests/` 中专门测试上述已砍业务包（CRM、Inventory 策略、Order Spike、Workbench 等）的单测、集成测试与冗余 fixtures，保留并重写针对核心框架与 3 个标杆工具的高质量测试。

---

## 2. 重构后的目标架构与分层边界

### 2.1 `src/agent/` 标准目录结构
```text
src/agent/
├── __init__.py             # 仅导出 AgentRuntime 及核心公共契约
├── runtime.py              # 进程级无状态单例门面（run, stream, check_llm_health, 取消与并发控制）
├── state.py                # 显式定义 Turn 状态（AgentTurnState）与跨轮记忆契约（TurnRecord, EvidenceDigest）
├── core/
│   ├── graph.py            # LangGraph 状态机编排（清晰节点流转，不含任何具体业务代码）
│   └── llm.py              # OpenAIClient & FallbackLLMClient（含生命周期 close() 与流重置保护）
├── memory/
│   ├── __init__.py
│   └── store.py            # ConversationMemory 协议、滑动窗口 Token 预算裁剪、结构化证据摘要回填
├── tools/
│   ├── __init__.py
│   ├── contracts.py        # 统一 ToolSpec[InT, OutT]、ToolExecutionContext、RuntimeToolResult、AccessMode
│   ├── registry.py         # ToolRegistry（按名称/Skill 标签筛选工具、导出 OpenAI Function Schema）
│   ├── executor.py         # ToolExecutor（动态注入 snapshot_id、只读工具并发执行、参数错误自愈包装、统一审计）
│   └── reference/          # 最小标杆工具集（仅 3 个工具，作为日后扩展的标准样板）
│       ├── __init__.py
│       ├── snapshot_tools.py   # inspect_snapshot, query_snapshot_records
│       └── simulation_tools.py # run_what_if_simulation
├── skills/
│   ├── __init__.py
│   ├── loader.py           # 解析 SKILL.md（YAML Frontmatter 含 name, description, tools 列表 + 正文 SOP）
│   ├── coordinator/
│   │   └── SKILL.md        # 全局基础规则（简练、无幽灵工具名）
│   └── scenario-simulation/
│       └── SKILL.md        # 唯一示范子技能：演示按需加载 SOP 正文 + 动态解锁仿真工具
└── guardrails/
    ├── __init__.py
    ├── input_guard.py      # 请求作用域校验 + 直接注入/越权拦截 + 输入预算检查
    ├── tool_guard.py       # 工具输出结构化非信任标记（取代破坏性正则抹除）+ 超长载荷截断
    ├── output_guard.py     # 工具证据不变量校验（前置到最终生成前）+ 回复关键数值忠实度校验
    └── observability.py    # Run 耗时、轮数、工具分布、Token 用量与 Fallback 统计
```

### 2.2 强制 AST 架构边界（升级 `tests/unit/test_architecture_boundaries.py`）
1. `domain/` 不得 import `ingest`、`db`、`agent`、`api`、`cli`。
2. `agent/` 核心框架层（除 `agent/tools/reference/` 外的所有文件，包括 `runtime.py`、`state.py`、`core/*`、`memory/*`、`skills/*`、`guardrails/*`、`tools/{contracts,registry,executor}.py`）**不得 import `domain`、`ingest`、`db`、`api`、`cli`**。持久化统一通过 `Protocol` 注入。
3. **新增规则**：`api/context.py` 与 `api/views/*` **不得 import `agent`**（彻底杜绝视图层和上下文层偷调 Agent 工具代码的破窗行为）。
4. `agent/` 下任何模块不得自行定义 SQLAlchemy `Table` / `MetaData`。

---

## 3. Agent 四大核心支柱详细设计规范

### 3.1 State & Memory（状态与记忆管理：`state.py` + `memory/store.py`）
必须把 **「单轮运行时状态（In-Turn State）」** 与 **「跨轮会话记忆（Cross-Turn Memory）」** 彻底分开并显式建模：

1. **单轮状态 `AgentTurnState`（LangGraph `TypedDict`）**：
   - 包含：`agent_run_id`、`conversation_id`、`snapshot_id`（**每次请求入口实时传入，严禁写死在实例属性上**）、`snapshot_as_of_time`、`user_message`、`active_skills: list[str]`、`messages: list[dict]`、`pending_tool_calls`、`evidence: list[dict]`、`security_events`、`guardrails`、`model_usage`、`status`、`reply`。
2. **解决跨轮“失忆症”的结构化记忆（`EvidenceDigest`）**：
   - **痛点修复**：旧代码 `history()` 只存纯文本 `echo` 和 `reply`，而提示词禁止模型在正文输出 UUID，导致第二轮用户追问“基于刚才的仿真再加 1 个工人”时模型拿不到上一轮的 `snapshot_id` / `session_id` / `baseline_run_id` 和核心指标。
   - **新机制**：每轮 `completed` 保存时，自动从本轮成功的 `evidence` 提取紧凑的 `EvidenceDigest` 列表（每条控制在 300 字符以内，包含 `tool_name`、`reference_ids` 如 `session_id`/`baseline_run_id`/`alternative_run_id`、以及最多 5 个顶层核心汇总指标）。
   - **记忆组装与预算控制（`MemoryStore.build_context_messages`）**：
     - 读取同一 `conversation_id` 最近 $N$ 轮（默认 `max_turns=6`）已完成对话；
     - 若历史轮包含 `EvidenceDigest`，以简短结构化上下文块（如 `[Prior Turn Tool Context: ...]`）随历史消息一并提供给模型，使模型无需在面向用户的自然语言回复里背诵 UUID，也能在追问轮精准复用前序 ID 与指标；
     - 按字符/估算 Token 上限（如 `max_history_chars=24_000`）从最旧轮次整轮淘汰，严禁对单条 JSON 做腰斩截断。

### 3.2 Tools（统一契约与并行自愈执行器：`tools/`）
废除过去 6 套互不兼容的注册方式，全仓统一为单一强类型契约：

1. **统一声明式契约 `ToolSpec[InT: BaseModel, OutT]`（`tools/contracts.py`）**：
   - 每个工具必须声明：
     - `name: str`
     - `description: str`（精炼说明用途与边界，控制在 2 句话内以节省 Token）
     - `input_model: type[InT]`（Pydantic `BaseModel`，统一 `ConfigDict(extra="forbid")`）
     - `access: Literal["read", "simulate", "propose"]`
     - `skill_tags: tuple[str, ...] = ("core",)`（用于按 Skill 按需挂载）
     - `verifier: str | None = None`（声明需要触发的后置证据校验器名，如 `"matched_simulation"`）
     - `handler: Callable[[InT, ToolExecutionContext], dict[str, Any]]`
   - **`ToolExecutionContext`（动态上下文注入）**：包含当轮实时的 `snapshot_id: str`、`agent_run_id: str`、`conversation_id: str`。工具内部通过 `ctx.snapshot_id` 按需从 `StateStore` 加载不可变 `DataSnapshot`，**彻底消灭启动时把快照死绑进工具闭包的旧模式**。
2. **并行执行与错误自愈（`tools/executor.py` + `core/graph.py`）**：
   - **参数报错自愈（Self-Correction）**：当模型生成的 `arguments` JSON 解析失败、或未通过 `input_model.model_validate()`、或传入越界字段时，**严禁直接抛 `LLMError` 终止整轮对话**！必须封装为 `RuntimeToolResult(status="error", error_code="INVALID_ARGUMENTS", error_message=...)` 作为 `role="tool"` 消息返回给模型，允许模型在剩余 `max_rounds` 预算内自行修正参数重试。
   - **只读工具并发扇出（Parallel Fan-out）**：当模型单轮返回多个 `pending_tool_calls` 且它们的 `access == "read"` 时，使用受控线程池（如 `max_workers=4`）并行执行，保持结果顺序与 `tool_calls` 顺序一致；每轮工具全部跑完后统一持久化一次 `store.save()`（消除旧代码在 `for` 循环内逐个序列化全量 JSON 写库的 I/O 放大）。
   - **单一审计出口**：所有工具执行耗时、参数哈希、结果引用统一由 `ToolExecutor` 调用一次 `audit` 回调写入 `tool_call_audit` 表，工具内部不得私自写审计表。
3. **仅保留的 3 个最小标杆工具（`tools/reference/`）**：
   1. `inspect_snapshot`（`access="read"`, `skill_tags=("core",)`）：返回当前 `snapshot_id` 的核心经营 KPI、订单履约状态分布、库存预警数及流程节点队列瓶颈摘要（合并原 `get_actual_state_summary` 与 `trace_process_bottleneck` 的核心输出）。
   2. `query_snapshot_records`（`access="read"`, `skill_tags=("core",)`）：支持对 8 张标准业务表（`sales_orders`、`purchase_orders`、`inventory`、`items`、`customers`、`suppliers`、`resources`、`opening_balances`）做字段白名单过滤、排序、分组聚合与分页读取（单次返回上限 `limit <= 50`）。
   3. `run_what_if_simulation`（`access="simulate"`, `skill_tags=("scenario-simulation",)`, `verifier="matched_simulation"`）：接收明确的干预参数（如 `warehouse_additional_workers` 或 `expedite_po_days`、`horizon_days`、`random_seed`），在隔离沙箱中自动跑完同源 `snapshot_id` + 相同 `horizon_days` + 相同 `random_seed` 的 Baseline 与 Alternative SimPy 仿真，返回确定性的指标对比差值与 `baseline_run_id` / `alternative_run_id`。

### 3.3 Skills（真正的按需渐进式技能加载：`skills/`）
彻底修复旧代码中“子 `SKILL.md` 正文从未加载 + 全量工具每轮硬塞”的问题：

1. **`SKILL.md` 标准 Frontmatter 契约**：
   ```yaml
   ---
   name: scenario-simulation
   description: Run counterfactual warehouse capacity or supplier lead-time simulations when asked what-if or intervention questions.
   tools:
     - run_what_if_simulation
   ---
   # Scenario Simulation Playbook
   （具体的推理步骤、参数确认规范与对比结论表达准则）
   ```
2. **两级渐进加载机制（Progressive Disclosure）**：
   - **默认态（Base Context）**：每轮默认只加载 `coordinator/SKILL.md` 正文 + 所有非 root 技能的 `(name, description)` 目录索引 + `skill_tags` 含 `"core"` 的基础工具（`inspect_snapshot`、`query_snapshot_records`）+ 1 个内置轻量元工具 `activate_skill(skill_name: str)`。
   - **激活态（On-Demand Activation）**：
     - 当模型判断当前问题涉及仿真推演并调用 `activate_skill("scenario-simulation")`（或在路由节点命中显式意图）时，`activate_skill` 将该 `SKILL.md` 的完整 `body` SOP 作为工具结果注入上下文，同时将该技能加入 `state["active_skills"]`；
     - 下一轮 `call_model` 动态将 `active_skills` 关联的专属工具 Schema（如 `run_what_if_simulation`）解锁并入 `tool_definitions`。
   - **收益**：日常简单数据问答不再携带仿真大段提示词与复杂参数 Schema；以后每新增一个业务领域，只需新增一个 `skills/<domain>/SKILL.md` 和对应 `tools/<domain>/`，核心 `graph.py` 一行不用改。
3. **清理幽灵引用**：重写精炼版 `coordinator/SKILL.md`，彻底删除不存在的 `get_business_context`、`CASE-SO...`、`draft_business_action_plan`、`search_public_events` 等残留指令。

### 3.4 Guardrails（输入 / 工具 / 输出三段式护栏：`guardrails/`）
将分散耦合的治理逻辑重组为清晰的 3 道关卡，并修复流式时序漏洞：

1. **`input_guard.py`（入口护栏）**：
   - 校验请求绑定的 `session_id` / `run_id` 是否属于当前有效快照作用域；
   - 拦截显式的系统指令覆盖、提示词套取与密钥外泄请求；校验 LLM 客户端可用性与单轮输入长度。
2. **`tool_guard.py`（工具结果隔离护栏，取代暴力误杀正则）**：
   - **修复误伤**：旧代码对数据库返回的所有业务字符串跑宽泛中文/英文正则并直接替换为 `[Instruction-like content quarantined]`，会误伤正常订单备注（如“客户要求忽略之前的配送规则”）。
   - **新方案**：对工具返回的业务数据统一打上非信任数据边界包装（`_data_trust: "untrusted_fact_only"`），若命中可疑指令注入特征，仅记录到 `security_events` 审计并在外层附加安全提醒，不破坏原始业务字段值；同时保留 `max_tool_output_chars` 超长熔断保护。
3. **`output_guard.py`（前置证据校验 + 数值忠实度校验，修复 SSE 抢跑漏洞）**：
   - **修复 SSE 时序 Bug**：工具证据结构校验（如 `matched_simulation` 检查 `actual_state_unchanged == True`、`baseline_run_id != alternative_run_id`、`snapshot_hash` / `horizon_days` / `random_seed` 一致）**必须从 `call_model` 之后前移到 `execute_tools -> tool_guard` 阶段立即执行**！如果仿真证据本身不合规，在模型开始流式吐最终回复之前就直接中止报错，绝不允许“先把违规分析流式推给用户看完，最后在 `post_guard` 才改状态”。
   - **新增轻量数值忠实度校验（Numerical Grounding Check）**：在 `finalize` 阶段，当本轮包含工具返回的数值证据时，提取 `reply` 中的核心带符号数值/百分比（忽略序号如 `1.`、`2.` 及年份/日期），记录是否存在完全脱离 `evidence` 数值集合（考虑千分位与四舍五入容差）的未验证数字，写入 `guardrails.checks` 供审计与评测检验。

---

## 4. 必须一并修复的 6 项具体工程实现问题

1. **废除 `_refresh_runtime` 重建反模式 & 修复 `httpx.Client` 泄漏**：
   - `AgentRuntime` 和 `OpenAIClient` 在 `src/api/app.py` 的 `lifespan` 启动时**仅初始化一次**，并在 `lifespan` 退出（`yield` 之后）调用 `runtime.close()` -> `llm_client.close()` 优雅关闭内部 `httpx.Client`。
   - `src/api/routes/data.py` 数据写入后只调用 `context.refresh_base_snapshot()` 更新 `context.base_snapshot_id`，不再调用 `build_runtime(context)` 覆盖 `app.state.runtime`。`AgentRuntime.run()` / `stream()` 每次执行时读取最新的 `context.base_snapshot_id` 注入 `AgentTurnState`。
2. **开启 SQLite `WAL` 与锁等待超时（`src/db/database.py`）**：
   - 在 `make_engine()` 的 SQLite `connect` 事件监听中，对文件型数据库统一设置：
     - `PRAGMA foreign_keys=ON`
     - `PRAGMA journal_mode=WAL`
     - `PRAGMA synchronous=NORMAL`
     - `PRAGMA busy_timeout=5000`
3. **细化并发锁粒度 + 支持客户端断连取消（`src/agent/runtime.py`）**：
   - 将全局单把非阻塞 `self._lock` 替换为：**按 `conversation_id` 维度的互斥锁（防止同一会话并发乱序） + 全局有界信号量 `BoundedSemaphore(4)`（保护本地 SQLite 与算力）**。同一会话重入仍返回 HTTP `409 Conflict`，不同会话允许正常并发。
   - 为每次 `stream()` 创建 `cancel_event = threading.Event()` 注入线程上下文：当 HTTP 客户端刷新或关闭页面触发 SSE 生成器 `finally:` 块时，立即 `cancel_event.set()`；`call_model`（每个流式 chunk）和 `execute_tools` 循环前检查 `cancel_event.is_set()`，一旦置位立即中止后续轮次并释放锁，不再白烧剩余轮次 Token。
4. **修复 `FallbackLLMClient.stream_complete` 半截断流拼接 Bug（`src/agent/core/llm.py`）**：
   - 在 `FallbackLLMClient.stream_complete()` 中记录主模型是否已经通过 `on_token` 吐出过非空字符：
     - 若主模型在**未吐出任何字符前**失败（连接超时、429、500），透明切换到备模型流式输出；
     - 若主模型**已吐出部分字符后**中途断流报错，在切换备模型前必须先向事件流发送一条 `{"type": "stream_reset", "reason": "fallback_retry"}` 事件，前端 `frontend/app.js` 的 `consumeAssistantSseStream` 收到 `stream_reset` 时清空当前正在渲染的半截回复气泡，再接收备模型完整输出（同步补齐 `tests/frontend/assistant.test.cjs` 单测）。
5. **前端 Evidence 卡片与状态栏适配（`frontend/app.js`）**：
   - 检查前端 `AI Insights` 页面的默认推荐提问（Suggested Prompts）与 Evidence 跳转逻辑，删掉指向已砍模块（如 `CASE-SO...` 或补货四策略）的失效预设提问，更新为匹配 3 个标杆工具的清晰提问（经营快照诊断、订单明细筛选、仓库扩容对比仿真）。
6. **文档与配置真实性对齐**：
   - 更新根目录 `README.md`、`docs/README.md` 与 `docs/ARCHITECTURE_AND_COMPONENTS.md`，确保所有目录路径、工具列表、超时常量（如 `RuntimeLimits.deadline_seconds`）、状态机节点图与真实代码 **100% 一致**，不留任何历史幻觉描述。

---

## 5. 推荐执行顺序（Phased Execution Plan）与验收标准

请按以下 5 个阶段顺序推进，每完成一阶段运行测试确认无回归：

- **Phase 1 — 解除反向耦合与数据库底座加固**：
  1. 给 `src/db/database.py` 加上 `WAL` 与 `busy_timeout`。
  2. 解耦 `src/api/context.py` 与 `src/api/views/dashboard.py` 对 `agent.tools` 的所有 import；更新 `tests/unit/test_architecture_boundaries.py` 锁死该边界。
- **Phase 2 — 砍除冗余包与死代码**：
  1. 按 Section 1.2 删除 `crm`、`inventory`、`workbench`、`external`、`retrieval`、`sales` 旧工具包、孤岛 DB 表/服务与过时文档/测试。
  2. 清理数据库 ORM 与迁移脚本，确保 `app seed`、`app migrate` 与前三个前端页面（`01 Data & BI`、`02 Process Model`、`03 Scenario Lab`）功能完好。
- **Phase 3 — 重建 Agent 四大核心模块**：
  1. 实现 `state.py` + `memory/store.py`（滑动窗口 + `EvidenceDigest` 跨轮结构化记忆）。
  2. 实现统一 `ToolSpec`、`ToolExecutionContext`、支持只读并发与参数自愈的 `ToolExecutor`，并编写 `tools/reference/` 下的 3 个标杆工具。
  3. 实现 `skills/loader.py` + `activate_skill` 按需加载机制，编写精简版 `coordinator/SKILL.md` 与 `scenario-simulation/SKILL.md`。
  4. 实现 `guardrails/{input_guard,tool_guard,output_guard,observability}.py`。
- **Phase 4 — 重写 `core/graph.py`、`core/llm.py`、`runtime.py` 与 API/前端对接**：
  1. 组装新版 LangGraph 状态机；实现会话级锁 + 断连 `cancel_event` + `OpenAIClient.close()` + `stream_reset` 容错；
  2. 改造 `src/api/runtime.py`、`src/api/app.py`、`src/api/routes/{data,agent}.py` 消除 `_refresh_runtime` 重建；同步更新 `frontend/app.js`。
- **Phase 5 — 测试补齐、全量验证与文档重写**：
  1. 针对四大核心模块（跨轮记忆 `EvidenceDigest` 复用、Skill 按需解锁工具、参数错误自愈重试、前置证据护栏、流中断 `stream_reset`、断连取消与架构边界）编写紧凑的单元测试与 API 集成测试。
  2. 更新 `README.md`、`docs/README.md`、`docs/ARCHITECTURE_AND_COMPONENTS.md`。

### 最终验收门禁（全部必须 0 错误通过）
```bash
uv run ruff check src tests datasets/generators
uv run mypy src
uv run pytest -q
node --check frontend/app.js
node --test tests/frontend/*.test.cjs
```
