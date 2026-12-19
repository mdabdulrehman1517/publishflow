# Background dispatch (Prompt 5): operator runbook

The dispatcher takes saved schedules (`PENDING`) and runs them in the background:
- **local preparation** before the due time;
- a **handoff** at or after the due time.

The handoff ends in `AWAITING_PUBLISHER`. That is the end of this phase. Nothing is published:
- there is no Meta call;
- no container or media id is created or invented;
- no post is ever marked `READY` or `PUBLISHED` by this code.

Preparation is a **local simulation**. It re-checks the post, the revision, the media and the
destination from the database and records the result. Prompt 6 adds a real publisher behind
`AWAITING_PUBLISHER`.

**Defaults.** Both are off: `DISPATCH_ENABLED=false` and `INSTAGRAM_PROVIDER_MODE=disabled`. The
dispatch services are in a Compose **profile** (`dispatch`), so a plain `docker compose up` does not
start them.

**Live publishing.** `LIVE_PUBLISHING_ENABLED=true` is still refused at start-up.

**Simulator in production.** Production refuses the simulator and the fault hooks.

## States

| Status | Meaning | Who moves it on |
|---|---|---|
| `PENDING` | saved schedule, outside the preparation window | sweeper (at `due − prepare lead`) |
| `AWAITING_APPROVAL` | review-required client, not approved; never prepared | an approver |
| `QUEUED` | a PREPARE action and its outbox message exist | relay → worker |
| `PREPARING` | a worker holds the claim (lease + fence) | worker, or the watchdog if the lease expires |
| `RETRY_WAIT` | a retryable failure; `next_action_at` is the next try (backoff with jitter) | sweeper |
| `PREPARED` | local preparation recorded; `next_action = HANDOFF` | handoff pass at DB time ≥ due |
| `AWAITING_PUBLISHER` | handed off at or after due time (simulation, **not published**) | Prompt 6 |
| `MISSED` | not handed off by due + grace (600 s, inclusive) | operator: reschedule or cancel |
| `BLOCKED_AUTH` | the destination needs to be reconnected | operator: reconnect, then resume |
| `NEEDS_REVIEW` | retries or deliveries exhausted, or an unexpected error | operator |
| `PUBLISHING`, `UNKNOWN_PUBLISH` | quarantined, **read-only**: the dispatcher never touches them | reconciliation (later phase) |
| `CANCELLED` | cancelled by a user | — |

An edit, reschedule or cancel of a held post **supersedes** its open actions in the same transaction:
- an edited post goes back to `PENDING` (or `AWAITING_APPROVAL`);
- late messages for the old revision or generation are acknowledged and ignored.

## Topology

```
PostgreSQL  ←─ sweeper   (PENDING→QUEUED, PREPARED→HANDOFF, RETRY_WAIT, MISSED; writes action + outbox in one txn)
            ←─ relay     (leases outbox rows, sends to Redis OUTSIDE any txn, records SENT)
            ←─ watchdog  (lost messages, expired claims, stale actions, retries; rearms with a new delivery_seq)
            ←─ worker    (Celery, acks_late, prefetch 1; claims with fence+1 and a lease; completes or fails)
Redis       ←─ relay → worker   (transport only: no persistence, no result backend; losing it loses nothing)
```

**Source of truth.** The database is the only one. A Redis message is only a hint that work may exist.

**Message checks.** Every message is checked against:
- the action row (status, `delivery_seq`, fence);
- the post (revision, generation, connection generation);
- the eligibility predicate.

A duplicate or stale message has no effect.

**Exactly-once local effect.** This is enforced by `dispatch_executions`, with a unique key on post,
revision, schedule generation and step.

**Lock order** (every writer, so no deadlocks):
1. pause gate (advisory 727005);
2. post `FOR UPDATE`;
3. connection `FOR SHARE`;
4. action `FOR UPDATE`;
5. `clock_timestamp()`.

User paths take the client lock (727003) first.

**Clock.** `clock_timestamp()` from PostgreSQL is the only clock, via `dispatch/clock.py`. That covers
due checks, leases, backoff, outbox times and heartbeats. Container clocks are never compared with each
other.

## Configuration (defaults)

| Setting | Default | Notes |
|---|---|---|
| `DISPATCH_ENABLED` | `false` | services idle with a visible reason when off |
| `DISPATCH_BROKER_URL` | built by Compose from `REDIS_PASSWORD` | `redis://` or `rediss://` with host and password, otherwise `broker_not_configured`; never printed or logged (URL user-info is redacted) |
| `DISPATCH_BROKER_PREFIX` / `DISPATCH_QUEUE` | `flipos:dispatch:` / `flipos.dispatch` | every Redis key carries the prefix |
| `DISPATCH_PREPARE_LEAD_IMAGE` / `_CAROUSEL` / `_VIDEO` | 120 / 600 / 900 s | when preparation may start |
| `DISPATCH_LATE_GRACE_SECONDS` | 600 | then `MISSED` |
| `DISPATCH_SWEEP_INTERVAL` / `_RELAY_` / `_WATCHDOG_` | 2 / 0.5 / 5 s | |
| `DISPATCH_LEASE_SECONDS` / `_RELAY_LEASE_SECONDS` | 30 / 15 | |
| `DISPATCH_DELIVERY_DEADLINE_SECONDS` | 60 | a SENT message not claimed by then is re-armed |
| `DISPATCH_MAX_DELIVERIES` / `_MAX_ATTEMPTS` | 8 / 4 | then `NEEDS_REVIEW` |
| `DISPATCH_BACKOFF_BASE_SECONDS` / `_MAX_` | 5 / 300 | exponential with jitter |
| `DISPATCH_SWEEP_PER_CLIENT` / `_INFLIGHT_PER_CLIENT` | 10 / 4 | fairness: one busy client cannot starve another |
| `DISPATCH_FAULT_INJECTION` | `false` | isolated tests only; refused in production |

**Redis** (Compose service `redis`, profile `dispatch`):
- pinned by digest, password from `REDIS_PASSWORD`;
- no RDB and no AOF;
- `maxmemory 128mb` with `noeviction`;
- internal network only.

If `REDIS_PASSWORD` is unset, the container sleeps and prints a message saying so.
`scripts/bootstrap-env.sh` adds `DISPATCH_ENABLED=false` and a random `REDIS_PASSWORD` only when they
are missing. It never overwrites a key.

## Running it locally

```bash
# 1. Generate missing local keys (keeps existing ones), then turn the dispatcher on.
bash scripts/bootstrap-env.sh            # adds DISPATCH_ENABLED=false and REDIS_PASSWORD only if missing
# 2. Edit .env: DISPATCH_ENABLED=true (and INSTAGRAM_PROVIDER_MODE=simulated to have a destination).
docker compose --profile dispatch up -d --wait
docker compose exec api flipos dispatch-status            # backlog by status, pauses, component heartbeats
```

To return to the default, set `DISPATCH_ENABLED=false` and run
`docker compose --profile dispatch stop redis dispatch-sweeper dispatch-relay dispatch-watchdog dispatch-worker`.

**The isolated demo** (real PostgreSQL, Redis and Celery, plus a worker kill and a Redis restart) is
`scripts/e2e-dispatch.sh`. It runs in project `flipos-e2e-dispatch` and removes only that project's
volumes.

## Operator commands

| Command | Effect |
|---|---|
| `flipos dispatch-status [--client <id>]` | backlog per status, oldest due, active pauses, heartbeat age per component |
| `flipos dispatch-pause --global \| --client <id> [--account <connection id>] --reason "…"` | stop new work at that scope; work in flight finishes; audited |
| `flipos dispatch-resume …` (same scope flags) | lift the pause; the sweeper picks the work up again on its next pass |
| `flipos dispatch-health --component sweep\|relay\|watchdog\|worker --max-age N` | exit 1 if this container's component wrote no database heartbeat in N s. The Compose health check does the same comparison more cheaply: each process refreshes `/tmp/flipos-dispatch-<component>.beat` after every committed heartbeat, and the check compares its age (under 30 s) with the container's own clock, without starting Python |
| `flipos check-config` | prints the dispatch line (enabled, broker configured yes/no, prefix); never the URL |

**Pausing from the web.** Admins can pause and resume a client from `/schedule`
(`POST /api/clients/{id}/dispatch/pause|resume`, permission `dispatch.pause`). Everyone with
`dispatch.read` sees the backlog and the heartbeats.

**Labels.** Every post shows its planned times (prepare at, due, deadline) next to what was observed
(prepared, handed off, missed), with the reason and last error code. No label uses a success colour. The
final label reads "Handed off at due time: waiting for publisher (simulation, not published)".

## Recovery

| Situation | What happens | What to do |
|---|---|---|
| Worker killed mid-task | Celery re-delivers (acks_late, reject on worker lost). Otherwise the watchdog finds the expired lease, fences it and re-arms. The old worker's late write is refused by the fence. | Nothing. Audit `dispatch.claim_recovered`. |
| Redis down | The relay records `broker_unavailable` and keeps rows `PENDING`. The loops stay up. | Start Redis. The relay sends the backlog. |
| Redis restarted, messages lost | After `DISPATCH_DELIVERY_DEADLINE_SECONDS` the watchdog re-arms with a new `delivery_seq`. | Nothing. |
| Post past due + 600 s | `MISSED`. It is never handed off late. | Reschedule or cancel it. |
| Retries exhausted | `NEEDS_REVIEW` with the last error code. | Fix the cause, then edit or reschedule. |
| Destination reconnect required | `BLOCKED_AUTH`. | Reconnect, then "resume after reconnect". |
| Everything must stop now | `flipos dispatch-pause --global --reason …` | Resume when ready. |
| Quarantined post | Never touched by the dispatcher. | Wait for reconciliation (a later phase). |

**Logs.** Logs carry ids and codes only: post, action, fence, `delivery_seq`, error code. They never
include captions, URLs, tokens or the broker URL.

## Limits and decisions

- **Fencing limit:** fences protect database writes only. An external side effect (Prompt 6's Meta
  call) needs its own idempotency key and reconciliation. A fence cannot recall a request that was
  already sent.
- **Single database clock:** there is no wall-clock scheduling in workers. When the database is
  unreachable nothing moves, and that is intended.
- **Connection renewal:** not periodic in this phase. Health checks only. Renewal belongs with real
  tokens.
- **Throughput:** sized for an agency's volume, not bulk. T5-08 measured claim and handoff latency per
  client under one busy client. See [progress.md](progress.md).
- **Downgrade `0005 → 0004`:** refused, with nothing changed, while any post is `PREPARED` or
  `AWAITING_PUBLISHER` or has `next_action = HANDOFF`. Those states do not exist in `0004`.

**Phase 6 handoff:** the publisher consumes `AWAITING_PUBLISHER` posts. It must:
- recheck eligibility under the same lock order;
- use a durable idempotency key per (post, revision, generation);
- move the post to `PUBLISHING` before any provider call, and to `UNKNOWN_PUBLISH` on an ambiguous
  outcome.
