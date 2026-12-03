"""Turn a scan of the car into findings and an ordered fix plan."""

from __future__ import annotations

from dataclasses import dataclass, field

from .dtc import Dtc
from .knowledge import (
    CONFIG,
    GENERIC_CODES,
    INTERNAL,
    MANUAL_STEPS,
    PEER_LOST_INFOTAINMENT,
    VOLTAGE,
    categorise,
    system_notes,
)
from .transport import Transport
from .uds import UdsClient, UdsError
from .vehicle import Module, discover_modules, engine_state, identify, model_year, read_vin


@dataclass
class ModuleReport:
    module: Module
    dtcs: list[Dtc] = field(default_factory=list)
    error: str | None = None


@dataclass
class Finding:
    severity: str  # "critical" | "warning" | "info"
    title: str
    detail: str
    actions: list[str] = field(default_factory=list)
    codes: list[str] = field(default_factory=list)


@dataclass
class Diagnosis:
    vin: str | None
    year: int | None
    system: str
    voltage: float | None
    rpm: float | None
    reports: list[ModuleReport]
    findings: list[Finding]
    plan: list[str]
    reboot_target: Module | None
    reboot_recommended: bool

    @property
    def infotainment(self) -> list[ModuleReport]:
        return [r for r in self.reports if r.module.infotainment]


def describe_code(dtc: Dtc) -> str:
    name = GENERIC_CODES.get(dtc.code, "manufacturer-specific code")
    return f"{dtc.full}: {name} - {dtc.ftb_text} [{dtc.state}]"


def scan(transport: Transport, modules: list[Module] | None = None, progress=None) -> list[ModuleReport]:
    if modules is None:
        modules = discover_modules(transport, progress=progress)
        for m in modules:
            identify(transport, m)
    reports = []
    for m in modules:
        try:
            reports.append(ModuleReport(m, UdsClient(transport, m.tx_id, m.rx_id).read_dtcs()))
        except UdsError as exc:
            reports.append(ModuleReport(m, error=str(exc)))
    return reports


def analyse(
    reports: list[ModuleReport],
    voltage: float | None,
    rpm: float | None = None,
    vin: str | None = None,
) -> Diagnosis:
    year = model_year(vin)
    system, notes = system_notes(year)
    findings: list[Finding] = []
    engine_running = bool(rpm)
    info = [r for r in reports if r.module.infotainment]
    reachable_info = [r for r in info if r.error is None]

    # 1. Battery voltage, measured by the adapter on OBD pin 16.
    low_voltage = False
    if voltage is not None:
        if engine_running:
            if voltage < 13.2:
                findings.append(Finding("critical", f"Charging voltage low: {voltage:.1f} V with the engine running",
                                        "A healthy charging system holds about 13.5-14.8 V.", [VOLTAGE.actions[2]]))
                low_voltage = True
        elif voltage < 12.2:
            findings.append(Finding("critical", f"Battery low: {voltage:.1f} V",
                                    "Below about 12.2 V the car's power management can switch infotainment off to save the battery. "
                                    "Fix this first: a reset will not stick on a flat battery.",
                                    list(VOLTAGE.actions)))
            low_voltage = True
        elif voltage < 12.4:
            findings.append(Finding("warning", f"Battery on the low side: {voltage:.1f} V",
                                    "Not flat, but low enough to be worth charging and testing.", [VOLTAGE.actions[0]]))
        else:
            findings.append(Finding("info", f"Battery voltage OK: {voltage:.1f} V", "Battery is not the obvious culprit."))

    # 2. Could we even find the infotainment controller?
    if not info:
        findings.append(Finding(
            "critical", "No infotainment controller found on the diagnostic network",
            "Either it is not powered / has crashed so hard it no longer talks, or this car's infotainment sits on a "
            "network the adapter cannot reach. If you know its address, pass --module 0x7xx.",
            [MANUAL_STEPS["sleep"], MANUAL_STEPS["fuses"], MANUAL_STEPS["hard_reset"], MANUAL_STEPS["dealer_diag"]]))
    for r in info:
        if r.error:
            findings.append(Finding("critical", f"Infotainment controller {r.module.address} not answering",
                                    f"It was found but would not report fault codes ({r.error}).",
                                    [MANUAL_STEPS["sleep"], MANUAL_STEPS["hard_reset"]]))

    # 3. Codes stored in the infotainment controller(s).
    reboot_helps = False
    for r in reachable_info:
        if not r.dtcs:
            findings.append(Finding(
                "info", f"{r.module.label}: alive, no fault codes",
                "The controller is running and reports nothing wrong. Check what still works: if the radio plays and "
                "the reversing camera picture still appears, the screen and its cable are fine and the menu software "
                "has hung, so a reboot or software update is the fix. If even the camera picture is black, suspect the "
                "screen, its backlight or its video cable.",
                [MANUAL_STEPS["button"], "Reboot the controller with this tool's `fix` command."]))
            reboot_helps = True
            continue
        by_cat: dict[str, list[Dtc]] = {}
        for d in r.dtcs:
            by_cat.setdefault(categorise(d.code, d.ftb).key, []).append(d)
        for dtcs in by_cat.values():
            cat = categorise(dtcs[0].code, dtcs[0].ftb)
            active = any(d.active for d in dtcs)
            sev = "critical" if active and cat in (VOLTAGE, CONFIG, INTERNAL) else "warning"
            findings.append(Finding(sev, f"{r.module.label}: {cat.title}", cat.meaning, list(cat.actions),
                                    [describe_code(d) for d in dtcs]))
            if cat is VOLTAGE:
                low_voltage = True
            reboot_helps = reboot_helps or cat.reboot_can_fix

    # 4. Other modules that have lost contact with the infotainment, or saw low voltage.
    for r in reports:
        if r.module.infotainment:
            continue
        peer = [d for d in r.dtcs if d.code in PEER_LOST_INFOTAINMENT]
        if peer:
            findings.append(Finding("warning", f"{r.module.label} lost contact with the infotainment",
                                    "Another module stopped hearing the infotainment system: it crashed, rebooted or lost power.",
                                    [], [describe_code(d) for d in peer]))
            reboot_helps = True
        volts = [d for d in r.dtcs if categorise(d.code, d.ftb) is VOLTAGE]
        if volts:
            findings.append(Finding("warning", f"{r.module.label} also logged a voltage fault",
                                    "Several modules seeing low voltage points at the battery or charging system.",
                                    [], [describe_code(d) for d in volts]))
            low_voltage = True

    for note in notes:
        findings.append(Finding("info", f"About your car ({system})", note))

    # 5. The plan: safest and cheapest first.
    plan: list[str] = []
    if low_voltage:
        plan.append(MANUAL_STEPS["battery"])
    plan.append(MANUAL_STEPS["button"])
    plan.append(MANUAL_STEPS["sleep"])
    target = reachable_info[0].module if reachable_info else None
    if target:
        plan.append(f"Automated: `fix --module {target.address}` saves the codes, reboots the controller over "
                    "diagnostics, clears its codes and re-reads them to see which faults are real and current.")
    if not low_voltage:
        plan.append(MANUAL_STEPS["battery"])
    plan += [MANUAL_STEPS["fuses"], MANUAL_STEPS["hard_reset"],
             MANUAL_STEPS["dealer_software"], MANUAL_STEPS["dealer_diag"]]

    order = {"critical": 0, "warning": 1, "info": 2}
    findings.sort(key=lambda f: order[f.severity])
    return Diagnosis(vin, year, system, voltage, rpm, reports, findings, plan, target,
                     reboot_recommended=bool(target) and reboot_helps)


def run_diagnosis(transport: Transport, modules: list[Module] | None = None, progress=None) -> Diagnosis:
    voltage = transport.battery_voltage()
    rpm, _ = engine_state(transport)
    vin = read_vin(transport)
    reports = scan(transport, modules, progress)
    return analyse(reports, voltage, rpm, vin)
