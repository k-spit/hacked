# hacked — phone rescue lab

Working notes, scripts, and reference artifacts from unbricking/unlocking three phones:
**Xiaomi Redmi Note 8 (ginkgo)**, **Xiaomi Redmi Note 6 Pro (tulip)**, and **Doogee X5 (MT6580)**.

## Layout

```
android/
├── redmi-8/            Redmi Note 8 (ginkgo) — EDL wrapper, diagnostic GUIs,
│   │                   patches, photos, schematics, and research notes
│   ├── edl             wrapper script — the one command to run from this dir
│   ├── edl_gui.py      desktop Tkinter GUI for read-only EDL diagnostics
│   ├── edl_web.py      local web UI (http://127.0.0.1:18765) for the same flow
│   ├── patches/        local Python 3 / polling fixes for bkerler/edl
│   ├── photos/         board / testpoint / pinout evidence photos
│   ├── notes/          research notes: javashin 9008 gist, XDA "firehose without
│   │                   authentication" thread, nplongx boot-partition recovery log
│   └── reference/      ginkgo.pdf schematic + related images
├── redmi-note-6-pro/   Redmi Note 6 Pro (M1806E7TG / tulip) — water-damage triage,
│   │                   redacted board & EDL/VBAT photos, SDM636 no-auth EDL wrapper
│   ├── README.md       full diagnostic log, testpoint & multimeter notes
│   ├── edl             wrapper reusing ../redmi-8/tools/edl with tulip_noauth.elf
│   └── photos/         redacted board photo + annotated EDL/VBAT testpoint crop
└── doogee-x5/          Doogee X5 — MTK partitions (preloader, lk, boot,
                        recovery_otm1282_3lane.img), TWRP 9.0 archive,
                        v15 readback map
```

### Excluded from git (kept locally only)

- `android/redmi-8/backup-efs/` — device-unique EFS backup (`persist`, `modemst1/2`, `fsg`, `fsc`, `devinfo`) containing IMEI/modem calibration.
- `android/redmi-8/edl_config.json` — `bkerler/edl` runtime state (device serial + local loader path).
- `android/redmi-8/ginkgo_global_images_*/` — extracted Xiaomi Global Fastboot ROM (~7.6 GB, exceeds GitHub file size limits).
- `android/redmi-8/tools/` — local Python virtualenv (`edl-venv/`) and upstream clones (`bkerler/edl`, `linux-msm/qdl`).

## The winning path: FRP lock on Redmi Note 8

The phone was stuck on "This device is locked" (Google FRP) with a
bootloader-locked, EDL-restricted board. Fastboot, UnlockTool, and
TFTUnlock under Wine could not complete the FRP clear; **hardware testpoint +
native Linux `bkerler/edl`** did:

1. **Hardware testpoint & cable setup**:
   - Remove the **glass back cover** and unscrew/remove the **PVC plastic
     shield/cover** over the mainboard to expose the **two gold shorting pins
     directly to the right of the `E2` marking** (green arrow below).
   - **Cables during flashing**: connect **only the right-hand wide ribbon
     cable (`MB`)** (carries the USB-C sub-board). Leave the **left ribbon
     cable disconnected** and leave the **small battery power flex connector
     (right of `MB`) disconnected**.
   - Short the two gold pins next to `E2` with tweezers and plug in USB-C →
     the phone enumerates as **Qualcomm HS-USB QDLoader 9008** (bypasses the
     locked-bootloader restrictions).

   <img src="android/redmi-8/photos/testpoint_board.jpg" alt="Redmi Note 8 (ginkgo) mainboard showing the two EDL testpoint pads right of E2" width="420" />

   *(Redacted board photo: serials, lot IDs, and DataMatrix codes removed. The
   green arrow marks the two gold EDL testpoint pads next to `E2`; during
   flashing, only the right `MB` ribbon was connected — both the left ribbon
   and the small battery power flex right of `MB` were disconnected.)*

2. **Clear FRP with `bkerler/edl`** (venv python + `edl.py`, using the no-auth
   firehose loader from the extracted ginkgo package):

   ```bash
   cd android/redmi-8
   ./edl --memory=eMMC e frp     # subcommand is `e`, NOT `erase`
   ./edl reset                   # no --memory on reset
   ```

3. Phone rebooted into MIUI first-setup — FRP lock gone.

### Reproducing the local Redmi Note 8 setup

After cloning this repo, populate the gitignored ROM and `tools/` directories under `android/redmi-8/`:

1. **Redmi Note 8 (`ginkgo`) `V12.0.6.0.QCOMIXM` no-auth EDL firmware package** — sourced from [MI Redmi Note 8 (Ginkgo) Flash Firmware With Edl No Auth (YouTube)](https://www.youtube.com/watch?v=ggDTcquCgCA). Extract `ginkgo_global_images_V12.0.6.0.QCOMIXM_20210724.0000.00_10.0_global` into `android/redmi-8/` so the firehose loader exists at:
   `android/redmi-8/ginkgo_global_images_V12.0.6.0.QCOMIXM_20210724.0000.00_10.0_global/images/prog_emmc_firehose_Sm6125_ddr.elf`
2. **bkerler/edl + Python venv** (tested at commit `2ce7cf2`):

   ```bash
   cd android/redmi-8
   mkdir -p tools
   git clone https://github.com/bkerler/edl tools/edl
   git -C tools/edl apply ../../patches/bkerler-edl.patch
   python3 -m venv tools/edl-venv
   tools/edl-venv/bin/pip install -r tools/edl/requirements.txt
   ```

3. **linux-msm/qdl** (optional, used by `edl_gui.py` / `edl_web.py` for fast Sahara `chipinfo`; tested at commit `eff21f2`):

   ```bash
   git clone https://github.com/linux-msm/qdl tools/qdl
   meson setup tools/qdl/build tools/qdl
   meson compile -C tools/qdl/build
   ```

### bkerler edl quirks (this box)

- Subcommand is `e <part>` (e.g. `e frp`), not `erase <part>`.
- `--memory=eMMC` selects the eMMC target; omit it on `reset`.
- Firehose loader lives at
  `ginkgo_global_images_V12.0.6.0.QCOMIXM_20210724.0000.00_10.0_global/images/prog_emmc_firehose_Sm6125_ddr.elf`
  — the `edl` wrapper script resolves everything relative to its own directory
  (`tools/edl-venv`, `tools/edl`, and the ROM loader).
- `patches/bkerler-edl.patch` fixes three issues encountered on Python 3:
  faster USB detection polling (`0.02s`), missing `ModuleType` import in `seriallib.py`,
  and bytes-vs-dict `NAK` checks in `firehose.py`.
- If the phone drops off the bus mid-operation, physical replug is the
  recovery (9008 devices reset oddly under libusb).

### What we tried before `bkerler/edl e frp` (logs dropped in the 2026-12-21 cleanup)

- **Fastboot (`flash_all*.sh`, `fastboot erase frp`, `fastboot oem edl`)** →
  blocked by the locked bootloader (`Erase is not allowed in Lock State` /
  `Error Invalid Parameter`).
- **UnlockTool under Wine (2022–2024 builds)** → blocked by the login wall
  (input fields unusable under Wine; crack loaders hit page faults).
- **Testpoint + `qdl` full-ROM flash (`V12.0.6.0.QCOMIXM`)** → after backing up
  EFS (`backup-efs/`), `qdl` successfully flashed the full Android 10 / MIUI 12
  no-auth ROM (~38 MiB/s), but a stock flash leaves the `frp` partition intact
  by design so the phone booted into the newer MIUI still stuck in the FRP loop.
- **TFTUnlock v3.1.1.2 under Wine (`dotnet48`)** → startup/login gates were
  bypassed and the app opened cleanly; selecting
  `Redmi Note 8 (ginkgo) → [EDL] FACTORY RESET + ERASE FRP` passed
  `Initializing data... OK`, `Authenticating... OK`, and
  `Retrieving data... OK [581,68 KB]`, then failed at
  `Waiting HS-USB QDLoader 9008... FAIL` because Wine did not expose the
  Qualcomm 9008 port. Native Linux `bkerler/edl` talked to 9008 directly via
  `libusb` and cleared `frp` cleanly.

The final cleanup removed the Wine/unlock stack (~7.4 G of wine prefix, crack
loaders, UnlockTool/TFTUnlock installers), the ROM zip, SakuraEDL, and all
flash/debug logs — only what re-flashing needs is kept.

## Redmi Note 6 Pro (redmi-note-6-pro/)

Water-damaged `M1806E7TG` (`tulip`, Snapdragon 636) forensic triage: confirmed
**two** faults before buying parts — a shorted LCD/display flex (kills EDL 9008
and vibration when plugged in) **plus** an early-boot halt on the mainboard
(even headless with `BN48` at `4.28 V` and 32 GB eMMC `S0J97Y` healthy over
no-auth Firehose, boot stops right after the early vibration and never reaches
Fastboot, Recovery, or `/cache` since Oct 2019).
See [android/redmi-note-6-pro/README.md](android/redmi-note-6-pro/README.md) for
the full log, redacted board photos, EDL/VBAT testpoints, and wrapper usage.

## Doogee X5 (doogee-x5/)

MTK device: `preloader_X5_H8G1e_LPDDR2.bin`, boot/lk/recovery
`*_otm1282_3lane.img`, TWRP 9.0 archive containing `twrp-f2fs-9.0-x5.img`,
and `doogee-x5-v15-readback.txt` (partition readback map of the v15 build).
No deletions yet — artifacts kept as-is per 2026-12-21 decision.
