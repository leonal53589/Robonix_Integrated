"""One active request per provider. Never infer a physical stop from a client exit."""
import json
import math
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import uuid

HERE = Path(__file__).resolve().parent


class Jobs:
    def __init__(self, name):
        self.name = name
        self.config = {}
        self.lock = threading.Lock()
        self.active = False
        self.initialized = False
        self.history = {}
        self.worker = None
        self.abort = threading.Event()

    def initialize(self):
        with self.lock:
            self.initialized = True

    def activate(self):
        with self.lock:
            self.active = True
            self.initialized = True

    def stop(self):
        with self.lock:
            self.active = False
            self.initialized = False
            self.abort.set()
            worker = self.worker
        if worker:
            worker.join(10)

    def command(self, req):
        if not req.task_id.strip() or len(req.task_id) > 128 or not 0 < req.timeout_s <= 300:
            raise ValueError("require task_id and timeout_s in (0,300]")
        if self.name == "classic_nav":
            pose = (req.x, req.y, req.yaw)
            if not all(map(math.isfinite, pose)):
                raise ValueError("invalid map pose")
            if not req.mock_mode and (not self.active or self.config.get("allow_nav2") is not True):
                raise ValueError("Nav2 dispatch requires activation and deployment permission")
            return ["docker", "exec", "-i", "ranger-odin-navigation", "bash", "-c",
                    'source /opt/ros/humble/setup.bash && exec python3 -u -c "$@"',
                    "nav2", (HERE / "nav2_goal.py").read_text(), *map(str, pose), str(req.timeout_s)]
        if not req.prompt.strip() or len(req.prompt) > 1024 or not 1 <= req.steps <= 50:
            raise ValueError("require prompt and 1..50 steps")
        return [sys.executable, str(HERE / "infer_actions.py"), req.prompt,
                str(req.steps), str(int(self.config.get("port", 8000)))]

    def start(self, req):
        reply = dict(accepted=False, run_id="", task_id=req.task_id, state="REJECTED")
        with self.lock:
            if not self.initialized or (self.worker and self.worker.is_alive()):
                return dict(reply, detail="inactive or busy")
            try:
                command = self.command(req)
            except ValueError as exc:
                return dict(reply, detail=str(exc))
            key = uuid.uuid4().hex
            if len(self.history) >= 64:
                del self.history[next(iter(self.history))]
            reply.update(accepted=True, run_id=key, state="RUNNING",
                         detail="mock" if req.mock_mode else "submitted")
            self.history[key] = dict(task_id=req.task_id, state="RUNNING", detail=reply["detail"],
                                     start=time.monotonic(), result_json="")
            self.abort.clear()
            self.worker = threading.Thread(target=self.run, args=(key, command, req), daemon=True)
            self.worker.start()
            return reply

    def status(self, key):
        with self.lock:
            job = self.history.get(key)
            if not job:
                return dict(known=False, run_id=key, task_id="", state="UNKNOWN",
                            detail="unknown run", elapsed_s=0., result_json="")
            return dict(known=True, run_id=key, task_id=job["task_id"], state=job["state"],
                        detail=job["detail"], result_json=job["result_json"],
                        elapsed_s=job.get("end", time.monotonic()) - job["start"])

    def cancel(self, key):
        with self.lock:
            job = self.history.get(key)
            if job and job["state"] == "RUNNING":
                self.abort.set()
                job.update(state="CANCELING", detail="cancel requested")
                return dict(accepted=True, run_id=key, state="CANCELING", detail=job["detail"])
            return dict(accepted=False, run_id=key, state="UNKNOWN" if not job else job["state"],
                        detail="no matching running job")

    def run(self, key, command, req):
        try:
            if req.mock_mode:
                canceled = self.abort.wait(min(0.75, req.timeout_s))
                state = "CANCELED" if canceled else ("TIMEOUT" if req.timeout_s < 0.75 else "SUCCEEDED")
                result = {"state": state, "detail": "mock only"}
            else:
                result = self.execute(command, req.timeout_s)
        except Exception as exc:
            result = dict(state="FAILED", detail=str(exc)[:500])
        with self.lock:
            self.history[key].update(state=result["state"], detail=result["detail"],
                                     end=time.monotonic(), result_json=json.dumps(result))

    def execute(self, command, timeout):
        deadline = time.monotonic() + timeout
        with tempfile.TemporaryFile() as log, subprocess.Popen(
                command, stdin=subprocess.PIPE, stdout=log, stderr=subprocess.STDOUT) as proc:
            reason = None
            while proc.poll() is None:
                if self.abort.wait(.05) or time.monotonic() >= deadline:
                    reason = "CANCELED" if self.abort.is_set() else "TIMEOUT"
                    proc.stdin.close()
                    if self.name == "vla":
                        proc.terminate()
                    try:
                        proc.wait(7)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                        raise RuntimeError("worker unresponsive, verify stop locally")
                    break
            if reason and self.name == "vla":
                return dict(state=reason, detail="inference stopped")
            log.seek(max(0, log.tell() - 65536))
            output = log.read().decode(errors="replace").strip()
            if proc.returncode or not output:
                raise RuntimeError("worker failed, verify outcome: " + output[-380:])
            result = json.loads(output.splitlines()[-1])
            if reason == "TIMEOUT" and result["state"] == "CANCELED":
                result["state"] = "TIMEOUT"
            return result
