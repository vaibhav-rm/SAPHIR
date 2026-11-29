# SAPHIR Wire Spec v0.1 (MVP)

## Reference implementation

`src/saphir/` is the normative implementation of this spec; the browser demo
mirrors its handshake, AEAD, and replay checks but uses demo-grade JSON framing.
Install it as a library or as a CLI for AI models:

```bash
pip install -e .            # library + `saphir` harness command
pip install -e '.[demo]'    # + `saphir-web` laptop <-> phone demo
```

Frame shapes and measured sizes below are regression-checked against the Python
implementation (`tests/test_protocol.py`, `evals/ggwave_frames.py`).

## Framing

Transport: any ordered byte pipe. Reference acoustic mapping: 1 envelope ≈ 1
ggwave audible transmission (all current frames fit the single-frame budget).

Frame: `u32be len || CBOR({v, type, seq, sender, nonce, payload})`.
Cap: `MAX_MSG_BYTES = 200` for TASK/RESULT (see `src/saphir/protocol.py`).

## Messages

| Type | Dir | Plaintext payload | Notes |
|---|---|---|---|
| HELLO | A→B | {did, codec:[int], modes:int, ts:int, need?, have?, bloom?, resume?, cr?, idpub?, auth?} | resume = ticket id; cr = client random; idpub = 32B static X25519 key; auth = 1 when identity-capable |
| WELCOME | B→A | {did, sel:int, modes:int, ts:int, for?, match?, resumed?, sr?, idpub?, auth?} | resumed echo + server random on ticket hit |
| KEY1 | A→B | {pub: 32B} | X25519 ephemeral |
| KEY2 | B→A | {pub: 32B} | both derive HKDF-SHA256 → 32B ChaCha key |
| TASK | ↔ | ChaCha20Poly1305(cbor({intent, slots, ontology, ts})), aad=sender, nonce=12B | replay-protected |
| RESULT | ↔ | ChaCha(…) | same AEAD path |
| ERROR / BYE | ↔ | {code, msg} | plaintext |

## Measured sizes (CBOR-encoded, this repo)

| Message | Bytes | Notes |
|---|---|---|
| HELLO | ~107–130 | bare / with need / with offers; all single-frame |
| HELLO resumed | ~130 | +ticket id and client random, still single-frame |
| WELCOME | ~132 | verdict fields included, single-frame |
| KEY1 / KEY2 | ~107 / 113 | 32B pubkey + envelope |
| TASK hotel.check | ~117 | encrypted, compact encoding — fits single frame |
| TASK hotel.book | ~131 | encrypted, compact — fits single frame |
| TASK taxi.request / taxi.book | ~128 / 139 | non-default ontology (`st1` tag), fits single frame |
| RESULT | ~126–139 | encrypted |

Single-frame throughout: handshake compaction (dropped duplicate id/nonce,
int codebooks, short DIDs, int timestamps) brought HELLO/WELCOME under the
140B budget alongside tasks. Hand dictionaries are demo-scale by design;
schema-driven dictionaries negotiated in HELLO are the scalable version
(future work).

## Security properties

- Forward secrecy per pairing (ephemerals discarded after BYE).
- Confidentiality + integrity for TASK/RESULT (ChaCha20Poly1305, AAD = sender id).
- Replay rejection: per-session `seen_seq` + `(nonce, ct)` set.
- Downgrade flagging: peer offering no `saphir-cbor-v1` never gets beeps;
  session stays in English with an explicit log entry.
- Authenticated mode (opt-in, `identity=`): session keys are HKDF over
  triple-DH (`es`, sorted `se`/`cs`) with the full handshake transcript as the
  salt, plus a 6-digit SAS. TASK/RESULT frames are indistinguishable on the
  wire from legacy sessions; only the derived keys differ.
- Identity downgrade rejection: `auth` advertised without a usable `idpub`, or
  exactly one side carrying an identity, aborts the handshake
  (`HandshakeError`). Pinned-key changes raise `IdentityMismatch`.
- Resumption is identity- and transcript-bound: a ticket only resumes under
  the static key it was minted with. See `docs/IDENTITY.md`.

NOT in v0.1: PKI/DID credential verification (TOFU + SAS only), group (MLS)
sessions, ultrasound modes, DoS-resistant MAC layer, multi-frame
fragmentation/reassembly.
