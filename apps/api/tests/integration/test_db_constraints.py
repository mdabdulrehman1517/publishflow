import pytest
from sqlalchemy import insert, text, update
from sqlalchemy.exc import DBAPIError, IntegrityError

from flipos_instagram.models import (
    PostMediaItem,
    PostRevision,
    PublishAuditLog,
    ScheduledPost,
)
from tests.support import factories


def _post(db, client, **kw):
    p = ScheduledPost(client_id=client.id, **kw)
    db.add(p)
    db.flush()
    r = PostRevision(client_id=client.id, post_id=p.id, revision_no=1, composed_text="t")
    db.add(r)
    db.flush()
    return p, r


def test_foreign_asset_rejected_by_database(world, db):
    # T1-10 (a): asset belongs to tenant B, revision to tenant A. Direct insert, no API.
    _, rev = _post(db, world.clients["a"])
    foreign = factories.add_asset(db, world.clients["b"])
    db.commit()
    with pytest.raises(IntegrityError, match="fk_post_media_items_asset"):
        db.execute(insert(PostMediaItem).values(client_id=world.clients["a"].id, revision_id=rev.id,
                                                asset_id=foreign.id, position=1))
        db.flush()
    db.rollback()


def test_media_cannot_claim_another_tenants_revision(world, db):
    _, rev_a = _post(db, world.clients["a"])
    asset_b = factories.add_asset(db, world.clients["b"])
    db.commit()
    with pytest.raises(IntegrityError, match="fk_post_media_items_revision"):
        db.execute(insert(PostMediaItem).values(client_id=world.clients["b"].id, revision_id=rev_a.id,
                                                asset_id=asset_b.id, position=1))
        db.flush()
    db.rollback()


def test_duplicate_carousel_position_rejected_and_order_is_valid(world, db):
    # T1-10 (b)
    _, rev = _post(db, world.clients["a"])
    a1, a2 = factories.add_asset(db, world.clients["a"]), factories.add_asset(db, world.clients["a"])
    db.commit()
    c = world.clients["a"].id
    db.execute(insert(PostMediaItem).values(client_id=c, revision_id=rev.id, asset_id=a1.id, position=1))
    db.execute(insert(PostMediaItem).values(client_id=c, revision_id=rev.id, asset_id=a2.id, position=2))
    db.commit()
    with pytest.raises(IntegrityError, match="uq_post_media_items_revision_position"):
        db.execute(insert(PostMediaItem).values(client_id=c, revision_id=rev.id, asset_id=a2.id, position=1))
        db.flush()
    db.rollback()
    with pytest.raises(IntegrityError, match="position_positive"):
        db.execute(insert(PostMediaItem).values(client_id=c, revision_id=rev.id, asset_id=a1.id, position=0))
        db.flush()
    db.rollback()


def test_media_items_and_revisions_are_immutable(world, db):
    _, rev = _post(db, world.clients["a"])
    asset = factories.add_asset(db, world.clients["a"])
    db.execute(insert(PostMediaItem).values(client_id=world.clients["a"].id, revision_id=rev.id,
                                            asset_id=asset.id, position=1))
    db.commit()
    for stmt in (update(PostMediaItem).values(position=2),
                 update(PostRevision).values(composed_text="rewritten"),
                 PostMediaItem.__table__.delete(), PostRevision.__table__.delete()):
        with pytest.raises(DBAPIError, match="immutable"):
            db.execute(stmt)
            db.flush()
        db.rollback()


def test_audit_log_is_append_only(world, db):
    db.execute(insert(PublishAuditLog).values(client_id=world.clients["a"].id, actor_type="SYSTEM", event_type="e"))
    db.commit()
    for stmt in (update(PublishAuditLog).values(event_type="tampered"), PublishAuditLog.__table__.delete()):
        with pytest.raises(DBAPIError, match="immutable"):
            db.execute(stmt)
            db.flush()
        db.rollback()


def test_cannot_leave_draft_without_identity_and_time(world, db):
    with pytest.raises(IntegrityError, match="scheduled_needs_target_and_time"):
        db.add(ScheduledPost(client_id=world.clients["a"].id, status="PENDING"))
        db.flush()
    db.rollback()


def test_target_identity_must_belong_to_same_client(world, db):
    with pytest.raises(IntegrityError, match="fk_scheduled_posts_target_connection"):
        db.add(ScheduledPost(client_id=world.clients["a"].id, target_connection_id=world.conns["b"].id))
        db.flush()
    db.rollback()


def test_known_provider_media_id_unique_per_target(world, db):
    from datetime import UTC, datetime
    now, c, conn = datetime.now(UTC), world.clients["a"], world.conns["a"]

    def pub(mid):
        return ScheduledPost(client_id=c.id, status="PUBLISHED", target_connection_id=conn.id, scheduled_at=now,
                             provider_media_id=mid, published_at=now)

    db.add(pub("opaque-123"))
    db.flush()
    db.add(pub("opaque-123"))
    with pytest.raises(IntegrityError, match="uq_scheduled_posts_known_provider_media"):
        db.flush()
    db.rollback()
    with pytest.raises(IntegrityError, match="published_needs_evidence"):
        db.add(ScheduledPost(client_id=c.id, status="PUBLISHED", target_connection_id=conn.id, scheduled_at=now))
        db.flush()
    db.rollback()


def test_retry_wait_requires_resume_step_and_revisions_unique(world, db):
    from datetime import UTC, datetime
    now = datetime.now(UTC)
    with pytest.raises(IntegrityError, match="retry_has_resume"):
        db.add(ScheduledPost(client_id=world.clients["a"].id, status="RETRY_WAIT",
                             target_connection_id=world.conns["a"].id, scheduled_at=now))
        db.flush()
    db.rollback()
    p, _ = _post(db, world.clients["a"])
    db.commit()
    with pytest.raises(IntegrityError, match="uq_post_revisions_post_id_revision_no"):
        db.add(PostRevision(client_id=world.clients["a"].id, post_id=p.id, revision_no=1, composed_text="dup"))
        db.flush()
    db.rollback()


def test_revision_cannot_reference_another_tenants_post(world, db):
    p, _ = _post(db, world.clients["a"])
    db.commit()
    with pytest.raises(IntegrityError, match="fk_post_revisions_post"):
        db.add(PostRevision(client_id=world.clients["b"].id, post_id=p.id, revision_no=9, composed_text="x"))
        db.flush()
    db.rollback()


def test_schedule_fields_all_or_none_and_email_lowercase(world, db):
    from datetime import UTC, datetime
    p, _ = _post(db, world.clients["a"])
    with pytest.raises(IntegrityError, match="schedule_all_or_none"):
        db.add(PostRevision(client_id=world.clients["a"].id, post_id=p.id, revision_no=2, composed_text="x",
                            scheduled_at=datetime.now(UTC)))
        db.flush()
    db.rollback()
    with pytest.raises(IntegrityError, match="email_lowercase"):
        db.execute(text("INSERT INTO users(email, display_name, password_hash) VALUES ('Up@Example.test','x','y')"))
    db.rollback()


def test_due_calendar_and_outbox_indexes_exist(db):
    names = {r[0] for r in db.execute(text("SELECT indexname FROM pg_indexes WHERE schemaname='public'"))}
    assert {"ix_scheduled_posts_due", "ix_scheduled_posts_next_action", "ix_scheduled_posts_calendar",
            "uq_scheduled_posts_known_provider_media"} <= names
