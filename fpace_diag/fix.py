"""The automated part of the fix: reboot the infotainment controller over diagnostics.

What it does, in order:
  1. Safety checks (car stationary, battery not flat, module really is infotainment).
  2. Read and keep the current fault codes, so nothing is lost by clearing them.
  3. UDS ECUReset (0x11 01, "hard reset"): the module reboots as if its fuse had been pulled.
  4. Wait for it to come back on the network.
  5. Clear its fault codes (0x14), let it run, then read them again.

Codes that come straight back are current faults; codes that do not were left
over from the crash.  Nothing is ever written to the module's memory, and it
is never re-flashed: that needs JLR's signed software and an interrupted flash
can brick the unit.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from .dtc import Dtc
from .knowledge import MANUAL_STEPS, VOLTAGE, categorise
from .transport import Transport
from .uds import NegativeResponse, NoResponse, UdsClient, UdsError
from .vehicle import PROTECTED_IDS, Module, engine_state


class SafetyError(Exception):
    """A condition that --force cannot override."""


@dataclass
class FixResult:
    module: Module
    before: list[Dtc] | None = None
    after: list[Dtc] | None = None
    reset_accepted: bool = False
    came_back: bool = False
    boot_seconds: float | None = None
    cleared: bool = False
    verdict: str = ""
    next_steps: list[str] = field(default_factory=list)
    log: list[str] = field(default_factory=list)

    @property
    def returned(self) -> list[Dtc]:
        return list(self.after or [])


def preflight(transport: Transport, module: Module) -> list[str]:
    """Return problems that need --force; raise SafetyError for ones that never pass."""
    if module.tx_id in PROTECTED_IDS:
        raise SafetyError(f"{module.address} is the engine/gearbox controller address: this tool will not reset it.")
    rpm, speed = engine_state(transport)
    if speed:
        raise SafetyError(f"The car is moving ({speed:.0f} km/h). Park it first.")
    problems = []
    if not module.infotainment:
        problems.append(f"{module.address} was not identified as an infotainment module.")
    volts = transport.battery_voltage()
    if volts is not None and not rpm and volts < 12.0:
        problems.append(f"Battery is at {volts:.1f} V: charge it first, a module rebooting on a flat battery may not come back cleanly.")
    return problems


def run_fix(transport: Transport, module: Module, boot_timeout: float = 120.0, settle: float = 15.0, say=print) -> FixResult:
    res = FixResult(module)
    client = UdsClient(transport, module.tx_id, module.rx_id)

    def log(msg: str) -> None:
        res.log.append(msg)
        say(msg)

    log(f"Reading fault codes from {module.label} before touching anything...")
    try:
        res.before = client.read_dtcs()
        log(f"  {len(res.before)} code(s) saved." if res.before else "  No codes stored.")
    except UdsError as exc:
        log(f"  Could not read codes first ({exc}); continuing.")

    log("Sending ECU reset (UDS 11 01) to reboot the controller...")
    try:
        client.with_extended_session(client.ecu_reset)
        res.reset_accepted = True
        log("  Reset accepted.")
    except NoResponse:
        res.reset_accepted = True  # many modules reboot before they get to answer
        log("  No reply (normal if it rebooted instantly).")
    except NegativeResponse as exc:
        log(f"  The module refused the reset: {exc}")
        res.verdict = "The controller refused a diagnostic reboot, so the fix has to be done by hand."
        res.next_steps = [MANUAL_STEPS["button"], MANUAL_STEPS["sleep"], MANUAL_STEPS["hard_reset"]]
        return res

    log(f"Waiting up to {boot_timeout:.0f} s for it to boot...")
    transport.sleep(5)
    waited = 5.0
    while waited < boot_timeout:
        if UdsClient(transport, module.tx_id, module.rx_id, timeout=0.5).tester_present():
            res.came_back, res.boot_seconds = True, waited
            break
        transport.sleep(2)
        waited += 2.5  # the 2 s pause plus the ping's own timeout
    if not res.came_back:
        log("  It did not come back on the network.")
        res.verdict = (
            "The controller went quiet after the reboot and has not come back. It may need a full power cycle; "
            "if it stays silent after that, it has a power supply, wiring or hardware fault."
        )
        res.next_steps = [MANUAL_STEPS["sleep"], MANUAL_STEPS["fuses"], MANUAL_STEPS["hard_reset"], MANUAL_STEPS["dealer_diag"]]
        return res
    log(f"  Back after about {res.boot_seconds:.0f} s.")

    transport.sleep(settle)
    log("Clearing its fault codes (UDS 14 FF FF FF), this module only...")
    try:
        client.with_extended_session(client.clear_dtcs)
        res.cleared = True
    except UdsError as exc:
        log(f"  Could not clear codes: {exc}")

    log(f"Letting it run {settle:.0f} s, then reading codes again...")
    transport.sleep(settle)
    try:
        res.after = client.read_dtcs()
    except UdsError as exc:
        log(f"  Could not read codes after the reset: {exc}")

    _verdict(res)
    return res


def _verdict(res: FixResult) -> None:
    after = res.after or []
    if res.after is None:
        res.verdict = "The controller rebooted but its codes could not be re-read. Check the screen, then run `diagnose` again."
        res.next_steps = [MANUAL_STEPS["sleep"]]
        return
    if not after:
        res.verdict = (
            "The controller rebooted cleanly and no faults came back. If the screen is working now, the black screen "
            "was a software crash/hang. If it keeps happening, the lasting fix is a software update at a Jaguar dealer."
        )
        res.next_steps = [MANUAL_STEPS["dealer_software"]]
        return
    cats = []
    for d in after:
        cat = categorise(d.code, d.ftb)
        if cat not in cats:
            cats.append(cat)
    res.verdict = (
        f"{len(after)} fault(s) came straight back after the reboot, so they are current faults, not leftovers: "
        + "; ".join(c.title for c in cats) + "."
    )
    steps: list[str] = []
    if VOLTAGE in cats:
        steps.append(MANUAL_STEPS["battery"])
    for cat in cats:
        steps += [a for a in cat.actions if a not in steps]
    steps.append(MANUAL_STEPS["dealer_diag"])
    res.next_steps = steps
