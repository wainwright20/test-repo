"""A pretend F-Pace, so the tool can be tried and tested without a car.

`SimulatedVehicle` answers UDS/OBD requests like a handful of modules would.
`FakeElmSerial` wraps it in the ELM327 text protocol so the real adapter code
path (AT commands, header parsing, ISO-TP reassembly) is exercised too.

Addresses, codes and the VIN here are made up for the scenarios; they are not
a reference for real JLR codes.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from .dtc import encode_code
from .isotp import segment
from .transport import Transport

ACTIVE, STORED = 0x2F, 0x28  # failing now + confirmed / confirmed earlier, not failing now


@dataclass
class SimModule:
    tx_id: int
    name: str
    part: str
    dtcs: dict[int, int] = field(default_factory=dict)  # dtc -> status
    real_faults: set[int] = field(default_factory=set)  # come back after a clear or reboot
    alive: bool = True
    boot_time: float = 25.0
    dead_after_reset: bool = False
    reset_needs_extended: bool = False
    booting_until: float = 0.0
    session: int = 1
    cleared_at: float | None = None


def _codes(*pairs: tuple[str, int]) -> dict[int, int]:
    return {encode_code(c): s for c, s in pairs}


SCENARIOS = {
    "software-crash": "Infotainment controller crashed (internal failure + lost messages). A reboot fixes it.",
    "flat-battery": "Battery at 11.6 V; infotainment and body module log low voltage. Needs charging.",
    "dead-unit": "Infotainment controller silent on the network; other modules lost contact with it.",
    "needs-update": "Infotainment controller reports 'not configured' - a dealer re-flash/configuration job.",
    "healthy": "Infotainment controller alive with no codes (screen/cable or display software).",
}


class SimulatedVehicle(Transport):
    def __init__(self, scenario: str = "software-crash"):
        if scenario not in SCENARIOS:
            raise ValueError(f"unknown scenario {scenario!r}; choose from {', '.join(SCENARIOS)}")
        self.scenario = scenario
        self.clock = 0.0
        self.voltage, self.rpm, self.speed = 12.5, 0.0, 0.0
        self.vin = "SIMFPACE0J0000001"  # position 10 'J' = 2018 model year
        imc = SimModule(0x7B3, "IMC (simulated)", "SIM8-14F012-AA")
        ipc = SimModule(0x720, "IPC (simulated)", "SIM8-10849-AA")
        bcm = SimModule(0x726, "BCM (simulated)", "SIM8-14F014-AA")
        ecm = SimModule(0x7E0, "ECM (simulated)", "SIM8-12A650-AA")
        abs_ = SimModule(0x760, "ABS (simulated)", "SIM8-2C405-AA")

        if scenario == "software-crash":
            imc.dtcs = _codes(("B1D10-96", ACTIVE), ("U0155-87", STORED))
            imc.reset_needs_extended = True
            ipc.dtcs = _codes(("U0184-87", STORED))
        elif scenario == "flat-battery":
            self.voltage, self.vin = 11.6, "SIMFPACE0K0000002"
            imc.dtcs = _codes(("U3003-16", ACTIVE))
            imc.real_faults = set(imc.dtcs)
            bcm.dtcs = _codes(("U3003-16", STORED))
        elif scenario == "dead-unit":
            self.vin = "SIMFPACE0H0000003"
            imc.alive = False
            ipc.dtcs = _codes(("U0184-87", ACTIVE))
            bcm.dtcs = _codes(("U0184-87", ACTIVE))
        elif scenario == "needs-update":
            imc.dtcs = _codes(("B1D20-55", ACTIVE))
            imc.real_faults = set(imc.dtcs)
        elif scenario == "healthy":
            self.vin = "SIMFPACE0L0000005"
        self.modules = {m.tx_id: m for m in (imc, ipc, bcm, ecm, abs_)}

    # --- Transport interface ----------------------------------------------
    def sleep(self, seconds):
        self.clock += seconds

    def battery_voltage(self):
        return self.voltage

    def describe(self):
        return f"simulated F-Pace ({self.scenario})"

    def request(self, tx_id, payload, rx_id, timeout=1.0):
        self.clock += 0.02
        if tx_id == 0x7DF:
            reply = self._obd(payload)
            return [(0x7E8, reply)] if reply and rx_id in (None, 0x7E8) else []
        m = self.modules.get(tx_id)
        if m is None or not m.alive or self.clock < m.booting_until:
            return []
        if rx_id is not None and rx_id != tx_id + 8:
            return []
        reply = self._uds(m, payload)
        return [(tx_id + 8, reply)] if reply else []

    # --- behaviour ---------------------------------------------------------
    def _obd(self, p: bytes) -> bytes | None:
        if p == b"\x01\x0c":
            raw = int(self.rpm * 4)
            return bytes([0x41, 0x0C, raw >> 8, raw & 0xFF])
        if p == b"\x01\x0d":
            return bytes([0x41, 0x0D, int(self.speed)])
        if p == b"\x09\x02":
            return b"\x49\x02\x01" + self.vin.encode()
        return None

    def _uds(self, m: SimModule, p: bytes) -> bytes:
        sid = p[0]
        if sid == 0x3E:
            return b"\x7e\x00"
        if sid == 0x10 and len(p) == 2:
            m.session = p[1]
            return bytes([0x50, p[1], 0x00, 0x32, 0x01, 0xF4])
        if sid == 0x22 and len(p) == 3:
            did = (p[1] << 8) | p[2]
            values = {0xF197: m.name, 0xF187: m.part, 0xF190: self.vin}
            if did in values:
                return b"\x62" + p[1:3] + values[did].encode()
            return b"\x7f\x22\x31"
        if sid == 0x19 and len(p) == 3 and p[1] == 0x02:
            if m.cleared_at is not None and self.clock - m.cleared_at > 5:
                for code in m.real_faults:  # real faults are detected again
                    m.dtcs[code] = ACTIVE
            body = b"".join(bytes([c >> 16, (c >> 8) & 0xFF, c & 0xFF, s]) for c, s in m.dtcs.items() if s & p[2])
            return b"\x59\x02\xff" + body
        if sid == 0x14 and len(p) == 4:
            m.dtcs.clear()
            m.cleared_at = self.clock
            return b"\x54"
        if sid == 0x11 and len(p) == 2:
            if m.reset_needs_extended and m.session != 0x03:
                return b"\x7f\x11\x7f"
            m.booting_until = self.clock + m.boot_time
            m.session = 1
            if m.dead_after_reset:
                m.alive = False
            return b"\x51" + p[1:2]
        return bytes([0x7F, sid, 0x11])


class FakeElmSerial:
    """Just enough of the ELM327 command set to drive Elm327Transport."""

    def __init__(self, vehicle: SimulatedVehicle):
        self.vehicle = vehicle
        self.buffer = b""
        self.echo = True
        self.tx, self.rx, self.timeout = 0x7DF, None, 0.2
        self.sent: list[str] = []

    def reset_input_buffer(self):
        self.buffer = b""

    def write(self, data: bytes):
        cmd = data.decode("ascii").strip().upper().replace(" ", "")
        self.sent.append(cmd)
        reply = self._handle(cmd)
        self.buffer += ((cmd + "\r") if self.echo else "").encode() + reply.encode() + b"\r\r>"

    def read_until(self, terminator=b">"):
        idx = self.buffer.find(terminator)
        end = len(self.buffer) if idx < 0 else idx + len(terminator)
        chunk, self.buffer = self.buffer[:end], self.buffer[end:]
        return chunk

    def close(self):
        pass

    def _handle(self, cmd: str) -> str:
        if cmd.startswith("AT"):
            c = cmd[2:]
            if c == "Z":
                self.echo = True
                return "\rELM327 v1.5"
            if c in ("E0", "E1"):
                self.echo = c == "E1"
            elif c == "RV":
                return f"{self.vehicle.voltage:.1f}V"
            elif c.startswith("SH"):
                self.tx = int(c[2:], 16)
            elif c.startswith("CRA"):
                self.rx = int(c[3:], 16)
            elif c == "AR":
                self.rx = None
            elif c.startswith("ST"):
                self.timeout = int(c[2:], 16) * 0.004
            elif not c.startswith(("L", "S", "H", "SP", "CAF", "FCS")):
                return "?"
            return "OK"
        try:
            payload = bytes.fromhex(cmd)
        except ValueError:
            return "?"
        lines = []
        for can_id, msg in self.vehicle.request(self.tx, payload, self.rx, self.timeout):
            for frame in segment(msg):
                lines.append(f"{can_id:03X} " + " ".join(f"{b:02X}" for b in frame))
        return "\r".join(lines) if lines else "NO DATA"
