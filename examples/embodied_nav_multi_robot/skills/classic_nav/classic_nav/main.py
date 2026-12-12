"""Native Robonix classic_nav provider."""
import os
from pathlib import Path
import sys

from classic_nav_mcp import (
    MapGoal_Request, MapGoal_Response,
    GetMapGoalStatus_Request, GetMapGoalStatus_Response,
    CancelMapGoal_Request, CancelMapGoal_Response,
)
from robonix_api import Ok, Skill

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts"))
from skill_jobs import Jobs


def create_skill():
    namespace = "robonix/skill/classic_nav"
    skill = Skill(id=os.getenv("ROBONIX_PROVIDER_ID") or "classic_nav", namespace=namespace)
    jobs = Jobs("classic_nav")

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

    @skill.mcp(namespace + "/navigate")
    async def navigate(req: MapGoal_Request) -> MapGoal_Response:
        """Navigate to a map pose in meters and radians using Nav2."""
        return MapGoal_Response(**jobs.start(req))

    @skill.mcp(namespace + "/navigate/status")
    async def status(req: GetMapGoalStatus_Request) -> GetMapGoalStatus_Response:
        """Get run status."""
        return GetMapGoalStatus_Response(**jobs.status(req.run_id))

    @skill.mcp(namespace + "/navigate/cancel")
    async def cancel(req: CancelMapGoal_Request) -> CancelMapGoal_Response:
        """Cancel a run."""
        return CancelMapGoal_Response(**jobs.cancel(req.run_id))

    return skill


if __name__ == "__main__":
    create_skill().run()
