"""Talking to the car: an ELM327 / OBDLink (STN) adapter on the OBD-II port.

Every transport offers the same small interface so the rest of the tool (and
the simulator) does not care how bytes reach the car:

    request(tx_id, payload, rx_id, timeout) -> [(can_id, message), ...]
    battery_voltage() -> float | None
    sleep(seconds)
    close()
"""

from __future__ import annotations

import time

from .isotp import Frame, reassemble


class TransportError(Exception):
    pass


class Transport:
    def request(
        self, tx_id: int, payload: bytes, rx_id: int | None, timeout: float = 1.0
    ) -> list[Frame]:
        """Send one request; return every complete message heard.

        rx_id=None listens to any responder (used for OBD broadcast 0x7DF).
        """
        raise NotImplementedError

    def battery_voltage(self) -> float | None:
        return None

    def sleep(self, seconds: float) -> None:
        time.sleep(seconds)

    def describe(self) -> str:
        return self.__class__.__name__

    def close(self) -> None:
        pass


# Lines the ELM327 prints instead of data.
_ELM_NO_DATA = ("NO DATA", "STOPPED", "SEARCHING", "?")
_ELM_ERRORS = ("CAN ERROR", "BUS INIT", "BUS ERROR", "UNABLE TO CONNECT", "BUFFER FULL", "FB ERROR", "LV RESET", "ACT ALERT", "ERR")


class Elm327Transport(Transport):
    """ELM327-compatible adapter (OBDLink EX / SX / MX+, or a decent clone).

    `port` is anything pyserial's serial_for_url accepts:
      /dev/ttyUSB0, COM4, /dev/rfcomm0 (Bluetooth), socket://192.168.0.10:35000 (Wi-Fi).
    `serial_port` lets tests inject a fake serial object.
    """

    def __init__(
        self,
        port: str | None = None,
        baudrate: int = 115200,
        serial_port=None,
        extra_init: tuple[str, ...] = (),
        verbose: bool = False,
    ) -> None:
        if serial_port is None:
            if port is None:
                raise TransportError("no serial port given")
            try:
                import serial  # pyserial
            except ImportError as exc:  # pragma: no cover - depends on environment
                raise TransportError("pyserial is not installed: pip install pyserial") from exc
            try:
                serial_port = serial.serial_for_url(port, baudrate=baudrate, timeout=5)
            except Exception as exc:  # pragma: no cover - hardware path
                raise TransportError(f"could not open {port}: {exc}") from exc
        self._ser = serial_port
        self._verbose = verbose
        self._tx: int | None = None
        self._rx: int | None | str = "unset"
        self._st: int | None = None
        self.version = ""
        self._init(extra_init)

    # --- low level ---------------------------------------------------------
    def _command(self, cmd: str, timeout: float = 5.0) -> list[str]:
        self._ser.reset_input_buffer()
        self._ser.write((cmd + "\r").encode("ascii"))
        deadline = time.monotonic() + timeout
        buf = b""
        while not buf.endswith(b">"):
            chunk = self._ser.read_until(b">")
            buf += chunk
            if not chunk and time.monotonic() > deadline:
                raise TransportError(f"adapter did not answer {cmd!r} (got {buf!r})")
        text = buf[:-1].decode("ascii", errors="replace")
        lines = [ln.strip() for ln in text.replace("\n", "\r").split("\r")]
        lines = [ln for ln in lines if ln and ln != cmd]  # drop blank lines and echo
        if self._verbose:
            print(f"  >> {cmd}\n  << {lines}")
        return lines

    def _at(self, cmd: str) -> list[str]:
        lines = self._command(cmd)
        if lines and lines[-1] == "?":
            raise TransportError(f"adapter rejected {cmd!r}")
        return lines

    def _init(self, extra_init: tuple[str, ...]) -> None:
        reply = self._command("ATZ", timeout=5)  # full reset
        self.version = next((ln for ln in reply if "ELM" in ln or "STN" in ln), " ".join(reply))
        for cmd in (
            "ATE0",  # echo off
            "ATL0",  # no linefeeds
            "ATS1",  # spaces between bytes
            "ATH1",  # show CAN IDs, so we know who answered and can do ISO-TP ourselves
            "ATSP6",  # ISO 15765-4, 11-bit, 500 kbit/s (HS-CAN on pins 6/14)
            "ATCAF1",  # adapter adds the PCI byte to requests
            "ATFCSD300000",  # flow control: ClearToSend, no block limit, no gap
            "ATFCSM1",  # use our flow-control header + data
            *extra_init,
        ):
            self._at(cmd)

    def _configure(self, tx_id: int, rx_id: int | None, timeout: float) -> None:
        if tx_id != self._tx:
            self._at(f"ATSH{tx_id:03X}")
            # Flow control goes to the module's physical address.  For an OBD
            # broadcast (0x7DF) that is the engine ECU, 0x7E0 (ISO 15765-4).
            self._at(f"ATFCSH{0x7E0 if tx_id == 0x7DF else tx_id:03X}")
            self._tx = tx_id
        if rx_id != self._rx:
            self._at("ATAR" if rx_id is None else f"ATCRA{rx_id:03X}")
            self._rx = rx_id
        st = max(1, min(0xFF, int(timeout * 1000 / 4)))  # ELM timeout unit is 4 ms
        if st != self._st:
            self._at(f"ATST{st:02X}")
            self._st = st

    # --- Transport interface ----------------------------------------------
    def request(self, tx_id, payload, rx_id, timeout=1.0):
        if len(payload) > 7:
            raise TransportError("ELM327 can only send single-frame requests")
        self._configure(tx_id, rx_id, timeout)
        lines = self._command(payload.hex().upper(), timeout=timeout + 5)
        frames: list[Frame] = []
        for line in lines:
            upper = line.upper()
            if upper.startswith(_ELM_NO_DATA) or "<" in upper:  # e.g. "<RX ERROR"
                continue
            if upper.startswith(_ELM_ERRORS):
                raise TransportError(f"adapter reported {line!r}")
            parts = line.split()
            try:
                can_id = int(parts[0], 16)
                data = bytes(int(p, 16) for p in parts[1:])
            except (ValueError, IndexError):
                continue
            frames.append((can_id, data))
        return reassemble(frames)

    def battery_voltage(self):
        try:
            reply = self._command("ATRV")
        except TransportError:
            return None
        for line in reply:
            try:
                return float(line.upper().rstrip("V"))
            except ValueError:
                continue
        return None

    def describe(self):
        return f"ELM327-compatible adapter ({self.version})"

    def close(self):
        try:
            self._ser.close()
        except Exception:
            pass
