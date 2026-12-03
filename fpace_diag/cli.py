"""Command line: fpace-diag {scan,read,diagnose,fix}."""

from __future__ import annotations

import argparse
import functools
import sys

from . import report
from .diagnose import analyse, describe_code, run_diagnosis, scan
from .fix import SafetyError, preflight, run_fix
from .simulator import SCENARIOS, FakeElmSerial, SimulatedVehicle
from .transport import Elm327Transport, Transport, TransportError
from .uds import UdsClient, UdsError
from .vehicle import PROTECTED_IDS, Module, discover_modules, engine_state, identify, read_vin

BEFORE_YOU_START = """\
Before you start:
  * Car parked, in P, handbrake on. Engine OFF, ignition ON (press Start without
    your foot on the brake).
  * If you can, put a battery charger/maintainer on: modules draw power while awake.
  * Keep the adapter plugged in firmly until the tool says it has finished.
"""


def _hex(text: str) -> int:
    return int(text, 16)


def _common(parser: argparse.ArgumentParser, top: bool) -> None:
    """Options accepted both before and after the command name."""
    d = (lambda v: v) if top else (lambda v: argparse.SUPPRESS)
    parser.add_argument("--port", default=d(None), help="adapter port: /dev/ttyUSB0, COM4, /dev/rfcomm0, socket://192.168.0.10:35000")
    parser.add_argument("--baud", type=int, default=d(115200), help="serial speed (OBDLink: 115200, many clones: 38400)")
    parser.add_argument("--simulate", choices=sorted(SCENARIOS), default=d(None), help="use a pretend car instead of an adapter")
    parser.add_argument("--init", action="append", default=d([]), metavar="CMD", help="extra AT/ST command for the adapter (repeatable)")
    parser.add_argument("--report-dir", default=d("reports"), help="where reports are saved (default: ./reports)")
    parser.add_argument("-v", "--verbose", action="store_true", default=d(False), help="show adapter traffic")


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="fpace-diag", description="Read and fix Jaguar F-Pace infotainment faults over the OBD port.")
    _common(p, top=True)
    sub = p.add_subparsers(dest="command", required=True)
    common = argparse.ArgumentParser(add_help=False)
    _common(common, top=False)
    sub.add_parser = functools.partial(sub.add_parser, parents=[common])
    sub.add_parser("scan", help="find the modules on the car")
    r = sub.add_parser("read", help="read fault codes")
    r.add_argument("--module", type=_hex, help="only this module, e.g. 7B3")
    d = sub.add_parser("diagnose", help="full infotainment diagnosis and report")
    d.add_argument("--module", type=_hex, help="infotainment module address if the scan cannot find it")
    f = sub.add_parser("fix", help="reboot the infotainment controller over diagnostics and verify")
    f.add_argument("--module", type=_hex, help="infotainment module address, e.g. 7B3 (skips the scan)")
    f.add_argument("--yes", action="store_true", help="do not ask for confirmation")
    f.add_argument("--force", action="store_true", help="carry on despite warnings (low battery, unidentified module)")
    f.add_argument("--boot-timeout", type=float, default=120, help="seconds to wait for the module to reboot")
    sub.add_parser("scenarios", help="list the --simulate scenarios")
    return p


def open_transport(args) -> Transport:
    if args.simulate:
        car = SimulatedVehicle(args.simulate)
        # Drive the simulator through the real ELM327 code path.
        t = Elm327Transport(serial_port=FakeElmSerial(car), verbose=args.verbose)
        t.sleep = car.sleep  # simulated time: no real waiting
        return t
    if not args.port:
        raise SystemExit("Give --port (your OBD adapter) or --simulate SCENARIO. See README.md.")
    return Elm327Transport(args.port, args.baud, extra_init=tuple(args.init), verbose=args.verbose)


def _progress(n, total, tx):
    if n == 1 or n % 16 == 0 or n == total:
        print(f"\r  scanning 0x{tx:03X} ({n}/{total})", end="", flush=True)
        if n == total:
            print()


def _chosen(t: Transport, address: int) -> Module:
    m = Module(address, address + 8)
    identify(t, m)
    if not m.infotainment:
        m.infotainment, m.why_infotainment = True, "chosen with --module"
    return m


def _ask(question: str) -> bool:
    try:
        return input(f"{question} [y/N] ").strip().lower() in ("y", "yes")
    except EOFError:
        return False


def cmd_scan(t: Transport, args) -> int:
    print("Scanning diagnostic addresses 0x700-0x7F7 (takes up to a minute)...")
    modules = discover_modules(t, progress=_progress)
    for m in modules:
        identify(t, m)
        extra = f"  <- {m.why_infotainment}" if m.infotainment else ""
        print(f"  {m.label}{extra}")
        for k, v in m.identity.items():
            print(f"        {k}: {v}")
    if not modules:
        print("  Nothing answered. Is the ignition on and the adapter on the right protocol?")
    print(f"VIN: {read_vin(t) or 'not read'}")
    return 0


def cmd_read(t: Transport, args) -> int:
    modules = [Module(args.module, args.module + 8)] if args.module else None
    if modules:
        identify(t, modules[0])
    else:
        print("Scanning for modules...")
    for r in scan(t, modules, progress=_progress):
        print(f"{r.module.label}: {r.error or (str(len(r.dtcs)) + ' code(s)')}")
        for d in r.dtcs:
            print(f"    {describe_code(d)}")
    return 0


def cmd_diagnose(t: Transport, args) -> int:
    print(BEFORE_YOU_START)
    print("Scanning the car...")
    if args.module:
        voltage, (rpm, _), vin = t.battery_voltage(), engine_state(t), read_vin(t)
        modules = discover_modules(t, progress=_progress)
        for m in modules:
            identify(t, m)
        for m in modules:
            if m.tx_id == args.module:
                m.infotainment, m.why_infotainment = True, "chosen with --module"
        if not any(m.tx_id == args.module for m in modules):
            modules.append(_chosen(t, args.module))
        d = analyse(scan(t, modules), voltage, rpm, vin)
    else:
        d = run_diagnosis(t, progress=_progress)
    print(report.diagnosis_text(d))
    md, _ = report.save(d, None, args.report_dir)
    print(f"\nReport saved: {md}")
    return 0


def cmd_fix(t: Transport, args) -> int:
    print(BEFORE_YOU_START)
    if args.module:
        if args.module in PROTECTED_IDS:
            print(f"Refusing: 0x{args.module:03X} is an engine/gearbox address.")
            return 2
        target, diagnosis = _chosen(t, args.module), None
    else:
        print("Finding the infotainment controller...")
        diagnosis = run_diagnosis(t, progress=_progress)
        print(report.diagnosis_text(diagnosis))
        target = diagnosis.reboot_target
        if target is None:
            print("\nNo reachable infotainment controller, so there is nothing to reboot over diagnostics.")
            print("Work through the plan above by hand, or pass --module if you know its address.")
            report.save(diagnosis, None, args.report_dir)
            return 1

    try:
        problems = preflight(t, target)
    except SafetyError as exc:
        print(f"\nStopped: {exc}")
        return 2
    for p in problems:
        print(f"\nWARNING: {p}")
    if problems and not args.force:
        print("Fix the above, or re-run with --force if you are sure.")
        return 2

    print(f"\nAbout to reboot {target.label} over diagnostics, then clear and re-read its codes.")
    print("The infotainment screen and audio will switch off and restart. Nothing else is touched.")
    if not args.yes and not _ask("Go ahead?"):
        print("Cancelled.")
        return 1

    result = run_fix(t, target, boot_timeout=args.boot_timeout)
    print(report.fix_text(result))
    screen_ok = None
    if not args.yes and result.came_back:
        screen_ok = _ask("\nIs the touchscreen working now?")
        if screen_ok:
            print("Good. If it goes black again, run `diagnose` straight away while the fault is present and keep the report.")
        else:
            print("Then the controller is running but its menu software is still stuck, or the picture is not reaching the screen.\n"
                  "Quick test: select reverse (engine off is fine). If the camera picture appears, the screen works and this is\n"
                  "a software fault: do the button reboot and the lock-and-wait sleep, then ask a Jaguar dealer for a software\n"
                  "update. If even the camera picture is black, the screen or its cable is the suspect. Take the report either way.")
    md, _ = report.save(diagnosis, result, args.report_dir, screen_ok)
    print(f"\nReport saved: {md}")
    return 0


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "scenarios":
        for name, text in SCENARIOS.items():
            print(f"  {name:<15} {text}")
        return 0
    try:
        t = open_transport(args)
    except TransportError as exc:
        print(f"Adapter problem: {exc}")
        return 3
    print(f"Connected: {t.describe()}")
    try:
        return {"scan": cmd_scan, "read": cmd_read, "diagnose": cmd_diagnose, "fix": cmd_fix}[args.command](t, args)
    except (TransportError, UdsError) as exc:
        print(f"\nCommunication problem: {exc}")
        return 3
    except KeyboardInterrupt:
        print("\nInterrupted.")
        return 130
    finally:
        t.close()


if __name__ == "__main__":
    sys.exit(main())
