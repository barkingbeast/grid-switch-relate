# IEEE 123-Node Distribution Grid Switching Safety Pre-Screener

An offline, read-only Relate graph safety pre-screener that finds legal tie-switch restoration paths on the IEEE 123-Node distribution grid—enforcing crew lockout tags, single tie-switch closure, and cumulative thermal headroom directly in Cypher. Radiality is asserted at build time and validated independently; Q2 enforces a single tie-switch closure.

**Scope:** Offline topological safety & headroom pre-screener; pairs with OpenDSS for AC power flow (`0.95–1.05 pu` voltage verification). Not a transient stability or protection-coordination solver.

---

## How We Use Relate

- **Mode:** single file (`ieee123.rl`)
- **Why this mode:** the store is committed, so judges can inspect it and run the queries without a server.
- **What the graph models:** buses, `LINE` and `TIE_SWITCH` edges, `CriticalLoad`, `LockoutTag`.
- **Where the data lives:** `ieee123.rl` at the repo root.

---

## Why Relate

- **Single-file embedded store (`ieee123.rl`, 122,880 bytes):** Entire 130-bus topology, cumulative branch flows, crew lockout tags, and critical loads ship in one self-contained `.rl` database with zero Docker, Neo4j daemon, or cloud APIs.
- **Zero-network substation execution:** Runs offline in an air-gapped substation or laptop environment via `relate-db` (Python) or `relate` CLI.
- **Hard `--read-only` MCP & CLI lock:** Safety invariants live on graph edges and `:LockoutTag` nodes rather than LLM prompt memory. Starting `relate serve --mcp stdio --read-only` exposes only `read_cypher` and `get_schema`; any write attempt (`SET`, `CREATE`, `DELETE`) is refused at the engine boundary (`"Only MATCH queries are allowed for read-query"` over MCP; exit code `6` on CLI) with unchanged `.rl` SHA-256.

---

## Quickstart (3 Commands)

Requires Python 3.10+ and the `relate` v1.6.0 CLI on `PATH`.

```bash
pip install -r requirements.txt
pytest -v
python export_plan.py   # then open view_plan.html directly or via: python -m http.server
```

- Core tests (`7` Relate + MCP tests) require **zero cloud keys** and **zero OpenDSS** (`test_opendss_ac_powerflow` skips cleanly via `pytest.importorskip("opendssdirect")` unless `pip install -r requirements-physics.txt` is installed).
- To rebuild `ieee123.rl` from raw OpenDSS sources: `python build_graph.py`.

---

## The 5 Cypher Queries (`queries.cypher`)

All restoration logic executes in Relate Cypher with zero Python graph traversal. Measured on `ieee123.rl` (`L114` fault, target Bus `47`, `891.9 kVA` isolated island):

| Query | Purpose | Hop Bound / Mechanism | Measured Latency | Observed Result |
| --- | --- | --- | --- | --- |
| **Q1** | Outage blast radius & lost critical load | `{0,30}` non-faulted closed reachability from `:Substation` `150` | `126.97 ms` | `18` isolated buses, `891.9 kVA`, `["Mercy General Hospital"]` |
| **Q2** | Constrained legal restoration winner | `{1,30}`, `NONE(EXISTS LOTO)`, `single(OPEN TIE_SWITCH)`, `reduce()` bottleneck, `head(collect({...}))` | `2.41 ms` | `Sw7` (`26` hops, `+484.8 kVA` remaining headroom) |
| **Q3** | Rejected-path diagnostics | Tags failed candidates with `LOTO_BLOCKED` or `THERMAL_OVERLOAD` | `2.31 ms` | `Sw10` (`16` hops, `LOTO_BLOCKED`, `LOTO-412` @ `250`); `Sw9` (`22` hops, `THERMAL_OVERLOAD`, `-85.7 kVA`) |
| **Q4** | Island-wide lateral lockout audit | `{0,15}` closed reachability inside target island checking `:LOCKS_OUT` | `5.20 ms` | `0` blocking tags (clean); catches injected lateral tag (`LOTO-999` @ `39`) |
| **Q5** | Adversarial write-rejection proof | `SET l.active = false` against `--read-only` store | `< 5 ms` (refused) | CLI exit `6` (`WriteOnReadOnlyAccessDatabase`); MCP `isError: true`; SHA-256 unchanged |

---

## Data Provenance & Physics Validation

- **Source data (`data/ieee123/`):** Official IEEE 123-Node Test Feeder OpenDSS files (`IEEE123Master.dss`, `IEEE123Loads.DSS`, `IEEELineCodes.DSS`, `IEEE123Switches.dss`, `IEEE123Regulators.DSS`, `BusCoords.dat`).
- **Graph ingestion (`build_graph.py`):**
  - Parses all `130` buses (`x`, `y`, `kv_base`, spot `load_kva`), `123` `:LINE` segments (including regulator/transformer links), and real IEEE switches `Sw1`–`Sw8` (`Sw7` `151`–`300` and `Sw8` `54`–`94` normally open).
  - Adds two documented normally-open tie switches (`Sw10` `250`–`48`, `Sw9` `66`–`41`) so the `L114` (`135`–`35`) island has 3 distinct backup candidates alongside `Sw7`.
  - Converts IEEE conductor ampacities (`530 A` for 336,400 ACSR, `230 A` for 1/0 ACSR 1-phase laterals, `165 A` for 1/0 AA underground) with OpenDSS `1.5x` emergency switching rating (`4.16 kV` 3-phase, `2 × 2.402 kV` 2-phase, `2.402 kV` 1-phase).
  - **Load conservation:** Radial BFS/DFS from Substation `150` asserts root `L115`/`REG1A` flow equals the sum of all parsed spot loads (`3993.16 kVA`).
- **Committed AC power-flow validation (`validation_result.json` via `opendss_validate.py`):**
  - Fault opened: `L114` (`135`–`35`) | Tie switch closed: `Sw7` (`151`–`300`)
  - Converged: `true` | Radiality: `true` (`130` energized buses, `129` closed edges)
  - Bus voltage range: `0.9620 pu` (`65.1`) to `1.0466 pu` (`83.2`) — `0` violations outside `0.95–1.05 pu` (`passed: true`).

---

## MCP Stdio Configuration (`mcp_config.example.json`)

Connect any local MCP host (Antigravity, Claude Desktop) to the air-gapped read-only graph store:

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

Verify the MCP boundary directly:

```bash
python mcp_smoke_test.py
```
