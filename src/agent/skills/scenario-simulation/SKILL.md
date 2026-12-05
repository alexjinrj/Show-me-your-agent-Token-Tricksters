---
name: scenario-simulation
description: Run isolated baseline-vs-alternative what-if simulations that change any operation-model parameter (staff per pool, hours per step, payment terms, supplier delivery dates, stock arrivals, extra orders).
tools:
  - list_simulation_levers
  - run_what_if_simulation
---

# Scenario Simulation Playbook

Use this playbook when the user asks "what if…", wants to test an intervention, or asks what can be simulated.

**What can be changed** (any combination, up to 8 changes in one run):

| `type` | Changes | Fields |
| :--- | :--- | :--- |
| `staff` | headcount of a staff pool | `resource_type`, `delta` (± people, stays ≥ 1), `day` |
| `step_duration` | hours one order takes at a process step | `process_id`, `step`, `hours`, `day` |
| `process_parameter` | e.g. `customer_payment_delay_hours`, `supplier_payment_terms_hours` | `process_id`, `parameter`, `value` (hours), `day` |
| `supplier_delivery` | a purchase order arrives earlier (negative) or later | `days`, optional `purchase_order` |
| `stock_arrival` | units of a SKU arrive on a day | `sku`, `quantity`, `day` |
| `new_order` | an extra sales order arrives | `sku`, `quantity`, optional `unit_price`, `priority`, `day` |

1. When the user asks what can be simulated, or you need exact ids or current values (pool names, step ids, current hours, open POs, short SKUs), call `list_simulation_levers` first. Never guess ids.
2. Translate the user's idea into changes. Pick the lever that matches the cause: a stock block is fixed by `stock_arrival` or an earlier `supplier_delivery`, not by more staff; a staff-capacity bottleneck by `staff` or a shorter `step_duration`. If `diagnose_bottleneck` already named the cause, test the matching lever. Ask briefly only if the change itself is missing.
3. Choose `horizon_days` so the effect can show: payment terms of 7 days need more than 7 days; default 30.
4. Call `run_what_if_simulation`. It runs a matched baseline and an isolated alternative on the same snapshot, horizon and seed, without touching actual data. If it returns `INVALID_ARGUMENTS`, read the allowed values in the message and correct the change.
5. Answer with the verdict, the metric deltas that matter (`ending_backlog`, `average_waiting_hours`, `fulfilment_rate`, `stockout_count`, `gross_profit`, `ending_cash`, `minimum_cash`) and `step_changes` (which steps end with more or fewer orders), all labelled as simulated. If nothing changed, say so and explain why (e.g. the bottleneck is stock, not people) and suggest the lever that would.
