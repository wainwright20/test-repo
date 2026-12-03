"""Finding the modules on the car and working out which one is the infotainment."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from .transport import Transport
from .uds import IDENTIFICATION_DIDS, UdsClient, UdsError, ascii_did

# Addresses that are fixed by OBD-II law: the engine and gearbox controllers.
# The tool never resets these.
PROTECTED_IDS = set(range(0x7E0, 0x7E8)) | {0x7DF}

# Where the infotainment controllers have been reported to answer.  The X761
# with InControl Touch Pro has an Infotainment Master Controller (IMC) and an
# Infotainment Slave Controller (ISC).  0x7B3 for the IMC comes from community
# module lists, NOT from JLR documentation: the scan confirms it on your car.
CANDIDATE_INFOTAINMENT = {
    0x7B3: "IMC - Infotainment Master Controller (community-reported address)",
}

# Whole words that mark a module as part of the infotainment system when they
# appear in its self-reported name or part number.  Kept narrow on purpose: a
# false match would let the tool reboot the wrong module.
INFOTAINMENT_PATTERN = re.compile(r"\b(IMC|ISC|INFOTAIN\w*|MEDIA|HMI|TOUCH\w*|PIVI|NGI)\b")

# VIN position 10 -> model year (F-Pace X761 was built from model year 2017).
MODEL_YEAR_CODES = {"G": 2016, "H": 2017, "J": 2018, "K": 2019, "L": 2020, "M": 2021, "N": 2022, "P": 2023, "R": 2024, "S": 2025, "T": 2026, "V": 2027}


@dataclass
class Module:
    tx_id: int
    rx_id: int
    identity: dict[str, str] = field(default_factory=dict)
    infotainment: bool = False
    why_infotainment: str = ""

    @property
    def address(self) -> str:
        return f"0x{self.tx_id:03X}"

    @property
    def label(self) -> str:
        name = self.identity.get("system name") or self.identity.get("part number") or "unknown module"
        tag = " [INFOTAINMENT]" if self.infotainment else ""
        return f"{self.address} {name}{tag}"


def discover_modules(transport: Transport, start: int = 0x700, end: int = 0x7F7, progress=None) -> list[Module]:
    """Ping every 11-bit diagnostic address with TesterPresent (3E 00).

    JLR follows the Ford convention: a module listening on 0x7xx answers on
    0x7xx + 8.  The OBD broadcast address 0x7DF is skipped.
    """
    found: list[Module] = []
    reply_ids: set[int] = set()
    ids = [i for i in range(start, end + 1) if i != 0x7DF and not (0x7E8 <= i <= 0x7EF)]
    for n, tx in enumerate(ids):
        if progress:
            progress(n + 1, len(ids), tx)
        if tx in reply_ids:
            continue  # a module we already found answers on this ID: never transmit on it
        if UdsClient(transport, tx, timeout=0.1).tester_present():
            found.append(Module(tx, tx + 8))
            reply_ids.add(tx + 8)
    return found


def identify(transport: Transport, module: Module) -> None:
    client = UdsClient(transport, module.tx_id, module.rx_id)
    for did, name in IDENTIFICATION_DIDS.items():
        try:
            value = ascii_did(client.read_did(did))
        except UdsError:
            continue
        if value:
            module.identity[name] = value
    hit = INFOTAINMENT_PATTERN.search(" ".join(module.identity.values()).upper())
    if hit:
        module.infotainment, module.why_infotainment = True, f"reports itself as '{hit.group(0)}'"
    elif module.tx_id in CANDIDATE_INFOTAINMENT:
        module.infotainment, module.why_infotainment = True, CANDIDATE_INFOTAINMENT[module.tx_id]


def read_vin(transport: Transport) -> str | None:
    # OBD-II mode 09 PID 02 (every car since 2001), then UDS F190 on the engine ECU.
    try:
        for _, msg in transport.request(0x7DF, b"\x09\x02", None, 1.0):
            if msg[:2] == b"\x49\x02":
                vin = ascii_did(msg[3:])
                if len(vin) == 17:
                    return vin
    except Exception:
        pass
    try:
        vin = ascii_did(UdsClient(transport, 0x7E0).read_did(0xF190))
        return vin if len(vin) == 17 else None
    except Exception:
        return None


def model_year(vin: str | None) -> int | None:
    return MODEL_YEAR_CODES.get(vin[9].upper()) if vin and len(vin) == 17 else None


def engine_state(transport: Transport) -> tuple[float | None, float | None]:
    """(engine rpm, road speed km/h) from OBD mode 01, or None if unknown."""
    rpm = speed = None
    try:
        for _, msg in transport.request(0x7DF, b"\x01\x0c", None, 0.5):
            if msg[:2] == b"\x41\x0c" and len(msg) >= 4:
                rpm = ((msg[2] << 8) | msg[3]) / 4
        for _, msg in transport.request(0x7DF, b"\x01\x0d", None, 0.5):
            if msg[:2] == b"\x41\x0d" and len(msg) >= 3:
                speed = float(msg[2])
    except Exception:
        pass
    return rpm, speed
