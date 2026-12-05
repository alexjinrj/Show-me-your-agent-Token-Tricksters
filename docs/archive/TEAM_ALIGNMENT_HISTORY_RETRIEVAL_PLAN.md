# Team Alignment: Retrieval, Simulation, Agent Skills, Tests, and Frontend

Date: 2026-09-20

Audience: teammates and their coding Agents.

## 1. Purpose

This document records the latest team discussion and the agreed next direction.
It is primarily a human-readable coordination document. Stable execution steps may
later be copied into Agent Skills, but proposals in this document should not be
treated as final code contracts unless the team has explicitly confirmed them.

The central analysis idea is:

```text
read relevant data -> analyse a possible cause -> modify a parameter
-> simulate from the modification point -> compare -> explain
```

There are two underlying capabilities:

1. **Retrieval** provides the relevant current or historical enterprise data.
2. **Simulation** tests whether a proposed change improves the result.

These capabilities are at different implementation stages, so the immediate work
must not wait for both to be complete.

## 2. GitHub baseline

Teammates should use GitHub as the shared source of truth:

- Repository: <https://github.com/alexjinrj/Show-me-your-agent-Token-Tricksters>
- GitHub `main` includes the architecture restructure, visible frontend, Agent
  runtime, sales/inventory/CRM tools, simulation capability, and the latest inventory
  reorder fix.
- The architecture restructure was merged through PR #8.
- The data-alignment implementation has already been pushed to
  [`feature/data-alignment`](https://github.com/alexjinrj/Show-me-your-agent-Token-Tricksters/tree/feature/data-alignment)
  at commit `1834068`.
- `feature/data-alignment` has not been merged into `main`, and no pull request has
  been opened for it yet. Its object schema registry, mapping contracts, history
  replay, and fuller `EnterpriseState` implementation are proposed integration work,
  not current `main` behavior.

Before implementation, check the current GitHub branches and pull requests.

## 3. What the team observed

### 3.1 Current tools

Most existing tools are small and deterministic. They generally:

1. read a current database state or snapshot;
2. perform bounded arithmetic or run a simulation;
3. compare results against a condition or threshold; and
4. return an exception, conclusion, recommendation, or scenario comparison.

This is useful because authoritative calculations remain in Python rather than in
the LLM. However, the tools mainly support current-state analysis or prepared future
simulation. They do not yet share one consistent historical retrieval capability.

### 3.2 Agent limitation

The Agent orchestrates registered tools, but hallucination becomes likely when:

- required historical evidence is unavailable;
- the data boundary of a tool is unclear;
- the Agent silently substitutes latest state for historical state;
- missing data is presented as zero or complete history;
- the Agent calculates an authoritative value itself; or
- a recommendation is made without testing the proposed change through simulation.

### 3.3 Missing historical retrieval

The missing component is a bounded retrieval tool that can eventually answer:

- What was an object’s state at a specified time?
- Which activities or events changed it during a specified period?
- How did a selected attribute change?
- Which source records and mappings support the answer?
- Is the returned history complete, partial, inconsistent, or unavailable?

The placeholder should be registered now so teams can refer to a stable capability.
The actual retrieval implementation will be added later.

## 4. Important transition rule

The retrieval tool and simulation tool must be treated differently right now.

### 4.1 Retrieval: placeholder now, direct database reads temporarily allowed

The historical retrieval tool is not implemented yet. For the current development
phase:

- register a blank retrieval tool in the Agent tool registry;
- let it return a clear not-implemented result if it is called;
- do not pretend that historical retrieval already works; and
- allow existing upper-level tools to continue their current bounded database or
  snapshot reads temporarily.

Direct reads are a temporary compatibility path, not the final architecture. Each
upper-level tool should document what it currently reads so the data access can later
be replaced with the retrieval tool without changing the business analysis itself.

The temporary database path should still be bounded. An Agent must not receive a
general SQL console or unrestricted database connection.

### 4.2 Simulation: already available and should be integrated now

Simulation capability already exists. Teams should not wait for historical retrieval
before updating their upper-level tools.

Each upper-level analysis tool should now be modified so that, after it obtains data
and identifies a possible cause, it can:

1. turn the cause into an explicit parameter change;
2. call the existing simulation capability;
3. simulate forward from the stated modification point;
4. compare the baseline with the modified scenario; and
5. return whether the selected metrics improved, worsened, or did not materially
   change.

Existing simulation services and registered simulation operations should be reused.
This document does not introduce a new simulation API contract.

## 5. Current and future analysis flows

### 5.1 Flow that should be implemented now

```text
User question
      |
      v
Agent selects an upper-level domain tool / analysis flow
      |
      v
Upper-level tool performs its existing bounded database or snapshot read
      |
      v
Agent analyses the returned evidence and states a possible cause
      |
      v
Agent converts the possible cause into an explicit parameter modification
      |
      v
Upper-level tool calls the existing simulation capability
      |
      v
Simulation runs forward from the modification point
      |
      v
Baseline and modified scenario are compared
      |
      v
Agent explains the result, evidence, and limitations
```

The immediate engineering priority is the second half of this flow: upper-level
tools must actually call simulation rather than stopping after diagnosis or returning
an untested recommendation.

### 5.2 Target flow after retrieval is implemented

The target flow is the same except that direct database access is replaced:

```text
upper-level tool -> retrieval tool -> evidence -> cause hypothesis
-> parameter modification -> simulation tool -> comparison
```

The upper-level analysis logic should remain stable. Only its source of enterprise
data should change.

## 6. Retrieval placeholder concept

Recommended registered name:

```text
query_enterprise_history
```

This is a capability name, not a finalized input/output contract.

For now, the placeholder should:

- be registered in the same tool registry used by the Agent;
- be visible in the tool catalog;
- clearly state that historical retrieval is not implemented;
- return a deterministic not-implemented error if called;
- never fabricate empty history;
- never silently substitute the latest snapshot for a historical request; and
- never expose arbitrary SQL.

Before implementing it, the team still needs to agree on matters such as:

- supported query types;
- required and optional identifiers;
- time-point and time-range semantics;
- pagination and result-size limits;
- provenance representation;
- completeness and inconsistency reporting; and
- how the result refers to checkpoints, objects, activities, and events.

Because these decisions are not finalized, this document intentionally does not
provide concrete request/response code for the retrieval tool.

## 7. Simulation integration concept

The simulation capability should receive enough structured information to reproduce
the test, including:

- the baseline state or snapshot reference;
- the modification point;
- the parameter or scenario change;
- the horizon and random seed where applicable; and
- the metrics used to evaluate improvement.

It should return enough information to compare the baseline and modified scenario,
including:

- which baseline and simulation run were used;
- which change was applied and when;
- baseline metric values;
- modified scenario metric values;
- differences between them; and
- warnings or invalid assumptions.

These are conceptual requirements, not a new code contract. Teams should first use
the simulation services and APIs already present on GitHub. If the existing interfaces
cannot support a required analysis flow, the contract should be discussed jointly
before new fields or endpoints are introduced.

Simulation improvement is counterfactual evidence, not proof of a unique real-world
cause. A correct response separates:

- database or retrieved facts;
- the Agent's cause hypothesis;
- the proposed parameter intervention; and
- the simulated comparison.

## 8. Enterprise State and historical reconstruction

The intended historical-state relationship remains:

```text
ObjectState(object_id, T)
    = checkpoint state at T0
    + ordered activity effects/events for that object in (T0, T]
```

“Plus” means deterministic ordered state transitions, not simple arithmetic.

The future retrieval implementation should conceptually:

1. resolve the requested object identity;
2. select a valid checkpoint at or before the requested time;
3. select the relevant mapped activities/events after the checkpoint;
4. order them deterministically;
5. apply the same process effects used by history replay and simulation;
6. return the reconstructed state and supporting evidence; and
7. report whether the result is complete or inconsistent.

The pushed `feature/data-alignment` branch contains relevant building blocks, but it
must be reviewed against the latest GitHub `main` before a PR is opened.

An LLM may help formulate retrieval parameters, but it must not calculate the
authoritative historical state.

## 9. Human-facing documentation and Agent Skills

Some deliverables are for teammates to review, while others instruct the Agent at
runtime. They should not be confused.

### 9.1 Human-facing description

For each upper-level tool or analysis flow, document in plain language:

- the business question it answers;
- what database/snapshot information it reads during the temporary phase;
- what evidence it uses to identify a possible cause;
- what parameter changes it is allowed to test;
- which existing simulation operation it calls;
- which metrics determine whether the change helped;
- its limitations and expected errors; and
- its readable and automated tests.

This allows a teammate to review the analysis without reading all implementation
code.

### 9.2 Agent-facing Skill

Each supported analysis flow should have a concise `SKILL.md` telling the Agent:

1. when to invoke the upper-level tool;
2. which user inputs are required;
3. what returned data can be treated as fact;
4. how to state a cause as a hypothesis rather than a fact;
5. which parameter modifications are permitted;
6. how the flow invokes the existing simulation capability;
7. how improvement is evaluated;
8. how to report evidence and limitations; and
9. when to stop because data or simulation is unavailable.

During the transition, the Skill may describe the current bounded database-backed
behavior. Once retrieval is implemented, that step should be replaced with the
retrieval tool without changing the rest of the reasoning flow.

The Skill should describe orchestration. It should not reproduce arithmetic,
database queries, historical reconstruction, or simulation calculations in prose.

## 10. Human-readable test cases

Each upper-level tool and analysis flow needs at least one test case that a person
can read and verify. The team will choose the business cases and datasets; this
document does not prescribe suggested cases.

Each readable case should identify:

- the business question;
- known input or checkpoint facts;
- the database/snapshot evidence currently used;
- the expected cause hypothesis and supporting evidence;
- the parameter modification to test;
- the simulation setup and modification point;
- the expected baseline-versus-modified comparison;
- the expected conclusion and limitations;
- any expected error or warning; and
- the linked automated test.

Test requirements:

- use a small dataset or generated fixture with a checked expected result;
- document intentionally created errors or exceptions;
- preserve `source`, `derived`, and `synthetic` provenance;
- label generated exception data as `synthetic`;
- verify that the upper-level tool calls simulation;
- verify that simulation output does not mutate Actual State;
- verify that unavailable history is disclosed rather than guessed; and
- keep the human-readable case and automated assertions aligned.

## 11. Frontend and API coordination

The frontend is not being redesigned in this workstream. No new frontend or backend
code contract is prescribed here.

The only coordination requirement is that future tool and Agent results provide
enough structured information for the responsible frontend/API team to distinguish:

- current or historical facts;
- the Agent's cause hypothesis;
- the parameter modification;
- the baseline-versus-simulation comparison;
- unavailable or incomplete evidence; and
- warnings and limitations.

Existing visible pages and API behavior should remain compatible while tools are
updated. If a tool or Agent response must change, the relevant teams should agree on
the contract before implementation and update backend tests and frontend tests in
the same integration change.

Until retrieval is implemented, the UI must not imply that complete historical
evidence is available.

## 12. Recommended implementation sequence

1. Review the current GitHub `main`, existing upper-level tools, simulation services,
   Agent tool registry, and Skills.
2. Let each team document its upper-level tools and analysis flows for human review.
3. Register the blank `query_enterprise_history` placeholder with explicit
   not-implemented behavior.
4. Keep current bounded database/snapshot reads temporarily and document them.
5. Modify upper-level analysis tools now so they invoke the existing simulation
   capability after forming a parameter intervention.
6. Revise Agent Skills so diagnosis is followed by simulation and comparison.
7. Let the team choose and document human-readable test cases and checked fixtures.
8. Verify the current database-backed diagnosis-to-simulation flow end to end.
9. Separately discuss and finalize the retrieval contract.
10. Review and integrate the relevant data-alignment components.
11. Replace temporary direct reads with the implemented retrieval tool.
12. Coordinate any necessary Agent-response, API, or frontend changes with their
    responsible teams.

## 13. Acceptance criteria

### Immediate phase

- the retrieval placeholder is registered and clearly reports that it is not yet
  implemented;
- existing tools may continue bounded database/snapshot reads;
- every upper-level analysis flow documents its current data dependency;
- upper-level analytical tools call the existing simulation capability after
  proposing a parameter modification;
- responses separate data facts, cause hypotheses, interventions, and simulation
  comparisons;
- each supported flow has a human-readable explanation, Agent Skill, and agreed
  test; and
- simulation remains isolated from Actual State.

### Later retrieval phase

- historical state is reconstructed deterministically from a checkpoint and ordered
  activity/event evidence;
- upper-level tools replace temporary direct historical reads with the retrieval
  tool;
- missing, partial, or inconsistent evidence produces an explicit warning or error;
  and
- any necessary API/frontend contract changes are jointly agreed and tested.

## 14. Non-goals for the first iteration

- Building the complete historical retrieval implementation immediately.
- Blocking simulation integration until retrieval is finished.
- Arbitrary natural-language SQL access for the Agent.
- Giving the Agent a writable database connection.
- Using an LLM to calculate authoritative historical state.
- Treating simulation improvement as proof of a single real-world cause.
- Defining unconfirmed retrieval, API, or frontend contracts in advance.
- Replacing all existing current-state tools in one change.
- Treating synthetic exception data as observed enterprise history.
