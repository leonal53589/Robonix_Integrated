"""Select local robot components or declarative robot configs and render deployment manifests."""
import argparse
from copy import deepcopy
import json
import os
from pathlib import Path
import re
import subprocess
import sys

import yaml

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
APP = ROOT / "examples/embodied_nav_multi_robot"
DEPLOY = APP / "deploy/thor"
PLUGINS_DIR = ROOT / "plugins"
CONFIGS_DIR = ROOT / "configs"


def read(path):
    return yaml.safe_load(Path(path).read_text(encoding="utf-8"))


def discover():
    return {p.stem: read(p) for p in sorted((HERE / "plugins").glob("*.yaml"))}


def discover_robot_configs():
    robots_dir = CONFIGS_DIR / "robots"
    if not robots_dir.is_dir():
        return {}
    return {p.stem: p for p in sorted(robots_dir.glob("*.yaml"))}


def skill_package_dir(skill):
    """Resolve top-level `plugins/<skill>` first, falling back to `APP/skills/<skill>`."""
    top_pkg = PLUGINS_DIR / skill
    if (top_pkg / "package_manifest.yaml").is_file():
        return top_pkg
    return APP / "skills" / skill


def _deep_merge(base, overlay):
    merged = deepcopy(base)
    for key, value in (overlay or {}).items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = _deep_merge(merged[key], value)
        else:
            merged[key] = deepcopy(value)
    return merged


def resolve(catalog, requested):
    selected, visiting, owners = [], set(), {}

    def add(name):
        if name in selected:
            return
        if name not in catalog or name in visiting:
            raise ValueError(f"unknown or cyclic dependency: {name}")
        visiting.add(name)
        item = catalog[name]
        for dep in item.get("requires", []):
            add(dep)
        for resource in item.get("exclusive", []):
            if resource in owners:
                raise ValueError(f"{resource} conflict: {owners[resource]} + {name}")
            owners[resource] = name
        visiting.remove(name)
        selected.append(name)

    for name in requested:
        add(name)
    return selected


def check_module(name):
    path = ROOT / "modules" / name
    if not (path / ".git").is_file():
        raise ValueError(f"uninitialized submodule: {name}")
    line = subprocess.check_output(
        ["git", "ls-files", "--stage", "--", f"modules/{name}"], cwd=ROOT, text=True
    ).split()
    head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=path, text=True).strip()
    if not line or line[0] != "160000" or line[1] != head:
        raise ValueError(f"submodule revision mismatch: {name}")
    changes = subprocess.check_output(["git", "status", "--porcelain"], cwd=path, text=True)
    if name == "project_slam":
        for rel, repo in read(path / "dependencies.repos")["repositories"].items():
            vendor = path / "src" / rel
            if not (vendor / ".git").exists() or subprocess.check_output(
                ["git", "rev-parse", "HEAD"], cwd=vendor, text=True
            ).strip() != repo["version"]:
                raise ValueError(f"restore pinned vendor dependency: {rel}")
    return {"head": head, "dirty": bool(changes)}


def contracts(skill):
    package = skill_package_dir(skill)
    manifest = read(package / "package_manifest.yaml")
    ids = [c["name"] for c in manifest["capabilities"]]
    if not ids or len(ids) != len(set(ids)):
        raise ValueError(f"missing or duplicate capabilities: {skill}")
    for cid in ids:
        prefix = f"robonix/skill/{skill}/"
        if not cid.startswith(prefix):
            raise ValueError(cid)
        sub = cid[len(prefix):]
        candidates = (
            package / "capabilities" / f"{sub}.v1.toml",
            package / "capabilities" / "skill" / skill / f"{sub}.v1.toml",
        )
        path = next((cand for cand in candidates if cand.is_file()), None)
        if path is None:
            raise ValueError(f"missing contract file for {cid} under {package / 'capabilities'}")
        if f'id = "{cid}"' not in path.read_text(encoding="utf-8"):
            raise ValueError(f"contract mismatch: {path}")
    return ids


def plan(catalog, requested, skill_overrides=None, metadata=None):
    selected = resolve(catalog, requested)
    modules, host, thor, external = {}, {}, {}, {}
    configs = {}
    for name in selected:
        for sk, sk_cfg in catalog[name].get("skill_config", {}).items():
            configs[sk] = _deep_merge(configs.get(sk, {}), sk_cfg)
        item = catalog[name]
        for module in item.get("modules", []):
            if module not in modules:
                modules[module] = check_module(module)
        for f in item.get("files", []):
            if not (ROOT / f).is_file():
                raise ValueError(f"missing file: {f}")
        for target, key in [(host, "host_skills"), (thor, "thor_skills")]:
            for skill in item.get(key, []):
                if skill in target:
                    raise ValueError(f"duplicate skill: {skill}")
                target[skill] = contracts(skill)
        if "external" in item:
            entry = item["external"]
            if not (ROOT / entry["cwd"] / entry["argv"][1]).is_file():
                raise ValueError(f"invalid entry: {name}")
            external[name] = entry

    if skill_overrides:
        for sk, sk_cfg in skill_overrides.items():
            configs[sk] = _deep_merge(configs.get(sk, {}), sk_cfg)

    skill_paths = {
        skill: os.path.relpath(skill_package_dir(skill), ROOT)
        for skill in dict.fromkeys([*thor.keys(), *host.keys()])
    }
    result = dict(
        selected=selected,
        modules=modules,
        host=host,
        thor=thor,
        configs=configs,
        skill_paths=skill_paths,
        external=external,
    )
    if metadata:
        result.update(metadata)
    return result


def resolve_robot_config_path(name_or_path):
    raw = Path(name_or_path)
    if raw.is_file():
        return raw.resolve()
    if (ROOT / raw).is_file():
        return (ROOT / raw).resolve()
    by_name = CONFIGS_DIR / "robots" / f"{name_or_path}.yaml"
    if by_name.is_file():
        return by_name.resolve()
    sys_cfg_path = CONFIGS_DIR / "system.yaml"
    if sys_cfg_path.is_file():
        sys_cfg = read(sys_cfg_path) or {}
        mapped = (sys_cfg.get("robots") or {}).get(name_or_path)
        if mapped and (ROOT / mapped).is_file():
            return (ROOT / mapped).resolve()
    raise ValueError(f"unknown robot config: {name_or_path}")


_ENV_PLACEHOLDER_RE = re.compile(r"^\$\{([A-Za-z_][A-Za-z0-9_]*)(?::-(.*))?\}$")
_SECRET_KEY_TOKENS = ("api_key", "apikey", "token", "secret", "password", "passwd")
_NON_SECRET_SUFFIXES = ("_path", "_file", "_token_count", "_token_limit", "_token_len")
_LLM_TOKEN_COUNT_KEYS = (
    "max_tokens",
    "min_tokens",
    "num_tokens",
    "context_window_tokens",
    "context_tokens",
    "prompt_tokens",
    "completion_tokens",
    "input_tokens",
    "output_tokens",
    "total_tokens",
)


def _is_secret_key(key_name):
    low = str(key_name).strip().lower()
    if low in _LLM_TOKEN_COUNT_KEYS or low.endswith(_NON_SECRET_SUFFIXES):
        return False
    return any(tok in low for tok in _SECRET_KEY_TOKENS)


def _strict_bool(value, default=False):
    if value is None or value == "":
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, int) and value in (0, 1):
        return bool(value)
    if isinstance(value, str):
        low = value.strip().lower()
        if low in ("1", "true", "yes", "on"):
            return True
        if low in ("0", "false", "no", "off"):
            return False
    raise ValueError(f"invalid boolean safety flag: {value!r}")


def _redact_leaf(value):
    if value is None:
        return None
    if isinstance(value, str):
        stripped = value.strip()
        if not stripped or _ENV_PLACEHOLDER_RE.match(stripped):
            return value
        return "***REDACTED***"
    return "***REDACTED***"


def _redact_secrets(value, *, in_secret=False):
    if isinstance(value, dict):
        out = {}
        for k, v in value.items():
            child_secret = in_secret or _is_secret_key(k)
            out[k] = _redact_secrets(v, in_secret=child_secret)
        return out
    if isinstance(value, list):
        return [_redact_secrets(v, in_secret=in_secret) for v in value]
    if in_secret:
        return _redact_leaf(value)
    return deepcopy(value)


def _resolve_env_value(value, *, key_name="", in_secret=False):
    if isinstance(value, dict):
        return {
            k: _resolve_env_value(v, key_name=str(k), in_secret=(in_secret or _is_secret_key(str(k))))
            for k, v in value.items()
        }
    if isinstance(value, list):
        return [_resolve_env_value(v, key_name=key_name, in_secret=in_secret) for v in value]
    if not isinstance(value, str):
        return value
    m = _ENV_PLACEHOLDER_RE.match(value.strip())
    if not m:
        return value
    var_name, fallback = m.group(1), m.group(2)
    # 敏感凭据保留 `${VAR}` 占位符由运行期读取环境，严禁在渲染阶段明文落盘
    if in_secret or _is_secret_key(key_name):
        return f"${{{var_name}}}"
    env_val = os.environ.get(var_name)
    resolved = env_val.strip() if env_val is not None and env_val.strip() != "" else (fallback or "")
    low = resolved.lower()
    if low == "true":
        return True
    if low == "false":
        return False
    if resolved.isdigit():
        return int(resolved)
    return resolved


def load_robot_config(name_or_path):
    path = resolve_robot_config_path(name_or_path)
    raw_cfg = read(path) or {}
    cfg = _resolve_env_value(raw_cfg)
    if not cfg.get("robot_id") or not cfg.get("plugins"):
        raise ValueError(f"robot config missing required robot_id/plugins: {path}")
    return cfg, path


def plan_robot_config(name_or_path, catalog=None):
    cfg, path = load_robot_config(name_or_path)
    cat = catalog or discover()
    skill_overrides = deepcopy(cfg.get("skill_config") or {})
    top_allow_execute = _strict_bool(cfg.get("allow_execute"), default=False)
    top_allow_motion = _strict_bool(cfg.get("allow_motion"), default=False)
    # Enforce explicit top-level safety gates: false unconditionally locks down downstream flags,
    # even when `skill_config` omits the skill section (blocking env-var bypass downstream).
    selected_plugins = set(cfg.get("plugins") or [])
    if "vla" in skill_overrides or "vla" in selected_plugins:
        vla_cfg = skill_overrides.setdefault("vla", {})
        if not top_allow_execute:
            vla_cfg["allow_execute"] = False
        elif "allow_execute" in vla_cfg:
            vla_cfg["allow_execute"] = _strict_bool(vla_cfg.get("allow_execute"), default=False)
    if "classic_nav" in skill_overrides or "classic" in selected_plugins:
        nav_cfg = skill_overrides.setdefault("classic_nav", {})
        if not top_allow_motion:
            nav_cfg["allow_nav2"] = False
        elif "allow_nav2" in nav_cfg:
            nav_cfg["allow_nav2"] = _strict_bool(nav_cfg.get("allow_nav2"), default=False)

    pilot_cfg = deepcopy(cfg.get("pilot") or {})
    vlm_upstream = str(((pilot_cfg.get("vlm") or {}).get("upstream")) or "").strip()
    metadata = {
        "robot_id": cfg["robot_id"],
        "display_name": cfg.get("display_name", cfg["robot_id"]),
        "role": cfg.get("role", "robot"),
        "config_path": os.path.relpath(path, ROOT),
        "allow_motion": top_allow_motion,
        "allow_execute": top_allow_execute,
        "managed_services": deepcopy(cfg.get("managed_services") or {}),
        "peers": list(cfg.get("peers") or []),
    }
    if pilot_cfg and vlm_upstream:
        metadata["pilot"] = pilot_cfg
    return plan(cat, cfg["plugins"], skill_overrides=skill_overrides, metadata=metadata)


def render(result, output):
    output = Path(output)
    template = read(DEPLOY / "robonix_manifest.yaml")
    if result.get("robot_id"):
        template["name"] = result["robot_id"]
    if result.get("pilot"):
        template["system"]["pilot"] = _redact_secrets(result["pilot"])
    if os.getenv("ROBONIX_ADVERTISE_HOST") == "127.0.0.1":
        for service in ("atlas", "soma"):
            component = template["system"][service]
            component["listen"] = component["listen"].replace("0.0.0.0:", "127.0.0.1:")
    skills = {s["name"]: s for s in template["skill"]}
    for name in result["thor"]:
        cfg = deepcopy(result["configs"].get(name, skills.get(name, {}).get("config", {})))
        pkg_dir = skill_package_dir(name)
        skills[name] = dict(name=name, path=str(pkg_dir), config=cfg)
    template["skill"] = [skills[name] for name in result["thor"]]
    output.mkdir(parents=True, exist_ok=True)
    for entry in template["skill"]:
        pkg_path = Path(entry["path"])
        if not pkg_path.is_absolute():
            pkg_path = DEPLOY / pkg_path
        entry["path"] = os.path.relpath(pkg_path, output)
    soma = template["system"]["soma"]
    soma["robot_yaml"] = os.path.relpath(DEPLOY / soma["robot_yaml"], output)
    safe_template = _redact_secrets(template)
    (output / "robonix_manifest.yaml").write_text(yaml.safe_dump(safe_template, sort_keys=False), encoding="utf-8")
    (output / "plan.json").write_text(
        json.dumps(_redact_secrets(result), ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["list", "check", "plan", "render"])
    parser.add_argument("plugins", nargs="*")
    parser.add_argument("-c", "--config", default="", help="Robot role name or path to configs/robots/*.yaml")
    args = parser.parse_args()
    catalog = discover()
    if args.action == "list":
        for name, item in catalog.items():
            print("plugin:", name, "-", item["description"])
        for name, path in discover_robot_configs().items():
            cfg = read(path) or {}
            print("robot: ", name, "-", cfg.get("display_name", path.name))
    elif args.action == "check":
        for name in catalog:
            result = plan(catalog, [name])
            dirty = [key for key, m in result["modules"].items() if m["dirty"]]
            print("plugin", name, "OK", "modified: " + ", ".join(dirty) if dirty else "")
        for name, path in discover_robot_configs().items():
            result = plan_robot_config(path, catalog=catalog)
            print("robot ", name, "OK", "skills=" + ",".join(result["thor"].keys()))
    else:
        if args.config:
            result = plan_robot_config(args.config, catalog=catalog)
            artifact_name = result["robot_id"]
        else:
            if not args.plugins:
                parser.error("select at least one plugin or pass --config")
            result = plan(catalog, args.plugins)
            artifact_name = "+".join(result["selected"])
        if args.action == "render":
            output = ROOT / ".artifacts" / "robot" / artifact_name
            render(result, output)
            print(output)
        else:
            print(json.dumps(_redact_secrets(result), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    try:
        main()
    except (OSError, KeyError, ValueError, subprocess.CalledProcessError, yaml.YAMLError) as exc:
        sys.exit(str(exc))
