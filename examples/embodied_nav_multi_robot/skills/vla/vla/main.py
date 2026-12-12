"""Native Robonix vla provider."""
import os
from pathlib import Path
import sys

from vla_mcp import (
    InferActions_Request, InferActions_Response,
    GetInferActionsStatus_Request, GetInferActionsStatus_Response,
    CancelInferActions_Request, CancelInferActions_Response,
)
from robonix_api import Ok, Skill

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts"))
from skill_jobs import Jobs


def create_skill():
    namespace = "robonix/skill/vla"
    skill = Skill(id=os.getenv("ROBONIX_PROVIDER_ID") or "vla", namespace=namespace)
    jobs = Jobs("vla")

    @skill.on_init
    def init(cfg):
        jobs.config.update(cfg)
        # Direct MCP clients can inspect/simulate without an Executor lease.
        jobs.initialize()
        return Ok()

    @skill.on_activate
    def activate():
        jobs.activate()
        return Ok()

    @skill.on_deactivate
    def deactivate():
        jobs.stop()
        return Ok()

    @skill.on_shutdown
    def shutdown():
        jobs.stop()
        return Ok()

    @skill.mcp(namespace + "/infer")
    async def infer(req: InferActions_Request) -> InferActions_Response:
        """Query an OpenPI policy with dual-arm observations for a bounded number of steps."""
        return InferActions_Response(**jobs.start(req))

    @skill.mcp(namespace + "/infer/status")
    async def status(req: GetInferActionsStatus_Request) -> GetInferActionsStatus_Response:
        """Get run status."""
        return GetInferActionsStatus_Response(**jobs.status(req.run_id))

    @skill.mcp(namespace + "/infer/cancel")
    async def cancel(req: CancelInferActions_Request) -> CancelInferActions_Response:
        """Cancel a run."""
        return CancelInferActions_Response(**jobs.cancel(req.run_id))

    return skill


if __name__ == "__main__":
    create_skill().run()
