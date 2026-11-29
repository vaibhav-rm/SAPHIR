# Identity, peer authentication & deployment guidance

v0.1 originally proved only possession of an *ephemeral* key, so an impostor
responder could pair with a caller and read its tasks (`evals/mitm.py`, legacy
half). That gap is now closed by an opt-in authenticated handshake built from
static X25519 identity keys, TOFU pinning, and a short authentication string.

## Identity modes

| | Ephemeral (default) | Authenticated (opt-in) |
|---|---|---|
| DID | `did:key:z` + random per session | operator-assigned, long-lived |
| Static key | none | X25519 identity key per deployment |
| Pairing | unauthenticated (legacy-compatible) | triple-DH + transcript binding |
| Peer recognition | none | TOFU pin + 6-digit SAS |
| Use for | demos, throwaway pairings | recurring partners, anything sensitive |

Enable it by passing an identity key:

```python
from saphir.identity import Identity, TrustStore
from saphir.session import SaphirSession

bot = Identity.load_or_create("~/.saphir/hotel.key")
trust = TrustStore("~/.saphir/trust.json")

caller = SaphirSession("caller-ai", identity=Identity.generate(), trust=trust)
hotel  = SaphirSession("hotel-bot", did="did:key:zhotel-01",
                       identity=bot, trust=trust)
```

The CLI threads the same mechanism through the harness:

```bash
saphir serve --listen 0.0.0.0:7000 --identity hotel.key --trust trust.json
saphir agent --connect host:7000 --identity caller.key --trust trust.json --goal "..."
```

`local_identity` (a 12-hex fingerprint of the public key) and `security`
(`authenticated`, `auth_mode`, `identity_status`, `peer_fingerprint`, `sas`)
appear in `saphir_status`, and contain no secret material.

## How authentication works

1. HELLO/WELCOME carry `idpub` (32-byte static X25519 public key) and
   `auth: 1`.
2. The session key is HKDF over three X25519 exchanges:
   `es` = ephemeral×ephemeral, plus the sorted pair
   `se` = our-ephemeral×peer-static and `cs` = our-static×peer-ephemeral.
   This binds both static identities to the session (Signal-style X3DH shape).
3. The HKDF salt is a hash of the whole handshake transcript: both DIDs, both
   static keys, both nonces, capabilities, timestamps, codec choice. A relay
   that rewrites any field makes the two key schedules diverge.
4. Both sides derive the same 6-digit SAS from the same material. A first-contact
   MITM runs two separate key exchanges and therefore shows two different SAS
   values; the humans comparing them detect it.
5. A peer identity that does not match the pinned key raises
   `IdentityMismatch` before any session key exists.

`trust.pin(...)` accepts a manually verified key. `session.mark_peer_verified()`
records a human SAS confirmation (`harness.confirm_peer()` does the same) and
upgrades the pin.

## Downgrade and mismatch handling (fail closed)

- A peer that advertises `auth` but sends a malformed/absent key aborts the
  handshake with `HandshakeError`.
- If exactly one side has a static identity, the two key schedules cannot
  agree, so the handshake aborts instead of silently producing a session whose
  frames all fail to open.
- Legacy peers (no identity support at all) still pair with legacy peers,
  unauthenticated, and report `auth_mode = "legacy"`. An authenticated peer
  will not silently downgrade to them.
- All-zero X25519 shared secrets (low-order peer keys) are rejected.

## Resumption

Resumption tickets are bound to the peer's static key at mint time
(`Ticket.peer_idpub`). A ticket replayed under a different identity raises
`IdentityMismatch` on both sides, and resumed keys include the transcript hash,
so a relay that rewrites the handshake derives different keys. Resumed sessions
report `auth_mode = "resumed"`.

## What this does NOT provide (documented limitations)

- **No PKI / verifiable credentials.** Trust is TOFU + human SAS, not a
  certificate chain. There is no authority to consult for "is this really
  did:key:zhotel-01".
- **No revocation.** Rotating an identity key is detected as a mismatch; the
  operator must explicitly re-pin. There is no signed revocation record.
- **SAS comparison is social.** If nobody compares the code on first contact,
  TOFU silently pins the first key it sees.
- **No post-compromise security for the static key.** Compromise of a static
  key plus a future ephemeral lets the attacker impersonate until re-pinning.
- **Browser demo is not authenticated.** `src/saphir/webdemo` still uses ECDH
  only and labels peer identity `unauthenticated` in its diagnostics.
- **Unaudited.** This is a research prototype; `docs/STATUS.md` tracks the
  open work.

## Production checklist

- [x] Static identity keys in HELLO/WELCOME
- [x] Transcript-bound session keys + SAS
- [x] TOFU pinning with mismatch rejection
- [x] Identity-bound resumption tickets
- [x] Downgrade / one-sided-identity rejection
- [x] Regression tests for impostor responder/initiator, relay, replay,
      cross-session injection, transcript tampering (`tests/test_identity.py`)
- [ ] PKI / verifiable credentials
- [ ] Signed key rotation and revocation
- [ ] MLS-style group sessions (currently two-party only)
- [ ] Authenticated browser demo (SAS in the web UI)
- [ ] Ultrasound profiles characterized per hardware (currently audible only)
- [ ] Real room measurements (currently byte-level models + in-process ggwave)
- [ ] Schema-driven capability dictionaries (currently hand dictionaries)
- [ ] Sidecar selective disclosure (currently full plaintext logs)
- [ ] Security audit of this codebase
