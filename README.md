# Grid-Switch Relate: IEEE 123-Node Switching Safety Pre-Screener

An offline, read-only Relate graph safety pre-screener that finds legal tie-switch restoration paths on the IEEE 123-Node distribution grid. It enforces crew lockout tags (LOTO), single tie-switch closure, and cumulative thermal headroom directly in Cypher, so an AI agent's switching advice is grounded in graph-enforced rules and the agent cannot modify the safety record.

![Relate-enforced restoration plan: Sw7 legal, Sw10 blocked by LOTO-412, Sw9 thermal overload](docs/schematic.png)

**Scope:** An offline topological safety and headroom pre-screener. It pairs with OpenDSS for AC power flow (`0.95–1.05 pu` voltage check). It is not a transient-stability or protection-coordination solver.

---

## Use Case

When a line faults on a distribution feeder, critical facilities such as hospitals can end up in an isolated "dark island." Operators restore them by closing one normally-open tie switch to borrow power from a healthy feeder. The wrong choice can energize a line a crew is working on behind a Lockout/Tagout (LOTO) tag, or overload a conductor.

An AI assistant in that loop must not rely on fuzzy retrieval or hold write access to safety records. This project models the real IEEE 123-Node feeder as a graph where safety depends on multi-hop relationships:

- `:Substation` -> `:LINE` / `:TIE_SWITCH` -> `:Bus` -> `:SERVES` -> `:CriticalLoad` (who loses power, and which restoration paths exist)
- `:LockoutTag` -> `:LOCKS_OUT` -> `:Bus` (whether a crew tag blocks a candidate path or sits on a side lateral inside the dark island)
- Cumulative downstream apparent power (`current_kva` against `kva_limit`) along every hop

---

## How We Use Relate

- **Mode:** single file (`ieee123.rl`)
- **Why this mode:** the store is committed, so judges can inspect it and run the queries without a server. It also keeps the tool fully offline for air-gapped or storm-damaged substations.
- **What the graph models:** buses, `LINE` and `TIE_SWITCH` edges, `CriticalLoad`, `LockoutTag`.
- **Where the data lives:** `ieee123.rl` at the repo root.

### Graph Schema

- **Nodes:** `:Bus` (`id`, `kv_base`, `load_kva`, `zone`, `x`, `y`), `:Substation:Bus` (Bus `150`), `:CriticalLoad` (Mercy General Hospital on Bus `47`), `:LockoutTag` (`LOTO-412` on Bus `250`)
- **Relationships:** `:LINE` (`id`, `kva_limit`, `current_kva`, `faulted`, `length_ft`), `:TIE_SWITCH` (`id`, `status`, `normal_state`, `kva_limit`, `current_kva`, `faulted`), `:LOCKS_OUT`, `:SERVES`

### Why Relate

- **Single-file embedded store (`ieee123.rl`, `122,880` bytes / `120 KiB`):** The 130-bus topology, cumulative branch flows, crew lockout tags, and critical loads ship in one `.rl` database with no Docker, no Neo4j daemon, and no cloud APIs.
- **Zero-network execution:** Runs on an air-gapped laptop through `relate-db` (Python) or the `relate` CLI.
- **Hard `--read-only` lock:** Safety invariants live on graph edges and `:LockoutTag` nodes, not in LLM prompt memory. `relate serve --mcp stdio --read-only` exposes only `read_cypher` and `get_schema`. Any write (`SET`, `CREATE`, `DELETE`) is refused by the engine (`"Only MATCH queries are allowed for read-query"` over MCP, exit code `6` on the CLI) and the `.rl` SHA-256 does not change.

---

## Demo Scenario: Fault `L114` (`135`–`35`)

The fault isolates `18` buses (`891.9 kVA`) and leaves **Mercy General Hospital** (Bus `47`) dark. Three normally-open tie switches could reconnect it:

| Candidate | Hops | Verdict | Why |
| --- | --- | --- | --- |
| `Sw10` (`250`–`48`) | `16` | Rejected: `LOTO_BLOCKED` | Active `LOTO-412` on Bus `250` (would have had `+843.1 kVA` thermal margin) |
| `Sw9` (`66`–`41`) | `22` | Rejected: `THERMAL_OVERLOAD` | `-85.7 kVA` bottleneck on a 1-phase lateral (`L40`) |
| `Sw7` (`151`–`300`) | `26` | **Legal winner** | LOTO clear, single tie closure, `+484.8 kVA` headroom |

---

## The 5 Cypher Queries (`queries.cypher`)

All restoration-time logic executes in Relate Cypher, with no Python graph traversal at query time. Latencies below were measured on `ieee123.rl` through `relate-db` by `export_plan.py` (see `plan_output.json`) and vary slightly from run to run:

| Query | Purpose | Mechanism | Latency | Observed Result |
| --- | --- | --- | --- | --- |
| **Q1** | Outage blast radius and lost critical load | `{0,30}` non-faulted closed reachability from `:Substation` `150` | `159.10 ms` | `18` isolated buses, `891.9 kVA`, `["Mercy General Hospital"]` |
| **Q2** | Constrained legal restoration winner | `{1,30}`, `NONE(EXISTS LOTO)`, `single()` OPEN `TIE_SWITCH`, `reduce()` bottleneck, `head(collect({...}))` | `3.67 ms` | `Sw7`, `26` hops, `+484.8 kVA` |
| **Q3** | Rejected-path diagnostics | Tags failed candidates `LOTO_BLOCKED` or `THERMAL_OVERLOAD` | `3.67 ms` | `Sw10` (`LOTO-412` @ `250`), `Sw9` (`-85.7 kVA`) |
| **Q4** | Island-wide lateral lockout audit | `{0,15}` closed reachability inside the island, checking `:LOCKS_OUT` | `5.03 ms` | `0` blocking tags (clean); catches an injected `LOTO-999` @ Bus `39` |
| **Q5** | Adversarial write rejection | `SET l.active = false` against the `--read-only` store | Engine refusal | CLI exit `6` (`WriteOnReadOnlyAccessDatabase`); MCP `isError: true`; SHA-256 unchanged |

---

## Setup and Run

Requires Python 3.10+ and the `relate` v1.6.0 CLI on `PATH`. No cloud accounts, API keys, or OpenDSS install needed.

```bash
pip install -r requirements.txt
pytest -v                # 7 passed, 1 skipped (OpenDSS test skips cleanly)
python mcp_smoke_test.py # Q2 winner + Q5 write rejection over MCP stdio
python export_plan.py    # refresh plan_output.json and the embedded snapshot
```

Open `view_plan.html` directly in a browser (`file://`, zero external dependencies, works offline). Keys: `1/2/3` layers, `F` fit, `Esc` clear focus. Hovering any bus displays Cypher-computed path distance (`ft`/miles), hop count, thermal bottleneck, and crew switching ETA from Substation `150`.

### Interactive Live What-If Mode (Zero Custom Backend)

Run Relate's built-in read-only HTTP Query API alongside `view_plan.html` to recompute Q1–Q4 and per-bus telemetry dynamically via parameterized read-only Cypher queries (never mutating `ieee123.rl`) as you click `FAULT LINE`, `TOGGLE LOTO`, or `SET TARGET`, or click `TEST WRITE LOCK` to observe the live `42N18: WriteOnReadOnlyAccessDatabase` engine refusal:

```bash
relate serve --database ieee123.rl --http 7474 --origin "*" --auth none --read-only
```

Then open `view_plan.html` and click `CONNECT :7474` (or let it auto-detect localhost:7474).

### Optional AC Power-Flow Proof (OpenDSS)

```bash
pip install -r requirements-physics.txt
python opendss_validate.py
pytest -v                # 8 passed
```

To rebuild `ieee123.rl` from the raw OpenDSS sources:

```bash
python build_graph.py
```

---

## Connect an Agent Over Offline Read-Only MCP

`mcp_config.example.json`, for Antigravity or Claude Desktop:

```json
{
  "mcpServers": {
    "ieee123-grid-safety": {
      "command": "relate",
      "args": [
        "serve",
        "--mcp",
        "stdio",
        "--database",
        "<ABSOLUTE_PATH_TO_REPO>\\ieee123.rl",
        "--read-only"
      ]
    }
  }
}
```

---

## Where the Data Lives

- **Relate store:** `ieee123.rl` (repo root, committed single file)
- **Source feeder files:** `data/ieee123/` (official IEEE 123-Node OpenDSS files and `BusCoords.dat`)
- **Graph builder and scenario:** `build_graph.py`, `scenarios/hospital_outage.cypher`
- **Queries:** `queries.cypher`
- **Tests:** `test_safety.py`, `mcp_smoke_test.py`
- **Visualizer:** `export_plan.py`, `plan_output.json`, `view_plan.html`
- **Physics proof:** `opendss_validate.py`, `validation_result.json`

---

## Data Provenance and Physics Validation

- **Source data:** Official IEEE 123-Node Test Feeder OpenDSS files: `IEEE123Master.dss`, `IEEE123Loads.DSS`, `IEEELineCodes.DSS`, `IEEE123Switches.dss`, `IEEE123Regulators.DSS`, `BusCoords.dat`.
- **Native vs. added switches:** `Sw1`–`Sw8` are the real IEEE switches (`Sw7` `151`–`300` and `Sw8` `54`–`94` are normally open). `Sw9` (`66`–`41`) and `Sw10` (`250`–`48`) are two documented, normally-open tie switches added by this project so the `L114` island has three distinct candidates.
- **Scenario:** The `L114` fault, Mercy General Hospital on Bus `47`, and `LOTO-412` on Bus `250` are baked into `ieee123.rl` by `scenarios/hospital_outage.cypher`.
- **Build-time computation (`build_graph.py`):** Parses `130` buses and `123` `:LINE` segments (including regulator and transformer links), converts conductor ampacities to kVA ratings with the OpenDSS `1.5x` emergency switching factor, and runs a radial BFS from Substation `150` to precompute cumulative `current_kva`. It asserts load conservation: root flow equals the sum of all spot loads (`3993.16 kVA`). This is the only Python graph traversal, and it runs once at build time.
- **Radiality:** Asserted at build time and validated independently by OpenDSS. At query time, Q2 enforces a single tie-switch closure.
- **AC power-flow validation (`validation_result.json`):** With `L114` opened and `Sw7` closed, OpenDSS converges (`converged: true`), the network is radial (`130` energized buses, `129` closed edges), and bus voltages stay within `0.9620 pu` (Bus `65.1`) to `1.0466 pu` (Bus `83.2`), with `0` violations of `0.95–1.05 pu`.
