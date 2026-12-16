"""Check native RPC lifecycles on a dedicated loopback Atlas (run with bench_mock to stay 100% hardware-free)."""
import asyncio
import os
import sys
import uuid

from task import call


async def check(name):
    fields = {
        "classic": dict(x=1., y=2., yaw=0.),
        "vla": dict(prompt="pick", max_steps=2, timeout_s=10., execute=False),
        "vla_legacy": dict(prompt="pick", steps=2),
        "embodied": dict(instruction="test", peer_contract_id="", peer_provider_id=""),
        "fixed": dict(can_interface="", joint_index=2, lift_delta_deg=12., speed_pct=15, hold_s=1.),
    }
    for cancel in (False, True):
        if name == "vla":
            req = dict(fields[name])
        else:
            req = dict(task_id=uuid.uuid4().hex, mock_mode=True, timeout_s=10., **fields[name])
        start = await call(name, "start", req)
        if not start["accepted"]:
            raise RuntimeError(start)
        key = {"run_id": start["run_id"]}
        if cancel:
            response = await call(name, "cancel", key)
            if not response["accepted"]:
                raise RuntimeError(response)
        for _ in range(30):
            result = await call(name, "status", key)
            if result["state"] not in ("PENDING", "RUNNING", "CANCELING"):
                break
            await asyncio.sleep(.15)
        print(name, result["state"], result["detail"])
        if result["state"] != ("CANCELED" if cancel else "SUCCEEDED"):
            raise RuntimeError(result)


if __name__ == "__main__":
    if not os.getenv("ROBONIX_ATLAS", "").startswith("127.0.0.1:"):
        sys.exit("set ROBONIX_ATLAS to dedicated loopback test instance")
    for target in sys.argv[1:]:
        asyncio.run(check(target))
