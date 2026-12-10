import json
from collections import defaultdict, deque
from pathlib import Path
import relate

ROOT = Path(__file__).resolve().parent
DB_PATH = ROOT / "ieee123.rl"
DSS_MASTER = ROOT / "data" / "ieee123" / "IEEE123Master.dss"
QUERIES_PATH = ROOT / "queries.cypher"
OUT_PATH = ROOT / "validation_result.json"
TARGET_BUS_ID = "47"


def _load_q1_q2():
    queries = {}
    for block in [b.strip() for b in QUERIES_PATH.read_text(encoding="utf-8").split(";") if b.strip()]:
        lines = block.splitlines()
        key = lines[0].strip().split(":", 1)[0].lstrip("/ ").strip()
        queries[key] = "\n".join(l for l in lines if not l.lstrip().startswith("//")).strip()
    return queries["Q1"], queries["Q2"]


def _get_fault_and_winner():
    q1, q2 = _load_q1_q2()
    db = relate.Database(str(DB_PATH), read_only=True)
    try:
        fault_rows = db.execute("MATCH ()-[r:LINE {faulted: true}]-() RETURN DISTINCT r.id AS id").data
        fault_line = fault_rows[0]["id"]
        island_kva = db.execute(q1).data[0]["total_island_kva"]
        winner = db.execute(q2, {"target_bus_id": TARGET_BUS_ID, "island_load_kva": island_kva}).data[0]
    finally:
        db.close()
    return fault_line, winner["tie_switch"]


def _check_radiality(odd):
    adj = defaultdict(set)
    edge_count = 0
    for cls_prefix, names in [("Line.", odd.Lines.AllNames()), ("Transformer.", odd.Transformers.AllNames())]:
        for name in names:
            odd.Circuit.SetActiveElement(f"{cls_prefix}{name}")
            if not odd.CktElement.Enabled():
                continue
            if odd.CktElement.IsOpen(1, 0) or odd.CktElement.IsOpen(2, 0):
                continue
            buses = [b.split(".")[0].lower() for b in odd.CktElement.BusNames()[:2]]
            if len(buses) == 2 and buses[0] != buses[1]:
                u, v = buses
                if v not in adj[u]:
                    adj[u].add(v)
                    adj[v].add(u)
                    edge_count += 1

    visited = {"150"}
    q = deque(["150"])
    while q:
        u = q.popleft()
        for v in adj[u]:
            if v not in visited:
                visited.add(v)
                q.append(v)

    is_tree = len(visited) > 1 and edge_count == len(visited) - 1
    return is_tree, len(visited), edge_count


def validate():
    import opendssdirect as odd

    fault_line, winner_sw = _get_fault_and_winner()
    odd.Text.Command("Clear")
    odd.Text.Command(f'Compile "{DSS_MASTER.resolve()}"')
    odd.Text.Command("Edit Line.Sw7 Bus2=300")
    odd.Text.Command("Edit Line.Sw8 Bus2=94.1")
    odd.Text.Command("Open Line.Sw7 terminal=2")
    odd.Text.Command("Open Line.Sw8 terminal=2")
    for rc, delay in [("creg1a", 15), ("creg2a", 30), ("creg3a", 30), ("creg4a", 30), ("creg3c", 30), ("creg4b", 30), ("creg4c", 30)]:
        odd.Text.Command(f"RegControl.{rc}.maxtapchange=1 Delay={delay}")
    odd.Text.Command("Set MaxControlIter=30")
    odd.Text.Command("Solve")

    odd.Text.Command(f"Open Line.{fault_line} terminal=1")
    odd.Text.Command(f"Open Line.{fault_line} terminal=2")
    odd.Text.Command(f"Close Line.{winner_sw} terminal=2")
    odd.Text.Command("Solve")

    converged = bool(odd.Solution.Converged())
    pairs = [(n, v) for n, v in zip(odd.Circuit.AllNodeNames(), odd.Circuit.AllBusMagPu()) if v > 0.0]
    min_bus, min_pu = min(pairs, key=lambda x: x[1])
    max_bus, max_pu = max(pairs, key=lambda x: x[1])
    violations = [{"node": n, "pu": round(v, 4)} for n, v in pairs if v < 0.95 or v > 1.05]
    radial, energized_buses, closed_edges = _check_radiality(odd)
    voltage_pass = (0.95 <= min_pu) and (max_pu <= 1.05)

    result = {
        "fault_line": fault_line,
        "closed_tie_switch": winner_sw,
        "converged": converged,
        "radial": radial,
        "energized_buses": energized_buses,
        "closed_edges": closed_edges,
        "energized_nodes": len(pairs),
        "min_pu": round(min_pu, 4),
        "min_bus": min_bus,
        "max_pu": round(max_pu, 4),
        "max_bus": max_bus,
        "voltage_pass": voltage_pass,
        "violation_count": len(violations),
        "violations_sample": violations[:10],
        "passed": bool(converged and radial and voltage_pass),
    }
    OUT_PATH.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    return result


if __name__ == "__main__":
    res = validate()
    print(json.dumps(res, indent=2))

