"""Fail-closed reading of credentials from secret files (S1-D3, S1-D11).

Secrets are configured as *file paths* (``*_FILE`` settings), never as values. The
helper refuses anything unexpected, and its error messages name the setting and the
problem but never include any part of the file's contents.

The validation rules match ``infrastructure/docker/redis/start-redis.sh``, which hashes the
same files into the Redis ACL file, so both sides always agree on the password.
"""

from pathlib import Path

from pydantic import SecretStr

MIN_SECRET_LENGTH = 32
MAX_SECRET_LENGTH = 512
# A secret of MAX_SECRET_LENGTH characters plus an optional CRLF.
_MAX_FILE_BYTES = MAX_SECRET_LENGTH + 2


class SecretFileError(RuntimeError):
    """A secret file is missing, unreadable or malformed. Never carries its contents."""


def read_secret_file(path: Path, setting: str) -> SecretStr:
    """Read one password from ``path``.

    The file holds the password, optionally followed by a single line ending (LF or CRLF).
    It must be 32-512 printable ASCII characters with no whitespace.
    """
    try:
        if not path.is_file():
            raise SecretFileError(f"{setting}: secret file is missing or not a regular file")
        with path.open("rb") as handle:
            raw = handle.read(_MAX_FILE_BYTES + 1)
    except OSError as exc:
        raise SecretFileError(f"{setting}: secret file cannot be read") from exc
    if len(raw) > _MAX_FILE_BYTES:
        raise SecretFileError(f"{setting}: secret file is too large")
    raw = raw.removesuffix(b"\n").removesuffix(b"\r")
    if not raw:
        raise SecretFileError(f"{setting}: secret file is empty")
    if any(byte < 0x21 or byte > 0x7E for byte in raw):
        raise SecretFileError(
            f"{setting}: secret file contains whitespace or non-printable characters"
        )
    if len(raw) < MIN_SECRET_LENGTH:
        raise SecretFileError(f"{setting}: secret is shorter than {MIN_SECRET_LENGTH} characters")
    if len(raw) > MAX_SECRET_LENGTH:
        raise SecretFileError(f"{setting}: secret is longer than {MAX_SECRET_LENGTH} characters")
    return SecretStr(raw.decode("ascii"))
