"""Decoding of UDS diagnostic trouble codes (ISO 14229 / SAE J2012-DA format).

A UDS DTC is three bytes:

    byte 0-1  the SAE J2012 code, e.g. 0xC1 0x55 -> "U0155"
    byte 2    the Failure Type Byte (FTB), e.g. 0x87 -> "Missing Message"

followed on the wire by one status byte.  Garages usually write the whole thing
as "U0155-87".
"""

from __future__ import annotations

from dataclasses import dataclass

_SYSTEM_LETTERS = "PCBU"  # 00=Powertrain 01=Chassis 10=Body 11=Network

# SAE J2012-DA failure type bytes. Only the ones that matter for diagnosing
# electronics are listed; unknown values are reported as "FTB 0xNN".
FTB_DESCRIPTIONS: dict[int, str] = {
    0x00: "No sub-type information",
    0x01: "General electrical failure",
    0x02: "General signal failure",
    0x04: "System internal failure",
    0x05: "System programming failure",
    0x06: "Algorithm based failure",
    0x07: "Mechanical failure",
    0x08: "Bus signal / message failure",
    0x09: "Component failure",
    0x11: "Circuit short to ground",
    0x12: "Circuit short to battery",
    0x13: "Circuit open",
    0x14: "Circuit short to ground or open",
    0x15: "Circuit short to battery or open",
    0x16: "Circuit voltage below threshold",
    0x17: "Circuit voltage above threshold",
    0x18: "Circuit current below threshold",
    0x19: "Circuit current above threshold",
    0x1C: "Circuit voltage out of range",
    0x1D: "Circuit current out of range",
    0x1F: "Circuit intermittent",
    0x29: "Signal invalid",
    0x2F: "Signal erratic",
    0x31: "No signal",
    0x41: "General checksum failure",
    0x42: "General memory failure",
    0x44: "Data memory failure",
    0x45: "Program memory failure",
    0x46: "Calibration / parameter memory failure",
    0x47: "Watchdog / safety controller failure",
    0x48: "Supervision software failure",
    0x49: "Internal electronic failure",
    0x4A: "Incorrect component installed",
    0x4B: "Over temperature",
    0x51: "Not programmed",
    0x52: "Not activated",
    0x53: "Deactivated",
    0x54: "Missing calibration",
    0x55: "Not configured",
    0x56: "Invalid / incompatible configuration",
    0x57: "Invalid / incompatible software component",
    0x81: "Invalid serial data received",
    0x82: "Alive / sequence counter incorrect",
    0x83: "Signal protection calculation incorrect",
    0x84: "Signal below allowable range",
    0x85: "Signal above allowable range",
    0x86: "Signal invalid",
    0x87: "Missing message",
    0x88: "Bus off",
    0x8F: "Erratic",
    0x92: "Performance or incorrect operation",
    0x96: "Component internal failure",
    0x98: "Component or system over temperature",
}

# Status byte bits (ISO 14229-1 D.2)
STATUS_BITS = (
    (0x01, "testFailed"),
    (0x02, "testFailedThisOperationCycle"),
    (0x04, "pendingDTC"),
    (0x08, "confirmedDTC"),
    (0x10, "testNotCompletedSinceLastClear"),
    (0x20, "testFailedSinceLastClear"),
    (0x40, "testNotCompletedThisOperationCycle"),
    (0x80, "warningIndicatorRequested"),
)


def decode_code(b0: int, b1: int) -> str:
    """Two bytes -> SAE J2012 code string, e.g. (0xC1, 0x55) -> 'U0155'."""
    letter = _SYSTEM_LETTERS[(b0 >> 6) & 0x03]
    return f"{letter}{(b0 >> 4) & 0x03}{b0 & 0x0F:X}{b1 >> 4:X}{b1 & 0x0F:X}"


def encode_code(text: str) -> int:
    """'U0155-87' (or 'U0155', FTB 00) -> 24-bit DTC value."""
    text = text.strip().upper()
    code, _, ftb = text.partition("-")
    if len(code) != 5 or code[0] not in _SYSTEM_LETTERS:
        raise ValueError(f"not a DTC: {text!r}")
    first = (_SYSTEM_LETTERS.index(code[0]) << 2) | int(code[1], 16)
    if int(code[1], 16) > 3:
        raise ValueError(f"not a DTC: {text!r}")
    b0 = (first << 4) | int(code[2], 16)
    b1 = int(code[3:5], 16)
    return (b0 << 16) | (b1 << 8) | (int(ftb, 16) if ftb else 0)


@dataclass(frozen=True)
class Dtc:
    value: int  # 24-bit DTC
    status: int  # status byte

    @property
    def code(self) -> str:
        return decode_code((self.value >> 16) & 0xFF, (self.value >> 8) & 0xFF)

    @property
    def ftb(self) -> int:
        return self.value & 0xFF

    @property
    def full(self) -> str:
        return f"{self.code}-{self.ftb:02X}"

    @property
    def ftb_text(self) -> str:
        return FTB_DESCRIPTIONS.get(self.ftb, f"FTB 0x{self.ftb:02X}")

    # --- status helpers -------------------------------------------------
    @property
    def active(self) -> bool:
        """The fault is failing right now."""
        return bool(self.status & 0x01)

    @property
    def confirmed(self) -> bool:
        return bool(self.status & 0x08)

    @property
    def pending(self) -> bool:
        return bool(self.status & 0x04)

    @property
    def state(self) -> str:
        if self.active:
            return "ACTIVE"
        if self.confirmed:
            return "stored"
        if self.pending:
            return "pending"
        return "history"

    def status_flags(self) -> list[str]:
        return [name for bit, name in STATUS_BITS if self.status & bit]

    def __str__(self) -> str:
        return f"{self.full} ({self.ftb_text}) [{self.state}, status 0x{self.status:02X}]"


def parse_dtc_records(data: bytes) -> list[Dtc]:
    """Parse the DTC/status records that follow '59 02 <availability mask>'."""
    if len(data) % 4:
        data = data[: len(data) - len(data) % 4]  # ignore a truncated tail
    out = []
    for i in range(0, len(data), 4):
        value = (data[i] << 16) | (data[i + 1] << 8) | data[i + 2]
        if value == 0:
            continue  # some ECUs pad with zeros
        out.append(Dtc(value, data[i + 3]))
    return out
