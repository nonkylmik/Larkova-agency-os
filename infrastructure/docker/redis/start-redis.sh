#!/bin/sh
# Start Redis with access-control users whose passwords come only from secret files
# (ADR-008, D13, S1-D3).
#
# Runs as root inside the official redis image, before the image's own entrypoint drops
# privileges to the `redis` user:
#   1. reads /run/secrets/redis_ratelimit_password and /run/secrets/redis_broker_password,
#   2. validates them (same rules as app.core.secrets.read_secret_file),
#   3. writes the ACL file to a tmpfs (directory 0700, file 0600, owned by redis) with
#      SHA-256 password hashes only, never the passwords themselves,
#   4. execs redis-server with --aclfile.
#
# No password is ever placed in an environment variable, a process argument or a log line.
# The rules themselves live in users.acl.template next to this script.
set -eu

SECRETS_DIR="${REDIS_SECRETS_DIR:-/run/secrets}"
TEMPLATE="$(dirname "$0")/users.acl.template"
ACL_DIR="${REDIS_ACL_DIR:-/run/redis-acl}"
ACL_FILE="$ACL_DIR/users.acl"

fail() {
	echo "start-redis: $*" >&2
	exit 1
}

# Print the SHA-256 of a validated secret file's password. The password is only ever held
# in a shell variable and piped through the shell's printf builtin.
password_sha256() {
	file="$SECRETS_DIR/$1"
	[ -f "$file" ] || fail "secret file '$1' is missing or not a regular file"
	[ -r "$file" ] || fail "secret file '$1' is not readable"
	size=$(wc -c <"$file")
	[ "$size" -le 514 ] || fail "secret file '$1' is too large"
	# Command substitution strips trailing newlines; strip one trailing carriage return too.
	pw=$(cat "$file")
	pw=${pw%"$(printf '\r')"}
	[ -n "$pw" ] || fail "secret file '$1' is empty"
	[ "${#pw}" -ge 32 ] || fail "secret file '$1' is shorter than 32 characters"
	[ "${#pw}" -le 512 ] || fail "secret file '$1' is longer than 512 characters"
	case "$pw" in
	*[!!-~]*) fail "secret file '$1' contains whitespace or non-printable characters" ;;
	esac
	printf '%s' "$pw" | sha256sum | cut -d' ' -f1
	unset pw
}

[ -f "$TEMPLATE" ] || fail "ACL template not found"

ratelimit_hash=$(password_sha256 redis_ratelimit_password)
broker_hash=$(password_sha256 redis_broker_password)
[ "$ratelimit_hash" != "$broker_hash" ] || fail "the ratelimit and broker passwords must differ"

mkdir -p "$ACL_DIR"
umask 077
sed -e "s/@RATELIMIT_PASSWORD_SHA256@/$ratelimit_hash/" \
	-e "s/@BROKER_PASSWORD_SHA256@/$broker_hash/" \
	"$TEMPLATE" >"$ACL_FILE.tmp"
grep -q '@[A-Z_]*@' "$ACL_FILE.tmp" && fail "unreplaced placeholder in the ACL template"
mv "$ACL_FILE.tmp" "$ACL_FILE"
chown redis:redis "$ACL_DIR" "$ACL_FILE"
chmod 0700 "$ACL_DIR"
chmod 0600 "$ACL_FILE"
unset ratelimit_hash broker_hash

# Redis holds only reconstructible data (rate-limit counters, job pointers): no persistence.
exec docker-entrypoint.sh redis-server --aclfile "$ACL_FILE" --save "" --appendonly no
