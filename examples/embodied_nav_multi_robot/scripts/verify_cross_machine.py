#!/usr/bin/env python3
# SPDX-License-Identifier: MulanPSL-2.0
"""Cross-machine verification runner delegating to the async supervisor client."""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from supervisor import PEER_CONTRACT, run_supervised


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--instruction", default="cross-machine embodied navigation verification")
    parser.add_argument("--task-id", default="cross-verify-001")
    parser.add_argument("--live", action="store_true", help="Disable mock_mode and run live LightNav on Thor.")
    parser.add_argument("--timeout-s", type=float, default=180.0)
    parser.add_argument("--poll-s", type=float, default=1.0)
    parser.add_argument("--cancel-after-s", type=float, default=0.0)
    parser.add_argument("--consumer-id", default="verify_runner")
    parser.add_argument("--nav-provider-id", default="")
    parser.add_argument("--peer-contract", default=PEER_CONTRACT)
    parser.add_argument("--peer-provider-id", default="")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    return asyncio.run(
        run_supervised(
            consumer_id=args.consumer_id,
            nav_provider_id=args.nav_provider_id,
            peer_contract_id=args.peer_contract,
            peer_provider_id=args.peer_provider_id,
            instruction=args.instruction,
            task_id=args.task_id,
            live=args.live,
            timeout_s=args.timeout_s,
            poll_s=args.poll_s,
            cancel_after_s=args.cancel_after_s,
        )
    )


if __name__ == "__main__":
    raise SystemExit(main())
