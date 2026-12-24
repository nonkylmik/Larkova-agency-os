# Security operations

The security design is in [SECURITY_ARCHITECTURE.md](../architecture/SECURITY_ARCHITECTURE.md).

## Bootstrapping the first owner (operator procedure, ADR-004)

Run once per environment, by an operator with access to the server or container:

```bash
# Local Docker stack
docker compose exec api python -m app.cli bootstrap-owner \
  --org-name "Larkova" --email you@example.com --display-name "Your Name"
```

1. The command creates the organization, the owner account (no password) and the membership in
   one transaction, and records `org.bootstrap` in the audit log.
2. It **refuses** if an owner was already bootstrapped. It cannot create a second owner or take over an organization.
3. It prints a **one-time setup link** to your terminal only (never logged). Open it in a browser,
   choose your password, and you are signed in. The link works once and expires after 24 hours.
4. If the link expired before use:
   `docker compose exec api python -m app.cli issue-setup-link --email you@example.com`
   (only for accounts that have never set a password).

New members are added from **Settings → Members**. Their setup link is shown once to the admin, who
hands it over through a trusted channel. Setup links are never a password-reset mechanism.

## Gates

- **No real client data in staging until two-factor authentication is implemented and tested.**
- No live advertising accounts or external campaign execution until a staging environment exists.

## Reporting a vulnerability

Do not open a public issue. Contact the project owner directly and privately with a description,
reproduction steps and impact.

## Contributor checklist

- [ ] No secrets in code, tests, logs, commits or screenshots. `.env` stays local.
- [ ] New configuration in `.env.example` with development-only placeholder values.
- [ ] New routes are authenticated by default (route-coverage test); client routes go through `client_context`.
- [ ] New client-scoped tables: `organization_id` + `client_id`, composite FKs, RLS **enabled and forced**
      with a policy, and listed in `TENANT_TABLES` (the catalog test enforces this).
- [ ] Security context only via `bind_context` / `run_in_context`; never session-level `SET app.*`.
- [ ] Audit metadata keys allow-listed; never tokens, passwords or unnecessary personal data.
- [ ] Contract regenerated: `python -m app.openapi` and `npm run generate:api`.
- [ ] `pip-audit` / `npm audit` clean at high severity.
