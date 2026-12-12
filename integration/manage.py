"""Select local robot components and render deployment inputs without starting hardware."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys

import yaml

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
APP = ROOT / "examples/embodied_nav_multi_robot"
DEPLOY = APP / "deploy/thor"


def read(path):
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def discover():
    return {p.stem: read(p) for p in sorted((HERE / "plugins").glob("*.yaml"))}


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
    package = APP / "skills" / skill
    manifest = read(package / "package_manifest.yaml")
    ids = [c["name"] for c in manifest["capabilities"]]
    if not ids or len(ids) != len(set(ids)):
        raise ValueError(f"missing or duplicate capabilities: {skill}")
    for cid in ids:
        prefix = f"robonix/skill/{skill}/"
        if not cid.startswith(prefix):
            raise ValueError(cid)
        path = package / "capabilities" / (cid[len(prefix):] + ".v1.toml")
        if f'id = "{cid}"' not in path.read_text():
            raise ValueError(f"contract mismatch: {path}")
    return ids


def plan(catalog, requested):
    selected = resolve(catalog, requested)
    modules, host, thor, external = {}, {}, {}, {}
    configs = {}
    for name in selected:
        configs.update(catalog[name].get("skill_config", {}))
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
    return dict(selected=selected, modules=modules, host=host, thor=thor, configs=configs, external=external)


def render(result, output):
    template = read(DEPLOY / "robonix_manifest.yaml")
    if os.getenv("ROBONIX_ADVERTISE_HOST") == "127.0.0.1":
        for service in ("atlas", "soma"):
            component = template["system"][service]
            component["listen"] = component["listen"].replace("0.0.0.0:", "127.0.0.1:")
    skills = {s["name"]: s for s in template["skill"]}
    for name, config in result["configs"].items():
        skills[name] = dict(name=name, path=f"../../skills/{name}", config=config)
    template["skill"] = [skills[name] for name in result["thor"]]
    output.mkdir(parents=True, exist_ok=True)
    for entry in template["skill"]:
        entry["path"] = os.path.relpath(DEPLOY / entry["path"], output)
    soma = template["system"]["soma"]
    soma["robot_yaml"] = os.path.relpath(DEPLOY / soma["robot_yaml"], output)
    (output / "robonix_manifest.yaml").write_text(yaml.safe_dump(template, sort_keys=False))
    (output / "plan.json").write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["list", "check", "plan", "render"])
    parser.add_argument("plugins", nargs="*")
    args = parser.parse_args()
    catalog = discover()
    if args.action == "list":
        for name, item in catalog.items():
            print(name, item["description"])
    elif args.action == "check":
        for name in catalog:
            result = plan(catalog, [name])
            dirty = [key for key, m in result["modules"].items() if m["dirty"]]
            print(name, "OK", "modified: " + ", ".join(dirty) if dirty else "")
    else:
        if not args.plugins:
            parser.error("select at least one plugin")
        result = plan(catalog, args.plugins)
        if args.action == "render":
            output = ROOT / ".artifacts" / "robot" / "+".join(result["selected"])
            render(result, output)
            print(output)
        else:
            print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    try:
        main()
    except (OSError, KeyError, ValueError, subprocess.CalledProcessError, yaml.YAMLError) as exc:
        sys.exit(str(exc))
