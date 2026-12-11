import json
import re
from pathlib import Path
import relate

ROOT = Path(__file__).resolve().parent
DB_PATH = ROOT / "ieee123.rl"
QUERIES_PATH = ROOT / "queries.cypher"
OUT_PATH = ROOT / "plan_output.json"
HTML_PATH = ROOT / "view_plan.html"
TARGET_BUS_ID = "47"

NODES_CYPHER = """
MATCH (b:Bus)
OPTIONAL MATCH (b)-[:SERVES]->(cl:CriticalLoad)
OPTIONAL MATCH (l:LockoutTag {active: true})-[:LOCKS_OUT]->(b)
MATCH (sub:Substation {status: 'ENERGIZED'})
WITH b, cl, l,
     EXISTS {
       MATCH p = (sub)((:Bus)-[:LINE|TIE_SWITCH]-(:Bus)){0,30}(b)
       WHERE ALL(r IN relationships(p) WHERE r.faulted = false AND (type(r) = 'LINE' OR r.status = 'CLOSED'))
     } AS energized
RETURN b.id AS id,
       b.x AS x,
       b.y AS y,
       b.kv_base AS kv_base,
       b.load_kva AS load_kva,
       b.zone AS zone,
       ('Substation' IN labels(b)) AS is_substation,
       energized,
       cl.name AS critical_load,
       l.id AS loto_id,
       l.crew_id AS loto_crew,
       l.reason AS loto_reason
ORDER BY b.id
"""

EDGES_CYPHER = """
MATCH (u:Bus)-[r:LINE|TIE_SWITCH]->(v:Bus)
RETURN r.id AS id,
       type(r) AS rel_type,
       u.id AS source,
       v.id AS target,
       r.faulted AS faulted,
       r.status AS status,
       r.normal_state AS normal_state,
       r.kva_limit AS kva_limit,
       r.current_kva AS current_kva,
       r.length_ft AS length_ft
ORDER BY r.id
"""

BUS_TELEMETRY_CYPHER = """
MATCH (sub:Substation {status: 'ENERGIZED'}), (b:Bus)
OPTIONAL MATCH p = (sub)((:Bus)-[:LINE|TIE_SWITCH]-(:Bus)){0,40}(b)
WHERE ALL(r IN relationships(p) WHERE NOT (r.id IN $fault_ids))
  AND NONE(n IN nodes(p) WHERE n.id IN $loto_buses)
  AND size([r IN relationships(p) WHERE type(r) = 'TIE_SWITCH' AND r.status = 'OPEN']) <= 1
WITH b, p,
     [r IN relationships(p) WHERE type(r) = 'TIE_SWITCH' AND r.status = 'OPEN'] AS opens,
     reduce(m = 1e9, r IN relationships(p) |
       CASE WHEN (r.kva_limit - r.current_kva) < m
            THEN (r.kva_limit - r.current_kva) ELSE m END
     ) AS bottleneck_kva,
     reduce(d = 0.0, r IN relationships(p) | d + coalesce(r.length_ft, 0.0)) AS dist_ft
WHERE p IS NULL OR size(opens) = 0 OR opens[0].id IN $legal_switches
WITH b, size(opens) AS open_ties, length(p) AS hops,
     round(dist_ft, 1) AS dist_ft, round(bottleneck_kva, 1) AS bottleneck_kva,
     CASE WHEN size(opens) > 0 THEN opens[0].id ELSE null END AS via_sw
ORDER BY b.id, open_ties ASC, hops ASC, bottleneck_kva DESC
WITH b.id AS id,
     head(collect(CASE WHEN hops IS NULL THEN null ELSE {
       hops: hops,
       dist_ft: dist_ft,
       open_ties: open_ties,
       bottleneck_kva: bottleneck_kva,
       via_sw: via_sw
     } END)) AS best
RETURN id, best
"""


def load_queries():
    queries = {}
    for block in [b.strip() for b in QUERIES_PATH.read_text(encoding="utf-8").split(";") if b.strip()]:
        lines = block.splitlines()
        key = lines[0].strip().split(":", 1)[0].lstrip("/ ").strip()
        queries[key] = "\n".join(l for l in lines if not l.lstrip().startswith("//")).strip()
    return queries


def main():
    queries = load_queries()
    db = relate.Database(str(DB_PATH), read_only=True)
    try:
        r1 = db.execute(queries["Q1"])
        blast = r1.data[0]
        island_kva = blast["total_island_kva"]
        params = {"target_bus_id": TARGET_BUS_ID, "island_load_kva": island_kva}
        r2 = db.execute(queries["Q2"], params)
        r3 = db.execute(queries["Q3"], params)
        r4 = db.execute(queries["Q4"], {"target_bus_id": TARGET_BUS_ID})
        nodes = db.execute(NODES_CYPHER).data
        edges = db.execute(EDGES_CYPHER).data
        fault_ids = sorted({e["id"] for e in edges if e["faulted"]})
        loto_buses = sorted({n["id"] for n in nodes if n["loto_id"]})
        legal_switches = [w["tie_switch"] for w in r2.data]
        r_tel = db.execute(
            BUS_TELEMETRY_CYPHER,
            {"fault_ids": fault_ids, "loto_buses": loto_buses, "legal_switches": legal_switches},
        )
        bus_telemetry = {row["id"]: row["best"] for row in r_tel.data if row["best"] is not None}
    finally:
        db.close()

    payload = {
        "database": DB_PATH.name,
        "target_bus_id": TARGET_BUS_ID,
        "fault_ids": fault_ids,
        "loto_buses": loto_buses,
        "blast_radius": blast,
        "winner": r2.data,
        "rejected": r3.data,
        "loto_audit": r4.data,
        "timings_ms": {
            "Q1": round(r1.elapsed_ms, 3),
            "Q2": round(r2.elapsed_ms, 3),
            "Q3": round(r3.elapsed_ms, 3),
            "Q4": round(r4.elapsed_ms, 3),
        },
        "nodes": nodes,
        "edges": edges,
        "bus_telemetry": bus_telemetry,
    }
    encoded = json.dumps(payload, indent=2)
    OUT_PATH.write_text(encoded + "\n", encoding="utf-8")

    if HTML_PATH.exists():
        html = HTML_PATH.read_text(encoding="utf-8")
        safe_json = json.dumps(payload).replace("</", "<\\/")
        updated = re.sub(
            r'(<script id="plan-data" type="application/json">).*?(</script>)',
            lambda m: f"{m.group(1)}{safe_json}{m.group(2)}",
            html,
            flags=re.S,
        )
        HTML_PATH.write_text(updated, encoding="utf-8")

    print(f"Wrote {OUT_PATH.name}: {len(nodes)} nodes, {len(edges)} edges, winner={[w['tie_switch'] for w in r2.data]}, rejected={[x['tie_switch'] for x in r3.data]}")


if __name__ == "__main__":
    main()

