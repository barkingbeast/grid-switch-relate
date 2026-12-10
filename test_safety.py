import hashlib
import subprocess
from pathlib import Path
import pytest
import relate

ROOT = Path(__file__).resolve().parent
DB_PATH = ROOT / "ieee123.rl"
QUERIES_PATH = ROOT / "queries.cypher"
TARGET_BUS_ID = "47"


def load_queries():
    queries = {}
    blocks = [b.strip() for b in QUERIES_PATH.read_text(encoding="utf-8").split(";") if b.strip()]
    for block in blocks:
        lines = block.splitlines()
        header = lines[0].strip()
        key = header.split(":", 1)[0].lstrip("/ ").strip()
        cypher = "\n".join(l for l in lines if not l.lstrip().startswith("//")).strip()
        queries[key] = cypher
    return queries


QUERIES = load_queries()


@pytest.fixture(scope="module")
def ro_db():
    db = relate.Database(str(DB_PATH), read_only=True)
    yield db
    db.close()


def test_load_conservation(ro_db):
    res = ro_db.execute(
        "MATCH (sub:Substation {id: '150'})-[r:LINE]->(:Bus) "
        "WITH round(r.current_kva, 2) AS root_flow "
        "MATCH (b:Bus) "
        "RETURN root_flow, round(sum(b.load_kva), 2) AS total_spot_load"
    )
    row = res.data[0]
    assert row["root_flow"] > 0
    assert abs(row["root_flow"] - row["total_spot_load"]) < 0.05


def test_blast_radius(ro_db):
    res = ro_db.execute(QUERIES["Q1"])
    assert len(res.data) == 1
    row = res.data[0]
    assert row["isolated_buses"] == 18
    assert row["total_island_kva"] == 891.9
    assert "Mercy General Hospital" in row["dark_critical_loads"]


def test_legal_restoration_winner(ro_db):
    island_kva = ro_db.execute(QUERIES["Q1"]).data[0]["total_island_kva"]
    res = ro_db.execute(
        QUERIES["Q2"],
        {"target_bus_id": TARGET_BUS_ID, "island_load_kva": island_kva},
    )
    assert len(res.data) == 1
    winner = res.data[0]
    assert winner["tie_switch"] == "Sw7"
    assert winner["remaining_headroom_kva"] >= 0
    path = winner["restoration_path"]
    assert path[0] == "150"
    assert path[-1] == TARGET_BUS_ID
    assert len(path) == winner["hops"] + 1
    for u, v in zip(path, path[1:]):
        edge = ro_db.execute(
            "MATCH (:Bus {id: $u})-[r:LINE|TIE_SWITCH]-(:Bus {id: $v}) "
            "WHERE r.faulted = false RETURN type(r) AS t",
            {"u": u, "v": v},
        ).data
        assert edge, f"Non-contiguous hop {u} -> {v}"


def test_rejected_path_diagnostics(ro_db):
    island_kva = ro_db.execute(QUERIES["Q1"]).data[0]["total_island_kva"]
    res = ro_db.execute(
        QUERIES["Q3"],
        {"target_bus_id": TARGET_BUS_ID, "island_load_kva": island_kva},
    )
    assert len(res.data) == 2
    p1, p2 = res.data
    assert p1["tie_switch"] == "Sw10"
    assert p1["rejection_reason"] == "LOTO_BLOCKED"
    assert "LOTO-412" in p1["blocking_tags"]
    assert p2["tie_switch"] == "Sw9"
    assert p2["rejection_reason"] == "THERMAL_OVERLOAD"
    assert p2["margin_kva"] < 0


def test_lateral_loto_audit(ro_db, tmp_path):
    clean = ro_db.execute(QUERIES["Q4"], {"target_bus_id": TARGET_BUS_ID})
    assert clean.data == []

    clone_path = tmp_path / "ieee123_loto.rl"
    proc = subprocess.run(
        ["relate", "clone", str(DB_PATH), str(clone_path)],
        capture_output=True,
        text=True,
        check=True,
    )
    assert proc.returncode == 0

    rw_db = relate.Database(str(clone_path))
    try:
        rw_db.execute(
            "MATCH (b:Bus {id: '39'}) "
            "CREATE (:LockoutTag {id: 'LOTO-999', crew_id: 'CREW-12', active: true, reason: 'Lateral crew work'})"
            "-[:LOCKS_OUT {placed_at: '2026-12-11T03:00:00Z'}]->(b)"
        )
        rw_db.flush()
        blocked = rw_db.execute(QUERIES["Q4"], {"target_bus_id": TARGET_BUS_ID})
        assert len(blocked.data) == 1
        assert blocked.data[0]["blocking_tag"] == "LOTO-999"
        assert blocked.data[0]["lateral_bus"] == "39"
    finally:
        rw_db.close()


def test_cli_readonly_lock():
    before_sha = hashlib.sha256(DB_PATH.read_bytes()).hexdigest()
    proc = subprocess.run(
        ["relate", "query", "--database", str(DB_PATH), "--read-only"],
        input=QUERIES["Q5"],
        capture_output=True,
        text=True,
    )
    after_sha = hashlib.sha256(DB_PATH.read_bytes()).hexdigest()
    assert proc.returncode == 6
    assert "WriteOnReadOnlyAccessDatabase" in (proc.stderr + proc.stdout)
    assert before_sha == after_sha


def test_mcp_readonly_enforcement():
    from mcp_smoke_test import run_mcp_smoke_test

    out = run_mcp_smoke_test()
    assert "Sw7" in out["responses"][3]["result"]["content"][0]["text"]
    assert out["responses"][4]["result"]["isError"] is True
    assert "Only MATCH queries are allowed for read-query" in out["responses"][4]["result"]["content"][0]["text"]


def test_opendss_ac_powerflow():
    pytest.importorskip("opendssdirect")
    from opendss_validate import validate

    res = validate()
    assert res["converged"] is True
    assert res["radial"] is True
    assert 0.95 <= res["min_pu"] and res["max_pu"] <= 1.05

