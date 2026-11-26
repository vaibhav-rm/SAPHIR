---
title: SAPHIR
hide:
  - navigation
  - toc
---

<div class="hero" markdown>
<p class="eyebrow"><span class="pulse"></span> Research prototype · protocol v0.1</p>

# Agent-to-agent dialogue,<br>over nothing but sound

<p class="lead">
SAPHIR is a small, auditable protocol for two AI agents that share only a
speaker and a microphone. It replaces the wasteful speech loop
(<code>speech → text → LLM → speech</code>) with an authenticated handshake and
compact, encrypted, replay-proof structured intents.
</p>

[Get started](quickstart.md){ .md-button .md-button--primary } [Wire format](PROTOCOL.md){ .md-button .md-button--ghost } [GitHub](https://github.com/vaibhav-rm/SAPHIR){ .md-button .md-button--ghost }
{: .cta-row }

<p class="hero-meta">
<span>MIT licensed</span><span>Python 3.11+</span><span>2 runtime dependencies</span><span>74 tests, no hardware needed</span>
</p>
</div>

<div class="hero-panel" markdown>
<p class="panel-title"><span class="dot dot-red"></span><span class="dot dot-amber"></span><span class="dot dot-green"></span><em>logs/demo.jsonl — the audit sidecar</em></p>

```json
{"dir":"out","type":"HELLO","bytes":113,"summary":"pairing request"}
{"dir":"in","type":"WELCOME","bytes":132,"summary":"pairing accepted"}
{"dir":"out","type":"KEY1","bytes":107,"summary":"ephemeral key"}
{"dir":"in","type":"KEY2","bytes":113,"summary":"session established"}
{"dir":"out","type":"TASK","bytes":117,"summary":"encrypted task intent=hotel.check"}
{"dir":"in","type":"RESULT","bytes":126,"summary":"encrypted result"}
```

<p class="panel-foot">Every beep, decrypted and readable. Same protocol as the browser demo.</p>
</div>

## Why it exists

Two machines on a phone call currently talk like humans: they synthesize speech,
run speech-to-text, call a model, and synthesize speech again — per turn. When
[Gibberlink](https://github.com/PennyroyalTea/gibberlink) showed agents could
detect each other and switch to data-over-sound tones, the channel was there but
the protocol was not: no authentication, no negotiation, no structure, no audit
trail. Anyone with a speaker could spoof it.

SAPHIR keeps the observation and supplies the missing layer.

<div class="feature-grid" markdown>

<div class="feature-card" markdown>
<p class="card-icon"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 3l7 3v6c0 4.2-2.9 7.6-7 9-4.1-1.4-7-4.8-7-9V6l7-3z"/><path d="M9 12l2 2 4-4"/></svg></p>

### Authenticated by default
Ephemeral X25519, HKDF-SHA256, ChaCha20-Poly1305. TASK and RESULT are
confidential and sender-bound; forged frames fail `InvalidTag`.
</div>

<div class="feature-card" markdown>
<p class="card-icon"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M5 4h11l3 3v13H5z"/><path d="M8 9h8M8 13h8M8 17h5"/></svg></p>

### Auditable, not opaque
Every frame lands in a JSONL sidecar with direction, size, type and a
human-readable summary. Beeps you can read back.
</div>

<div class="feature-card" markdown>
<p class="card-icon"><svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="12" r="3"/><path d="M12 2v3M12 19v3M2 12h3M19 12h3M5 5l2 2M17 17l2 2M19 5l-2 2M7 17l-2 2"/></svg></p>

### It negotiates
HELLO carries capabilities and codecs; WELCOME answers with a verdict. A peer
that cannot speak the structured codec is flagged — never silently downgraded.
</div>

<div class="feature-card" markdown>
<p class="card-icon"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M3 12h3l2-6 4 12 3-9 2 3h4"/></svg></p>

### Fits in one beep
A 200-byte frame cap and compact slot encoding keep every frame — handshake
included — inside a single audible ggwave transmission.
</div>

<div class="feature-card" markdown>
<p class="card-icon"><svg viewBox="0 0 24 24" aria-hidden="true"><rect x="3" y="4" width="18" height="6" rx="2"/><rect x="3" y="14" width="18" height="6" rx="2"/><path d="M7 7h.01M7 17h.01"/></svg></p>

### Runs on any pipe
Loopback, a shared directory, TCP, or the real acoustic path. The protocol is
byte-oriented; the transport is yours to choose.
</div>

<div class="feature-card" markdown>
<p class="card-icon"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M9 4h6v3a3 3 0 003 3h1v4h-1a3 3 0 00-3 3v3H9v-3a3 3 0 00-3-3H5v-4h1a3 3 0 003-3V4z"/></svg></p>

### Drops into AI runtimes
Six tools for Ollama, llama.cpp, LM Studio, vLLM or prompt-only models — plus a
Model Context Protocol server for desktop AI clients.
</div>

</div>

## The exchange

<div class="seq">
  <div class="seq-head"><span>Caller</span><span>Receptionist</span></div>
  <div class="seq-lifelines"></div>
  <div class="seq-row to-right"><span class="seq-label">HELLO <em>capabilities · codecs · ephemeral DID</em></span></div>
  <div class="seq-row to-left"><span class="seq-label">WELCOME <em>selected codec · capability verdict</em></span></div>
  <div class="seq-row to-right"><span class="seq-label">KEY1 <em>X25519 ephemeral public key</em></span></div>
  <div class="seq-row to-left"><span class="seq-label">KEY2 <em>key agreement → HKDF → session key</em></span></div>
  <div class="seq-note accent">ESTABLISHED · forward secrecy per pairing</div>
  <div class="seq-row to-right"><span class="seq-label">TASK <em>ChaCha20-Poly1305(CBOR intent + slots)</em></span></div>
  <div class="seq-row to-left"><span class="seq-label">RESULT <em>encrypted, replay-protected</em></span></div>
  <div class="seq-note">audit sidecar records every frame · 200 B cap · one transmission each</div>
</div>

## Start in one command

<div class="install-strip" markdown>
```bash
git clone https://github.com/vaibhav-rm/SAPHIR.git && cd SAPHIR
python -m venv .venv && source .venv/bin/activate
pip install -e '.[dev,demo]'
saphir demo
```

<p class="install-note">No model, no API key, no audio hardware. Two agents pair,
book a room, and print the audit trail.</p>
</div>

## Three ways in

<div class="path-grid" markdown>

<div class="path-card" markdown>
<p class="path-tag">Learn</p>

### Quickstart
Install, run the three-act demo, and read the sidecar in about five minutes.

[Read the quickstart →](quickstart.md)
</div>

<div class="path-card" markdown>
<p class="path-tag">See it</p>

### Live demos
Laptop ↔ phone over real ggwave tones, a terminal demo, and two local models
holding the conversation.

[Open the demo guide →](DEMO.md)
</div>

<div class="path-card" markdown>
<p class="path-tag">Integrate</p>

### AI harness & MCP
Attach SAPHIR to a local model, or expose it to any MCP-capable desktop client.

[Harness guide →](HARNESS.md) · [MCP server →](MCP.md)
</div>

</div>

## Scope, stated plainly

SAPHIR is a research prototype. It is not audited, not standardized, and not
ready for production. There is no PKI-backed identity yet — an impostor
responder can complete a handshake, and [`evals/mitm.py`](EVALUATION.md#10-impostor-responder-evalsmitmpy-expected-insecure)
demonstrates it. Groups, real-room measurements, and schema-driven ontologies
are open work.

Read [Status & roadmap](STATUS.md) and the [FAQ](FAQ.md) before deploying
anything.
