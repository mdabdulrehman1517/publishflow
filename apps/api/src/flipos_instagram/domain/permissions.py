"""Role -> action matrix (least privilege). Server-side only; the UI merely mirrors it."""

from __future__ import annotations

from enum import StrEnum


class Role(StrEnum):
    VIEWER = "viewer"
    EDITOR = "editor"
    APPROVER = "approver"
    ADMIN = "admin"


ALL_ACTIONS = frozenset(
    {
        "post.read",
        "post.create",
        "post.update",
        "post.submit",
        "post.schedule",
        "post.approve",
        "post.cancel",
        "post.resolve",
        "post.reconcile",
        "asset.read",
        "asset.upload",
        "import.read",
        "import.create",
        "audit.read",
        "membership.read",
        "membership.manage",
        # Prompt 2: Instagram account connection. Connecting grants NO FlipOS access and no role.
        "connection.read",    # see status, handle, type, permitted actions (never tokens)
        "connection.check",   # run an on-demand health check
        "connection.manage",  # start/complete connect, reconnect, disconnect
        # Prompt 5: background dispatch. Reading the operator view is a viewer right; pausing is admin.
        "dispatch.read",
        "dispatch.pause",     # pause/resume this client's or one account's dispatch (global: CLI only)
    }
)

_VIEWER = {"post.read", "asset.read", "import.read", "connection.read", "dispatch.read"}
_EDITOR = _VIEWER | {
    "post.create",
    "post.update",
    "post.submit",
    "post.schedule",
    "post.cancel",
    "asset.upload",
    "import.create",
    "connection.check",
}
_APPROVER = _VIEWER | {"post.approve", "audit.read"}
_ADMIN = _EDITOR | _APPROVER | {"post.resolve", "post.reconcile", "membership.read", "membership.manage",
                                "connection.manage", "dispatch.pause"}

ROLE_ACTIONS: dict[Role, frozenset[str]] = {
    Role.VIEWER: frozenset(_VIEWER),
    Role.EDITOR: frozenset(_EDITOR),
    Role.APPROVER: frozenset(_APPROVER),
    Role.ADMIN: frozenset(_ADMIN),
}


def role_allows(role: str, action: str) -> bool:
    try:
        return action in ROLE_ACTIONS[Role(role)]
    except ValueError:
        return False
