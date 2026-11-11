# Security

The security design is in [SECURITY_ARCHITECTURE.md](../architecture/SECURITY_ARCHITECTURE.md).
This folder holds operational security material as it is created (threat models, review
checklists, incident response).

## Reporting a vulnerability

Do not open a public issue. Contact the project owner directly and privately with a
description, reproduction steps and impact.

## Contributor checklist

- [ ] No secrets in code, tests, logs, commits or screenshots. `.env` stays local.
- [ ] New configuration added to `.env.example` with development-only placeholder values.
- [ ] Inputs validated with Pydantic; outputs never include stack traces, hosts or credentials.
- [ ] New endpoints authenticated and authorised by default (from M1).
- [ ] Client-scoped data always filtered by client context (from M1).
- [ ] New dependencies justified; `pip-audit` / `npm audit` clean at high severity.
- [ ] AI tools declare a risk class; external-effect tools require approval (from M2c).
