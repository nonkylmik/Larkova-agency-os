"""Export the OpenAPI contract without a running server or database (ADR-007).

python -m app.openapi            # write docs/api/openapi.json
python -m app.openapi --check    # exit 1 if the committed file is out of date
"""

import argparse
import json
import sys
from pathlib import Path

from app.core.config import Settings
from app.main import create_app

_PARENTS = Path(__file__).resolve().parents  # app, api, apps, <repo root>
DEFAULT_OUTPUT = _PARENTS[3] / "docs" / "api" / "openapi.json" if len(_PARENTS) > 3 else None


def render() -> str:
    # Inert settings: building the schema never connects anywhere.
    settings = Settings(  # type: ignore[call-arg]
        _env_file=None,
        app_env="development",
        postgres_app_password="schema-export-only",  # noqa: S106 - never used to connect
    )
    schema = create_app(settings).openapi()
    return json.dumps(schema, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.openapi")
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--check", action="store_true", help="fail if the file is out of date")
    args = parser.parse_args(argv)
    if args.output is None:
        parser.error("--output is required outside the repository layout")

    rendered = render()
    if args.check:
        current = args.output.read_text(encoding="utf-8") if args.output.exists() else ""
        if current != rendered:
            print(f"{args.output} is out of date: run `python -m app.openapi`", file=sys.stderr)
            return 1
        print("OpenAPI contract is up to date")
        return 0
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(rendered, encoding="utf-8", newline="\n")
    print(f"Wrote {args.output}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
