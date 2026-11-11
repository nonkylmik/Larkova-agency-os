# Architecture Decision Records

Significant, hard-to-reverse technical decisions are recorded here. Architectural
decisions are never changed silently: a change means a new ADR that supersedes the old one.

| ADR | Title | Status |
| --- | --- | --- |
| [ADR-001](ADR-001-ARCHITECTURE.md) | Modular monolith with React, FastAPI and PostgreSQL | Accepted |
| [ADR-002](ADR-002-INFRASTRUCTURE.md) | Hybrid infrastructure — local development, cloud production | Accepted |

## Format

File name: `ADR-NNN-SHORT-TITLE.md`.

```markdown
# ADR-NNN: Title

- **Status:** Proposed | Accepted | Superseded by ADR-XXX | Deprecated
- **Date:** YYYY-MM-DD
- **Deciders:** …
- **Supersedes:** ADR-XXX | —

## Context
What problem or force requires a decision?

## Decision
What we will do, stated precisely.

## Alternatives considered
Options and why they were not chosen.

## Consequences
Positive, negative and risks with mitigations.

## Follow-up decisions
Decisions this one defers or creates.
```
