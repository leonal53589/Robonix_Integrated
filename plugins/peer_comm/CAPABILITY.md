---
description: Bidirectional multi-robot coordination plugin — station arrival/completion notification, readiness check, and cancel forwarding.
---

# Peer Comm Skill (`robonix/skill/peer_comm`)

Unifies cross-machine messaging across Station A, Station B, and the Mobile Thor robot.

## Tools

- `robonix/skill/peer_comm/notify`: Receive and record a peer event (`arrival`, `candy_ready`, `delivery_done`, `cancel`, etc.) with task correlation and pose/payload metadata.
- `robonix/skill/peer_comm/station_ready`: Query whether a target peer/station has emitted a matching readiness/completion event after `after_seq`.
