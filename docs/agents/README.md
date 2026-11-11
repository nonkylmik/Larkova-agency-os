# AI Workforce Documentation

> Status: **design notes only.** No AI agents exist. The agent runtime is built in M2c and
> the first AI employees in M3 (see [ROADMAP](../ROADMAP.md)).

## Concept

Larkova's AI employees are **declarative, versioned definitions** stored in the top-level
[`agents/`](../../agents/) directory, grouped by department. The runtime
(`apps/api/app/ai/runtime`) interprets them; the code does not hard-wire any agent.

A definition is planned to specify (format finalised by ADR in M2c):

| Field | Purpose |
| --- | --- |
| `key`, `version` | Stable identifier (e.g. `research.market_analyst`) and semantic version |
| `department` | One of the departments below |
| `role` / `instructions` | The employee's responsibilities and operating instructions |
| `inputs` / `outputs` | Pydantic-validated schemas for structured communication |
| `allowed_tools` | Tools the agent may call; enforced by the runtime |
| `requires_approval_for` | Actions that must pause for a human approval |
| `model_policy` | Preferred model class, fallbacks, token and cost budgets |
| `evaluation` | Evaluation suite used to accept a new version |

## Departments

| Department | Scope |
| --- | --- |
| Executive | COO-style coordination: decomposes client objectives into departmental tasks |
| Research | Market, competitor and audience research |
| Strategy | Positioning, channel and campaign strategy |
| Creative | Concepts and creative direction |
| Content | Copywriting and content production |
| Advertising | Campaign build-out and optimisation on ad platforms |
| Analytics | Performance analysis and reporting |
| Sales | Larkova's own prospecting and pipeline |

## Guarantees every agent will operate under

- Runs execute as **tasks** with full execution records and cost tracking.
- Agents only ever see the **current client's** data.
- Tool permissions are enforced by code, not by prompt instructions.
- External effects (publishing, spending, contacting people) require **human approval**.
- Content read from outside sources is treated as **untrusted data** (prompt-injection defence).
