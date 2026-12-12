#!/usr/bin/env python3
# SPDX-License-Identifier: MulanPSL-2.0
"""Station B Windows subscriber/bridge for Robot A (nav + arm) completion events.

Uses Python 3 stdlib only (no extra dependencies) to subscribe via:
  - sse:     GET http://<robot-a-supervisor>:8099/api/completions/stream
  - poll:    GET http://<robot-a-supervisor>:8099/api/completions
  - webhook: HTTP POST receiver on http://0.0.0.0:<port>/api/handoff
When a new SUCCEEDED event arrives, triggers Station B's PiPER arm (or local Robonix/VLA command).
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from piper_windows_arm import run_arm_lift


class EventTrigger:
    """Deduplicating dispatcher invoked when Robot A publishes completion."""

    def __init__(self, args: argparse.Namespace) -> None:
        self.args = args
        self._seen_event_ids: set[str] = set()
        self.triggered_count = 0

    def handle_event(self, event: dict[str, Any]) -> dict[str, Any]:
        event_id = str(event.get("event_id") or "")
        if event_id and event_id in self._seen_event_ids:
            return {"ignored": True, "reason": "duplicate event_id", "event_id": event_id}
        if event_id:
            self._seen_event_ids.add(event_id)

        print("\n[station-b] received Robot A completion event:")
        print(json.dumps(event, ensure_ascii=False, indent=2))

        if not event.get("ok") or event.get("status") != "SUCCEEDED":
            print(f"[station-b] skipping Station B arm trigger (status={event.get('status')!r})")
            return {"triggered": False, "reason": f"status={event.get('status')}"}

        self.triggered_count += 1
        if self.args.exec_cmd:
            env = dict(os.environ)
            env["ROBONIX_HANDOFF_EVENT_JSON"] = json.dumps(event, ensure_ascii=False)
            print(f"[station-b] running custom Robonix/VLA command: {self.args.exec_cmd}")
            proc = subprocess.run(
                self.args.exec_cmd,
                shell=True,
                env=env,
                check=False,
            )
            return {"triggered": True, "mode": "exec_cmd", "returncode": proc.returncode}

        print(
            f"[station-b] triggering Station B PiPER arm "
            f"(mock={self.args.mock}, bustype={self.args.bustype}, channel={self.args.channel}, "
            f"J{self.args.joint} {self.args.delta_deg:+.1f}deg) ..."
        )
        res = run_arm_lift(
            channel=self.args.channel,
            bustype=self.args.bustype,
            bitrate=self.args.bitrate,
            joint_index=self.args.joint,
            delta_deg=self.args.delta_deg,
            speed_pct=self.args.speed_pct,
            hold_s=self.args.hold_s,
            mock=self.args.mock,
        )
        print("[station-b] PiPER arm result:")
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return {"triggered": True, "mode": "piper_sdk", "result": res}


def _open_no_proxy(req: urllib.request.Request, timeout: float):
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    return opener.open(req, timeout=timeout)


def run_sse(args: argparse.Namespace, trigger: EventTrigger) -> int:
    last_seq = args.after_seq
    print(f"[station-b] subscribing SSE stream: {args.url} (after_seq={last_seq}) ...")
    while True:
        sep = "&" if "?" in args.url else "?"
        stream_url = f"{args.url}{sep}after_seq={last_seq}"
        req = urllib.request.Request(stream_url, headers={"Accept": "text/event-stream"})
        try:
            with _open_no_proxy(req, timeout=30.0) as resp:
                data_lines: list[str] = []
                for raw in resp:
                    line = raw.decode("utf-8", errors="replace").rstrip("\r\n")
                    if line == "":
                        if data_lines:
                            payload_str = "\n".join(data_lines)
                            data_lines.clear()
                            ev = json.loads(payload_str)
                            seq = int(ev.get("seq") or 0)
                            if seq > last_seq:
                                last_seq = seq
                            trigger.handle_event(ev)
                            if args.once and trigger.triggered_count >= 1:
                                return 0
                        continue
                    if line.startswith(":"):
                        continue
                    if line.startswith("data:"):
                        data_lines.append(line[5:].lstrip())
        except KeyboardInterrupt:
            return 0
        except Exception as exc:  # noqa: BLE001
            print(f"[station-b] SSE disconnected ({exc}); reconnecting in 2s ...", file=sys.stderr)
            time.sleep(2.0)


def run_poll(args: argparse.Namespace, trigger: EventTrigger) -> int:
    last_seq = args.after_seq
    print(f"[station-b] polling JSON feed: {args.url} (after_seq={last_seq}) ...")
    while True:
        sep = "&" if "?" in args.url else "?"
        poll_url = f"{args.url}{sep}after_seq={last_seq}"
        req = urllib.request.Request(poll_url)
        try:
            with _open_no_proxy(req, timeout=10.0) as resp:
                body = json.loads(resp.read().decode("utf-8"))
                for ev in body.get("completions") or []:
                    seq = int(ev.get("seq") or 0)
                    if seq > last_seq:
                        last_seq = seq
                    trigger.handle_event(ev)
                    if args.once and trigger.triggered_count >= 1:
                        return 0
        except KeyboardInterrupt:
            return 0
        except Exception as exc:  # noqa: BLE001
            print(f"[station-b] poll error ({exc}); retrying in 2s ...", file=sys.stderr)
        time.sleep(args.poll_s)


def run_webhook(args: argparse.Namespace, trigger: EventTrigger) -> int:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *a: Any) -> None:
            return

        def do_POST(self) -> None:
            if self.path not in ("/api/handoff", "/handoff", "/"):
                self.send_error(HTTPStatus.NOT_FOUND)
                return
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length) if length > 0 else b"{}"
            ev = json.loads(raw.decode("utf-8"))
            res = trigger.handle_event(ev)
            out = json.dumps({"acknowledged": True, **res}, ensure_ascii=False).encode("utf-8")
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(out)))
            self.end_headers()
            self.wfile.write(out)

    server = ThreadingHTTPServer((args.host, args.port), Handler)
    print(f"[station-b] webhook listening on http://{args.host}:{args.port}/api/handoff ...")
    try:
        if args.once:
            while trigger.triggered_count < 1:
                server.handle_request()
            return 0
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=["sse", "poll", "webhook"], default="sse")
    parser.add_argument(
        "--url",
        default="http://100.93.126.50:8099/api/completions/stream",
        help="Supervisor SSE stream URL (--mode sse) or JSON URL (--mode poll).",
    )
    parser.add_argument("--after-seq", type=int, default=0, help="Replay only events with seq > after-seq.")
    parser.add_argument("--poll-s", type=float, default=1.0)
    parser.add_argument("--host", default="0.0.0.0", help="Webhook listen host (--mode webhook).")
    parser.add_argument("--port", type=int, default=8100, help="Webhook listen port (--mode webhook).")
    parser.add_argument("--once", action="store_true", help="Exit after triggering once.")

    # Station B PiPER SDK / custom Robonix command settings
    parser.add_argument("--exec-cmd", default="", help="Optional shell command (e.g. Windows Robonix/VLA script) to run instead of default lift.")
    parser.add_argument("--mock", action="store_true", help="Dry-run PiPER arm trigger without opening CAN.")
    parser.add_argument("--channel", default="0", help="Windows CAN channel (e.g. 0 for gs_usb, COM5 for slcan, can0 on Linux/WSL2).")
    parser.add_argument("--bustype", default="gs_usb", help="python-can bustype: gs_usb | slcan | pcan | canalystii | socketcan.")
    parser.add_argument("--bitrate", type=int, default=1000000)
    parser.add_argument("--joint", type=int, default=2)
    parser.add_argument("--delta-deg", type=float, default=15.0)
    parser.add_argument("--speed-pct", type=int, default=15)
    parser.add_argument("--hold-s", type=float, default=1.0)
    args = parser.parse_args()

    trigger = EventTrigger(args)
    if args.mode == "sse":
        return run_sse(args, trigger)
    if args.mode == "poll":
        return run_poll(args, trigger)
    return run_webhook(args, trigger)


if __name__ == "__main__":
    raise SystemExit(main())
