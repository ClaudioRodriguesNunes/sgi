from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys


PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from backend.app.services.account_reconciliation import (  # noqa: E402
    ReconciliationError,
    apply_plan,
    approve_plan,
    build_dry_run_plan,
    load_isolated_target_authorization,
    load_plan,
    rollback_plan,
    verify_plan_result,
    write_plan,
)
from backend.app.infrastructure.settings import get_database_dsn  # noqa: E402


def _dsn() -> str:
    return get_database_dsn()


def main() -> int:
    parser = argparse.ArgumentParser(description="SGI P08 local account reconciliation")
    subparsers = parser.add_subparsers(dest="command", required=True)

    diagnose = subparsers.add_parser("diagnose", help="read-only inventory and dry-run")
    diagnose.add_argument("--output", required=True, type=Path)
    diagnose.add_argument("--environment", default="local-isolated")
    diagnose.add_argument("--schema", default="public")
    diagnose.add_argument("--target-label", default="local-isolated-synthetic")
    diagnose.add_argument("--authorization-file", required=True, type=Path)

    approve = subparsers.add_parser("approve", help="attach explicit human approval")
    approve.add_argument("--plan", required=True, type=Path)
    approve.add_argument("--output", required=True, type=Path)
    approve.add_argument("--approved-by", required=True)
    approve.add_argument("--approval-reference", required=True)

    apply = subparsers.add_parser("apply", help="apply an approved plan")
    apply.add_argument("--plan", required=True, type=Path)
    apply.add_argument("--operator-id", required=True)
    apply.add_argument("--environment", default="local-isolated")
    apply.add_argument("--authorization-file", required=True, type=Path)

    rollback = subparsers.add_parser("rollback", help="reverse one application")
    rollback.add_argument("--plan", required=True, type=Path)
    rollback.add_argument("--operator-id", required=True)
    rollback.add_argument("--environment", default="local-isolated")
    rollback.add_argument("--authorization-file", required=True, type=Path)

    verify = subparsers.add_parser("verify", help="read-only postcondition check")
    verify.add_argument("--plan", required=True, type=Path)
    verify.add_argument("--environment", default="local-isolated")
    verify.add_argument("--authorization-file", required=True, type=Path)

    args = parser.parse_args()
    try:
        if args.command == "diagnose":
            authorization = load_isolated_target_authorization(args.authorization_file)
            plan = build_dry_run_plan(
                _dsn(),
                environment=args.environment,
                schema=args.schema,
                target_label=args.target_label,
                authorization=authorization,
            )
            write_plan(plan, args.output)
            print(json.dumps({"status": "PLAN_WRITTEN", "plan_id": plan["plan_id"], "path": str(args.output)}))
            return 0
        plan = load_plan(args.plan)
        if args.command == "approve":
            updated = approve_plan(
                plan,
                approved_by=args.approved_by,
                approval_reference=args.approval_reference,
            )
            write_plan(updated, args.output)
            print(json.dumps({"status": "APPROVED", "plan_id": updated["plan_id"], "plan_sha256": updated["plan_sha256"], "path": str(args.output)}))
            return 0
        if args.command == "apply":
            result = apply_plan(
                _dsn(),
                plan,
                environment=args.environment,
                operator_id=args.operator_id,
                authorization=load_isolated_target_authorization(args.authorization_file),
            )
        elif args.command == "rollback":
            result = rollback_plan(
                _dsn(),
                plan,
                environment=args.environment,
                operator_id=args.operator_id,
                authorization=load_isolated_target_authorization(args.authorization_file),
            )
        else:
            result = verify_plan_result(
                _dsn(),
                plan,
                environment=args.environment,
                authorization=load_isolated_target_authorization(args.authorization_file),
            )
        print(json.dumps(result, ensure_ascii=False, sort_keys=True))
        return 0
    except ReconciliationError as exc:
        print(json.dumps({"status": "REFUSED", "error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 20


if __name__ == "__main__":
    raise SystemExit(main())
