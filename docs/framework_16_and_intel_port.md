# Framework 16 (`lotus` / `tulip`) & Intel 11th–13th Gen (`hx20` / `hx30`) Porting Notes

This document details how USB-PD dock power-button support maps across all Framework Laptop models.

---

## 1. Unified Zephyr EC Support (`lilac`, `azalea`, `lotus`, `tulip`, `marigold`)

Moving `CONFIG_FRAMEWORK_DOCK_VDM_PWRBTN=y` from `azalea/project.conf` into `zephyr/program/framework/program.conf` (in [0001-framework-dock-vdm-pwrbtn.patch](../framework-ec-vdm/0001-framework-dock-vdm-pwrbtn.patch)) enables the table-driven VDM power-button handler across all five Zephyr-based Framework laptops in a single commit:

| Model | EC Target | PD Controller | Port Count |
| :--- | :--- | :--- | :--- |
| Framework 13 (AMD Ryzen AI 300) | `lilac` | Infineon `CCG8` | 4 ports (`PD_CHIP_0`, `PD_CHIP_1`) |
| Framework 13 (AMD Ryzen 7040) | `azalea` | Infineon `CCG8` | 4 ports (`PD_CHIP_0`, `PD_CHIP_1`) |
| Framework 13 (Intel Core Ultra) | `marigold` | Infineon `CCG6` | 4 ports (`PD_CHIP_0`, `PD_CHIP_1`) |
| Framework 16 (AMD Ryzen 7040) | `lotus` | Infineon `CCG8` | 5 ports (`PD_CHIP_0`, `PD_CHIP_1`, `PD_CHIP_GPU`) |
| Framework 16 (AMD Gen 2) | `tulip` | Infineon `CCG8` | 5 ports (`PD_CHIP_0`, `PD_CHIP_1`, `PD_CHIP_GPU`) |

---

## 2. What Needs to Change / Be Aware Of for Framework 16 (`lotus` / `tulip`)

Inspecting `zephyr/program/framework/src/usbc_5port_config.c` and `zephyr/program/framework/lotus/src/gpu.c` revealed three Framework 16-specific behaviors:

1. **5-Port Bounds Safety (`PD_CHIP_GPU` at `port_idx = 4`):**
   * Framework 16 uses **3 PD controllers** (`PD_CHIP_COUNT = 3`): `PD_CHIP_0` (ports 0–1), `PD_CHIP_1` (ports 2–3), and `PD_CHIP_GPU` (port 4, `CONFIG_USB_PD_PORT_MAX_COUNT = 5`).
   * `cypd_handle_dock_vdm_pwrbtn()` includes an explicit bounds guard (`if (port_idx < 0 || port_idx >= CONFIG_USB_PD_PORT_MAX_COUNT) return false;`) so `pd_port_states[port_idx]` is never indexed out of bounds.
2. **dGPU Expansion Bay USB-C Port (`PD_CHIP_GPU`) Is Powered Off in S5/G3:**
   * In `usbc_5port_config.c`, `PD_CHIP_GPU` initializes with `.state = CCG_STATE_NO_POWER` because the Expansion Bay dGPU rail is powered down when the laptop is off or hibernated.
   * **Operational rule:** For **S5/G3 cold power-on**, plug your dock or FUSB302 dongle into one of the **4 mainboard USB-C Expansion Card ports (`0–3`)** rather than the rear dGPU USB-C port (`4`), which only handles S0/wake events while powered.
3. **Non-Interference with `gpu_update_pd_vdm()`:**
   * In `cypress_pd_common.c`, `CCG_RESPONSE_VDM_RX` calls `cypd_handle_vdm()` and then `gpu_update_pd_vdm()` (`lotus/src/gpu.c:355`), which watches for DP `CMD_DP_STATUS` / `CMD_ATTENTION` to fire `EC_HOST_EVENT_DGPU_TYPEC_NOTIFY`.
   * Because our static custom rules only match `SVID == 0x32AC` Unstructured VDMs (and vendor rules match vendor SVIDs `0x413C`/`0x03F0`/`0x17EF`), standard VESA DP Alt-Mode (`SVID 0xFF01`) VDMs pass through untouched to `gpu_update_pd_vdm()`.

---

## 3. Intel 11th–13th Gen Port (`hx20` / `hx30` on `fwk-hx20-hx30-4410`)

Intel 11th Gen (`hx20`) and 12th/13th Gen (`hx30`) use Chromium EC's legacy non-Zephyr tree with Infineon **CCG5** (`board/hx20/cypress5525.c` and `board/hx30/cypress5525.c`) and **do not** have stock USB-PD 3.1 `ADO_POWER_BUTTON_PRESS` handling.

[0002-hx20-hx30-dock-vdm-pwrbtn.patch](../framework-ec-vdm/0002-hx20-hx30-dock-vdm-pwrbtn.patch) ports the full table-driven VDM handler, `vdmbtn` / `vdmdump` / `vdmrule` console commands, and `CYPD_RESPONSE_PORT_DISCONNECT` auto-release safety (`vdm_pwrbtn_pressed`) to both `hx20` and `hx30`:
* **Clamshell mode:** Both `board/hx20/board.h` and `board/hx30/board.h` already define `CONFIG_POWER_BUTTON_IGNORE_LID`, and `power_button_simulate_press()` works across S0/S0ix/S3/S5/G3.
* **Build target:** In the `fwk-hx20-hx30-4410` tree, build with `make BOARD=hx20` or `make BOARD=hx30`.
