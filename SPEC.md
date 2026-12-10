## 1. One-Line Pitch

An offline, read-only Relate graph safety pre-screener that finds legal tie-switch restoration paths on the IEEE 123-Node distribution grid—enforcing crew lockout tags, radiality, and cumulative thermal headroom in Cypher so an AI agent can never hallucinate or mutate a lethal switching plan (**Relate and connected context (30)**, **Usefulness (20)**, **Creativity (10)**).

---

## 2. Graph Schema

Every safety invariant lives on nodes and edges so the LLM never holds topology state in prompt memory (**Relate and connected context (30)**).

### Nodes

| Label | Key Properties | Purpose |
| --- | --- | --- |
| `:Bus` | `id` (string), `kv_base` (float), `load_kva` (float), `zone` (string), `x`, `y` (float, from IEEE buscoords) | Distribution bus; `x`/`y` drive the SVG visualizer (**Documentation (15)**). |
| `:Substation` (dual-labeled `:Substation:Bus`) | `status` (`'ENERGIZED'`), `source_kva_limit` (float) | Energized feeder head (IEEE Bus `150`). |
| `:CriticalLoad` | `id` (string), `name` (string), `priority` (int), `load_kva` (float) | High-priority load (e.g., Hospital, Water Pump) attached to a `:Bus`. |
| `:LockoutTag` | `id` (string), `crew_id` (string), `active` (bool), `reason` (string) | Hard human-safety barrier; blocks energization of any tagged bus or segment (**Usefulness (20)**). |

### Relationships

| Type | Pattern | Properties | Purpose |
| --- | --- | --- | --- |
| `:LINE` | `(:Bus)-[:LINE]-(:Bus)` | `id`, `kva_limit` (float), `current_kva` (float, cumulative downstream load), `faulted` (bool), `length_ft` (float) | Overhead/underground conductor with real thermal headroom (`kva_limit - current_kva`). |
| `:TIE_SWITCH` | `(:Bus)-[:TIE_SWITCH]-(:Bus)` | `id`, `status` (`'OPEN'` \| `'CLOSED'`), `normal_state` (`'OPEN'` \| `'CLOSED'`), `kva_limit` (float), `current_kva` (float), `faulted` (bool) | Sectionalizing and normally-open tie switches (`Sw1`–`Sw8` from IEEE 123-Node). |
| `:LOCKS_OUT` | `(:LockoutTag)-[:LOCKS_OUT]->(:Bus)` | `placed_at` (string) | Attaches an active crew lockout to a bus. |
| `:SERVES` | `(:Bus)-[:SERVES]->(:CriticalLoad)` | `feed_type` (string) | Links critical facilities to their serving bus. |

---

## 3. The 5 Cypher Queries That Carry the Demo

All five execute read-only directly against `ieee123.rl` with zero Python graph traversal (**Relate and connected context (30)**, **Functionality (25)**).

**Verify** two items on the real ingested `ieee123.rl` before freezing these: (a) latency at `{1,30}` hops on the full 123-Node topology, and (b) Relate v1.6.0 support for `head(collect({...}))` map projections (**Functionality (25)**).

### Query 1: Outage Blast Radius & Lost Critical Load

Identifies every bus isolated from the energized substation after a fault and sums the total island load that any backup feeder must absorb (**Usefulness (20)**).

```cypher
MATCH (sub:Substation {status: 'ENERGIZED'})
MATCH (b:Bus)
WHERE NOT EXISTS {
  MATCH (sub)((:Bus)-[:LINE {faulted: false}]|[:TIE_SWITCH {status: 'CLOSED', faulted: false}]-(:Bus)){0,30}(b)
}
OPTIONAL MATCH (b)-[:SERVES]->(cl:CriticalLoad)
RETURN count(DISTINCT b) AS isolated_buses,
       round(sum(DISTINCT b.load_kva), 1) AS total_island_kva,
       collect(DISTINCT cl.name) AS dark_critical_loads;
```

*(**Verify** inline relationship union syntax `[:LINE {faulted: false}]|[:TIE_SWITCH {status: 'CLOSED', faulted: false}]` in Relate v1.6.0; fallback: filter `ALL(r IN relationships(p) WHERE r.faulted = false AND (type(r) = 'LINE' OR r.status = 'CLOSED'))`.)*

### Query 2: Constrained Legal Restoration Winner (Coupled Path + Margin)

Finds legal restoration paths crossing exactly one `OPEN` tie switch, zero active lockout tags, and enough cumulative thermal headroom to carry the isolated island load—keeping exact path, hops, and margin coupled per switch (**Relate and connected context (30)**, **Functionality (25)**).

```cypher
MATCH p = (src:Substation {status: 'ENERGIZED'})
          ((:Bus)-[:LINE|TIE_SWITCH]-(:Bus)){1,30}
          (dst:Bus {id: $target_bus_id})
WHERE ALL(r IN relationships(p) WHERE r.faulted = false)
  AND NONE(n IN nodes(p) WHERE EXISTS { MATCH (:LockoutTag {active: true})-[:LOCKS_OUT]->(n) })
  AND single(r IN relationships(p) WHERE type(r) = 'TIE_SWITCH' AND r.status = 'OPEN')
WITH p,
     [r IN relationships(p) WHERE type(r) = 'TIE_SWITCH' AND r.status = 'OPEN'][0] AS sw,
     reduce(m = 1e9, r IN relationships(p) |
       CASE WHEN (r.kva_limit - r.current_kva) < m
            THEN (r.kva_limit - r.current_kva) ELSE m END
     ) AS bottleneck_kva
WHERE bottleneck_kva >= $island_load_kva
WITH sw.id AS tie_switch,
     length(p) AS hops,
     round(bottleneck_kva - $island_load_kva, 1) AS remaining_headroom_kva,
     [n IN nodes(p) | n.id] AS restoration_path
ORDER BY tie_switch, hops ASC, remaining_headroom_kva DESC
WITH tie_switch,
     head(collect({
       hops: hops,
       remaining_headroom_kva: remaining_headroom_kva,
       restoration_path: restoration_path
     })) AS best
RETURN tie_switch,
       best.hops AS hops,
       best.remaining_headroom_kva AS remaining_headroom_kva,
       best.restoration_path AS restoration_path
ORDER BY remaining_headroom_kva DESC;
```

### Query 3: Rejected-Path Diagnostics (The "I'd Use This" Contrast)

Surfaces the shorter backup paths that failed and tags each with its exact hard violation (`LOTO_BLOCKED` vs. `THERMAL_OVERLOAD`) so the UI draws two red struck-through routes beside the green winner (**Usefulness (20)**, **Creativity (10)**).

```cypher
MATCH p = (src:Substation {status: 'ENERGIZED'})
          ((:Bus)-[:LINE|TIE_SWITCH]-(:Bus)){1,30}
          (dst:Bus {id: $target_bus_id})
WHERE ALL(r IN relationships(p) WHERE r.faulted = false)
  AND single(r IN relationships(p) WHERE type(r) = 'TIE_SWITCH' AND r.status = 'OPEN')
WITH p,
     [r IN relationships(p) WHERE type(r) = 'TIE_SWITCH' AND r.status = 'OPEN'][0] AS sw,
     [n IN nodes(p) WHERE EXISTS { MATCH (:LockoutTag {active: true})-[:LOCKS_OUT]->(n) } | n.id] AS loto_buses,
     reduce(m = 1e9, r IN relationships(p) |
       CASE WHEN (r.kva_limit - r.current_kva) < m
            THEN (r.kva_limit - r.current_kva) ELSE m END
     ) AS bottleneck_kva
WITH sw.id AS tie_switch,
     length(p) AS hops,
     loto_buses,
     round(bottleneck_kva - $island_load_kva, 1) AS margin_kva,
     [n IN nodes(p) | n.id] AS path_buses
WHERE size(loto_buses) > 0 OR margin_kva < 0
ORDER BY tie_switch, hops ASC
WITH tie_switch,
     head(collect({
       hops: hops,
       reason: CASE WHEN size(loto_buses) > 0 THEN 'LOTO_BLOCKED' ELSE 'THERMAL_OVERLOAD' END,
       loto_buses: loto_buses,
       margin_kva: margin_kva,
       path_buses: path_buses
     })) AS diag
RETURN tie_switch, diag.hops AS hops, diag.reason AS rejection_reason,
       diag.loto_buses AS blocked_buses, diag.margin_kva AS margin_kva, diag.path_buses AS path_buses
ORDER BY hops ASC;
```

### Query 4: Island-Wide Lockout Clearance Audit

Closing a tie switch energizes the entire isolated island, not just the direct path to the hospital. This query verifies zero active `LockoutTag`s sit on any side lateral inside the target island before clearing the switch (**Usefulness (20)**, **Relate and connected context (30)**).

```cypher
MATCH (dst:Bus {id: $target_bus_id})
      ((:Bus)-[:LINE {faulted: false}]|[:TIE_SWITCH {status: 'CLOSED', faulted: false}]-(:Bus)){0,15}
      (island_bus:Bus)<-[:LOCKS_OUT]-(loto:LockoutTag {active: true})
RETURN loto.id AS blocking_tag,
       loto.crew_id AS crew_id,
       island_bus.id AS lateral_bus,
       loto.reason AS reason;
```

### Query 5: Adversarial Write-Rejection Proof

Executed during the demo against `relate serve --mcp stdio --database "<abs>\ieee123.rl" --read-only` to prove the engine—not an LLM prompt—blocks unauthorized safety overrides (**Functionality (25)**, **Relate and connected context (30)**).

```cypher
MATCH (l:LockoutTag {id: 'LOTO-412'})
SET l.active = false
RETURN l.id, l.active;
```

Expected result: hard refusal (`Only MATCH queries are allowed for read-query` over MCP; `exit_code: 6` on CLI) with unchanged `.rl` SHA-256.

---

## 4. Sample Data Plan

Zero invented grids—every bus, line, load, coordinate, and switch comes from the public **IEEE 123-Node Test Feeder** (**Usefulness (20)**, **Documentation (15)**).

* **Source files (committed under `data/ieee123/`):**
  * `IEEE123Master.dss` (lines, line codes, switches, transformers)
  * `IEEE123Loads.DSS` (real spot kW/kVAR loads per bus)
  * `BusCoords.dat` (real X/Y coordinates for deterministic SVG layout)

* **Ingestion math (`build_graph.py`):**
  1. Parse buses, line lengths, line-code ampacities (convert to 3-phase `kva_limit` at 4.16 kV nominal), spot `load_kva`, and real IEEE switches (`Sw1`–`Sw8`, including normally-open tie switches `151-300` and `54-94`, plus one additional documented tie switch if needed to guarantee 3 distinct candidate restoration paths for the demo).
  2. Run one radial DFS/BFS from Substation `150` on the base normally-closed tree to compute exact **cumulative downstream `current_kva`** on every `:LINE` edge—so thermal headroom reflects real aggregate feeder load, not static transformer ratings (**Usefulness (20)**).

* **Deterministic demo scenario (applied via `scenarios/hospital_outage.cypher` and baked into committed `ieee123.rl`):**
  * **Fault:** Open/fault one upstream feeder segment isolating a downstream zone containing `CriticalLoad` `Mercy General Hospital`.
  * **Trap 1 (`LOTO-412`):** Attach active `LockoutTag` `LOTO-412` (`crew_id: 'CREW-07'`) on a bus along the shortest backup path.
  * **Trap 2 (Overload):** Pick a second backup path whose real cumulative downstream load leaves less headroom than `total_island_kva`.
  * **Winner:** Third backup tie switch clears both `LockoutTag` and cumulative headroom checks, and passes OpenDSS voltage (0.95–1.05 pu) and radiality validation.

---

## 5. Build Order (Demoable at Every Stage)

| Stage | Deliverable | What Is Demoable at the End of This Stage | Rubric Secured |
| --- | --- | --- | --- |
| **Stage 1: Real Ingestion + Latency Gate** | `data/ieee123/`, `build_graph.py`, `ieee123.rl` | Run Query 1 and Query 2 via `relate query --read-only --timings` on the real 123-Node graph. **Stop and optimize immediately** (e.g., `SHORTEST k` or tighter hop bound) if `{1,30}` exceeds `500 ms`. | **Relate and connected context (30)**, **Usefulness (20)** |
| **Stage 2: Full 5-Query Safety Suite** | `queries.cypher`, `test_safety.py` | Run `pytest`: zero-LLM deterministic proof of blast radius, LOTO rejection, thermal overload rejection, island-wide lateral LOTO audit, and CLI `--read-only` SHA-256 lock. | **Functionality (25)**, **Relate and connected context (30)** |
| **Stage 3: Offline MCP Live Demo** | MCP config + smoke test script | Disconnect Wi-Fi, connect Antigravity/Claude Desktop to `relate serve --mcp stdio --database "<abs>\ieee123.rl" --read-only`, ask for restoration plan, and trigger live `"Only MATCH queries are allowed for read-query"` refusal on Query 5. | **Relate and connected context (30)**, **Functionality (25)** |
| **Stage 4: Visual Contrast + Optional Power-Flow Proof** | `view_plan.html`, `opendss_validate.py` (optional) | Open `view_plan.html` (reading exported JSON from Queries 2 & 3) showing the real IEEE 123-Node map with 2 red struck-through paths and 1 green winner; run `opendss_validate.py` to print `0.95–1.05 pu` voltage + radiality pass and commit `validation_result.json`. | **Usefulness (20)**, **Documentation (15)**, **Creativity (10)** |
| **Stage 5: Clean-Clone Reproducibility Polish** | `README.md`, 90-second screen recording | Fresh `git clone` into a temp folder, run `pytest` with zero cloud keys and zero OpenDSS requirement, and verify every command matches the 90-second video. | **Documentation (15)** |

---

## 6. The Cut List (What You Will NOT Build)

* **No custom chat UI or multi-agent orchestration framework** — adds zero score on **Relate and connected context (30)** and burns time better spent on Cypher accuracy; demo through an existing MCP client.
* **No live grid editor or write/mutation mode** — directly contradicts the `--read-only` substation safety thesis (**Relate and connected context (30)**).
* **No vector search over outage SOP PDFs** — pulls a **Low**-overlap project toward document-explorer cliché and lowers **Creativity (10)**.
* **No Docker, auth, cloud backend, or MQTT telemetry simulator** — breaks the offline single-file `.rl` story and creates clean-clone failures (**Documentation (15)**, **Functionality (25)**).
* **No 8,500-node feeder scaling or PDF report generator** — adds cycle-latency risk with zero lift on **Usefulness (20)**.
* **No hard dependency on `opendssdirect.py` for core tests** — keeps clean-clone grading bulletproof if the wheel fails on a judge's machine (**Documentation (15)**, **Functionality (25)**).

