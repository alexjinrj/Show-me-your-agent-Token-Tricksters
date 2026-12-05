---
name: scenario-simulation
description: Run isolated baseline-vs-alternative warehouse staffing or supplier lead-time simulations when asked what-if or intervention questions.
tools:
  - run_what_if_simulation
---

# Scenario Simulation Playbook

Use this playbook when the user asks a what-if question, wants to test adding warehouse workers, or wants to test expediting a purchase order.

1. Confirm the proposed change (`warehouse_additional_workers` and/or `expedite_po_days` + optional `purchase_order_number`) and optional `horizon_days` / `random_seed` from the user's question (plus any prior turn context). Ask briefly if the intervention itself is missing.
2. Call `run_what_if_simulation`. It automatically runs a matched baseline and isolated alternative on the same `snapshot_id`, `horizon_days`, and `random_seed` without touching Actual State.
3. Lead with the deterministic comparison verdict and highlight key trade-offs (`ending_backlog`, `average_waiting_hours`, `fulfilment_rate`, `stockout_count`, `gross_profit`, `ending_cash`, `minimum_cash`), clearly labeling figures as `simulated`.
