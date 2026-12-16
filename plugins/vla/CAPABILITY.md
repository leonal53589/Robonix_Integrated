---
description: Unified dual-arm AgileX PiPER VLA manipulation skill supporting mock, Partner B Linux OpenPI/APXinf, and Partner A Windows ACT backends.
---

# Unified VLA Skill (`robonix/skill/vla`)

Runs closed-loop Vision-Language-Action (VLA) policies on dual-arm AgileX PiPER setups (both fixed workstation arms and the mobile Thor robot) behind a single Robonix contract.

## Orthogonal Architecture (`RobotRuntime × PolicyClient`)

The VLA skill decouples hardware/OS runtimes from System 1 policy protocols so any policy can run on any supported runtime without combinatorial adapter sprawl:

- **Runtimes (`vla_skill/runtimes/`)**: `linux` (SocketCAN + RealSense via `modules/SongLing_Arm/piperx_toolkit`), `windows` (`candle` CAN via `modules/SongLing_Arm/deploy/windows`), `mock` (zero-hardware CI).
- **Policies (`vla_skill/policies/`)**: `openpi` (π0.5 JAX or APXinf engine in `modules/SongLing_Arm/policies/openpi`), `act` (`modules/SongLing_Arm/policies/act`), `mock`, plus dynamic registration for future System 1 policies (e.g. `rua`, `wam`).
- **Legacy Preset Aliases**: `partner_b_linux_apxinf` (`linux × openpi`), `partner_a_win_act` (`windows × act`), `mock`.

## Tools

### `run` — `robonix/skill/vla/run`
Starts an asynchronous VLA manipulation rollout. Executor polls `robonix/skill/vla/run/status` until a terminal state (`SUCCEEDED`, `FAILED`, `CANCELED`, or `TIMEOUT`) and propagates cancellation to `robonix/skill/vla/run/cancel`.

- `prompt` (`string`, required): Natural-language manipulation instruction.
- `max_steps` (`int32`, optional): Maximum control steps (`<= 0` uses deployment default).
- `timeout_s` (`float64`, optional): Maximum rollout duration in seconds (`<= 0` uses deployment default).
- `execute` (`bool`, optional): Request physical arm actuation. Physical motion is permitted ONLY when both deployment `allow_execute=true` and `execute=true`.
