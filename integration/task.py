"""Submit, inspect or cancel one native skill through Atlas and MCP."""
import argparse
import asyncio
import json
from pathlib import Path
import sys
import uuid

ROOT = Path(__file__).resolve().parents[1]
SKILLS = ROOT / "examples/embodied_nav_multi_robot/skills"
sys.path[:0] = [str(ROOT / "pylib/robonix-api"), str(SKILLS / "embodied_nav")]
from embodied_nav.peer_handoff import call_mcp_capability

PATHS = {"classic": "classic_nav/navigate", "vla": "vla/run", "vla_legacy": "vla/infer",
         "fixed": "piper_arm/lift", "embodied": "embodied_nav/navigate"}


async def call(name, action, args):
    contract = "robonix/skill/" + PATHS[name]
    if action != "start":
        contract += "/" + action
    _, _, result = await call_mcp_capability(consumer_id="integration_cli",
                                             contract_id=contract, arguments=args)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("name", choices=PATHS)
    parser.add_argument("action", choices=["start", "status", "cancel"])
    parser.add_argument("--run-id")
    parser.add_argument("--text")
    parser.add_argument("--pose", type=float, nargs=3, metavar=("X", "Y", "YAW"))
    parser.add_argument("--steps", type=int, default=1)
    parser.add_argument("--timeout", type=float, default=30.)
    parser.add_argument("--execute", action="store_true", help="request physical actuation for vla/run (requires allow_execute=true)")
    parser.add_argument("--policy", action="store_true", help="use loopback policy with synthetic input (legacy vla_legacy)")
    args = parser.parse_args()
    if args.policy and (args.name != "vla_legacy" or args.action != "start"):
        parser.error("--policy only applies to vla_legacy start (for vla/run configure policy_mode in configs/robots/*.yaml)")
    if args.action == "start":
        if args.name == "vla":
            if not args.text:
                parser.error("provide --text")
            payload = dict(
                prompt=args.text,
                max_steps=args.steps,
                timeout_s=args.timeout,
                execute=bool(args.execute),
            )
        else:
            payload = dict(task_id=uuid.uuid4().hex, mock_mode=not args.policy, timeout_s=args.timeout)
            if args.name == "classic":
                if not args.pose:
                    parser.error("provide --pose X Y YAW")
                payload.update(zip(("x", "y", "yaw"), args.pose))
            elif args.name == "fixed":
                payload.update(can_interface="", joint_index=2, lift_delta_deg=12., speed_pct=15, hold_s=1.)
            elif not args.text:
                parser.error("provide --text")
            elif args.name == "vla_legacy":
                payload.update(prompt=args.text, steps=args.steps)
            else:
                payload.update(instruction=args.text, peer_contract_id="", peer_provider_id="")
    else:
        if not args.run_id:
            parser.error("provide --run-id")
        payload = {"run_id": args.run_id}
    result = asyncio.run(call(args.name, args.action, payload))
    print(json.dumps(result, ensure_ascii=False))
    if not result.get("accepted", result.get("known", True)):
        sys.exit(1)


if __name__ == "__main__":
    main()
