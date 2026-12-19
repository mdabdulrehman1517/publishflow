"""Monthly CSV import: preview (creates nothing) -> one confirmed commit (all rows or none).

Preview
  Parses the CSV strictly, matches asset names ONLY inside the upload set the operator selected (plus
  explicit disambiguation), resolves every wall time on the server, runs the same validation as single
  posts, classifies rows against existing external ids, and stores a server-side snapshot bound to the
  actor, client, destination identity + connection generation, approval policy, client zone, validation
  versions, every row's canonical content (ordered asset ids + digests, resolved instants) and the
  selection. It holds the referenced assets against cleanup while it is open. It creates no posts.

Commit
  Durable idempotency on ``import_batches (client_id, idempotency_key)``: an identical retry returns
  the original receipt even after the preview expired; the same key with a different request is 409.
  Under the client lock it re-reads membership, policy, zone, versions, destination (row lock), assets
  (share locks + digest), existing external ids (row locks) and DATABASE time, and refuses the whole
  commit if anything differs from the snapshot. Batch receipt, row outcomes, posts, revisions, media
  items and audit are written in one transaction. No external calls happen here at all.
"""

from __future__ import annotations

import hashlib
import json
import re
import uuid
from collections import Counter, defaultdict
from datetime import datetime, timedelta

from sqlalchemy import func, insert, select, update
from sqlalchemy.orm import Session

from ..auth import ClientContext
from ..domain.permissions import role_allows
from ..errors import AppError, ErrorCode, FieldError, not_found
from ..media.uploads import lock_client
from ..models import (
    ClientAccount,
    ImportBatch,
    ImportPreview,
    ImportPreviewAsset,
    ImportRecord,
    InstagramConnection,
    Membership,
    PostMediaItem,
    PostRevision,
    PublishAuditLog,
    ScheduledPost,
    UploadAsset,
)
from ..services.connections import live_connection
from ..services.idempotency import validate_key
from ..settings import get_settings
from . import clock, csvio, timeresolve, validate
from .service import problems_error

EXTERNAL_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:\-]{0,99}$")
URL_RE = re.compile(r"^[A-Za-z][A-Za-z0-9+.\-]*://|^www\.", re.IGNORECASE)
SCHEDULED_STATUSES = ("PENDING", "AWAITING_APPROVAL")
STRUCTURAL = {"wrong_field_count", "field_too_long", "invalid_external_id", "duplicate_external_id"}


def _h(obj) -> str:
    return hashlib.sha256(json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                                     default=str).encode()).hexdigest()


def _iso(d: datetime | None) -> str | None:
    return d.astimezone(timeresolve.UTC).isoformat().replace("+00:00", "Z") if d else None


def _p(code: str, field: str, message: str, fix: str, severity: str = "error", **extra) -> dict:
    return {"code": code, "field": field, "message": message, "fix": fix, "severity": severity, **extra}


def _require(ctx: ClientContext) -> None:
    ctx.require("import.create")
    ctx.require("post.submit" if ctx.client.requires_approval else "post.schedule")


def _stale(reason: str, message: str, **details) -> AppError:
    return AppError(409, ErrorCode.PREVIEW_STALE, message + " Nothing was scheduled; preview the file again.",
                    details={"reason": reason, "posts_created": 0, **details})


# ------------------------------------------------------------------------------------------------
# preview
# ------------------------------------------------------------------------------------------------
def preview(db: Session, ctx: ClientContext, *, csv_text: str, file_name: str | None, asset_ids: list[uuid.UUID],
            disambiguation: dict[str, uuid.UUID], external_ids: list[str] | None) -> dict:
    _require(ctx)
    s = get_settings()
    if len(asset_ids) > s.import_max_upload_set:
        raise AppError(413, ErrorCode.IMPORT_TOO_LARGE, f"Select at most {s.import_max_upload_set} files.",
                       details={"posts_created": 0})
    try:
        parsed = csvio.parse(csv_text, max_bytes=s.import_max_bytes, max_rows=s.import_max_rows,
                             max_field_chars=s.import_max_field_chars)
    except csvio.CsvRejected as e:
        raise AppError(413 if e.too_large else 422, ErrorCode.IMPORT_TOO_LARGE if e.too_large else
                       ErrorCode.IMPORT_INVALID, e.message,
                       fields=[FieldError(path="body.csv_text", code=e.code, message=f"{e.message} {e.fix}")],
                       details={"code": e.code, "line": e.line, "fix": e.fix, "posts_created": 0}) from None

    lock_client(db, ctx.client.id)  # serializes with cleanup (asset holds), attach and commits
    conn = live_connection(db, ctx.client.id)
    tp = validate.target_problems(conn, None)
    if tp:
        raise problems_error(tp, "There is no schedulable destination for this client. Nothing was created.",
                             code=ErrorCode.IMPORT_INVALID)
    assert conn is not None

    # --- the explicitly selected upload set (client-scoped; an unknown id reveals nothing) ---
    set_ids = list(dict.fromkeys(asset_ids))
    found = {a.id: a for a in db.execute(select(UploadAsset).where(
        UploadAsset.client_id == ctx.client.id, UploadAsset.id.in_(set_ids)).with_for_update(read=True)).scalars()}
    unknown = [i for i, aid in enumerate(set_ids) if aid not in found]
    if unknown:
        raise AppError(422, ErrorCode.IMPORT_INVALID, "Some selected files are not available in this client.",
                       fields=[FieldError(path=f"body.asset_ids[{i}]", code="unknown_asset",
                                          message="Not found.") for i in unknown], details={"posts_created": 0})
    by_name: dict[str, list[UploadAsset]] = defaultdict(list)
    for aid in set_ids:
        by_name[found[aid].display_filename or ""].append(found[aid])
    bad_dis = [n for n, aid in disambiguation.items()
               if aid not in found or (found[aid].display_filename or "") != n]
    if bad_dis:
        raise AppError(422, ErrorCode.IMPORT_INVALID, "A disambiguation choice does not name a selected file "
                       "with that name.", fields=[FieldError(path=f"body.disambiguation.{n}", code="invalid_choice",
                                                             message="Choose one of the listed files.")
                                                  for n in bad_dis], details={"posts_created": 0})

    tz_client = ctx.client.timezone
    now = clock.db_now(db)
    selection = None if external_ids is None else list(dict.fromkeys(external_ids))
    present = {r.values.get("external_id", "") for r in parsed.rows}
    if selection is not None:
        missing_sel = [e for e in selection if e not in present]
        if missing_sel or not selection:
            raise AppError(422, ErrorCode.IMPORT_INVALID, "The selection must name external ids from this file.",
                           details={"unknown_external_ids": missing_sel[:50], "posts_created": 0})

    ext_counts = Counter(r.values.get("external_id", "") for r in parsed.rows)
    existing = {p.external_id: p for p in db.execute(select(ScheduledPost).where(
        ScheduledPost.client_id == ctx.client.id, ScheduledPost.target_environment == conn.environment,
        ScheduledPost.target_account_id == conn.provider_account_id,
        ScheduledPost.external_id.in_([e for e in present if e]))).scalars()}

    rows = [_build_row(raw, by_name=by_name, disambiguation=disambiguation, found=found, conn=conn,
                       tz_client=tz_client, now=now, ext_counts=ext_counts, existing=existing,
                       selected=selection is None or raw.values.get("external_id") in selection)
            for raw in parsed.rows]
    _cross_row_warnings(db, ctx, rows)

    sel = [r for r in rows if r["selected"]]
    counts = {"rows": len(rows), "selected": len(sel),
              "errors": sum(1 for r in sel if r["problems"]),
              "warnings": sum(1 for r in sel if r["warnings"]),
              **{k: sum(1 for r in rows if r["outcome"] == k) for k in
                 ("create", "unchanged", "kept_cancelled", "kept_edited", "error", "not_selected")},
              "blank_lines": parsed.blank_lines}
    can_commit = bool(sel) and counts["errors"] == 0
    versions = {**validate.versions(), "client_timezone": tz_client}
    content_hash = _h({"rows": [[r["row"], r["external_id"], r["outcome"], r["content_hash"], r["selected"]]
                                for r in rows],
                       "destination": [str(conn.id), conn.environment, conn.provider_account_id, conn.generation],
                       "requires_approval": ctx.client.requires_approval, "role": ctx.role, "versions": versions,
                       "selection": selection})

    # one open review per actor and client: older ones stop holding assets
    db.execute(update(ImportPreview).where(
        ImportPreview.client_id == ctx.client.id, ImportPreview.created_by_user_id == ctx.user.id,
        ImportPreview.status == "OPEN").values(status="SUPERSEDED", closed_at=func.now()))
    pv = db.execute(insert(ImportPreview).values(
        client_id=ctx.client.id, created_by_user_id=ctx.user.id, file_name=(file_name or None),
        file_sha256=hashlib.sha256(csv_text.encode("utf-8")).hexdigest(), file_bytes=len(csv_text.encode("utf-8")),
        selection=selection, content_hash=content_hash, row_count=len(rows), valid_count=len(sel) - counts["errors"],
        error_count=counts["errors"], warning_count=counts["warnings"], can_commit=can_commit,
        target_connection_id=conn.id, target_environment=conn.environment, target_account_id=conn.provider_account_id,
        target_connection_generation=conn.generation, target_handle=conn.display_username,
        requires_approval=ctx.client.requires_approval, actor_role=ctx.role, versions=versions, rows=rows,
        expires_at=now + timedelta(minutes=s.import_preview_ttl_minutes),
    ).returning(ImportPreview)).scalar_one()
    held = {m["asset_id"]: m["sha256"] for r in rows for m in r["media"] if m.get("asset_id")}
    for aid, sha in held.items():
        db.execute(insert(ImportPreviewAsset).values(preview_id=pv.id, asset_id=uuid.UUID(aid),
                                                     client_id=ctx.client.id, sha256=sha))
    return preview_out(pv, counts=counts, limit=100, offset=0, only=None, bom=parsed.bom)


def _build_row(raw: csvio.RawRow, *, by_name, disambiguation, found, conn: InstagramConnection, tz_client: str,
               now: datetime, ext_counts: Counter, existing: dict, selected: bool) -> dict:
    v = raw.values
    problems = [_p(c, f, m, fx) for (c, f, m, fx) in raw.problems]
    warnings: list[dict] = []
    ext = v["external_id"]
    if not EXTERNAL_ID_RE.match(ext):
        problems.append(_p("invalid_external_id", "external_id", "external_id must be 1-100 letters, digits or "
                           ". _ : - (starting with a letter or digit).", "Give each row a stable id like acme-2027-01-05."))
    elif ext_counts[ext] > 1:
        problems.append(_p("duplicate_external_id", "external_id", f"'{ext}' appears {ext_counts[ext]} times in "
                           "this file.", "Give each row its own external_id."))
    csv_fmt = v["format"]
    fmt = validate.CSV_FORMATS.get(csv_fmt)
    if fmt is None:
        problems.append(_p("invalid_format", "format", f"'{csv_fmt}' is not a format.",
                           "Use IMAGE, CAROUSEL, REELS or STORIES (capitals)."))

    # --- media names: only inside the selected upload set ---
    media: list[dict] = []
    assets: list[UploadAsset] = []
    names = v["asset_names"].split("|") if v["asset_names"] != "" else []
    if not names:
        problems.append(_p("media_required", "asset_names", "No file is named.", "List the file names, "
                           "separated by |, in the order they should appear."))
    for pos, raw_name in enumerate(names, start=1):
        name = raw_name.strip()
        entry: dict = {"position": pos, "name": name}
        media.append(entry)
        if name == "":
            problems.append(_p("asset_name_empty", f"asset_names[{pos}]", f"File {pos} is empty.",
                               "Remove the extra | or add the file name."))
            continue
        if URL_RE.search(name):
            problems.append(_p("asset_name_is_url", f"asset_names[{pos}]", f"'{name}' is a web address.",
                               "Upload the file and use its file name; links are never fetched."))
            continue
        if "/" in name or "\\" in name or name in (".", ".."):
            problems.append(_p("asset_name_is_path", f"asset_names[{pos}]", f"'{name}' is a path.",
                               "Use only the file name (for example beans.jpg)."))
            continue
        chosen = disambiguation.get(name)
        if chosen is not None:
            a = found[chosen]
        else:
            cands = by_name.get(name, [])
            if not cands:
                near = sorted({n for n in by_name if n.lower() == name.lower()})
                problems.append(_p("missing_asset", f"asset_names[{pos}]", f"'{name}' is not among the selected "
                                   "files.", (f"Did you mean {', '.join(near)}? " if near else "")
                                   + "Upload it (or select it) and preview again, or correct the name."))
                continue
            if len(cands) > 1:
                problems.append(_p("ambiguous_asset_name", f"asset_names[{pos}]", f"{len(cands)} selected files "
                                   f"are named '{name}'.", "Choose which file this row means.",
                                   options=[{"asset_id": str(c.id), "byte_size": c.byte_size,
                                             "sha256_prefix": c.sha256[:12], "created_at": _iso(c.created_at)}
                                            for c in cands]))
                continue
            a = cands[0]
        if any(m.get("asset_id") == str(a.id) for m in media[:-1]):
            problems.append(_p("duplicate_asset_in_row", f"asset_names[{pos}]", f"'{name}' is used twice in "
                               "this row.", "Each carousel item must be a different file."))
            continue
        entry.update(asset_id=str(a.id), sha256=a.sha256, kind=a.kind, width=a.width, height=a.height,
                     status=a.status)
        assets.append(a)

    # --- caption: composed exactly as published, never truncated ---
    composed, cap_problems = validate.compose_caption(v["caption"], v["hashtags"])
    problems += [p.as_dict() for p in cap_problems + validate.caption_problems(composed)]
    for col in ("caption", "hashtags"):
        if csvio.formula_like(v[col]):
            warnings.append(_p("formula_like_text", col, f"The {col} starts with '{v[col][:1]}'. It is kept as plain "
                               "text and never evaluated; exports prefix it with an apostrophe.",
                               "No action needed unless this was a spreadsheet formula by mistake.", "warning"))

    # --- time ---
    tz_name = v["timezone"] or tz_client
    resolved = None
    try:
        resolved = timeresolve.resolve(v["local_date"], v["local_time"], tz_name, v["utc_offset"] or None)
    except timeresolve.TimeProblem as e:
        problems.append(_p(e.code, e.field, e.message, e.fix, options=e.options))
    if not v["timezone"]:
        warnings.append(_p("client_timezone_used", "timezone", f"No zone given; the client zone {tz_client} is used.",
                           "Add a timezone to make the row explicit.", "warning"))

    content_hash = None
    full = fmt is not None and resolved is not None and len(assets) == len(names) and names
    if full:
        # Media identity for "is this the same post?" is the ordered DIGESTS: re-uploading the same files
        # gives new asset ids but the same content. The commit still binds each asset id + digest.
        content_hash = _h({"external_id": ext, "format": fmt, "media_sha256": [a.sha256 for a in assets],
                           "caption": composed, "utc": _iso(resolved.utc), "timezone": resolved.tz_name,
                           "wall": resolved.wall.isoformat(), "offset": resolved.offset_minutes})

    # --- against existing posts with this external id (same client, environment and account) ---
    post = existing.get(ext)
    # Problems with the row itself always block; content problems do not matter for a row that will not
    # be written (kept or unchanged), because the existing post is left exactly as it is.
    structural = [p for p in problems if p["code"] in STRUCTURAL]
    if post is not None:
        if post.status == "CANCELLED":
            outcome = "kept_cancelled"
            warnings.append(_p("existing_cancelled", "external_id", "A post with this id was cancelled. It stays "
                               "cancelled and is not recreated.", "Use a new external_id to schedule it again.",
                               "warning"))
            problems = structural
        elif post.current_revision_no != post.imported_revision_no or post.import_content_hash is None:
            outcome = "kept_edited"
            warnings.append(_p("existing_edited", "external_id", "A post with this id was changed in FlipOS after "
                               "import. Those changes are kept; this row does not overwrite them.",
                               "Edit the post directly if it needs more changes.", "warning"))
            problems = structural
        elif content_hash is not None and content_hash == post.import_content_hash:
            outcome = "unchanged"
            problems = structural
        else:
            outcome = "error"
            problems.append(_p("existing_changed", "external_id", "A scheduled post already uses this id with "
                               "different content, media or time. It is not overwritten.",
                               "Edit the scheduled post directly, or give this row a new external_id."))
    else:
        if fmt is not None:
            problems += [p.as_dict() for p in validate.target_problems(conn, fmt)]
        if resolved is not None:
            problems += [p.as_dict() for p in validate.time_problems(resolved.utc, now)]
        if fmt is not None and assets and len(assets) == len(names):
            problems += [p.as_dict() for p in validate.media_problems(fmt, assets, field="asset_names")]
        outcome = "error" if problems else "create"
    if problems:
        outcome = "error"
    if not selected:
        outcome = "not_selected"
    return {
        "row": raw.row, "line": raw.line, "external_id": ext, "format": csv_fmt, "post_format": fmt,
        "selected": selected, "outcome": outcome, "problems": problems, "warnings": warnings, "media": media,
        "caption": composed, "caption_stats": validate.measure(composed),
        "local": None if resolved is None else {"local_date": v["local_date"], "local_time": v["local_time"],
                                                "timezone": resolved.tz_name, "utc_offset": resolved.offset_text},
        "utc": _iso(resolved.utc) if resolved else None,
        "display": timeresolve.local_view(resolved.utc, tz_client) if resolved else None,
        "wall": resolved.wall.isoformat() if resolved else None,
        "offset_minutes": resolved.offset_minutes if resolved else None,
        "content_hash": content_hash, "existing_post_id": str(post.id) if post is not None else None,
        "raw": v,
    }


def _cross_row_warnings(db: Session, ctx: ClientContext, rows: list[dict]) -> None:
    """Same-slot and duplicate-content warnings (shown, never blocking, never dropping rows)."""
    new = [r for r in rows if r["outcome"] == "create"]
    by_slot: dict[str, list[dict]] = defaultdict(list)
    for r in new:
        by_slot[r["utc"]].append(r)
    instants = [datetime.fromisoformat(r["utc"].replace("Z", "+00:00")) for r in new]
    taken: dict[str, int] = {}
    if instants:
        for at, n in db.execute(select(ScheduledPost.scheduled_at, func.count()).where(
                ScheduledPost.client_id == ctx.client.id, ScheduledPost.status.in_(SCHEDULED_STATUSES),
                ScheduledPost.scheduled_at.in_(instants)).group_by(ScheduledPost.scheduled_at)).all():
            taken[_iso(at)] = n
    for slot, group in by_slot.items():
        if len(group) > 1 or slot in taken:
            others = [g["row"] for g in group]
            for r in group:
                r["warnings"].append(_p("same_slot", "local_time", "Another post is scheduled for the same minute "
                                        f"(rows {', '.join(map(str, others))}"
                                        + (f"; {taken[slot]} already scheduled" if slot in taken else "") + ").",
                                        "Fine if intended; otherwise move one of them.", "warning",
                                        rows=others))
    by_content: dict[tuple, list[dict]] = defaultdict(list)
    for r in new:
        by_content[(r["caption"], tuple(m.get("asset_id") for m in r["media"]))].append(r)
    for group in by_content.values():
        if len(group) > 1:
            others = [g["row"] for g in group]
            for r in group:
                r["warnings"].append(_p("possible_duplicate", "caption", "Same caption and media as rows "
                                        f"{', '.join(map(str, others))}.", "Fine if intended; otherwise change one.",
                                        "warning", rows=others))


def preview_out(pv: ImportPreview, *, counts: dict | None = None, limit: int, offset: int, only: str | None,
                bom: bool | None = None) -> dict:
    rows = pv.rows
    if only == "problems":
        rows = [r for r in rows if r["problems"] or r["warnings"]]
    elif only == "errors":
        rows = [r for r in rows if r["problems"]]
    if counts is None:
        sel = [r for r in pv.rows if r["selected"]]
        counts = {"rows": len(pv.rows), "selected": len(sel), "errors": pv.error_count, "warnings": pv.warning_count,
                  **{k: sum(1 for r in pv.rows if r["outcome"] == k) for k in
                     ("create", "unchanged", "kept_cancelled", "kept_edited", "error", "not_selected")}}
    return {
        "id": str(pv.id), "status": pv.status, "file_name": pv.file_name, "file_sha256": pv.file_sha256,
        "content_hash": pv.content_hash, "can_commit": pv.can_commit, "counts": counts,
        "destination": {"connection_id": str(pv.target_connection_id), "environment": pv.target_environment,
                        "account_id": pv.target_account_id, "connection_generation": pv.target_connection_generation,
                        "handle": pv.target_handle},
        "requires_approval": pv.requires_approval, "status_after_commit":
            "AWAITING_APPROVAL" if pv.requires_approval else "PENDING",
        "versions": pv.versions, "selection": pv.selection, "expires_at": _iso(pv.expires_at),
        "committed_batch_id": str(pv.committed_batch_id) if pv.committed_batch_id else None,
        "rows": rows[offset:offset + limit], "rows_total": len(rows), "limit": limit, "offset": offset,
        "bom": bom, "posts_created": 0, "simulation_only": True,
    }


def _own_preview(db: Session, ctx: ClientContext, preview_id: uuid.UUID, *, lock: bool = False) -> ImportPreview:
    q = select(ImportPreview).where(ImportPreview.id == preview_id, ImportPreview.client_id == ctx.client.id,
                                    ImportPreview.created_by_user_id == ctx.user.id)
    if lock:
        q = q.with_for_update().execution_options(populate_existing=True)
    pv = db.execute(q).scalar_one_or_none()
    if pv is None:
        raise not_found("Import preview")
    return pv


def get_preview(db: Session, ctx: ClientContext, preview_id: uuid.UUID, *, limit: int, offset: int,
                only: str | None) -> dict:
    ctx.require("import.read")
    return preview_out(_own_preview(db, ctx, preview_id), limit=limit, offset=offset, only=only)


def errors_csv(db: Session, ctx: ClientContext, preview_id: uuid.UUID) -> str:
    """Every row with a problem or warning, original cells first, then what to fix. Formula-safe."""
    ctx.require("import.read")
    pv = _own_preview(db, ctx, preview_id)
    out: list[list] = [["row", "line", *csvio.HEADER, "severity", "code", "field", "problem", "fix"]]
    for r in pv.rows:
        for p in r["problems"] + r["warnings"]:
            out.append([r["row"], r["line"], *[r["raw"].get(h, "") for h in csvio.HEADER], p["severity"], p["code"],
                        p["field"], p["message"], p["fix"]])
    return csvio.write(out)


# ------------------------------------------------------------------------------------------------
# commit
# ------------------------------------------------------------------------------------------------
def commit_request_hash(preview_id: uuid.UUID, content_hash: str, connection_id: uuid.UUID, generation: int) -> str:
    return _h({"op": "import.commit", "preview_id": str(preview_id), "content_hash": content_hash,
               "destination": [str(connection_id), generation]})


def commit(db: Session, ctx: ClientContext, *, preview_id: uuid.UUID, content_hash: str,
           connection_id: uuid.UUID, connection_generation: int, key: str | None,
           request_id: str | None) -> tuple[dict, bool]:
    _require(ctx)
    key = validate_key(key, required=True)
    req_hash = commit_request_hash(preview_id, content_hash, connection_id, connection_generation)
    lock_client(db, ctx.client.id)  # competing commits for a client run one at a time
    prior = db.execute(select(ImportBatch).where(ImportBatch.client_id == ctx.client.id,
                                                 ImportBatch.idempotency_key == key)).scalar_one_or_none()
    if prior is not None:
        if prior.request_hash != req_hash or prior.created_by_user_id != ctx.user.id:
            raise AppError(409, ErrorCode.IDEMPOTENCY_KEY_REUSED, "This Idempotency-Key was already used for a "
                           "different import commit.", details={"posts_created": 0})
        return batch_out(db, prior), True

    pv = _own_preview(db, ctx, preview_id, lock=True)
    if pv.status == "COMMITTED":
        raise AppError(409, ErrorCode.PREVIEW_COMMITTED, "This preview was already committed (with another key).",
                       details={"batch_id": str(pv.committed_batch_id), "posts_created": 0})
    if pv.status != "OPEN":
        raise _stale("preview_" + pv.status.lower(), "This preview is no longer open.")
    now = clock.db_now(db)
    if pv.expires_at <= now:
        raise _stale("preview_expired", "This preview expired.")
    if content_hash != pv.content_hash:
        raise _stale("content_mismatch", "The rows you confirmed are not the rows of this preview.")
    if not pv.can_commit:
        raise AppError(409, ErrorCode.IMPORT_INVALID, "This preview has errors; correct them and preview again.",
                       details={"posts_created": 0, "errors": pv.error_count})

    # --- re-authorize and re-check every binding, under locks ---
    m = db.execute(select(Membership).where(Membership.user_id == ctx.user.id, Membership.client_id == ctx.client.id)
                   .with_for_update(read=True)).scalar_one_or_none()
    if m is None:
        raise not_found("Client")
    if not role_allows(m.role, "import.create") or m.role != pv.actor_role:
        raise _stale("permission_changed", "Your role for this client changed since the preview.")
    client = db.execute(select(ClientAccount).where(ClientAccount.id == ctx.client.id)
                        .with_for_update(read=True)).scalar_one()
    if client.requires_approval != pv.requires_approval:
        raise _stale("policy_changed", "The client's approval policy changed since the preview.")
    if client.timezone != pv.versions.get("client_timezone"):
        raise _stale("client_timezone_changed", "The client's time zone changed since the preview.")
    if {**validate.versions(), "client_timezone": client.timezone} != pv.versions:
        raise _stale("rules_changed", "Validation rules changed since the preview.")
    conn = live_connection(db, ctx.client.id, for_update=True)
    if validate.target_problems(conn, None) or conn is None or conn.id != pv.target_connection_id \
            or conn.environment != pv.target_environment or conn.provider_account_id != pv.target_account_id \
            or conn.generation != pv.target_connection_generation:
        raise _stale("destination_changed", "The connected account changed, was disconnected or reconnected since "
                     "the preview.")
    if connection_id != conn.id or connection_generation != conn.generation:
        raise _stale("destination_not_confirmed", "The destination you confirmed is not the reviewed one.")

    held = {a.asset_id: a.sha256 for a in db.execute(select(ImportPreviewAsset).where(
        ImportPreviewAsset.preview_id == pv.id, ImportPreviewAsset.client_id == ctx.client.id)).scalars()}
    assets = {a.id: a for a in db.execute(select(UploadAsset).where(
        UploadAsset.client_id == ctx.client.id, UploadAsset.id.in_(list(held)))
        .with_for_update(read=True)).scalars()}
    changed = [str(aid) for aid, sha in held.items()
               if aid not in assets or assets[aid].sha256 != sha or assets[aid].status != "READY"]
    if changed:
        raise _stale("asset_changed", "Some media changed or was removed since the preview.", assets=changed[:50])

    sel = [r for r in pv.rows if r["selected"]]
    posts = {p.external_id: p for p in db.execute(select(ScheduledPost).where(
        ScheduledPost.client_id == ctx.client.id, ScheduledPost.target_environment == conn.environment,
        ScheduledPost.target_account_id == conn.provider_account_id,
        ScheduledPost.external_id.in_([r["external_id"] for r in sel]))
        .with_for_update().execution_options(populate_existing=True)).scalars()}
    moved: list[int] = []
    late: list[int] = []
    for r in sel:
        p = posts.get(r["external_id"])
        now_outcome = ("create" if p is None else "kept_cancelled" if p.status == "CANCELLED" else
                       "kept_edited" if p.current_revision_no != p.imported_revision_no or p.import_content_hash is None
                       else "unchanged" if p.import_content_hash == r["content_hash"] else "error")
        if now_outcome != r["outcome"]:
            moved.append(r["row"])
        elif r["outcome"] == "create":
            utc = datetime.fromisoformat(r["utc"].replace("Z", "+00:00"))
            fmt = r["post_format"]
            ordered = [assets[uuid.UUID(m_["asset_id"])] for m_ in r["media"]]
            if validate.time_problems(utc, now):
                late.append(r["row"])
            elif validate.errors(validate.media_problems(fmt, ordered) + validate.target_problems(conn, fmt)):
                moved.append(r["row"])
    if moved:
        raise _stale("rows_changed", "Posts with these external ids changed since the preview.", rows=moved[:50])
    if late:
        raise _stale("time_passed", "Some scheduled times are no longer far enough in the future.", rows=late[:50])

    # --- write everything in this one transaction ---
    status = "AWAITING_APPROVAL" if pv.requires_approval else "PENDING"
    n = Counter(r["outcome"] for r in sel)
    batch = db.execute(insert(ImportBatch).values(
        client_id=ctx.client.id, preview_id=pv.id, created_by_user_id=ctx.user.id, idempotency_key=key,
        request_hash=req_hash, content_hash=pv.content_hash, file_name=pv.file_name, file_sha256=pv.file_sha256,
        target_connection_id=conn.id, target_environment=conn.environment, target_account_id=conn.provider_account_id,
        target_connection_generation=conn.generation, requires_approval=pv.requires_approval, row_count=len(sel),
        created_count=n["create"], unchanged_count=n["unchanged"],
        kept_count=n["kept_cancelled"] + n["kept_edited"],
    ).returning(ImportBatch)).scalar_one()
    for r in sel:
        if r["outcome"] == "create":
            post_id, rev_no = insert_imported_post(db, ctx, batch, conn, r, status=status, request_id=request_id)
            outcome = "CREATED"
        else:
            p = posts[r["external_id"]]
            post_id, rev_no = p.id, p.current_revision_no
            outcome = r["outcome"].upper()
        db.execute(insert(ImportRecord).values(client_id=ctx.client.id, batch_id=batch.id, row_no=r["row"],
                                               external_id=r["external_id"], outcome=outcome, post_id=post_id,
                                               revision_no=rev_no))
    db.execute(update(ImportPreview).where(ImportPreview.id == pv.id).values(
        status="COMMITTED", committed_batch_id=batch.id, closed_at=func.now()))
    db.execute(insert(PublishAuditLog).values(
        client_id=ctx.client.id, actor_type="USER", actor_user_id=ctx.user.id, event_type="import.committed",
        request_id=request_id, details={"batch_id": str(batch.id), "rows": len(sel), "created": n["create"],
                                        "unchanged": n["unchanged"], "kept": n["kept_cancelled"] + n["kept_edited"],
                                        "target_environment": conn.environment,
                                        "connection_generation": conn.generation}))
    return batch_out(db, batch), False


def insert_imported_post(db: Session, ctx: ClientContext, batch: ImportBatch, conn: InstagramConnection, r: dict, *,
                         status: str, request_id: str | None) -> tuple[uuid.UUID, int]:
    from ..media.profiles import PROFILE_VERSION

    utc = datetime.fromisoformat(r["utc"].replace("Z", "+00:00"))
    target = dict(target_connection_id=conn.id, target_environment=conn.environment,
                  target_account_id=conn.provider_account_id, target_connection_generation=conn.generation)
    post_id = db.execute(insert(ScheduledPost).values(
        client_id=ctx.client.id, status=status, format=r["post_format"], current_revision_no=1,
        scheduled_revision_no=1, scheduled_at=utc, created_by_user_id=ctx.user.id, external_id=r["external_id"],
        import_batch_id=batch.id, import_content_hash=r["content_hash"], imported_revision_no=1,
        next_action="ENQUEUE" if status == "PENDING" else None, next_action_at=utc if status == "PENDING" else None,
        **target).returning(ScheduledPost.id)).scalar_one()
    rev_id = db.execute(insert(PostRevision).values(
        client_id=ctx.client.id, post_id=post_id, revision_no=1, composed_text=r["caption"], format=r["post_format"],
        scheduled_at=utc, tz_name=r["local"]["timezone"], local_wall_time=datetime.fromisoformat(r["wall"]),
        utc_offset_minutes=r["offset_minutes"], created_by_user_id=ctx.user.id, profile_version=PROFILE_VERSION,
        **target).returning(PostRevision.id)).scalar_one()
    for m in r["media"]:
        db.execute(insert(PostMediaItem).values(client_id=ctx.client.id, revision_id=rev_id,
                                                asset_id=uuid.UUID(m["asset_id"]), position=m["position"]))
    db.execute(insert(PublishAuditLog).values(
        client_id=ctx.client.id, post_id=post_id, actor_type="USER", actor_user_id=ctx.user.id,
        event_type="post.imported", from_status=None, to_status=status, revision_no=1, request_id=request_id,
        details={"batch_id": str(batch.id), "row": r["row"], "external_id": r["external_id"]}))
    return post_id, 1


# ------------------------------------------------------------------------------------------------
# receipts
# ------------------------------------------------------------------------------------------------
def batch_out(db: Session, b: ImportBatch) -> dict:
    return {"id": str(b.id), "preview_id": str(b.preview_id), "idempotency_key": b.idempotency_key,
            "content_hash": b.content_hash, "file_name": b.file_name, "file_sha256": b.file_sha256,
            "destination": {"connection_id": str(b.target_connection_id), "environment": b.target_environment,
                            "account_id": b.target_account_id, "connection_generation": b.target_connection_generation},
            "requires_approval": b.requires_approval,
            "counts": {"rows": b.row_count, "created": b.created_count, "unchanged": b.unchanged_count,
                       "kept": b.kept_count},
            "committed_at": _iso(b.committed_at), "simulation_only": True}


def get_batch(db: Session, ctx: ClientContext, batch_id: uuid.UUID | None = None, key: str | None = None) -> dict:
    ctx.require("import.read")
    q = select(ImportBatch).where(ImportBatch.client_id == ctx.client.id)
    q = q.where(ImportBatch.id == batch_id) if batch_id else q.where(ImportBatch.idempotency_key == key)
    b = db.execute(q).scalar_one_or_none()
    if b is None:
        raise not_found("Import")
    return batch_out(db, b)


def list_records(db: Session, ctx: ClientContext, batch_id: uuid.UUID, *, limit: int, offset: int,
                 outcome: str | None) -> dict:
    ctx.require("import.read")
    b = db.execute(select(ImportBatch).where(ImportBatch.client_id == ctx.client.id, ImportBatch.id == batch_id)
                   ).scalar_one_or_none()
    if b is None:
        raise not_found("Import")
    q = select(ImportRecord, ScheduledPost).join(
        ScheduledPost, (ScheduledPost.id == ImportRecord.post_id) & (ScheduledPost.client_id == ImportRecord.client_id)
    ).where(ImportRecord.batch_id == b.id, ImportRecord.client_id == ctx.client.id)
    if outcome:
        q = q.where(ImportRecord.outcome == outcome)
    total = db.execute(select(func.count()).select_from(q.subquery())).scalar_one()
    items = [{"row": rec.row_no, "external_id": rec.external_id, "outcome": rec.outcome, "post_id": str(rec.post_id),
              "revision_no": rec.revision_no, "status": p.status, "scheduled_at": _iso(p.scheduled_at),
              "view": timeresolve.local_view(p.scheduled_at, ctx.client.timezone) if p.scheduled_at else None}
             for rec, p in db.execute(q.order_by(ImportRecord.row_no).limit(limit).offset(offset)).all()]
    return {"batch_id": str(b.id), "items": items, "total": total, "limit": limit, "offset": offset}
