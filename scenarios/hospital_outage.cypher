MATCH ()-[r:LINE {id: 'L114'}]-()
SET r.faulted = true;

MATCH (b:Bus {id: '47'})
CREATE (b)-[:SERVES {feed_type: 'PRIMARY'}]->(:CriticalLoad {
  id: 'CL-HOSP-01',
  name: 'Mercy General Hospital',
  priority: 1,
  load_kva: 450.0
});

MATCH (b:Bus {id: '250'})
CREATE (:LockoutTag {
  id: 'LOTO-412',
  crew_id: 'CREW-07',
  active: true,
  reason: 'Pole-top switch clearance at Bus 250'
})-[:LOCKS_OUT {placed_at: '2026-12-11T02:30:00Z'}]->(b);
