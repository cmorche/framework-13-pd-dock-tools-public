#!/usr/bin/env python3
"""
anker778_cli.py — Read-only Linux inspection & diagnostics CLI for the
Anker 778 Thunderbolt 4 Docking Station (Model A83A9).

Interfaces supported:
  - HID MCU (291a:83a9, Report ID 0x95): GetDomain, ReadSslCrc32, ReadSsl,
    CheckNet (opt-in), and passive async Log (0xBF) stream listener.
  - Infineon EZ-PD DMC (291a:03a9) & Goshen Ridge TB4 (01ea:83a9) via fwupd + sysfs.

All destructive / flash-writing opcodes (Burn, WriteFW, WriteSSL, SetDomain,
ResetDomain, Reboot, Recover) are intentionally excluded.
"""

from __future__ import annotations

import argparse
import glob
import json
import os
import select
import struct
import subprocess
import sys
import time
import zlib
from pathlib import Path
from typing import Any

VID_ANKER = "291a"
PID_778_HID = "83a9"
PID_778_DMC = "03a9"

REPORT_ID = 0x95  # 149
MIN_LENGTH = 6
MAX_LENGTH = 64
PAYLOAD_MAX = 58

# Verified A83A9 (class Qt / enum ut) read-only command opcodes
CMD_GET_DOMAIN = 17      # 0x11
CMD_CHECK_NET = 18       # 0x12
CMD_READ_SSL = 49        # 0x31
CMD_READ_SSL_CRC32 = 50  # 0x32
CMD_BURN_RESULT = 84     # 0x54 (async event)
CMD_LOG = 191            # 0xBF (async event)

ERROR_CODES = {
    0: "No Error",
    1: "Busy",
    2: "Package Checksum not Match",
    3: "File CRC32 Not Match",
    4: "File system error cannot update",
    5: "Not Support command while Debug mode",
    6: "Not Support command while USB update mode",
    7: "Checksum Error",
    8: "Firmware Update not Start",
    9: "Report ID not supported",
    10: "Packet length out of range",
    16: "Firmware update already in progress",
    17: "Network error",
    18: "Backend/server error",
}


def xor_checksum(buf: bytes | bytearray) -> int:
    c = 0
    for b in buf:
        c ^= b
    return c & 0xFF


def hid_version_convert(bcd_hex: str) -> str:
    """Matches Anker Dock Manager Qt.hidVersionConvert(bcdDevice)."""
    val = int(bcd_hex, 16)
    n3 = (val >> 12) & 0xF
    n2 = (val >> 8) & 0xF
    n1 = (val >> 4) & 0xF
    n0 = val & 0xF
    prefix = "" if n3 == 0 else str(n3)
    return f"{prefix}{n2}.{n1}.{n0}"


def find_anker778_hidraw() -> tuple[Path | None, dict[str, str]]:
    """Locate the /dev/hidrawN node and metadata for 291a:83a9."""
    for hdev in sorted(glob.glob("/sys/bus/hid/devices/*")):
        uevent_path = Path(hdev) / "uevent"
        if not uevent_path.exists():
            continue
        meta: dict[str, str] = {}
        for line in uevent_path.read_text(errors="replace").splitlines():
            if "=" in line:
                k, v = line.split("=", 1)
                meta[k] = v
        hid_id = meta.get("HID_ID", "").lower()
        if f"0000{VID_ANKER}:0000{PID_778_HID}" in hid_id:
            hidraw_dir = Path(hdev) / "hidraw"
            if hidraw_dir.exists():
                entries = sorted(hidraw_dir.iterdir())
                if entries:
                    return Path("/dev") / entries[0].name, meta
    return None, {}


def build_hid_request(cmd: int, payload: bytes = b"") -> bytes:
    if len(payload) > PAYLOAD_MAX:
        raise ValueError(f"Payload too large for single frame: {len(payload)} > {PAYLOAD_MAX}")
    pkt = bytearray(MAX_LENGTH)
    total_len = MIN_LENGTH + len(payload)
    pkt[0] = REPORT_ID
    pkt[1] = 0x00
    pkt[2] = cmd & 0xFF
    pkt[3] = 0x00  # packetCountdown
    pkt[4] = total_len & 0xFF
    pkt[5 : 5 + len(payload)] = payload
    pkt[total_len - 1] = xor_checksum(pkt[: total_len - 1])
    return bytes(pkt)


def parse_hid_response(raw: bytes) -> dict[str, Any]:
    if len(raw) < MIN_LENGTH or raw[0] != REPORT_ID:
        raise ValueError(f"Unexpected HID frame header: {raw[:8].hex()}")
    total_len = raw[4]
    if total_len < MIN_LENGTH or total_len > len(raw):
        raise ValueError(f"Invalid frame length {total_len} (raw len {len(raw)})")
    calc = xor_checksum(raw[: total_len - 1])
    got = raw[total_len - 1]
    if calc != got:
        raise ValueError(f"Checksum mismatch: got 0x{got:02x}, expected 0x{calc:02x}")
    return {
        "fid": raw[1],
        "cmd": raw[2],
        "countdown": raw[3],
        "data": raw[5 : total_len - 1],
        "raw": raw[:total_len],
    }


class Anker778HidClient:
    def __init__(self, dev_path: Path) -> None:
        self.dev_path = dev_path
        self.fd: int | None = None

    def __enter__(self) -> "Anker778HidClient":
        self.fd = os.open(str(self.dev_path), os.O_RDWR | os.O_NONBLOCK)
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        if self.fd is not None:
            os.close(self.fd)
            self.fd = None

    def drain(self) -> None:
        assert self.fd is not None
        while True:
            r, _, _ = select.select([self.fd], [], [], 0.02)
            if not r:
                break
            try:
                os.read(self.fd, 128)
            except BlockingIOError:
                break

    def request(self, cmd: int, payload: bytes = b"", timeout: float = 2.0) -> bytes:
        assert self.fd is not None
        self.drain()
        frame = build_hid_request(cmd, payload)
        written = os.write(self.fd, frame)
        if written <= 0:
            raise OSError("Failed to write HID report")

        chunks = bytearray()
        deadline = time.monotonic() + timeout
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(f"Timed out waiting for response to cmd 0x{cmd:02x}")
            r, _, _ = select.select([self.fd], [], [], remaining)
            if not r:
                raise TimeoutError(f"Timed out waiting for response to cmd 0x{cmd:02x}")
            raw = os.read(self.fd, 128)
            if not raw:
                continue
            try:
                parsed = parse_hid_response(raw)
            except ValueError:
                continue
            if parsed["cmd"] != cmd:
                continue
            chunks.extend(parsed["data"])
            if parsed["countdown"] == 0:
                return bytes(chunks)


def read_sysfs_hardware_summary() -> dict[str, Any]:
    summary: dict[str, Any] = {"thunderbolt": {}, "usb_devices": []}

    # Thunderbolt 0-2
    for d in sorted(glob.glob("/sys/bus/thunderbolt/devices/*")):
        dp = Path(d)
        vid = (dp / "vendor").read_text().strip() if (dp / "vendor").exists() else ""
        did = (dp / "device").read_text().strip() if (dp / "device").exists() else ""
        if vid.lower() in ("0x1ea", "0x01ea") and did.lower() == "0x83a9":
            tb: dict[str, Any] = {"sysfs_path": str(dp)}
            for attr in (
                "vendor_name",
                "device_name",
                "unique_id",
                "nvm_version",
                "generation",
                "rx_speed",
                "tx_speed",
                "rx_lanes",
                "tx_lanes",
                "authorized",
            ):
                p = dp / attr
                if p.exists():
                    tb[attr] = p.read_text().strip()
            summary["thunderbolt"] = tb

    # Anker USB devices (291a:83a9 and 291a:03a9)
    for u in sorted(glob.glob("/sys/bus/usb/devices/*")):
        up = Path(u)
        if not (up / "idVendor").exists():
            continue
        vid = (up / "idVendor").read_text().strip().lower()
        pid = (up / "idProduct").read_text().strip().lower()
        if vid == VID_ANKER and pid in (PID_778_HID, PID_778_DMC):
            bcd = (up / "bcdDevice").read_text().strip()
            entry = {
                "sysfs_path": str(up),
                "vid_pid": f"{vid}:{pid}",
                "bcdDevice": bcd,
                "product": (up / "product").read_text().strip() if (up / "product").exists() else "",
                "serial": (up / "serial").read_text().strip() if (up / "serial").exists() else "",
                "speed_mbps": (up / "speed").read_text().strip() if (up / "speed").exists() else "",
            }
            if pid == PID_778_HID:
                entry["anker_mcu_version"] = hid_version_convert(bcd)
            summary["usb_devices"].append(entry)

    return summary


def query_fwupd_anker() -> list[dict[str, Any]]:
    try:
        proc = subprocess.run(
            ["fwupdmgr", "get-devices", "--json"],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        if proc.returncode != 0 or not proc.stdout.strip():
            return []
        data = json.loads(proc.stdout)
        out = []
        for dev in data.get("Devices", []):
            blob = json.dumps(dev).lower()
            if any(k in blob for k in ("291a", "01ea", "83a9", "03a9", "anker", "ccgx_dmc")):
                out.append(
                    {
                        "Name": dev.get("Name"),
                        "Plugin": dev.get("Plugin"),
                        "Version": dev.get("Version"),
                        "Vendor": dev.get("Vendor"),
                        "Serial": dev.get("Serial"),
                        "Summary": dev.get("Summary"),
                        "Guid": dev.get("Guid"),
                        "Flags": dev.get("Flags"),
                    }
                )
        return out
    except Exception:
        return []


def query_hid_status(dev_path: Path, include_ssl_dump: bool = False, check_net: bool = False) -> dict[str, Any]:
    res: dict[str, Any] = {"hidraw": str(dev_path)}
    try:
        with Anker778HidClient(dev_path) as client:
            # 1. GetDomain (0x11)
            try:
                raw_dom = client.request(CMD_GET_DOMAIN, timeout=2.0)
                status = raw_dom[0] if raw_dom else -1
                domain = raw_dom[1:].rstrip(b"\x00").decode("utf-8", errors="replace") if status == 0 else ""
                res["get_domain"] = {
                    "status": status,
                    "status_text": ERROR_CODES.get(status, f"Unknown ({status})"),
                    "domain": domain,
                    "raw_hex": raw_dom.hex(),
                }
            except Exception as e:
                res["get_domain"] = {"error": str(e)}

            # 2. ReadSslCrc32 (0x32)
            try:
                raw_crc = client.request(CMD_READ_SSL_CRC32, timeout=2.0)
                status = raw_crc[0] if raw_crc else -1
                crc_bytes = raw_crc[1:5] if len(raw_crc) >= 5 else b""
                is_empty = crc_bytes == b"\xff\xff\xff\xff" or len(crc_bytes) == 0
                res["ssl_crc32"] = {
                    "status": status,
                    "status_text": ERROR_CODES.get(status, f"Unknown ({status})"),
                    "empty": is_empty,
                    "crc32_raw_hex": crc_bytes.hex(),
                    "crc32_le": f"0x{struct.unpack('<I', crc_bytes)[0]:08x}" if len(crc_bytes) == 4 else None,
                    "crc32_be": f"0x{struct.unpack('>I', crc_bytes)[0]:08x}" if len(crc_bytes) == 4 else None,
                }
            except Exception as e:
                res["ssl_crc32"] = {"error": str(e)}

            # 3. Optional ReadSsl (0x31)
            if include_ssl_dump:
                try:
                    raw_ssl = client.request(CMD_READ_SSL, timeout=4.0)
                    status = raw_ssl[0] if raw_ssl else -1
                    cert_bytes = raw_ssl[1:] if status == 0 else b""
                    res["read_ssl"] = {
                        "status": status,
                        "status_text": ERROR_CODES.get(status, f"Unknown ({status})"),
                        "length": len(cert_bytes),
                        "computed_crc32": f"0x{zlib.crc32(cert_bytes) & 0xFFFFFFFF:08x}" if cert_bytes else None,
                        "preview": cert_bytes[:256].decode("utf-8", errors="replace"),
                    }
                except Exception as e:
                    res["read_ssl"] = {"error": str(e)}

            # 4. Optional CheckNet (0x12)
            if check_net:
                try:
                    raw_net = client.request(CMD_CHECK_NET, timeout=20.0)
                    status = raw_net[0] if raw_net else -1
                    res["check_net"] = {
                        "status": status,
                        "status_text": ERROR_CODES.get(status, f"Unknown ({status})"),
                        "raw_hex": raw_net.hex(),
                    }
                except Exception as e:
                    res["check_net"] = {"error": str(e)}
    except PermissionError:
        res["error"] = (
            f"Permission denied opening {dev_path}. Install the udev uaccess rule "
            f"(70-anker-778-hid.rules) or run with sudo."
        )
    except Exception as e:
        res["error"] = str(e)
    return res


def listen_logs(dev_path: Path, duration: float) -> None:
    print(f"Listening passively on {dev_path} for async MCU frames (Log 0xBF / BurnResult 0x54) for {duration:.0f}s...")
    with Anker778HidClient(dev_path) as client:
        assert client.fd is not None
        deadline = time.monotonic() + duration
        while time.monotonic() < deadline:
            r, _, _ = select.select([client.fd], [], [], 0.5)
            if not r:
                continue
            raw = os.read(client.fd, 128)
            if not raw:
                continue
            try:
                parsed = parse_hid_response(raw)
                cmd = parsed["cmd"]
                text = parsed["data"].decode("utf-8", errors="replace")
                print(f"[{time.strftime('%H:%M:%S')}] cmd=0x{cmd:02x} cd={parsed['countdown']} hex={parsed['data'].hex()} ascii={text!r}")
            except Exception as e:
                print(f"[{time.strftime('%H:%M:%S')}] raw={raw.hex()} ({e})")


def main() -> int:
    parser = argparse.ArgumentParser(description="Anker 778 (A83A9) read-only HID & DMC inspector")
    parser.add_argument("--read-ssl", action="store_true", help="Also run ReadSsl (0x31) to dump stored SSL certificate")
    parser.add_argument("--check-net", action="store_true", help="Run CheckNet (0x12) on-dock network/cloud probe (up to 20s)")
    parser.add_argument("--listen-logs", type=float, default=0.0, metavar="SECS", help="Passively listen for async MCU Log (0xBF) frames")
    parser.add_argument("--json", action="store_true", help="Emit JSON output")
    args = parser.parse_args()

    hidraw_path, hid_meta = find_anker778_hidraw()

    if args.listen_logs > 0:
        if not hidraw_path:
            print("Anker 778 HID device (291a:83a9) not found.", file=sys.stderr)
            return 1
        listen_logs(hidraw_path, args.listen_logs)
        return 0

    report: dict[str, Any] = {
        "hardware": read_sysfs_hardware_summary(),
        "fwupd": query_fwupd_anker(),
        "hid_meta": hid_meta,
        "hid_query": query_hid_status(hidraw_path, include_ssl_dump=args.read_ssl, check_net=args.check_net)
        if hidraw_path
        else {"error": "Anker 778 HID device (291a:83a9) not found"},
    }

    if args.json:
        print(json.dumps(report, indent=2))
        return 0

    print("=== Anker 778 (A83A9) Live Hardware & Firmware Summary ===")
    tb = report["hardware"].get("thunderbolt", {})
    if tb:
        print(f"  Thunderbolt : {tb.get('vendor_name')} {tb.get('device_name')}")
        print(f"  NVM Version : {tb.get('nvm_version')}  |  Link: {tb.get('rx_lanes')}x {tb.get('rx_speed')} RX / {tb.get('tx_lanes')}x {tb.get('tx_speed')} TX")
    for u in report["hardware"].get("usb_devices", []):
        extra = f" (MCU v{u['anker_mcu_version']})" if "anker_mcu_version" in u else ""
        print(f"  USB {u['vid_pid']} : {u['product']} | bcd={u['bcdDevice']}{extra} | S/N={u['serial']}")

    print("\n=== fwupd Detected Anker / DMC Components ===")
    if report["fwupd"]:
        for d in report["fwupd"]:
            print(f"  - [{d.get('Plugin')}] {d.get('Name')} | Version={d.get('Version')} | {d.get('Summary') or ''}")
    else:
        print("  (none returned by fwupdmgr)")

    print("\n=== Hidden HID MCU (291a:83a9, Report ID 0x95) Query ===")
    hq = report["hid_query"]
    if "error" in hq:
        print(f"  Error: {hq['error']}")
    else:
        print(f"  Device      : {hq.get('hidraw')}")
        dom = hq.get("get_domain", {})
        if "error" in dom:
            print(f"  GetDomain   : ERROR ({dom['error']})")
        else:
            print(f"  GetDomain   : {dom.get('domain')!r} (status={dom.get('status')} {dom.get('status_text')})")
        crc = hq.get("ssl_crc32", {})
        if "error" in crc:
            print(f"  SSL CRC32   : ERROR ({crc['error']})")
        else:
            state = "EMPTY (0xffffffff)" if crc.get("empty") else f"PRESENT (LE={crc.get('crc32_le')}, raw={crc.get('crc32_raw_hex')})"
            print(f"  SSL CRC32   : {state} (status={crc.get('status')} {crc.get('status_text')})")
        if "read_ssl" in hq:
            rs = hq["read_ssl"]
            print(f"  ReadSsl     : {rs}")
        if "check_net" in hq:
            cn = hq["check_net"]
            print(f"  CheckNet    : {cn}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
