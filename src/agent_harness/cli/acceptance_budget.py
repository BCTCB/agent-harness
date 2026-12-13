"""Apply an explicitly approved budget increase to the same durable ledger."""

import argparse
from pathlib import Path
import sys

from agent_harness.conversation.evaluation.acceptance import AcceptanceError, MAX_REQUEST_LIMIT, RequestLedger


def request_limit(value):
    try:
        maximum = int(value)
    except (TypeError, ValueError):
        raise argparse.ArgumentTypeError("request limit must be an integer") from None
    if not 1 <= maximum <= MAX_REQUEST_LIMIT:
        raise argparse.ArgumentTypeError(f"request limit must be between 1 and {MAX_REQUEST_LIMIT}")
    return maximum


def main(argv=None):
    parser = argparse.ArgumentParser(description="Record an approved cumulative request limit increase; no model requests.")
    parser.add_argument("--ledger", required=True)
    parser.add_argument("--new-maximum", type=request_limit, required=True)
    parser.add_argument("--authorization", required=True, help="Non-secret reference to the user's explicit approval.")
    args = parser.parse_args(argv)
    try:
        if not Path(args.ledger).is_file():
            raise AcceptanceError("existing_ledger_required")
        with RequestLedger(args.ledger, MAX_REQUEST_LIMIT).locked() as ledger:
            ledger.extend_limit(args.new_maximum, authorization=args.authorization)
            print(f"Cumulative limit: {ledger.data['maximum']}; requests already used: {len(ledger.data['requests'])}.")
        return 0
    except AcceptanceError as error:
        print(error.code, file=sys.stderr)
        return 2
    except OSError:
        print("budget_storage_failed", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
