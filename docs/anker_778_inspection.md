# Anker 778 Thunderbolt 4 Dock (`A83A9`) — Undocumented Hardware & Firmware Inspection

Live non-intrusive inspection of your connected **Anker 778 Thunderbolt Docking Station (12-in-1, Thunderbolt 4, SKU `A83A9`)**—including live parsing of its world-readable 516 KB Intel Goshen Ridge active SPI flash, USB BOS/Billboard binary descriptors, PCIe/DP MST switch trees, `fwupd` plugin tables, and Anker's Dock Manager protocol library (`adm_proto.js`)—revealed **seven major undocumented hardware features, hidden microcontrollers, and architectural quirks**.

---

## Internal Silicon & Bus Architecture (Reconstructed from Live Hardware)

> [!NOTE]
> **ODM Identity:** The Goshen Ridge NVM header at offset `0x00A2` embeds board code **`UD33`**, and the internal Ethernet MAC (`98:fd:b4:xx:xx:xx`) carries the OUI of **Primax Electronics Ltd.**—the same ODM platform architecture used in the enterprise HP Thunderbolt Dock G4 (`1d5c:5801` + Infineon `ccgx_dmc` + Synaptics VMM MST + VIA `VL822`/`VL817`).

```mermaid
flowchart TD
    Host["Framework 13 Host (USB4 40Gbps + PD 100W)"]
    Retimer["Parade PS8833 USB4 Retimer (1da0:8833 at 0-2:1.1)"]
    GR["Intel Goshen Ridge JHL8440 Router (01ea:83a9 / 8086:0b26, NVM 40.85)"]

    Host <-->|"2x 20Gbps Lanes"| Retimer <--> GR

    subgraph Video["DisplayPort & MST Subsystem"]
        DP9["DROM Adapter 9: Internal DP 1.4 HBR3 x4"]
        DP10["DROM Adapter 10: Direct DP Tunnel"]
        SynMST["Synaptics VMM MST + Hardware DSC Hub (i2c-25)"]
        Ports5["5 Virtual DRM Sinks (card1-DP-9 .. DP-13) -> 1x HDMI 2.1 + 2x DP 1.4"]
        GR --> DP9 --> SynMST --> Ports5
        GR --> DP10
    end

    subgraph PCIe["PCIe Switch (01:00.0 -> Bus 02)"]
        P0["02:00.0 (Bus 03: Dormant TB3 xHCI Slot)"]
        P1["02:01.0 (Bus 04-22: Active Downstream TB4 Hotplug)"]
        P2["02:02.0 & 02:03.0 (Bus 23-5e: 2x Ghost Hotplug Slots, Fused Off in DROM)"]
        GR --> P0
        GR --> P1
        GR --> P2
    end

    subgraph USB["Internal Dual-Tree USB Fabric"]
        FL["Fresco Logic FL5801 IP 6p USB 2.0 Hub (1d5c:5801 at 5-1)"]
        IH["Intel 4p USB 3.2 10G Hub (8087:0b40 at 6-1)"]
        HID["Undocumented Anker HID Telemetry MCU (291a:83a9, Report ID 0x95)"]
        DMC["Undocumented Infineon EZ-PD DMC + Billboard (291a:03a9, bcd 17.46)"]
        VL822["VIA VL822 10Gbps Hub (2109:0822/2822, FW 07.43)"]
        VL817["VIA VL817 5Gbps Hub (2109:0817/2817, FW 07.93)"]
        NIC["Realtek RTL8153B-2 1GbE (0bda:8153 at 6-1.4.3)"]

        GR --> FL
        GR --> IH

        FL -->|"5-1.3 (12M)"| HID
        FL -->|"5-1.5 (12M, USB2-only)"| DMC
        IH & FL -->|"Port 1"| DTB["Downstream TB4 Port (usb4_port3)"]
        IH & FL -.->|"Port 2 & 6-1-port3"| Unwired["Unwired 10Gbps Silicon Ports"]
        IH & FL -->|"Port 4 (Single Shared 10Gbps Trunk!)"| VL822

        VL822 -->|"Port 1 (10G)"| FrontC1["Front USB-C 10Gbps 30W #1 (Ugreen NVMe)"]
        VL822 -->|"Port 4 (10G)"| FrontC2["Front USB-C 10Gbps 30W #2 (Genesys Hub)"]
        VL822 -->|"Port 3 (5G)"| NIC
        VL822 -->|"Port 2 (5G)"| VL817

        VL817 -->|"Ports 1 & 4 (5G)"| RearA3["2x Rear USB-A 5Gbps (LG Hub, Brio)"]
        VL817 -->|"Ports 2 & 3 (5G Silicon / 4-Pin USB2 Jacks)"| RearA2["2x Rear USB-A 2.0 (TI Audio)"]
    end
```

---

## 1. Hidden Microcontroller #1: Undocumented Enterprise Provisioning, SSL Store & Debug MCU (`291a:83a9`)

Hardwired internally to `5-1.3` (`/dev/hidraw3`, USB 1.1 Full-Speed `12 Mbps`, firmware `bcdDevice 1.29` -> Anker MCU version `1.2.9`, unit serial `<UNIT_SERIAL>`) is an undocumented **Anker Management & OTA Microcontroller**.

* **HID Report Descriptor (`31 bytes`):** Vendor-Defined Usage Page `0xFF00`, Usage `0x01`, **Report ID `0x95` (`149`)**, 63-byte payload (`64 bytes` total on Interrupt `EP1 IN 0x81` / `EP1 OUT 0x01`).
* **Packet Framing (verified from `AnkerDockManager 1.1.7` `class Qt` / `class ht` in `AnkerDockManager 1.1.7` (`background.js` `class Qt` / `class ht`)):**
  * `[0] = 0x95` (Report ID `149`)
  * `[1] = 0x00` (Reserved / FID)
  * `[2] = cmd` (Command Opcode from `enum ut`)
  * `[3] = packetCountdown` (`0` for single frame, `N-1..0` for multi-frame bursts > 58 bytes)
  * `[4] = totalLength` (`6 + payload.length`)
  * `[5 .. totalLength-2] = payload`
  * `[totalLength-1] = XOR checksum` (`byte[0] ^ ... ^ byte[totalLength-2]`)

### Verified Command Set (`enum ut`) Inside `291a:83a9`
Extracting `background.js` from the official `AnkerDockManager 1.1.7` desktop package revealed that—unlike Anker's newer `A83B3` dock (which uses `0x95` for V/I/W & HDMI/DP telemetry)—the **Anker 778 (`A83A9`)** actually exposes an undocumented **enterprise private-cloud provisioning, on-dock SSL/TLS certificate store, network probe, and async debug log interface**:

| Opcode | Name | Capability on Anker 778 (`A83A9`) |
| :--- | :--- | :--- |
| `0x10` (`16`) | `SetDomain` | Provision a custom remote server/management domain name into dock flash. |
| `0x11` (`17`) | `GetDomain` | Read the currently configured remote management domain name from flash (read-only). |
| `0x12` (`18`) | `CheckNet` | Trigger an on-dock network/cloud connectivity check (`17 = Network error`, `18 = Backend error`). |
| `0x13` (`19`) | `ResetDomain` | Reset stored domain name to factory default. |
| `0x30` (`48`) | `WriteSSL` | Upload a custom SSL/TLS CA certificate (+ reversed CRC32) into dock flash. |
| `0x31` (`49`) | `ReadSsl` | Read back the SSL/TLS certificate stored in dock flash (read-only). |
| `0x32` (`50`) | `ReadSslCrc32` | Read the 4-byte CRC32 of the stored SSL/TLS certificate (`0xffffffff` if empty). |
| `0x20`..`0x22` | `Burn` / `Recover` / `Reboot` | Flash staged firmware, recover from backup image, or reboot the MCU. |
| `0x50`..`0x54` | `EnterUpdate` / `WriteFW` / `FinishUpdate` / `BurnResult` | Multi-packet `merge.bin` USB firmware staging and async burn status events. |
| `0xBF` (`191`) | `Log` | Asynchronous internal MCU debug log event stream. |

---

## 2. Hidden Microcontroller #2: Infineon/Cypress EZ-PD Dock Management Controller (`291a:03a9`)

Hardwired to USB 2.0-only port `5-1.5` (`bcdDevice 17.46`, 96-bit silicon UID `<DMC_SILICON_UID>`) is a dual-interface **Infineon/Cypress EZ-PD Dock Management Controller (DMC)**:

1. **Interface 0 (`Class 0x11` Billboard + BOS Capability `0x0D`):**
   * Exposes Alternate Modes `SVID 0x8087` (Intel Thunderbolt) and `SVID 0xFF01` (VESA DisplayPort).
   * Even while running natively in USB4 mode, its `bmConfigured` register dynamically updates (`0x0f` = binary `11_11`, reporting *both* Thunderbolt and DP Alternate Mode state machines configured without error).
2. **Interface 1 (`Class 0xFF, SubClass 0x03, Protocol 0x00` — `'Vendor Interface'`):**
   * `EP 1 OUT` (Bulk, 64B) + `EP 2 IN` (Interrupt, 64B), unclaimed by any Linux kernel driver.
   * Cross-referencing Fedora's `fwupd` database (`/usr/share/fwupd/quirks.d/builtin.quirk.gz`) confirms this exact signature is Infineon's **`ccgx_dmc` (`FuCcgxDmcDevice`)** master composite firmware & I2C/SPI bridge controller—used on the HP Thunderbolt Dock G4 (`03f0:0488`) and Anker 568 USB4 Dock (`291a:8398`), which *is* in `fwupd`, whereas **`291a:03a9` was never added to `fwupd`'s quirk list**.
   * Adding a 3-line local `fwupd` quirk (see command below) lets `fwupd`'s `ccgx_dmc` plugin query the DMC's internal `FuStructCcgxDmcDockIdentity` and `FuStructCcgxDmcDevxStatus` tables to enumerate every sub-chip firmware version inside the dock.

---

## 3. Live Goshen Ridge 516 KB NVM & DROM Discoveries (`01ea:83a9`)

 Linux exposes the dock's active 516,096-byte SPI flash world-readable at `/sys/bus/thunderbolt/devices/0-2/nvm_active0/nvmem`. Parsing the NVM header and USB4 Chapter 13 DROM (`0x0200..0x02CC`) uncovered:

* **Why `sysfs` Reports NVM `40.85` While `fwupdmgr` Reports `40.05`:**
  * Offset `0x0009..0x000A` stores raw NVM version `85 40` (`40.85`), where bit 7 (`0x80`) of the minor byte is Intel's custom OEM/engineering build flag (`0x85 & 0x7F = 0x05`). Meanwhile, DROM Generic Entry `0x09` (`Product Descriptor`, bytes `10 04 1a 29 a9 03 05 40 ...`) explicitly hardcodes `bcdProductFWRevision = 0x4005` (`40.05`) alongside USB4 v1.0 (`0x0410`) and DMC ID `291a:03a9`.
* **Embedded TI PD Controller Firmware Inside Goshen Ridge Flash (`0x12000..0x22000`):**
  * The Goshen Ridge SPI flash embeds Texas Instruments TPS65994AD 4CC host-interface patch routines (`CMDR`, `I2CW`, `I2CR`, `H2CF`, `SBER`, `RBER`), meaning the dock's USB4 Type-C PD front-end boots its patch bundle over I2C directly from Goshen Ridge's flash.
* **Parade PS8833 Retimer (`1da0:8833`):**
  * Enumerates at `/sys/bus/thunderbolt/devices/0-2:1.1` on `usb4_port1` (matching the exact Parade `PS8833` retimer model `0-0:2.1` inside your Framework Laptop 13).
* **Fused-Off Thunderbolt Ports vs. Ghost PCIe Hotplug Bridges (`85 GB` Address Reservation):**
  * In the DROM, Adapters `5, 6, 7, 8` (the JHL8440's second and third downstream TB4 ports) and `11, 12` are explicitly marked `DISABLED` (`02c5, 02c6, 02c7, 02c8, 02cb, 02cc`), leaving only `usb4_port1` (upstream) and `usb4_port3` (downstream TB4).
  * **However**, Anker left all three downstream PCIe hotplug switch ports (`02:01.0` Slot #1, `02:02.0` Slot #2, `02:03.0` Slot #3) **enabled** in the `EE_PCIE` section (`0x0C00`). On every hotplug, Linux allocates **two ghost PCIe hotplug slots** (`bus 23-41` and `bus 42-5e`) claiming **85.3 GB of 64-bit prefetchable address space, 254 MB of 32-bit MMIO, and 8 KB of I/O space** (triggering first-pass `can't assign; no space` I/O window reallocation in `dmesg`) for physical ports that do not exist on the chassis.
  * Similarly, `02:00.0` (`bus 03`) is an empty PCIe slot reserved for Goshen Ridge's internal PCIe xHCI controller, which stays powered off in USB4 mode (using native USB3 tunneling) and only activates as a fallback on legacy Thunderbolt 3 hosts.

---

## 4. Undocumented USB Bandwidth Bottleneck & "Fake" USB 2.0 Silicon Ports

Mapping `connect_type`, `peer` symlinks, and `CONTAINER_ID` UUIDs across Bus 5 & Bus 6 revealed two major surprises in how the physical USB ports are wired:

> [!IMPORTANT]
> **Single 10 Gbps Shared Trunk Bottleneck:** Intel Goshen Ridge's internal 10 Gbps USB 3.2 hub (`8087:0b40` at `6-1`) has **four** 10 Gbps ports, but **Ports 2 and 3 are completely unwired for SuperSpeedPlus**, and Port 1 goes only to the rear Downstream TB4 port. **All seven remaining data ports**—*both* front 10 Gbps USB-C ports (`6-1.4.1`, `6-1.4.4`), *both* rear 5 Gbps USB-A ports (`6-1.4.2.1`, `6-1.4.2.4`), *both* rear USB 2.0 ports (`5-1.4.2.2`, `5-1.4.2.3`), *and* the internal 1 GbE NIC (`6-1.4.3`)—are daisy-chained behind **a single 10 Gbps upstream link (`6-1-port4` -> `VIA VL822`)**. Running your Ugreen 10 Gbps NVMe drive (`6-1.4.1`) at full speed shares that single 10 Gbps lane with the front Genesys 10 Gbps hub (`6-1.4.4`), Ethernet (`eth0`), and rear webcam (`6-1.4.2.4`).

* **Rear "USB 2.0" Ports Are Driven by 5 Gbps USB 3.0 Hub Silicon:**
  * Both the `VIA VL822` (`07.43`) and `VIA VL817` (`07.93`) share identical SPI `CONTAINER_ID` `30eef35c-07d5-2549-b001-802d79434c30`, proving both reside on the dock PCB.
  * The two rear "USB 2.0" Type-A ports correspond to Ports 2 & 3 of the **USB 3.0 `VL817` hub** (`5-1.4.2-port2/3`). Their SuperSpeed counterparts (`6-1.4.2-port2/3`) remain active in 5 Gbps `Rx.Detect` state inside the `VL817`, with only the SuperSpeed TX/RX pins omitted at the physical connector (which avoids 2.4 GHz USB 3.0 RF noise on wireless receiver dongles plugged into those two ports).
* **Goshen Ridge Internal USB 2.0 IP Block (`1d5c:5801`):**
  * The top-level USB 2.0 hub enumerates as **Fresco Logic `1d5c:5801`** (`FL5801` 6-port TT-per-port hub)—licensed USB 2.0 hub IP integrated inside Goshen Ridge silicon, providing two extra internal USB 2.0-only ports (`5-1-port5` for the Infineon DMC and `5-1-port6` unused) that have no USB 3.x peers.

---

## 5. DisplayPort Subsystem: Synaptics VMM Hardware DSC Decompression & 5 Virtual Sinks

* Kernel DRM logs (`[drm] MST_DSC Send DSC enable to synaptics`) and sideband bus `i2c-25` (`DPMST`) confirm the dock contains a **Synaptics VMM-series DisplayPort 1.4 MST hub with hardware Display Stream Compression (DSC) decompression**.
* **5 Virtual MST Outputs vs. 3 Physical Video Jacks:** Connecting the dock spawns **five** DRM MST connectors (`card1-DP-9` through `card1-DP-13`, with your active `2560x1440` display on `card1-DP-12`), even though only 3 non-TB video jacks (1x HDMI 2.1 + 2x DP 1.4) exist physically—because the Synaptics VMM crossbar exposes unpopulated internal branch/cascade sink ports in its MST `LINK_ADDRESS` topology.
* Meanwhile, the rear Downstream Thunderbolt 4 port receives Goshen Ridge's **second dedicated DisplayPort tunnel (`DROM Adapter 10`)**, bypassing the Synaptics MST hub completely.

---

## 6. Power Management & Disabled Wake-on-LAN Quirk

* Both hidden Anker MCUs (`5-1.3` and `5-1.5`) and the internal Realtek `RTL8153B-2` NIC (`6-1.4.3`, firmware `rtl8153b-2 v2 04/27/23`) force `power/control = on` (autosuspend disabled) with `persist = 1`, keeping telemetry and link state alive continuously.
* However, Linux currently defaults `power/wakeup` to **`disabled`** on `6-1.4.3` (`eth0`) and all three internal USB hubs (`5-1`, `6-1`, `6-1.4`), while enabling `wakeup` only on the Thunderbolt router (`0-2`)—meaning Wake-on-LAN magic packets reaching the dock's `RTL8153B-2` PHY will not wake the laptop over USB3 tunneling unless USB wakeup propagation is enabled.

---

## Ready-to-Run Actionable Commands (Optional)

If you want to unlock or probe any of these undocumented subsystems on Fedora, here are ready-to-run one-liners:

### Option A: Register the Hidden Infineon DMC (`291a:03a9`) with `fwupd`
Adds a local `fwupd` quirk matching Anker's sibling `291a:8398` DMC entry so `fwupd`'s built-in `ccgx_dmc` plugin probes the dock's internal sub-controller firmware table:

```bash
sudo tee /var/lib/fwupd/quirks.d/anker-778.quirk >/dev/null <<'EOF' && sudo systemctl restart fwupd && fwupdmgr get-devices
[USB\VID_291A&PID_03A9]
Plugin = ccgx_dmc
Summary = Anker 778 Dock Management Controller
RemoveDelay = 732000
EOF
```

### Option B: Grant User-Space Access to the `0x95` Telemetry HID MCU (`291a:83a9`)
Applies a `uaccess` udev rule so non-root Python scripts or Chromium WebHID tools can query `/dev/hidraw3` without `sudo`:

```bash
sudo tee /etc/udev/rules.d/70-anker-778-hid.rules >/dev/null <<'EOF' && sudo udevadm control --reload-rules && sudo udevadm trigger --action=change --subsystem-match=hidraw
SUBSYSTEM=="hidraw", ATTRS{idVendor}=="291a", ATTRS{idProduct}=="83a9", TAG+="uaccess"
EOF
```

### Option C: Enable USB Wake-on-LAN Propagation for the Dock's Internal 1GbE NIC
Enables Wake-on-MagicPacket on `eth0` and propagates USB remote wakeup up the dock's internal `RTL8153B-2 -> VL822 -> Goshen Ridge` chain:

```bash
sudo sh -c 'ethtool -s eth0 wol g && for d in 6-1 6-1.4 6-1.4.3; do echo enabled > /sys/bus/usb/devices/$d/power/wakeup; done'
```
