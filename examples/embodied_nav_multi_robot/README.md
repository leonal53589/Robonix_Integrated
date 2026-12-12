# Embodied Navigation Multi-Robot Handoff & Supervision Example

This example wraps Thor's LightNav console API (`http://127.0.0.1:8090`) as an
asynchronous Robonix `Skill` (`robonix/skill/embodied_nav/navigate` plus
`/status` and `/cancel`) and provides both:

1. **Thor full-stack deployment (`deploy/thor/robonix_manifest.yaml`)**: boots
   `robonix-atlas`, `robonix-soma`, `robonix-executor`, and `embodied_nav` on
   Thor using `rbnx boot` (with `embodied_nav` remaining `INACTIVE` until
   activated or dispatched).
2. **Laptop Supervisor & Peer Receiver**: monitors live navigation progress
   (`pose`, `travel_m`, `speed_mps`, `front_obstacle_x_m`), dispatches
   real-time per-skill cancellation (`/api/stop`), orchestrates RTDL plans via
   Thor `robonix-executor`, and receives completion handoffs in `peer_receiver`.

## Architecture & Contracts

- **Robot A (`skills/embodied_nav`, Thor `100.107.12.25`)**
  - `robonix/skill/embodied_nav/navigate`: validate readiness and start async
    LightNav navigation (`run_id`).
  - `robonix/skill/embodied_nav/navigate/status`: query Executor-compatible
    `state` (`RUNNING` / `SUCCEEDED` / `FAILED` / `CANCELED` / `TIMEOUT`) and
    live telemetry.
  - `robonix/skill/embodied_nav/navigate/cancel`: halt an active run
    immediately via `POST /api/stop`.
- **Supervisor & Peer (`scripts/supervisor.py`, `skills/peer_receiver`, Laptop `100.93.126.50`)**
  - `robonix/skill/peer_receiver/notify_arrival`: optional completion handoff
    persisted to `rbnx-build/data/arrivals.jsonl`.
  - `scripts/supervisor.py`: CLI supporting `status`, `run`, `cancel`,
    `rtdl-run`, `rtdl-cancel`, and `rtdl-list`.

## Quick Usage (Recommended 2-Command Web Workflow)

1. Rebuild `skills/embodied_nav` on Thor (`rbnx build -p ...`) after contract/code changes.
2. On Thor (single command starting optional `:8090` console + `rbnx boot`):
   ```bash
   bash /home/iml1/robonix/examples/embodied_nav_multi_robot/deploy/thor/start_all.sh
   ```
3. On Laptop (single command starting `peer_receiver` + Web Console at `http://127.0.0.1:8099`):
   ```bash
   bash /home/leona/WorkingSpace/VLA/project/robonix/examples/embodied_nav_multi_robot/scripts/start_web_console.sh
   ```
4. Open `http://127.0.0.1:8099` in your browser to monitor Atlas/Executor/Thor/Peer status, dispatch Mock or Live tasks via MCP or RTDL, inspect arrival acknowledgements, and cancel in-flight skills cleanly. (CLI [`supervisor.py`](scripts/supervisor.py) remains available for headless scripting.)
