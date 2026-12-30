"""Lets Claude Code or Codex use Neo's computer tools: a small MCP server that passes on calls.

The program starts it for one run, with the path of that run's ticket: where Neo listens and
a secret that is good for this run only. It decides nothing. Neo checks every call by the
same rules as its own agent's, and asks the person in the same way (``lend.py``).

It must run with a bare Python, so it imports nothing of Neo's.
"""

from __future__ import annotations

import json
import sys
import urllib.error
import urllib.request

#: Longer than anyone takes to answer a question on the screen.
ANSWER_SECONDS = 24 * 3600


def _ask(ticket: dict, what: dict) -> dict:
    request = urllib.request.Request(
        ticket["address"],
        data=json.dumps(what).encode(),
        headers={"Content-Type": "application/json", "X-Neo-Ticket": ticket["secret"]},
    )
    # Never through a proxy the person may have set: this stays on the computer.
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(request, timeout=ANSWER_SECONDS) as answer:
            return json.load(answer)
    except urllib.error.HTTPError as exc:
        return {"text": f"Neo refused the call ({exc.code}).", "failed": True}
    except (OSError, ValueError) as exc:
        return {"text": f"Neo did not answer ({exc}).", "failed": True}


def reply(message: dict, ask) -> dict | None:
    """The answer to one message. ``ask`` carries a call to Neo. A notice wants no answer."""

    if "id" not in message or "method" not in message:
        return None
    result = _result(ask, message["method"], message.get("params") or {})
    if result is None:
        wrong = {"code": -32601, "message": "Neo does not know this method."}
        return {"jsonrpc": "2.0", "id": message["id"], "error": wrong}
    return {"jsonrpc": "2.0", "id": message["id"], "result": result}


def _result(ask, method: str, given: dict) -> dict | None:
    if method == "initialize":
        return {
            "protocolVersion": given.get("protocolVersion") or "2025-06-18",
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "neo", "version": "1"},
        }
    if method == "ping":
        return {}
    if method == "tools/list":
        return {"tools": ask({"tool": ""}).get("tools") or []}
    if method == "tools/call":
        answer = ask(
            {"tool": given.get("name") or "", "arguments": given.get("arguments") or {}}
        )
        return {
            "content": [{"type": "text", "text": answer.get("text") or ""}],
            "isError": bool(answer.get("failed")),
        }
    return None


def main() -> None:
    with open(sys.argv[1], encoding="utf-8") as handle:
        ticket = json.load(handle)
    reader = open(sys.stdin.fileno(), encoding="utf-8", newline="\n", closefd=False)
    writer = open(sys.stdout.fileno(), "w", encoding="utf-8", newline="\n", closefd=False)
    for raw in reader:
        if not raw.strip():
            continue
        answer = reply(json.loads(raw), lambda what: _ask(ticket, what))
        if answer is None:
            continue
        writer.write(json.dumps(answer, ensure_ascii=False) + "\n")
        writer.flush()


if __name__ == "__main__":
    main()
