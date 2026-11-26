# SAPHIR — Secure Acoustic Pairing for Heterogeneous Inter-agent Rendezvous

> From spoken dialogue to auditable structured collaboration over a low-bandwidth acoustic channel medium.

Voice AI agents today talk to each other the wasteful way: `speech → text → LLM → speech`,
even when both sides are machines. [Gibberlink](https://github.com/PennyroyalTea/gibberlink)
(viral hackathon demo, Feb 2025) showed two agents can detect each other and switch to
`ggwave` data-over-sound tones — but with **no authentication, no negotiation, no structure,
no audit trail**. Anyone with a speaker can spoof it.

**SAPHIR** is the missing layer: a 3-phase authenticated handshake
(`HELLO → WELCOME → KEY1 → KEY2`) followed by encrypted structured tasks
(`TASK ↔ RESULT`), plus a human-readable sidecar log so every beep stays inspectable.

> **Documentation site:** <https://vaibhav-rm.github.io/SAPHIR/> — quickstart, wire format, evaluation, local-AI harness, and FAQ.

```
Caller (AI) ──English──▶ Receptionist (AI)     [Act 1: wasteful STT→LLM→TTS loop]
      │ "you're AI? let's switch to SAPHIR"
      ══ HELLO → WELCOME → KEY1 → KEY2 ══       [pairing, X25519 ephemeral]
      ══ TASK ⇄ RESULT (CBOR + ChaCha20Poly1305) [Act 2: structured, ~100-200B/msg]
      ✕ forged TASK rejected (InvalidTag)        [Act 3: attacker without keys]
      ✕ replayed TASK rejected (seq reuse)
      📜 sidecar audit log renders every beep human-readable
```

## Why not just…

| System | Channel | Auth | Negotiation | Auditability |
|---|---|---|---|---|
| Gibberlink (ggwave raw) | audio only | ❌ prompt only | ❌ hardcoded | ❌ beeps are opaque |
| MCP (Anthropic) | HTTPS agent→tool | ✅ | ✅ tools | ✅ |
| A2A (Google) | HTTPS agent→agent | ✅ | ✅ Agent Cards | ✅ |
| InterSAGE (2026) | HTTPS trust layer | ✅✅ | ✅ | ✅ |
| **SAPHIR (this repo)** | **audio / hybrid** | ✅ ephemeral X25519 | ✅ codec select | ✅ sidecar transcript |

MCP/A2A/InterSAGE all assume IP + HTTPS. SAPHIR covers the gap they leave:
**voice-only calls, PSTN-constrained trunks, offline / air-gapped rooms, noisy speakers.**

## Install

```bash
git clone https://github.com/vaibhav-rm/SAPHIR.git
cd SAPHIR
python -m venv .venv && source .venv/bin/activate
pip install -e '.[demo]'    # core protocol + QR codes for the phone demo
```

That installs the `saphir` protocol package and two commands: `saphir` (attach
the protocol to an AI model) and `saphir-web` (the laptop ↔ phone demo). The
library has only two hard dependencies, `cbor2` and `cryptography`. Add
`[acoustic]` for the real Python ggwave codec and `[dev]` for tests.

```bash
saphir demo                                   # no model, no hardware
saphir agent --backend ollama --help          # any local model
saphir mcp --demo                             # MCP tool server on stdio
```

## Install it into an AI

Anything that speaks the [Model Context Protocol](https://modelcontextprotocol.io/)
can use SAPHIR as a tool server — Claude Desktop, Cursor, Zed, or a custom
host. Six tools (`saphir_status`, `saphir_pair`, `saphir_send_task`,
`saphir_serve`, `saphir_audit`, `saphir_close`) appear in the client; the
server owns the session, allow-list, and audit sidecar.

```bash
saphir mcp --print-config   # paste into the client's MCP config
saphir mcp --demo           # no peer needed: loopback hotel agent in-process
```

Point it at a real peer with `--connect HOST:PORT` (toward `saphir serve`),
`--listen HOST:PORT`, or `--file-dir`. Details: [`docs/MCP.md`](docs/MCP.md).

## Demo (start here)

**Laptop ↔ phone — real ggwave.** Two agents, spoken English, then genuine FSK
tone bursts (official ggwave WASM, decoded live from the mic) carrying ECDH +
AES-GCM-encrypted tasks, with replay/forge attack buttons that really fail:

```bash
saphir-web                 # prints HTTPS URLs + QR codes for the phone
```

Open the **caller** URL on the laptop, scan the **receptionist** QR with the
phone. Both devices on the same Wi-Fi; accept the one-time certificate warning
on the phone and allow the mic. `saphir-web` generates a throwaway certificate
because phone browsers only allow microphones on HTTPS (or localhost).

On **WSL**, the launcher advertises the Windows host's LAN address and can
create the required port forward with `saphir-web --wsl-forward` (one UAC
prompt).

Headless checks: `node src/saphir/webdemo/smoke-test.mjs` (protocol logic) and
`node src/saphir/webdemo/wasm-test.mjs` (real WASM encode + sample-format
conversions). Details: [`src/saphir/webdemo/README.md`](src/saphir/webdemo/README.md).

**CLI demo** (same 3 acts, terminal, no audio hardware):

```bash
saphir demo
# or from a checkout: PYTHONPATH=src python demo/demo_cli.py
```

**AI dialogue** — two real local models (Ollama `qwen2.5:1.5b`) hold the English
opening, then pair and book over SAPHIR (`--backend mock` needs nothing):

```bash
PYTHONPATH=src python demo/ai_dialogue.py --backend ollama
```

**Local-AI harness** — attach SAPHIR to *any* local model (Ollama, llama.cpp,
LM Studio, vLLM, or a prompt-only model). The model sees six tools; the harness
owns the session, capability allow-list, and audit sidecar:

```bash
saphir demo          # no model, no hardware

# terminal 1: service side
saphir serve --agent hotel-bot \
  --offers hotel.check,hotel.book --handler hotel --listen 127.0.0.1:9001

# terminal 2: a local model books over SAPHIR
saphir agent --agent caller-ai \
  --need hotel.book --goal "Book a double room for 2026-11-02" \
  --backend ollama --model qwen2.5:1.5b --connect 127.0.0.1:9001
```

Any OpenAI-compatible server (llama.cpp, LM Studio, vLLM, LocalAI) works the
same way with `--backend openai --base-url http://HOST:PORT/v1`.

Details, integration APIs, and guardrails: [`docs/HARNESS.md`](docs/HARNESS.md).
Novelty/prior-art assessment: [`docs/NOVELTY.md`](docs/NOVELTY.md).

```bash
# tests / benchmark / attacks / robustness sweep
PYTHONPATH=src python -m pytest tests/ -q
PYTHONPATH=src python evals/bench.py
PYTHONPATH=src python evals/attacks.py
PYTHONPATH=src python evals/robustness.py
PYTHONPATH=src python evals/reliability.py   # ARQ vs raw comparison
PYTHONPATH=src python evals/amortization.py  # cost/time/bytes vs turns + figure
PYTHONPATH=src:evals python evals/codec_profiles.py  # burst-profile sweep
PYTHONPATH=src python evals/decoder_fragility.py  # negative result, documented
PYTHONPATH=src python evals/mitm.py  # impostor break, documents the PKI gap
PYTHONPATH=src python evals/perf.py  # CPU costs: handshake 0.22ms, tasks ~µs
```

Expected output (measured on this machine):

```
=== ACT 2: 'you're AI? switch to SAPHIR' ===
  handshake done: ESTABLISHED both sides (X25519 + ChaCha)
  [beep 117B] TASK hotel.check {...}
  [beep 131B] TASK hotel.book {...}
=== ACT 3: attacker without keys tries to hijack ===
  BLOCKED forgery as designed: InvalidTag
  BLOCKED replay as designed: replay: seq 4 reused
[PASS] replay / forgery / downgrade
```

## Protocol in 60 seconds

See [`docs/PROTOCOL.md`](docs/PROTOCOL.md) for the wire spec,
[`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) for module design,
[`docs/EVALUATION.md`](docs/EVALUATION.md) for numbers and threat model,
[`paper/bluesky/main.pdf`](paper/bluesky/main.pdf) for the Blue Sky draft.

1. **HELLO** `A→B`: `{agent_id, did:key:ephemeral, codecs, modes, nonce, ts}` (plaintext)
2. **WELCOME** `B→A`: same + `selected` codec (negotiation; legacy peers offering no
   `saphir-cbor-v1` are flagged — no silent downgrade to beeps)
3. **KEY1 / KEY2**: 32B X25519 ephemeral pubkeys each way →
   `HKDF-SHA256 → 32B ChaCha20Poly1305` session key (forward secrecy per pairing)
4. **TASK / RESULT**: `ChaCha(cbor({intent, slots, ontology, ts}))`, AAD binds sender,
   seq + (nonce, ct) set rejects replays
5. **Sidecar**: every frame appended to JSONL with human summary + decrypted view

Frame: `u32be len ‖ CBOR({v, type, seq, sender, nonce, payload})`, cap 200B.
Measured: HELLO ~115B, WELCOME ~128B, KEY ~107-113B, TASK ~117-139B (hotel + taxi), RESULT ~126-139B
(every frame fits one ggwave audible transmission).

## Security properties (MVP)

✅ Confidentiality + integrity for TASK/RESULT (AEAD, sender-bound AAD)
✅ Forward secrecy per pairing (ephemerals discarded)
✅ Replay rejection (seq window + nonce/ct set)
✅ Downgrade flagging (no beeps with legacy peers)
❌ **Not yet:** PKI-backed DID auth, full MLS groups, ultrasound, DoS MAC —
explicitly listed as future work (see EVALUATION.md).

## Project layout

```
src/saphir/
  protocol.py   CBOR envelope, framing, 200B cap
  session.py    handshake state machine + AEAD messaging
  crypto.py     X25519 + HKDF + ChaCha20Poly1305
  channel.py    InMemory / Lossy(drop+corrupt) / ggwave probe
  guard.py      HELLO freshness + per-sender rate limiting
  agents.py     hotel-booking toy task (English vs structured)
  audit.py      JSONL sidecar log + human transcript
  metrics.py    cost/latency model (assumptions documented)
  harness/      attach any local AI to SAPHIR:
    core.py       session + transport + allow-list + audit endpoint
    tools.py      six model-facing tools (pair/send/serve/status/audit/close)
    backends.py   Ollama / OpenAI-compatible / prompt-only / scripted
    agent.py      bounded tool-calling loop
    transport.py  loopback / shared-dir / TCP (+ background listener)
    mcp.py        Model Context Protocol server over stdio
    cli.py        saphir demo|serve|agent|mcp
  webdemo/      browser demo shipped with the package:
    server.py     saphir-web: HTTPS + QR launcher for laptop <-> phone
    *.js/html     real ggwave, WebCrypto, replay/forge attacks
demo/demo_cli.py   3-act demo (no audio HW required)
evals/bench.py     goodput + cost comparison
evals/attacks.py   replay / forgery / downgrade checks
tests/             pytest suite
docs/              PROTOCOL / ARCHITECTURE / EVALUATION / HARNESS / MCP / NOVELTY
```

## Roadmap

- [x] Weeks 1–2: baseline (ggwave framing + booking task + metrics)
- [x] Weeks 3–4: handshake + crypto + audit + CLI demo
- [x] Weeks 5–6: browser demo + lossy-channel sweeps — done and exceeded:
  real-ggwave two-device demo (`src/saphir/webdemo/`), raw/ARQ/burst-profile sweeps
  (`robustness.py`, `reliability.py`, `codec_profiles.py`). No WebRTC needed
  (data rides sound); spectrogram simplified to a live wave + audit log.
- [x] Weeks 7–8: paper — pivoted per author constraint (no travel) from
  workshops to the journal track: 6-page JAAMAS manuscript (`paper/journal/`)
  + Blue Sky sketch + submission mechanics in `docs/publication-plan.md`.
  arXiv upload is an author action (needs your account), not a code task.
- [x] Future, completed: real ggwave-over-air path (vendored WASM, live mic
  decode, in-process roundtrips), compact slot/value encoding (all frames
  single-frame), capability discovery, resumption, AI-agent integration.
- [x] Local-AI harness: any Ollama / OpenAI-compatible / prompt-only model can
  pair and exchange tasks through six tools, with capability allow-lists,
  size guards, and a JSONL audit sidecar (`docs/HARNESS.md`). Prior-art and
  reviewer-risk assessment in `docs/NOVELTY.md`.
- [x] MCP server: `saphir mcp` exposes the same tools to any MCP-capable AI
  client over stdio, with a `--demo` loopback peer and `--print-config`
  (`docs/MCP.md`).
- [ ] Future, genuinely open (need hardware / new research / you):
  real-room measurements, DID PKI (break demonstrated in `evals/mitm.py`),
  MLS groups, schema-driven capability dictionaries, sidecar selective
  disclosure, third-party security audit, arXiv + JAAMAS submission.

## References

- Starkov & Pidkuiko, GibberLink, 2025 — `github.com/PennyroyalTea/gibberlink`
- Ehtesham et al., Survey of MCP/ACP/A2A/ANP, arXiv:2505.02279
- Li et al., A2ASecBench, ICLR 2026
- Zou et al., InterSAGE, arXiv:2608.13030
- Dangol, Communication-Graph Metadata, arXiv:2606.07150
- Kong et al., Survey of Agent Communication Security, arXiv:2506.19676

## License

MIT © 2026 Vaibhav Rathod — see `LICENSE` (if you use this work, cite it via `CITATION.cff`).
Research prototype — not audited for production use.
