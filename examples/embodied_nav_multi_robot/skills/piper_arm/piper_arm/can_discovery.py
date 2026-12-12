#!/usr/bin/env python3
# SPDX-License-Identifier: MulanPSL-2.0
"""Read-only CAN bus discovery and USB-serial resolution for AgileX PiPER arms."""

from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

DEFAULT_CHASSIS_SERIAL = ""
SYS_NET_ROOT = Path("/sys/class/net")
MILLIDEG_SCALE = 1000.0


@dataclass(frozen=True)
class CanInterfaceInfo:
    """Metadata describing one Linux SocketCAN interface."""

    name: str
    is_up: bool
    is_usb: bool
    usb_serial: str
    device_path: str

    def to_dict(self) -> dict[str, object]:
        return {
            "name": self.name,
            "is_up": self.is_up,
            "is_usb": self.is_usb,
            "usb_serial": self.usb_serial,
            "device_path": self.device_path,
        }


def _read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def _is_can_iface(iface_dir: Path) -> bool:
    if iface_dir.name.startswith("can"):
        return True
    return _read_text(iface_dir / "type") == "280"  # ARPHRD_CAN


def list_can_interfaces(sys_net_root: Path = SYS_NET_ROOT) -> list[CanInterfaceInfo]:
    """Enumerate local SocketCAN interfaces with USB serial metadata."""
    if not sys_net_root.exists():
        return []
    found: list[CanInterfaceInfo] = []
    for entry in sorted(sys_net_root.iterdir(), key=lambda p: p.name):
        if not _is_can_iface(entry):
            continue
        oper = _read_text(entry / "operstate").upper()
        flags_raw = _read_text(entry / "flags")
        iff_up = False
        if flags_raw:
            try:
                iff_up = bool(int(flags_raw, 0) & 0x1)
            except ValueError:
                iff_up = False
        is_up = iff_up or oper == "UP"

        dev_link = entry / "device"
        dev_path = ""
        usb_serial = ""
        is_usb = False
        if dev_link.exists():
            resolved = dev_link.resolve()
            dev_path = str(resolved)
            is_usb = any(
                part.startswith("usb") and part[3:].isdigit() for part in resolved.parts
            )
            if is_usb:
                usb_serial = _read_text(resolved.parent / "serial")

        found.append(
            CanInterfaceInfo(
                name=entry.name,
                is_up=is_up,
                is_usb=is_usb,
                usb_serial=usb_serial,
                device_path=dev_path,
            )
        )
    return found


def resolve_can_interface(
    spec: str,
    *,
    sys_net_root: Path = SYS_NET_ROOT,
    chassis_serial: str = DEFAULT_CHASSIS_SERIAL,
) -> CanInterfaceInfo:
    """Resolve explicit interface name ('can1') or 'serial:<usb_serial>' safely.

    Refuses empty specs or chassis-pinned USB serials to prevent misrouting arm commands.
    """
    clean = spec.strip()
    if not clean:
        raise ValueError("can_interface must be specified explicitly (e.g. 'can1' or 'serial:<usb_serial>')")

    interfaces = list_can_interfaces(sys_net_root=sys_net_root)
    if clean.startswith("serial:"):
        target_serial = clean.split(":", 1)[1].strip()
        if not target_serial:
            raise ValueError("empty USB serial in 'serial:' specification")
        if chassis_serial and target_serial == chassis_serial:
            raise ValueError(f"refusing chassis CAN serial {target_serial!r} for PiPER arm control")
        for item in interfaces:
            if item.usb_serial == target_serial:
                return item
        raise LookupError(f"no CAN interface matches USB serial {target_serial!r}")

    for item in interfaces:
        if item.name == clean:
            if chassis_serial and item.usb_serial == chassis_serial:
                raise ValueError(
                    f"refusing '{clean}' because its USB serial ({item.usb_serial}) belongs to chassis"
                )
            return item
    raise LookupError(f"CAN interface {clean!r} not found")


def _decode_raw_piper_bus(can_name: str, sample_wait_s: float = 0.6) -> dict[str, object]:
    """Listen passively on SocketCAN and decode standard (0x2Ax) or offset (0x2Bx/0x2Cx) PiPER frames."""
    import can
    import struct
    from collections import Counter

    out: dict[str, object] = {
        "rx_frames": 0,
        "err_frames": 0,
        "sample_ids": [],
        "arms": {},
    }
    bus = can.interface.Bus(channel=can_name, interface="socketcan")
    cnt: Counter[int] = Counter()
    latest: dict[int, bytes] = {}
    errs = 0
    try:
        deadline = time.monotonic() + sample_wait_s
        while time.monotonic() < deadline:
            msg = bus.recv(timeout=0.05)
            if msg is None:
                continue
            if msg.is_error_frame:
                errs += 1
            else:
                cnt[msg.arbitration_id] += 1
                latest[msg.arbitration_id] = bytes(msg.data)
    finally:
        bus.shutdown()

    out["rx_frames"] = int(sum(cnt.values()))
    out["err_frames"] = int(errs)
    out["sample_ids"] = [hex(cid) for cid in sorted(cnt)[:16]]

    arms: dict[str, dict[str, object]] = {}
    for base_label, base in (("0x2Ax", 0x2A0), ("0x2Bx", 0x2B0), ("0x2Cx", 0x2C0)):
        has_any = any((base + off) in latest for off in (1, 5, 6, 7))
        if not has_any:
            continue
        arm_info: dict[str, object] = {"feedback_base": base_label}
        if (base + 1) in latest and len(latest[base + 1]) >= 6:
            d = latest[base + 1]
            arm_info["ctrl_mode"] = hex(d[0])
            arm_info["arm_status"] = hex(d[1])
            arm_info["mode_feed"] = hex(d[2])
            arm_info["teach_status"] = hex(d[3])
            arm_info["motion_status"] = hex(d[4])
        if all((base + off) in latest and len(latest[base + off]) == 8 for off in (5, 6, 7)):
            j1, j2 = struct.unpack(">ii", latest[base + 5])
            j3, j4 = struct.unpack(">ii", latest[base + 6])
            j5, j6 = struct.unpack(">ii", latest[base + 7])
            arm_info["joints_deg"] = [
                round(v / MILLIDEG_SCALE, 3) for v in (j1, j2, j3, j4, j5, j6)
            ]
        arms[base_label] = arm_info
    out["arms"] = arms
    return out


def probe_piper_feedback(
    interfaces: Iterable[CanInterfaceInfo],
    *,
    sample_wait_s: float = 0.6,
) -> list[dict[str, object]]:
    """Read-only probe of UP CAN buses for PiPER joint feedback without enabling motors."""
    results: list[dict[str, object]] = []
    for info in interfaces:
        row: dict[str, object] = info.to_dict()
        row["joints_deg"] = None
        row["ctrl_mode"] = None
        row["arm_status"] = None
        row["active_piper"] = False
        row["error"] = ""
        if not info.is_up:
            row["error"] = "interface is DOWN"
            results.append(row)
            continue
        try:
            decoded = _decode_raw_piper_bus(info.name, sample_wait_s=sample_wait_s)
            row.update(decoded)
            arms = decoded.get("arms") or {}
            if arms:
                first = next(iter(arms.values()))
                row["joints_deg"] = first.get("joints_deg")
                row["ctrl_mode"] = first.get("ctrl_mode")
                row["arm_status"] = first.get("arm_status")
                row["active_piper"] = True
        except Exception as exc:  # noqa: BLE001
            row["error"] = str(exc)
        results.append(row)
    return results


def main() -> int:
    all_ifaces = list_can_interfaces()
    print("[can_discovery] all CAN interfaces:")
    print(json.dumps([x.to_dict() for x in all_ifaces], indent=2))
    print("\n[can_discovery] read-only CAN & PiPER feedback probe (all UP interfaces):")
    up_ifaces = [x for x in all_ifaces if x.is_up]
    print(json.dumps(probe_piper_feedback(up_ifaces), indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
