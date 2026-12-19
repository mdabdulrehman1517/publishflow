from __future__ import annotations

from fastapi import APIRouter
from fastapi.responses import JSONResponse
from sqlalchemy import text

from ..db import get_engine
from ..settings import get_settings

router = APIRouter(prefix="/health", tags=["health"])


@router.get("/live")
def live() -> dict:
    """Process is up. Touches no dependency."""
    return {"status": "ok"}


def _expected_head() -> str | None:
    from alembic.config import Config
    from alembic.script import ScriptDirectory

    d = get_settings().migrations_dir
    if not d.exists():
        return None
    cfg = Config()
    cfg.set_main_option("script_location", str(d))
    return ScriptDirectory.from_config(cfg).get_current_head()


@router.get("/ready", responses={503: {"description": "Not ready"}})
def ready() -> JSONResponse:
    """Database reachable and migrated to head. Reports the real problem class, never secrets."""
    checks: dict[str, dict] = {}
    try:
        with get_engine().connect() as conn:
            conn.execute(text("SELECT 1"))
            checks["database"] = {"ok": True}
            try:
                current = conn.execute(text("SELECT version_num FROM alembic_version")).scalar()
            except Exception:
                current = None
            head = _expected_head()
            ok = head is not None and current == head
            checks["migrations"] = {
                "ok": ok,
                "current": current,
                "expected": head,
                **({} if ok else {"hint": "run: flipos migrate (compose runs it automatically)"}),
            }
    except Exception as exc:  # connection refused, timeout, auth failure...
        checks["database"] = {"ok": False, "error": type(exc).__name__,
                              "hint": "database unreachable; see README troubleshooting"}
        checks.setdefault("migrations", {"ok": False, "error": "unchecked"})
    all_ok = all(c["ok"] for c in checks.values())
    return JSONResponse(
        {"status": "ready" if all_ok else "not_ready", "checks": checks},
        status_code=200 if all_ok else 503,
    )
