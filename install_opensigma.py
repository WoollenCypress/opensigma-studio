#!/usr/bin/env python3
"""OpenSigma Studio — Guided 1-Click ESP32-S3 Setup (Mac / Windows / Linux).

Automatically finds the latest opensigma-esp32s3-v*-factory.bin in this folder,
guides novice users through connecting a blank (or existing) ESP32-S3 board with
plain-English instructions, hides raw esptool tracebacks behind clean progress,
and verifies live boot before showing next steps.
"""

import glob
import json
import os
import re
import subprocess
import sys
import time

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
ESPRESSIF_VID = 0x303A

GREEN = "\033[92m"
CYAN = "\033[96m"
YELLOW = "\033[93m"
RED = "\033[91m"
BOLD = "\033[1m"
DIM = "\033[2m"
RESET = "\033[0m"


def _version_key(ver_str):
    parts = re.findall(r"\d+", ver_str)
    return tuple(int(p) for p in parts) if parts else (0,)


def sanitize_hostname(raw, fallback="opensigma", max_len=24):
    s = str(raw or "").lower().strip()
    if s.endswith(".local"):
        s = s[:-6]
    s = re.sub(r"[^a-z0-9]+", "-", s).strip("-")[:max_len].strip("-")
    return s if s else fallback


def find_factory_bin():
    candidates = []
    for path in glob.glob(os.path.join(SCRIPT_DIR, "opensigma-esp32s3-v*-factory.bin")):
        name = os.path.basename(path)
        m = re.match(r"^opensigma-esp32s3-v([0-9]+(?:\.[0-9]+)*)-factory\.bin$", name)
        ver = m.group(1) if m else "0"
        candidates.append((_version_key(ver), ver, path))
    if not candidates:
        return None, None
    candidates.sort(key=lambda item: item[0], reverse=True)
    _, best_ver, best_path = candidates[0]
    return best_ver, best_path


def clear_hint(text):
    print(f"  {DIM}{text}{RESET}")


def banner(version):
    print(f"\n{CYAN}{BOLD}=============================================================={RESET}")
    print(f"{CYAN}{BOLD}  OpenSigma Studio v{version} — Easy ESP32-S3 Setup{RESET}")
    print(f"{CYAN}{BOLD}=============================================================={RESET}")
    print("  This wizard installs everything onto your ESP32-S3 in one go.")
    print("  (No manual terminal commands or separate update files needed.)")
    print(f"{CYAN}{BOLD}=============================================================={RESET}\n")


def ensure_packages():
    missing = []
    for mod, pkg in [("esptool", "esptool"), ("serial", "pyserial")]:
        try:
            __import__(mod)
        except ImportError:
            missing.append(pkg)
    if not missing:
        return True
    print(f"{CYAN}Preparing setup tools ({', '.join(missing)})...{RESET}")
    proc = subprocess.run(
        [sys.executable, "-m", "pip", "install", "--quiet", *missing],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    if proc.returncode != 0:
        print(f"{RED}Could not download setup tools automatically.{RESET}")
        print("  Please check your internet connection and double-click this installer again.")
        print(f"  (Alternative: open {BOLD}flash.html{RESET} in Chrome or Edge — no Python packages needed.)")
        return False
    return True


def find_esp32_ports():
    from serial.tools import list_ports
    ports = list(list_ports.comports())
    esp = [p for p in ports if p.vid == ESPRESSIF_VID]
    if esp:
        return esp
    return [
        p for p in ports
        if any(
            k in (p.device + " " + (p.description or "")).lower()
            for k in ("usbmodem", "usbserial", "esp32", "cp210", "ch340", "jtag")
        )
    ]


def explain_error(raw_output):
    low = (raw_output or "").lower()
    if "device not configured" in low or "errno 6" in low or "could not open" in low and "busy" in low:
        return "Your blank ESP32-S3 briefly restarted on USB while connecting (very common on brand-new boards)."
    if "busy" in low or "resource busy" in low or "access is denied" in low or "permission denied" in low:
        return "Another app is currently using the USB port (close Arduino IDE, Chrome Web Serial, or extra Terminal windows)."
    if "no serial data received" in low or "failed to connect" in low or "wrong boot mode" in low:
        return "The ESP32-S3 is not sitting in download/bootloader mode yet."
    if "no such file" in low:
        return "The firmware file could not be read — keep all files together in the OpenSigma-Studio folder."
    if "md5" in low or "hash" in low or "corrupt" in low:
        return "The USB transfer was interrupted (try a shorter/better USB-C data cable directly into your computer)."
    return "The board couldn't start flashing automatically on the first try."


def prompt_bootloader_mode(reason=None):
    if reason:
        print(f"\n{YELLOW}Quick helper:{RESET} {reason}")
    print(f"\n{BOLD}Put your ESP32-S3 into Download Mode (takes 3 seconds):{RESET}")
    print("  1. Hold down the small button labeled  BOOT")
    print("  2. While holding BOOT, tap and release  RST  once")
    print("  3. Release  BOOT")
    print("  4. Keep the USB-C cable plugged in")
    clear_hint("Plug-in alternative (easiest on blank boards): unplug USB-C → hold BOOT → plug back in → wait 1 s → release BOOT.")
    try:
        input(f"\n{CYAN}Press Enter when ready to continue...{RESET}")
    except EOFError:
        pass


def step1_connect():
    print(f"{BOLD}Step 1 of 5 — Connect your ESP32-S3{RESET}")
    print("  • Works on BOTH brand-new blank boards and reused ESP32-S3 boards from other projects")
    print("    (the full 4 MB flash image cleanly overwrites any previous firmware automatically).")
    print("  • Make sure the ESP32-S3 is NOT connected to your JAB amplifier yet.")
    print("  • Plug the ESP32-S3 into your computer using a DATA USB-C cable.")
    print("  • Check that the small power LED (usually red) turns ON.")
    print("  • Windows beeping every ~2 seconds on a brand-new blank board? That's normal:")
    print("    unplug USB-C, hold BOOT, plug USB-C back in, wait 1 s, then release BOOT.")
    print("  • Using a Seeed XIAO ESP32-S3? Snap the external IPEX Wi-Fi antenna onto")
    print("    the tiny brass connector before setup (note: the XIAO's red/orange LED")
    print("    turns OFF after flashing — that's completely normal).")
    clear_hint("No LED before flashing? Try a different USB-C cable or port — many charging cables don't carry data.")
    print()


def step2_detect(timeout_s=90):
    print(f"{BOLD}Step 2 of 5 — Finding your ESP32-S3{RESET}")
    start = time.time()
    hinted_wait = False
    hinted_blank = False
    while time.time() - start < timeout_s:
        ports = find_esp32_ports()
        if ports:
            if len(ports) == 1:
                p = ports[0]
                print(f"  {GREEN}✓ Found ESP32-S3!{RESET} ({p.device})\n")
                return p.device
            print("\n  More than one USB device was found:")
            for idx, p in enumerate(ports, 1):
                print(f"    [{idx}] {p.device} — {p.description}")
            while True:
                choice = input(f"  Choose your ESP32-S3 [1-{len(ports)}]: ").strip()
                if choice.isdigit() and 1 <= int(choice) <= len(ports):
                    print()
                    return ports[int(choice) - 1].device
        elapsed = time.time() - start
        if not hinted_wait:
            print("  Waiting for your ESP32-S3 to appear on USB-C...")
            hinted_wait = True
        if not hinted_blank and elapsed >= 12:
            print(f"\n  {YELLOW}Still waiting...{RESET} If it's plugged in and the power LED is ON:")
            print("    • Brand-new blank board? Hold BOOT → tap RST → release BOOT.")
            print("    • Still nothing? Swap to another USB-C data cable (avoid unpowered hubs).\n")
            hinted_blank = True
        time.sleep(0.6)
    return None


def run_esptool_clean(port, factory_bin, before_mode, compressed=True):
    cmd = [
        sys.executable, "-m", "esptool",
        "--chip", "esp32s3",
        "--port", port,
        "--baud", "460800",
        "--before", before_mode,
        "write-flash",
    ]
    if compressed:
        cmd.append("-z")
    cmd.extend(["0x0", factory_bin])

    captured = []
    last_pct = -1
    saw_verify = False

    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        bufsize=1,
    )
    assert proc.stdout is not None
    for line in proc.stdout:
        captured.append(line)
        s = line.strip()
        low = s.lower()
        if "erasing flash" in low:
            print("  • Preparing flash memory...", flush=True)
        elif "writing at 0x" in low:
            m = re.search(r"\((\d+)\s*%\)", s)
            if m:
                pct = int(m.group(1))
                if pct >= last_pct + 5 or pct == 100:
                    last_pct = pct
                    filled = int(pct // 5)
                    bar = "#" * filled + "-" * (20 - filled)
                    print(f"\r  • Writing firmware  [{bar}] {pct:3d}%", end="", flush=True)
        elif "hash of data verified" in low:
            saw_verify = True
            if last_pct >= 0:
                print()
            print(f"  {GREEN}✓ Firmware written and verified!{RESET}", flush=True)

    if last_pct >= 0 and not saw_verify:
        print()
    rc = proc.wait()
    return rc == 0, "".join(captured)


def step3_flash(port, version, factory_bin):
    print(f"{BOLD}Step 3 of 5 — Installing OpenSigma Studio v{version}{RESET}")
    print("  Please keep the USB-C cable connected (takes ~15–25 seconds).")

    # Attempt 1: automatic entry (works seamlessly on most boards)
    ok, log = run_esptool_clean(port, factory_bin, "default-reset", compressed=True)
    if ok:
        print()
        return True

    # Translate error and guide through manual Download Mode (up to 3 calm retries)
    for attempt in range(1, 4):
        reason = explain_error(log) if attempt == 1 else "Let's try one more time in Download Mode."
        prompt_bootloader_mode(reason)
        ports = find_esp32_ports()
        if ports:
            port = ports[0].device
        else:
            port = step2_detect(timeout_s=30)
            if not port:
                print(f"\n{YELLOW}Couldn't see the ESP32-S3 on USB.{RESET} Double-check the cable and try again.")
                continue
        print(f"  Retrying installation (attempt {attempt} of 3)...")
        ok, log = run_esptool_clean(port, factory_bin, "no-reset", compressed=True)
        if not ok:
            # Fallback to uncompressed write in case USB-Serial bridge dislikes -z
            ok, log = run_esptool_clean(port, factory_bin, "no-reset", compressed=False)
        if ok:
            print()
            return True

    print(f"\n{RED}{BOLD}Installation could not finish.{RESET}")
    print(f"  What happened: {explain_error(log)}")
    print("\n  Easy things to check:")
    print("    1. Close any other program using the USB port (Chrome Web Serial, Arduino IDE, Terminal).")
    print("    2. Try a different USB-C data cable plugged directly into your computer.")
    print(f"    3. Or open {BOLD}flash.html{RESET} in Chrome / Edge for the browser installer.")
    return False


def send_serial_cmd(port, obj, timeout_s=5.0, match_key="cmd"):
    import serial
    want_cmd = obj.get("cmd")
    deadline = time.time() + timeout_s
    ser = None
    try:
        # MicroPython TinyUSB CDC suppresses stdout when DTR=False; keep RTS=False to avoid reset pulses
        ser = serial.Serial()
        ser.port = port
        ser.baudrate = 115200
        ser.timeout = 0.35
        ser.dsrdtr = False
        ser.rtscts = False
        ser.dtr = True
        ser.rts = False
        ser.open()
        try:
            ser.dtr = True
        except Exception:
            pass
        time.sleep(0.25)
        try:
            ser.reset_input_buffer()
        except Exception:
            pass
        payload = (json.dumps(obj) + "\n").encode("utf-8")
        ser.write(payload)
        ser.flush()
        buf = b""
        while time.time() < deadline:
            chunk = ser.read(1024)
            if chunk:
                buf += chunk
                lines = buf.splitlines(True)
                buf = b""
                for raw in lines:
                    if not raw.endswith((b"\n", b"\r")):
                        buf = raw
                        continue
                    s = raw.strip()
                    if s.startswith(b"{"):
                        try:
                            parsed = json.loads(s.decode("utf-8", "ignore"))
                        except Exception:
                            continue
                        if isinstance(parsed, dict):
                            if match_key == "fw" and parsed.get("fw"):
                                return parsed
                            if parsed.get("cmd") == want_cmd:
                                return parsed
    except Exception:
        # Normal when the ESP32-S3 resets or briefly drops USB during re-enumeration
        return None
    finally:
        if ser is not None:
            try:
                ser.close()
            except Exception:
                pass
    return None


def probe_hello(port, timeout_s=4.0):
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        slice_t = min(1.5, max(0.5, deadline - time.time()))
        res = send_serial_cmd(port, {"cmd": "HELLO"}, timeout_s=slice_t, match_key="fw")
        if res and res.get("fw"):
            return res
    return None


def step4_verify():
    print(f"{BOLD}Step 4 of 5 — Starting OpenSigma on your ESP32-S3{RESET}")
    try:
        # One quick silent check in case esptool's auto-reset already booted OpenSigma cleanly
        time.sleep(2.0)
        ports = find_esp32_ports()
        if ports:
            dev = ports[0].device
            hello = send_serial_cmd(dev, {"cmd": "HELLO"}, timeout_s=2.5, match_key="fw")
            if hello and hello.get("fw"):
                print(f"  {GREEN}✓ OpenSigma v{hello.get('fw')} booted automatically and is running live!{RESET}\n")
                return hello, dev

        while True:
            print("  • Unplug the USB-C cable from your ESP32-S3, wait 1 second, and plug it back in.")
            clear_hint("(Unplugging & replugging is much easier and more reliable than the tiny RST button on the XIAO!)")
            try:
                ans = input(f"\n  {CYAN}Press Enter once you've plugged USB-C back in (or type 's' to skip Wi-Fi setup): {RESET}").strip().lower()
            except EOFError:
                return None, None
            if ans in ("s", "skip"):
                return None, None

            # Wait up to 12 seconds for the USB port to re-appear
            print("  Waiting for ESP32-S3 to start up...")
            port_deadline = time.time() + 12
            dev = None
            while time.time() < port_deadline:
                try:
                    ports = find_esp32_ports()
                    if ports:
                        dev = ports[0].device
                        break
                except Exception:
                    pass
                time.sleep(0.5)

            if dev:
                time.sleep(1.5)
                hello_deadline = time.time() + 10
                while time.time() < hello_deadline:
                    try:
                        hello = probe_hello(dev, timeout_s=2.5)
                        if hello and hello.get("fw"):
                            print(f"  {GREEN}✓ OpenSigma v{hello.get('fw')} is running live!{RESET}\n")
                            return hello, dev
                    except Exception:
                        pass
                    time.sleep(0.6)

            print(f"\n  {YELLOW}OpenSigma didn't answer yet{RESET} — make sure the USB-C cable was fully unplugged")
            print("  for 1 second and plugged back in (without holding the BOOT button).\n")
    except KeyboardInterrupt:
        return None, None


def step5_wifi_setup(port):
    print(f"{BOLD}Step 5 of 5 (Optional) — Connect to Your Home Wi-Fi Right Now{RESET}")
    print("  Setting up Wi-Fi now lets you skip the 'OpenSigma-DSP' hotspot later —")
    print("  you can even do this before wiring the ESP32-S3 to your JAB amplifier.")
    print(f"  {YELLOW}Note:{RESET} Using a Seeed XIAO ESP32-S3? Make sure the external IPEX Wi-Fi antenna")
    print("  is clicked firmly onto the board before scanning.")
    try:
        ans = input(f"  Would you like to connect this speaker to your home Wi-Fi now? [Y/n]: ").strip().lower()
    except EOFError:
        return None
    if ans in ("n", "no"):
        print("  Skipped — you can always configure Wi-Fi later via the OpenSigma-DSP hotspot.\n")
        return None

    while True:
        print(f"\n  {CYAN}Scanning nearby 2.4 GHz Wi-Fi networks...{RESET}")
        scan = send_serial_cmd(port, {"cmd": "WIFI_SCAN"}, timeout_s=10.0)
        networks = (scan.get("networks") if isinstance(scan, dict) else None) or []
        ssid = ""
        if networks:
            print("\n  Nearby 2.4 GHz networks:")
            shown = networks[:15]
            for idx, net in enumerate(shown, 1):
                n_ssid = net.get("ssid", "")
                rssi = net.get("rssi", "")
                rssi_txt = f" ({rssi} dBm)" if rssi != "" else ""
                print(f"    [{idx}] {n_ssid}{rssi_txt}")
            print("    [0] Type Wi-Fi name manually")
            try:
                pick = input(f"\n  Choose network [1-{len(shown)}, or 0 to type]: ").strip()
            except EOFError:
                return None
            if pick.isdigit() and 1 <= int(pick) <= len(shown):
                ssid = str(shown[int(pick) - 1].get("ssid", "")).strip()
            elif pick == "0" or not pick:
                try:
                    ssid = input("  Enter 2.4 GHz Wi-Fi name (SSID): ").strip()
                except EOFError:
                    return None
            else:
                ssid = pick
        else:
            print(f"\n  {YELLOW}No 2.4 GHz Wi-Fi networks found.{RESET}")
            print("    • Using a Seeed XIAO ESP32-S3? Snap the external IPEX antenna onto the brass connector!")
            print("    • Make sure a 2.4 GHz router is nearby (ESP32-S3 does not see 5 GHz-only Wi-Fi).")
            try:
                ssid = input("  Type 'r' to rescan, enter your Wi-Fi name manually, or press Enter to skip: ").strip()
            except EOFError:
                return None
            if ssid.lower() in ("r", "rescan"):
                continue

        if not ssid:
            print("  Empty network name — skipping Wi-Fi setup.\n")
            return None

        try:
            pwd = input(f"  Enter password for '{ssid}' (leave blank if open): ")
        except EOFError:
            return None

        print(f"  {CYAN}Connecting ESP32-S3 to '{ssid}' (takes up to 15 seconds)...{RESET}")
        res = send_serial_cmd(port, {"cmd": "WIFI_SAVE", "ssid": ssid, "password": pwd}, timeout_s=18.0)
        if res and res.get("ok"):
            ip = res.get("ip", "")
            host = res.get("host", "opensigma.local")
            try:
                raw_host = input(
                    "  Host address [.local] — press Enter for 'opensigma' (opensigma.local),\n"
                    "  or type a custom name (e.g. 'workshop', 'jab4'): "
                ).strip()
            except EOFError:
                raw_host = ""
            if raw_host:
                custom_slug = sanitize_hostname(raw_host)
                if custom_slug != "opensigma":
                    cfg_res = send_serial_cmd(
                        port,
                        {"cmd": "SYSTEM_CONFIG_SAVE", "hostname": custom_slug, "name": custom_slug, "reboot": False},
                        timeout_s=6.0,
                    )
                    if cfg_res and cfg_res.get("ok"):
                        host = cfg_res.get("host", f"{custom_slug}.local")
                        print(f"  {GREEN}✓ Custom host address saved:{RESET} http://{host}")
                    else:
                        print(f"  {YELLOW}Note:{RESET} Could not save custom hostname — keeping http://{host} (you can change it in Tools later).")
            print(f"  {GREEN}✓ Connected to '{ssid}'!{RESET} (IP: {ip} / http://{host})\n")
            return {"ssid": ssid, "ip": ip, "host": host}

        err_code = res.get("err", "TIMEOUT") if isinstance(res, dict) else "NO_RESPONSE"
        print(f"\n  {YELLOW}Could not connect to '{ssid}' ({err_code}).{RESET}")
        print("  Double-check the password and make sure it is a 2.4 GHz network (ESP32-S3 does not support 5 GHz-only Wi-Fi).")
        try:
            retry = input("  Try again? [Y/n]: ").strip().lower()
        except EOFError:
            return None
        if retry in ("n", "no"):
            print("  Skipped — your board will still start the 'OpenSigma-DSP' hotspot.\n")
            return None


def print_success(version, hello, wifi_result=None):
    print(f"\n{GREEN}{BOLD}=============================================================={RESET}")
    if hello and wifi_result and wifi_result.get("ip"):
        print(f"{GREEN}{BOLD}  ✓ SUCCESS! OpenSigma Studio v{hello.get('fw')} is installed & connected to '{wifi_result.get('ssid')}'!{RESET}")
        print(f"  Home Wi-Fi : {wifi_result.get('ssid')}")
        print(f"  Open UI at : http://{wifi_result.get('ip')}   (or http://{wifi_result.get('host', 'opensigma.local')})")
    elif hello:
        wifi = hello.get("wifi", {})
        ssid = wifi.get("ap_ssid", "OpenSigma-DSP")
        ip = wifi.get("ip", "192.168.4.1")
        print(f"{GREEN}{BOLD}  ✓ FIRMWARE INSTALLED (v{hello.get('fw')}) — Running in Setup Hotspot Mode{RESET}")
        print("  (Home Wi-Fi was not configured yet — join the setup hotspot below whenever you're ready.)")
        print(f"  Setup Hotspot : {ssid}  (http://{ip})")
    else:
        print(f"{GREEN}{BOLD}  ✓ FIRMWARE INSTALLED (v{version}) — Ready to Power On!{RESET}")
        print("  (Home Wi-Fi was not configured yet — tap RST once or replug power to start the setup hotspot.)")
    print(f"{GREEN}{BOLD}=============================================================={RESET}\n")

    print(f"{BOLD}Next Steps:{RESET}")
    print("  1. Unplug the USB-C cable from your computer.")
    print("  2. Make sure your JAB amplifier power is OFF, then connect the 4 wires:")
    print("       • SDA  → GPIO 8   (Seeed XIAO: D9)")
    print("       • SCL  → GPIO 9   (Seeed XIAO: D10)")
    print("       • GND  → GND")
    print("       • +5V  → 5V       (via 1N5819 diode, silver band toward ESP32)")
    print("       (Leave WP and RST unconnected. On JAB4, J4 pins are reversed — check silkscreen!)")
    if wifi_result and wifi_result.get("ip"):
        print(f"  3. Turn your JAB amplifier ON (wait ~5 seconds) and open:")
        print(f"       {BOLD}http://{wifi_result.get('ip')}{RESET}   or   {BOLD}http://{wifi_result.get('host', 'opensigma.local')}{RESET}")
    else:
        print("  3. Turn your JAB amplifier ON (wait ~5 seconds) and connect your phone/laptop")
        print("     to Wi-Fi hotspot  OpenSigma-DSP  — then open:")
        print(f"       {BOLD}http://192.168.4.1{RESET}   (make sure it starts with http://, NOT https://)")
    print("  4. If OpenSigma says 'Waiting for JAB Amplifier DSP' while music is playing,")
    print("     SDA and SCL are probably swapped — just swap Pin 1 & Pin 2 in the white plug.\n")


def main():
    if os.name == "nt":
        os.system("")  # Enable ANSI colors on Windows 10/11

    version, factory_bin = find_factory_bin()
    if not factory_bin:
        print(f"{RED}{BOLD}Setup file missing.{RESET}")
        print("  Could not find opensigma-esp32s3-v*-factory.bin in this folder:")
        print(f"  {SCRIPT_DIR}")
        print("  Please keep all OpenSigma-Studio files together in the same folder.")
        return 1

    banner(version)
    if not ensure_packages():
        return 1

    step1_connect()
    port = step2_detect(timeout_s=90)
    if not port:
        print(f"\n{RED}No ESP32-S3 was detected on USB-C.{RESET}")
        print("  Easy fix:")
        print("    1. Check that the power LED on the ESP32-S3 turns ON.")
        print("    2. Try a different USB-C cable (many charging cables have no data wires).")
        print("    3. Hold BOOT, tap RST once, release BOOT, then double-click this installer again.")
        return 1

    if not step3_flash(port, version, factory_bin):
        return 1

    hello, live_port = step4_verify()
    wifi_result = step5_wifi_setup(live_port) if (hello and live_port) else None
    print_success(version, hello, wifi_result)
    return 0


if __name__ == "__main__":
    try:
        code = main()
    except KeyboardInterrupt:
        print(f"\n{YELLOW}Setup cancelled by user.{RESET}")
        code = 130
    except Exception as exc:
        print(f"\n{YELLOW}Setup stopped unexpectedly:{RESET} {exc}")
        print("  If your ESP32-S3 was just unplugged or reset, replug the USB-C cable and run the installer again.")
        code = 1
    try:
        input("Press Enter to close this window...")
    except EOFError:
        pass
    sys.exit(code)
