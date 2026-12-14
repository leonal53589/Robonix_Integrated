"""Thread-safe asynchronous VLA execution state machine for `robonix/skill/vla`."""

from __future__ import annotations

import logging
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
from .config import VlaSkillConfig

log = logging.getLogger("vla_skill.runner")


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
        policy_factory: Callable[[VlaSkillConfig, str], Any] | None = None,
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
            if self._active_run_id is not None:
                return (
                    False,
                    "",
                    f"已有活动或正在释放硬件的 VLA 任务 {self._active_run_id}，请稍候完成或先取消",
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

    def wait_idle(self, timeout_s: float = 5.0) -> None:
        with self._lock:
            worker = self._worker
        if worker is not None and worker.is_alive():
            worker.join(timeout=timeout_s)

    def _finish(self, record: RunRecord, state: str, detail: str) -> None:
        with self._lock:
            record.state = state
            record.detail = detail
            record.finished_at = time.monotonic()

    def _release_active(self, run_id: str) -> None:
        with self._lock:
            if self._active_run_id == run_id:
                self._active_run_id = None
                self._cancel_event = None

    def _run_worker(self, record: RunRecord, cancel_event: threading.Event) -> None:
        env = None
        policy = None
        dt = 1.0 / self.config.hz
        smoother = self.adapter.build_smoother(self.config)
        t_start = time.monotonic()
        arms_enabled = False

        def _abort_if_canceled_or_timed_out(stage: str, cur_step: int = 0) -> bool:
            if cancel_event.is_set():
                elapsed_s = time.monotonic() - t_start
                self._finish(
                    record,
                    "CANCELED",
                    f"canceled cleanly at {stage} step={cur_step}/{record.max_steps} ({elapsed_s:.2f}s)",
                )
                return True
            elapsed_s = time.monotonic() - t_start
            if elapsed_s >= record.timeout_s:
                self._finish(
                    record,
                    "TIMEOUT",
                    f"timeout after {elapsed_s:.2f}s at {stage} step={cur_step}/{record.max_steps}",
                )
                return True
            return False

        try:
            if _abort_if_canceled_or_timed_out("init"):
                return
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
                    ext_state, ext_detail = external_result
                    self._finish(record, ext_state, ext_detail)
                    return
            env = self._env_factory(self.config, record.execute)
            env.connect()
            if _abort_if_canceled_or_timed_out("post_connect"):
                return
            if record.execute and self.config.guard_motion_mode and hasattr(env, "guard_can_accept_motion"):
                env.guard_can_accept_motion()
            if record.execute and hasattr(env, "check_cameras_healthy"):
                env.check_cameras_healthy()

            policy = self._policy_factory(self.config, record.prompt)
            if (
                hasattr(policy, "action_validator")
                and getattr(policy, "action_validator", None) is None
                and hasattr(env, "validate_action")
            ):
                policy.action_validator = lambda vec: env.validate_action(
                    split_bimanual_action(vec), action_mode=self.config.action_mode
                )
            if _abort_if_canceled_or_timed_out("post_policy_connect"):
                return

            if record.execute and hasattr(policy, "get_server_metadata"):
                meta = policy.get_server_metadata() or {}
                srv_unit = meta.get("gripper_unit")
                if srv_unit is not None and srv_unit != self.config.gripper_unit:
                    raise ValueError(
                        f"夹爪单位不匹配：服务端={srv_unit!r}，Skill 配置={self.config.gripper_unit!r}"
                    )

            obs = read_observation(env, include_camera=True)
            if record.execute:
                if self.config.backend == "sdk":
                    missing_cams = [c for c in ("front", "left_wrist", "right_wrist") if f"{c}_color" not in obs]
                    if missing_cams:
                        raise RuntimeError(f"实机执行缺少必需相机画面 {missing_cams}，拒绝使能双臂")
                pre_raw = predict_with_policy(policy, default_images(obs), default_state(obs))
                pre_action = split_bimanual_action(pre_raw)
                if hasattr(env, "validate_action"):
                    env.validate_action(pre_action, action_mode=self.config.action_mode)
                if hasattr(policy, "action_queue"):
                    policy.action_queue.clear()
                if hasattr(policy, "_step_index"):
                    policy._step_index = 0
                if hasattr(policy, "_next_prefetch_step"):
                    policy._next_prefetch_step = 0
                if self.config.guard_motion_mode and hasattr(env, "guard_can_accept_motion"):
                    env.guard_can_accept_motion()
                if hasattr(env, "check_cameras_healthy"):
                    env.check_cameras_healthy()
                with self._lock:
                    if cancel_event.is_set() or (time.monotonic() - t_start) >= record.timeout_s:
                        aborted = True
                    else:
                        aborted = False
                        if hasattr(env, "enable_arms"):
                            env.enable_arms()
                            arms_enabled = True
                if aborted:
                    _abort_if_canceled_or_timed_out("pre_enable")
                    return
                obs = read_observation(env, include_camera=True)

            previous_action: dict[str, np.ndarray | None] | None = None
            step = 0

            while step < record.max_steps:
                if _abort_if_canceled_or_timed_out("loop", step):
                    return

                t0 = time.monotonic()
                state = default_state(obs)
                images = default_images(obs)
                raw_action = predict_with_policy(policy, images, state)
                if _abort_if_canceled_or_timed_out("post_infer", step):
                    return
                action = split_bimanual_action(raw_action)
                if hasattr(env, "validate_action"):
                    env.validate_action(action, action_mode=self.config.action_mode)
                if smoother is not None:
                    action = smoother.filter(action, obs, previous_action)
                if record.execute:
                    if self.config.guard_motion_mode and hasattr(env, "guard_can_accept_motion"):
                        env.guard_can_accept_motion()
                    if hasattr(env, "check_cameras_healthy"):
                        env.check_cameras_healthy()
                    with self._lock:
                        if cancel_event.is_set() or (time.monotonic() - t_start) >= record.timeout_s:
                            aborted_step = True
                        else:
                            aborted_step = False
                            env.step(action, action_mode=self.config.action_mode, return_observation=False)
                    if aborted_step:
                        _abort_if_canceled_or_timed_out("pre_step", step)
                        return

                previous_action = action
                step += 1
                with self._lock:
                    record.steps_done = step
                    record.detail = (
                        f"running step={step}/{record.max_steps} "
                        f"elapsed={time.monotonic() - t_start:.2f}s "
                        f"adapter={self.adapter.name} mode={self.config.policy_mode} execute={record.execute}"
                    )

                sleep_s = dt - (time.monotonic() - t0)
                if sleep_s > 0:
                    if cancel_event.wait(timeout=sleep_s):
                        self._finish(
                            record,
                            "CANCELED",
                            f"canceled cleanly at step={step}/{record.max_steps} ({time.monotonic() - t_start:.2f}s)",
                        )
                        return

                if step < record.max_steps:
                    need_cam = bool(policy.needs_images()) if hasattr(policy, "needs_images") else True
                    obs = read_observation(env, include_camera=need_cam)

            total_s = time.monotonic() - t_start
            avg_hz = step / total_s if total_s > 0 else 0.0
            self._finish(
                record,
                "SUCCEEDED",
                (
                    f"completed {step}/{record.max_steps} steps in {total_s:.2f}s "
                    f"({avg_hz:.1f} Hz, adapter={self.adapter.name}, "
                    f"mode={self.config.policy_mode}, backend={self.config.backend}, execute={record.execute})"
                ),
            )
        except Exception as exc:  # noqa: BLE001
            log.exception("[vla] run %s failed", record.run_id)
            self._finish(
                record,
                "FAILED",
                f"error at step={record.steps_done}/{record.max_steps}: {exc}",
            )
        finally:
            if env is not None and arms_enabled and hasattr(env, "safe_stop"):
                try:
                    env.safe_stop()
                except Exception:  # noqa: BLE001
                    log.exception("[vla] env.safe_stop failed")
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
            self._release_active(record.run_id)
