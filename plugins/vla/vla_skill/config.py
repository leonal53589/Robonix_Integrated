"""Configuration and path discovery for the unified Robonix VLA skill."""

from __future__ import annotations

import os
import re
import socket
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

VALID_ADAPTERS = ("auto", "mock", "partner_b_linux_apxinf", "partner_a_win_act")
VALID_POLICY_MODES = ("mock", "openpi", "act")
VALID_ACTION_MODES = ("absolute_joint", "absolute_eef", "smooth_eef", "delta_eef")
VALID_BACKENDS = ("mock", "sdk", "windows_can")

ADAPTER_ALIASES = {
    "": "auto",
    "auto": "auto",
    "mock": "mock",
    "linux": "partner_b_linux_apxinf",
    "openpi": "partner_b_linux_apxinf",
    "apxinf": "partner_b_linux_apxinf",
    "partner_b": "partner_b_linux_apxinf",
    "partner_b_linux_apxinf": "partner_b_linux_apxinf",
    "win": "partner_a_win_act",
    "windows": "partner_a_win_act",
    "act": "partner_a_win_act",
    "win_act": "partner_a_win_act",
    "partner_a": "partner_a_win_act",
    "partner_a_win_act": "partner_a_win_act",
}


def find_robonix_root(start: Path | None = None) -> Path:
    """Resolve Robonix_Integrated root directory robustly regardless of symlink depth."""
    cur = (start or Path(__file__)).resolve()
    for candidate in (cur, *cur.parents):
        if (candidate / "modules" / "SongLing_Arm").is_dir() or (
            candidate / "integration" / "manage.py"
        ).is_file():
            return candidate
    return Path(__file__).resolve().parents[3]


ROBONIX_ROOT = find_robonix_root()
SONGLING_ROOT = ROBONIX_ROOT / "modules" / "SongLing_Arm"
TOOLKIT_ROOT = SONGLING_ROOT / "data-collecting"


def ensure_songling_paths() -> None:
    """Inject SongLing_Arm SDK paths lazily without shadowing Robonix core packages."""
    candidates = (
        SONGLING_ROOT / "vla" / "packages" / "openpi-client" / "src",
        SONGLING_ROOT / "piper_sdk",
        ROBONIX_ROOT / "modules" / "piper_sdk",
        TOOLKIT_ROOT,
        SONGLING_ROOT,
    )
    for path in candidates:
        if path.is_dir() and str(path) not in sys.path:
            sys.path.insert(0, str(path))


_ENV_PLACEHOLDER_RE = re.compile(r"^\$\{([A-Za-z_][A-Za-z0-9_]*)(?::-(.*))?\}$")


def _unwrap_placeholder(value: Any) -> Any:
    """Resolve unexpanded `${VAR}` / `${VAR:-default}` strings from os.environ."""
    if not isinstance(value, str):
        return value
    stripped = value.strip()
    m = _ENV_PLACEHOLDER_RE.match(stripped)
    if not m:
        return value
    var_name, fallback = m.group(1), m.group(2)
    env_val = os.environ.get(var_name)
    if env_val is not None and env_val.strip() != "":
        return env_val.strip()
    return fallback if fallback is not None else ""


def _as_bool(value: Any, default: bool = False) -> bool:
    value = _unwrap_placeholder(value)
    if value is None or value == "":
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    text = str(value).strip().lower()
    if text in ("1", "true", "yes", "on"):
        return True
    if text in ("0", "false", "no", "off"):
        return False
    return default


def _as_int(value: Any, default: int) -> int:
    value = _unwrap_placeholder(value)
    if value is None or value == "":
        return default
    return int(value)


def _as_float(value: Any, default: float) -> float:
    value = _unwrap_placeholder(value)
    if value is None or value == "":
        return default
    return float(value)


def _as_str(value: Any, default: str) -> str:
    value = _unwrap_placeholder(value)
    if value is None or str(value).strip() == "":
        return default
    return str(value).strip()


def _resolve_repo_path(raw: str) -> str:
    if not raw:
        return ""
    p = Path(raw)
    if p.is_absolute():
        return str(p)
    for base in (ROBONIX_ROOT, SONGLING_ROOT, TOOLKIT_ROOT):
        cand = (base / p).resolve()
        if cand.exists():
            return str(cand)
    return raw


def check_tcp_endpoint(host: str, port: int, timeout_s: float = 2.0) -> tuple[bool, str]:
    """Check whether remote policy server TCP endpoint is reachable."""
    try:
        with socket.create_connection((host, int(port)), timeout=timeout_s):
            return True, f"policy server reachable at {host}:{port}"
    except OSError as exc:
        return False, f"policy server unreachable at {host}:{port}: {exc}"


@dataclass
class VlaSkillConfig:
    """Unified VLA Skill runtime configuration across Partner A, Partner B, and Mock."""

    adapter: str = "auto"
    policy_mode: str = "mock"       # "mock" | "openpi" | "act"
    policy_host: str = "127.0.0.1"
    policy_port: int = 8000
    observation_format: str = "aloha"
    image_resize: int = 224
    action_dim: int = 14
    chunk_size: int = 50
    exec_chunk_size: int = 15
    async_prefetch: bool = True
    prefetch_lead_steps: int = 6
    chunk_blend_steps: int = 4

    # Hardware environment configuration (default mock + dry-run for safety)
    env_config_path: str = field(
        default_factory=lambda: str(TOOLKIT_ROOT / "configs" / "dual_piperx.yaml")
    )
    desktop_config_path: str = ""
    backend: str = "mock"           # "mock" | "sdk" | "windows_can"
    camera_backend: str = "mock"    # "mock" | "realsense" | "opencv"
    left_can: str = ""
    right_can: str = ""
    win_can_channels: list[str] = field(default_factory=list)
    gripper_unit: str = "meter"
    speed_ratio: int = 100
    action_mode: str = "absolute_joint"

    # Control loop and double safety locks
    hz: float = 30.0
    default_max_steps: int = 60
    default_timeout_s: float = 30.0
    allow_execute: bool = False
    default_execute: bool = False
    guard_motion_mode: bool = True
    smooth_actions: bool = True
    lowpass_alpha: float = 0.8
    max_joint_delta_rad: float = 0.08
    max_gripper_delta: float = 0.025

    @classmethod
    def from_dict(cls, raw: dict[str, Any] | None = None) -> "VlaSkillConfig":
        cfg = raw or {}
        raw_adapter = _as_str(
            cfg.get("adapter"),
            os.environ.get("ROBONIX_VLA_ADAPTER", os.environ.get("PIPER_VLA_ADAPTER", "auto")),
        ).lower()
        if raw_adapter not in ADAPTER_ALIASES:
            raise ValueError(f"不支持的 adapter={raw_adapter!r}，可选 {sorted(set(ADAPTER_ALIASES))}")
        adapter = ADAPTER_ALIASES[raw_adapter]

        policy_mode = _as_str(
            cfg.get("policy_mode"),
            os.environ.get("ROBONIX_VLA_POLICY_MODE", os.environ.get("PIPER_VLA_POLICY_MODE", "mock")),
        ).lower()
        if policy_mode not in VALID_POLICY_MODES:
            raise ValueError(f"不支持的 policy_mode={policy_mode!r}，可选 {VALID_POLICY_MODES}")

        backend = _as_str(
            cfg.get("backend"),
            os.environ.get("ROBONIX_VLA_BACKEND", os.environ.get("PIPER_VLA_BACKEND", "mock")),
        ).lower()
        if backend not in VALID_BACKENDS:
            raise ValueError(f"不支持的 backend={backend!r}，可选 {VALID_BACKENDS}")

        action_mode = _as_str(
            cfg.get("action_mode"),
            os.environ.get("ROBONIX_VLA_ACTION_MODE", os.environ.get("PIPER_VLA_ACTION_MODE", "absolute_joint")),
        ).lower()
        if action_mode not in VALID_ACTION_MODES:
            raise ValueError(f"不支持的 action_mode={action_mode!r}，可选 {VALID_ACTION_MODES}")

        gripper_unit = _as_str(
            cfg.get("gripper_unit"),
            os.environ.get("ROBONIX_VLA_GRIPPER_UNIT", os.environ.get("PIPER_VLA_GRIPPER_UNIT", "meter")),
        ).lower()
        default_max_gripper_delta = 0.025 if gripper_unit == "meter" else 0.3

        env_allow = _as_bool(os.environ.get("ROBONIX_VLA_ALLOW_EXECUTE"), False) or _as_bool(
            os.environ.get("PIPER_VLA_ALLOW_EXECUTE"), False
        )
        default_port = 8002 if (adapter == "partner_a_win_act" or policy_mode == "act") else 8000
        env_port = os.environ.get("ROBONIX_VLA_PORT", os.environ.get("PIPER_VLA_PORT", str(default_port)))

        raw_channels = cfg.get("win_can_channels") or cfg.get("can_channels") or []
        win_can_channels = [str(ch).strip() for ch in raw_channels if str(ch).strip()]

        return cls(
            adapter=adapter,
            policy_mode=policy_mode,
            policy_host=_as_str(
                cfg.get("policy_host"),
                os.environ.get("ROBONIX_VLA_HOST", os.environ.get("PIPER_VLA_HOST", "127.0.0.1")),
            ),
            policy_port=_as_int(cfg.get("policy_port"), int(env_port)),
            observation_format=_as_str(cfg.get("observation_format"), "aloha"),
            image_resize=_as_int(cfg.get("image_resize"), 224),
            action_dim=_as_int(cfg.get("action_dim"), 14),
            chunk_size=_as_int(cfg.get("chunk_size"), 50),
            exec_chunk_size=_as_int(cfg.get("exec_chunk_size"), 15),
            async_prefetch=_as_bool(cfg.get("async_prefetch"), True),
            prefetch_lead_steps=_as_int(cfg.get("prefetch_lead_steps"), 6),
            chunk_blend_steps=_as_int(cfg.get("chunk_blend_steps"), 4),
            env_config_path=_resolve_repo_path(
                _as_str(cfg.get("env_config_path"), str(TOOLKIT_ROOT / "configs" / "dual_piperx.yaml"))
            ),
            desktop_config_path=_resolve_repo_path(
                _as_str(
                    cfg.get("desktop_config_path"),
                    os.environ.get("ROBONIX_VLA_DESKTOP_CONFIG", os.environ.get("PIPER_VLA_DESKTOP_CONFIG", "")),
                )
            ),
            backend=backend,
            camera_backend=_as_str(
                cfg.get("camera_backend"),
                os.environ.get("ROBONIX_VLA_CAMERA_BACKEND", os.environ.get("PIPER_VLA_CAMERA_BACKEND", "mock")),
            ).lower(),
            left_can=_as_str(
                cfg.get("left_can"),
                os.environ.get("ROBONIX_VLA_LEFT_CAN", os.environ.get("PIPER_VLA_LEFT_CAN", "")),
            ),
            right_can=_as_str(
                cfg.get("right_can"),
                os.environ.get("ROBONIX_VLA_RIGHT_CAN", os.environ.get("PIPER_VLA_RIGHT_CAN", "")),
            ),
            win_can_channels=win_can_channels,
            gripper_unit=gripper_unit,
            speed_ratio=_as_int(cfg.get("speed_ratio"), 100),
            action_mode=action_mode,
            hz=max(1.0, _as_float(cfg.get("hz"), 30.0)),
            default_max_steps=max(1, _as_int(cfg.get("default_max_steps"), 60)),
            default_timeout_s=max(1.0, _as_float(cfg.get("default_timeout_s"), 30.0)),
            allow_execute=_as_bool(cfg.get("allow_execute"), env_allow),
            default_execute=_as_bool(cfg.get("default_execute"), False),
            guard_motion_mode=_as_bool(cfg.get("guard_motion_mode"), True),
            smooth_actions=_as_bool(cfg.get("smooth_actions"), True),
            lowpass_alpha=_as_float(cfg.get("lowpass_alpha"), 0.8),
            max_joint_delta_rad=_as_float(cfg.get("max_joint_delta_rad"), 0.08),
            max_gripper_delta=_as_float(cfg.get("max_gripper_delta"), default_max_gripper_delta),
        )
