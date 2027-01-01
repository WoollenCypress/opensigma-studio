# OpenSigma Studio v3.2.7 *(Public Beta)*

A self-hosted, offline-capable Wi-Fi DSP controller for **Wondom JAB4 (KABD-430) / JAB5 / JAB6** amplifier boards (`ADAU1701` at `0x34`, future `ADAU1452/1466` at `0x38`), running directly on an **ESP32-S3** (SuperMini or Seeed Studio XIAO ESP32-S3) — **no SigmaStudio or Wondom ICP5 programmer required**, and your factory Wondom EEPROM stays untouched.

| OpenSigma Studio UI (JAB5 `2.1` Sub + Sat) | Measured In-Room Result (REW, 3 m, Bluetooth In) |
| :---: | :---: |
| ![OpenSigma Studio UI](docs/opensigma-ui.jpg) | ![REW 2.1 Measured Frequency Response](docs/rew-measured-21.jpg) |

---

## Key Features
* **Self-Hosted Web UI on ESP32-S3** — no app store, cloud account, or PC software needed; control from any phone, tablet, or laptop at `http://opensigma.local` (or your custom `http://<name>.local`).
* **Multi-Band ADAU1701 DSP (loaded into RAM on boot)** — 10-band Satellites & Line Out, 2-band Subwoofer + true L+R mono-sum, up to `10 ms` (`343 cm`) Satellite time alignment.
* **48 dB/oct `LR48` / `BW48` Crossovers & Subsonic Filters** on double-precision channels (plus `LR24` / `BW24`).
* **3× Per-Output Stereo-Linked Hardware Peak Limiters** on Satellites, Subwoofer, and Line Out (`-3.0 dBFS` default).
* **Whole-System Topology-Aware REW Auto-EQ** — import a single Room EQ Wizard `.txt` export (both **Generic** and **Tabular / Audio Control Parameters** formats) and automatically split filters across your drivers at the active crossover.
* **Power-Off Safe Persistence + Standby Recovery** — atomic flash saves, automatic DSP reload after JAB5 auto-standby wake-up, strict anti-cache headers, and single-file `.osfw` Wi-Fi OTA updates.

---

## Hardware & Topology Support Status

| Feature / Configuration | Status | Notes |
| :--- | :---: | :--- |
| **Wondom JAB5 (`2.1` Sub + Sat)** | Verified | Bluetooth + Line-In, `120 Hz` 48 dB/oct XO, REW Auto-EQ, standby recovery, power-cycle persistence |
| **Wondom JAB4 / KABD-430 (`2-Way Active Bi-Amp`)** | Verified | Identical ADAU1701 register map (`J11`/`J12`); note reversed `J4` header silkscreen |
| **Mac & Windows 1-Click USB Installers** | Verified | Blank & reused ESP32-S3 boards; guided 2.4 GHz Wi-Fi + custom `.local` setup |
| **Single-File Wi-Fi OTA (`.osfw`) & Auto-Reload** | Verified | Updates firmware + UI wirelessly with zero browser cache friction |
| **Line Out (`J7` I²S + PCM5102A DAC)** | Beta | DSP routing verified; external DAC listening test pending |
| **`3-Way Active`, `4.0 Quad`, `2.0 Dual PBTL`** | Beta | Unit-tested in software; awaiting physical speaker verification |
| **Wondom JAB6 (`ADAU1452`)** | Experimental | Placeholder core support only (untested) |

---

## Quick Start — Setting Up an ESP32-S3

No manual terminal commands, no extra `.bin` files, and no separate update step required. Everything (**MicroPython + firmware + web UI v3.2.7**) is bundled inside `opensigma-esp32s3-v3.2.7-factory.bin` — and works on **both brand-new blank boards and reused ESP32-S3 boards from other projects** (the full `4 MB` flash image cleanly overwrites any previous firmware automatically).

### 1. Prepare the Board
* **Do NOT connect any wires to the JAB amplifier yet.**
* Plug the ESP32-S3 directly into your computer with a **data-capable USB-C cable**.
* Check that the small **red power LED** lights up. *(If not, try another USB-C cable — many charging cables have no data wires.)*
* **Windows USB chime / beep every ~2 seconds on a brand-new blank board?** That's completely normal (empty flash resets repeatedly until flashed). To lock Download Mode: **unplug USB-C**, hold **BOOT**, plug USB-C back in, wait 1 second, then release **BOOT**.
* **Using a Seeed XIAO ESP32-S3?** Snap the external **IPEX Wi-Fi antenna** firmly onto the tiny brass connector before Wi-Fi setup (without it, Wi-Fi scans find 0 networks). Also, the XIAO's red/orange LED turns OFF after flashing — that's normal.

### 2. Install OpenSigma v3.2.7 (Choose One)
* **Mac:** Double-click **`Install_OpenSigma_Mac.command`**
* **Windows:** Copy the `OpenSigma-Studio` folder to your local **Windows Desktop** (don't run from a network/NAS path), then double-click **`Install_OpenSigma_Windows.bat`**
* **Chrome / Edge (no Python needed):** Open **`flash.html`** via a local web server or HTTPS.

> **Optional — set up your home Wi-Fi & custom `.local` name right away:** After flashing verifies live boot, all installers offer to scan nearby **2.4 GHz** networks, save your Wi-Fi credentials over USB-C, and optionally set a custom **`http://<name>.local`** hostname (press Enter to keep the default `opensigma.local`) — ideal if you run multiple OpenSigma speakers on the same network.

### 3. Wire to Your Wondom JAB Amplifier (Power OFF!)
Make sure the JAB amplifier power is **OFF**, unplug USB-C from your computer, and connect only **4 wires** from the 6-pin JST-PH port (`J3` on JAB5, `J4` on JAB4):

| JAB Signal | ESP32-S3 SuperMini | Seeed XIAO ESP32-S3 | Notes |
| :--- | :--- | :--- | :--- |
| **`SDA`** | `GPIO 8` | `D9` (`GPIO 8`) | Leave `WP` & `RST` open |
| **`SCL`** | `GPIO 9` | `D10` (`GPIO 9`) | Leave `WP` & `RST` open |
| **`GND`** | `GND` | `GND` | Common ground |
| **`+5V`** | `5V` | `5V` | Inline **1N5819** diode, **silver band toward ESP32** |

> **JAB4 note:** Wondom's JAB4 `J4` header is numbered in reverse compared to JAB5 `J3`. Always verify the `SDA / SCL / GND / 5V` silkscreen on the PCB before powering on.

### 4. First Launch Over Wi-Fi
1. Turn your JAB amplifier **ON** and wait ~5 seconds.
2. If you already configured home Wi-Fi during setup, open `http://opensigma.local` (or your custom `http://<name>.local` / local IP).
3. Otherwise, join Wi-Fi hotspot **`OpenSigma-DSP`** and open **`http://192.168.4.1`** *(make sure it starts with `http://`, not `https://`)* to connect to your home Wi-Fi.

---

## Troubleshooting

* **Windows keeps beeping every ~2 seconds when plugging in a blank ESP32-S3:**  
  Expected on empty flash. Unplug USB-C, hold **BOOT**, plug USB-C back in, wait 1 s, release **BOOT**, and run the installer.
* **"Waiting for JAB Amplifier DSP" while music is playing:**  
  Most common cause is **`SDA` and `SCL` swapped**. Swap Pin 1 and Pin 2 right inside the white JST-PH plug (no soldering required) and click **Re-Scan**.
* **"Speaker in Standby (Sleep Mode)" (`SDA=0, SCL=0`):**  
  The JAB5 automatically sleeps after a few minutes with no audio. Play audio to wake it — OpenSigma automatically detects the wake-up and reloads the OpenSigma v3.2 DSP + saved preset. *(If it's first-time setup and music IS playing, check for a short to `GND` on `GPIO 8/9` or reversed `J4` pinout on JAB4.)*
* **Start over cleanly without USB:** Open **Tools → Factory Reset Settings** in OpenSigma Studio to erase saved Wi-Fi credentials, speaker identity, presets, and profiles and reboot back into the out-of-the-box `OpenSigma-DSP` (`http://192.168.4.1`) setup hotspot.
* **Fully erase flash via USB (optional, e.g. returning a board to blank):**
  * **Windows:** `py -3 -m esptool --chip esp32s3 erase-flash` *(or add `--before no-reset` if held in Download Mode with BOOT)*
  * **Mac / Linux:** `python3 -m esptool --chip esp32s3 erase-flash`
* **Always disconnect JAB power before plugging USB-C into your laptop** for serial debugging or re-flashing.

---

## Future Wireless Updates (OTA)
Once installed, update firmware and web UI wirelessly with zero USB cables:
1. Open **Tools → Wireless Firmware & UI Update (OTA)** in OpenSigma Studio.
2. Select the single **`opensigma-update-v*.osfw`** file.
3. The ESP32-S3 updates, reboots, clears stale browser caches, and reloads automatically while preserving your Wi-Fi settings, presets, and profiles.

---

## Rebuilding a Release (Developers)
Run:
```bash
python3 build_release.py
```
This builds `index.html.gz`, `opensigma-update-v{VERSION}.osfw`, and the verified 4 MB `opensigma-esp32s3-v{VERSION}-factory.bin` (requiring `pip3 install littlefs-python`), and automatically prunes older release binaries.

---

## Credits, Third-Party Licenses & Trademarks
* **Bundled open-source components:** **MicroPython** (MIT License) and **Espressif `esptool-js`** (Apache License 2.0, with `pako` 2.1.0 MIT/Zlib) — full notices in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
* **Filter math & ecosystem:** Biquad equations based on **Robert Bristow-Johnson's *Audio EQ Cookbook***, cascaded **Linkwitz-Riley / Butterworth** crossover topologies, and filter-export compatibility with **Room EQ Wizard (REW)** by John Mulcahy.
* **Non-affiliation:** Independent community project, not affiliated with or endorsed by **Analog Devices, Inc.** (`ADAU1701`, `SigmaDSP®`, `SigmaStudio®`) or **Sure Electronics Co., Ltd.** (`Wondom®`, `JAB4`, `JAB5`, `JAB6`).

---

## License & Disclaimer
Provided **"AS IS" without warranty of any kind**. See [LICENSE](LICENSE) for full terms. Always double-check PCB silkscreen labels and polarity before powering your amplifier.
