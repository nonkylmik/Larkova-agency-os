# Local secret files

This directory holds credentials that Docker Compose mounts into containers as secret files
(`/run/secrets/<name>`). **Everything here except this README is git-ignored**
(`secrets/*`, `!secrets/README.md` in `.gitignore`). Never commit, paste or log these files'
contents, and never copy a password into `.env`, a URL or a command-line argument (S1-D3).

The project owner creates the files locally (S1-D7). If a file is missing, Compose only
prints a warning and Docker Desktop creates an empty **directory** with that name; Redis's
start script and the API then refuse to start ("missing or not a regular file"). Delete any
such directory before creating the file.

| File | Used by | Purpose |
| --- | --- | --- |
| `redis_ratelimit_password` | `redis`, `api` | Password of the Redis ACL user `ratelimit` (M1 rate limiter) |
| `redis_broker_password` | `redis` (later: worker, Stage 3 API, Stage 5 scheduler) | Password of the Redis ACL user `broker` (task queue) |

## Format

Each file contains one password: 32-512 printable ASCII characters, no spaces. A single
trailing line ending is tolerated. The two passwords must be different. Generate each one
independently, for example in PowerShell from the repository root (prints nothing):

```powershell
New-Item -ItemType Directory -Force secrets | Out-Null
foreach ($n in 'redis_ratelimit_password','redis_broker_password') {
  $b = New-Object byte[] 32
  [System.Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($b)
  [IO.File]::WriteAllText("$PWD\secrets\$n", (($b | ForEach-Object { $_.ToString('x2') }) -join ''))
}
```

or in a POSIX shell: `openssl rand -hex 32 | tr -d '\r\n' > secrets/<name>` (once per file;
`\r` too, because Git Bash's `openssl` ends its output with CRLF).

Check without revealing anything: each file should be 64 bytes, and
`git check-ignore secrets/<name>` should print the path.

## How the files are used

- **Redis** (`infrastructure/docker/redis/start-redis.sh`): at start-up, validates both files and writes an ACL
  file containing only their SHA-256 hashes to a tmpfs (`/run/redis-acl`, directory `0700`,
  file `0600`, owner `redis`). The default user is disabled.
- **API**: reads `REDIS_RATELIMIT_PASSWORD_FILE` through `app.core.secrets.read_secret_file`,
  which fails closed and never includes file contents in its errors.
- **Task broker** (`app.workers.broker.create_task_broker`): reads `TASK_BROKER_PASSWORD_FILE`
  only when a broker is created. The API never does, and its container does not mount this
  secret (S1-D9).
- **Host-side tests** (running `pytest` outside Docker): set `REDIS_USERNAME=ratelimit`,
  `REDIS_RATELIMIT_PASSWORD_FILE=secrets/redis_ratelimit_password` and
  `TASK_BROKER_PASSWORD_FILE=secrets/redis_broker_password` in `.env` (relative paths are
  resolved against the repository root).

Rotating a password: replace the file, then `docker compose up -d --force-recreate redis api`.

**Docker Desktop on Windows:** bind-mounted secret files appear inside containers as mode
`0777` owned by root, whatever the host permissions, so any process in a container that mounts
a secret can read it. Mount each secret only into the services listed above.
