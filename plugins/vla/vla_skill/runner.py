"""Thread-safe asynchronous VLA execution state machine for `robonix/skill/vla`."""

from __future__ import annotations

import inspect
import logging
import math
import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable

import numpy as np

from .adapters import PolicyBackendAdapter, select_adapter
from .adapters.base import (
    default_images,
    default_state,
    predict_with_policy,
    read_observation,
    split_bimanual_action,
)
from .config import VlaSkillConfig, ensure_songling_paths

log = logging.getLogger("vla_skill.runner")

REQUIRED_SDK_ENV_METHODS = (
    "guard_can_accept_motion",
    "check_cameras_healthy",
    "validate_action",
    "enable_arms",
    "safe_stop",
    "step",
    "close",
)


def _fallback_validate_server_contract(
    metadata: dict[str, Any] | None,
    *,
    execute: bool,
    gripper_unit: str,
    action_dim: int,
    action_mode: str,
    observation_format: str,
    chunk_size: int,
    prompt: str = "",
    strict_contract: bool = False,
) -> None:
    if not metadata:
        if execute:
            raise ValueError("实机执行模式下服务端返回了空 metadata，无法核验夹爪/关节单位与动作契约，拒绝启动")
        return
    server_unit = metadata.get("gripper_unit")
    if server_unit is not None:
        if server_unit not in ("norm", "meter"):
            raise ValueError(f"服务端声明了未知的 gripper_unit={server_unit!r}")
        if server_unit != gripper_unit:
            raise ValueError(
                f"夹爪单位不匹配：服务端要求 gripper_unit={server_unit!r}，当前配置为 {gripper_unit!r}"
            )
    elif execute:
        raise ValueError("实机执行模式下服务端 metadata 缺少 gripper_unit，拒绝启动")
    server_joint_unit = metadata.get("joint_unit")
    if server_joint_unit is not None and server_joint_unit != "radian":
        raise ValueError(f"关节单位不匹配：期望 'radian'，服务端声明为 {server_joint_unit!r}")
    server_action_dim = metadata.get("action_dim")
    if server_action_dim is not None:
        if isinstance(server_action_dim, bool) or not isinstance(server_action_dim, int) or server_action_dim <= 0:
            raise ValueError(f"服务端声明了非法的 action_dim={server_action_dim!r}")
        if server_action_dim != action_dim:
            raise ValueError(
                f"动作维度不匹配：服务端声明 action_dim={server_action_dim}，当前配置为 {action_dim}"
            )
    server_mode = metadata.get("action_mode")
    if server_mode is not None:
        if not isinstance(server_mode, str) or not server_mode:
            raise ValueError(f"服务端声明了非法的 action_mode={server_mode!r}")
        if server_mode != action_mode:
            raise ValueError(
                f"动作模式不匹配：服务端声明 action_mode={server_mode!r}，当前配置为 {action_mode!r}"
            )
    server_obs_fmt = metadata.get("observation_format")
    if server_obs_fmt is not None:
        if not isinstance(server_obs_fmt, str) or not server_obs_fmt:
            raise ValueError(f"服务端声明了非法的 observation_format={server_obs_fmt!r}")
        if server_obs_fmt != observation_format:
            raise ValueError(
                f"观测格式不匹配：服务端要求 observation_format={server_obs_fmt!r}，当前配置为 {observation_format!r}"
            )
    server_horizon = metadata.get("action_horizon")
    if server_horizon is not None:
        if isinstance(server_horizon, bool) or not isinstance(server_horizon, int) or server_horizon <= 0:
            raise ValueError(f"服务端声明了非法的 action_horizon={server_horizon!r}")
        if chunk_size > server_horizon:
            raise ValueError(
                f"chunk_size ({chunk_size}) 超过服务端模型 action_horizon ({server_horizon})"
            )
    if execute and strict_contract:
        required_keys = ("gripper_unit", "joint_unit", "action_dim", "action_mode", "observation_format", "action_horizon")
        missing = [k for k in required_keys if metadata.get(k) is None]
        if missing:
            raise ValueError(f"实机严格契约校验失败：服务端 metadata 缺少必需字段 {missing}，拒绝启动")
    if metadata.get("engine") == "apxinf":
        if not str(prompt or "").strip() and not bool(metadata.get("has_default_prompt")):
            raise ValueError("APXinf 服务端未配置 --default-prompt 且客户端 prompt 为空")


def _fallback_check_start_joint_diff(
    obs: dict[str, np.ndarray],
    split_action: dict[str, np.ndarray | None],
    *,
    execute: bool,
    action_mode: str,
    max_start_joint_diff_rad: float,
) -> float:
    if action_mode != "absolute_joint":
        return 0.0
    diffs: list[float] = []
    for side in ("left", "right"):
        pred = split_action.get(side)
        if pred is None:
            continue
        key = f"{side}_joint_pos"
        if key not in obs:
            raise ValueError(f"当前观测缺少 {key}，无法核验首步关节偏差")
        cur = np.asarray(obs[key], dtype=np.float32).reshape(-1)
        pred_arr = np.asarray(pred, dtype=np.float32).reshape(-1)
        diffs.append(float(np.max(np.abs(pred_arr[:6] - cur[:6]))))
    max_diff = max(diffs) if diffs else 0.0
    if execute and max_start_joint_diff_rad > 0 and max_diff > max_start_joint_diff_rad:
        raise RuntimeError(
            f"首步预测关节目标与当前位姿偏差过大：{max_diff:.3f} rad ({math.degrees(max_diff):.1f}°) "
            f"> 阈值 {max_start_joint_diff_rad:.3f} rad，拒绝使能双臂！"
        )
    return max_diff


def _resolve_preflight_helpers(backend: str):
    """优先加载 SongLing_Arm 共享 preflight 与微步插值真源；实机模式下缺失则拒绝启动。"""
    try:
        ensure_songling_paths()
        from piperx_toolkit.deploy.policy_runner import execute_action_with_interpolation_ex
        from piperx_toolkit.deploy.preflight import (
            check_start_joint_diff,
            validate_server_contract,
        )

        return validate_server_contract, check_start_joint_diff, execute_action_with_interpolation_ex
    except ImportError as exc:
        if backend == "sdk":
            raise RuntimeError(
                f"实机模式（backend='sdk'）无法加载共享安全检查模块 piperx_toolkit.deploy.preflight: {exc}"
            ) from exc
        return _fallback_validate_server_contract, _fallback_check_start_joint_diff, _fallback_execute_with_interpolation_ex


def _fallback_execute_with_interpolation_ex(
    env: Any,
    action: dict[str, np.ndarray | None],
    *,
    obs: dict[str, np.ndarray],
    previous_action: dict[str, np.ndarray | None] | None,
    action_mode: str,
    step_dt: float,
    interp_substeps: int = 1,
    cancel_check_fn: Callable[[], bool] | None = None,
    cancel_wait_fn: Callable[[float], bool] | None = None,
    pre_substep_guard: Callable[[], None] | None = None,
    step_deadline: float | None = None,
    task_deadline: float | None = None,
    max_joint_delta_rad: float | None = None,
    max_gripper_delta: float | None = None,
    gripper_min: float = 0.0,
    gripper_max: float | None = None,
) -> str:
    """无 piperx_toolkit 的离线 mock 回退执行器（保持与共享真源一致的取消/超时/守卫语义）。"""
    del obs, previous_action, step_dt, interp_substeps, cancel_wait_fn, step_deadline
    del max_joint_delta_rad, max_gripper_delta, gripper_min, gripper_max
    if cancel_check_fn is not None and cancel_check_fn():
        return "canceled"
    if task_deadline is not None and time.monotonic() >= float(task_deadline):
        return "timeout"
    if pre_substep_guard is not None:
        pre_substep_guard()
        if cancel_check_fn is not None and cancel_check_fn():
            return "canceled"
        if task_deadline is not None and time.monotonic() >= float(task_deadline):
            return "timeout"
    env.step(action, action_mode=action_mode, return_observation=False)
    if cancel_check_fn is not None and cancel_check_fn():
        return "canceled"
    if task_deadline is not None and time.monotonic() >= float(task_deadline):
        return "timeout"
    return "completed"


def _call_policy_factory(
    factory: Callable[..., Any],
    config: VlaSkillConfig,
    prompt: str,
    *,
    execute: bool,
) -> Any:
    try:
        sig = inspect.signature(factory)
    except (TypeError, ValueError):
        return factory(config, prompt)
    params = sig.parameters
    if "execute" in params or any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()):
        return factory(config, prompt, execute=execute)
    return factory(config, prompt)


@dataclass
class RunRecord:
    """Single asynchronous VLA run record (status aligned with Robonix Executor)."""

    run_id: str
    prompt: str
    max_steps: int
    timeout_s: float
    execute: bool
    adapter: str = "mock"
    state: str = "PENDING"
    detail: str = ""
    steps_done: int = 0
    overrun_count: int = 0
    started_at: float = field(default_factory=time.monotonic)
    finished_at: float | None = None


class VlaRunManager:
    """Thread-safe VLA rollout state machine backing `run`, `run/status`, and `run/cancel`."""

    def __init__(
        self,
        config: VlaSkillConfig,
        *,
        adapter: PolicyBackendAdapter | None = None,
        env_factory: Callable[[VlaSkillConfig, bool], Any] | None = None,
        policy_factory: Callable[..., Any] | None = None,
    ) -> None:
        self.config = config
        self.adapter = adapter or select_adapter(config)
        self._custom_factories = (env_factory is not None) or (policy_factory is not None)
        self._env_factory = env_factory or (lambda cfg, exe: self.adapter.build_env(cfg, execute=exe))
        self._policy_factory = policy_factory or self.adapter.build_policy
        self._lock = threading.Lock()
        self._runs: dict[str, RunRecord] = {}
        self._latest_run_id: str = ""
        self._active_run_id: str | None = None
        self._cancel_event: threading.Event | None = None
        self._worker: threading.Thread | None = None

    def is_idle(self) -> bool:
        with self._lock:
            worker = self._worker
            active = self._active_run_id
        return active is None and (worker is None or not worker.is_alive())

    def start_run(
        self,
        prompt: str,
        *,
        max_steps: int = 0,
        timeout_s: float = 0.0,
        execute: bool | None = False,
    ) -> tuple[bool, str, str]:
        clean_prompt = (prompt or "").strip()
        if not clean_prompt:
            return False, "", "prompt 不能为空"

        effective_steps = max_steps if max_steps and max_steps > 0 else self.config.default_max_steps
        effective_timeout = (
            float(timeout_s)
            if timeout_s and timeout_s > 0.0
            else float(self.config.default_timeout_s)
        )
        requested_execute = (
            bool(self.config.default_execute) if execute is None else bool(execute)
        )
        if requested_execute and not self.config.allow_execute:
            return (
                False,
                "",
                "当前部署未开启 allow_execute，拒绝物理上电执行（请传 execute=false 做 dry-run，或在部署配置中显式开启 allow_execute=true）",
            )

        with self._lock:
            if self._active_run_id is not None or (self._worker is not None and self._worker.is_alive()):
                return (
                    False,
                    "",
                    f"已有活动或正在释放硬件的 VLA 任务 {self._active_run_id or 'previous'}，请稍候完成或先取消",
                )

            run_id = f"vla-{uuid.uuid4().hex[:8]}"
            record = RunRecord(
                run_id=run_id,
                prompt=clean_prompt,
                max_steps=effective_steps,
                timeout_s=effective_timeout,
                execute=requested_execute,
                adapter=self.adapter.name,
                state="RUNNING",
                detail=(
                    f"accepted adapter={self.adapter.name} prompt={clean_prompt!r} "
                    f"steps={effective_steps} timeout_s={effective_timeout:.1f} "
                    f"mode={self.config.policy_mode} backend={self.config.backend} "
                    f"execute={requested_execute}"
                ),
            )
            cancel_event = threading.Event()
            self._runs[run_id] = record
            self._latest_run_id = run_id
            self._active_run_id = run_id
            self._cancel_event = cancel_event

            worker = threading.Thread(
                target=self._run_worker,
                args=(record, cancel_event),
                name=f"robonix-vla-{run_id}",
                daemon=True,
            )
            self._worker = worker
            worker.start()

        return True, run_id, record.detail

    def get_status(self, run_id: str = "") -> tuple[bool, str, str]:
        with self._lock:
            target_id = (run_id or "").strip() or self._latest_run_id
            if not target_id or target_id not in self._runs:
                return False, "FAILED", f"unknown run_id={target_id!r}"
            rec = self._runs[target_id]
            return True, rec.state, rec.detail

    def cancel(self, run_id: str = "", reason: str = "canceled by caller") -> tuple[bool, str]:
        with self._lock:
            target_id = (run_id or "").strip() or (self._active_run_id or "")
            if not target_id or target_id != self._active_run_id:
                return False, f"no active run matching run_id={run_id!r}"
            if self._cancel_event is not None:
                self._cancel_event.set()
            rec = self._runs.get(target_id)
            if rec is not None and rec.state in ("PENDING", "RUNNING"):
                rec.detail = f"canceling ({reason}) at step={rec.steps_done}/{rec.max_steps}"
            return True, f"cancel requested for {target_id}: {reason}"

    def wait_idle(self, timeout_s: float = 5.0) -> bool:
        with self._lock:
            worker = self._worker
        if worker is not None and worker.is_alive():
            worker.join(timeout=timeout_s)
        return self.is_idle()

    def _finish_and_release(self, record: RunRecord, state: str, detail: str) -> None:
        """在硬件安全停机与关闭完全结束后，原子发布终态并释放活动锁。"""
        with self._lock:
            # 停机/清理期间若收到并接受了 cancel()，不得再发布 SUCCEEDED
            if (
                state == "SUCCEEDED"
                and self._active_run_id == record.run_id
                and self._cancel_event is not None
                and self._cancel_event.is_set()
            ):
                state = "CANCELED"
                detail = f"canceled during shutdown after {detail}"
            record.state = state
            record.detail = detail
            record.finished_at = time.monotonic()
            if self._active_run_id == record.run_id:
                self._active_run_id = None
                self._cancel_event = None

    def _assert_sdk_env_safety_interface(self, env: Any) -> None:
        missing = [m for m in REQUIRED_SDK_ENV_METHODS if not callable(getattr(env, m, None))]
        if missing:
            raise RuntimeError(f"实机执行环境缺少必需安全控制接口 {missing}，拒绝使能双臂")

    def _run_worker(self, record: RunRecord, cancel_event: threading.Event) -> None:
        env = None
        policy = None
        dt = 1.0 / self.config.hz
        t_start = time.monotonic()
        arms_enabled = False
        strict_sdk_execute = bool(record.execute and self.config.backend == "sdk")
        terminal_state = "FAILED"
        terminal_detail = "worker exited unexpectedly"

        def _check_abort(stage: str, cur_step: int = 0) -> tuple[str, str] | None:
            elapsed_s = time.monotonic() - t_start
            if cancel_event.is_set():
                return (
                    "CANCELED",
                    f"canceled cleanly at {stage} step={cur_step}/{record.max_steps} ({elapsed_s:.2f}s)",
                )
            if elapsed_s >= record.timeout_s:
                return (
                    "TIMEOUT",
                    f"timeout after {elapsed_s:.2f}s at {stage} step={cur_step}/{record.max_steps}",
                )
            return None

        try:
            aborted = _check_abort("init")
            if aborted is not None:
                terminal_state, terminal_detail = aborted
                return

            # build_smoother 放在 try 内，确保构造异常也会进入 FAILED 并释放锁
            smoother = self.adapter.build_smoother(self.config)

            if not self._custom_factories and hasattr(self.adapter, "run_live_if_needed"):
                def _progress(msg: str) -> None:
                    with self._lock:
                        record.detail = msg

                external_result = self.adapter.run_live_if_needed(
                    self.config,
                    record.prompt,
                    max_steps=record.max_steps,
                    timeout_s=record.timeout_s,
                    execute=record.execute,
                    cancel_event=cancel_event,
                    progress_cb=_progress,
                )
                if external_result is not None:
                    terminal_state, terminal_detail = external_result
                    return

            if strict_sdk_execute and not self.config.guard_motion_mode:
                raise RuntimeError("实机执行模式（backend='sdk'）禁止关闭 guard_motion_mode")

            validate_server_contract, check_start_joint_diff, execute_with_interp = _resolve_preflight_helpers(
                self.config.backend
            )

            env = self._env_factory(self.config, record.execute)
            if strict_sdk_execute:
                self._assert_sdk_env_safety_interface(env)
            env.connect()

            aborted = _check_abort("post_connect")
            if aborted is not None:
                terminal_state, terminal_detail = aborted
                return

            if record.execute:
                if strict_sdk_execute:
                    env.guard_can_accept_motion()
                    env.check_cameras_healthy()
                else:
                    if self.config.guard_motion_mode and hasattr(env, "guard_can_accept_motion"):
                        env.guard_can_accept_motion()
                    if hasattr(env, "check_cameras_healthy"):
                        env.check_cameras_healthy()

            policy = _call_policy_factory(
                self._policy_factory,
                self.config,
                record.prompt,
                execute=record.execute,
            )
            if (
                hasattr(policy, "action_validator")
                and getattr(policy, "action_validator", None) is None
                and hasattr(env, "validate_action")
            ):
                policy.action_validator = lambda vec: env.validate_action(
                    split_bimanual_action(vec), action_mode=self.config.action_mode
                )

            aborted = _check_abort("post_policy_connect")
            if aborted is not None:
                terminal_state, terminal_detail = aborted
                return

            if strict_sdk_execute and not callable(getattr(policy, "get_server_metadata", None)):
                raise RuntimeError("实机执行模式下策略对象缺少 get_server_metadata()，无法校验服务端契约，拒绝启动")

            if hasattr(policy, "get_server_metadata"):
                meta = policy.get_server_metadata()
                validate_server_contract(
                    meta if isinstance(meta, dict) else {},
                    execute=record.execute,
                    gripper_unit=self.config.gripper_unit,
                    action_dim=self.config.action_dim,
                    action_mode=self.config.action_mode,
                    observation_format=self.config.observation_format,
                    chunk_size=self.config.chunk_size,
                    prompt=record.prompt,
                    strict_contract=strict_sdk_execute,
                )

            obs = read_observation(env, include_camera=True)
            if record.execute:
                if strict_sdk_execute:
                    missing_cams = [c for c in ("front", "left_wrist", "right_wrist") if f"{c}_color" not in obs]
                    if missing_cams:
                        raise RuntimeError(f"实机执行缺少必需相机画面 {missing_cams}，拒绝使能双臂")

                pre_raw = predict_with_policy(policy, default_images(obs), default_state(obs))
                aborted = _check_abort("post_preflight_infer")
                if aborted is not None:
                    terminal_state, terminal_detail = aborted
                    return

                pre_action = split_bimanual_action(pre_raw)
                if strict_sdk_execute:
                    env.validate_action(pre_action, action_mode=self.config.action_mode)
                elif hasattr(env, "validate_action"):
                    env.validate_action(pre_action, action_mode=self.config.action_mode)

                check_start_joint_diff(
                    obs,
                    pre_action,
                    execute=True,
                    action_mode=self.config.action_mode,
                    max_start_joint_diff_rad=self.config.max_start_joint_diff_rad,
                )

                reset_fn = getattr(policy, "reset", None)
                if callable(reset_fn):
                    reset_fn()
                if hasattr(policy, "action_queue"):
                    policy.action_queue.clear()
                if hasattr(policy, "_step_index"):
                    policy._step_index = 0
                if hasattr(policy, "_next_prefetch_step"):
                    policy._next_prefetch_step = 0

                if strict_sdk_execute:
                    env.guard_can_accept_motion()
                    env.check_cameras_healthy()
                else:
                    if self.config.guard_motion_mode and hasattr(env, "guard_can_accept_motion"):
                        env.guard_can_accept_motion()
                    if hasattr(env, "check_cameras_healthy"):
                        env.check_cameras_healthy()

                aborted = _check_abort("pre_enable")
                if aborted is not None:
                    terminal_state, terminal_detail = aborted
                    return

                # 严禁在 self._lock 内执行阻塞硬件使能，避免阻塞 cancel() / get_status()
                if strict_sdk_execute or hasattr(env, "enable_arms"):
                    arms_enabled = True
                    env.enable_arms()

                aborted = _check_abort("post_enable")
                if aborted is not None:
                    terminal_state, terminal_detail = aborted
                    return

                obs = read_observation(env, include_camera=True)

            previous_action: dict[str, np.ndarray | None] | None = None
            step = 0
            overrun_count = 0
            next_tick = time.monotonic()
            task_deadline = t_start + float(record.timeout_s)

            def _guard_substep() -> None:
                if strict_sdk_execute:
                    env.guard_can_accept_motion()
                    env.check_cameras_healthy()
                else:
                    if self.config.guard_motion_mode and hasattr(env, "guard_can_accept_motion"):
                        env.guard_can_accept_motion()
                    if hasattr(env, "check_cameras_healthy"):
                        env.check_cameras_healthy()

            while step < record.max_steps:
                aborted = _check_abort("loop", step)
                if aborted is not None:
                    terminal_state, terminal_detail = aborted
                    return

                if step > 0:
                    need_cam = bool(policy.needs_images()) if hasattr(policy, "needs_images") else True
                    if not need_cam and record.execute:
                        if strict_sdk_execute:
                            env.check_cameras_healthy()
                        elif hasattr(env, "check_cameras_healthy"):
                            env.check_cameras_healthy()
                    obs = read_observation(env, include_camera=need_cam)

                if record.execute:
                    if strict_sdk_execute:
                        env.guard_can_accept_motion()
                    elif self.config.guard_motion_mode and hasattr(env, "guard_can_accept_motion"):
                        env.guard_can_accept_motion()

                state = default_state(obs)
                images = default_images(obs)
                raw_action = predict_with_policy(policy, images, state)
                aborted = _check_abort("post_infer", step)
                if aborted is not None:
                    terminal_state, terminal_detail = aborted
                    return

                action = split_bimanual_action(raw_action)
                if strict_sdk_execute:
                    env.validate_action(action, action_mode=self.config.action_mode)
                elif hasattr(env, "validate_action"):
                    env.validate_action(action, action_mode=self.config.action_mode)

                # 正式第 0 步在平滑前复检首步位姿偏差，封堵预检清队列后的二次推理跳变
                if record.execute and step == 0:
                    check_start_joint_diff(
                        obs,
                        action,
                        execute=True,
                        action_mode=self.config.action_mode,
                        max_start_joint_diff_rad=self.config.max_start_joint_diff_rad,
                    )

                if smoother is not None:
                    action = smoother.filter(action, obs, previous_action)

                step_deadline = next_tick + dt
                if record.execute:
                    aborted = _check_abort("pre_step", step)
                    if aborted is not None:
                        terminal_state, terminal_detail = aborted
                        return
                    # 锁外下发硬件命令（支持拍内 14 维同步线性微步插值与每微步取消/超时/模式守卫）
                    substep_status = execute_with_interp(
                        env,
                        action,
                        obs=obs,
                        previous_action=previous_action,
                        action_mode=self.config.action_mode,
                        step_dt=dt,
                        interp_substeps=self.config.interp_substeps,
                        cancel_check_fn=cancel_event.is_set,
                        cancel_wait_fn=cancel_event.wait,
                        pre_substep_guard=_guard_substep,
                        step_deadline=step_deadline,
                        task_deadline=task_deadline,
                        max_joint_delta_rad=getattr(smoother, "max_joint_delta_rad", None) if smoother is not None else None,
                        max_gripper_delta=getattr(smoother, "max_gripper_delta", None) if smoother is not None else None,
                        gripper_min=getattr(smoother, "gripper_min", 0.0) if smoother is not None else 0.0,
                        gripper_max=getattr(smoother, "gripper_max", None) if smoother is not None else None,
                    )
                    if substep_status == "canceled":
                        terminal_state = "CANCELED"
                        terminal_detail = (
                            f"canceled cleanly during substep interpolation at step={step}/{record.max_steps} "
                            f"({time.monotonic() - t_start:.2f}s)"
                        )
                        return
                    if substep_status == "timeout":
                        terminal_state = "TIMEOUT"
                        terminal_detail = (
                            f"timeout after {time.monotonic() - t_start:.2f}s during substep interpolation "
                            f"at step={step}/{record.max_steps}"
                        )
                        return

                previous_action = action
                step += 1

                # 绝对时间锚点节拍控制（含观测与推理耗时，避免相对 sleep 掉频与超期追账）
                next_tick = step_deadline
                now = time.monotonic()
                sleep_s = next_tick - now
                if sleep_s <= 0.0:
                    overrun_count += 1
                    next_tick = now

                with self._lock:
                    record.steps_done = step
                    record.overrun_count = overrun_count
                    record.detail = (
                        f"running step={step}/{record.max_steps} "
                        f"elapsed={now - t_start:.2f}s overruns={overrun_count} "
                        f"adapter={self.adapter.name} mode={self.config.policy_mode} execute={record.execute}"
                    )

                if step < record.max_steps and sleep_s > 0.0:
                    rem_task = task_deadline - time.monotonic()
                    if rem_task <= 0.0:
                        terminal_state = "TIMEOUT"
                        terminal_detail = (
                            f"timeout after {time.monotonic() - t_start:.2f}s at sleep step={step}/{record.max_steps}"
                        )
                        return
                    if cancel_event.wait(timeout=min(sleep_s, rem_task)):
                        terminal_state = "CANCELED"
                        terminal_detail = (
                            f"canceled cleanly at step={step}/{record.max_steps} "
                            f"({time.monotonic() - t_start:.2f}s)"
                        )
                        return

            # 尾步结束后复查取消或超时，防止最后一步期间到达的取消/超时误报 SUCCEEDED
            aborted = _check_abort("post_loop", step)
            if aborted is not None:
                terminal_state, terminal_detail = aborted
                return

            total_s = time.monotonic() - t_start
            avg_hz = step / total_s if total_s > 0 else 0.0
            terminal_state = "SUCCEEDED"
            terminal_detail = (
                f"completed {step}/{record.max_steps} steps in {total_s:.2f}s "
                f"({avg_hz:.1f} Hz, overruns={overrun_count}, adapter={self.adapter.name}, "
                f"mode={self.config.policy_mode}, backend={self.config.backend}, execute={record.execute})"
            )
        except Exception as exc:  # noqa: BLE001
            log.exception("[vla] run %s failed", record.run_id)
            terminal_state = "FAILED"
            terminal_detail = f"error at step={record.steps_done}/{record.max_steps}: {exc}"
        finally:
            # 严格先安全停机与关闭硬件/连接，最后才发布终态并释放硬件占用锁
            if env is not None and arms_enabled and hasattr(env, "safe_stop"):
                try:
                    stop_ok = env.safe_stop()
                    if stop_ok is False:
                        if terminal_state == "SUCCEEDED":
                            terminal_state = "FAILED"
                        terminal_detail = f"{terminal_detail}; safe_stop unconfirmed on one or more arms"
                except Exception as stop_exc:  # noqa: BLE001
                    log.exception("[vla] env.safe_stop failed")
                    if terminal_state == "SUCCEEDED":
                        terminal_state = "FAILED"
                    terminal_detail = f"{terminal_detail}; safe_stop error: {stop_exc}"
            if policy is not None and hasattr(policy, "close"):
                try:
                    policy.close()
                except Exception:  # noqa: BLE001
                    log.exception("[vla] policy.close failed")
            if env is not None:
                try:
                    env.close()
                except Exception:  # noqa: BLE001
                    log.exception("[vla] env.close failed")
            self._finish_and_release(record, terminal_state, terminal_detail)
