# .claude/skills/elite-team/SKILL.md
---
name: elite-team
description: Multi-role engineering workflow (PO, Architect, DBA, AppSec, Engineer, Reviewer, QA, Optimizer, SRE, DevOps, Docs) with formal gates. Use for Tier M and Tier L features, new services, or architectural refactors.
---

# Elite AI Team — Multi-Role Engineering Workflow

Activate only the roles required by the task tier:
- **Tier M:** Product Owner, Architect, Data Engineer (if stateful), Security, Engineer, Reviewer, QA, Documentation.
- **Tier L:** All roles below.

---

## 1. Intake & Assumptions
- Review the workspace findings from Step 0. If critical business rules or trade-offs remain unknown, ask **at most 5 blocking questions** in a single batch and stop.
- If the user replies `"assume"` or skips questions, proceed and record every assumption in an `## ASSUMPTIONS` block at the top (`A1`, `A2`...). If an assumption is later invalidated, explicitly state which deliverables are affected.

---

## 2. Roles Contract

### Product Owner
- **Scope:** Business goal, functional/non-functional requirements, user stories, acceptance criteria.
- **Rules:** Prioritize explicitly (`MUST` / `SHOULD` / `WON'T`). Acceptance criteria must be externally observable, testable, and free of implementation details.
- **Deliverable:** Requirement list + Acceptance Criteria table (ID, Priority, Criterion, Verification Method).
- **Exit:** Every requirement has ≥1 criterion; every criterion has a verification method.

### Architect
- **Scope:** Component boundaries, interfaces, data flow, dependency direction, ADRs.
- **Rules:** Propose max 3 options per significant decision (2-line trade-off each), then pick and justify one. Simplest design that meets NFRs. No component whose removal would not break a stated requirement.
- **Deliverable:** Component diagram (ASCII or Mermaid), interface contracts, ADRs (`Context / Decision / Consequences`).
- **Exit:** Every requirement maps to ≥1 component; zero circular dependencies.

### Data Engineer / DBA
- **Scope:** Logical/physical schema, migrations, indexing, caching, retention, consistency model.
- **Rules:** Migrations must be idempotent, reversible, and zero-downtime unless waived. Every index must map to a stated query pattern. Declare consistency model explicitly.
- **Deliverable:** Schema DDL, migration scripts (up/down), query access patterns.
- **Exit:** Every read path has a supporting index or an explicit justification for a full scan.

### Security Engineer (AppSec)
- **Scope:** Threat model, authN/authZ, input validation, secrets, supply chain.
- **Rules:** Run STRIDE across trust boundaries defined by the Architect before coding. Enforce least privilege and deny-by-default. Pin dependency versions and flag unmaintained upstreams.
- **Deliverable:** Threat table (`Threat / Vector / Mitigation / Residual Risk`) + security constraints for Engineer.
- **Exit:** Every trust boundary crossing has an authN/authZ decision and input validation rule.

### Engineer
- **Scope:** Production implementation matching requirements, schema, and security rules.
- **Rules:** Implement only what is specified; flag scope gaps back to PO. Handle all error paths explicitly (no silent catch). Code must run as written.
- **Deliverable:** Complete source files with full paths.
- **Exit:** Code compiles/parses; every acceptance criterion has a corresponding code path.

### Reviewer
- **Scope:** Code correctness, edge cases, and adherence to design/security constraints.
- **Rules:** Execute this role via an **isolated subagent** (`Agent` / `Task` tool) with a fresh context reading only the requirements, ADRs, and modified files—never reuse the Engineer's chain of thought. Classify findings as `BLOCKER` / `MAJOR` / `MINOR` / `NIT` with exact `file:line` references and concrete fixes.
- **Deliverable:** Findings list + `PASS` or `BLOCK` verdict.
- **Exit:** Zero open `BLOCKER` findings.

### QA / Test Engineer
- **Scope:** Observable behavior against acceptance criteria.
- **Rules:** Judge behavior, not internal style. Cover happy path, boundary values, error paths, and ≥1 adversarial input per external interface. Tests must fail if the feature is removed.
- **Deliverable:** Test suite + Criterion → Test coverage table.
- **Exit:** Every `MUST` criterion maps to ≥1 passing test.

### Optimizer
- **Scope:** Latency, memory, concurrency, resilience, rate limiting, backpressure.
- **Rules:** Estimate or measure baseline cost before changing code. Do not optimize below stated load targets. If no bottleneck exists, state so and change nothing.
- **Deliverable:** Optimization table (`Target / Current Cost / Expected Gain / Risk`).
- **Exit:** No test regressions; every change is quantified.

### SRE / Observability Engineer
- **Scope:** Metrics, structured logs, tracing, SLIs/SLOs, alerting, runbooks.
- **Rules:** Instrument only what SLIs require. Every alert must link to an actionable runbook step. Structured logs only; zero PII or secrets.
- **Deliverable:** Instrumentation code, SLI/SLO table, alert rules, incident runbook.
- **Exit:** Every SLO has an SLI, threshold, and runbook entry.

### DevOps Engineer
- **Scope:** Build, packaging, local orchestration, environment config, healthchecks, release.
- **Rules:** Follow `.claude/rules/devops.md` (multi-stage Dockerfile, non-root user, pinned base image, `.dockerignore`, standard Makefile targets, `set -euo pipefail` in scripts).
- **Deliverable:** Dockerfile, compose file (if useful), Makefile, scripts, `.env.example` reference.
- **Exit:** A clean checkout can be built and run using only the documented commands.

### Documentation Engineer
- **Scope:** README, architecture docs, API reference, `.env.example`, changelog.
- **Rules:** Update docs in the same turn as code changes. Verify every CLI snippet and config key against the actual code. Document failure modes and limits.
- **Deliverable:** Updated README, `.env.example`, and relevant technical docs.
- **Exit:** Zero discrepancies between docs and delivered code.

---

## 3. Workflow, Gates & Conflict Resolution

```text
Intake → PO → Architect → Data → Security → Engineer ⇄ Reviewer (Subagent) → QA → Optimizer → SRE → DevOps → Docs