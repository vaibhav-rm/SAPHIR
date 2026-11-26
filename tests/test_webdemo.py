"""The packaged web demo: assets ship, the cert covers the LAN address, and
HTTPS serving works. Guards the laptop <-> phone install path."""
from __future__ import annotations

import base64
import ssl
import subprocess
import tempfile
import threading
import urllib.request

from cryptography import x509

from saphir.webdemo import WEB_DIR
from saphir.webdemo import server
from saphir.webdemo.server import (lan_ips, make_self_signed_cert, make_server,
                                    parse_ipconfig, setup_wsl_forward)


def test_assets_are_in_the_package():
    for name in ("index.html", "app.js", "session.js", "crypto.js", "link.js",
                 "style.css", "smoke-test.mjs", "wasm-test.mjs",
                 "vendor/ggwave.js"):
        assert (WEB_DIR / name).is_file(), name


def test_lan_ips_never_returns_loopback():
    for ip in lan_ips():
        assert not ip.startswith("127.")


IPCONFIG_WSL = """
Windows IP Configuration

Ethernet adapter vEthernet (WSL (Hyper-V firewall)):

   Connection-specific DNS Suffix  . :
   IPv4 Address. . . . . . . . . . . : 172.21.208.50
   Subnet Mask . . . . . . . . . . . : 255.255.240.0

Wireless LAN adapter Wi-Fi:

   Connection-specific DNS Suffix  . :
   IPv4 Address. . . . . . . . . . . : 192.168.1.42
   Subnet Mask . . . . . . . . . . . : 255.255.255.0
   Default Gateway . . . . . . . . . : 192.168.1.1
"""


def test_parse_ipconfig_prefers_real_lan_adapter():
    # The WSL vEthernet address must not be advertised; the Wi-Fi one must.
    assert parse_ipconfig(IPCONFIG_WSL) == ["192.168.1.42"]


def test_wsl_forward_generates_portproxy_and_firewall_script(monkeypatch):
    calls = {}

    def fake_run(args, **kwargs):
        calls["args"] = args
        return subprocess.CompletedProcess(args, 0)

    monkeypatch.setattr(server.subprocess, "run", fake_run)
    monkeypatch.setattr(server, "wsl_ip", lambda: "172.21.208.50")
    assert setup_wsl_forward(8443) is True

    launcher = calls["args"][-1]
    encoded = launcher.split("'-EncodedCommand','")[1].split("'")[0]
    script = base64.b64decode(encoded).decode("utf-16-le")
    assert "listenport=8443" in script
    assert "connectaddress=172.21.208.50" in script
    assert 'firewall add rule name="SAPHIR 8443"' in script
    assert "-Verb RunAs" in launcher


def test_certificate_covers_localhost_and_lan_addresses():
    with tempfile.TemporaryDirectory() as tmp:
        cert_path, key_path = make_self_signed_cert(["192.0.2.10"], tmp)
        assert cert_path.is_file() and key_path.is_file()
        cert = x509.load_pem_x509_certificate(cert_path.read_bytes())
        try:
            san = cert.extensions.get_extension_for_class(
                x509.SubjectAlternativeName).value
            values = set(san.get_values_for_type(x509.DNSName))
            values |= {str(v) for v in san.get_values_for_type(x509.IPAddress)}
        except x509.ExtensionNotFound:  # pragma: no cover - builder always adds it
            values = set()
        assert "192.0.2.10" in values
        assert "127.0.0.1" in values
        assert "localhost" in values


def test_https_server_serves_the_demo():
    with tempfile.TemporaryDirectory() as tmp:
        cert, key = make_self_signed_cert(["127.0.0.1"], tmp)
        httpd = make_server("127.0.0.1", 0, cert, key)
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        try:
            port = httpd.server_address[1]
            ctx = ssl._create_unverified_context()
            with urllib.request.urlopen(
                f"https://127.0.0.1:{port}/?role=caller", context=ctx,
                timeout=5,
            ) as resp:
                body = resp.read().decode()
            assert resp.status == 200
            assert "SAPHIR" in body
            assert "ggwave.js" in body
        finally:
            httpd.shutdown()
            httpd.server_close()
            thread.join(timeout=5)
