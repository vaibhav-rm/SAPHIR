# SAPHIR web demo — real ggwave, real crypto, real attacks

Two AI agents on a call, English first, then authenticated tone bursts.
Open this page on **two devices** (phones/laptops), pick one role each —
or run both roles on one device (speaker → mic loopback).

## Run it (laptop ↔ phone)

```bash
pip install -e '.[demo]'      # qrcode is optional but gives you scannable links
saphir-web                    # from the repo root; serves HTTPS on the LAN
```

The launcher prints two URLs and QR codes:

| Device | URL |
|---|---|
| laptop | `https://<lan-ip>:8443/?role=caller` |
| phone | `https://<lan-ip>:8443/?role=receptionist` |
| one device | `https://<lan-ip>:8443/?role=both` |

Open the caller URL on the laptop, scan the receptionist QR with the phone.
Both devices must be on the same Wi-Fi. On the phone, accept the one-time
self-signed certificate warning, then allow the microphone.

Microphones require a secure context: `localhost` counts, but a LAN IP is not
secure over HTTP — that is exactly why `saphir-web` mints a certificate. If
you already have a trusted one (for example from `mkcert`), pass it with
`--cert cert.pem --key key.pem`; the phone then needs no warning.

Useful flags:

```bash
saphir-web --open                # also open the caller role locally
saphir-web --no-qr               # plain URLs only
saphir-web --http --port 8080    # single-device/?role=both only (no phone mic)
saphir-web --cert c.pem --key k.pem
saphir-web --address 192.168.1.42   # override the advertised address
saphir-web --wsl-forward         # WSL: create the Windows port forward (UAC)
python -m saphir.webdemo        # same launcher
```

### WSL

WSL2's default NAT gives the distro a `172.x` address that a phone cannot
reach. `saphir-web` detects this, advertises the **Windows host's** LAN address
instead, and includes that address in the certificate. Windows still has to
forward the port into WSL; do it once with:

```bash
saphir-web --wsl-forward        # one UAC prompt on Windows
```

or in an elevated PowerShell (replace the address with the one printed by
`saphir-web`):

```powershell
netsh interface portproxy add v4tov4 listenaddress=0.0.0.0 listenport=8443 connectaddress=172.x.x.x connectport=8443
netsh advfirewall firewall add rule name="SAPHIR 8443" dir=in action=allow protocol=TCP localport=8443
```

The WSL address changes on restart, so re-run the forward then (or enable
`networkingMode=mirrored` in `%UserProfile%\\.wslconfig`, which removes the need
for forwarding entirely).

## Run it without installing

```bash
pip install -r requirements.txt
PYTHONPATH=src python -m saphir.webdemo
```

## What is real

- **Transport:** vendored official ggwave WASM (`vendor/ggwave.js`, MIT) —
  every frame is really FSK-modulated and really decoded from the mic
  (audible-**fastest** profile, ≤138B frames, Reed-Solomon on the wire).
  ggwave hands back F32 samples in an Int8Array byte view, so bursts are copied
  out of the WASM heap and peak-normalized to 0.9 before playback; the mic
  already delivers F32 samples, which `decode()` takes as-is. Capture runs in
  an **AudioWorklet** (ScriptProcessor fallback): a single dropped 1024-sample
  block breaks a whole burst, and ScriptProcessor drops blocks on phones. Fastest halves airtime vs
  fast (4.7s not 8.8s for a full 133B burst, measured) and retry absorbs the
  robustness cost. Ultrasound was rejected: laptop speakers/mics roll off where
  it lives, so it would break the demo.
- **Crypto:** ECDH P-256 key exchange + AES-GCM tasks with fresh random IVs,
  via WebCrypto. Replay sets mirror `src/saphir/`.
- **Reliability:** response-driven retransmission — each reply doubles as the
  ACK (HELLO→WELCOME→KEY1→KEY2→TASK→RESULT→DONE), up to 3 tries. Retries
  re-seal with fresh IVs: ggwave has content-dependent first-try misses, so
  retransmitting identical bytes would replay a poison payload forever.
  A retried HELLO restarts a half-open handshake on the receptionist (the
  WELCOME was lost), instead of ignoring it until a page reload.
- **Idempotency:** RESULT echoes the request's TASK sequence number. A
  receptionist that restarted (fresh counters) cannot collide with the
  caller's replay cache, and a retried TASK gets the cached answer without
  executing the booking twice.
- **Attacks:** ⚔ Replay re-transmits captured tones (rejected by seq sets);
  ⚔ Forge flips a ciphertext byte with a fresh seq (rejected by AES-GCM).
- English lines are spoken with browser TTS.

## Role isolation (the cross-device fix)

A caller device builds **only** a caller session; a receptionist device builds
**only** a receptionist session. Both sessions exist only in the explicit
`?role=both` loopback mode. The original demo built both on every device and
fed every decoded frame to both, so a caller that heard its own HELLO through
its speaker let a local shadow receptionist answer — the caller "completed"
while the remote device never joined. Session construction now lives in
`peers.js` and `app.js` cannot instantiate sessions directly.

Capture also stays live through a device's own burst (its own frame is
suppressed by `echoSent`). Muting during TX clipped the peer's reply if it
started before the local tail finished.

There is **no in-process peer feed**, not even in `?role=both`: every frame
reaches the other session through speaker→microphone. The `both` mode is a
loopback self-test and says so in the UI.

## Diagnostics

The page shows a `diagnostics` panel (AudioContext state, sample rate, mic
state, block/decode counts, decode errors, logical frame counters,
retransmissions, timeouts, session state, last received frame, and the peer
identity status). It contains no keys or plaintext. A watchdog resumes a
suspended AudioContext and restarts a microphone graph that silently stopped
delivering blocks; both events are surfaced in the banner. These are the two
failure modes that make a device look alive while hearing nothing.

**Peer identity in the browser demo** is intentionally labelled
`unauthenticated`: the demo does ECDH key agreement only. TOFU + SAS peer
authentication lives in the Python protocol (`src/saphir/identity.py`) and is
not yet wired into the browser demo.

## Headless test (no mic needed)

```bash
node src/saphir/webdemo/peer-test.mjs
node src/saphir/webdemo/smoke-test.mjs
node src/saphir/webdemo/wasm-test.mjs
```

`peer-test.mjs` models two independent devices and broadcasts every burst to
every session on **both** devices (worst-case self-hearing). It asserts each
device owns exactly one role, that a real remote receptionist — not a shadow —
executes the booking in both role directions, and that RESULT sequence numbers
echo the request. Scenarios: first-TASK loss, duplicate frames, an interrupted
handshake (two lost WELCOMEs), and a receptionist refresh between calls. It
also statically rejects `new SaphSession(...)` in `app.js` and any
`directPeer` in-process feed.

`smoke-test.mjs` drives both sessions through loopback delivery with real
crypto, one injected TASK loss (retry must save it), all four attacks, a
re-pair, an interrupted handshake, and — importantly — a deaf-mic scenario
that must **fail loudly** instead of quietly succeeding through a shortcut.
Must print `ALL SMOKE OK`. `wasm-test.mjs` runs the real vendored WASM: it
encodes every frame shape, checks the F32 sample conversions used for playback
and for the microphone, then decodes each burst back through the same
1024-sample chunk path the page uses, printing `ALL WASM OK`.

These are loopback/synthetic tests. They cannot prove over-air reliability on
specific hardware; two-device acoustic runs are still required for that.

## What's still demo-grade

JSON framing (wire protocol uses CBOR), illustrative DIDs, two-party only.
Audited protocol code: `src/saphir/`. Frame shapes are regression-guarded by
`evals/ggwave_frames.py` against the real Python ggwave build.
