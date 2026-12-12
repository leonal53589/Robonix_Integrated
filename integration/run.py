"""Run one foreground entry for a validated selection. No automatic motion commands."""
import argparse
import fcntl
import os
from pathlib import Path
import subprocess
import sys

from manage import APP, ROOT, discover, plan, render


def command(result, target, prompt):
    env = os.environ.copy()
    cwd = ROOT
    env.update(NAV_WORKSPACE=str(ROOT / "modules/project_slam"),
               LIGHTNAV_TOKEN_PATH=str(ROOT / "modules/results/console/session_8090.token"))
    if target in result["external"]:
        spec = result["external"][target]
        env.update(spec.get("env", {}))
        cwd = ROOT / spec["cwd"]
        args = list(spec["argv"])
        if target == "vla":
            args[0] = sys.executable
            client = ROOT / "modules/SongLing_Arm/vla/packages/openpi-client/src"
            env["PYTHONPATH"] = str(client) + os.pathsep + env.get("PYTHONPATH", "")
            args += ["--prompt", prompt]
    elif target == "console" and "embodied" in result["selected"]:
        args = ["python3", "modules/Embodied_Navigation/deploy/thor/robotctl.py", "serve"]
    elif target == "web" and "system" in result["selected"]:
        env.setdefault("WEB_HOST", "127.0.0.1")
        args = ["bash", str(APP / "scripts/start_web_console.sh")]
    elif target in ("boot", "shutdown"):
        output = ROOT / ".artifacts/robot" / "+".join(result["selected"])
        if target == "boot" or env.get("ROBONIX_ADVERTISE_HOST"):
            host = env.get("ROBONIX_ADVERTISE_HOST")
            if not host:
                raise ValueError("set ROBONIX_ADVERTISE_HOST to the Thor address")
            if host == "127.0.0.1":
                env["ROBONIX_PROVIDER_BIND_HOST"] = host
            env.setdefault("ROBONIX_EXECUTOR_LISTEN", host + ":50061")
            if target == "boot":
                render(result, output)
        manifest = output / "robonix_manifest.yaml"
        if not manifest.is_file():
            raise ValueError("no rendered manifest for this selection")
        args = ["rbnx", target, "-f", str(manifest)]
    else:
        raise ValueError(f"{target} is not enabled in this selection")
    return args, cwd, env


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("target")
    parser.add_argument("plugins", nargs="*")
    parser.add_argument("--prompt", default="")
    options = parser.parse_args()
    catalog = discover()
    result = plan(catalog, options.plugins or [options.target])
    args, cwd, env = command(result, options.target, options.prompt)
    # A lock follows the foreground process. It does not cover programs started elsewhere.
    owner = "embodied" if options.target == "console" else options.target
    locks = []
    if options.target in result["external"] or options.target == "console":
        for resource in catalog[owner].get("exclusive", []):
            lock = (Path(os.getenv("XDG_RUNTIME_DIR", str(Path.home()))) /
                    f".robonix-{resource}.lock").open("a")
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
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
