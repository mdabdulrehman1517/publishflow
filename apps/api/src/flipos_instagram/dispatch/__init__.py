"""Prompt 5: durable background dispatch (sweep -> outbox -> relay -> Redis/Celery -> worker; watchdog).

PostgreSQL is the only authority: due time, current revision, schedule and connection generations,
approval, the next action, leases/fences and outcomes all live there. Redis carries opaque wake-up
messages that may be lost or duplicated. This phase performs NO provider writes: preparation is a
local, clearly labelled simulation and the final step is a handoff to a waiting state for Prompt 6.
See docs/instagram/dispatch.md.
"""
