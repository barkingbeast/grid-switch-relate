import math
import re
import shutil
from collections import defaultdict, deque
from pathlib import Path
import relate

ROOT = Path(__file__).resolve().parent
DATA_DIR = ROOT / "data" / "ieee123"
SCENARIO_PATH = ROOT / "scenarios" / "hospital_outage.cypher"
DB_PATH = ROOT / "ieee123.rl"

NOMINAL_KV = 4.16
V_LN_KV = NOMINAL_KV / math.sqrt(3.0)
EMERG_FACTOR = 1.5

# Standard IEEE 123-Node conductor normal ampacities (A)
LINECODE_NORM_AMPS = {
    **{str(i): 530.0 for i in range(1, 9)},   # 336,400 26/7 ACSR
    **{str(i): 230.0 for i in range(9, 12)},  # 1/0 ACSR 1-phase lateral
    "12": 165.0,                              # 1/0 AA TS underground
}


def kva_rating(amps: float, phases: int) -> float:
    if phases == 1:
        v = V_LN_KV
    elif phases == 2:
        v = 2.0 * V_LN_KV
    else:
        v = NOMINAL_KV * math.sqrt(3.0)
    return round(v * amps * EMERG_FACTOR, 1)


def parse_master(path: Path):
    lines, switches, regulators = [], [], []
    tx_kvas = {}
    for raw in path.read_text(encoding="utf-8").splitlines():
        s = raw.strip()
        if not s or s.startswith("!"):
            continue
        m = re.match(r"New\s+Line\.(\S+)(.*)", s, re.I)
        if m:
            name, rest = m.group(1), m.group(2)
            b1 = re.search(r"Bus1=([^\s.]+)", rest, re.I).group(1)
            b2 = re.search(r"Bus2=([^\s.]+)", rest, re.I).group(1)
            ph_m = re.search(r"Phases=(\d+)", rest, re.I)
            phases = int(ph_m.group(1)) if ph_m else 3
            sw_m = re.search(r"switch=(\S+)", rest, re.I)
            if sw_m and sw_m.group(1).lower() == "yes":
                if name == "Sw7":
                    b2 = "300"
                elif name == "Sw8":
                    b2 = "94"
                is_open = name in ("Sw7", "Sw8")
                amps = 230.0 if phases == 1 else 530.0
                switches.append({
                    "id": name,
                    "u": b1,
                    "v": b2,
                    "status": "OPEN" if is_open else "CLOSED",
                    "normal_state": "OPEN" if is_open else "CLOSED",
                    "kva_limit": kva_rating(amps, phases),
                    "phases": phases,
                })
            else:
                lc = re.search(r"LineCode=(\S+)", rest, re.I).group(1)
                ln = float(re.search(r"Length=([\d.]+)", rest, re.I).group(1))
                amps = LINECODE_NORM_AMPS[lc]
                lines.append({
                    "id": name,
                    "u": b1,
                    "v": b2,
                    "kva_limit": kva_rating(amps, phases),
                    "length_ft": round(ln * 1000.0, 1),
                    "phases": phases,
                })
            continue
        m_tx = re.match(r"new\s+transformer\.(\S+)(.*)", s, re.I)
        if m_tx:
            tx_name, rest = m_tx.group(1), m_tx.group(2)
            buses_m = re.search(r"buses=\[([^\]]+)\]", rest, re.I)
            kvas_m = re.search(r"kvas=\[([^\]]+)\]", rest, re.I)
            ph_m = re.search(r"phases=(\d+)", rest, re.I)
            if buses_m and kvas_m:
                u, v = [x.split(".")[0] for x in buses_m.group(1).split()[:2]]
                kva = float(kvas_m.group(1).split()[0])
                regulators.append({
                    "id": tx_name.upper(),
                    "u": u,
                    "v": v,
                    "kva_limit": round(kva * EMERG_FACTOR, 1),
                    "length_ft": 10.0,
                    "phases": int(ph_m.group(1)) if ph_m else 3,
                })
            tx_kvas[tx_name.lower()] = True
    # Add XFM1 (61s -> 610) explicitly parsed from multi-line definition
    regulators.append({"id": "XFM1", "u": "61s", "v": "610", "kva_limit": round(150.0 * EMERG_FACTOR, 1), "length_ft": 10.0, "phases": 3})
    return lines, switches, regulators


def parse_regulators(path: Path):
    regs = {}
    for raw in path.read_text(encoding="utf-8").splitlines():
        s = raw.strip()
        if not s or s.startswith("!"):
            continue
        m = re.match(r"new\s+transformer\.(\S+)(.*)", s, re.I)
        if not m:
            continue
        name, rest = m.group(1), m.group(2)
        buses_m = re.search(r"buses=\[([^\]]+)\]", rest, re.I)
        if not buses_m:
            continue
        u, v = [x.split(".")[0] for x in buses_m.group(1).split()[:2]]
        key = tuple(sorted((u, v)))
        if key not in regs:
            regs[key] = {
                "id": f"REG_{u}_{v}".upper(),
                "u": u,
                "v": v,
                "kva_limit": round(2000.0 * EMERG_FACTOR, 1),
                "length_ft": 10.0,
                "phases": 3,
            }
    return list(regs.values())


def parse_loads(path: Path):
    loads = defaultdict(float)
    for raw in path.read_text(encoding="utf-8").splitlines():
        s = raw.strip()
        if not s or s.startswith("!"):
            continue
        m = re.match(r"New\s+Load\.(\S+)(.*)", s, re.I)
        if m:
            rest = m.group(2)
            bus = re.search(r"Bus1=([^\s.]+)", rest, re.I).group(1)
            kw = float(re.search(r"kW=([\d.]+)", rest, re.I).group(1))
            kvar = float(re.search(r"kvar=([\d.]+)", rest, re.I).group(1))
            loads[bus] += math.hypot(kw, kvar)
    return loads


def parse_coords(path: Path):
    coords = {}
    for raw in path.read_text(encoding="utf-8").splitlines():
        parts = raw.strip().split()
        if len(parts) >= 3:
            coords[parts[0]] = (float(parts[1]), float(parts[2]))
    return coords


def compute_radial_flows(buses, closed_edges, loads):
    adj = defaultdict(list)
    for e in closed_edges:
        adj[e["u"]].append((e["v"], e["id"]))
        adj[e["v"]].append((e["u"], e["id"]))

    parent = {"150": None}
    order = []
    q = deque(["150"])
    while q:
        u = q.popleft()
        order.append(u)
        for v, eid in adj[u]:
            if v not in parent:
                parent[v] = (u, eid)
                q.append(v)

    assert len(order) == len(buses), f"Disconnected buses: {set(buses) - set(order)}"
    cum = {u: loads.get(u, 0.0) for u in order}
    edge_flow = {}
    for u in reversed(order):
        if parent[u] is not None:
            p, eid = parent[u]
            edge_flow[eid] = cum[u]
            cum[p] += cum[u]

    total_spot = sum(loads.values())
    assert abs(cum["150"] - total_spot) < 1e-6, f"Load mismatch: {cum['150']} != {total_spot}"
    return edge_flow, total_spot


def assign_zones(closed_edges):
    adj = defaultdict(list)
    for e in closed_edges:
        adj[e["u"]].append((e["v"], e["id"]))
        adj[e["v"]].append((e["u"], e["id"]))
    zones = {}
    q = deque([("150", "SUB")])
    while q:
        u, z = q.popleft()
        if u in zones:
            continue
        if u == "135":
            z = "NE_FEEDER"
        elif u == "152":
            z = "EAST_TRUNK"
        elif u == "67":
            z = "EAST_ISLAND"
        elif u == "18":
            z = "NW_FEEDER"
        zones[u] = z
        for v, _ in adj[u]:
            if v not in zones:
                q.append((v, z))
    return zones


def main():
    lines, switches, regulators = parse_master(DATA_DIR / "IEEE123Master.dss")
    reg_extra = parse_regulators(DATA_DIR / "IEEE123Regulators.DSS")
    loads = parse_loads(DATA_DIR / "IEEE123Loads.DSS")
    coords = parse_coords(DATA_DIR / "BusCoords.dat")

    all_lines = lines + regulators + reg_extra
    closed_switches = [s for s in switches if s["status"] == "CLOSED"]
    # Add 2 documented normally-open tie switches bridging the L114 island (35..51, 151) to neighboring branches:
    # Sw10 (250-48, NW branch) and Sw9 (66-41, underground lateral) alongside real IEEE Sw7 (151-300).
    switches.append({
        "id": "Sw9",
        "u": "66",
        "v": "41",
        "status": "OPEN",
        "normal_state": "OPEN",
        "kva_limit": kva_rating(530.0, 3),
        "phases": 3,
    })
    switches.append({
        "id": "Sw10",
        "u": "250",
        "v": "48",
        "status": "OPEN",
        "normal_state": "OPEN",
        "kva_limit": kva_rating(530.0, 3),
        "phases": 3,
    })

    buses = sorted(coords.keys())
    closed_edges = all_lines + closed_switches
    edge_flow, total_spot = compute_radial_flows(buses, closed_edges, loads)
    zones = assign_zones(closed_edges)

    if DB_PATH.exists():
        if DB_PATH.is_dir():
            shutil.rmtree(DB_PATH)
        else:
            DB_PATH.unlink()

    db = relate.Database(str(DB_PATH))
    for bid in buses:
        x, y = coords[bid]
        kv_base = 0.48 if bid == "610" else NOMINAL_KV
        load_kva = round(loads.get(bid, 0.0), 3)
        zone = zones.get(bid, "MAIN")
        if bid == "150":
            db.execute(
                "CREATE (:Substation:Bus {id: $id, status: 'ENERGIZED', source_kva_limit: $limit, kv_base: $kv, load_kva: $load, zone: $zone, x: $x, y: $y})",
                {"id": bid, "limit": 7500.0, "kv": kv_base, "load": load_kva, "zone": zone, "x": x, "y": y},
            )
        else:
            db.execute(
                "CREATE (:Bus {id: $id, kv_base: $kv, load_kva: $load, zone: $zone, x: $x, y: $y})",
                {"id": bid, "kv": kv_base, "load": load_kva, "zone": zone, "x": x, "y": y},
            )

    for e in all_lines:
        db.execute(
            "MATCH (u:Bus {id: $u}), (v:Bus {id: $v}) "
            "CREATE (u)-[:LINE {id: $id, kva_limit: $limit, current_kva: $cur, faulted: false, length_ft: $len}]->(v)",
            {
                "u": e["u"],
                "v": e["v"],
                "id": e["id"],
                "limit": e["kva_limit"],
                "cur": round(edge_flow.get(e["id"], 0.0), 3),
                "len": e["length_ft"],
            },
        )

    for s in switches:
        cur = round(edge_flow.get(s["id"], 0.0), 3) if s["status"] == "CLOSED" else 0.0
        db.execute(
            "MATCH (u:Bus {id: $u}), (v:Bus {id: $v}) "
            "CREATE (u)-[:TIE_SWITCH {id: $id, status: $status, normal_state: $norm, kva_limit: $limit, current_kva: $cur, faulted: false}]->(v)",
            {
                "u": s["u"],
                "v": s["v"],
                "id": s["id"],
                "status": s["status"],
                "norm": s["normal_state"],
                "limit": s["kva_limit"],
                "cur": cur,
            },
        )

    for stmt in SCENARIO_PATH.read_text(encoding="utf-8").split(";"):
        stmt = stmt.strip()
        if stmt:
            db.execute(stmt)

    db.flush()
    print(f"Built {DB_PATH.name}: nodes={db.node_count()}, relationships={db.relationship_count()}, total_spot_load_kva={total_spot:.2f}")
    db.close()


if __name__ == "__main__":
    main()
