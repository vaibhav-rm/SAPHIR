# CLI reference

Two commands are installed by the package:

| Command | Purpose |
|---|---|
| `saphir` | The protocol harness: demo, service side, model-driven agent, MCP server |
| `saphir-web` | The browser demo: HTTPS server, LAN URLs, and QR codes for a phone |

Both are also runnable from a checkout without installing console scripts:

```bash
PYTHONPATH=src python -m saphir.harness <command>
PYTHONPATH=src python -m saphir.webdemo
```

## `saphir`

```text
saphir {demo,mcp,serve,agent} [options]
```

### `saphir demo`

Two in-process agents pair, exchange a `hotel.check` and a `hotel.book`, and
print the tool trace and sidecar. No model, no network, no audio hardware.

| Flag | Default | Meaning |
|---|---|---|
| `--audit PATH` | off | Write the JSONL sidecar here |
| `--timeout SEC` | `10` | Frame timeout |

Exit code is `0` only if every tool call succeeded.

### `saphir serve`

The service side of a link: advertises capabilities, runs a handler for each
inbound TASK, and replies with an encrypted RESULT.

| Flag | Default | Meaning |
|---|---|---|
| `--agent ID` | `saphir-agent` | Local agent id sent in HELLO |
| `--offers LIST` | `hotel.check,hotel.book` | Comma-separated intents this side executes |
| `--handler NAME` | `hotel` | `hotel`, `taxi`, or `echo` |
| `--ontology TAG` | `saphir-hotel-v1` | Ontology label for sealed tasks |
| `--listen HOST:PORT` | — | Accept one peer |
| `--file-dir DIR` | — | Shared-directory transport |
| `--inbox NAME` / `--peer-inbox NAME` | — | Inbox subdirectories for `--file-dir` |
| `--audit PATH` | off | JSONL sidecar |
| `--did DID` | ephemeral | Stable DID; enables resumption |
| `--identity PATH` | off | Static X25519 key (created if missing); enables authenticated handshakes + SAS |
| `--trust PATH` | off | TOFU pin file; a changed peer key aborts the handshake |
| `--timeout SEC` | `10` | Frame timeout |
| `--count N` | `0` (until closed) | Stop after N tasks |

### `saphir agent`

The initiator side, driven by a local model through six tools.

| Flag | Default | Meaning |
|---|---|---|
| `--goal TEXT` | required | What the model should accomplish |
| `--need INTENT` | `hotel.book` | Outbound intent advertised in HELLO |
| `--backend NAME` | `ollama` | `ollama`, `openai`, or `prompted` |
| `--model ID` | `qwen2.5:1.5b` | Model identifier |
| `--host URL` | `http://localhost:11434` | Ollama host |
| `--base-url URL` | `http://localhost:8080/v1` | OpenAI-compatible base URL (include `/v1`) |
| `--api-key KEY` | env | API key for the OpenAI-compatible backend |
| `--max-steps N` | `8` | Bound on tool-calling turns |
| `--connect HOST:PORT` | — | Peer service side |
| `--file-dir DIR` + inboxes | — | Shared-directory transport |
| `--agent ID`, `--audit`, `--did`, `--identity`, `--trust`, `--timeout` | as above | Shared options |

Both sides must pass `--identity` to get an authenticated session; an
authenticated side refuses to downgrade to a peer without one. See
[Identity](IDENTITY.md).

Exit code is `1` if any tool call failed, `2` if the transport or backend could
not start.

### `saphir mcp`

A Model Context Protocol server on stdio. See the [MCP guide](MCP.md).

| Flag | Default | Meaning |
|---|---|---|
| `--demo` | off | Pair with an in-process hotel peer, no network |
| `--connect HOST:PORT` | — | Act as initiator toward a running `saphir serve` |
| `--listen HOST:PORT` | — | Act as responder, accepting in the background |
| `--file-dir DIR` + inboxes | — | Shared-directory transport |
| `--print-config` | off | Print an MCP client JSON block and exit |
| `--offers LIST` | `hotel.check,hotel.book` | Advertised intents |
| `--handler NAME` | `hotel` | Handler used when acting as responder |
| `--need INTENT` | `hotel.book` | Outbound intent for the tool descriptions |
| `--agent`, `--audit`, `--did`, `--timeout` | as above | Shared options |

`--demo` is the only mode that needs no second process.

## `saphir-web`

Serves the browser demo over HTTPS with a throwaway certificate, prints the LAN
URLs and QR codes, and exits on `Ctrl+C`.

| Flag | Default | Meaning |
|---|---|---|
| `--host ADDR` | `0.0.0.0` | Bind address |
| `--address IP` | auto-detected | Address advertised in URLs and the certificate |
| `--port N` | `8443` | HTTPS port |
| `--http` | off | Plain HTTP for localhost-only use |
| `--cert FILE` / `--key FILE` | generated | Use a trusted certificate (e.g. from `mkcert`) |
| `--no-qr` | off | Skip QR codes |
| `--open` | off | Open the role picker in a browser |
| `--wsl-forward` | off | Add the Windows port forward and firewall rule (WSL2, one UAC prompt) |

Roles are selected by query string: `?role=caller`, `?role=receptionist`,
`?role=both`.

## Environment variables

| Variable | Used by | Meaning |
|---|---|---|
| `SAPHIR_BACKEND` | `saphir agent` | Default for `--backend` |
| `SAPHIR_MODEL` | `saphir agent` | Default for `--model` |
| `SAPHIR_BASE_URL` | `saphir agent` | Default for `--base-url` |
| `SAPHIR_API_KEY` | `saphir agent` | Default for `--api-key` |
| `OLLAMA_HOST` | `saphir agent` | Default for `--host` |

## Exit codes

| Code | Meaning |
|---|---|
| `0` | Success |
| `1` | The run completed but at least one tool call failed |
| `2` | Transport or model backend could not be opened |
| non-zero from `argparse` | Bad arguments; the message names the offending flag |
