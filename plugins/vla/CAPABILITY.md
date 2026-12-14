---
description: Unified dual-arm AgileX PiPER VLA manipulation skill supporting mock, Partner B Linux OpenPI/APXinf, and Partner A Windows ACT backends.
---

# Unified VLA Skill (`robonix/skill/vla`)

Runs closed-loop Vision-Language-Action (VLA) policies on dual-arm AgileX PiPER setups (both fixed workstation arms and the mobile Thor robot) behind a single Robonix contract.

## Adapters

- `mock`: Zero-hardware dry-run/simulation backend.
- `partner_b_linux_apxinf`: Linux SocketCAN + RealSense + OpenPI/APXinf WebSocket policy server (`modules/SongLing_Arm/data-collecting`).
- `partner_a_win_act`: Windows `candle` CAN + OpenCV + ACT / Windows policy server (`modules/SongLing_Arm/act` & `windows_policy_control.py`).

## Tools

### `run` — `robonix/skill/vla/run`
Starts an asynchronous VLA manipulation rollout. Executor polls `robonix/skill/vla/run/status` until a terminal state (`SUCCEEDED`, `FAILED`, `CANCELED`, or `TIMEOUT`) and propagates cancellation to `robonix/skill/vla/run/cancel`.

- `prompt` (`string`, required): Natural-language manipulation instruction.
- `max_steps` (`int32`, optional): Maximum control steps (`<= 0` uses deployment default).
- `timeout_s` (`float64`, optional): Maximum rollout duration in seconds (`<= 0` uses deployment default).
- `execute` (`bool`, optional): Request physical arm actuation. Physical motion is permitted ONLY when both deployment `allow_execute=true` and `execute=true`.
