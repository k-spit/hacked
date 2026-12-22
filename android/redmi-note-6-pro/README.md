# Redmi Note 6 Pro (`M1806E7TG` / `tulip`) — Water-Damage Triage & EDL Notes

- **Model:** Xiaomi Redmi Note 6 Pro Global (`M1806E7TG`), codename **`tulip`**
- **SoC:** Qualcomm Snapdragon 636 (`SDM636`, `MSM_ID: 0x000cc0e1`, `OEM_ID: 0x0000`, `MODEL_ID: 0x0000`)
- **PK_HASH:** `0xa7b8b82545a98eca23d6e9105fb464568d1b5828264903441bdef0cd57e3c370`
- **Storage:** 32 GB eMMC (`prod_name: S0J97Y`, 61,071,360 × 512 B sectors)
- **Battery:** `BN48` (Li-Po 3900/4000 mAh, dated `2018/09/08`)
- **Port:** Micro-USB 2.0 (note: many old Micro-USB cables are power-only — verify data lines first)
- **Case:** Clip-on aluminum back cover (eject SIM tray first, unclip around frame; watch the fingerprint ribbon)

## Problem & Root Cause (2026-12-21 / 2026-12-22)

The phone fell briefly into water years ago and would not power on, charge visibly, or show up on USB afterward.

### A/B Isolation Result — Shorted Display Assembly Confirmed

| Far-Left Display Ribbon | EDL 9008 Testpoint | Power Button (4.28 V `BN48`) |
|---|---|---|
| **Unplugged** | Enumerates `05c6:9008` every time (`2/2`); full 32 GB GPT reads cleanly | Vibrates cleanly every time (`2/2`) |
| **Plugged in** | Dead (`0/2`, zero USB activity) | Completely dead (zero vibration) |

**Conclusion:** Two separate water-damage faults were confirmed before spending money on parts:
1. **Shorted LCD / display flex assembly** (far-left ribbon) — plugging it in pulls down a rail and kills even EDL 9008 and vibration.
2. **Mainboard early-boot halt (beyond the display)** — even completely headless (display unplugged, `BN48` full at `4.28 V`, charging sub-board & USB working, 32 GB eMMC `S0J97Y` reading/writing cleanly at ~36 MB/s via no-auth Firehose):
   - Decompiling the device's own `abl.bin` (`tulip-p-stable-build`) confirmed that `ABL` supports headless boot (`panel is not Exist` only disables the charger screen) and checks `misc` for `boot-recovery` (not `bootonce-bootloader`).
   - Writing `boot-recovery` into `misc`, holding Power (single early XBL/PMIC vibration), and running a 25 s live `dmesg` watch on `Vol Down + Power` produced **zero USB events** (no Fastboot `18d1:d00d`, no Recovery, no MIUI).
   - Dumping `/cache` (`ext4`) confirmed it was last mounted in **October 2019** (`V10.3.5.0 → V10.3.6.0.PEKMIXM` OTA) — Linux/Recovery never booted after the early vibration, and `boot-recovery` was never cleared from `misc` (restored back to clean `misc_orig.bin`).

**Verdict:** Not economically worth ordering a ~24 € replacement display, because a display alone will not make the mainboard finish booting.
- **Physical underside inspection:** Removed the mainboard and inspected both sides plus the display FPC connector — all visible components, gold pins, and the top-right LDI sticker were spotless, and the EMI shields (including the large L-shaped CPU/RAM/PMIC shield) are soldered one-piece cans requiring hot-air micro-soldering rework.
- **Sanitization before storage/recycling:** Wiped `userdata` (23 GB + FDE crypto footer), `cache` (256 MB), `frp` (512 KB), `keystore` (512 KB), and `misc` (4 MB) over EDL 9008 and verified zero readback on all wiped partitions. Store with `BN48` and display ribbon disconnected.

## Board Reference (EDL 9008 Testpoints & `VBAT` Measurement)

<img src="photos/mainboard_vbat_edl.jpg" alt="Redmi Note 6 Pro mainboard showing EDL 9008 testpoints under BN48 flex and VBAT/GND test points" width="420" />

- **EDL 9008 testpoints:** Located at the bottom-right edge of the mainboard, right next to the silver rectangular charging-sub-board connector and **directly underneath the unplugged `BN48` battery flex**. Fold the `BN48` flex down to uncover a **vertical column of 3 gold circular pads** — bridge the **top two gold dots** with tweezers while plugging in Micro-USB (with `BN48` and the shorted far-left display ribbon unplugged).
  - *(Note: The two small gold dots near the top-center black screw next to the copper tape are **NOT** EDL testpoints.)*
- **`VBAT` multimeter check (DC `20 V`):**
  - Black probe (`-`) → any silver metal EMI shield (`GND`).
  - Red probe (`+`) → top gold circular pad immediately to the right of the `BN48` battery socket.
  - Expected with charged `BN48` plugged in: **`~3.7 – 4.3 V`** (measured **`4.28 V`** on this board).

<details>
<summary>Full redacted board overview</summary>

<img src="photos/board_redacted.jpg" alt="Redmi Note 6 Pro full board overview with IMEI, battery serial, and sub-board MAC redacted" width="380" />

</details>

## Working No-Auth EDL Setup (`bkerler/edl`)

The generic SDM660 (`0008c0e1`) loader from `bkerler/Loaders` fails HWID validation on SDM636 (`000cc0e1`). A working SDM636 no-auth loader is available from `Iqinix/Qualcomm-firehoses`:

```bash
cd android/redmi-note-6-pro
mkdir -p loaders
curl -sL "https://raw.githubusercontent.com/Iqinix/Qualcomm-firehoses/main/Xiaomi/No%20Auth/MI%20NOTE%206%20PRO.elf" \
  -o loaders/tulip_noauth.elf

# Read-only partition table check (reuses ../redmi-8/tools/edl + venv):
sudo ./edl --memory=eMMC printgpt
```

## Firmware / Custom ROM Notes (`tulip`)

- **Latest official stock:** Android 9.0 (Pie) / MIUI 12 Global Stable (`V12.0.1.0.PEKMIXM`, EOL).
- **Anti-Rollback Protection (ARB v4):** `tulip` enforces Xiaomi ARB — always check `fastboot getvar anti` before downgrading stock MIUI/firmware (flashing older MIUI via TWRP can hard-brick).
- **Custom ROMs (requires unlocked bootloader + Dynamic-Partitions TWRP/OrangeFox):**
  - Most stable modern ceiling: **Android 14** (unofficial **LineageOS 21** / **Evolution X 8.5** on XDA).
  - Newest unofficial builds: **Android 15** (unofficial **Evolution X 10.x**).
