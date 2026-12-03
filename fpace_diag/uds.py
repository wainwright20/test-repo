"""Unified Diagnostic Services (ISO 14229) client: only what this tool needs."""

from __future__ import annotations

from .dtc import Dtc, parse_dtc_records
from .transport import Transport

NRC_NAMES = {
    0x10: "generalReject",
    0x11: "serviceNotSupported",
    0x12: "subFunctionNotSupported",
    0x13: "incorrectMessageLengthOrInvalidFormat",
    0x14: "responseTooLong",
    0x21: "busyRepeatRequest",
    0x22: "conditionsNotCorrect",
    0x24: "requestSequenceError",
    0x31: "requestOutOfRange",
    0x33: "securityAccessDenied",
    0x72: "generalProgrammingFailure",
    0x78: "responsePending",
    0x7E: "subFunctionNotSupportedInActiveSession",
    0x7F: "serviceNotSupportedInActiveSession",
}

# Standard identification DIDs (ISO 14229-1 Annex C)
DID_SPARE_PART_NUMBER = 0xF187
DID_SOFTWARE_NUMBER = 0xF188
DID_SERIAL_NUMBER = 0xF18C
DID_VIN = 0xF190
DID_HARDWARE_NUMBER = 0xF191
DID_SYSTEM_NAME = 0xF197
IDENTIFICATION_DIDS = {
    DID_SYSTEM_NAME: "system name",
    DID_SPARE_PART_NUMBER: "part number",
    DID_HARDWARE_NUMBER: "hardware number",
    DID_SOFTWARE_NUMBER: "software number",
}

# Ask only for DTCs that have actually failed: testFailed, testFailedThisCycle,
# pending, confirmed, testFailedSinceLastClear, warningIndicator.  Leaving out
# the "test not completed" bits stops ECUs listing every DTC they support.
DTC_STATUS_MASK = 0xAF


class UdsError(Exception):
    pass


class NoResponse(UdsError):
    pass


class NegativeResponse(UdsError):
    def __init__(self, sid: int, nrc: int):
        self.sid, self.nrc = sid, nrc
        super().__init__(f"service 0x{sid:02X} refused: {NRC_NAMES.get(nrc, hex(nrc))} (0x{nrc:02X})")


class UdsClient:
    def __init__(self, transport: Transport, tx_id: int, rx_id: int | None = None, timeout: float = 1.0):
        self.transport = transport
        self.tx_id = tx_id
        self.rx_id = rx_id if rx_id is not None else tx_id + 8  # JLR/Ford convention
        self.timeout = timeout

    def request(self, payload: bytes, retries: int = 5) -> bytes:
        sid = payload[0]
        for _ in range(retries + 1):
            msgs = [m for cid, m in self.transport.request(self.tx_id, payload, self.rx_id, self.timeout) if cid == self.rx_id]
            if not msgs:
                raise NoResponse(f"no answer from module 0x{self.tx_id:03X}")
            final = [m for m in msgs if not (len(m) >= 3 and m[0] == 0x7F and m[2] in (0x78, 0x21))]
            if not final:  # only "busy" / "response pending" heard: ask again
                self.transport.sleep(0.5)
                continue
            reply = final[-1]
            if reply[0] == 0x7F and len(reply) >= 3:
                raise NegativeResponse(reply[1], reply[2])
            if reply[0] != sid + 0x40:
                raise UdsError(f"unexpected reply {reply.hex(' ')} to {payload.hex(' ')}")
            return reply
        raise NoResponse(f"module 0x{self.tx_id:03X} stayed busy")

    # --- services ----------------------------------------------------------
    def tester_present(self) -> bool:
        try:
            self.request(b"\x3e\x00", retries=0)
            return True
        except NegativeResponse:
            return True  # it answered, so it is alive
        except UdsError:
            return False

    def session(self, kind: int) -> None:
        self.request(bytes([0x10, kind]))

    def read_did(self, did: int) -> bytes:
        reply = self.request(bytes([0x22, did >> 8, did & 0xFF]))
        if reply[1:3] != bytes([did >> 8, did & 0xFF]):
            raise UdsError(f"reply was for a different DID: {reply.hex(' ')}")
        return reply[3:]

    def read_dtcs(self, mask: int = DTC_STATUS_MASK) -> list[Dtc]:
        reply = self.request(bytes([0x19, 0x02, mask]))
        return parse_dtc_records(reply[3:])

    def clear_dtcs(self) -> None:
        self.request(b"\x14\xff\xff\xff")

    def ecu_reset(self, kind: int = 0x01) -> None:
        """0x01 hardReset: the module reboots, like pulling its fuse."""
        self.request(bytes([0x11, kind]), retries=0)

    # --- helpers -----------------------------------------------------------
    def with_extended_session(self, action):
        """Run `action`; if the module wants the extended session, switch and retry."""
        try:
            return action()
        except NegativeResponse as exc:
            if exc.nrc not in (0x7F, 0x7E, 0x22, 0x11):
                raise
            self.session(0x03)
            return action()


def ascii_did(raw: bytes) -> str:
    return raw.decode("ascii", errors="replace").strip("\x00\xff ").strip()
