# M2a decision register

Owner decisions made while planning M2a (proposal revisions 1–10, 2026-11-11) and the ADR review
that followed. ADR-005 Amendment 2, ADR-006 Amendment 3, ADR-008 and ADR-009 cite these numbers.
"Approved" means approved as a design decision by the owner; it does not by itself authorize
implementation, and no ADR citing it is accepted until the owner accepts that ADR.

| ID | Decision | Status |
| --- | --- | --- |
| D1 | Implement M2a on `feature/m2a-task-system`, created from `5b82d5d`; do not merge M1 into local `main` | Approved |
| D2 | Dramatiq licence (LGPLv3+): use of **unmodified** Dramatiq (including the `redis` extra), internally by Larkova's backend and worker services, in a **hosted SaaS** deployment where customers access the service and do not receive copies of the software; Larkova's own code keeps its chosen licence. **Conditions:** (1) no modification; any fork or change needs a new review; (2) exact version pinned (`dramatiq[redis]==2.2.1`; any version change needs review and an inventory update), licence text and copyright notices retained; (3) listed in the dependency and licence inventory; (4) a separate LGPL distribution-compliance review before any Docker image, executable, on-premise installation or other copy is distributed to customers; (5) this approval does not permit a change of deployment model. An engineering and project licensing decision, not a legal opinion. Details: ADR-008 "Licensing decision (D2)". | Approved 2026-11-11 (scoped, with conditions 1–5). Does not authorize Stage 1 or installing the dependency. |
| D3 | Retries are owned by the database; Dramatiq retries disabled (`max_retries = 0`) | Approved |
| D4 | Dispatcher design: a scheduler with its own database identity and no table privileges, reaching tasks only through narrow `dispatch` functions owned by a non-login role | Approved (as revised; details in ADR-006 Amendment 3) |
| D5 | A task executes on its creator's **current** authority; losing access fails the task | Approved |
| D6 | `awaiting_approval` is reserved and unreachable in M2a; no approval workflow | Approved |
| D7 | Generalized execution records (`executor_kind`) and a generic usage ledger, without agent functionality | Approved |
| D8 | `brand_profile.completeness_check`, read-only, is the real task type | Approved |
| D9 | A minimal frontend task interface is in scope | Approved |
| D10 | Manual retry of failed tasks is deferred | Approved |
| D11 | Separate Redis logical database and namespace for the broker, with appropriate credentials | Approved |
| D12 | `dramatiq[redis]` is the only new runtime dependency, subject to compatibility verification | Approved |
| D13 | Redis ACL users `ratelimit` and `broker`; default user disabled; M1 `REDIS_URL` gains credentials | Approved |
| D14 | The execution guarantees are normative text in ADR-009 | Approved |
| D15 | Timeouts: 900 s maximum task timeout, 1,200 s Dramatiq hard limit, 60 s lease, 20 s renewal; enforced at startup | Approved |
| D16 | Worker database timeouts are set per connection, not on the shared `larkova_app` role | Approved |
| D17 | Usage metering: `task.attempt` at claim; `task.execution_ms` only for attempts finished under a valid lease; no duration for lost attempts | Approved |
| D18 | ADR-006 §5's `SECURITY DEFINER` rule is widened to the reviewed functions in schema `dispatch`, enforced by an allow-list test | Approved |
| D19 | Dispatch generation is a per-task counter issued under the row lock | Approved |
| D20 | M2a task types are read-only only, enforced by `READ ONLY` transactions and the registry | Approved |
| D21 | Future write handlers need lock-first lease checks and a deferred constraint trigger that re-checks the lease at commit | Approved |
| D22 | A current-generation message delivered early is re-sent with its remaining delay | Approved |
| D23 | Execution-time denial claims first, then fails (`queued → running → failed`, attempt `denied`) | Approved |
| D24 | M1's permanent `larkova_rls_reader` → `larkova_migrator` membership is left unchanged and recorded as a known difference | Approved |
| D25 | Function ownership is transferred by a finalize step run by the bootstrap administrator, with no standing membership | Approved |
| D26 | Scheduler passes are all-or-nothing; no per-task exception handling | Approved |
| D27 | Revoke `PUBLIC` `TEMPORARY` on every other connectable database (revision 6) | **Superseded by D27′** (lacked authority and impact preflights) |
| D27′ | `PUBLIC` `TEMPORARY` is revoked only on non-application databases where needed, after authority preflights, verified in the same transaction, all-or-nothing (replaces D27) | Approved |
| D28 | A managed-privilege simulation (disposable PostgreSQL, non-superuser `CREATEROLE` admin) runs in CI and locally | Approved |
| D29 | P-INV: the bootstrap administrator's authority over every managed role is checked before any change and never assumed | Approved |
| D30 | READ COMMITTED is enforced for the scheduler, the trigger's dispatcher branches and the worker | Approved |
| D31 | Larkova requires a dedicated PostgreSQL cluster/instance; enforced by A10 | Approved |
| D32 | When database ACL authority is missing, the owner/provider applies the change; Larkova never changes database ownership | Approved |
| D33 | Impact is decided by actual privilege effect for every non-superuser login, the bootstrap administrator included | Approved |
| D34 | Scheduler privilege-source check: only owner-granted `PUBLIC` entries are removable; anything else fails closed | Approved (as clarified by D35) |
| D35 | On non-application databases only owner-granted `PUBLIC` `TEMPORARY` is removable; any `CREATE` source fails; no `CREATE` revoke | Approved |
| D36 | Acknowledgements are scoped to (role, database) with names and OIDs; A10 has its own list | Approved (with OIDs) |
| D37 | Impact prediction and measurement follow inherited and `SET ROLE` paths, never `has_database_privilege(login)` alone | Approved |
| D38 | Task read scope: managers and owners client-wide; editors own tasks only; **viewers have no task permissions in M2a (D38-A)**. Any future viewer task access is a separate, reviewed permission decision. | Approved (D38-A) |
| D39 | Narrow M1's `audit_logs` `INSERT` policy (`tenant_write`) from `PUBLIC` to `larkova_app` and `larkova_migrator`, so it does not also apply to the dispatcher (ADR-006 Amendment 3, A3.3) | Approved (principle and exact SQL: `ALTER POLICY tenant_write ON audit_logs TO larkova_app, larkova_migrator`; `tenant_read` unchanged). Regression tests 1–7 and assertion A11 required. Implementation still requires Stage authorization. |
