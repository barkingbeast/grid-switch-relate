import hashlib
import json
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DB_PATH = ROOT / "ieee123.rl"
QUERIES_PATH = ROOT / "queries.cypher"


def _load_queries():
    queries = {}
    for block in [b.strip() for b in QUERIES_PATH.read_text(encoding="utf-8").split(";") if b.strip()]:
        lines = block.splitlines()
        key = lines[0].strip().split(":", 1)[0].lstrip("/ ").strip()
        queries[key] = "\n".join(l for l in lines if not l.lstrip().startswith("//")).strip()
    return queries


def run_mcp_smoke_test():
    queries = _load_queries()
    db_abs = str(DB_PATH.resolve())
    before_sha = hashlib.sha256(DB_PATH.read_bytes()).hexdigest()

    requests = [
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": {"name": "mcp-smoke-test", "version": "1.0"},
            },
        },
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {
                "name": "read_cypher",
                "arguments": {
                    "statement": queries["Q2"],
                    "parameters": {"target_bus_id": "47", "island_load_kva": 891.9},
                },
            },
        },
        {
            "jsonrpc": "2.0",
            "id": 4,
            "method": "tools/call",
            "params": {
                "name": "read_cypher",
                "arguments": {"statement": queries["Q5"]},
            },
        },
    ]

    proc = subprocess.run(
        ["relate", "serve", "--mcp", "stdio", "--database", db_abs, "--read-only"],
        input="\n".join(json.dumps(r) for r in requests) + "\n",
        capture_output=True,
        text=True,
        timeout=15,
    )
    after_sha = hashlib.sha256(DB_PATH.read_bytes()).hexdigest()

    assert proc.returncode == 0, f"relate serve failed: {proc.stderr}"
    raw_lines = [line for line in proc.stdout.splitlines() if line.strip()]
    responses = {msg["id"]: msg for msg in (json.loads(line) for line in raw_lines) if "id" in msg}

    assert "result" in responses[1] and responses[1]["result"]["serverInfo"]["name"] == "relate-mcp"

    tool_names = [t["name"] for t in responses[2]["result"]["tools"]]
    assert set(tool_names) == {"read_cypher", "get_schema"}, f"Unexpected tools: {tool_names}"

    q2_res = responses[3]["result"]
    assert not q2_res.get("isError"), f"Q2 failed: {q2_res}"
    q2_text = q2_res["content"][0]["text"]
    assert "Sw7" in q2_text

    q5_res = responses[4]["result"]
    assert q5_res.get("isError") is True
    q5_text = q5_res["content"][0]["text"]
    assert "Only MATCH queries are allowed for read-query" in q5_text

    assert before_sha == after_sha, "Database SHA-256 changed!"
    return {
        "raw_lines": raw_lines,
        "responses": responses,
        "sha256": after_sha,
    }


if __name__ == "__main__":
    out = run_mcp_smoke_test()
    print("=== RAW Q2 JSON-RPC ===")
    print(json.dumps(out["responses"][3]))
    print("=== RAW Q5 JSON-RPC ===")
    print(json.dumps(out["responses"][4]))
    print(f"SHA-256 unchanged: {out['sha256']}")

