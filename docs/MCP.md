# MCP server

SAPHIR ships a [Model Context Protocol](https://modelcontextprotocol.io/) server,
so any MCP-capable AI client — Claude Desktop, Cursor, Zed, a custom host — can
pair and exchange tasks without SAPHIR-specific glue code. The client sees six
tools; the server owns the session, the capability allow-list, and the audit
sidecar.

```bash
saphir mcp --demo          # self-contained: pairs with an in-process hotel bot
```

That command speaks JSON-RPC 2.0 over stdin/stdout and never needs a network
peer, which makes it the fastest way to check the install. Diagnostics go to
stderr; stdout carries protocol messages only.

## Configure a client

Print a ready-to-paste block:

```bash
saphir mcp --print-config
```

```json
{
  "mcpServers": {
    "saphir": {
      "command": "saphir",
      "args": ["mcp", "--agent", "saphir-agent",
               "--offers", "hotel.check,hotel.book"]
    }
  }
}
```

Paste it into the client's MCP configuration (for Claude Desktop, usually
`claude_desktop_config.json`) and restart the client. Use an absolute path to
the `saphir` executable if the client does not inherit your shell `PATH`.

!!! tip "Try it without a second device"
    Add `--demo` to the args and the server starts a loopback hotel agent in the
    same process. The model can then pair, book, and read the audit log with
    nothing else running.

## Transports

The MCP layer sits on the same harness transports as the CLI. Pick exactly one:

| Flags | Role | Use when |
|---|---|---|
| `--demo` | initiator | You want a working peer in-process, no network |
| `--connect HOST:PORT` | initiator | A `saphir serve` process is waiting |
| `--listen HOST:PORT` | responder | The MCP host should accept the connection |
| `--file-dir DIR --inbox A --peer-inbox B` | either | No ports, shared directory |

`--listen` accepts in the background, so the MCP server answers `initialize`
immediately and buffers the link handshake until the peer arrives. The older
blocking listener would have stalled the client before it could even list tools.

## Tools

| Tool | Arguments | Returns |
|---|---|---|
| `saphir_status` | — | Link state, peer DID, capabilities, verdict, byte counters |
| `saphir_pair` | — | Handshake result; auto-called by task tools when needed |
| `saphir_send_task` | `intent`, `slots`, optional `ontology` | Encrypted TASK plus its RESULT |
| `saphir_serve` | optional `timeout_s` | One inbound TASK executed by the local handler |
| `saphir_audit` | optional `limit` | Sidecar entries and the human transcript |
| `saphir_close` | — | Sends BYE, closes the link |

Each result is returned as MCP text content containing a JSON object, with
`isError` set when `ok` is false. `saphir_status` also populates
`structuredContent` for clients that prefer typed results.

## What a session looks like

```json
{"jsonrpc":"2.0","id":1,"method":"initialize","params":{}}
{"jsonrpc":"2.0","id":2,"method":"tools/call","params":{"name":"saphir_send_task",
 "arguments":{"intent":"hotel.book",
              "slots":{"date":"2026-11-02","room":"double","nights":2}}}}
```

```json
{"jsonrpc":"2.0","id":2,"result":{
  "content":[{"type":"text","text":"{\"ok\": true, \"intent\": \"hotel.book\", \"result\": {\"ok\": true, \"confirmation\": \"HB-2026-1142\", \"total\": 240}}"}],
  "isError":false}}
```

The booking really travelled as an AEAD-sealed CBOR frame; with `--audit
logs/mcp.jsonl` the same exchange is readable afterwards.

## Supported protocol surface

| Method | Behaviour |
|---|---|
| `initialize` | Returns protocol version `2024-11-05`, `tools` capability, server info |
| `notifications/initialized` | Accepted, no response (notifications never get one) |
| `ping` | Empty result |
| `tools/list` | The six tools with JSON-Schema `inputSchema` |
| `tools/call` | Dispatches to `ToolBridge` |
| anything else | JSON-RPC error `-32601`, so clients can distinguish "unsupported" from "hung" |

Malformed JSON returns `-32700`; a non-object request returns `-32600`. A tool
exception is reported as an error result and the server keeps running.

## Guardrails carry over

The MCP server does not add a bypass. Everything in
[the harness guardrails](HARNESS.md#guardrails-on-by-default) still applies:

- a responder only executes intents it advertised in HELLO;
- slot JSON is rejected above 120 B, before it can overflow the 200 B frame;
- handler exceptions become `{"ok": false}` results, not dropped links;
- replayed TASK frames are refused without execution;
- `--audit` writes every frame to JSONL.

## Troubleshooting

| Symptom | Likely cause |
|---|---|
| Client says the server exited immediately | `saphir` not on the client's `PATH`; use an absolute path |
| `saphir_status` never leaves `IDLE` | Nothing triggered a pair — call `saphir_pair`, or use `--demo` |
| `timeout: no RESULT ...` | Peer not on the other end of `--connect` / `--file-dir` |
| Errors about the transport at startup | Two transports given; choose one of `--demo`, `--connect`, `--listen`, `--file-dir` |
| Server works, model ignores it | The client did not load the tool list; check its MCP logs and restart it |
