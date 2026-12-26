import http.client
import json
import sys
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import dashboard  # noqa: E402
from consult_stream import Consult  # noqa: E402
from fake_ecu import FakeEcu  # noqa: E402


@pytest.fixture
def ecu():
    with FakeEcu() as fake:
        yield fake


def test_reconnects_to_an_already_initialised_ecu(ecu):
    # A second session gets 00 instead of 10 to the handshake and must still work.
    for _ in range(2):
        c = Consult(ecu.port)
        c.handshake()
        assert c.ecu_info()[-5:] == b"93F00"
        c.close()


def test_stream_decodes_real_scan_values(ecu):
    c = Consult(ecu.port)
    c.handshake()
    regs = [0x00, 0x01, 0x08, 0x0C, 0x16]
    frame = next(c.stream(regs))
    c.close()
    values = {p[0]: p[3] for p in dashboard.PARAMS}
    # Expected from the Consult scaling: 78 x 12.5 rpm, 110 - 50 C, 177 x 0.08 V, 110 - 90 deg.
    assert values["rpm"](frame[0:2]) == 975
    assert values["coolant"](frame[2:3]) == 60
    assert values["battery"](frame[3:4]) == pytest.approx(14.16)
    assert values["timing"](frame[4:5]) == 20


def test_unsupported_register_is_dropped_and_ecu_keeps_working(ecu):
    c = Consult(ecu.port)
    c.handshake()
    assert not c.probe([0x29])  # boost sensor: not on this ECU
    assert c.probe([0x08])
    assert len(next(c.stream([0x08, 0x0C]))) == 2
    c.close()


@pytest.fixture
def server(tmp_path):
    live = dashboard.Live()
    live.log = dashboard.SessionLog(tmp_path)
    srv = ThreadingHTTPServer(("127.0.0.1", 0),
                              dashboard.make_handler(live, dashboard.Controller(live, None)))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield srv.server_address[1]
    srv.shutdown()


def request(port, method, path, body=None, headers=None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    conn.request(method, path, body=json.dumps(body) if body is not None else None,
                 headers=headers or {})
    status = conn.getresponse().status
    conn.close()
    return status


def test_other_websites_cannot_control_or_read_the_dashboard(server):
    own = {"Host": f"localhost:{server}", "Origin": f"http://localhost:{server}"}
    assert request(server, "POST", "/api/connect", {"port": "demo"},
                   {**own, "Origin": "https://evil.example"}) == 403  # CSRF
    assert request(server, "GET", "/api/sessions", headers={"Host": "evil.example"}) == 403  # rebinding
    assert request(server, "POST", "/api/connect", {"port": "/etc/passwd"}, own) == 400
    assert request(server, "POST", "/api/connect", {"port": "demo"}, own) == 200
    assert request(server, "POST", "/api/disconnect", {}, own) == 200
