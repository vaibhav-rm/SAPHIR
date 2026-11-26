import io
import json
import sys
import threading

sys.path.insert(0, "src")
from saphir.agents import ReceptionistAgent
from saphir.harness import (HarnessConfig, LoopbackTransport, SaphirHarness,
                            TcpListenTransport, TcpTransport, ToolBridge)
from saphir.harness.mcp import McpServer, claude_desktop_config


def make_server(handler=None, offers=("hotel.check", "hotel.book")):
    ab, ba = LoopbackTransport.pair()
    caller = SaphirHarness(HarnessConfig("caller", role="initiator",
                                         need="hotel.book", transport=ab,
                                         timeout=2.0))
    responder = SaphirHarness(HarnessConfig(
        "server", role="responder", offers=offers, transport=ba, timeout=2.0,
        handler=handler or ReceptionistAgent().handle_task))

    def run():
        try:
            responder.pair()
            for _ in range(2):
                if responder.serve_one(timeout=2.0).get("closed"):
                    break
        except Exception:
            pass

    threading.Thread(target=run, daemon=True).start()
    return McpServer(ToolBridge(caller, outbound_intents=("hotel.book",)),
                     log=lambda msg: None)


def rpc(server, method, params=None, msg_id=1):
    req = {"jsonrpc": "2.0", "id": msg_id, "method": method}
    if params is not None:
        req["params"] = params
    return server.handle(req)


def test_initialize_reports_tools_capability():
    res = rpc(make_server(), "initialize", {})["result"]
    assert res["protocolVersion"] == "2024-11-05"
    assert res["serverInfo"]["name"] == "saphir"
    assert res["capabilities"]["tools"]["listChanged"] is False
    assert "saphir_send_task" in res["instructions"]


def test_tools_list_uses_input_schema_shape():
    tools = rpc(make_server(), "tools/list")["result"]["tools"]
    names = [t["name"] for t in tools]
    assert names == ["saphir_status", "saphir_pair", "saphir_send_task",
                     "saphir_serve", "saphir_audit", "saphir_close"]
    send = next(t for t in tools if t["name"] == "saphir_send_task")
    assert send["inputSchema"]["required"] == ["intent", "slots"]
    assert "function" not in send  # MCP shape, not the OpenAI wrapper


def test_tools_call_books_over_the_link():
    server = make_server()
    res = rpc(server, "tools/call", {"name": "saphir_send_task",
                                     "arguments": {
                                         "intent": "hotel.book",
                                         "slots": {"date": "2026-11-02",
                                                   "room": "double", "nights": 2}}})
    payload = json.loads(res["result"]["content"][0]["text"])
    assert res["result"]["isError"] is False
    assert payload["result"]["confirmation"].startswith("HB-")


def test_tools_call_marks_failures_as_errors():
    server = make_server()
    res = rpc(server, "tools/call", {"name": "saphir_send_task",
                                     "arguments": {"intent": "hotel.book",
                                                   "slots": {"name": "x" * 400}}})
    assert res["result"]["isError"] is True
    assert "200B" in res["result"]["content"][0]["text"]


def test_notifications_get_no_response_and_unknown_methods_error():
    server = make_server()
    assert server.handle({"jsonrpc": "2.0", "method": "notifications/initialized"}) is None
    err = server.handle({"jsonrpc": "2.0", "id": 9, "method": "resources/list"})
    assert err["error"]["code"] == -32601
    assert rpc(server, "ping")["result"] == {}


def test_serve_forever_writes_one_json_line_per_response():
    server = make_server()
    stdin = io.StringIO("\n".join([
        json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize"}),
        "not json",
        json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list"}),
    ]) + "\n")
    stdout = io.StringIO()
    server.stdin, server.stdout = stdin, stdout
    assert server.serve_forever() == 0
    lines = [json.loads(x) for x in stdout.getvalue().splitlines()]
    assert [x["id"] for x in lines] == [1, None, 2]
    assert lines[1]["error"]["code"] == -32700
    assert len(lines[2]["result"]["tools"]) == 6


def test_listen_transport_accepts_in_background():
    t = TcpListenTransport("127.0.0.1", 0)
    try:
        assert t.connected is False
        peer = TcpTransport.connect("127.0.0.1", t.port, timeout=2)
        assert t.recv(timeout=2) is None  # connected, no frame yet
        peer.send(b"\x00\x00\x00\x02hi")
        assert t.recv(timeout=2) == b"\x00\x00\x00\x02hi"
        t.send(b"\x00\x00\x00\x02ok")
        assert peer.recv(timeout=2) == b"\x00\x00\x00\x02ok"
        peer.close()
    finally:
        t.close()


def test_claude_desktop_config_snippet():
    cfg = json.loads(claude_desktop_config())
    assert cfg["mcpServers"]["saphir"]["command"] == "saphir"
    assert cfg["mcpServers"]["saphir"]["args"] == ["mcp", "--demo"]
