# fpace-diag: fixing a black infotainment screen on a Jaguar F-Pace

A laptop tool plus a £/$60–100 OBD-II adapter that:

1. **Connects** to the car through the diagnostic port.
2. **Reads the fault codes** from every module, including the infotainment controller (IMC).
3. **Explains them**: what failed, how, and whether a reboot can fix it or a part or dealer is needed.
4. **Fixes what can be fixed from the port**: saves the codes, reboots the infotainment controller over
   diagnostics (UDS `ECUReset`), clears its codes, then reads them again. Codes that come straight back
   are current faults. Codes that don't were left over from a crash.
5. **Writes a report** (Markdown + JSON) you can take to a garage or dealer.

What it deliberately does **not** do is re-flash or re-program the head unit. That needs JLR's signed
software and dealer kit (Pathfinder/SDD), and JLR warns that an interrupted infotainment update "may not be
recoverable". If the codes say the unit needs new software or configuration, the tool tells you so.

## What you need

| Item | Notes |
|---|---|
| Laptop (Windows, macOS or Linux) with Python 3.9+ | |
| **OBDLink EX** (USB) or **OBDLink MX+** (Bluetooth) | Recommended. They are ELM327-compatible and handle multi-frame CAN replies and custom flow control reliably. Cheap "ELM327 v1.5" clones often fail at exactly those things. |
| A battery charger/maintainer (optional) | Modules draw power while they are awake. JLR's own procedures use a battery support unit. |

The OBD port is under the dashboard on the driver's side (see the owner's handbook).

## Install

```bash
git clone <this repo> && cd test-repo
pip install -e .            # installs pyserial and the `fpace-diag` command
```

## Try it first without the car

Five pretend cars are built in, so you can see what each kind of fault looks like:

```bash
fpace-diag scenarios
fpace-diag diagnose --simulate software-crash
fpace-diag fix      --simulate software-crash --yes
fpace-diag fix      --simulate flat-battery          # refuses: battery too low
fpace-diag diagnose --simulate dead-unit
```

## At the car

1. Park, select P, apply the handbrake. **Engine off, ignition on** (press Start without your foot on the brake).
2. Plug the adapter in and find its port:
   - Windows: Device Manager → Ports → e.g. `COM4`
   - macOS: `ls /dev/cu.*` → e.g. `/dev/cu.usbserial-XXXX`
   - Linux: `/dev/ttyUSB0` (USB) or `/dev/rfcomm0` (Bluetooth)
   - Wi-Fi adapters: `socket://192.168.0.10:35000`
3. Run the diagnosis. It scans every module (about a minute), reads the codes and saves a report in `./reports`:

   ```bash
   fpace-diag --port COM4 diagnose
   ```

4. If it recommends a diagnostic reboot, run the fix. It asks before doing anything:

   ```bash
   fpace-diag --port COM4 fix
   ```

   or straight at a known address: `fpace-diag --port COM4 fix --module 7B3`

Other commands: `scan` (list modules and part numbers), `read` (codes only), `-v` (show adapter traffic).

## How it decides what is wrong

JLR's own body codes (B-codes) are not published, so the tool doesn't guess their names. Every UDS code
carries a standard **failure type byte** (the `-96` in `B1D10-96`) that says *how* something failed. The tool
uses it to sort each fault:

| Failure type | Meaning | Can a reboot fix it? |
|---|---|---|
| `-16 -17 -1C`, `U3003` | Supply voltage out of range | No. Charge or replace the battery first |
| `-87 -88 -86 -81…`, any `U0xxx` | Network messages missing | Often (the unit crashed) |
| `-96 -49 -41 -42 -44 -45 -46 -47 -48` | Internal failure / memory / watchdog | Often. A software crash looks like this |
| `-51 -54 -55 -56 -57` | Not programmed / not configured | No. Dealer re-flash or configuration |
| `-4B -98` | Over temperature | Sometimes |
| `-11 -12 -13 -14 -15 -1F` | Wiring short/open | No. Find the circuit |

It also checks the **battery voltage**, which the adapter measures on OBD pin 16. A low battery is a
common reason for a black JLR screen, because the car's power management switches infotainment off. It
reads the **VIN** for the model year and looks for **other modules** that have lost contact with the
infotainment unit (`U0184` and similar).

## Your model year matters

| Model year (VIN digit 10) | System | Notes |
|---|---|---|
| 2017–2019 (H, J, K) | InControl Touch / Touch Pro | IMC on CAN; the tool should reach it. Service action **H419** (dealer wired update to v22A, "a significant number of bug fixes") covered these cars. Its window closed 6 Feb 2026, so ask a dealer if your car had it. |
| 2020 (L) | InControl Touch Pro | As above. |
| 2021 (M) | Pivi Pro | Updates over the air. Service action H474 (software update) lists 2021–2023 F-PACE. |
| 2022+ (N, P, R…) | Pivi Pro | Diagnostics also use Ethernet (DoIP). A CAN adapter may **not** see the head unit, so "not found" doesn't mean it's dead. |

## The manual steps, safest first (the tool prints these in the right order for your faults)

1. **Button reboot:** in Park, hold the media power/volume button until the screen goes blank and the Jaguar logo appears.
2. **Network sleep:** lock the car and leave it at least 5 minutes, then unlock and switch on. This is
   JLR's own step for a blank touchscreen in service action H419.
3. **Diagnostic reboot:** `fpace-diag fix`.
4. **Battery:** ≥12.6 V at rest is healthy; under ~12.2 V, charge it and have it load-tested.
5. **Fuses:** infotainment/touchscreen fuses from the handbook's fuse chart.
6. **Battery hard reset:** disconnect the negative terminal per the handbook, wait, reconnect.
7. **Dealer software update** for your VIN.
8. **Dealer guided diagnostics** before any IMC/ISC is replaced. JLR's SSM74240 says many units were
   replaced when "the fault was in a different module or related to software".

## Safety built in

- Won't run if the car is moving, and never resets the engine/gearbox addresses (0x7E0–0x7E7).
- Won't reset a module it can't identify as infotainment, or on a battery under 12.0 V, unless you pass `--force`.
- Clears codes **only on the infotainment module**, never with the global OBD "clear" (which would also
  wipe engine emissions data). The codes are saved to the report first.
- Never writes to module memory and never re-flashes.
- Never transmits on a CAN ID that a module it has found uses for its replies.

## If the scan finds nothing

- Ignition must be on. Check `fpace-diag --port … -v scan` for adapter errors.
- Clones: try `--baud 38400`.
- The infotainment address used as a fallback (0x7B3 for the IMC) is **community-reported, not from JLR
  documentation**. The scan is how the tool finds the real one on your car. If you know it, pass `--module`.

## Project layout

```
fpace_diag/
  transport.py   ELM327/OBDLink driver (AT commands, raw CAN frames)
  isotp.py       ISO 15765-2 reassembly of multi-frame replies
  uds.py         UDS services: 10, 11, 14, 19, 22, 3E (+ response-pending, NRCs)
  dtc.py         DTC decoding: J2012 code, failure type byte, status bits
  vehicle.py     module discovery/identification, VIN, engine state
  knowledge.py   what each kind of fault means and what to do
  diagnose.py    findings + ordered plan
  fix.py         the diagnostic reboot/clear/verify routine
  report.py      terminal, Markdown and JSON output
  simulator.py   pretend F-Pace + fake ELM327 for testing
tests/           pytest suite (runs entirely on the simulator)
```

Run the tests with `pip install -e .[test] && pytest`.

## Sources

- Jaguar Service Action H419, *InControl Touch Pro Wired Update* (F-PACE X761 MY2017–2019), 6 Feb 2025, via NHTSA: https://static.nhtsa.gov/odi/tsbs/2025/MC-11015305-0001.pdf
- JLR SSM74240, *In-Control Touch Pro diagnosis prior to replacing IMC/ISC*, via NHTSA: https://static.nhtsa.gov/odi/tsbs/2019/MC-10155279-9999.pdf
- Jaguar Pivi Pro setup guide (system reset for a blank or black screen): https://www.jaguar.com/en-us/jdx/ownership/infotainment-systems/infotainment/pivi-pro-setup-guide/index.html
- Geotab, DoIP Ethernet bypass for 16-pin harnesses (F-Pace 2022+): https://installguides.geotab.com/Guide/DoIP+Ethernet+Bypass+for+16-pin+Harnesses/265

This is an independent hobby tool, not affiliated with Jaguar Land Rover. Use at your own risk.
