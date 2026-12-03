"""What the codes mean and what to do about them.

Deliberately conservative: JLR's own B-codes (body codes) are not public, so
instead of guessing a meaning for each one, the tool reads the standardised
Failure Type Byte (the "-96" in "B1234-96"), which says *how* something failed,
and uses that to decide whether a reboot can help or a part or dealer is
needed.  Generic SAE network codes (U0xxx / U3xxx) are listed by name.
"""

from __future__ import annotations

from dataclasses import dataclass

# SAE J2012 generic network codes (identical on every make).
GENERIC_CODES = {
    "U0001": "High speed CAN communication bus",
    "U0010": "Medium speed CAN communication bus",
    "U0028": "Vehicle communication bus A",
    "U0073": "Control module communication bus A off",
    "U0100": "Lost communication with ECM/PCM 'A'",
    "U0101": "Lost communication with TCM",
    "U0121": "Lost communication with ABS control module",
    "U0140": "Lost communication with body control module",
    "U0151": "Lost communication with restraints control module",
    "U0155": "Lost communication with instrument panel cluster",
    "U0164": "Lost communication with HVAC control module",
    "U0184": "Lost communication with radio",
    "U0198": "Lost communication with telematic control module",
    "U3000": "Control module",
    "U3003": "Battery voltage",
}

# Codes that another module stores when it can no longer hear the infotainment.
PEER_LOST_INFOTAINMENT = {"U0184", "U0198"}


@dataclass(frozen=True)
class Category:
    key: str
    title: str
    meaning: str
    reboot_can_fix: bool
    actions: tuple[str, ...]


VOLTAGE = Category(
    "voltage",
    "Supply voltage problem",
    "The module saw its supply voltage go out of range. A weak battery is the most common cause of a "
    "black JLR infotainment screen: the car's power management turns infotainment off to protect the battery.",
    False,
    (
        "Charge the 12 V battery fully with a smart charger, then have it load-tested (an F-Pace battery is usually AGM: use the AGM setting if the label says AGM).",
        "Check the battery terminals and the main ground connection are clean and tight.",
        "If the battery is fine but the voltage stays low with the engine running, have the charging system checked.",
    ),
)
COMMS = Category(
    "comms",
    "Network communication fault",
    "Messages between this module and the rest of the car went missing. Usually the infotainment unit "
    "has crashed or is rebooting; less often a wiring or connector problem.",
    True,
    (
        "Reboot the infotainment controller (this tool's `fix` command, or the button reset).",
        "If the code keeps coming back, check the connectors on the infotainment controller and screen.",
    ),
)
INTERNAL = Category(
    "internal",
    "Fault inside the module",
    "The module reported an internal failure (memory, checksum, watchdog or 'component internal failure'). "
    "A software crash looks exactly like this, so a reboot and a software update come before replacing parts.",
    True,
    (
        "Reboot the infotainment controller and clear the code; if it does not return, the fault was a software crash.",
        "If it returns straight away, get the infotainment software updated at a Jaguar dealer before agreeing to a new unit.",
        "Ask the dealer to run Pathfinder guided diagnostics before replacing the IMC/ISC: JLR found many units were replaced when the fault was elsewhere or in software (SSM74240).",
    ),
)
CONFIG = Category(
    "config",
    "Module not programmed / not configured",
    "The module says its software or configuration is missing or wrong, typically after an interrupted "
    "software update or a battery that went flat during one.",
    False,
    (
        "This needs JLR dealer equipment (Pathfinder/SDD) to re-flash or re-configure the infotainment. A home tool should not try: an interrupted flash can leave the unit unrecoverable.",
    ),
)
THERMAL = Category(
    "thermal",
    "Over temperature",
    "The module shut down or throttled because it got too hot.",
    True,
    (
        "Let the car cool down and check nothing is blocking the module's vents or fan.",
        "If it happens in normal temperatures, the module's fan or cooling may have failed.",
    ),
)
CIRCUIT = Category(
    "circuit",
    "Wiring / circuit fault",
    "An electrical fault on one of the module's circuits (short, open circuit or intermittent connection).",
    False,
    (
        "Find which circuit the code names (JLR TOPIx or a JLR-capable scanner) and check that connector and wiring.",
    ),
)
OTHER = Category(
    "other",
    "Other fault",
    "The code's failure type is not one this tool classifies.",
    True,
    ("Look the full code up in JLR TOPIx or with a JLR-capable scanner.",),
)

FTB_CATEGORY = {
    **{f: VOLTAGE for f in (0x16, 0x17, 0x1C)},
    **{f: COMMS for f in (0x08, 0x81, 0x82, 0x83, 0x86, 0x87, 0x88)},
    **{f: INTERNAL for f in (0x04, 0x41, 0x42, 0x44, 0x45, 0x46, 0x47, 0x48, 0x49, 0x96)},
    **{f: CONFIG for f in (0x05, 0x51, 0x52, 0x53, 0x54, 0x55, 0x56, 0x57)},
    **{f: THERMAL for f in (0x4B, 0x98)},
    **{f: CIRCUIT for f in (0x11, 0x12, 0x13, 0x14, 0x15, 0x1F)},
}


def categorise(code: str, ftb: int) -> Category:
    if code == "U3003":
        return VOLTAGE
    if code.startswith("U0"):
        return COMMS  # U0xxx are network codes whatever the FTB
    return FTB_CATEGORY.get(ftb, OTHER)


# Things to try by hand, safest first.  The button reset is Jaguar's published
# Pivi Pro procedure; the lock-and-wait step comes from Jaguar service action H419.
MANUAL_STEPS = {
    "button": "Button reboot: car in Park, press and hold the media power/volume button until the screen goes blank and the Jaguar logo appears, then let go. (Jaguar's published Pivi Pro reset; owners report the same hold works on InControl Touch Pro.)",
    "sleep": "Network sleep: switch off, get out, lock the car and leave it at least 5 minutes so every module goes to sleep, then unlock and switch the ignition on. (This is the step Jaguar's own service action H419 gives for a blank touchscreen.)",
    "battery": "Check the 12 V battery: about 12.6 V or more with everything off is healthy, under 12.2 V is low enough for the car to shut infotainment down. Charge it and re-test.",
    "hard_reset": "Battery hard reset: disconnect the battery negative terminal following the owner's handbook, wait 10 minutes, reconnect. Expect to reset the clock and some settings.",
    "fuses": "Fuses: check the infotainment/touchscreen fuses using the fuse chart in the owner's handbook.",
    "dealer_software": "Dealer software update: ask a Jaguar dealer to check the infotainment software level against current updates for your VIN.",
    "dealer_diag": "Dealer diagnosis: ask for Pathfinder 'Guided Diagnostics > Infotainment System' to be run before any IMC/ISC is replaced (JLR SSM74240).",
}


def system_notes(year: int | None) -> tuple[str, list[str]]:
    """(infotainment system name, notes) for an F-Pace model year."""
    if year is None:
        return "unknown (VIN not read)", ["Model year unknown: read the VIN to tailor the advice."]
    if year <= 2020:
        notes = [
            "InControl Touch / Touch Pro era. Its controllers (IMC, ISC) are on the CAN network this tool uses.",
        ]
        if year <= 2019:
            notes.append(
                "Jaguar service action H419 (InControl Touch Pro wired update) covered 2017-2019 F-PACE: cars on "
                "software older than 18B could not update over the air; the dealer update to 22A 'provides a "
                "significant number of bug fixes'. The campaign window ended 6 Feb 2026, so ask a dealer whether "
                "your car received it."
            )
        return "InControl Touch Pro", notes
    notes = ["Pivi Pro era: software normally updates over the air; check Settings > Software update once the screen works."]
    if year >= 2022:
        notes.append(
            "2022+ F-Pace diagnostics use Ethernet (DoIP) as well as CAN. A CAN adapter like this one may not reach "
            "the Pivi Pro unit at all, so 'infotainment not found' on this car is not proof the unit is dead."
        )
    else:
        notes.append("Jaguar service action H474 (software update) lists 2021-2023 F-PACE: ask a dealer if it is outstanding.")
    return "Pivi Pro", notes
