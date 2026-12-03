import pytest

from fpace_diag.cli import main
from fpace_diag.diagnose import analyse, run_diagnosis, scan
from fpace_diag.dtc import Dtc, decode_code, encode_code, parse_dtc_records
from fpace_diag.fix import SafetyError, preflight, run_fix
from fpace_diag.isotp import reassemble, segment
from fpace_diag.simulator import FakeElmSerial, SimulatedVehicle
from fpace_diag.transport import Elm327Transport, TransportError
from fpace_diag.uds import NegativeResponse, UdsClient
from fpace_diag.vehicle import Module, discover_modules, identify, model_year


def elm(scenario: str):
    car = SimulatedVehicle(scenario)
    t = Elm327Transport(serial_port=FakeElmSerial(car))
    t.sleep = car.sleep
    return t, car


# --- codes -------------------------------------------------------------------
@pytest.mark.parametrize(
    "raw, code",
    [((0xC1, 0x55), "U0155"), ((0x01, 0x00), "P0100"), ((0x9D, 0x10), "B1D10"), ((0x40, 0x01), "C0001"), ((0xF0, 0x03), "U3003")],
)
def test_decode_code(raw, code):
    assert decode_code(*raw) == code


def test_encode_round_trip():
    for text in ("U0155-87", "B1D10-96", "P0420-00", "C1234-1C", "U3003-16"):
        d = Dtc(encode_code(text), 0x09)
        assert d.full == text


def test_dtc_status_and_text():
    d = Dtc(encode_code("U0184-87"), 0x2F)
    assert d.active and d.confirmed and d.state == "ACTIVE"
    assert d.ftb_text == "Missing message"
    assert Dtc(encode_code("U0184-87"), 0x28).state == "stored"
    assert "testFailed" in d.status_flags()


def test_parse_records_skips_padding_and_truncation():
    data = bytes([0xC1, 0x55, 0x87, 0x28, 0, 0, 0, 0, 0x9D, 0x10, 0x96, 0x2F, 0x12])
    assert [d.full for d in parse_dtc_records(data)] == ["U0155-87", "B1D10-96"]


# --- ISO-TP ------------------------------------------------------------------
def test_isotp_round_trip_and_interleaving():
    a, b = bytes(range(30)), b"\x7e\x00"
    frames = [(0x7BB, f) for f in segment(a)]
    frames.insert(1, (0x728, segment(b)[0]))  # another module answers mid-message
    assert reassemble(frames) == [(0x728, b), (0x7BB, a)]


def test_isotp_drops_message_with_missing_frame():
    frames = [(0x7BB, f) for f in segment(bytes(30))]
    del frames[2]
    assert reassemble(frames) == []


# --- ELM327 parsing ------------------------------------------------------------
class ScriptedSerial:
    """Replays canned adapter output, as captured from real ELM327 chips."""

    def __init__(self, replies):
        self.replies, self.buffer = dict(replies), b""

    def reset_input_buffer(self):
        self.buffer = b""

    def write(self, data):
        cmd = data.decode().strip()
        self.buffer += (self.replies.get(cmd, "OK") + "\r\r>").encode()

    def read_until(self, terminator=b">"):
        chunk, self.buffer = self.buffer, b""
        return chunk

    def close(self):
        pass


def test_elm_parses_noise_lines_and_multiframe():
    ser = ScriptedSerial({
        "ATZ": "\r\rELM327 v1.5",
        "1902AF": "SEARCHING...\r7BB 10 0B 59 02 FF 9D 10 96\r7BB 21 2F C1 55 87 28 AA AA\r7BB 03 7F 22 31 <RX ERROR",
        "3E00": "NO DATA",
        "ATRV": "12.4V",
    })
    t = Elm327Transport(serial_port=ser)
    assert t.request(0x7B3, b"\x19\x02\xaf", 0x7BB) == [(0x7BB, bytes.fromhex("5902FF9D10962FC1558728"))]
    assert t.request(0x7B3, b"\x3e\x00", 0x7BB) == []
    assert t.battery_voltage() == 12.4


def test_elm_flow_control_targets_physical_address():
    t, car = elm("healthy")
    ser = t._ser
    t.request(0x7DF, b"\x09\x02", None)
    t.request(0x7B3, b"\x3e\x00", 0x7BB)
    assert "ATFCSH7E0" in ser.sent and "ATFCSH7B3" in ser.sent and "ATFCSH7DF" not in ser.sent


def test_elm_bus_error_raises():
    t = Elm327Transport(serial_port=ScriptedSerial({"ATZ": "ELM327 v1.5", "3E00": "CAN ERROR"}))
    with pytest.raises(TransportError):
        t.request(0x7B3, b"\x3e\x00", 0x7BB)


# --- UDS -----------------------------------------------------------------------
class PendingThenAnswer:
    def __init__(self):
        self.calls = 0

    def request(self, tx, payload, rx, timeout=1.0):
        self.calls += 1
        return [(rx, b"\x7f\x19\x78")] if self.calls == 1 else [(rx, b"\x59\x02\xff")]

    def sleep(self, s):
        pass


def test_uds_waits_out_response_pending():
    t = PendingThenAnswer()
    assert UdsClient(t, 0x7B3).read_dtcs() == []
    assert t.calls == 2


def test_uds_negative_response():
    t, _ = elm("healthy")
    with pytest.raises(NegativeResponse) as exc:
        UdsClient(t, 0x7B3).read_did(0x1234)
    assert exc.value.nrc == 0x31


# --- vehicle discovery -----------------------------------------------------
def test_discovery_finds_modules_and_infotainment():
    t, _ = elm("software-crash")
    mods = discover_modules(t)
    assert [m.tx_id for m in mods] == [0x720, 0x726, 0x760, 0x7B3, 0x7E0]
    for m in mods:
        identify(t, m)
    assert [m.tx_id for m in mods if m.infotainment] == [0x7B3]


def test_model_year_from_vin():
    assert model_year("SIMFPACE0J0000001") == 2018
    assert model_year("short") is None


# --- diagnosis --------------------------------------------------------------
def titles(d):
    return " | ".join(f.title for f in d.findings)


def test_diagnosis_software_crash():
    t, _ = elm("software-crash")
    d = run_diagnosis(t)
    assert d.year == 2018 and d.system == "InControl Touch Pro"
    assert d.reboot_target.tx_id == 0x7B3 and d.reboot_recommended
    assert "Fault inside the module" in titles(d)
    assert "lost contact with the infotainment" in titles(d)
    assert any("H419" in f.detail for f in d.findings)


def test_diagnosis_flat_battery_puts_battery_first():
    t, _ = elm("flat-battery")
    d = run_diagnosis(t)
    assert d.findings[0].title.startswith("Battery low")
    assert d.plan[0].startswith("Check the 12 V battery")


def test_diagnosis_dead_unit():
    t, _ = elm("dead-unit")
    d = run_diagnosis(t)
    assert d.reboot_target is None
    assert "No infotainment controller found" in titles(d)
    assert "lost contact with the infotainment" in titles(d)


def test_diagnosis_pivi_doip_note():
    d = analyse([], 12.6, 0, "SIMFPACE0N0000000")  # 2022
    assert d.system == "Pivi Pro"
    assert any("DoIP" in f.detail for f in d.findings)


# --- fix ----------------------------------------------------------------------
def imc(t):
    m = Module(0x7B3, 0x7BB)
    identify(t, m)
    return m


def test_fix_clears_software_crash():
    t, car = elm("software-crash")
    res = run_fix(t, imc(t), say=lambda _: None)
    assert res.came_back and res.cleared
    assert [d.full for d in res.before] == ["B1D10-96", "U0155-87"]
    assert res.after == []
    assert "software crash" in res.verdict
    # only the infotainment module was touched
    assert car.modules[0x720].dtcs


def test_fix_reports_faults_that_come_back():
    t, _ = elm("needs-update")
    res = run_fix(t, imc(t), say=lambda _: None)
    assert [d.full for d in res.after] == ["B1D20-55"]
    assert "came straight back" in res.verdict
    assert any("dealer equipment" in s for s in res.next_steps)


def test_fix_module_never_returns():
    t, car = elm("healthy")
    car.modules[0x7B3].dead_after_reset = True
    res = run_fix(t, imc(t), boot_timeout=20, say=lambda _: None)
    assert not res.came_back
    assert "not come back" in res.verdict


def test_preflight_rules():
    t, car = elm("flat-battery")
    assert any("11.6 V" in p for p in preflight(t, imc(t)))
    with pytest.raises(SafetyError):
        preflight(t, Module(0x7E0, 0x7E8))
    car.speed = 30
    with pytest.raises(SafetyError):
        preflight(t, imc(t))


def test_preflight_flags_unidentified_module():
    t, _ = elm("healthy")
    m = Module(0x720, 0x728)
    identify(t, m)
    assert any("not identified" in p for p in preflight(t, m))


# --- command line ----------------------------------------------------------
def test_cli_end_to_end(tmp_path, capsys):
    assert main(["fix", "--simulate", "software-crash", "--yes", "--report-dir", str(tmp_path)]) == 0
    out = capsys.readouterr().out
    assert "no faults came back" in out
    reports = sorted(p.suffix for p in tmp_path.iterdir())
    assert reports == [".json", ".md"]


def test_cli_refuses_engine_ecu(tmp_path):
    assert main(["fix", "--simulate", "healthy", "--yes", "--module", "7E0", "--report-dir", str(tmp_path)]) == 2


def test_cli_blocks_flat_battery_without_force(tmp_path):
    assert main(["fix", "--simulate", "flat-battery", "--yes", "--report-dir", str(tmp_path)]) == 2
