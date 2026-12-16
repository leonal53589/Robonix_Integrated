"""Run one foreground entry or orchestrated robot profile without auto-enabling hardware motion."""
import argparse
try:
    import fcntl
except ImportError:
    fcntl = None
import json
import os
from pathlib import Path
import subprocess
import sys

from manage import APP, ROOT, discover, plan, plan_robot_config, render


def _artifact_dir(result):
    name = result.get("robot_id") or "+".join(result["selected"])
    return ROOT / ".artifacts/robot" / name


def command(result, target, prompt=""):
    env = os.environ.copy()
    cwd = ROOT
    env.update(
        NAV_WORKSPACE=str(ROOT / "modules/project_slam"),
        LIGHTNAV_TOKEN_PATH=str(ROOT / "modules/results/console/session_8090.token"),
    )
    if target in result["external"]:
        spec = result["external"][target]
        env.update(spec.get("env", {}))
        cwd = ROOT / spec["cwd"]
        args = list(spec["argv"])
        if target == "vla":
            args[0] = sys.executable
            canonical_client = ROOT / "modules/SongLing_Arm/policies/openpi/packages/openpi-client/src"
            client = canonical_client if canonical_client.is_dir() else (ROOT / "modules/SongLing_Arm/vla/packages/openpi-client/src")
            extra = os.pathsep.join([str(ROOT / "modules/SongLing_Arm"), str(client)])
            env["PYTHONPATH"] = extra + os.pathsep + env.get("PYTHONPATH", "")
            args += ["--prompt", prompt]
    elif target == "console" and "embodied" in result["selected"]:
        args = ["python3", "modules/Embodied_Navigation/deploy/thor/robotctl.py", "serve"]
    elif target == "web" and "system" in result["selected"]:
        env.setdefault("WEB_HOST", "127.0.0.1")
        args = ["bash", str(APP / "scripts/start_web_console.sh")]
    elif target in ("boot", "shutdown", "up", "down"):
        output = _artifact_dir(result)
        is_start = target in ("boot", "up")
        if is_start or env.get("ROBONIX_ADVERTISE_HOST"):
            host = env.get("ROBONIX_ADVERTISE_HOST")
            if not host:
                raise ValueError("set ROBONIX_ADVERTISE_HOST (e.g. 127.0.0.1 or Thor IP)")
            if host == "127.0.0.1":
                env["ROBONIX_PROVIDER_BIND_HOST"] = host
            env.setdefault("ROBONIX_EXECUTOR_LISTEN", host + ":50061")
            if is_start:
                render(result, output)
        manifest = output / "robonix_manifest.yaml"
        if not manifest.is_file():
            raise ValueError("no rendered manifest for this selection")
        rbnx_cmd = "boot" if is_start else "shutdown"
        args = ["rbnx", rbnx_cmd, "-f", str(manifest)]
    else:
        raise ValueError(f"{target} is not enabled in this selection")
    return args, cwd, env


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("target")
    parser.add_argument("plugins", nargs="*")
    parser.add_argument("-c", "--config", default="", help="Robot role name or path to configs/robots/*.yaml")
    parser.add_argument("--prompt", default="")
    parser.add_argument("--dry-run", action="store_true", help="Render/validate and print command without launching")
    options = parser.parse_args()

    catalog = discover()
    if options.config:
        result = plan_robot_config(options.config, catalog=catalog)
    else:
        result = plan(catalog, options.plugins or [options.target])

    if options.target == "plan":
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return
    if options.target == "render":
        output = _artifact_dir(result)
        render(result, output)
        print(output)
        return

    args, cwd, env = command(result, options.target, options.prompt)
    if options.dry_run:
        print(json.dumps({"cwd": str(cwd), "argv": args, "robot_id": result.get("robot_id", ""), "skills": list(result["thor"])}, ensure_ascii=False, indent=2))
        return

    locks = []
    if options.target in result["external"] or options.target == "console":
        owner = "embodied" if options.target == "console" else options.target
        for resource in catalog.get(owner, {}).get("exclusive", []):
            lock = (
                Path(os.getenv("XDG_RUNTIME_DIR", str(Path.home())))
                / f".robonix-{resource}.lock"
            ).open("a+b")
            try:
                if fcntl is not None:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                else:
                    import msvcrt

                    if lock.tell() == 0:
                        lock.write(b"\0")
                        lock.flush()
                    lock.seek(0)
                    msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            except (BlockingIOError, OSError):
                sys.exit(f"resource busy: {resource}")
            locks.append(lock)
    for lock in locks:
        os.set_inheritable(lock.fileno(), True)
    os.chdir(cwd)
    os.execvpe(args[0], args, env)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, subprocess.CalledProcessError) as exc:
        sys.exit(str(exc))
