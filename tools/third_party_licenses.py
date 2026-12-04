#!/usr/bin/env python3
"""Rebuild THIRD_PARTY_LICENSES.txt from the sibling source checkouts and ESP-IDF.

    python3 tools/third_party_licenses.py --idf ~/Developer/tools/esp-idf-v6.0.1

Run it after adding or updating a firmware library. It stops if a library has no license file.
"""
import argparse
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ap = argparse.ArgumentParser()
ap.add_argument("--idf", type=Path, required=True)
ap.add_argument("--source-root", type=Path, default=ROOT.parent)
args = ap.parse_args()
idf = args.idf.expanduser() / "components"
scale = args.source_root / "KegScaleESP"
eink = args.source_root / "KegScaleESPDisplay"
touch = eink / "touchscreen"
ALL = "Scale, e-paper display, touchscreen"

entries = []  # (name, devices, text)


def add(name, devices, *paths):
    entries.append((name, devices, "\n\n".join(p.read_text(errors="replace").strip() for p in paths)))


def comment(path):
    """The license comment at the top of a source file."""
    block = re.search(r"/\*(.*?)\*/", path.read_text(errors="replace"), re.S)[1]
    return re.sub(r"(?m)^ ?\*+ ?", "", block).strip()


add("ESP-IDF, including Espressif's Wi-Fi, Bluetooth and radio libraries", ALL, idf.parent / "LICENSE")
add("Wi-Fi library", ALL, idf / "esp_wifi/lib/LICENSE")
add("FreeRTOS", ALL, idf / "freertos/FreeRTOS-Kernel/LICENSE.md")
add("lwIP", ALL, idf / "lwip/lwip/COPYING")
add("wpa_supplicant", ALL, idf / "wpa_supplicant/COPYING")
add("Mbed TLS and TF-PSA-Crypto (used under Apache-2.0)", ALL, idf.parent / "LICENSE")
add("Apache Mynewt NimBLE", ALL, idf / "bt/host/nimble/nimble/LICENSE")
add("TinyCrypt", ALL, idf / "bt/common/tinycrypt/LICENSE")
add("HTTP parser", ALL, idf / "http_parser/LICENSE.txt")
# Picolibc's GPL and AGPL entries cover its tests and a build script, which aren't in the firmware.
picolibc = re.split(r"\n\n+(?=Files:|License:)", (idf / "esp_libc/COPYING.picolibc").read_text(errors="replace"))
entries.append(("Picolibc and Newlib", ALL, "\n\n".join(
    s for s in picolibc if not re.search(r"(?m)^License: A?GPL", s)).strip()))
add("SPIFFS", "Touchscreen", idf / "spiffs/spiffs/LICENSE")
bsd3 = (ROOT / "tools/licenses/BSD-3-Clause.txt").read_text().strip()
entries.append(("TLSF memory allocator", ALL, "Copyright (c) 2006-2016 Matthew Conte\n\n" + bsd3))
entries.append(("FreeBSD net80211", ALL, "Copyright (c) 2004-2008 Sam Leffler, Errno Consulting\n\n" + bsd3))
entries.append((
    "GCC runtime libraries (libgcc, libstdc++)", ALL,
    "Copyright (C) Free Software Foundation, Inc.\n"
    "GPL-3.0 with the GCC Runtime Library Exception 3.1, which allows them to be\n"
    "combined with programs under any license.\nhttps://www.gnu.org/licenses/gcc-exception-3.1.html"))

for devices, project in (("Scale", scale), ("E-paper display", eink), ("Touchscreen", touch)):
    for comp in sorted((project / "managed_components").iterdir()):
        if not comp.is_dir() or comp.name == "espressif__cmake_utilities":  # build scripts only
            continue
        files = [f for f in sorted(comp.iterdir()) if re.match(r"(?i)licen[cs]e|copying", f.name)]
        if not files:
            raise SystemExit(f"No license file in {comp}")
        name = comp.name.replace("__", "/")
        add(name, devices, files[0])
        if name == "espressif/cjson":
            add("cJSON", devices, comp / "cJSON/LICENSE")

lvgl = touch / "managed_components/lvgl__lvgl"
add("QR Code generator (Project Nayuki)", "Touchscreen", lvgl / "src/libs/qrcode/LICENSE.txt")
entries.append(("QR Code generator (Project Nayuki)", "E-paper display",
                comment(eink / "managed_components/espressif__qrcode/qrcodegen.c")))
add("printf (LVGL)", "Touchscreen", lvgl / "src/stdlib/builtin/LICENSE_SPRINTF.txt")
add("Montserrat font", "Touchscreen", ROOT / "tools/licenses/Montserrat.txt")
add("Font Awesome icons", "Touchscreen", lvgl / "scripts/built_in_font/font_license/FontAwesome5/LICENSE.txt")
add("Keg Display Sans font (from TeX Gyre Heros)", "E-paper display, scale web page",
    eink / "components/epaper/FONTS_LICENSE.txt")

# Print each license text once, under every library that uses it.
texts = {}
for name, devices, text in entries:
    names = texts.setdefault(text, {})
    names.setdefault(name, []).append(devices)
rule = "=" * 78
out = ["KegScale firmware: third-party licenses", "",
       "KegScale firmware includes the libraries below. Their licenses apply to those",
       "libraries only, not to the rest of the firmware."]
for text, names in texts.items():
    out += ["", rule]
    out += [f"{n}  [{', '.join(dict.fromkeys(d))}]" for n, d in names.items()]
    out += [rule, "", "\n".join(l.rstrip() for l in text.splitlines())]
(ROOT / "THIRD_PARTY_LICENSES.txt").write_text("\n".join(out) + "\n")
print(f"{sum(map(len, texts.values()))} libraries, {len(texts)} license texts")
