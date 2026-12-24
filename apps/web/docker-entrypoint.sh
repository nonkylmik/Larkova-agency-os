#!/bin/sh
# Development entrypoint for the web container.
#
# node_modules lives in an anonymous Docker volume, which survives image rebuilds. Without
# this check, dependencies added to package-lock.json would never reach the running
# container. The image records the lockfile checksum it was installed from; reinstall
# whenever the bind-mounted lockfile no longer matches.
set -e

if ! sha256sum -c node_modules/.lock-sha256 >/dev/null 2>&1; then
  echo "package-lock.json changed since node_modules was installed: running npm ci"
  npm ci --no-audit --no-fund
  sha256sum package-lock.json > node_modules/.lock-sha256
fi

exec npm run dev -- --host 0.0.0.0
