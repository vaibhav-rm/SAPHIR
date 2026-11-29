"""One-command LAN server for the SAPHIR laptop <-> phone demo.

A phone will not grant microphone access to a plain-HTTP page on a LAN IP:
``getUserMedia`` requires a secure context. This launcher mints a throwaway
self-signed certificate for the machine's LAN address, serves the browser demo
over HTTPS, and prints the two role URLs plus QR codes so the phone can join
without typing an IP.

    saphir-web                      # caller on laptop, receptionist on phone
    saphir-web --open               # also open the caller role locally
    saphir-web --http --port 8080   # no TLS (single-device / localhost only)
    saphir-web --cert c.pem --key k.pem   # use mkcert / your own certificate

Both devices must be on the same network. Tones travel through the air; the
network is only used to load the page.

WSL note: WSL2's default NAT network gives the distro an address the phone
cannot reach. The launcher then advertises the Windows host's LAN address and
can create the required Windows port forward with ``--wsl-forward`` (one UAC
prompt). WSL "mirrored" networking needs no forwarding.
"""
from __future__ import annotations

import argparse
import base64
import io
import ipaddress
import os
import re
import shutil
import socket
import ssl
import subprocess
import sys
import tempfile
import webbrowser
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from . import WEB_DIR

DEFAULT_PORT = 8443


# ---- network + certificate -------------------------------------------------
def lan_ips() -> list[str]:
    """Best-effort list of this machine's non-loopback IPv4 addresses.

    The default-route address comes first: on a machine with Docker or VMs it
    is the one a phone on the same Wi-Fi can actually reach.
    """
    found: list[str] = []

    def add(ip: str) -> None:
        try:
            addr = ipaddress.IPv4Address(ip)
        except ValueError:
            return
        if addr.is_loopback or addr.is_link_local or addr.is_unspecified:
            return
        if str(addr) not in found:
            found.append(str(addr))

    # No packets are sent: connecting a UDP socket only selects a route.
    for probe in ("8.8.8.8", "1.1.1.1"):
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
                s.connect((probe, 80))
                add(s.getsockname()[0])
            break
        except OSError:
            continue
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            add(info[4][0])
    except OSError:
        pass
    return found


def is_wsl() -> bool:
    """True when running inside Windows Subsystem for Linux."""
    if "WSL_DISTRO_NAME" in os.environ:
        return True
    try:
        with open("/proc/version", encoding="utf-8", errors="replace") as f:
            return "microsoft" in f.read().lower()
    except OSError:
        return False


_WINDOWS_VIRTUAL = re.compile("wsl|vethernet|hyper-v|docker|vmware|virtualbox|loopback",
                              re.IGNORECASE)


def _usable_ips(ips: list[str]) -> list[str]:
    out = []
    for ip in ips:
        try:
            addr = ipaddress.IPv4Address(ip)
        except ValueError:
            continue
        if addr.is_loopback or addr.is_link_local or addr.is_unspecified:
            continue
        if not addr.is_private and not addr.is_global:
            continue
        if str(addr) not in out:
            out.append(str(addr))
    return out


def parse_ipconfig(text: str) -> list[str]:
    """Pull LAN IPv4s out of `ipconfig.exe` output, skipping virtual adapters.

    Adapter headers are unindented and end with a colon; the IPv4 label is
    matched loosely so non-English Windows locales still work.
    """
    found: list[str] = []
    skip_adapter = False
    for line in text.splitlines():
        stripped = line.strip()
        if line and not line[0].isspace() and stripped.endswith(":"):
            skip_adapter = bool(_WINDOWS_VIRTUAL.search(stripped))
            continue
        if skip_adapter:
            continue
        m = re.search(r"IPv4[^:]*:\s*(\d+\.\d+\.\d+\.\d+)", stripped)
        if m:
            for ip in _usable_ips([m.group(1)]):
                if ip not in found:
                    found.append(ip)
    return found


def windows_host_ips() -> list[str]:
    """LAN IPv4 addresses of the Windows host, as seen from WSL.

    WSL2 NAT gives the distro its own 172.x address; a phone can only reach the
    Windows host's real LAN address. We ask Windows directly (PowerShell first,
    then `ipconfig.exe`) and skip virtual/WSL adapters.
    """
    usable = _usable_ips

    ps = (
        "Get-NetIPAddress -AddressFamily IPv4 | "
        "Where-Object { $_.AddressState -eq 'Preferred' -and "
        "$_.IPAddress -notlike '127.*' -and "
        "$_.IPAddress -notlike '169.254.*' -and "
        "$_.InterfaceAlias -notmatch 'Loopback|WSL|vEthernet|Docker|Hyper-V|VMware|VirtualBox' } | "
        "Sort-Object InterfaceMetric | Select-Object -ExpandProperty IPAddress"
    )
    try:
        proc = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", ps],
            capture_output=True, text=True, timeout=8,
        )
        found = usable([line.strip() for line in proc.stdout.splitlines()
                        if line.strip()])
        if found:
            return found
    except (OSError, subprocess.SubprocessError):
        pass

    try:
        proc = subprocess.run(["ipconfig.exe"], capture_output=True, text=True,
                              timeout=8)
    except (OSError, subprocess.SubprocessError):
        return []
    return parse_ipconfig(proc.stdout)


def wsl_ip() -> str | None:
    """The address Windows must forward to (the WSL2 NAT address)."""
    ips = lan_ips()
    return ips[0] if ips else None


def port_reachable(host: str, port: int, timeout: float = 0.6) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def setup_wsl_forward(port: int) -> bool:
    """Create the Windows port forward + firewall rule via one UAC prompt.

    Returns True when the elevated script exits successfully. The WSL address
    changes across reboots, so this must be re-run after a restart (or use
    ``networkingMode=mirrored`` in `.wslconfig`, which needs no forwarding).
    """
    target = wsl_ip()
    if not target:
        print("saphir-web: no WSL address found to forward to", file=sys.stderr)
        return False
    script = (
        f'netsh interface portproxy delete v4tov4 listenaddress=0.0.0.0 '
        f'listenport={port} | Out-Null; '
        f'netsh interface portproxy add v4tov4 listenaddress=0.0.0.0 '
        f'listenport={port} connectaddress={target} connectport={port}; '
        f'netsh advfirewall firewall delete rule name="SAPHIR {port}" | Out-Null; '
        f'netsh advfirewall firewall add rule name="SAPHIR {port}" dir=in '
        f'action=allow protocol=TCP localport={port}'
    )
    encoded = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
    launcher = (
        "Start-Process -FilePath powershell.exe -Verb RunAs -Wait "
        f"-ArgumentList '-NoProfile','-NonInteractive','-EncodedCommand','{encoded}'"
    )
    try:
        proc = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", launcher],
            capture_output=True, text=True, timeout=120,
        )
    except (OSError, subprocess.SubprocessError) as e:
        print(f"saphir-web: could not run Windows setup: {e}", file=sys.stderr)
        return False
    return proc.returncode == 0


def make_self_signed_cert(hosts: list[str], out_dir: str | Path) -> tuple[Path, Path]:
    """Write a short-lived self-signed cert/key valid for ``hosts`` + localhost."""
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID
    import datetime as dt

    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    key = ec.generate_private_key(ec.SECP256R1())

    sans: list[x509.GeneralName] = [
        x509.DNSName("localhost"),
        x509.IPAddress(ipaddress.ip_address("127.0.0.1")),
    ]
    seen = {"localhost", "127.0.0.1"}
    for host in hosts:
        if host in seen:
            continue
        seen.add(host)
        try:
            sans.append(x509.IPAddress(ipaddress.ip_address(host)))
        except ValueError:
            sans.append(x509.DNSName(host))

    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "SAPHIR demo")])
    now = dt.datetime.now(dt.timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(days=1))
        .not_valid_after(now + dt.timedelta(days=365))
        .add_extension(x509.SubjectAlternativeName(sans), critical=False)
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(
            x509.ExtendedKeyUsage([x509.oid.ExtendedKeyUsageOID.SERVER_AUTH]),
            critical=False,
        )
        .sign(key, hashes.SHA256())
    )

    cert_path = out / "cert.pem"
    key_path = out / "key.pem"
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    return cert_path, key_path


# ---- serving ---------------------------------------------------------------
class DemoHandler(SimpleHTTPRequestHandler):
    """Serve the static demo, with a stable MIME set and no caching."""

    def end_headers(self) -> None:
        self.send_header("Cache-Control", "no-store")
        super().end_headers()

    def log_message(self, fmt: str, *args) -> None:  # keep the demo output clean
        pass


def make_server(host: str, port: int, cert: Path | None = None,
                key: Path | None = None) -> ThreadingHTTPServer:
    handler = partial(DemoHandler, directory=str(WEB_DIR))
    httpd = ThreadingHTTPServer((host, port), handler)
    httpd.daemon_threads = True
    if cert is not None and key is not None:
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        ctx.load_cert_chain(str(cert), str(key))
        httpd.socket = ctx.wrap_socket(httpd.socket, server_side=True)
    return httpd


def _qr(text: str) -> str | None:
    try:
        import qrcode
    except ImportError:
        return None
    qr = qrcode.QRCode(border=1)
    qr.add_data(text)
    qr.make(fit=True)
    buf = io.StringIO()
    qr.print_ascii(out=buf, invert=True)
    return buf.getvalue()


def _qr_installed() -> bool:
    try:
        import qrcode  # noqa: F401
    except ImportError:
        return False
    return True


# ---- CLI -------------------------------------------------------------------
def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="saphir-web",
        description="Serve the SAPHIR browser demo over HTTPS for a laptop <-> phone demo.",
    )
    p.add_argument("--host", default="0.0.0.0",
                   help="interface to bind (default: all interfaces)")
    p.add_argument("--address",
                   help="host/IP to advertise to the phone (default: auto-detect; "
                        "useful with VPNs or several network adapters)")
    p.add_argument("--port", type=int, default=DEFAULT_PORT)
    p.add_argument("--http", action="store_true",
                   help="serve plain HTTP (no microphone on LAN IPs; localhost only)")
    p.add_argument("--cert", help="PEM certificate to use instead of a self-signed one")
    p.add_argument("--key", help="PEM key for --cert")
    p.add_argument("--no-qr", action="store_true", help="do not print QR codes")
    p.add_argument("--open", action="store_true",
                   help="open the caller role in this machine's browser")
    p.add_argument("--wsl-forward", action="store_true",
                   help="on WSL, create the Windows port forward + firewall rule "
                        "(one UAC prompt) so the phone can reach this server")
    return p


def main(argv=None) -> int:
    try:  # show the banner and QR codes immediately, even when piped
        sys.stdout.reconfigure(line_buffering=True)
    except (AttributeError, OSError):
        pass
    args = build_parser().parse_args(argv)
    if bool(args.cert) != bool(args.key):
        print("saphir-web: --cert and --key must be given together", file=sys.stderr)
        return 2

    ips = lan_ips()
    all_interfaces = args.host in ("0.0.0.0", "")
    wsl = is_wsl()
    win_ips = windows_host_ips() if wsl else []
    # WSL2 NAT puts the distro on 172.x; mirrored networking shares the host's
    # LAN interface. In NAT mode the phone must reach the Windows host, so that
    # address is advertised first and a port forward is required.
    mirrored = bool(set(win_ips) & set(ips))
    hosts = list(dict.fromkeys(win_ips + ips))
    if args.address:
        hosts = list(dict.fromkeys([args.address] + hosts))
    display_host = (hosts[0] if hosts else "127.0.0.1") if all_interfaces else args.host
    scheme = "http" if args.http else "https"
    forward_needed = wsl and all_interfaces and not mirrored

    forward_ok = False
    if args.wsl_forward:
        if not wsl:
            print("saphir-web: --wsl-forward is only needed inside WSL", file=sys.stderr)
        elif mirrored:
            print("saphir-web: WSL mirrored networking is active; no forward needed")
            forward_ok = True
        else:
            print(f"saphir-web: setting up Windows port forward {args.port} -> "
                  f"{wsl_ip()}:{args.port} (accept the UAC prompt)…")
            forward_ok = setup_wsl_forward(args.port)
            if forward_ok:
                print("saphir-web: Windows forward ready")
            else:
                print("saphir-web: forward was not created; see the manual "
                      "commands below", file=sys.stderr)

    tmpdir = None
    try:
        cert_hosts = list(hosts)
        if display_host not in cert_hosts:
            cert_hosts.append(display_host)
        if args.http:
            cert = key = None
        elif args.cert:
            cert, key = Path(args.cert), Path(args.key)
        else:
            tmpdir = tempfile.mkdtemp(prefix="saphir-web-")
            cert, key = make_self_signed_cert(cert_hosts or [display_host], tmpdir)

        try:
            httpd = make_server(args.host, args.port, cert, key)
        except OSError as e:
            print(f"saphir-web: cannot listen on {args.host}:{args.port}: {e}",
                  file=sys.stderr)
            return 2

        base = f"{scheme}://{display_host}:{args.port}"
        caller = base + "/?role=caller"
        receptionist = base + "/?role=receptionist"
        both = base + "/?role=both"

        print()
        print("  SAPHIR — two-device demo")
        print("  " + "-" * 58)
        print(f"  laptop  caller        {caller}")
        print(f"  phone   receptionist  {receptionist}")
        print(f"  one device (loopback) {both}")
        print("  " + "-" * 58)
        if args.http:
            print("  ! plain HTTP: phone microphones need HTTPS. Use this only on")
            print("    localhost or with ?role=both on one device.")
        else:
            print("  On the phone: accept the certificate warning")
            print("  (Advanced / Show Details -> proceed), then allow the mic.")
        if all_interfaces and not hosts:
            print("  ! no LAN address found — connect to Wi-Fi so the phone can reach this.")
        elif display_host in ("127.0.0.1", "localhost"):
            print("  ! bound to localhost — only this machine can open the demo.")
        if wsl:
            print("  ! WSL detected — a phone cannot reach the WSL 172.x address directly.")
            if mirrored:
                print("    Mirrored networking is active: using the Windows LAN address.")
            else:
                if not win_ips:
                    print("    ! could not read the Windows address; pass")
                    print("      --address <windows-lan-ip> to advertise the right one.")
                if not forward_needed:
                    print("    Bound to a non-WSL interface; forwarding is not needed.")
                elif forward_ok:
                    print(f"    Windows {display_host}:{args.port} forwards to "
                          f"WSL {wsl_ip()}:{args.port}.")
                elif port_reachable(display_host, args.port):
                    print(f"    Windows {display_host}:{args.port} already forwards "
                          f"to WSL {wsl_ip()}:{args.port}.")
                else:
                    print("    Windows must forward the port to WSL. Run this once in an")
                    print("    elevated PowerShell (or restart with --wsl-forward):")
                    print(f"      netsh interface portproxy add v4tov4 "
                          f"listenaddress=0.0.0.0 listenport={args.port} "
                          f"connectaddress={wsl_ip()} connectport={args.port}")
                    print(f"      netsh advfirewall firewall add rule name=\"SAPHIR "
                          f"{args.port}\" dir=in action=allow protocol=TCP "
                          f"localport={args.port}")
                    print("    Re-run the forward after a Windows/WSL restart (the WSL")
                    print("    address changes). Mirrored networking avoids this entirely:")
                    print("    set networkingMode=mirrored in %UserProfile%\\.wslconfig")
        print("  Both devices must be on the same network. Ctrl-C to stop.")
        print()

        show_qr = not args.no_qr
        if show_qr and not _qr_installed():
            print("  (install the 'demo' extra for QR codes: pip install 'saphir[demo]')")
            show_qr = False
        if show_qr:
            for label, url in (("caller (laptop)", caller),
                               ("receptionist (phone)", receptionist)):
                code = _qr(url)
                if code:
                    print(f"  scan: {label}")
                    print(code)

        if args.open:
            webbrowser.open(caller)
        try:
            httpd.serve_forever()
        except KeyboardInterrupt:
            print("\n  stopped.")
        finally:
            httpd.server_close()
        return 0
    finally:
        if tmpdir:
            shutil.rmtree(tmpdir, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
