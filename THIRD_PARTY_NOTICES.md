# Third-Party Notices & Attributions

OpenSigma Studio itself is released under the **MIT License** (see [LICENSE](LICENSE)). The repository and release images redistribute or depend on the following open-source components and standards:

---

## Bundled / Redistributed Components

### MicroPython
* **Used in:** `micropython_s3_4m.bin` and bundled inside `opensigma-esp32s3-v*-factory.bin`
* **Source:** https://micropython.org / https://github.com/micropython/micropython
* **License:** MIT License
* **Copyright:** Copyright (c) 2013-2025 Damien P. George and MicroPython contributors

> Permission is hereby granted, free of charge, to any person obtaining a copy of this software and associated documentation files (the "Software"), to deal in the Software without restriction, including without limitation the rights to use, copy, modify, merge, publish, distribute, sublicense, and/or sell copies of the Software, and to permit persons to whom the Software is furnished to do so, subject to the following conditions:
>
> The above copyright notice and this permission notice shall be included in all copies or substantial portions of the Software.
>
> THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE SOFTWARE.

### Espressif `esptool-js` (with bundled `pako`)
* **Used in:** `esptool-js.bundle.js` (loaded by `flash.html` for browser-based Web Serial flashing)
* **Source:** https://github.com/espressif/esptool-js
* **License:** Apache License 2.0 (Copyright Espressif Systems (Shanghai) CO LTD)
* **Full license text:** https://www.apache.org/licenses/LICENSE-2.0
* **Bundled dependency:** `pako` 2.1.0 (https://github.com/nodeca/pako), licensed under MIT and Zlib (license header preserved inside `esptool-js.bundle.js`).

---

## External Tools (Installed Separately via `pip`)
The following tools are **not** bundled in this repository and are installed separately when running the Python installer or release builder:
* **`esptool`** (GPLv2+) — https://github.com/espressif/esptool
* **`pyserial`** (BSD-3-Clause) — https://github.com/pyserial/pyserial
* **`littlefs-python`** (Apache-2.0, developer builds only) — https://github.com/jrast/littlefs-python

---

## Audio Algorithms & Format Compatibility
* **Robert Bristow-Johnson (RBJ)** — *Audio EQ Cookbook* biquad filter equations (`Peaking`, `Low Shelf`, `High Shelf`, `HPF`, `LPF`).
* **Linkwitz-Riley & Butterworth** — standard cascaded 2nd-order crossover filter topologies (`LR24` / `LR48`, `BW24` / `BW48`).
* **Room EQ Wizard (REW)** by John Mulcahy (https://www.roomeqwizard.com) — compatibility with REW's text filter export formats.

---

## Trademarks & Non-Affiliation Disclaimer
OpenSigma Studio is an independent, clean-room community open-source project. It is **not** affiliated with, endorsed by, or sponsored by **Analog Devices, Inc.** (`ADAU1701`, `ADAU1452`, `SigmaDSP®`, `SigmaStudio®`) or **Sure Electronics Co., Ltd.** (`Wondom®`, `JAB4`, `JAB5`, `JAB6`). All trademarks and registered trademarks are the property of their respective owners and are used solely to identify hardware compatibility.
