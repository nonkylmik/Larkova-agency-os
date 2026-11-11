# CLAUDE.md

All project rules live in **AGENTS.md** and are mandatory for Claude Code. It is imported here
so there is exactly one source of truth:

@AGENTS.md

## Non-negotiables (restated for emphasis)

- Never commit to `main`, merge, push, or deploy without explicit owner approval.
- Never expose credentials. Never fabricate test results, data or functionality.
- Stay inside the current milestone (see `docs/ROADMAP.md`); ask before going beyond it.
- Never change an architectural decision silently; write or supersede an ADR.
- End every task with: modified files, tests executed with real results, incomplete items.

## Environment notes for Claude Code

- The owner's machine is **Windows** with Docker Desktop. Use `127.0.0.1` rather than
  `localhost` for host-side connections to containers: `localhost` resolves to IPv6 first
  and the containers listen on IPv4 only, which causes slow timeouts.
- Windows Smart App Control may block a freshly installed native Python extension (e.g.
  asyncpg) on first load. If a host-side test fails with "Application Control policy has
  blocked this file", run the tests inside the container
  (`docker compose exec api pytest`) instead of changing system security settings.
- Docker Compose is the canonical runtime (ADR-002). Backend: `uv`; frontend: `npm`.
