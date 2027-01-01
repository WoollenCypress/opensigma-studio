# OpenSigma UI — Self-Hosted Wi-Fi + USB-C to I2C DSP Bridge (main.py)
# Target: ESP32-S3 (4MB Flash / 2MB PSRAM, MicroPython v1.25.0)
# Wiring to Wondom JAB4 / JAB5 / JAB6 6-Pin JST-PH 2.0mm Socket (J3):
#   Pin 1 (SDA) -> GPIO 8
#   Pin 2 (SCL) -> GPIO 9
#   Pin 3 (WP)  -> GPIO 10 (optional EEPROM Write Protect)
#   Pin 4 (GND) -> GND
#   Pin 5 (+5V) -> 5V / VIN (powers the ESP32-S3 automatically when JAB is on!)
#   Pin 6 (RST) -> Leave Open

import binascii, gc, json, machine, network, os, socket, struct, sys, time, uselect
from machine import Pin, I2C

FW_VERSION = "3.2.7"
DSP_PROGRAM_V3 = "OPENSIGMA_V3"
BOOT_PRESET_SCHEMA = "OPENSIGMA_V3_2_0"
V3_MAGIC_ADDR = 0x03FE
V3_IFACE_MAGIC_ADDR = 0x0807
V3_MAGIC_BYTES = [0x05, 0xA3, 0x72, 0x20]
v3_iface_magic_ok = False
v3_last_verified_ms = 0
standby_asleep = False
V3_DELAY_ADDRS = (0x009F, 0x00A0, 0x0191, 0x0192)
V3_DELAY_MAX = {0x009F: 480, 0x00A0: 480, 0x0191: 240, 0x0192: 240}
BOOT_PRESET_FILE = "/boot_preset.json"
WIFI_CONFIG_FILE = "/wifi.json"
APP_HTML_GZ = "/index.html.gz"
SYSTEM_CONFIG_FILE = "/system_config.json"
SYSTEM_STATE_FILE = "/system_state.json"
PROFILES_DIR = "/profiles"
DEFAULT_HOSTNAME = "opensigma"
HOSTNAME = DEFAULT_HOSTNAME
AP_SSID = "OpenSigma-DSP"
I2C_BOOT_GUARD_MS = 3500
DSP_PROBE_ADDRS = (0x38, 0x39, 0x3A, 0x3B, 0x34, 0x35, 0x36, 0x37)
OTA_ALLOWED = {"main.py": (2000, 120000), "index.html.gz": (10000, 262144)}
SESSION_LEASE_MS = 35000
MUTATING_CMDS = (
    "WRITE", "SAFELOAD_523", "PRESET_BEGIN", "PRESET_ADD", "PRESET_COMMIT",
    "PRESET_CLEAR", "SYNC_AND_SAVE", "LOAD_DSP_V3", "SYSTEM_CONFIG_SAVE", "STATE_SAVE",
    "PROFILE_SAVE", "PROFILE_DELETE", "WIFI_SAVE", "WIFI_FORGET", "REBOOT", "FACTORY_RESET"
)
active_session = None
reboot_at_ms = None

def _has_file(path):
    try:
        os.stat(path)
        return True
    except Exception:
        return False

def sanitize_slug(raw, fallback="profile", max_len=28):
    s = str(raw or "").lower()
    out = []
    prev_dash = True
    for ch in s:
        if ("a" <= ch <= "z") or ("0" <= ch <= "9"):
            out.append(ch)
            prev_dash = False
        elif not prev_dash:
            out.append("-")
            prev_dash = True
    res = "".join(out).strip("-")[:max_len].strip("-")
    return res if res else fallback

# 1. Hardware I2C Bus (keep GPIO 8/9 Hi-Z during ADAU1701 self-boot from 0x50 EEPROM, then lazy open-drain init + 9-clock recovery)
boot_start_ms = time.ticks_ms()
i2c = None
last_i2c_stuck = False
last_i2c_pins = (1, 1)
# Note: GPIO 10 (optional EEPROM WP) is left untouched so this firmware is 100% safe on XIAO ESP32-S3 Plus (where GPIO 10 = ADC_BAT).

def _is_i2c_timeout_err(exc):
    try:
        if getattr(exc, "args", None) and len(exc.args) > 0 and exc.args[0] in (110, 116):
            return True
    except Exception:
        pass
    return "ETIMEDOUT" in str(exc)

def _read_i2c_pins():
    sda_v = Pin(8, Pin.IN, Pin.PULL_UP).value()
    scl_v = Pin(9, Pin.IN, Pin.PULL_UP).value()
    return (sda_v, scl_v)

def recover_i2c_bus():
    global i2c, last_i2c_stuck, last_i2c_pins
    i2c = None
    sda_v, scl_v = _read_i2c_pins()
    if sda_v == 1 and scl_v == 1:
        last_i2c_pins = (1, 1)
        last_i2c_stuck = False
        return True
    scl_od = Pin(9, Pin.OPEN_DRAIN, Pin.PULL_UP, value=1)
    sda_od = Pin(8, Pin.OPEN_DRAIN, Pin.PULL_UP, value=1)
    time.sleep_us(20)
    for _ in range(9):
        if sda_od.value() == 1:
            break
        scl_od.value(0)
        time.sleep_us(10)
        scl_od.value(1)
        time.sleep_us(10)
    scl_od.value(0)
    time.sleep_us(10)
    sda_od.value(0)
    time.sleep_us(10)
    scl_od.value(1)
    time.sleep_us(10)
    sda_od.value(1)
    time.sleep_us(20)
    sda_v, scl_v = _read_i2c_pins()
    last_i2c_pins = (sda_v, scl_v)
    last_i2c_stuck = not (sda_v == 1 and scl_v == 1)
    return not last_i2c_stuck

def get_i2c():
    global i2c
    if i2c is None:
        elapsed = time.ticks_diff(time.ticks_ms(), boot_start_ms)
        if elapsed < I2C_BOOT_GUARD_MS:
            time.sleep_ms(I2C_BOOT_GUARD_MS - elapsed)
        recover_i2c_bus()
        try:
            i2c = I2C(0, scl=Pin(9), sda=Pin(8), freq=100000, timeout=25000)
        except Exception:
            i2c = I2C(0, scl=Pin(9), sda=Pin(8), freq=100000)
    return i2c

# 2. DSP Detection, Register Access & 5.23 Safeload Engine
cached_dsp = "ADAU1701"
cached_addr = 0x34
dsp_v3_loaded = False

def detect_dsp():
    global cached_dsp, cached_addr, i2c, last_i2c_stuck, last_i2c_pins, dsp_v3_loaded
    bus = get_i2c()
    if last_i2c_stuck:
        i2c = None
        dsp_v3_loaded = False
        return ("NONE", cached_addr, [])
    devs = []
    retried = False
    for a in DSP_PROBE_ADDRS:
        try:
            bus.writeto(a, b"")
            devs.append(a)
        except OSError as e:
            if _is_i2c_timeout_err(e):
                if not retried and recover_i2c_bus():
                    retried = True
                    bus = get_i2c()
                    try:
                        bus.writeto(a, b"")
                        devs.append(a)
                        continue
                    except OSError as e2:
                        if _is_i2c_timeout_err(e2):
                            last_i2c_stuck = True
                            i2c = None
                            break
                        continue
                last_i2c_stuck = True
                i2c = None
                break
        except Exception:
            pass
    for a in (0x38, 0x39, 0x3A, 0x3B):
        if a in devs:
            cached_dsp = "ADAU1452"
            cached_addr = a
            last_i2c_stuck = False
            last_i2c_pins = (1, 1)
            return ("ADAU1452", a, devs)
    for a in (0x34, 0x35, 0x36, 0x37):
        if a in devs:
            cached_dsp = "ADAU1701"
            cached_addr = a
            last_i2c_stuck = False
            last_i2c_pins = (1, 1)
            return ("ADAU1701", a, devs)
    dsp_v3_loaded = False
    return ("NONE", cached_addr, devs)

def write_reg(addr, reg16, data_bytes):
    hdr = bytes([(reg16 >> 8) & 0xFF, reg16 & 0xFF])
    payload = hdr + bytes(data_bytes)
    try:
        get_i2c().writeto(addr, payload)
    except OSError as e:
        if _is_i2c_timeout_err(e) and recover_i2c_bus():
            get_i2c().writeto(addr, payload)
        else:
            raise

def read_reg(addr, reg16, nbytes):
    hdr = bytes([(reg16 >> 8) & 0xFF, reg16 & 0xFF])
    try:
        bus = get_i2c()
        bus.writeto(addr, hdr, False)
        return list(bus.readfrom(addr, nbytes))
    except OSError as e:
        if _is_i2c_timeout_err(e) and recover_i2c_bus():
            bus = get_i2c()
            bus.writeto(addr, hdr, False)
            return list(bus.readfrom(addr, nbytes))
        raise

def exec_safeload_523(i2c_addr, base, words):
    if len(words) == 1 and base in V3_DELAY_MAX:
        w = words[0]
        n = (w[0] << 24) | (w[1] << 16) | (w[2] << 8) | w[3]
        n = max(1, min(V3_DELAY_MAX[base], n))
        words = [[(n >> 24) & 0xFF, (n >> 16) & 0xFF, (n >> 8) & 0xFF, n & 0xFF]]
    for i in range(5):
        if i < len(words):
            write_reg(i2c_addr, 0x0810 + i, [0x00] + words[i])
            write_reg(i2c_addr, 0x0815 + i, [(base + i) >> 8, (base + i) & 0xFF])
        else:
            write_reg(i2c_addr, 0x0815 + i, [0x0F, 0xFF])
    write_reg(i2c_addr, 0x081C, [0x00, 0x3C])  # Trigger IST bit

# OpenSigma v3.2 Multi-Band ADAU1701 Program (1005/1024 instr, 550 params, 1944 data RAM, 3x Peak Limiters)
DSP_V3_PROG_ACTIVE_B64 = (
    "AAAAAAEAAADoAQAAAAABAAgA6AEAAAAAAQAQAOgBAAAAAAEAGADoAQAAAAABACAA6AEAAAAAAQAo"
    "AOgBAAoAIAEAAgBAAQAiASIBACoBRAEAAAAAAQA4AOIBAHAA5AEAUgIgAQBCAjQBADEIIkEAOQgi"
    "AQBIAOIBAAAAAAEAWADyAQCKAyABAHoDNAEAaQgiQQBxCCIBAIAA4gEAAAAAAQCQAPIB//IEIAEA"
    "oQgiQQDAAOIBALEIIAEAoQg0AQDCBSIBAKgA4gEAqADAAQC4APIBAE//IAEA2ADiAQCH/yABAPAA"
    "4gEBGgkgAQESCiIBAQIJNAEA+goiAQDaBiIBANIHIgEAyggiAQAAAAABAQgA4gEBIADyAQFKCSAB"
    "AUIKIgEBMgk0AQEqCiIBAPIGIgEA6gciAQDiCCIBAAAAAAEBOADiAQFQAPIBAXoOIAEBcg8iAQFi"
    "DjQBAVoPIgEBCgsiAQECDCIBAPoNIgEAAAAAAQFoAOIBAYAA8gEBqhMgAQGiFCIBAZITNAEBihQi"
    "AQFqECIBAWIRIgEBWhIiAQAAAAABAZgA4gEBsADyAQHaGCABAdIZIgEBwhg0AQG6GSIBAZoVIgEB"
    "khYiAQGKFyIBAAAAAAEByADiAQHgAPIBAgodIAECAh4iAQHyHTQBAeoeIgEByhoiAQHCGyIBAboc"
    "IgEAAAAAAQH4AOIBAhAA8gECOiIgAQIyIyIBAiIiNAECGiMiAQH6HyIBAfIgIgEB6iEiAQAAAAAB"
    "AigA4gECQADyAQJqJyABAmIoIgECUic0AQJKKCIBAiokIgECIiUiAQIaJiIBAAAAAAECWADiAQJw"
    "APIBAposIAECki0iAQKCLDQBAnotIgECWikiAQJSKiIBAkorIgEAAAAAAQKIAOIBAqAA8gECyjEg"
    "AQLCMiIBArIxNAECqjIiAQKKLiIBAoIvIgECejAiAQAAAAABArgA4gEC0ADyAQL6NiABAvI3IgEC"
    "4jY0AQLaNyIBArozIgECsjQiAQKqNSIBAAAAAAEC6ADiAQMAAPIBAyo7IAEDIjwiAQMSOzQBAwo8"
    "IgEC6jgiAQLiOSIBAto6IgEAAAAAAQMYAOIBAzAA8gEDWkAgAQNSQSIBA0JANAEDOkEiAQMaPSIB"
    "AxI+IgEDCj8iAQAAAAABA0gA4gEDYADyAQOKRSABA4JGIgEDckU0AQNqRiIBA0pCIgEDQkMiAQM6"
    "RCIBAAAAAAEDeADiAQOQAPIBA7pKIAEDsksiAQOiSjQBA5pLIgEDekciAQNySCIBA2pJIgEAAAAA"
    "AQOoAOIBA8AA8gED6k8gAQPiUCIBA9JPNAEDylAiAQOqTCIBA6JNIgEDmk4iAQAAAAABA9gA4gED"
    "8ADyAQEKUSABATpSIgEAAAAAASeYAOIBAQpTIAEBOlQiAQAAAAABKZAA4gEEGlggAQQSWSIBBAJY"
    "NAED+lkiAQE6VSIBATJWIgEBKlciAQAAAAABBAgA4gEEIADyAQRKXSABBEJeIgEEMl00AQQqXiIB"
    "BApaIgEEAlsiAQP6XCIBAAAAAAEEOADiAQRQAPIBBHpiIAEEcmMiAQRiYjQBBFpjIgEEOl8iAQQy"
    "YCIBBCphIgEAAAAAAQRoAOIBBIAA8gEEqmcgAQSiaCIBBJJnNAEEimgiAQRqZCIBBGJlIgEEWmYi"
    "AQAAAAABBJgA4gEEsADyAQTabCABBNJtIgEEwmw0AQS6bSIBBJppIgEEkmoiAQSKayIBAAAAAAEE"
    "yADiAQTgAPIBBQpxIAEFAnIiAQTycTQBBOpyIgEEym4iAQTCbyIBBLpwIgEAAAAAAQT4AOIBBRAA"
    "8gEFOnYgAQUydyIBBSJ2NAEFGnciAQT6cyIBBPJ0IgEE6nUiAQAAAAABBSgA4gEFQADyAQVqeyAB"
    "BWJ8IgEFUns0AQVKfCIBBSp4IgEFInkiAQUaeiIBAAAAAAEFWADiAQVwAPIBBZqAIAEFkoEiAQWC"
    "gDQBBXqBIgEFWn0iAQVSfiIBBUp/IgEAAAAAAQWIAOIBBaAA8gEFyoUgAQXChiIBBbKFNAEFqoYi"
    "AQWKgiIBBYKDIgEFeoQiAQAAAAABBbgA4gEF0ADyAQX6iiABBfKLIgEF4oo0AQXaiyIBBbqHIgEF"
    "sogiAQWqiSIBAAAAAAEF6ADiAQYAAPIBBiqPIAEGIpAiAQYSjzQBBgqQIgEF6owiAQXijSIBBdqO"
    "IgEAAAAAAQYYAOIBBjAA8gEGWpQgAQZSlSIBBkKUNAEGOpUiAQYakSIBBhKSIgEGCpMiAQAAAAAB"
    "BkgA4gEGYADyAQaKmSABBoKaIgEGcpk0AQZqmiIBBkqWIgEGQpciAQY6mCIBAAAAAAEGeADiAQaQ"
    "APIBAQqbIAEBOpwiAQAAAAABJMgA4gEBCp0gAQE6niIBAAAAAAEmMADiAQACn6ABBqEIIAEGmADi"
    "AQZ5CCABBqAA4oEAAqCgARWxCCABFagA4gED2QggARWwAOKBJNqkIAEk0qUiASTKoSIBJMKiIgEk"
    "uqMiASTgAOIBJPKpIAEk6qoiASTipiIBJNqnIgEk0qgiAST4AOIBJQquIAElAq8iAST6qyIBJPKs"
    "IgEk6q0iASUQAOIBJSKzIAElGrQiASUSsCIBJQqxIgElArIiASUoAOIBJTq4IAElMrkiASUqtSIB"
    "JSK2IgElGrciASVAAOIBJVK9IAElSr4iASVCuiIBJTq7IgElMrwiASVYAOIBJWrCIAElYsMiASVa"
    "vyIBJVLAIgElSsEiASVwAOIBJYLHIAElesgiASVyxCIBJWrFIgElYsYiASWIAOIBJZrMIAElks0i"
    "ASWKySIBJYLKIgElessiASWgAOIBJbLRIAElqtIiASWiziIBJZrPIgElktAiASW4AOIBJcrWIAEl"
    "wtciASW60yIBJbLUIgElqtUiASXQAOIBJeLbIAEl2twiASXS2CIBJcrZIgElwtoiASXoAOIBJfrg"
    "IAEl8uEiASXq3SIBJeLeIgEl2t8iASYAAOIBJhLlIAEmCuYiASYC4iIBJfrjIgEl8uQiASYYAOIB"
    "JkLqIAEmOusiASYy5yIBJiroIgEmIukiASZIAOIBJlrvIAEmUvAiASZK7CIBJkLtIgEmOu4iASZg"
    "AOIBJnL0IAEmavUiASZi8SIBJlryIgEmUvMiASZ4AOIBJor5IAEmgvoiASZ69iIBJnL3IgEmavgi"
    "ASaQAOIBJqL+IAEmmv8iASaS+yIBJor8IgEmgv0iASaoAOIBJrsDIAEmswQiASarACIBJqMBIgEm"
    "mwIiASbAAOIBJtMIIAEmywkiASbDBSIBJrsGIgEmswciASbYAOIBJusNIAEm4w4iASbbCiIBJtML"
    "IgEmywwiASbwAOIBJwMSIAEm+xMiASbzDyIBJusQIgEm4xEiAScIAOIBJxsXIAEnExgiAScLFCIB"
    "JwMVIgEm+xYiAScgAOIBJzMcIAEnKx0iAScjGSIBJxsaIgEnExsiASc4AOIBJ0shIAEnQyIiASc7"
    "HiIBJzMfIgEnKyAiASdQAOIBJ2MmIAEnWyciASdTIyIBJ0skIgEnQyUiASdoAOIBJ3srIAEncywi"
    "ASdrKCIBJ2MpIgEnWyoiASeAAOIBJ8MwIAEnuzEiASerMDQBJ6MxIgEnmy0iASeTLiIBJ4svIgEA"
    "AAAAASewAOIBJ8gA8gEn8zUgASfrNiIBJ9s1NAEn0zYiASezMiIBJ6szIgEnozQiAQAAAAABJ+AA"
    "4gEn+ADyASgjOiABKBs7IgEoCzo0ASgDOyIBJ+M3IgEn2zgiASfTOSIBAAAAAAEoEADiASgoAPIB"
    "KFM/IAEoS0AiASg7PzQBKDNAIgEoEzwiASgLPSIBKAM+IgEAAAAAAShAAOIBKFgA8gEog0QgASh7"
    "RSIBKGtENAEoY0UiAShDQSIBKDtCIgEoM0MiAQAAAAABKHAA4gEoiADyASizSSABKKtKIgEom0k0"
    "ASiTSiIBKHNGIgEoa0ciAShjSCIBAAAAAAEooADiASi4APIBKONOIAEo208iASjLTjQBKMNPIgEo"
    "o0siASibTCIBKJNNIgEAAAAAASjQAOIBKOgA8gEpE1MgASkLVCIBKPtTNAEo81QiASjTUCIBKMtR"
    "IgEow1IiAQAAAAABKQAA4gEpGADyASlDWCABKTtZIgEpK1g0ASkjWSIBKQNVIgEo+1YiASjzVyIB"
    "AAAAAAEpMADiASlIAPIBKXNdIAEpa14iASlbXTQBKVNeIgEpM1oiASkrWyIBKSNcIgEAAAAAASlg"
    "AOIBKXgA8gEpu2IgASmzYyIBKaNiNAEpm2MiASmTXyIBKYtgIgEpg2EiAQAAAAABKagA4gEpwADy"
    "ASnrZyABKeNoIgEp02c0ASnLaCIBKatkIgEpo2UiASmbZiIBAAAAAAEp2ADiASnwAPIBKhtsIAEq"
    "E20iASoDbDQBKfttIgEp22kiASnTaiIBKctrIgEAAAAAASoIAOIBKiAA8gEqS3EgASpDciIBKjNx"
    "NAEqK3IiASoLbiIBKgNvIgEp+3AiAQAAAAABKjgA4gEqUADyASp7diABKnN3IgEqY3Y0ASpbdyIB"
    "KjtzIgEqM3QiASordSIBAAAAAAEqaADiASqAAPIBKqt7IAEqo3wiASqTezQBKot8IgEqa3giASpj"
    "eSIBKlt6IgEAAAAAASqYAOIBKrAA8gEq24AgASrTgSIBKsOANAEqu4EiASqbfSIBKpN+IgEqi38i"
    "AQAAAAABKsgA4gEq4ADyASsLhSABKwOGIgEq84U0ASrrhiIBKsuCIgEqw4MiASq7hCIBAAAAAAEq"
    "+ADiASsQAPIBKzuKIAErM4siASsjijQBKxuLIgEq+4ciASrziCIBKuuJIgEAAAAAASsoAOIBK0AA"
    "8gEra48gAStjkCIBK1OPNAErS5AiASsrjCIBKyONIgErG44iAQAAAAABK1gA4gErcADyAQADkaAB"
    "K4EIIAEreADiAStZCCABK4AA4oEAA5KgATMRCCABMwgA4gEpYQggATMQAOKBJhuTIAE6mADiAQAA"
    "AAABJ4OUIAE6oADiAQAAAAABBpuVIAE6qADiAQAAAAABFauWIAE6sADiAQAAAAABK3uXIAE6uADi"
    "AQAAAAABMwuYIAE6wADiAQAAAAABOqEMIAE7QADiATtAAMABO0f/IAE6mQxAATtIAOQBO0gAwAE7"
    "T/9ACTtP/yAjO2AA4gE6oADAATqn/yABOpgAwAE6n/9ACTqf/yAjAAAAAAE7UADiATtYAPIB//EH"
    "QAn/6QhCATthCCAB/+kIJCMAAAAAATswAOIBOygA8gE7KQogATsxCjQBAAAAAAH/6QiCAf/xCiAB"
    "/+kIQgE7aAD2ATtpCCIBOxAA4gEAAAAAATsQAPYjOukIIAk68ADiATrZCCAB//PHImc64ADiATsR"
    "CCJJOxEIIAE64ADiJ//zxiABOvAA4icAAAAAATrxCCAJ//kIIkE68ADiJjrhGiABAAAAAAE7GADi"
    "ATsgAPIBOxgAwAEAAAAAATsZCCABOxkMIAE7OADyAQADmqEB/+EIIAEAA5mhAf/hCCJBOvgA4gE7"
    "OQggATsgAMABOv//IAH/4QgiATsIAOIBOwgAwAE7IQggATqf/yABOsgA4gE6p/8gATrQAOIBOqkM"
    "IAE76ADiATvoAMABO+//IAE6sQxAATvwAOQBO/AAwAE79/9ACTv3/yAjPAgA4gE6qADAATqv/yAB"
    "OrAAwAE6t/9ACTq3/yAjAAAAAAE7+ADiATwAAPIB//EHQAn/6QhCATwJCCAB/+kIJCMAAAAAATvY"
    "AOIBO9AA8gE70QogATvZCjQBAAAAAAH/6QiCAf/xCiAB/+kIQgE8EAD2ATwRCCIBO7gA4gEAAAAA"
    "ATu4APYjO5EIIAk7mADiATuBCCAB//P2Imc7iADiATu5CCJJO7kIIAE7iADiJ//z9SABO5gA4icA"
    "AAAAATuZCCAJ//kIIkE7mADiJjuJGiABAAAAAAE7wADiATvIAPIBO8AAwAEAAAAAATvBCCABO8EM"
    "IAE74ADyAQADyaEB/+EIIAEAA8ihAf/hCCJBO6AA4gE74QggATvIAMABO6f/IAH/4QgiATuwAOIB"
    "O7AAwAE7yQggATq3/yABO3AA4gE6r/8gATt4AOIBOrkMIAE8kADiATyQAMABPJf/IAE6wQxAATyY"
    "AOQBPJgAwAE8n/9ACTyf/yAjPLAA4gE6uADAATq//yABOsAAwAE6x/9ACTrH/yAjAAAAAAE8oADi"
    "ATyoAPIB//EHQAn/6QhCATyxCCAB/+kIJCMAAAAAATyAAOIBPHgA8gE8eQogATyBCjQBAAAAAAH/"
    "6QiCAf/xCiAB/+kIQgE8uAD2ATy5CCIBPGAA4gEAAAAAATxgAPYjPDkIIAk8QADiATwpCCAB//Ql"
    "Imc8MADiATxhCCJJPGEIIAE8MADiJ//0JCABPEAA4icAAAAAATxBCCAJ//kIIkE8QADiJjwxGiAB"
    "AAAAAAE8aADiATxwAPIBPGgAwAEAAAAAATxpCCABPGkMIAE8iADyAQAD+KEB/+EIIAEAA/ehAf/h"
    "CCJBPEgA4gE8iQggATxwAMABPE//IAH/4QgiATxYAOIBPFgAwAE8cQggATrH/yABPBgA4gE6v/8g"
    "ATwgAOIBO3EIIAH/aAACATt5CCAB/3AAAgE6yQggAf8oAAIBOtEIIAH/MAACATwZCCAB/3gAAgE8"
    "IQggAf+AAAIB"
)

DSP_V3_HW_REGS = (
    (0x081C, b"\x00\x1C"),
    (0x081D, b"\x08"),
    (0x081E, b"\x08\x00"),
    (0x081F, b"\x00"),
    (0x0820, b"\x44\xFF\x40"),
    (0x0821, b"\x44\xFF\x04"),
    (0x0822, b"\x00\x00"),
    (0x0823, b"\x00\x00"),
    (0x0824, b"\x80\x00"),
    (0x0825, b"\x00\x00"),
    (0x0826, b"\x00\x00"),
    (0x0827, b"\x00\x01"),
    (0x081C, b"\x00\x1C"),
)

def build_dsp_v3_init_params():
    words = [0] * 550
    words[0x0000] = 0x00800000  # AUX In +1.0
    words[0x0001] = 0x00800000  # BT / I2S In +1.0
    words[0x0002] = 0x007FFCB9  # DC Block L pole
    words[0x0003] = 0x007FFCB9  # DC Block R pole
    words[0x0004] = 0x00800000  # Master Vol target +1.0
    words[0x0005] = 0x00000800  # Master Vol SW Slew Rate 12
    for start, count in (
        (0x0006, 1),
        (0x000B, 14),
        (0x0055, 14),
        (0x00A1, 14),
        (0x00E7, 14),
        (0x012D, 10),
        (0x015F, 10),
    ):
        for k in range(count):
            words[start + k * 5] = 0x00800000
    # J13 Sub default Mono-Sum L+R (0.5, 0.5)
    words[0x0051] = 0x00400000
    words[0x0052] = 0x00400000
    words[0x0053] = 0x00400000
    words[0x0054] = 0x00400000
    # J7 Line Out default Stereo L/R
    words[0x009B] = 0x00800000
    words[0x009C] = 0x00000000
    words[0x009D] = 0x00000000
    words[0x009E] = 0x00800000
    for a in V3_DELAY_ADDRS:
        words[a] = 0x00000001  # MultCtrlDelGrowAlg minimum valid delay = 1 sample (0 bypasses EQ!)
    for a in range(0x0193, 0x0199):
        words[a] = 0x00800000  # Output linear gains +1.0
    # 3x Stereo Full-Range Peak Limiters (-3.0 dBFS ceiling, 5 ms Hold, 250 ms Release / 80 dB/s)
    for base in (0x0199, 0x01C8, 0x01F7):
        for i in range(45):
            in_db = -90 + 3 * i
            if in_db <= -3.0:
                words[base + i] = 0x00800000
            else:
                words[base + i] = int(round((10.0 ** ((-3.0 - in_db) / 20.0)) * 0x00800000))
        words[base + 45] = 240  # Hold = 5 ms @ 48 kHz
        words[base + 46] = 146  # Decay = 80 dB/s (~250 ms release)
    buf = bytearray(550 * 4)
    for idx, w in enumerate(words):
        struct.pack_into(">I", buf, idx * 4, w)
    return buf

def is_opensigma_v3_loaded(i2c_addr, force_check=False):
    global dsp_v3_loaded, v3_iface_magic_ok, v3_last_verified_ms
    if dsp_v3_loaded and not force_check:
        if v3_iface_magic_ok:
            try:
                if read_reg(i2c_addr, V3_IFACE_MAGIC_ADDR, 4) != V3_MAGIC_BYTES:
                    dsp_v3_loaded = False
                    return False
            except Exception:
                dsp_v3_loaded = False
                return False
        v3_last_verified_ms = time.ticks_ms()
        return True
    try:
        check_addr = V3_IFACE_MAGIC_ADDR if v3_iface_magic_ok else V3_MAGIC_ADDR
        magic = read_reg(i2c_addr, check_addr, 4)
        if magic == V3_MAGIC_BYTES:
            dsp_v3_loaded = True
            v3_last_verified_ms = time.ticks_ms()
            return True
    except Exception:
        pass
    dsp_v3_loaded = False
    return False

def ensure_opensigma_v3_alive(i2c_addr, min_interval_ms=1500):
    global dsp_v3_loaded, v3_last_verified_ms, standby_asleep, i2c, last_i2c_stuck, last_i2c_pins
    if cached_dsp != "ADAU1701":
        return (True, False)
    now_ms = time.ticks_ms()
    if dsp_v3_loaded and time.ticks_diff(now_ms, v3_last_verified_ms) < min_interval_ms:
        return (True, False)
    try:
        if v3_iface_magic_ok:
            magic = read_reg(i2c_addr, V3_IFACE_MAGIC_ADDR, 4)
            if magic == V3_MAGIC_BYTES:
                v3_last_verified_ms = time.ticks_ms()
                return (True, False)
        else:
            read_reg(i2c_addr, 0x081C, 2)
            if dsp_v3_loaded:
                v3_last_verified_ms = time.ticks_ms()
                return (True, False)
    except OSError:
        dsp_v3_loaded = False
        standby_asleep = True
        i2c = None
        last_i2c_stuck = True
        try:
            last_i2c_pins = _read_i2c_pins()
        except Exception:
            pass
        return (False, False)
    ok = load_opensigma_v3_dsp(i2c_addr)
    if ok:
        saved_ops = load_boot_preset_ops()
        if saved_ops:
            replay_boot_preset_ops(i2c_addr, saved_ops)
    return (dsp_v3_loaded, True)

def load_opensigma_v3_dsp(i2c_addr):
    global dsp_v3_loaded, v3_iface_magic_ok, v3_last_verified_ms
    try:
        # Mute ADCs/DACs cleanly while clearing core (IFCW=1, ADM=0, DAM=0, CR=0)
        write_reg(i2c_addr, 0x081C, b"\x00\x40")
        time.sleep_ms(10)
        write_reg(i2c_addr, 0x0800, bytes(32))

        prog = binascii.a2b_base64(DSP_V3_PROG_ACTIVE_B64)
        total_instr = len(prog) // 5
        idx = 0
        while idx < total_instr:
            cnt = 16 if (total_instr - idx) >= 16 else (total_instr - idx)
            write_reg(i2c_addr, 0x0400 + idx, prog[idx * 5 : (idx + cnt) * 5])
            idx += cnt
        del prog
        gc.collect()

        nop16 = b"\x00\x00\x00\x00\x01" * 16
        while idx < 1024:
            cnt = 16 if (1024 - idx) >= 16 else (1024 - idx)
            write_reg(i2c_addr, 0x0400 + idx, nop16[: cnt * 5])
            idx += cnt

        params = build_dsp_v3_init_params()
        total_words = len(params) // 4
        widx = 0
        while widx < total_words:
            cnt = 16 if (total_words - widx) >= 16 else (total_words - widx)
            write_reg(i2c_addr, widx, params[widx * 4 : (widx + cnt) * 4])
            widx += cnt
        del params
        gc.collect()

        write_reg(i2c_addr, V3_MAGIC_ADDR, bytes(V3_MAGIC_BYTES))

        for reg, data in DSP_V3_HW_REGS:
            write_reg(i2c_addr, reg, data)
        time.sleep_ms(15)
        v3_iface_magic_ok = False
        try:
            write_reg(i2c_addr, V3_IFACE_MAGIC_ADDR, bytes(V3_MAGIC_BYTES))
            v3_iface_magic_ok = (read_reg(i2c_addr, V3_IFACE_MAGIC_ADDR, 4) == V3_MAGIC_BYTES)
        except Exception:
            v3_iface_magic_ok = False
        ok = is_opensigma_v3_loaded(i2c_addr, force_check=True)
        if ok:
            v3_last_verified_ms = time.ticks_ms()
        return ok
    except Exception:
        dsp_v3_loaded = False
        v3_iface_magic_ok = False
        gc.collect()
        return False

def _atomic_write_json(path, obj):
    tmp = path + ".tmp"
    gc.collect()
    try:
        with open(tmp, "w") as f:
            f.write(json.dumps(obj))
        try:
            os.rename(tmp, path)
        except OSError:
            try:
                os.remove(path)
            except OSError:
                pass
            os.rename(tmp, path)
    finally:
        gc.collect()

def _save_boot_preset_ops(ops):
    _atomic_write_json(BOOT_PRESET_FILE, {"dsp_program": BOOT_PRESET_SCHEMA, "ops": ops})

def load_boot_preset_ops():
    try:
        with open(BOOT_PRESET_FILE, "r") as f:
            data = json.loads(f.read())
        if isinstance(data, dict) and data.get("dsp_program") == BOOT_PRESET_SCHEMA and isinstance(data.get("ops"), list):
            return data["ops"]
    except Exception:
        pass
    return []

def count_boot_preset_ops():
    return len(load_boot_preset_ops())

def replay_boot_preset_ops(i2c_addr, ops):
    applied = 0
    for op in ops:
        try:
            ram = int(op["ram"])
            words = op["words"]
            if isinstance(words, list) and len(words) > 0:
                exec_safeload_523(i2c_addr, ram, words)
                applied += 1
                time.sleep_ms(12)
        except Exception:
            pass
    return applied

pending_boot_ops = []

# 2b. Per-Speaker System Identity, Persistent Active State & Named Runtime Profiles
VALID_BOARDS = ("AUTO", "JAB5", "JAB4", "JAB6", "CUSTOM")
VALID_TOPOS = ("2.1", "3_WAY_DIPO", "2_WAY_BIAMP", "4.0", "2.0_PBTL")

def _normalize_system_config(raw):
    cfg = raw if isinstance(raw, dict) else {}
    name = str(cfg.get("name") or "").strip()[:40] or "OpenSigma Speaker"
    host = sanitize_slug(cfg.get("hostname"), DEFAULT_HOSTNAME, 24)
    board = str(cfg.get("board") or "AUTO").upper()
    if board not in VALID_BOARDS:
        board = "AUTO"
    topo = str(cfg.get("topology") or "2.1")
    if topo not in VALID_TOPOS:
        topo = "2.1"
    return {
        "name": name,
        "hostname": host,
        "board": board,
        "topology": topo,
        "board_locked": bool(cfg.get("board_locked", False)),
        "topology_locked": bool(cfg.get("topology_locked", False)),
    }

def load_system_config():
    try:
        with open(SYSTEM_CONFIG_FILE, "r") as f:
            return _normalize_system_config(json.loads(f.read()))
    except Exception:
        return _normalize_system_config({})

def save_system_config(cfg):
    global system_cfg, HOSTNAME, AP_SSID
    norm = _normalize_system_config(cfg)
    system_cfg = norm
    HOSTNAME = norm["hostname"]
    AP_SSID = "OpenSigma-DSP" if HOSTNAME == DEFAULT_HOSTNAME else ("OpenSigma-" + HOSTNAME[:18])
    _atomic_write_json(SYSTEM_CONFIG_FILE, norm)
    return norm

def load_system_state():
    try:
        with open(SYSTEM_STATE_FILE, "r") as f:
            st = json.loads(f.read())
        if isinstance(st, dict):
            return st
    except Exception:
        pass
    return None

def save_system_state(st):
    _atomic_write_json(SYSTEM_STATE_FILE, st)

def _ensure_profiles_dir():
    try:
        os.mkdir(PROFILES_DIR)
    except OSError:
        pass

def list_profiles():
    items = []
    try:
        names = os.listdir(PROFILES_DIR)
    except OSError:
        return items
    for fn in names:
        if not fn.endswith(".json"):
            continue
        try:
            with open(PROFILES_DIR + "/" + fn, "r") as f:
                p = json.loads(f.read())
            if isinstance(p, dict):
                pid = sanitize_slug(p.get("id") or fn[:-5], "profile", 28)
                pname = str(p.get("name") or pid).strip()[:40] or pid
                items.append({
                    "id": pid,
                    "name": pname,
                    "board": str(p.get("board") or "AUTO"),
                    "topology": str(p.get("topology") or "2.1"),
                })
        except Exception:
            pass
    items.sort(key=lambda x: (x["name"].lower(), x["id"]))
    return items

def count_profiles():
    return len(list_profiles())

def save_profile(name, state_obj, board="AUTO", topology="2.1"):
    clean_name = str(name or "").strip()[:40]
    if not clean_name:
        return None
    _ensure_profiles_dir()
    pid = sanitize_slug(clean_name, "profile", 28)
    doc = {
        "id": pid,
        "name": clean_name,
        "board": str(board or "AUTO"),
        "topology": str(topology or "2.1"),
        "state": state_obj,
    }
    with open(PROFILES_DIR + "/" + pid + ".json", "w") as f:
        f.write(json.dumps(doc))
    return {"id": pid, "name": clean_name, "board": doc["board"], "topology": doc["topology"]}

def load_profile(pid):
    clean_id = sanitize_slug(pid, "", 28)
    if not clean_id:
        return None
    try:
        with open(PROFILES_DIR + "/" + clean_id + ".json", "r") as f:
            p = json.loads(f.read())
        if isinstance(p, dict):
            return p
    except Exception:
        pass
    return None

def delete_profile(pid):
    clean_id = sanitize_slug(pid, "", 28)
    if not clean_id:
        return False
    try:
        os.remove(PROFILES_DIR + "/" + clean_id + ".json")
        return True
    except Exception:
        return False

system_cfg = load_system_config()
HOSTNAME = system_cfg["hostname"]
AP_SSID = "OpenSigma-DSP" if HOSTNAME == DEFAULT_HOSTNAME else ("OpenSigma-" + HOSTNAME[:18])

# 3. Wi-Fi Stack (STA + mDNS <hostname>.local + Simultaneous/Fallback AP Setup)
try:
    network.hostname(HOSTNAME)
except Exception:
    pass

sta = network.WLAN(network.STA_IF)
ap = network.WLAN(network.AP_IF)
wifi_cfg = {"ssid": "", "password": ""}
wifi_mode = "AP"
wifi_connect_start_ms = boot_start_ms
wifi_last_retry_ms = boot_start_ms
ap_shutdown_at_ms = None

def load_wifi_config():
    try:
        with open(WIFI_CONFIG_FILE, "r") as f:
            cfg = json.loads(f.read())
        if isinstance(cfg, dict):
            return {
                "ssid": str(cfg.get("ssid") or ""),
                "password": str(cfg.get("password") or "")
            }
    except Exception:
        pass
    return {"ssid": "", "password": ""}

def save_wifi_config(ssid, password):
    global wifi_cfg
    wifi_cfg = {"ssid": str(ssid), "password": str(password or "")}
    with open(WIFI_CONFIG_FILE, "w") as f:
        f.write(json.dumps(wifi_cfg))

def clear_wifi_config():
    global wifi_cfg
    wifi_cfg = {"ssid": "", "password": ""}
    try:
        os.remove(WIFI_CONFIG_FILE)
    except Exception:
        pass

def _configure_sta_radio():
    try:
        sta.config(txpower=13)
    except Exception:
        pass
    try:
        sta.config(pm=0)
    except Exception:
        pass

def start_ap():
    ap.active(True)
    configured = False
    for kw in (
        {"ssid": AP_SSID, "security": 0},
        {"ssid": AP_SSID, "authmode": 0},
        {"essid": AP_SSID, "authmode": 0},
        {"ssid": AP_SSID},
        {"essid": AP_SSID},
    ):
        if not configured:
            try:
                ap.config(**kw)
                configured = True
            except Exception:
                pass
    try:
        ap.config(txpower=13)
    except Exception:
        pass

def stop_ap():
    try:
        if ap.active():
            ap.active(False)
    except Exception:
        pass

def get_wifi_status():
    sta_up = False
    sta_ip = ""
    sta_rssi = None
    try:
        sta_up = sta.isconnected()
        if sta_up:
            sta_ip = sta.ifconfig()[0]
            try:
                sta_rssi = sta.status("rssi")
            except Exception:
                sta_rssi = None
    except Exception:
        pass
    ap_up = False
    ap_ip = "192.168.4.1"
    try:
        ap_up = ap.active()
        if ap_up:
            ap_ip = ap.ifconfig()[0] or "192.168.4.1"
    except Exception:
        pass
    mode = "STA" if sta_up else (wifi_mode if wifi_mode in ("AP", "CONNECTING") else ("AP" if ap_up else "CONNECTING"))
    ip = sta_ip if sta_up else ap_ip
    out = {
        "mode": mode,
        "ip": ip,
        "host": HOSTNAME + ".local",
        "ssid": wifi_cfg.get("ssid", ""),
        "ap_ssid": AP_SSID
    }
    if sta_rssi is not None:
        out["rssi"] = sta_rssi
    return out

def boot_wifi():
    global wifi_cfg, wifi_mode, wifi_connect_start_ms, wifi_last_retry_ms
    wifi_cfg = load_wifi_config()
    try:
        network.hostname(HOSTNAME)
    except Exception:
        pass
    if wifi_cfg.get("ssid"):
        stop_ap()
        sta.active(True)
        _configure_sta_radio()
        try:
            sta.connect(wifi_cfg["ssid"], wifi_cfg.get("password", ""))
        except Exception:
            pass
        wifi_mode = "CONNECTING"
        wifi_connect_start_ms = time.ticks_ms()
        wifi_last_retry_ms = wifi_connect_start_ms
    else:
        wifi_mode = "AP"
        start_ap()

def _reconnect_sta_clean():
    if not wifi_cfg.get("ssid"):
        return
    try:
        network.hostname(HOSTNAME)
    except Exception:
        pass
    try:
        sta.active(True)
        _configure_sta_radio()
    except Exception:
        pass
    try:
        sta.disconnect()
    except Exception:
        pass
    time.sleep_ms(80)
    try:
        sta.connect(wifi_cfg["ssid"], wifi_cfg.get("password", ""))
    except Exception:
        pass

def service_wifi():
    global wifi_mode, wifi_connect_start_ms, wifi_last_retry_ms, ap_shutdown_at_ms
    now_ms = time.ticks_ms()
    if ap_shutdown_at_ms is not None and time.ticks_diff(now_ms, ap_shutdown_at_ms) >= 0:
        stop_ap()
        ap_shutdown_at_ms = None

    try:
        connected = sta.isconnected()
    except Exception:
        connected = False

    if wifi_mode == "CONNECTING":
        if connected:
            wifi_mode = "STA"
            try:
                network.hostname(HOSTNAME)
            except Exception:
                pass
            if ap_shutdown_at_ms is None:
                stop_ap()
        elif time.ticks_diff(now_ms, wifi_connect_start_ms) >= 12000:
            wifi_mode = "AP"
            start_ap()
            wifi_last_retry_ms = now_ms
    elif wifi_mode == "STA":
        if not connected and wifi_cfg.get("ssid"):
            wifi_mode = "CONNECTING"
            wifi_connect_start_ms = now_ms
            _reconnect_sta_clean()
    elif wifi_mode == "AP" and wifi_cfg.get("ssid"):
        if connected:
            wifi_mode = "STA"
            try:
                network.hostname(HOSTNAME)
            except Exception:
                pass
            if ap_shutdown_at_ms is None:
                stop_ap()
        elif time.ticks_diff(now_ms, wifi_last_retry_ms) >= 15000:
            wifi_last_retry_ms = now_ms
            _reconnect_sta_clean()

boot_wifi()

# 4. Command Dispatcher (Shared across HTTP Wi-Fi API & USB-C Serial)
def scan_wifi_networks():
    raw = []
    try:
        if not sta.active():
            sta.active(True)
            _configure_sta_radio()
            time.sleep_ms(200)
        if not sta.isconnected():
            try:
                sta.disconnect()
            except Exception:
                pass
            time.sleep_ms(200)
        raw = sta.scan()
    except Exception:
        raw = []
    if not raw:
        try:
            time.sleep_ms(250)
            raw = sta.scan()
        except Exception:
            raw = []
    best_by_ssid = {}
    for entry in raw:
        try:
            raw_ssid = entry[0]
            ssid = raw_ssid.decode("utf-8", "ignore") if isinstance(raw_ssid, (bytes, bytearray)) else str(raw_ssid)
            ssid = ssid.strip()
            if not ssid:
                continue
            rssi = int(entry[3])
            auth = int(entry[4])
            prev = best_by_ssid.get(ssid)
            if prev is None or rssi > prev["rssi"]:
                best_by_ssid[ssid] = {"ssid": ssid, "rssi": rssi, "open": auth == 0}
        except Exception:
            pass
    nets = list(best_by_ssid.values())
    nets.sort(key=lambda x: x["rssi"], reverse=True)
    return nets[:15]

def _get_active_session():
    global active_session
    if active_session is None:
        return None
    if time.ticks_diff(time.ticks_ms(), active_session["seen_ms"]) > SESSION_LEASE_MS:
        active_session = None
        return None
    return active_session

def _session_public(sess=None):
    s = sess if sess is not None else _get_active_session()
    if s is None:
        return None
    idle_ms = time.ticks_diff(time.ticks_ms(), s["seen_ms"])
    if idle_ms < 0:
        idle_ms = 0
    return {"id": s["id"], "label": s["label"], "ip": s["ip"], "idle_s": idle_ms // 1000}

def _claim_session(cid, clabel, peer_ip, force=False):
    global active_session
    if not cid:
        return (True, _session_public())
    cur = _get_active_session()
    if cur is None or cur["id"] == cid or force:
        active_session = {
            "id": cid,
            "label": clabel or "Web Browser",
            "ip": peer_ip or "",
            "seen_ms": time.ticks_ms()
        }
        return (True, _session_public(active_session))
    return (False, _session_public(cur))

def handle_command_obj(msg, peer_ip=""):
    global pending_boot_ops, wifi_mode, wifi_connect_start_ms, wifi_last_retry_ms, ap_shutdown_at_ms, reboot_at_ms, active_session, dsp_v3_loaded
    try:
        if not isinstance(msg, dict):
            return {"ok": False, "err": "INVALID_JSON_OBJECT"}
        cmd = msg.get("cmd")
        cid = str(msg.get("client_id") or "")[:40]
        clabel = str(msg.get("client_label") or "")[:40]

        if cmd == "SESSION_CLAIM":
            ok, holder = _claim_session(cid, clabel, peer_ip, force=bool(msg.get("force")))
            return {"ok": ok, "cmd": "SESSION_CLAIM", "locked": (not ok), "holder": holder}
        elif cmd == "SESSION_PING":
            ok, holder = _claim_session(cid, clabel, peer_ip, force=False)
            return {"ok": ok, "cmd": "SESSION_PING", "locked": (not ok), "holder": holder}
        elif cmd == "SESSION_RELEASE":
            cur = _get_active_session()
            if cur is not None and ((not cid) or cur["id"] == cid or bool(msg.get("force"))):
                active_session = None
            return {"ok": True, "cmd": "SESSION_RELEASE"}

        if cid and cmd in MUTATING_CMDS:
            cur = _get_active_session()
            if cur is not None and cur["id"] != cid:
                return {"ok": False, "cmd": cmd, "err": "SESSION_LOCKED", "locked": True, "holder": _session_public(cur)}
            _claim_session(cid, clabel, peer_ip, force=False)

        if cmd in ("HELLO", "SCAN"):
            owned, holder = _claim_session(cid, clabel, peer_ip, force=False) if cid else (True, _session_public())
            dsp_name, i2c_addr, devs = detect_dsp()
            gpio = [0, 0]
            sig = []
            dsp_program = "NONE"
            if dsp_name == "ADAU1701":
                v3_ok = is_opensigma_v3_loaded(i2c_addr, force_check=True)
                if not v3_ok:
                    v3_ok = load_opensigma_v3_dsp(i2c_addr)
                    if v3_ok:
                        saved_ops = load_boot_preset_ops()
                        if saved_ops:
                            replay_boot_preset_ops(i2c_addr, saved_ops)
                if v3_ok:
                    dsp_program = DSP_PROGRAM_V3
                    gpio = [0x44, 0xFF]
                    sig = ["007FFCB9", "007FFCB9", "00000800"]
                else:
                    dsp_program = "STOCK_WONDOM"
                    try:
                        gpio = read_reg(i2c_addr, 0x0820, 2)
                    except Exception:
                        pass
                    try:
                        for r_addr in (0x000D, 0x025D, 0x0002):
                            w4 = read_reg(i2c_addr, r_addr, 4)
                            sig.append("".join("%02X" % b for b in w4))
                    except Exception:
                        pass
            return {
                "bridge": "ESP32-S3",
                "fw": FW_VERSION,
                "boot_ops": count_boot_preset_ops(),
                "dsp": dsp_name,
                "dsp_program": dsp_program,
                "addr": i2c_addr,
                "devs": devs,
                "gpio": gpio,
                "sig": sig,
                "i2c_stuck": last_i2c_stuck,
                "i2c_pins": [last_i2c_pins[0], last_i2c_pins[1]],
                "standby": bool(last_i2c_stuck and last_i2c_pins == (0, 0)),
                "system": system_cfg,
                "has_state": _has_file(SYSTEM_STATE_FILE),
                "profiles_count": count_profiles(),
                "wifi": get_wifi_status(),
                "session": {"locked": (not owned), "holder": holder}
            }
        elif cmd == "READ_RAM":
            base = int(msg.get("ram", 0))
            count = int(msg.get("count", 8))
            words_hex = []
            for i in range(count):
                raw4 = read_reg(cached_addr, base + i, 4)
                words_hex.append("".join("%02X" % b for b in raw4))
            return {"ok": True, "cmd": "READ_RAM", "ram": base, "words": words_hex}
        elif cmd == "SAFELOAD_523":
            base = int(msg["ram"])
            words = msg["words"]
            i2c_addr = cached_addr
            reloaded = False
            if cached_dsp == "ADAU1701":
                _, reloaded = ensure_opensigma_v3_alive(i2c_addr, min_interval_ms=1500)
            try:
                exec_safeload_523(i2c_addr, base, words)
            except OSError:
                dsp_v3_loaded = False
                raise
            out = {"ok": True, "ram": base, "addr": i2c_addr}
            if reloaded:
                out["dsp_reloaded"] = True
            return out
        elif cmd == "PRESET_BEGIN":
            pending_boot_ops = []
            return {"ok": True, "cmd": "PRESET_BEGIN"}
        elif cmd == "PRESET_ADD":
            op = msg.get("op")
            if not isinstance(op, dict) or "ram" not in op or not isinstance(op.get("words"), list):
                return {"ok": False, "err": "INVALID_PRESET_OP"}
            pending_boot_ops.append({"ram": int(op["ram"]), "words": op["words"]})
            return {"ok": True, "cmd": "PRESET_ADD", "count": len(pending_boot_ops)}
        elif cmd == "PRESET_COMMIT":
            _save_boot_preset_ops(pending_boot_ops)
            saved_count = len(pending_boot_ops)
            return {"ok": True, "cmd": "PRESET_COMMIT", "count": saved_count}
        elif cmd == "PRESET_CLEAR":
            pending_boot_ops = []
            try:
                os.remove(BOOT_PRESET_FILE)
            except Exception:
                pass
            return {"ok": True, "cmd": "PRESET_CLEAR", "count": 0}
        elif cmd == "LOAD_DSP_V3":
            if cached_dsp == "NONE":
                detect_dsp()
            ok = load_opensigma_v3_dsp(cached_addr) if cached_dsp == "ADAU1701" else False
            dsp_prog = DSP_PROGRAM_V3 if (cached_dsp == "ADAU1701" and is_opensigma_v3_loaded(cached_addr)) else "STOCK_WONDOM"
            return {"ok": ok, "cmd": "LOAD_DSP_V3", "dsp_program": dsp_prog, "addr": cached_addr}
        elif cmd == "SYNC_AND_SAVE":
            ops = msg.get("ops")
            if not isinstance(ops, list):
                return {"ok": False, "err": "INVALID_OPS"}
            clean_ops = []
            for op in ops:
                if isinstance(op, dict) and "ram" in op and isinstance(op.get("words"), list) and len(op["words"]) > 0:
                    clean_ops.append({"ram": int(op["ram"]), "words": op["words"]})
            if cached_dsp == "NONE":
                detect_dsp()
            i2c_addr = cached_addr
            if cached_dsp == "ADAU1701" and not is_opensigma_v3_loaded(i2c_addr, force_check=True):
                load_opensigma_v3_dsp(i2c_addr)
            for op in clean_ops:
                exec_safeload_523(i2c_addr, op["ram"], op["words"])
                time.sleep_ms(8)
            gc.collect()
            _save_boot_preset_ops(clean_ops)
            state_saved = False
            if isinstance(msg.get("state"), dict):
                gc.collect()
                save_system_state(msg["state"])
                state_saved = True
            return {"ok": True, "cmd": "SYNC_AND_SAVE", "count": len(clean_ops), "addr": i2c_addr, "state_saved": state_saved, "dsp_program": DSP_PROGRAM_V3 if (cached_dsp == "ADAU1701" and is_opensigma_v3_loaded(i2c_addr)) else "STOCK_WONDOM"}
        elif cmd == "SYSTEM_CONFIG_GET":
            return {"ok": True, "cmd": "SYSTEM_CONFIG_GET", "system": system_cfg}
        elif cmd == "SYSTEM_CONFIG_SAVE":
            old_host = system_cfg.get("hostname", DEFAULT_HOSTNAME)
            merged = dict(system_cfg)
            for k in ("name", "hostname", "board", "topology", "board_locked", "topology_locked"):
                if k in msg:
                    merged[k] = msg[k]
            saved = save_system_config(merged)
            hostname_changed = (saved["hostname"] != old_host)
            if hostname_changed:
                try:
                    network.hostname(HOSTNAME)
                except Exception:
                    pass
            if msg.get("reboot"):
                reboot_at_ms = time.ticks_add(time.ticks_ms(), 1200)
            return {
                "ok": True,
                "cmd": "SYSTEM_CONFIG_SAVE",
                "system": saved,
                "hostname_changed": hostname_changed,
                "host": saved["hostname"] + ".local",
                "rebooting": reboot_at_ms is not None
            }
        elif cmd == "STATE_GET":
            st = load_system_state()
            return {"ok": True, "cmd": "STATE_GET", "has_state": st is not None, "state": st, "system": system_cfg}
        elif cmd == "STATE_SAVE":
            st = msg.get("state")
            if not isinstance(st, dict):
                return {"ok": False, "cmd": "STATE_SAVE", "err": "INVALID_STATE"}
            save_system_state(st)
            return {"ok": True, "cmd": "STATE_SAVE"}
        elif cmd == "PROFILE_LIST":
            return {"ok": True, "cmd": "PROFILE_LIST", "profiles": list_profiles()}
        elif cmd == "PROFILE_SAVE":
            pname = str(msg.get("name") or "").strip()
            pstate = msg.get("state")
            if not pname or not isinstance(pstate, dict):
                return {"ok": False, "cmd": "PROFILE_SAVE", "err": "INVALID_PROFILE"}
            pboard = msg.get("board") or pstate.get("board") or system_cfg.get("board", "AUTO")
            ptopo = msg.get("topology") or pstate.get("topology") or system_cfg.get("topology", "2.1")
            meta = save_profile(pname, pstate, pboard, ptopo)
            return {"ok": True, "cmd": "PROFILE_SAVE", "profile": meta, "profiles": list_profiles()}
        elif cmd == "PROFILE_LOAD":
            prof = load_profile(msg.get("id"))
            if not prof:
                return {"ok": False, "cmd": "PROFILE_LOAD", "err": "PROFILE_NOT_FOUND"}
            return {"ok": True, "cmd": "PROFILE_LOAD", "profile": prof}
        elif cmd == "PROFILE_DELETE":
            pid = sanitize_slug(msg.get("id"), "", 28)
            deleted = delete_profile(pid)
            return {"ok": True, "cmd": "PROFILE_DELETE", "id": pid, "deleted": deleted, "profiles": list_profiles()}
        elif cmd == "REBOOT":
            reboot_at_ms = time.ticks_add(time.ticks_ms(), 800)
            return {"ok": True, "cmd": "REBOOT", "rebooting": True}
        elif cmd == "FACTORY_RESET":
            cleared = []
            for path in (WIFI_CONFIG_FILE, SYSTEM_CONFIG_FILE, SYSTEM_STATE_FILE, BOOT_PRESET_FILE):
                try:
                    os.remove(path)
                    cleared.append(path)
                except Exception:
                    pass
            try:
                for entry in os.listdir(PROFILES_DIR):
                    p = PROFILES_DIR + "/" + entry
                    try:
                        os.remove(p)
                        cleared.append(p)
                    except Exception:
                        pass
            except Exception:
                pass
            reboot_at_ms = time.ticks_add(time.ticks_ms(), 800)
            return {"ok": True, "cmd": "FACTORY_RESET", "rebooting": True, "cleared": cleared}
        elif cmd == "WIFI_STATUS":
            return {"ok": True, "cmd": "WIFI_STATUS", "wifi": get_wifi_status()}
        elif cmd == "WIFI_SCAN":
            return {"ok": True, "cmd": "WIFI_SCAN", "networks": scan_wifi_networks()}
        elif cmd == "WIFI_SAVE":
            ssid = str(msg.get("ssid") or "").strip()
            pwd = str(msg.get("password") or "")
            if not ssid:
                return {"ok": False, "cmd": "WIFI_SAVE", "err": "EMPTY_SSID"}
            try:
                network.hostname(HOSTNAME)
            except Exception:
                pass
            sta.active(True)
            _configure_sta_radio()
            try:
                sta.disconnect()
            except Exception:
                pass
            time.sleep_ms(100)
            sta.connect(ssid, pwd)
            deadline = time.ticks_add(time.ticks_ms(), 12000)
            while not sta.isconnected() and time.ticks_diff(deadline, time.ticks_ms()) > 0:
                time.sleep_ms(200)
            if not sta.isconnected():
                try:
                    sta.disconnect()
                except Exception:
                    pass
                return {"ok": False, "cmd": "WIFI_SAVE", "err": "WIFI_CONNECT_TIMEOUT", "wifi": get_wifi_status()}
            save_wifi_config(ssid, pwd)
            sta_ip = sta.ifconfig()[0]
            wifi_mode = "STA"
            wifi_last_retry_ms = time.ticks_ms()
            if ap.active():
                ap_shutdown_at_ms = time.ticks_add(time.ticks_ms(), 4000)
            return {
                "ok": True,
                "cmd": "WIFI_SAVE",
                "ssid": ssid,
                "ip": sta_ip,
                "host": HOSTNAME + ".local",
                "wifi": get_wifi_status()
            }
        elif cmd == "WIFI_FORGET":
            clear_wifi_config()
            ap_shutdown_at_ms = None
            try:
                sta.disconnect()
            except Exception:
                pass
            try:
                sta.active(False)
            except Exception:
                pass
            start_ap()
            wifi_mode = "AP"
            return {"ok": True, "cmd": "WIFI_FORGET", "wifi": get_wifi_status()}
        elif cmd == "PING":
            return {"ok": True, "cmd": "PING"}
        elif cmd == "WRITE":
            reg = int(msg["reg"])
            data = msg["data"]
            i2c_addr = cached_addr
            if cached_dsp == "ADAU1701" and reg < 0x0400 and len(data) == 4:
                exec_safeload_523(i2c_addr, reg, [data])
            else:
                write_reg(i2c_addr, reg, data)
            return {"ok": True, "reg": reg, "addr": i2c_addr}
        return {"ok": False, "err": "UNKNOWN_CMD"}
    except Exception as e:
        return {"ok": False, "err": str(e)}

def handle_command(raw_line, reply_fn):
    line = raw_line.strip()
    if not line:
        return
    try:
        msg = json.loads(line)
        reply_fn(json.dumps(handle_command_obj(msg)))
    except Exception as e:
        reply_fn(json.dumps({"ok": False, "err": str(e)}))

# 5. Embedded Non-Blocking HTTP Server (Port 80 -> /index.html.gz, /wifi, /api)
CORS_HDR = (
    "Access-Control-Allow-Origin: *\r\n"
    "Access-Control-Allow-Methods: GET, POST, OPTIONS\r\n"
    "Access-Control-Allow-Headers: Content-Type\r\n"
    "Access-Control-Allow-Private-Network: true\r\n"
)
NO_CACHE_HDR = (
    "Cache-Control: no-store, no-cache, must-revalidate, max-age=0\r\n"
    "Pragma: no-cache\r\n"
    "Expires: 0\r\n"
)
KILL_SW_JS = (
    b"self.addEventListener('install',()=>self.skipWaiting());"
    b"self.addEventListener('activate',e=>e.waitUntil("
    b"caches.keys().then(k=>Promise.all(k.map(c=>caches.delete(c))))"
    b".then(()=>self.registration.unregister())));"
)

ICON_SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64">'
    '<rect width="64" height="64" rx="14" fill="#0ea5e9"/>'
    '<text x="32" y="40" text-anchor="middle" font-family="sans-serif" font-weight="700" font-size="22" fill="#082f49">DSP</text>'
    '</svg>'
).encode()

MANIFEST_JSON = json.dumps({
    "name": "OpenSigma Studio",
    "short_name": "OpenSigma",
    "start_url": "/",
    "display": "standalone",
    "background_color": "#090d16",
    "theme_color": "#0ea5e9",
    "icons": [{"src": "/icon.svg", "sizes": "any", "type": "image/svg+xml"}]
}).encode()

WIFI_SETUP_HTML = (
    "<!DOCTYPE html><html><head><meta charset='utf-8'>"
    "<meta name='viewport' content='width=device-width,initial-scale=1'>"
    "<title>OpenSigma-DSP Wi-Fi Setup</title>"
    "<style>body{font-family:sans-serif;background:#090d16;color:#f8fafc;margin:0;padding:20px;display:flex;justify-content:center}"
    ".card{max-width:420px;width:100%;background:#111827;border:1px solid #1e293b;border-radius:14px;padding:22px}"
    "h2{margin:0 0 8px;font-size:1.25rem}p{color:#94a3b8;font-size:.9rem;line-height:1.45}"
    "select,input,button{width:100%;box-sizing:border-box;padding:10px;border-radius:8px;border:1px solid #1e293b;background:#090d16;color:#f8fafc;margin-top:8px;font-size:.95rem}"
    "button{background:#0ea5e9;color:#082f49;font-weight:700;border:none;cursor:pointer;margin-top:12px}"
    "#msg{margin-top:12px;font-size:.9rem;color:#38bdf8;word-break:break-word}</style></head><body><div class='card'>"
    "<h2>OpenSigma-DSP Wi-Fi Setup</h2>"
    "<p>1-Time Setup: connect this ESP32-S3 (v3.0.3) to your home Wi-Fi so OpenSigma Studio runs cleanly at <b>http://" + HOSTNAME + ".local</b>.</p>"
    "<button onclick='scan()'>Scan Wi-Fi Networks</button>"
    "<select id='sel' onchange='if(this.value)ssid.value=this.value'><option value=''>-- Select scanned network --</option></select>"
    "<input id='ssid' placeholder='Wi-Fi Network Name (SSID)'>"
    "<input id='pwd' type='password' placeholder='Wi-Fi Password'>"
    "<button onclick='save()'>Save & Join Wi-Fi</button><div id='msg'></div></div><script>"
    "async function scan(){msg.textContent='Scanning...';const r=await fetch('/api/wifi/scan');const j=await r.json();"
    "sel.innerHTML='<option value=\"\">-- Select Wi-Fi --</option>'+(j.networks||[]).map(n=>'<option value=\"'+n.ssid+'\">'+n.ssid+' ('+n.rssi+' dBm)</option>').join('');msg.textContent='Select network or enter SSID.';}"
    "async function save(){msg.textContent='Connecting (up to 12s)...';const r=await fetch('/api',{method:'POST',headers:{'Content-Type':'application/json'},"
    "body:JSON.stringify({cmd:'WIFI_SAVE',ssid:ssid.value.trim(),password:pwd.value})});const j=await r.json();"
    "if(j.ok){msg.innerHTML='Connected! Rejoin your home Wi-Fi and open <a style=\"color:#38bdf8\" href=\"http://'+j.ip+'\">http://'+j.ip+'</a> or <b>http://'+j.host+'</b>.';}else{msg.textContent='Failed: '+(j.err||'Error');}}"
    "scan();</script></body></html>"
).encode()

def _send_http_bytes(conn, status, content_type, body_bytes, extra_hdrs=""):
    hdr = (
        f"HTTP/1.1 {status}\r\n"
        f"Content-Type: {content_type}\r\n"
        f"Content-Length: {len(body_bytes)}\r\n"
        f"{extra_hdrs}"
        "Connection: close\r\n\r\n"
    ).encode()
    conn.sendall(hdr)
    if body_bytes:
        conn.sendall(body_bytes)

def _handle_ota_stream(conn, query, content_len, body_bytes):
    global reboot_at_ms
    q_params = {}
    for kv in query.split("&"):
        if "=" in kv:
            qk, qv = kv.split("=", 1)
            q_params[qk] = qv
    target = q_params.get("file", "")
    reboot_q = q_params.get("reboot", "")
    if target not in OTA_ALLOWED:
        _send_http_bytes(conn, "400 Bad Request", "application/json", json.dumps({"ok": False, "err": "OTA_INVALID_FILE"}).encode(), CORS_HDR + "Cache-Control: no-store\r\n")
        return
    min_sz, max_sz = OTA_ALLOWED[target]
    if content_len < min_sz or content_len > max_sz:
        _send_http_bytes(conn, "400 Bad Request", "application/json", json.dumps({"ok": False, "err": "OTA_INVALID_SIZE", "got": content_len}).encode(), CORS_HDR + "Cache-Control: no-store\r\n")
        return
    conn.settimeout(10.0)
    tmp_path = "/" + target + ".tmp"
    written = 0
    try:
        with open(tmp_path, "wb") as tf:
            init_chunk = body_bytes[:content_len]
            if init_chunk:
                tf.write(init_chunk)
                written += len(init_chunk)
            del init_chunk
            body_bytes = b""
            while written < content_len:
                rem = content_len - written
                blk = conn.recv(2048 if rem > 2048 else rem)
                if not blk:
                    break
                tf.write(blk)
                written += len(blk)
    except Exception as e:
        try:
            os.remove(tmp_path)
        except Exception:
            pass
        gc.collect()
        _send_http_bytes(conn, "400 Bad Request", "application/json", json.dumps({"ok": False, "err": "OTA_WRITE_ERR: " + str(e)}).encode(), CORS_HDR + "Cache-Control: no-store\r\n")
        return
    gc.collect()

    valid = (written == content_len)
    if valid:
        try:
            if target == "index.html.gz":
                with open(tmp_path, "rb") as vf:
                    valid = (vf.read(2) == b"\x1f\x8b")
            elif target == "main.py":
                has_fw = False
                has_http = False
                has_poll = False
                tail = b""
                with open(tmp_path, "rb") as vf:
                    while True:
                        blk = vf.read(2048)
                        if not blk:
                            break
                        win = tail + blk
                        if not has_fw and b"FW_VERSION" in win:
                            has_fw = True
                        if not has_http and b"serve_http_client" in win:
                            has_http = True
                        if not has_poll and b"poll_once" in win:
                            has_poll = True
                        tail = win[-64:]
                valid = has_fw and has_http and has_poll
        except Exception:
            valid = False

    if not valid:
        try:
            os.remove(tmp_path)
        except Exception:
            pass
        gc.collect()
        _send_http_bytes(conn, "400 Bad Request", "application/json", json.dumps({"ok": False, "err": "OTA_VALIDATION_FAILED", "written": written, "expected": content_len}).encode(), CORS_HDR + "Cache-Control: no-store\r\n")
        return

    dst_path = "/" + target
    try:
        os.rename(tmp_path, dst_path)
    except Exception:
        try:
            os.remove(dst_path)
        except Exception:
            pass
        os.rename(tmp_path, dst_path)
    gc.collect()
    do_reboot = (target == "main.py" or reboot_q == "1")
    if do_reboot:
        reboot_at_ms = time.ticks_add(time.ticks_ms(), 1200)
    _send_http_bytes(conn, "200 OK", "application/json", json.dumps({
        "ok": True,
        "cmd": "OTA",
        "file": target,
        "bytes": written,
        "rebooting": do_reboot
    }).encode(), CORS_HDR + "Cache-Control: no-store\r\n")

def serve_http_client(conn, peer_ip=""):
    try:
        conn.settimeout(1.0)
        raw = b""
        while b"\r\n\r\n" not in raw and len(raw) < 4096:
            chunk = conn.recv(1024)
            if not chunk:
                break
            raw += chunk
        if not raw or b"\r\n\r\n" not in raw:
            return
        conn.settimeout(5.0)
        head_bytes, body_bytes = raw.split(b"\r\n\r\n", 1)
        lines = head_bytes.decode("utf-8", "ignore").split("\r\n")
        if not lines:
            return
        req_parts = lines[0].split(" ")
        if len(req_parts) < 2:
            return
        method = req_parts[0].upper()
        raw_path = req_parts[1]
        if "?" in raw_path:
            path, query = raw_path.split("?", 1)
        else:
            path, query = raw_path, ""

        content_len = 0
        for hline in lines[1:]:
            if ":" in hline:
                hk, hv = hline.split(":", 1)
                if hk.strip().lower() == "content-length":
                    try:
                        content_len = max(0, int(hv.strip()))
                    except Exception:
                        content_len = 0

        if method == "OPTIONS":
            conn.sendall((
                "HTTP/1.1 204 No Content\r\n"
                f"{CORS_HDR}"
                "Content-Length: 0\r\nConnection: close\r\n\r\n"
            ).encode())
            return

        if method == "POST" and path == "/api/ota":
            _handle_ota_stream(conn, query, content_len, body_bytes)
            return

        content_len = min(65536, content_len)
        if content_len > 4096:
            gc.collect()
        if content_len > len(body_bytes):
            chunks = [body_bytes]
            received = len(body_bytes)
            while received < content_len:
                chunk = conn.recv(2048)
                if not chunk:
                    break
                chunks.append(chunk)
                received += len(chunk)
            body_bytes = b"".join(chunks)
            chunks = None
        if content_len > 0:
            body_bytes = body_bytes[:content_len]

        if method == "GET" and path in ("/", "/index.html"):
            if _has_file(APP_HTML_GZ):
                fsize = os.stat(APP_HTML_GZ)[6]
                hdr = (
                    "HTTP/1.1 200 OK\r\n"
                    "Content-Type: text/html; charset=utf-8\r\n"
                    "Content-Encoding: gzip\r\n"
                    f"Content-Length: {fsize}\r\n"
                    f"{NO_CACHE_HDR}"
                    "Connection: close\r\n\r\n"
                ).encode()
                conn.sendall(hdr)
                with open(APP_HTML_GZ, "rb") as gf:
                    while True:
                        blk = gf.read(4096)
                        if not blk:
                            break
                        conn.sendall(blk)
                gc.collect()
            else:
                _send_http_bytes(conn, "200 OK", "text/html; charset=utf-8", WIFI_SETUP_HTML, NO_CACHE_HDR)
            return

        if method == "GET" and path == "/sw.js":
            _send_http_bytes(conn, "200 OK", "application/javascript", KILL_SW_JS, NO_CACHE_HDR)
            return
        if method == "GET" and path == "/wifi":
            _send_http_bytes(conn, "200 OK", "text/html; charset=utf-8", WIFI_SETUP_HTML, NO_CACHE_HDR)
            return
        if method == "GET" and path == "/manifest.json":
            _send_http_bytes(conn, "200 OK", "application/json", MANIFEST_JSON, "Cache-Control: no-cache\r\n")
            return
        if method == "GET" and path in ("/icon.svg", "/favicon.ico"):
            _send_http_bytes(conn, "200 OK", "image/svg+xml", ICON_SVG, "Cache-Control: max-age=86400\r\n")
            return
        if method == "GET" and path == "/api/hello":
            res_bytes = json.dumps(handle_command_obj({"cmd": "HELLO"})).encode()
            _send_http_bytes(conn, "200 OK", "application/json", res_bytes, CORS_HDR + "Cache-Control: no-store\r\n")
            return
        if method == "GET" and path == "/api/state":
            res_bytes = json.dumps(handle_command_obj({"cmd": "STATE_GET"})).encode()
            _send_http_bytes(conn, "200 OK", "application/json", res_bytes, CORS_HDR + "Cache-Control: no-store\r\n")
            return
        if method == "GET" and path == "/api/profiles":
            res_bytes = json.dumps(handle_command_obj({"cmd": "PROFILE_LIST"})).encode()
            _send_http_bytes(conn, "200 OK", "application/json", res_bytes, CORS_HDR + "Cache-Control: no-store\r\n")
            return
        if method == "GET" and path == "/api/wifi/status":
            res_bytes = json.dumps(handle_command_obj({"cmd": "WIFI_STATUS"})).encode()
            _send_http_bytes(conn, "200 OK", "application/json", res_bytes, CORS_HDR + "Cache-Control: no-store\r\n")
            return
        if method == "GET" and path == "/api/wifi/scan":
            res_bytes = json.dumps(handle_command_obj({"cmd": "WIFI_SCAN"})).encode()
            _send_http_bytes(conn, "200 OK", "application/json", res_bytes, CORS_HDR + "Cache-Control: no-store\r\n")
            return
        if method == "POST" and path == "/api":
            try:
                msg = json.loads(body_bytes.decode("utf-8"))
                body_bytes = None
                gc.collect()
                out_obj = handle_command_obj(msg, peer_ip)
            except Exception as e:
                body_bytes = None
                gc.collect()
                out_obj = {"ok": False, "err": str(e)}
            out_bytes = json.dumps(out_obj).encode()
            gc.collect()
            _send_http_bytes(conn, "200 OK", "application/json", out_bytes, CORS_HDR + "Cache-Control: no-store\r\n")
            return

        _send_http_bytes(conn, "404 Not Found", "text/plain", b"Not Found")
    except Exception:
        pass
    finally:
        try:
            conn.close()
        except Exception:
            pass

server_sock = None
try:
    server_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server_sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    server_sock.bind(("0.0.0.0", 80))
    server_sock.listen(4)
    server_sock.setblocking(False)
except Exception:
    server_sock = None

# 6. Auto-Boot OpenSigma v3.0 DSP Load + Flash Replay + Poll Loop (HTTP + USB Serial)
boot_ops = load_boot_preset_ops()
boot_replay_done = False
boot_detect_ms = None
boot_detect_addr = cached_addr
boot_detect_dsp = "NONE"
boot_last_scan_ms = None
standby_asleep = False
standby_last_check_ms = 0
standby_wake_ms = None

spoll = uselect.poll()
usb_poll = uselect.poll()
spoll.register(sys.stdin, uselect.POLLIN)
usb_poll.register(sys.stdin, uselect.POLLIN)
if server_sock is not None:
    try:
        spoll.register(server_sock, uselect.POLLIN)
    except Exception:
        pass
usb_buf = ""

def poll_once():
    global boot_replay_done, boot_detect_ms, boot_detect_addr, boot_detect_dsp, boot_last_scan_ms, usb_buf, reboot_at_ms
    global standby_asleep, standby_last_check_ms, standby_wake_ms, dsp_v3_loaded
    service_wifi()

    if reboot_at_ms is not None and time.ticks_diff(time.ticks_ms(), reboot_at_ms) >= 0:
        reboot_at_ms = None
        machine.reset()

    if server_sock is not None:
        while True:
            try:
                client_conn, client_addr = server_sock.accept()
            except Exception:
                break
            peer_ip = client_addr[0] if (client_addr and len(client_addr) > 0) else ""
            serve_http_client(client_conn, peer_ip)

    if not boot_replay_done:
        now_ms = time.ticks_ms()
        if time.ticks_diff(now_ms, boot_start_ms) >= I2C_BOOT_GUARD_MS:
            if boot_detect_ms is not None:
                if time.ticks_diff(now_ms, boot_detect_ms) >= 350:
                    if boot_detect_dsp == "ADAU1701" and not is_opensigma_v3_loaded(boot_detect_addr):
                        load_opensigma_v3_dsp(boot_detect_addr)
                    if boot_ops:
                        replay_boot_preset_ops(boot_detect_addr, boot_ops)
                    boot_replay_done = True
            elif time.ticks_diff(now_ms, boot_start_ms) >= 12000:
                boot_replay_done = True
            elif boot_last_scan_ms is None or time.ticks_diff(now_ms, boot_last_scan_ms) >= 300:
                boot_last_scan_ms = now_ms
                dsp_name, i2c_addr, _ = detect_dsp()
                if dsp_name != "NONE":
                    boot_detect_ms = now_ms
                    boot_detect_addr = i2c_addr
                    boot_detect_dsp = dsp_name
    elif i2c is None:
        now_ms = time.ticks_ms()
        if last_i2c_stuck and last_i2c_pins == (0, 0):
            standby_asleep = True
            dsp_v3_loaded = False
        if standby_asleep and time.ticks_diff(now_ms, standby_last_check_ms) >= 1500:
            standby_last_check_ms = now_ms
            sda_v, scl_v = _read_i2c_pins()
            if sda_v == 1 and scl_v == 1:
                if standby_wake_ms is None:
                    standby_wake_ms = now_ms
                elif time.ticks_diff(now_ms, standby_wake_ms) >= I2C_BOOT_GUARD_MS:
                    dsp_name, i2c_addr, _ = detect_dsp()
                    if dsp_name != "NONE":
                        if dsp_name == "ADAU1701" and not is_opensigma_v3_loaded(i2c_addr):
                            load_opensigma_v3_dsp(i2c_addr)
                        ops = load_boot_preset_ops()
                        if ops:
                            replay_boot_preset_ops(i2c_addr, ops)
                        standby_asleep = False
                        standby_wake_ms = None
            else:
                standby_wake_ms = None
    elif not standby_asleep and cached_dsp == "ADAU1701":
        now_ms = time.ticks_ms()
        if time.ticks_diff(now_ms, standby_last_check_ms) >= 2500:
            standby_last_check_ms = now_ms
            try:
                ensure_opensigma_v3_alive(cached_addr, min_interval_ms=2400)
            except Exception:
                pass

    spoll.poll(10)
    while usb_poll.poll(0):
        ch = sys.stdin.read(1)
        if ch:
            if ch == "\n":
                handle_command(usb_buf, print)
                usb_buf = ""
            else:
                usb_buf += ch
        else:
            break

while True:
    poll_once()
