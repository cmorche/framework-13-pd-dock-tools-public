#!/usr/bin/env python3
"""
anker778_inventory.py — Fleet compliance inventory & Ansible local fact script
for Anker 778 Thunderbolt 4 Docking Stations (Model A83A9).

Reads fwupdmgr JSON (ccgx_dmc + intel_usb4/thunderbolt), sysfs USB/Thunderbolt
metadata, and optionally audits the 291a:83a9 HID MCU provisioning state.

Exit codes:
  0 = Compliant (or no policy flags supplied)
  2 = Non-compliant with one or more --min-* / --require-clean-provisioning flags
"""

from __future__ import annotations

import argparse
import glob
import json
import os
import select
import socket
import struct
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

REPORT_ID = 0x95
MIN_LENGTH = 6
MAX_LENGTH = 64
CMD_GET_DOMAIN = 17
CMD_READ_SSL_CRC32 = 50


def parse_ver(v: str | None) -> tuple[int, ...]:
    if not v:
        return ()
    parts = []
    for tok in v.strip().split("."):
        try:
            parts.append(int(tok))
        except ValueError:
            parts.append(0)
    return tuple(parts)


def hid_version_convert(bcd_hex: str) -> str:
    val = int(bcd_hex, 16)
    n3, n2, n1, n0 = (val >> 12) & 0xF, (val >> 8) & 0xF, (val >> 4) & 0xF, val & 0xF
    return f"{'' if n3 == 0 else n3}{n2}.{n1}.{n0}"


def xor_checksum(buf: bytes | bytearray) -> int:
    c = 0
    for b in buf:
        c ^= b
    return c & 0xFF


def audit_hid_provisioning() -> dict[str, Any]:
    dev_path: Path | None = None
    serial = None
    for hdev in sorted(glob.glob("/sys/bus/hid/devices/*")):
        uevent = Path(hdev) / "uevent"
        if not uevent.exists():
            continue
        meta = dict(
            line.split("=", 1)
            for line in uevent.read_text(errors="replace").splitlines()
            if "=" in line
        )
        if "0000291a:000083a9" in meta.get("HID_ID", "").lower():
            serial = meta.get("HID_UNIQ") or None
            hidraw_dir = Path(hdev) / "hidraw"
            if hidraw_dir.exists():
                entries = sorted(hidraw_dir.iterdir())
                if entries:
                    dev_path = Path("/dev") / entries[0].name
                    break

    if not dev_path:
        return {"present": False}

    result: dict[str, Any] = {"present": True, "hidraw": str(dev_path), "unit_serial": serial}
    try:
        fd = os.open(str(dev_path), os.O_RDWR | os.O_NONBLOCK)
        try:
            def xfer(cmd: int) -> bytes:
                pkt = bytearray(MAX_LENGTH)
                pkt[0], pkt[1], pkt[2], pkt[3], pkt[4] = REPORT_ID, 0, cmd, 0, MIN_LENGTH
                pkt[5] = xor_checksum(pkt[:5])
                os.write(fd, pkt)
                deadline = time.monotonic() + 2.0
                out = bytearray()
                while time.monotonic() < deadline:
                    r, _, _ = select.select([fd], [], [], max(0.05, deadline - time.monotonic()))
                    if not r:
                        break
                    raw = os.read(fd, 128)
                    if len(raw) >= MIN_LENGTH and raw[0] == REPORT_ID and raw[2] == cmd:
                        tlen = raw[4]
                        if MIN_LENGTH <= tlen <= len(raw) and xor_checksum(raw[: tlen - 1]) == raw[tlen - 1]:
                            out.extend(raw[5 : tlen - 1])
                            if raw[3] == 0:
                                return bytes(out)
                raise TimeoutError(f"Timeout waiting for HID cmd 0x{cmd:02x}")

            dom = xfer(CMD_GET_DOMAIN)
            crc = xfer(CMD_READ_SSL_CRC32)
            domain_str = dom[1:].rstrip(b"\x00").decode("utf-8", errors="replace") if dom and dom[0] == 0 else None
            crc_bytes = crc[1:5] if crc and crc[0] == 0 and len(crc) >= 5 else b""
            ssl_empty = crc_bytes == b"\xff\xff\xff\xff"
            result["domain"] = domain_str
            result["ssl_cert_present"] = not ssl_empty if crc_bytes else None
            result["ssl_crc32_le"] = f"0x{struct.unpack('<I', crc_bytes)[0]:08x}" if len(crc_bytes) == 4 else None
            result["clean_factory_provisioning"] = (domain_str == "" and ssl_empty)
        finally:
            os.close(fd)
    except PermissionError:
        result["error"] = "permission_denied"
    except Exception as e:
        result["error"] = str(e)
    return result


def collect_inventory(include_hid: bool = True) -> dict[str, Any]:
    record: dict[str, Any] = {
        "schema_version": 1,
        "hostname": socket.gethostname(),
        "collected_at_utc": datetime.now(timezone.utc).isoformat(),
        "dock_detected": False,
        "model": "Anker 778 Thunderbolt Docking Station (A83A9)",
        "serials": {
            "unit_serial": None,
            "dmc_silicon_uid": None,
            "thunderbolt_uuid": None,
        },
        "firmware": {
            "goshen_ridge_nvm": None,
            "dmc_composite": None,
            "dmc": None,
            "ccg5": None,
            "hid_mcu": None,
        },
        "fwupd_components": [],
        "hid_provisioning": None,
    }

    # 1. Query fwupdmgr --json
    try:
        proc = subprocess.run(
            ["fwupdmgr", "get-devices", "--json"],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            fw = json.loads(proc.stdout)
            for dev in fw.get("Devices", []):
                iids = [str(x).upper() for x in (dev.get("InstanceIds") or [])]
                plugin = dev.get("Plugin")
                ver = dev.get("Version")
                matched = False

                if "USB\\VID_291A&PID_03A9" in iids:
                    matched = True
                    record["dock_detected"] = True
                    record["firmware"]["dmc_composite"] = ver
                    record["serials"]["dmc_silicon_uid"] = dev.get("Serial")
                elif "USB\\VID_291A&PID_03A9&CID_00" in iids:
                    matched = True
                    record["dock_detected"] = True
                    record["firmware"]["dmc"] = ver
                elif "USB\\VID_291A&PID_03A9&CID_01" in iids:
                    matched = True
                    record["dock_detected"] = True
                elif "USB\\VID_291A&PID_03A9&CID_02" in iids:
                    matched = True
                    record["dock_detected"] = True
                    record["firmware"]["ccg5"] = ver
                elif "TBT-01EA83A9" in iids or "THUNDERBOLT\\VEN_01EA&DEV_83A9" in iids:
                    matched = True
                    record["dock_detected"] = True
                    if ver and (record["firmware"]["goshen_ridge_nvm"] is None or plugin == "intel_usb4"):
                        record["firmware"]["goshen_ridge_nvm"] = ver

                if matched:
                    record["fwupd_components"].append(
                        {
                            "name": dev.get("Name"),
                            "plugin": plugin,
                            "version": ver,
                            "instance_ids": dev.get("InstanceIds"),
                            "device_id": dev.get("DeviceId"),
                            "flags": dev.get("Flags"),
                        }
                    )
    except Exception as e:
        record["fwupd_error"] = str(e)

    # 2. Supplement with sysfs Thunderbolt UUID & HID MCU version/serial
    for d in sorted(glob.glob("/sys/bus/thunderbolt/devices/*")):
        dp = Path(d)
        vid = (dp / "vendor").read_text().strip().lower() if (dp / "vendor").exists() else ""
        did = (dp / "device").read_text().strip().lower() if (dp / "device").exists() else ""
        if vid in ("0x1ea", "0x01ea") and did == "0x83a9":
            record["dock_detected"] = True
            if (dp / "unique_id").exists():
                record["serials"]["thunderbolt_uuid"] = (dp / "unique_id").read_text().strip()
            if (dp / "nvm_version").exists() and not record["firmware"]["goshen_ridge_nvm"]:
                record["firmware"]["goshen_ridge_nvm"] = (dp / "nvm_version").read_text().strip()

    for u in sorted(glob.glob("/sys/bus/usb/devices/*")):
        up = Path(u)
        if not (up / "idVendor").exists():
            continue
        vid = (up / "idVendor").read_text().strip().lower()
        pid = (up / "idProduct").read_text().strip().lower()
        if vid == "291a" and pid == "83a9":
            record["dock_detected"] = True
            if (up / "bcdDevice").exists():
                record["firmware"]["hid_mcu"] = hid_version_convert((up / "bcdDevice").read_text().strip())
            if (up / "serial").exists():
                record["serials"]["unit_serial"] = (up / "serial").read_text().strip()

    # 3. Optional HID provisioning audit
    if include_hid and record["dock_detected"]:
        record["hid_provisioning"] = audit_hid_provisioning()

    return record


def evaluate_policy(record: dict[str, Any], args: argparse.Namespace) -> list[str]:
    violations: list[str] = []
    if not record["dock_detected"]:
        return violations

    checks = [
        ("dmc", args.min_dmc),
        ("ccg5", args.min_ccg5),
        ("goshen_ridge_nvm", args.min_nvm),
        ("hid_mcu", args.min_mcu),
    ]
    for key, min_v in checks:
        if not min_v:
            continue
        cur = record["firmware"].get(key)
        if not cur:
            violations.append(f"{key}: missing (required >= {min_v})")
        elif parse_ver(cur) < parse_ver(min_v):
            violations.append(f"{key}: {cur} < required {min_v}")

    if args.require_clean_provisioning:
        hp = record.get("hid_provisioning") or {}
        if hp.get("clean_factory_provisioning") is not True:
            violations.append(f"hid_provisioning: not verified clean ({hp})")

    return violations


def main() -> int:
    parser = argparse.ArgumentParser(description="Anker 778 (A83A9) fleet compliance inventory")
    parser.add_argument("--no-hid", action="store_true", help="Skip HID MCU provisioning query")
    parser.add_argument("--min-dmc", help="Minimum required DMC version (e.g. 3.3.0.1746)")
    parser.add_argument("--min-ccg5", help="Minimum required CCG5 version (e.g. 3.3.1.118)")
    parser.add_argument("--min-nvm", help="Minimum required Goshen Ridge NVM version (e.g. 40.85)")
    parser.add_argument("--min-mcu", help="Minimum required HID MCU version (e.g. 1.2.9)")
    parser.add_argument(
        "--require-clean-provisioning",
        action="store_true",
        help="Fail compliance if HID domain is non-empty or a custom SSL cert is installed",
    )
    args = parser.parse_args()

    record = collect_inventory(include_hid=not args.no_hid)
    violations = evaluate_policy(record, args)
    record["compliance"] = {
        "compliant": len(violations) == 0,
        "violations": violations,
    }
    print(json.dumps(record, indent=2))
    return 2 if violations else 0


if __name__ == "__main__":
    raise SystemExit(main())
