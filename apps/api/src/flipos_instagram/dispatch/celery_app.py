"""Celery wiring (verified against the installed Celery 5.7.0 / kombu 5.7.0 / redis-py 8.2.1).

Choices, and why they are safe here because PostgreSQL owns every action's state:
- JSON only (``task_serializer``/``accept_content``): no pickle, nothing executable in a message.
- ``task_acks_late=True`` + ``task_reject_on_worker_lost=True``: a message is acknowledged after the task
  returns; if the worker process dies mid-task Redis keeps/redelivers it. Redelivery is harmless (the
  claim checks sequence, status and fence). Early ack would also be safe: the watchdog re-arms lost work.
- ``worker_prefetch_multiplier=1``: a worker reserves one message at a time (fairness, small blast radius).
- ``visibility_timeout`` (Redis transport): 300 s, above the hard task limit, so a running task's message
  is not handed to a second worker while it still runs. Even if it were, the fence makes it harmless.
- No Celery retries (``max_retries=0``, no autoretry): retries are the durable ``next_attempt_at`` policy
  in PostgreSQL, so the two cannot fight.
- No result backend (``task_ignore_result``): outcomes are in PostgreSQL.
- ``global_keyprefix``: every key this app writes in Redis starts with ``DISPATCH_BROKER_PREFIX``.
- Remote control and task events off: no extra reply queues, nothing else listening.
"""

from __future__ import annotations

import logging

from celery import Celery

from ..settings import get_settings

log = logging.getLogger("flipos.dispatch.celery")
TASK_NAME = "flipos.dispatch.execute"
_app: Celery | None = None


def make_app() -> Celery:
    s = get_settings()
    broker = s.dispatch_broker_url.get_secret_value() if s.dispatch_broker_url else "memory://"
    app = Celery("flipos_dispatch", broker=broker, set_as_current=False)
    app.conf.update(
        task_serializer="json", accept_content=["json"], result_serializer="json",
        task_ignore_result=True, result_backend=None,
        task_acks_late=True, task_reject_on_worker_lost=True, task_acks_on_failure_or_timeout=True,
        worker_prefetch_multiplier=1,
        task_time_limit=s.dispatch_task_time_limit, task_soft_time_limit=max(1, int(s.dispatch_task_time_limit * 0.8)),
        task_default_queue=s.dispatch_queue, task_create_missing_queues=True,
        broker_transport_options={"visibility_timeout": 300, "global_keyprefix": s.dispatch_broker_prefix,
                                  "socket_connect_timeout": 2, "socket_timeout": 5},
        broker_connection_retry_on_startup=True, broker_connection_timeout=3, broker_pool_limit=4,
        task_publish_retry=False,
        worker_enable_remote_control=False, worker_send_task_events=False, task_send_sent_event=False,
        worker_hijack_root_logger=False, worker_redirect_stdouts=False,
        broker_heartbeat=0,
    )

    @app.task(name=TASK_NAME, bind=True, acks_late=True, max_retries=0, ignore_result=True)
    def execute(self, payload):  # payload: opaque ids only (see dispatch.worker._parse)
        from ..db import get_sessionmaker
        from . import worker
        try:
            return worker.handle(get_sessionmaker(), payload)
        except Exception as e:  # log the class only: never message bodies or values
            log.error("dispatch task error=%s", type(e).__name__)
            raise

    return app


def _start_worker_heartbeat(**_kw) -> None:
    """Liveness for the worker service: a daemon thread writes a heartbeat every 5 s with the process's
    received/completed counters (ids and counts only)."""
    import threading

    from ..db import get_sessionmaker
    from . import health, worker

    def loop():
        factory = get_sessionmaker()
        while True:
            problem = get_settings().dispatch_config_problem()
            try:
                health.beat(factory, "worker", f"idle:{problem}" if problem else "running", dict(worker._counters))
            except Exception as e:
                log.warning("worker heartbeat failed error=%s", type(e).__name__)
            threading.Event().wait(5)

    threading.Thread(target=loop, name="flipos-dispatch-heartbeat", daemon=True).start()


def _connect_signals() -> None:
    from celery.signals import worker_ready
    worker_ready.connect(_start_worker_heartbeat, weak=False)


_connect_signals()


def get_app() -> Celery:
    global _app
    if _app is None:
        _app = make_app()
    return _app


def sender(payload: dict, message_id: str) -> None:
    """Publish one message; raises on any broker problem (no retries here: the relay decides)."""
    get_app().send_task(TASK_NAME, args=[payload], task_id=message_id, queue=get_settings().dispatch_queue,
                        retry=False, serializer="json")


# ``celery -A flipos_instagram.dispatch.celery_app worker`` imports this module-level name.
app = get_app()
