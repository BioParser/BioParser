"""Compose ACME / Let's Encrypt overlays: config hygiene and live Pebble E2E tests.

Config tests run anywhere the Docker CLI is installed. The live Pebble ACME tests build
docker/traefik-acme.Dockerfile and obtain real certificates via HTTP-01 and DNS-01 against
Let's Encrypt's Pebble test CA when BIOPARSER_TEST_COMPOSE_STACK=1 (enabled in GitHub CI).
"""

from __future__ import annotations

import base64
import hashlib
import http.client
import json
import os
import re
import shutil
import socket
import ssl
import subprocess
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]

pytestmark = [
    pytest.mark.compose,
    pytest.mark.skipif(shutil.which("docker") is None, reason="needs the Docker CLI"),
]

_STACK_TESTS = pytest.mark.skipif(
    os.environ.get("BIOPARSER_TEST_COMPOSE_STACK") != "1",
    reason="set BIOPARSER_TEST_COMPOSE_STACK=1 to run live Docker Compose + Pebble ACME tests",
)

_HTTP_TEST_DOMAIN = "bioparser-http.test"
_DNS_TEST_DOMAIN = "bioparser-dns.test"
_AUTH_USER = "acmeuser"
_AUTH_PASS = "acmepass-test-only"
_DNS_BRIDGE_USER = "bridgeuser"
_DNS_BRIDGE_PASS = "bridgepass-canary-secret"


def _compose_config(
    extra_files: list[str], extra_env: dict[str, str]
) -> subprocess.CompletedProcess[str]:
    cmd = [
        "docker",
        "compose",
        "--project-directory",
        str(ROOT),
        "--env-file",
        str(ROOT / ".env.example"),
        "-f",
        str(ROOT / "docker-compose.yml"),
        "-f",
        str(ROOT / "docker-compose.cpu.yml"),
        "-f",
        str(ROOT / "docker-compose.logging.yml"),
        "-f",
        str(ROOT / "docker-compose.traefik.yml"),
    ]
    for f in extra_files:
        cmd += ["-f", str(ROOT / f)]
    env = os.environ | {"TRAEFIK_USERS_FILE": "docker/traefik/users.example"} | extra_env
    return subprocess.run(
        [*cmd, "config", "--format", "json"], env=env, capture_output=True, text=True, check=False
    )


def test_http01_overlay_renders_cleanly_with_hardening_and_no_secret_env() -> None:
    res = _compose_config(
        ["docker-compose.traefik-acme.yml"],
        {"TRAEFIK_DOMAIN": "bioparser.example.com", "TRAEFIK_ACME_EMAIL": "ops@example.com"},
    )
    assert res.returncode == 0, res.stderr
    rendered: dict[str, Any] = json.loads(res.stdout)
    traefik = rendered["services"]["traefik"]
    assert traefik["user"] == "65534:65534"
    assert traefik["read_only"] is True
    assert traefik["cap_drop"] == ["ALL"]
    assert {s["source"] for s in traefik["secrets"]} == {"traefik_users"}
    targets = {int(p["target"]) for p in traefik["ports"]}
    assert targets == {80, 443}
    for var in traefik.get("environment") or {}:
        assert not re.search(r"PASSWORD|TOKEN|API_KEY|SECRET", var), var


def test_dns01_overlay_renders_cleanly_without_port_80_and_with_file_secrets(
    tmp_path: Path,
) -> None:
    dns_env = tmp_path / "dns.env"
    dns_env.write_text("CF_DNS_API_TOKEN_FILE=/run/secrets/acme-dns/cf_token\n", encoding="utf-8")
    res = _compose_config(
        ["docker-compose.traefik-acme-dns.yml"],
        {
            "TRAEFIK_DOMAIN": "bioparser.example.com",
            "TRAEFIK_ACME_EMAIL": "ops@example.com",
            "TRAEFIK_ACME_DNS_PROVIDER": "cloudflare",
            "TRAEFIK_ACME_DNS_ENV_FILE": str(dns_env),
        },
    )
    assert res.returncode == 0, res.stderr
    rendered: dict[str, Any] = json.loads(res.stdout)
    traefik = rendered["services"]["traefik"]
    assert traefik["user"] == "65534:65534"
    assert traefik["read_only"] is True
    assert traefik["cap_drop"] == ["ALL"]
    targets = {int(p["target"]) for p in traefik["ports"]}
    assert targets == {443}
    env = traefik["environment"]
    assert env["CF_DNS_API_TOKEN_FILE"] == "/run/secrets/acme-dns/cf_token"
    for var in env:
        if re.search(r"PASSWORD|TOKEN|API_KEY|SECRET", var):
            assert var.endswith(("_FILE", "_PATH")), var


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _generate_pebble_tls_files(cert_dir: Path) -> None:
    """Create a local CA + server certificate for Pebble's HTTPS ACME/management API."""
    ca_key = cert_dir / "ca.key"
    ca_pem = cert_dir / "ca.pem"
    srv_key = cert_dir / "pebble.key"
    srv_csr = cert_dir / "pebble.csr"
    srv_pem = cert_dir / "pebble.pem"
    ext = cert_dir / "ext.cnf"
    subprocess.run(
        [
            "openssl",
            "req",
            "-x509",
            "-newkey",
            "rsa:2048",
            "-nodes",
            "-days",
            "1",
            "-keyout",
            str(ca_key),
            "-out",
            str(ca_pem),
            "-subj",
            "/CN=PebbleTestCA",
            "-addext",
            "basicConstraints=critical,CA:TRUE",
            "-addext",
            "keyUsage=critical,keyCertSign,cRLSign",
        ],
        check=True,
        capture_output=True,
    )
    subprocess.run(
        [
            "openssl",
            "req",
            "-newkey",
            "rsa:2048",
            "-nodes",
            "-keyout",
            str(srv_key),
            "-out",
            str(srv_csr),
            "-subj",
            "/CN=pebble",
        ],
        check=True,
        capture_output=True,
    )
    ext.write_text("subjectAltName=DNS:pebble,DNS:localhost,IP:127.0.0.1\n", encoding="utf-8")
    subprocess.run(
        [
            "openssl",
            "x509",
            "-req",
            "-in",
            str(srv_csr),
            "-CA",
            str(ca_pem),
            "-CAkey",
            str(ca_key),
            "-CAcreateserial",
            "-out",
            str(srv_pem),
            "-days",
            "1",
            "-extfile",
            str(ext),
        ],
        check=True,
        capture_output=True,
    )
    for p in (ca_pem, srv_pem, srv_key):
        p.chmod(0o644)


def _tls_context(*, cafile: Path | None = None, cadata: str | None = None) -> ssl.SSLContext:
    ctx = ssl.create_default_context(
        cafile=str(cafile) if cafile is not None else None,
        cadata=cadata,
    )
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    return ctx


def _wait_pebble_root_ca(mgmt_port: int, ca_file: Path) -> str:
    ctx = _tls_context(cafile=ca_file)
    url = f"https://127.0.0.1:{mgmt_port}/roots/0"
    for _ in range(60):
        try:
            with urllib.request.urlopen(url, context=ctx, timeout=5) as resp:
                raw: bytes = resp.read()
                return raw.decode("utf-8")
        except (OSError, urllib.error.URLError, ssl.SSLError):
            time.sleep(0.5)
    raise AssertionError(f"Pebble management API not ready at {url}")


def _https_request(
    port: int,
    domain: str,
    path: str,
    ssl_ctx: ssl.SSLContext,
    headers: dict[str, str] | None = None,
) -> tuple[int, dict[str, str], str]:
    conn = http.client.HTTPSConnection("127.0.0.1", port, context=ssl_ctx, timeout=10)

    def _connect() -> None:
        raw = socket.create_connection(("127.0.0.1", port), timeout=10)
        conn.sock = ssl_ctx.wrap_socket(raw, server_hostname=domain)

    conn.connect = _connect  # type: ignore[method-assign]
    conn.request("GET", path, headers={"Host": domain, **(headers or {})})
    resp = conn.getresponse()
    body = resp.read().decode("utf-8", errors="replace")
    hdrs = {k.lower(): v for k, v in resp.getheaders()}
    conn.close()
    return resp.status, hdrs, body


def _wait_for_pebble_cert(
    port: int, domain: str, ssl_ctx: ssl.SSLContext, timeout_s: float = 45.0
) -> dict[str, Any]:
    deadline = time.monotonic() + timeout_s
    last_err: Exception | None = None
    while time.monotonic() < deadline:
        try:
            with (
                socket.create_connection(("127.0.0.1", port), timeout=5) as raw,
                ssl_ctx.wrap_socket(raw, server_hostname=domain) as tls,
            ):
                cert = tls.getpeercert()
                assert cert is not None
                return dict(cert)
        except (OSError, ssl.SSLError) as exc:
            last_err = exc
            time.sleep(0.5)
    raise AssertionError(
        f"Timed out waiting for Pebble-signed TLS cert on :{port} for {domain}: {last_err}"
    )


def _make_users_file(path: Path) -> None:
    digest = base64.b64encode(hashlib.sha1(_AUTH_PASS.encode()).digest()).decode()
    path.write_text(f"{_AUTH_USER}:{{SHA}}{digest}\n", encoding="utf-8")
    path.chmod(0o644)


def _write_test_harness_compose(
    path: Path,
    *,
    cert_dir: Path,
    pebble_cfg: Path,
    pebble_mgmt_port: int,
    chall_mgmt_port: int,
    dns_bridge: bool = False,
) -> None:
    """Compose harness defining a minimal `edge` network, Pebble CA, challtestsrv, and stub API."""
    api_script = (
        "import base64, http.server, json, threading, time, urllib.request\n"
        "class Api(http.server.BaseHTTPRequestHandler):\n"
        "    def do_GET(self):\n"
        "        self.send_response(200); self.send_header('Content-Type','application/json'); self.end_headers()\n"
        '        self.wfile.write(b\'{"status":"ok"}\')\n'
        "    def log_message(self, *a): pass\n"
        "threading.Thread(target=http.server.ThreadingHTTPServer(('0.0.0.0', 8080), Api).serve_forever, daemon=True).start()\n"
    )
    if dns_bridge:
        api_script += (
            f"WANT = 'Basic ' + base64.b64encode(b'{_DNS_BRIDGE_USER}:{_DNS_BRIDGE_PASS}').decode()\n"
            "class DnsBridge(http.server.BaseHTTPRequestHandler):\n"
            "    def do_POST(self):\n"
            "        if self.headers.get('Authorization','') != WANT:\n"
            "            self.send_response(401); self.end_headers(); return\n"
            "        body = json.loads(self.rfile.read(int(self.headers.get('Content-Length',0))))\n"
            "        ep = '/set-txt' if self.path.endswith('/present') else '/clear-txt'\n"
            "        payload = json.dumps({'host': body['fqdn'], 'value': body['value']}).encode()\n"
            "        req = urllib.request.Request('http://challtestsrv:8055' + ep, data=payload, headers={'Content-Type':'application/json'})\n"
            "        with urllib.request.urlopen(req, timeout=5) as r: r.read()\n"
            "        self.send_response(200); self.end_headers()\n"
            "    def log_message(self, *a): pass\n"
            "threading.Thread(target=http.server.ThreadingHTTPServer(('0.0.0.0', 8056), DnsBridge).serve_forever, daemon=True).start()\n"
        )
    api_script += "while True: time.sleep(60)\n"

    pebble_cfg.write_text(
        json.dumps(
            {
                "pebble": {
                    "listenAddress": "0.0.0.0:14000",
                    "managementListenAddress": "0.0.0.0:15000",
                    "certificate": "/certs/pebble.pem",
                    "privateKey": "/certs/pebble.key",
                    "httpPort": 80,
                    "tlsPort": 443,
                }
            }
        ),
        encoding="utf-8",
    )
    pebble_cfg.chmod(0o644)

    doc: dict[str, Any] = {
        "networks": {"edge": {}},
        "services": {
            "bioparser": {
                "image": "python:3.13-slim",
                "command": ["python3", "-c", api_script],
                "networks": ["edge"],
            },
            "challtestsrv": {
                "image": "ghcr.io/letsencrypt/pebble-challtestsrv:latest",
                "command": [
                    "-defaultIPv4",
                    "127.0.0.1",
                    "-defaultIPv6",
                    "",
                    "-dnsserver",
                    ":8053",
                    "-doh",
                    "",
                    "-http01",
                    "",
                    "-https01",
                    "",
                    "-tlsalpn01",
                    "",
                    "-management",
                    ":8055",
                ],
                "ports": [f"127.0.0.1:{chall_mgmt_port}:8055"],
                "networks": ["edge"],
            },
            "pebble": {
                "image": "ghcr.io/letsencrypt/pebble:latest",
                "command": [
                    "-config",
                    "/etc/pebble/pebble-config.json",
                    "-dnsserver",
                    "challtestsrv:8053",
                ],
                "environment": {"PEBBLE_VA_NOSLEEP": "1", "PEBBLE_VA_ALWAYS_VALID": "0"},
                "ports": [f"127.0.0.1:{pebble_mgmt_port}:15000"],
                "volumes": [
                    f"{pebble_cfg}:/etc/pebble/pebble-config.json:ro",
                    f"{cert_dir}:/certs:ro",
                ],
                "depends_on": ["challtestsrv"],
                "networks": ["edge"],
            },
            "traefik": {
                "environment": {"LEGO_CA_CERTIFICATES": "/certs/ca.pem"},
                "volumes": [f"{cert_dir}:/certs:ro"],
                "depends_on": ["bioparser", "pebble"],
            },
        },
    }
    path.write_text(yaml.safe_dump(doc), encoding="utf-8")


@_STACK_TESTS
@pytest.mark.timeout(300)
def test_compose_http01_issues_verified_cert_and_persists_across_restart(tmp_path: Path) -> None:
    """Real Docker Compose test of docker-compose.traefik.yml + docker-compose.traefik-acme.yml."""
    cert_dir = tmp_path / "certs"
    cert_dir.mkdir()
    _generate_pebble_tls_files(cert_dir)
    users_file = tmp_path / "users"
    _make_users_file(users_file)

    http_port = _free_port()
    https_port = _free_port()
    pebble_mgmt_port = _free_port()
    chall_mgmt_port = _free_port()
    harness = tmp_path / "docker-compose.pebble.yml"
    _write_test_harness_compose(
        harness,
        cert_dir=cert_dir,
        pebble_cfg=tmp_path / "pebble-config.json",
        pebble_mgmt_port=pebble_mgmt_port,
        chall_mgmt_port=chall_mgmt_port,
        dns_bridge=False,
    )
    project = f"bioparser-acme-http-{os.getpid()}"
    env = os.environ | {
        "TRAEFIK_BIND_ADDRESS": "127.0.0.1",
        "TRAEFIK_HTTP_PORT": str(http_port),
        "TRAEFIK_HTTPS_PORT": str(https_port),
        "TRAEFIK_USERS_FILE": str(users_file),
        "TRAEFIK_DOMAIN": _HTTP_TEST_DOMAIN,
        "TRAEFIK_ACME_EMAIL": "test@example.com",
        "TRAEFIK_ACME_CASERVER": "https://pebble:14000/dir",
        "TRAEFIK_LOG_LEVEL": "INFO",
    }
    base_cmd = [
        "docker",
        "compose",
        "-p",
        project,
        "--project-directory",
        str(ROOT),
        "-f",
        str(ROOT / "docker-compose.traefik.yml"),
        "-f",
        str(ROOT / "docker-compose.traefik-acme.yml"),
        "-f",
        str(harness),
    ]
    try:
        subprocess.run([*base_cmd, "up", "-d", "--build"], env=env, check=True)
        pebble_root_pem = _wait_pebble_root_ca(pebble_mgmt_port, cert_dir / "ca.pem")

        # Point challtestsrv A-record for bioparser-http.test -> traefik's edge IP.
        cid = subprocess.check_output(
            [*base_cmd, "ps", "-q", "traefik"], env=env, text=True
        ).strip()
        networks_json = subprocess.check_output(
            [
                "docker",
                "inspect",
                "-f",
                "{{json .NetworkSettings.Networks}}",
                cid,
            ],
            text=True,
        ).strip()
        networks = json.loads(networks_json)
        edge_ips = [
            net["IPAddress"]
            for net_name, net in networks.items()
            if (net_name == "edge" or net_name.endswith("_edge")) and net.get("IPAddress")
        ]
        assert len(edge_ips) == 1, networks
        traefik_ip = edge_ips[0]
        req = urllib.request.Request(
            f"http://127.0.0.1:{chall_mgmt_port}/add-a",
            data=json.dumps({"host": f"{_HTTP_TEST_DOMAIN}.", "addresses": [traefik_ip]}).encode(),
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=5) as r:
            r.read()
        # Restart traefik once DNS A record is registered so HTTP-01 completes immediately.
        subprocess.run([*base_cmd, "restart", "traefik"], env=env, check=True)

        pebble_ctx = _tls_context(cadata=pebble_root_pem)
        cert = _wait_for_pebble_cert(https_port, _HTTP_TEST_DOMAIN, pebble_ctx)
        assert ("DNS", _HTTP_TEST_DOMAIN) in cert["subjectAltName"]
        issuer = dict(x[0] for x in cert["issuer"])
        assert "Pebble Intermediate CA" in issuer["commonName"]

        # Verify acme.json permission (0600) and non-root owner (65534:65534) inside container.
        stat_out = subprocess.check_output(
            [
                *base_cmd,
                "exec",
                "-T",
                "traefik",
                "stat",
                "-c",
                "%a %u:%g",
                "/letsencrypt/acme.json",
            ],
            env=env,
            text=True,
        ).strip()
        assert stat_out == "600 65534:65534"

        # Plain HTTP redirects permanently (301) to HTTPS and never serves API/Basic Auth.
        conn = http.client.HTTPConnection("127.0.0.1", http_port, timeout=10)
        conn.request("GET", "/health", headers={"Host": _HTTP_TEST_DOMAIN})
        hresp = conn.getresponse()
        loc = hresp.getheader("Location")
        conn.close()
        assert hresp.status == 301
        assert loc is not None and loc.startswith(f"https://{_HTTP_TEST_DOMAIN}")

        # HTTPS enforces Basic Auth, proxies to bioparser:8080, and blocks encoded slashes.
        st, hdrs, _ = _https_request(https_port, _HTTP_TEST_DOMAIN, "/health", pebble_ctx)
        assert st == 401 and "basic" in hdrs.get("www-authenticate", "").lower()
        auth_hdr = "Basic " + base64.b64encode(f"{_AUTH_USER}:{_AUTH_PASS}".encode()).decode()
        st, _, body = _https_request(
            https_port, _HTTP_TEST_DOMAIN, "/health", pebble_ctx, {"Authorization": auth_hdr}
        )
        assert st == 200 and json.loads(body) == {"status": "ok"}
        st, _, _ = _https_request(
            https_port, _HTTP_TEST_DOMAIN, "/health%2Ftest", pebble_ctx, {"Authorization": auth_hdr}
        )
        assert st == 400

        # Certificate persists across container restart (same serial number reused from acme.json).
        serial_before = cert["serialNumber"]
        subprocess.run([*base_cmd, "restart", "traefik"], env=env, check=True)
        cert_after = _wait_for_pebble_cert(https_port, _HTTP_TEST_DOMAIN, pebble_ctx)
        assert cert_after["serialNumber"] == serial_before
    finally:
        subprocess.run([*base_cmd, "down", "--volumes", "--remove-orphans"], env=env, check=False)


@_STACK_TESTS
@pytest.mark.timeout(300)
def test_compose_dns01_issues_verified_cert_using_file_secrets_without_port_80(
    tmp_path: Path,
) -> None:
    """Real Docker Compose test of docker-compose.traefik.yml + docker-compose.traefik-acme-dns.yml."""
    cert_dir = tmp_path / "certs"
    cert_dir.mkdir()
    _generate_pebble_tls_files(cert_dir)
    users_file = tmp_path / "users"
    _make_users_file(users_file)

    dns_secrets_dir = tmp_path / "dns-secrets"
    dns_secrets_dir.mkdir()
    (dns_secrets_dir / "dns_user").write_text(_DNS_BRIDGE_USER, encoding="utf-8")
    (dns_secrets_dir / "dns_pass").write_text(_DNS_BRIDGE_PASS, encoding="utf-8")
    (dns_secrets_dir / "dns_user").chmod(0o644)
    (dns_secrets_dir / "dns_pass").chmod(0o644)

    dns_env = tmp_path / "dns.env"
    dns_env.write_text(
        "HTTPREQ_ENDPOINT=http://bioparser:8056\n"
        "HTTPREQ_USERNAME_FILE=/run/secrets/acme-dns/dns_user\n"
        "HTTPREQ_PASSWORD_FILE=/run/secrets/acme-dns/dns_pass\n",
        encoding="utf-8",
    )

    https_port = _free_port()
    pebble_mgmt_port = _free_port()
    chall_mgmt_port = _free_port()
    harness = tmp_path / "docker-compose.pebble-dns.yml"
    _write_test_harness_compose(
        harness,
        cert_dir=cert_dir,
        pebble_cfg=tmp_path / "pebble-config.json",
        pebble_mgmt_port=pebble_mgmt_port,
        chall_mgmt_port=chall_mgmt_port,
        dns_bridge=True,
    )
    project = f"bioparser-acme-dns-{os.getpid()}"
    env = os.environ | {
        "TRAEFIK_BIND_ADDRESS": "127.0.0.1",
        "TRAEFIK_HTTPS_PORT": str(https_port),
        "TRAEFIK_USERS_FILE": str(users_file),
        "TRAEFIK_DOMAIN": _DNS_TEST_DOMAIN,
        "TRAEFIK_ACME_EMAIL": "test@example.com",
        "TRAEFIK_ACME_CASERVER": "https://pebble:14000/dir",
        "TRAEFIK_ACME_DNS_PROVIDER": "httpreq",
        "TRAEFIK_ACME_DNS_ENV_FILE": str(dns_env),
        "TRAEFIK_ACME_DNS_SECRETS_DIR": str(dns_secrets_dir),
        "TRAEFIK_ACME_DNS_DISABLE_PROPAGATION_CHECKS": "true",
        "TRAEFIK_LOG_LEVEL": "INFO",
    }
    base_cmd = [
        "docker",
        "compose",
        "-p",
        project,
        "--project-directory",
        str(ROOT),
        "-f",
        str(ROOT / "docker-compose.traefik.yml"),
        "-f",
        str(ROOT / "docker-compose.traefik-acme-dns.yml"),
        "-f",
        str(harness),
    ]
    try:
        subprocess.run([*base_cmd, "up", "-d", "--build"], env=env, check=True)
        pebble_root_pem = _wait_pebble_root_ca(pebble_mgmt_port, cert_dir / "ca.pem")

        # Restart traefik once Pebble and the DNS bridge are up so DNS-01 runs cleanly.
        subprocess.run([*base_cmd, "restart", "traefik"], env=env, check=True)

        pebble_ctx = _tls_context(cadata=pebble_root_pem)
        cert = _wait_for_pebble_cert(https_port, _DNS_TEST_DOMAIN, pebble_ctx)
        assert ("DNS", _DNS_TEST_DOMAIN) in cert["subjectAltName"]
        issuer = dict(x[0] for x in cert["issuer"])
        assert "Pebble Intermediate CA" in issuer["commonName"]

        # Verify acme.json is 0600 owned by 65534:65534, port 80 is not published, and DNS password never leaked.
        cid = subprocess.check_output(
            [*base_cmd, "ps", "-q", "traefik"], env=env, text=True
        ).strip()
        inspected_raw = subprocess.check_output(["docker", "inspect", cid], text=True)
        assert _DNS_BRIDGE_PASS not in inspected_raw
        port_bindings = json.loads(inspected_raw)[0]["HostConfig"]["PortBindings"] or {}
        assert "80/tcp" not in port_bindings
        assert "443/tcp" in port_bindings
        stat_out = subprocess.check_output(
            [
                *base_cmd,
                "exec",
                "-T",
                "traefik",
                "stat",
                "-c",
                "%a %u:%g",
                "/letsencrypt/acme.json",
            ],
            env=env,
            text=True,
        ).strip()
        assert stat_out == "600 65534:65534"

        auth_hdr = "Basic " + base64.b64encode(f"{_AUTH_USER}:{_AUTH_PASS}".encode()).decode()
        st, _, body = _https_request(
            https_port, _DNS_TEST_DOMAIN, "/health", pebble_ctx, {"Authorization": auth_hdr}
        )
        assert st == 200 and json.loads(body) == {"status": "ok"}
    finally:
        subprocess.run([*base_cmd, "down", "--volumes", "--remove-orphans"], env=env, check=False)
