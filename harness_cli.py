"""Thin backward-compatible CLI shim delegating to canonical se_loop.engine."""

from __future__ import annotations

import argparse
import json
import os
import pathlib

from se_loop.engine import check_ticket, list_tickets, prepare_ticket
from se_loop.gates import verify_tests_executed_nonzero  # noqa: F401

LAB_ROOT = pathlib.Path(__file__).resolve().parent
_DEFAULT_REPO = LAB_ROOT / "target_dist_repo"


def main() -> None:
    parser = argparse.ArgumentParser(description="Backward-compatible wrapper for se-loop CLI")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_prep = sub.add_parser("prepare")
    p_prep.add_argument("--bundle", required=True, type=pathlib.Path)
    p_prep.add_argument("--spec-id", required=True)
    p_prep.add_argument("--repo", default=_DEFAULT_REPO, type=pathlib.Path)
    p_prep.add_argument("--max-rounds", default=3, type=int)

    p_chk = sub.add_parser("check")
    p_chk.add_argument("--spec-id", required=True)
    p_chk.add_argument("--repo", default=_DEFAULT_REPO, type=pathlib.Path)

    p_st = sub.add_parser("status")
    p_st.add_argument("--spec-id", default=None)
    p_st.add_argument("--repo", default=_DEFAULT_REPO, type=pathlib.Path)

    args = parser.parse_args()
    if args.cmd == "prepare":
        out = prepare_ticket(
            args.bundle,
            args.spec_id,
            args.repo,
            max_rounds=args.max_rounds,
            hmac_key=os.getenv("DIST_EVIDENCE_HMAC_KEY") or None,
        )
    elif args.cmd == "check":
        out = check_ticket(args.spec_id, args.repo)
    else:
        out = list_tickets(args.repo, spec_id=args.spec_id)
    print(json.dumps(out, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
