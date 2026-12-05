from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys


PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from backend.app.infrastructure.settings import get_database_dsn  # noqa: E402
from backend.migrations.schema_guard import inspect_schema  # noqa: E402


EXIT_BY_STATE = {
    "EMPTY": 0,
    "MANAGED": 0,
    "V0_EQUIVALENT": 10,
    "PARTIAL": 20,
    "DIVERGENT": 20,
    "UNKNOWN": 20,
}


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Read-only, fail-closed SGI schema preflight."
    )
    parser.add_argument(
        "--schema",
        default=os.getenv("SGI_DATABASE_SCHEMA", "public"),
        help="Target PostgreSQL schema; defaults to SGI_DATABASE_SCHEMA or public.",
    )
    args = parser.parse_args()
    try:
        result = inspect_schema(get_database_dsn(), schema=args.schema)
    except Exception as exc:
        print(
            json.dumps(
                {
                    "state": "PREFLIGHT_ERROR",
                    "action": "REFUSE_WITHOUT_MUTATION",
                    "error_type": type(exc).__name__,
                    "message": "Schema preflight failed; connection details were redacted.",
                },
                ensure_ascii=False,
                sort_keys=True,
            ),
            file=sys.stderr,
        )
        return 30
    print(json.dumps(result.as_safe_dict(), ensure_ascii=False, sort_keys=True))
    return EXIT_BY_STATE[result.state]


if __name__ == "__main__":
    raise SystemExit(main())
