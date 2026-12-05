---
name: crm-service-recovery
description: Investigate derived CASE-SO order-service exceptions, test warehouse capacity interventions, and prepare review-only action plans.
---

# CRM Service-Recovery Analysis

Use this playbook when investigating a derived `CASE-...` order-service case or preparing a customer-facing recovery plan without mutating Actual State.

1. Start with `recommend_resolution` (and optionally `get_complaint_detail`, `get_order_timeline`, `get_inventory_availability`, or `search_business_documents`) using the canonical `snapshot_id` so case findings, stock availability, and order dates are grounded in Actual State evidence.
2. Whenever the user asks to test an operational or warehouse-capacity change for the case, call `analyze_crm_service_capacity` with the trusted `snapshot_id`, `complaint_id`, explicit `additional_workers`, `horizon_days`, and `random_seed`. Treat returned `cause_hypothesis` as unproven counterfactual context, not historical proof.
3. When a recovery action plan is requested, call `draft_business_action_plan` (`plan_scope="crm_service_recovery"`, matching `case_id`) citing successful `evidence_ids` from the same run and recording `intervention_evidence` accurately (`status="tested"` with `simulation_evidence_id` when simulated, `"not_available"` if no simulator evidence exists, or `"not_applicable"` for pure communication/verification steps).
4. Keep customer replies (`draft_customer_reply`) and action plans strictly review-only until approved in the human workbench; never claim an external email, refund, or fulfilment action occurred.
