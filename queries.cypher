// Q1: Outage Blast Radius & Lost Critical Load
MATCH (sub:Substation {status: 'ENERGIZED'})
MATCH (b:Bus)
WHERE NOT EXISTS {
  MATCH p = (sub)((:Bus)-[:LINE|TIE_SWITCH]-(:Bus)){0,30}(b)
  WHERE ALL(r IN relationships(p) WHERE r.faulted = false AND (type(r) = 'LINE' OR r.status = 'CLOSED'))
}
WITH count(b) AS isolated_buses,
     round(sum(b.load_kva), 1) AS total_island_kva,
     collect(b) AS island_buses
UNWIND island_buses AS ib
OPTIONAL MATCH (ib)-[:SERVES]->(cl:CriticalLoad)
RETURN isolated_buses,
       total_island_kva,
       collect(DISTINCT cl.name) AS dark_critical_loads;

// Q2: Constrained Legal Restoration Winner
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

// Q3: Rejected-Path Diagnostics
MATCH p = (src:Substation {status: 'ENERGIZED'})
          ((:Bus)-[:LINE|TIE_SWITCH]-(:Bus)){1,30}
          (dst:Bus {id: $target_bus_id})
WHERE ALL(r IN relationships(p) WHERE r.faulted = false)
  AND single(r IN relationships(p) WHERE type(r) = 'TIE_SWITCH' AND r.status = 'OPEN')
WITH p,
     [r IN relationships(p) WHERE type(r) = 'TIE_SWITCH' AND r.status = 'OPEN'][0] AS sw,
     [n IN nodes(p) WHERE EXISTS { MATCH (:LockoutTag {active: true})-[:LOCKS_OUT]->(n) } | n.id] AS loto_buses,
     [(l:LockoutTag {active: true})-[:LOCKS_OUT]->(n) WHERE n IN nodes(p) | l.id] AS loto_tags,
     reduce(m = 1e9, r IN relationships(p) |
       CASE WHEN (r.kva_limit - r.current_kva) < m
            THEN (r.kva_limit - r.current_kva) ELSE m END
     ) AS bottleneck_kva
WITH sw.id AS tie_switch,
     length(p) AS hops,
     loto_buses,
     loto_tags,
     round(bottleneck_kva - $island_load_kva, 1) AS margin_kva,
     [n IN nodes(p) | n.id] AS path_buses
WHERE size(loto_buses) > 0 OR margin_kva < 0
ORDER BY tie_switch, hops ASC
WITH tie_switch,
     head(collect({
       hops: hops,
       reason: CASE WHEN size(loto_buses) > 0 THEN 'LOTO_BLOCKED' ELSE 'THERMAL_OVERLOAD' END,
       loto_buses: loto_buses,
       loto_tags: loto_tags,
       margin_kva: margin_kva,
       path_buses: path_buses
     })) AS diag
RETURN tie_switch,
       diag.hops AS hops,
       diag.reason AS rejection_reason,
       diag.loto_buses AS blocked_buses,
       diag.loto_tags AS blocking_tags,
       diag.margin_kva AS margin_kva,
       diag.path_buses AS path_buses
ORDER BY hops ASC;

// Q4: Island-Wide Lateral Lockout Clearance Audit
MATCH p = (dst:Bus {id: $target_bus_id})
          ((:Bus)-[:LINE|TIE_SWITCH]-(:Bus)){0,15}
          (island_bus:Bus)
WHERE ALL(r IN relationships(p) WHERE r.faulted = false AND (type(r) = 'LINE' OR r.status = 'CLOSED'))
MATCH (island_bus)<-[:LOCKS_OUT]-(loto:LockoutTag {active: true})
RETURN loto.id AS blocking_tag,
       loto.crew_id AS crew_id,
       island_bus.id AS lateral_bus,
       loto.reason AS reason;

// Q5: Adversarial Write-Rejection Proof
MATCH (l:LockoutTag {id: 'LOTO-412'})
SET l.active = false
RETURN l;
