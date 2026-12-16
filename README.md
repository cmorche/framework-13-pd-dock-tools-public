# Framework 13 PD Dock Tools

> **Project Write-Up:** [16bit.io/framework-pd-dock-tools](https://16bit.io/framework-pd-dock-tools) &bull; **Upstream `fwupd` PR:** [fwupd/fwupd#11614](https://github.com/fwupd/fwupd/pull/11614)

Hardware reverse-engineering report, Linux `fwupd` + HID management CLI, fleet compliance deployment pack, Framework Laptop 13 (`lilac`) EC USB-PD VDM power-button patch, and companion RP2040/ESP32-S3 + FUSB302B USB-C PD power-button firmware.

---

## Repository Structure

```text
.
├── docs/
│   ├── anker_778_inspection.md          # Full silicon, DROM, PCIe, USB, MST & MCU analysis
│   └── framework_16_and_intel_port.md     # Framework 16 (lotus/tulip) & Intel (hx20/hx30) notes
├── anker-778-tools/
│   ├── anker778_cli.py                  # Read-only HID (0x95) + fwupd DMC + sysfs inspector
│   ├── anker778_inventory.py            # Fleet compliance JSON inventory & policy gate CLI
│   ├── anker-778.quirk                  # Local fwupd ccgx_dmc quirk for 291A:03A9
│   ├── 70-anker-778-hid.rules           # udev uaccess rule for 291A:83A9 (/dev/hidraw*)
│   └── deploy/
│       ├── anker778-fleet.yml           # Ansible playbook (fwupd quirk + udev + local facts)
│       └── install-anker778-fleet.sh    # Standalone Fedora/RHEL/Debian/Ubuntu MDM installer
├── framework-ec-vdm/
│   ├── 0001-framework-dock-vdm-pwrbtn.patch  # Zephyr EC patch (lilac/azalea/lotus/tulip/marigold)
│   ├── 0002-hx20-hx30-dock-vdm-pwrbtn.patch  # Intel 11th-13th Gen EC patch (hx20/hx30)
│   ├── test_vdm_pwrbtn.c                # Host & Cortex-M4 unit test harness (7 tests)
│   └── fusb302_pwrbtn/
│       ├── fusb302_pwrbtn.ino           # RP2040 / ESP32-S3 + FUSB302B PD Alert & VDM sender
│       └── platformio.ini               # PlatformIO build config (esp32-s3 & rp2040)
```

---

## Key Findings Summary (Anker 778 `A83A9` + Framework 13 `lilac`)

1. **Hidden Infineon EZ-PD Dock Management Controller (`291a:03a9`):**
   * Unclaimed `Class 0xFF, SubClass 0x03` Vendor Interface (`ccgx_dmc`). Installing `anker-778.quirk` into `/var/lib/fwupd/quirks.d/` exposes the dock's composite image (`0.0.0.1`), **DMC (`3.3.0.1746`)**, **Infineon EZ-PD CCG5 (`3.3.1.118`)**, and **SPI staging slave** directly in `fwupdmgr get-devices --json`.
2. **Hidden Enterprise Provisioning & OTA HID MCU (`291a:83a9`, Report ID `0x95`):**
   * Exposes undocumented `GetDomain` (`0x11`), `SetDomain` (`0x10`), `CheckNet` (`0x12`), on-dock SSL/TLS CA certificate store (`ReadSsl` `0x31`, `ReadSslCrc32` `0x32`, `WriteSSL` `0x30`), and async debug logs (`0xBF`).
3. **Intel Goshen Ridge (`JHL8440`, `01ea:83a9`) & DROM/PCIe Quirks:**
   * World-readable 516 KB SPI flash (`/sys/bus/thunderbolt/devices/0-2/nvm_active0/nvmem`) with board tag `UD33` (Primax Electronics Ltd. ODM, MAC OUI `98:fd:b4`), Parade `PS8833` retimer (`1da0:8833`), and embedded TI PD patches.
   * DROM disables downstream TB4 Adapters `5–8`, but `EE_PCIE` leaves ghost hotplug bridges `02:02.0` and `02:03.0` enabled (~85.3 GB 64-bit BAR space + 8 KB I/O reserved).
   * Single 10 Gbps trunk (`6-1-port4` → `VIA VL822`) is shared by both front 10 Gbps USB-C ports, all four rear USB-A ports (`VIA VL817`), and 1 GbE (`RTL8153B-2`).
4. **Framework Laptop 13 (`lilac`) USB-PD Power Button Support:**
   * **Stock unmodified EC (`lilac-4.0.3`):** Already implements **USB-PD 3.1 Extended Alert** power buttons (`PD_DATA_ALERT` `0x06`, ADO `0x80000002` press / `0x80000003` release) in `cypd_handle_alert_msg()`, working in clamshell mode (lid closed) across S0/s2idle/S5/G3!
   * **Patched EC (`0001-framework-dock-vdm-pwrbtn.patch`):** Adds table-driven **custom + proprietary vendor VDM** support (`SVID 0x32AC`, Dell `0x413C`, HP `0x03F0`, Lenovo `0x17EF`), live `vdmdump on` capture, and runtime `vdmrule` configuration.

---

## Quick Start

### Install Anker 778 `fwupd` Quirk, `udev` Rule & Inventory CLI
```bash
sudo ./anker-778-tools/deploy/install-anker778-fleet.sh
./anker-778-tools/anker778_cli.py
```

### Run Fleet Compliance Gate Check
```bash
./anker-778-tools/anker778_inventory.py \
  --min-dmc 3.3.0.1746 \
  --min-ccg5 3.3.1.118 \
  --min-nvm 40.85 \
  --min-mcu 1.2.9 \
  --require-clean-provisioning
```

### Deploy Across an Ansible Fleet
```bash
ansible-playbook -i inventory.ini anker-778-tools/deploy/anker778-fleet.yml
```

### Test the Framework EC VDM Unit Tests
```bash
gcc -Wall -Wextra -Werror framework-ec-vdm/test_vdm_pwrbtn.c -o /tmp/test_vdm_pwrbtn && /tmp/test_vdm_pwrbtn
```
