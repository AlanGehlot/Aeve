# Concurrent Stress Test Results

## agent_1
```
[21:28:08] [agent_1] === STARTING: Rename Vector2D methods ===
[21:28:08] [agent_1] File hash before: 1173c8ed
[21:28:08] [agent_1] Found 207 markers total
[21:28:09] [agent_1] Skeleton built: 207 chars (vs 41820 raw)
[21:28:09] [agent_1] Found Vector2D.magnitude -> marker 758937 at L20
[21:28:09] [agent_1] Found Vector2D.normalize -> marker 6db5af at L23
[21:28:09] [agent_1] Found Vector2D.dot -> marker 2edc11 at L29
[21:28:09] [agent_1] Attempting edit on marker 758937...
[21:28:09] [agent_1] Edit result for magnitude: status=applied, reason=None
[21:28:09] [agent_1] Attempting edit on marker 6db5af...
[21:28:09] [agent_1] Edit result for normalize: status=applied, reason=None
[21:28:09] [agent_1] Attempting edit on marker 2edc11...
[21:28:09] [agent_1] Edit result for dot: status=applied, reason=None
[21:28:09] [agent_1] File hash after: 892e862b
[21:28:09] [agent_1] === FINISHED ===
```

## agent_2
```
[21:28:08] [agent_2] === STARTING: Add junk to PhysicsBody and Matrix4x4 ===
[21:28:09] [agent_2] File hash before: 1173c8ed
[21:28:09] [agent_2] Found 207 markers total
[21:28:09] [agent_2] Context bundle size: 100 chars
[21:28:09] [agent_2] Found Matrix4x4.multiply -> marker 2d1881
[21:28:09] [agent_2] Found PhysicsBody.apply_force -> marker 7c1e24
[21:28:09] [agent_2] Found PhysicsBody.update -> marker cff5fa
[21:28:09] [agent_2] Attempting edit on apply_force marker 7c1e24...
[21:28:09] [agent_2] Edit result for apply_force: status=applied, reason=None
[21:28:09] [agent_2] Attempting edit on multiply marker 2d1881...
[21:28:09] [agent_2] Edit result for multiply: status=applied, reason=None
[21:28:09] [agent_2] Attempting edit on update marker cff5fa...
[21:28:09] [agent_2] Edit result for update: status=applied, reason=None
[21:28:09] [agent_2] File hash after: 361fa819
[21:28:09] [agent_2] === FINISHED ===
```

## agent_3
```
[21:28:08] [agent_3] === STARTING: Stale marker attack on EventBus and Scene ===
[21:28:09] [agent_3] File hash before: 1173c8ed
[21:28:09] [agent_3] Found 207 markers total
[21:28:09] [agent_3] Symbol table built with 207 entries
[21:28:09] [agent_3] Found Entity.__repr__ -> marker 2d540f
[21:28:09] [agent_3] Found Scene.add_entity -> marker 8351ba
[21:28:09] [agent_3] Found EventBus.emit -> marker c9d3fe
[21:28:09] [agent_3] Sleeping 0.1s to let other agents go first (stale marker test)...
[21:28:09] [agent_3] File hash after sleep (should differ if others edited): fedc7014
[21:28:09] [agent_3] Attempting STALE edit on emit marker c9d3fe...
[21:28:09] [agent_3] STALE edit result for emit: status=applied, reason=None
[21:28:09] [agent_3] Attempting STALE edit on add_entity marker 8351ba...
[21:28:09] [agent_3] STALE edit result for add_entity: status=applied, reason=None
[21:28:09] [agent_3] Attempting STALE edit on __repr__ marker 2d540f...
[21:28:09] [agent_3] STALE edit result for __repr__: status=applied, reason=None
[21:28:09] [agent_3] Re-reading file to check marker consistency...
[21:28:09] [agent_3] Markers after all edits: 207
[21:28:09] [agent_3] Stale markers (existed before but not after): 3
[21:28:09] [agent_3] New markers (didn't exist before): 3
[21:28:09] [agent_3] File hash after: 43b77b30
[21:28:09] [agent_3] === FINISHED ===
```

