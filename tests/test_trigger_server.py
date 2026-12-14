"""Trigger endpoint: only valid bearer keys start a batch; nothing secret is logged."""
import logging
import sys
import threading
from pathlib import Path

import pytest
import requests

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

import trigger_server as ts

GSHEET_KEY = "g" * 40
N8N_KEY = "n" * 40


@pytest.fixture
def env_file(tmp_path):
    path = tmp_path / ".env"
    path.write_text(f"TRIGGER_API_KEYS=gsheet:{GSHEET_KEY},n8n:{N8N_KEY}\n", encoding="utf-8")
    return path


@pytest.fixture
def server(env_file):
    """Running server whose 'batch' just records that it ran."""
    ran = []
    release = threading.Event()
    release.set()

    def fake_batch():
        ran.append(True)
        release.wait(5)

    srv = ts.build_server(fake_batch, host="127.0.0.1", port=0, keys_fn=lambda: ts.load_keys(env_file))
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    yield base, ran, release, srv
    release.set()
    srv.shutdown()
    srv.server_close()


def _wait_idle(srv):
    for _ in range(200):
        if not srv.starter.running:
            return
        threading.Event().wait(0.01)


def test_no_credentials_is_401_and_does_not_run(server):
    base, ran, _, srv = server
    r = requests.post(base + "/run", timeout=5)
    assert r.status_code == 401
    assert r.headers["WWW-Authenticate"].startswith("Bearer")
    _wait_idle(srv)
    assert ran == []


@pytest.mark.parametrize("header", [
    "Bearer wrong-key-" + "x" * 30,
    "Bearer " + GSHEET_KEY[:-1],
    "Bearer " + GSHEET_KEY + "x",
])
def test_wrong_credentials_is_403_and_does_not_run(server, header):
    base, ran, _, srv = server
    r = requests.post(base + "/run", headers={"Authorization": header}, timeout=5)
    assert r.status_code == 403
    _wait_idle(srv)
    assert ran == []


@pytest.mark.parametrize("header", ["Basic " + GSHEET_KEY, GSHEET_KEY, "Bearer "])
def test_non_bearer_schemes_are_401(server, header):
    base, ran, _, _ = server
    r = requests.post(base + "/run", headers={"Authorization": header}, timeout=5)
    assert r.status_code == 401
    assert ran == []


@pytest.mark.parametrize("key", [GSHEET_KEY, N8N_KEY])
def test_valid_key_starts_batch(server, key):
    base, ran, _, srv = server
    r = requests.post(base + "/run", headers={"Authorization": "Bearer " + key}, json={}, timeout=5)
    assert r.status_code == 202
    body = r.json()
    assert body["status"] == "started" and body["run_id"].startswith("trg_")
    _wait_idle(srv)
    assert ran == [True]


def test_key_in_query_string_is_rejected(server):
    base, ran, _, _ = server
    r = requests.post(base + "/run?key=" + GSHEET_KEY, headers={"Authorization": "Bearer " + GSHEET_KEY}, timeout=5)
    assert r.status_code == 400
    assert ran == []


def test_plain_http_through_proxy_is_refused(server):
    base, ran, _, _ = server
    r = requests.post(base + "/run", headers={"Authorization": "Bearer " + GSHEET_KEY, "X-Forwarded-Proto": "http"},
                      timeout=5)
    assert r.status_code == 403
    assert ran == []


def test_second_trigger_while_running_is_409(server):
    base, ran, release, srv = server
    release.clear()
    auth = {"Authorization": "Bearer " + GSHEET_KEY}
    assert requests.post(base + "/run", headers=auth, timeout=5).status_code == 202
    assert requests.post(base + "/run", headers=auth, timeout=5).status_code == 409
    release.set()
    _wait_idle(srv)
    assert ran == [True]


def test_revoking_a_key_takes_effect_without_restart(server, env_file):
    base, ran, _, srv = server
    env_file.write_text(f"TRIGGER_API_KEYS=n8n:{N8N_KEY}\n", encoding="utf-8")
    r = requests.post(base + "/run", headers={"Authorization": "Bearer " + GSHEET_KEY}, timeout=5)
    assert r.status_code == 403
    assert ran == []
    r = requests.post(base + "/run", headers={"Authorization": "Bearer " + N8N_KEY}, timeout=5)
    assert r.status_code == 202
    _wait_idle(srv)


def test_get_and_unknown_paths(server):
    base, ran, _, _ = server
    assert requests.get(base + "/health", timeout=5).status_code == 200
    assert requests.get(base + "/run", timeout=5).status_code == 405
    assert requests.post(base + "/other", headers={"Authorization": "Bearer " + GSHEET_KEY}, timeout=5).status_code == 404
    assert ran == []


def test_secrets_never_reach_the_log(server, caplog):
    base, _, _, srv = server
    caplog.set_level(logging.INFO, logger="trigger-server")
    requests.post(base + "/run", headers={"Authorization": "Bearer " + GSHEET_KEY}, timeout=5)
    requests.post(base + "/run", headers={"Authorization": "Bearer " + "z" * 40}, timeout=5)
    requests.post(base + "/run?token=" + N8N_KEY, timeout=5)
    _wait_idle(srv)
    text = caplog.text
    assert GSHEET_KEY not in text and N8N_KEY not in text and "z" * 40 not in text
    assert "gsheet" in text  # the label identifies the caller instead


def test_short_keys_are_ignored():
    keys = ts.parse_keys("weak:short,good:" + "a" * 32 + "," + "b" * 40)
    assert [k.label for k in keys] == ["good", "key3"]


def test_env_file_wins_over_environment(tmp_path, monkeypatch):
    monkeypatch.setenv("TRIGGER_API_KEYS", "env:" + "e" * 40)
    path = tmp_path / ".env"
    path.write_text('TRIGGER_API_KEYS="file:' + "f" * 40 + '"\n', encoding="utf-8")
    assert [k.label for k in ts.load_keys(path)] == ["file"]
    assert [k.label for k in ts.load_keys(tmp_path / "missing.env")] == ["env"]


def test_refuses_to_start_without_keys_or_on_public_plain_http():
    with pytest.raises(SystemExit):
        ts.build_server(lambda: None, port=0, keys_fn=lambda: [])
    with pytest.raises(SystemExit, match="plain HTTP"):
        ts.build_server(lambda: None, host="0.0.0.0", port=0, keys_fn=lambda: ts.parse_keys("a:" + "a" * 40))


def test_behind_proxy_listens_on_the_container_network_but_needs_https_from_the_proxy(env_file):
    import http.client
    import threading

    ran = []
    srv = ts.build_server(lambda: ran.append(1), host="0.0.0.0", port=0, behind_proxy=True,
                          keys_fn=lambda: ts.load_keys(env_file))
    threading.Thread(target=srv.serve_forever, daemon=True).start()

    try:
        def post(headers):
            conn = http.client.HTTPConnection("127.0.0.1", srv.server_address[1], timeout=5)
            conn.request("POST", "/run", headers={"Authorization": f"Bearer {GSHEET_KEY}", **headers})
            return conn.getresponse().status

        assert post({}) == 403                                   # straight to the port: refused
        assert post({"X-Forwarded-Proto": "http"}) == 403
        assert post({"X-Forwarded-Proto": "https"}) == 202       # through the HTTPS proxy
    finally:
        srv.shutdown()
        srv.server_close()


def test_apps_script_columns_match_the_sheet():
    """deploy/apps-script/Code.gs finds requests by column position: it must follow MAIN_COLUMNS."""
    import re

    from sheets_client import COLUMNS

    src = (Path(__file__).resolve().parent.parent / "deploy" / "apps-script" / "Code.gs").read_text(encoding="utf-8")
    col = dict(re.findall(r"(\w+): (\d+)", re.search(r"var COL = \{([^}]*)\}", src).group(1)))
    assert col and {k: int(v) for k, v in col.items()} == {k: COLUMNS[k] + 1 for k in col}


# -- silent and idle connections (issue #24) ---------------------------------------
import shutil  # noqa: E402
import socket  # noqa: E402
import subprocess  # noqa: E402
import time  # noqa: E402


@pytest.fixture
def tls_files(tmp_path):
    """A throwaway self-signed certificate for 127.0.0.1."""
    openssl = shutil.which("openssl")
    if not openssl:
        pytest.skip("openssl is not installed")
    cert, key = tmp_path / "cert.pem", tmp_path / "key.pem"
    subprocess.run(
        [openssl, "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
         "-keyout", str(key), "-out", str(cert), "-subj", "/CN=127.0.0.1",
         "-addext", "subjectAltName=IP:127.0.0.1"],
        check=True, capture_output=True,
    )
    return cert, key


def _start(srv):
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv.server_address[1]


def _closed_within(sock, seconds):
    """True when the server closes the connection within `seconds`."""
    sock.settimeout(seconds)
    try:
        return sock.recv(1) == b""
    except ConnectionResetError:
        return True
    except socket.timeout:
        return False


def test_silent_tcp_client_does_not_block_tls_requests(env_file, tls_files):
    cert, key = tls_files
    srv = ts.build_server(lambda: None, host="127.0.0.1", port=0, tls_cert=str(cert), tls_key=str(key),
                          keys_fn=lambda: ts.load_keys(env_file))
    port = _start(srv)
    silent = socket.create_connection(("127.0.0.1", port))  # connects, never sends a ClientHello
    try:
        time.sleep(0.2)  # let the server accept it first
        resp = requests.post(f"https://127.0.0.1:{port}/run", headers={"Authorization": f"Bearer {GSHEET_KEY}"},
                             verify=str(cert), timeout=5)
        assert resp.status_code == 202
    finally:
        silent.close()
        srv.shutdown()
        srv.server_close()


def test_silent_tls_client_is_dropped_after_the_handshake_timeout(env_file, tls_files, monkeypatch):
    monkeypatch.setattr(ts, "HANDSHAKE_TIMEOUT_SECONDS", 0.3)
    cert, key = tls_files
    srv = ts.build_server(lambda: None, host="127.0.0.1", port=0, tls_cert=str(cert), tls_key=str(key),
                          keys_fn=lambda: ts.load_keys(env_file))
    port = _start(srv)
    silent = socket.create_connection(("127.0.0.1", port))
    try:
        assert _closed_within(silent, 5)
    finally:
        silent.close()
        srv.shutdown()
        srv.server_close()


def test_idle_connection_is_closed_after_the_request_timeout(env_file, monkeypatch):
    monkeypatch.setattr(ts, "REQUEST_TIMEOUT_SECONDS", 0.3)
    srv = ts.build_server(lambda: None, host="127.0.0.1", port=0, keys_fn=lambda: ts.load_keys(env_file))
    port = _start(srv)
    idle = socket.create_connection(("127.0.0.1", port))  # sends no request line
    try:
        assert _closed_within(idle, 5)
        assert requests.get(f"http://127.0.0.1:{port}/health", timeout=5).status_code == 200
    finally:
        idle.close()
        srv.shutdown()
        srv.server_close()


def test_handler_has_a_socket_timeout(env_file):
    handler = ts.make_handler(ts.BatchStarter(lambda: None), lambda: ts.load_keys(env_file), direct_tls=False)
    assert handler.timeout == ts.REQUEST_TIMEOUT_SECONDS == 10.0


# -- where keys come from (issue #26) ------------------------------------------------
def test_unreadable_env_file_falls_back_to_the_environment(tmp_path, monkeypatch, caplog):
    env = tmp_path / ".env"
    env.write_text(f"TRIGGER_API_KEYS=gsheet:{GSHEET_KEY}\n", encoding="utf-8")
    monkeypatch.setenv("TRIGGER_API_KEYS", f"n8n:{N8N_KEY}")
    real_read = Path.read_text

    def denied(self, *a, **k):
        if self == env:
            raise PermissionError("denied")
        return real_read(self, *a, **k)

    monkeypatch.setattr(Path, "read_text", denied)
    with caplog.at_level(logging.WARNING, logger="trigger-server"):
        assert [k.label for k in ts.load_keys(env)] == ["n8n"]
    assert "Cannot read" in caplog.text and N8N_KEY not in caplog.text


def test_keys_source_says_whether_a_key_change_needs_a_restart(tmp_path, monkeypatch):
    env = tmp_path / ".env"
    env.write_text(f"TRIGGER_API_KEYS=gsheet:{GSHEET_KEY}\n", encoding="utf-8")
    assert "no restart" in ts.keys_source(env)
    assert "docker compose up -d" in ts.keys_source(tmp_path / "missing.env")   # Docker: no .env in the image


# -- issue #33 --------------------------------------------------------------------
def _raw_post(base, content_length):
    """A POST /run with a valid key and the given Content-Length header, as raw HTTP."""
    port = int(base.rsplit(":", 1)[1])
    with socket.create_connection(("127.0.0.1", port), timeout=5) as sock:
        sock.sendall((f"POST /run HTTP/1.1\r\nHost: x\r\nAuthorization: Bearer {GSHEET_KEY}\r\n"
                      f"Content-Length: {content_length}\r\nConnection: close\r\n\r\n").encode())
        data = b""
        while chunk := sock.recv(4096):
            data += chunk
    return int(data.split(b" ", 2)[1])


@pytest.mark.parametrize("value", ["abc", "-5", "1e3", "5, 5"])
def test_a_malformed_content_length_is_400_and_does_not_run(server, value):
    base, ran, _, _ = server
    assert _raw_post(base, value) == 400
    assert ran == []


def test_a_body_over_the_limit_is_still_413(server):
    base, ran, _, _ = server
    assert _raw_post(base, str(ts.MAX_BODY_BYTES + 1)) == 413
    assert ran == []


def test_connections_past_the_cap_are_closed_and_the_server_recovers(env_file, monkeypatch):
    monkeypatch.setattr(ts, "MAX_CONCURRENT_CONNECTIONS", 2)
    monkeypatch.setattr(ts, "REQUEST_TIMEOUT_SECONDS", 2.0)
    srv = ts.build_server(lambda: None, host="127.0.0.1", port=0, keys_fn=lambda: ts.load_keys(env_file))
    port = _start(srv)
    held = [socket.create_connection(("127.0.0.1", port)) for _ in range(2)]   # take both slots
    try:
        time.sleep(0.3)
        extra = socket.create_connection(("127.0.0.1", port))
        try:
            assert _closed_within(extra, 1), "a connection past the cap is closed at once"
        finally:
            extra.close()
        assert threading.active_count() < 50
    finally:
        for sock in held:
            sock.close()
    for _ in range(50):   # the slots come back when the held connections end
        try:
            if requests.get(f"http://127.0.0.1:{port}/health", timeout=2).status_code == 200:
                break
        except requests.RequestException:
            time.sleep(0.1)
    else:
        raise AssertionError("the server did not recover after the held connections closed")
    srv.shutdown()
    srv.server_close()
