import os

import pytest
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import create_engine, func, inspect, select, text

from flipos_instagram import cli
from flipos_instagram.models import (
    Base,
    ClientAccount,
    InstagramConnection,
    Membership,
    ScheduledPost,
    User,
)
from flipos_instagram.settings import get_settings
from tests.support import pgtest


@pytest.fixture
def seed_env(monkeypatch):
    s = get_settings()
    monkeypatch.setattr(s, "environment", "development")
    return s


def _counts(db):
    return {m.__name__: db.scalar(select(func.count()).select_from(m))
            for m in (User, ClientAccount, Membership, InstagramConnection)}


def test_seed_is_idempotent_and_preserves_drafts_and_password(seed_env, db, session_for):
    # T1-03
    assert cli.seed_dev() == 0
    first = _counts(db)
    assert first == {"User": 1, "ClientAccount": 2, "Membership": 2, "InstagramConnection": 2}
    user = db.scalar(select(User))
    hash_before = user.password_hash
    roles = {m.role for m in db.scalars(select(Membership))}
    assert roles == {"admin", "editor"}  # separate memberships per client

    pw = os.environ["LOCAL_USER_PASSWORD"]
    s = session_for(user.email, pw)
    acme = db.scalar(select(ClientAccount).where(ClientAccount.slug == "acme-coffee-demo"))
    draft = s.create_draft(acme.id, "survives reseed").json()

    assert cli.seed_dev() == 0 and cli.seed_dev() == 0
    db.expire_all()
    assert _counts(db) == first
    assert db.scalar(select(User.password_hash)) == hash_before
    assert db.get(ScheduledPost, draft["id"]).status == "DRAFT"
    assert s.client.get(f"/api/clients/{acme.id}/drafts/{draft['id']}").json()["caption"] == "survives reseed"


def test_seed_refuses_outside_development_and_without_password(monkeypatch, capsys, db):
    s = get_settings()
    monkeypatch.setattr(s, "environment", "production")
    assert cli.seed_dev() == 2 and db.scalar(select(func.count()).select_from(User)) == 0
    monkeypatch.setattr(s, "environment", "development")
    monkeypatch.setattr(s, "local_user_password", None)
    assert cli.seed_dev() == 1
    assert "LOCAL_USER_PASSWORD" in capsys.readouterr().err


def test_seed_never_logs_the_password(seed_env, capsys):
    cli.seed_dev()
    out = capsys.readouterr()
    assert os.environ["LOCAL_USER_PASSWORD"] not in out.out + out.err


def test_blank_database_upgrade_matches_models_and_second_upgrade_preserves_rows():
    # T1-11
    name = pgtest.create_database()
    url = pgtest.url_for(name)
    try:
        pgtest.upgrade(url)
        eng = create_engine(url)
        with eng.connect() as c:
            diff = compare_metadata(MigrationContext.configure(c, opts={"compare_type": True}), Base.metadata)
            assert diff == [], f"models and migrations disagree: {diff}"
            assert set(inspect(c).get_table_names()) >= {t.name for t in Base.metadata.sorted_tables}
            c.execute(text("INSERT INTO client_accounts(slug,name,timezone) VALUES ('s','n','UTC')"))
            c.execute(text("INSERT INTO users(email,display_name,password_hash) VALUES ('u@example.test','u','h')"))
            c.commit()
        pgtest.upgrade(url)  # second upgrade: no-op, nothing lost
        with eng.connect() as c:
            assert c.scalar(text("SELECT count(*) FROM client_accounts")) == 1
            assert c.scalar(text("SELECT count(*) FROM users")) == 1
            assert c.scalar(text("SELECT version_num FROM alembic_version")) == HEAD
        eng.dispose()
    finally:
        pgtest.drop_database(name)


HEAD = "0008"
EXPECTED_CHECKS = {
    "ck_instagram_connections_status_valid", "ck_instagram_connections_environment_valid",
    "ck_instagram_connections_seed_rows_are_synthetic", "ck_instagram_connections_identity_namespace",
    "ck_instagram_connections_account_type_valid", "ck_instagram_connections_counters_valid",
    "ck_connection_credentials_ciphertext_is_envelope", "ck_oauth_attempts_closed_attempt_has_no_secrets",
}

# Seeded the way Prompt 1 left a real dev DB: user, 2 clients, memberships, SYNTHETIC identity rows,
# drafts with several revisions (one revision targets the synthetic identity), audit rows, a session.
_SEED_0001 = """
INSERT INTO users(id,email,display_name,password_hash) VALUES
  ('00000000-0000-0000-0000-0000000000a1','u@example.test','U','h');
INSERT INTO client_accounts(id,slug,name,timezone,requires_approval) VALUES
  ('00000000-0000-0000-0000-0000000000c1','acme','Acme','America/New_York',false),
  ('00000000-0000-0000-0000-0000000000c2','birch','Birch','Europe/London',true);
INSERT INTO memberships(user_id,client_id,role) VALUES
  ('00000000-0000-0000-0000-0000000000a1','00000000-0000-0000-0000-0000000000c1','admin'),
  ('00000000-0000-0000-0000-0000000000a1','00000000-0000-0000-0000-0000000000c2','editor');
INSERT INTO instagram_connections(id,client_id,provider_account_id,display_username,status) VALUES
  ('00000000-0000-0000-0000-0000000000e1','00000000-0000-0000-0000-0000000000c1','synthetic-acme','acme_synthetic','SYNTHETIC'),
  ('00000000-0000-0000-0000-0000000000e2','00000000-0000-0000-0000-0000000000c2','synthetic-birch','birch_synthetic','SYNTHETIC');
INSERT INTO auth_sessions(user_id,token_hash,expires_at) VALUES
  ('00000000-0000-0000-0000-0000000000a1', repeat('f',64), now() + interval '1 hour');
INSERT INTO scheduled_posts(id,client_id,status,current_revision_no,version,target_connection_id) VALUES
  ('00000000-0000-0000-0000-0000000000d1','00000000-0000-0000-0000-0000000000c1','DRAFT',2,2,NULL),
  ('00000000-0000-0000-0000-0000000000d2','00000000-0000-0000-0000-0000000000c2','DRAFT',1,1,'00000000-0000-0000-0000-0000000000e2');
INSERT INTO post_revisions(client_id,post_id,revision_no,composed_text,target_connection_id) VALUES
  ('00000000-0000-0000-0000-0000000000c1','00000000-0000-0000-0000-0000000000d1',1,'first caption',NULL),
  ('00000000-0000-0000-0000-0000000000c1','00000000-0000-0000-0000-0000000000d1',2,'second caption ✓',NULL),
  ('00000000-0000-0000-0000-0000000000c2','00000000-0000-0000-0000-0000000000d2',1,'birch caption','00000000-0000-0000-0000-0000000000e2');
INSERT INTO publish_audit_logs(client_id,post_id,actor_type,event_type) VALUES
  ('00000000-0000-0000-0000-0000000000c1','00000000-0000-0000-0000-0000000000d1','SYSTEM','post.created');
"""

_SNAPSHOT = {
    "drafts": "SELECT p.id, p.client_id, p.status, p.current_revision_no, p.version, p.target_connection_id, "
              "p.scheduled_at FROM scheduled_posts p ORDER BY p.id",
    "revisions": "SELECT post_id, client_id, revision_no, composed_text, target_connection_id FROM post_revisions "
                 "ORDER BY post_id, revision_no",
    "memberships": "SELECT user_id, client_id, role FROM memberships ORDER BY client_id",
    "identities": "SELECT id, client_id, provider_account_id, display_username, status FROM instagram_connections "
                  "ORDER BY id",
    "sessions": "SELECT user_id, token_hash FROM auth_sessions",
    "audit": "SELECT id, event_type FROM publish_audit_logs ORDER BY id",
}


def _snapshot(c) -> dict:
    return {k: [tuple(r) for r in c.execute(text(q))] for k, q in _SNAPSHOT.items()}


def test_seeded_0001_database_upgrades_to_0002_without_losing_data():
    # T2-09 (and T1-11 for the 0001 -> 0002 step)
    name = pgtest.create_database()
    url = pgtest.url_for(name)
    eng = create_engine(url)
    try:
        pgtest.upgrade(url, "0001")
        with eng.begin() as c:
            c.execute(text(_SEED_0001))
        with eng.connect() as c:
            before = _snapshot(c)
        assert len(before["drafts"]) == 2 and len(before["revisions"]) == 3

        pgtest.upgrade(url, "0002")  # 0001 -> 0002
        with eng.connect() as c:
            after = _snapshot(c)
            assert c.scalar(text("SELECT version_num FROM alembic_version")) == "0002"
            seed_rows = c.execute(text("SELECT environment, provider, generation, granted_scopes::text "
                                       "FROM instagram_connections")).all()
            checks = {r[0] for r in c.execute(text("SELECT conname FROM pg_constraint WHERE contype='c'"))}
        assert after == before, "upgrade changed existing rows"
        assert set(seed_rows) == {("local-seed", "local-placeholder", 1, "[]")}
        assert checks >= EXPECTED_CHECKS

        pgtest.upgrade(url)  # on to head, then repeat: no-op
        pgtest.upgrade(url)
        with eng.connect() as c:
            assert _snapshot(c) == before

        # Rollback path keeps drafts/memberships, then forward again.
        pgtest.downgrade(url, "0001")
        with eng.connect() as c:
            assert _snapshot(c) == before
            assert "oauth_attempts" not in inspect(c).get_table_names()
        pgtest.upgrade(url)
        with eng.connect() as c:
            assert _snapshot(c) == before
    finally:
        eng.dispose()
        pgtest.drop_database(name)


def test_downgrade_then_upgrade_round_trip_on_scratch_database():
    name = pgtest.create_database()
    url = pgtest.url_for(name)
    try:
        pgtest.upgrade(url)
        pgtest.downgrade(url, "base")
        eng = create_engine(url)
        with eng.connect() as c:
            assert inspect(c).get_table_names() == ["alembic_version"]
        pgtest.upgrade(url)
        with eng.connect() as c:
            assert "scheduled_posts" in inspect(c).get_table_names()
        eng.dispose()
    finally:
        pgtest.drop_database(name)


# Prompt 2 state on top of the 0001 seed: five drafts (as in the developer DB), a simulated connection
# with an encrypted credential row and a finished OAuth attempt, plus a pre-0003 asset attached to a
# revision. 0002 -> 0003 must not change any of it.
_SEED_0002 = """
INSERT INTO instagram_connections(id,client_id,provider_account_id,display_username,status,environment,provider,
                                  generation,connected_at) VALUES
  ('00000000-0000-0000-0000-0000000000e3','00000000-0000-0000-0000-0000000000c1','sim:17841400000000001',
   'acme_sim','ACTIVE','simulated','meta-sim',2,now());
INSERT INTO connection_credentials(client_id,connection_id,connection_generation,token_kind,key_id,ciphertext) VALUES
  ('00000000-0000-0000-0000-0000000000c1','00000000-0000-0000-0000-0000000000e3',2,'page','t1','v1.synthetic');
INSERT INTO oauth_attempts(client_id,user_id,session_id,provider,environment,state_digest,return_path,status,expires_at)
  SELECT '00000000-0000-0000-0000-0000000000c1','00000000-0000-0000-0000-0000000000a1',id,'meta-sim','simulated',
         repeat('a',64),'/settings/instagram','COMPLETED',now() FROM auth_sessions;
INSERT INTO scheduled_posts(id,client_id,status,current_revision_no,version) VALUES
  ('00000000-0000-0000-0000-0000000000d3','00000000-0000-0000-0000-0000000000c1','DRAFT',1,1),
  ('00000000-0000-0000-0000-0000000000d4','00000000-0000-0000-0000-0000000000c1','DRAFT',1,1),
  ('00000000-0000-0000-0000-0000000000d5','00000000-0000-0000-0000-0000000000c2','DRAFT',1,1);
INSERT INTO post_revisions(id,client_id,post_id,revision_no,composed_text) VALUES
  ('00000000-0000-0000-0000-0000000000f3','00000000-0000-0000-0000-0000000000c1',
   '00000000-0000-0000-0000-0000000000d3',1,'caption three'),
  ('00000000-0000-0000-0000-0000000000f4','00000000-0000-0000-0000-0000000000c1',
   '00000000-0000-0000-0000-0000000000d4',1,''),
  ('00000000-0000-0000-0000-0000000000f5','00000000-0000-0000-0000-0000000000c2',
   '00000000-0000-0000-0000-0000000000d5',1,'birch two');
INSERT INTO upload_assets(id,client_id,kind,content_type,byte_size,sha256,storage_key) VALUES
  ('00000000-0000-0000-0000-0000000000b1','00000000-0000-0000-0000-0000000000c1','IMAGE','image/jpeg',10,
   repeat('0',64),'legacy/a.jpg');
INSERT INTO post_media_items(client_id,revision_id,asset_id,position) VALUES
  ('00000000-0000-0000-0000-0000000000c1','00000000-0000-0000-0000-0000000000f3',
   '00000000-0000-0000-0000-0000000000b1',1);
"""

_SNAPSHOT_0002 = {
    **_SNAPSHOT,
    "connections": "SELECT id, client_id, provider_account_id, status, environment, provider, generation "
                   "FROM instagram_connections ORDER BY id",
    "credentials": "SELECT connection_id, connection_generation, token_kind, key_id, ciphertext "
                   "FROM connection_credentials",
    "attempts": "SELECT client_id, status, environment, state_digest FROM oauth_attempts",
    "assets": "SELECT id, client_id, kind, content_type, byte_size, sha256, storage_key FROM upload_assets",
    "items": "SELECT revision_id, asset_id, position FROM post_media_items",
}


def _snapshot_0002(c) -> dict:
    return {k: [tuple(r) for r in c.execute(text(q))] for k, q in _SNAPSHOT_0002.items()}


def test_seeded_0002_database_upgrades_to_0003_without_losing_data():
    # T3-10: seeded 0002 -> head, repeat, rollback and forward again; the five drafts and the simulated
    # connection records are unchanged. Clean install is the blank-database test above.
    name = pgtest.create_database()
    url = pgtest.url_for(name)
    eng = create_engine(url)
    try:
        pgtest.upgrade(url, "0001")
        with eng.begin() as c:
            c.execute(text(_SEED_0001))
        pgtest.upgrade(url, "0002")
        with eng.begin() as c:
            c.execute(text(_SEED_0002))
        with eng.connect() as c:
            before = _snapshot_0002(c)
        assert len(before["drafts"]) == 5 and len(before["credentials"]) == 1 and len(before["items"]) == 1

        pgtest.upgrade(url, "0003")  # 0002 -> 0003
        with eng.connect() as c:
            assert c.scalar(text("SELECT version_num FROM alembic_version")) == "0003"
            assert _snapshot_0002(c) == before, "upgrade changed existing rows"
            legacy = c.execute(text("SELECT status, notes::text, upload_id, width FROM upload_assets")).one()
            assert tuple(legacy) == ("READY", "[]", None, None)
            tables = set(inspect(c).get_table_names())
            checks = {r[0] for r in c.execute(text("SELECT conname FROM pg_constraint WHERE contype='c'"))}
        assert {"media_uploads", "media_jobs"} <= tables
        assert checks >= EXPECTED_CHECKS | {
            "ck_media_uploads_closed_releases_quota", "ck_media_uploads_ready_has_asset",
            "ck_media_jobs_running_has_lease", "ck_upload_assets_purge_consistent"}

        pgtest.upgrade(url)  # repeat: no-op
        with eng.connect() as c:
            assert _snapshot_0002(c) == before

        pgtest.downgrade(url, "0002")
        with eng.connect() as c:
            assert _snapshot_0002(c) == before
            assert "media_uploads" not in inspect(c).get_table_names()
        pgtest.upgrade(url)
        with eng.connect() as c:
            assert _snapshot_0002(c) == before
    finally:
        eng.dispose()
        pgtest.drop_database(name)


# Prompt 3 state on top of the 0002 seed: a verified asset (digest, dimensions, profile) attached to a
# second revision of draft d4, and a finished media upload. 0003 -> 0004 must not change any of it.
_SEED_0003 = """
INSERT INTO upload_assets(id,client_id,kind,content_type,byte_size,sha256,storage_key,status,width,height,
                          rotation,profile_version,validator_version,display_filename,source_sha256) VALUES
  ('00000000-0000-0000-0000-0000000000b2','00000000-0000-0000-0000-0000000000c1','IMAGE','image/jpeg',2048,
   repeat('b',64),'assets/c1/b2.jpg','READY',1080,1350,0,'local-demo-v1','verify-v1','photo.jpg',repeat('b',64));
INSERT INTO post_revisions(id,client_id,post_id,revision_no,composed_text,format) VALUES
  ('00000000-0000-0000-0000-0000000000f6','00000000-0000-0000-0000-0000000000c1',
   '00000000-0000-0000-0000-0000000000d4',2,'with media','FEED_IMAGE');
UPDATE scheduled_posts SET current_revision_no = 2, version = 2, format = 'FEED_IMAGE'
 WHERE id = '00000000-0000-0000-0000-0000000000d4';
INSERT INTO post_media_items(client_id,revision_id,asset_id,position) VALUES
  ('00000000-0000-0000-0000-0000000000c1','00000000-0000-0000-0000-0000000000f6',
   '00000000-0000-0000-0000-0000000000b2',1);
"""

_SNAPSHOT_0003 = {
    **_SNAPSHOT_0002,
    "assets": "SELECT id, client_id, kind, content_type, byte_size, sha256, storage_key, status, width, height, "
              "profile_version, source_sha256 FROM upload_assets ORDER BY id",
    "revisions_full": "SELECT id, post_id, revision_no, composed_text, format, target_connection_id, scheduled_at, "
                      "tz_name, local_wall_time, utc_offset_minutes FROM post_revisions ORDER BY post_id, revision_no",
    "posts_full": "SELECT id, status, format, current_revision_no, approved_revision_no, generation, version, "
                  "scheduled_at, next_action FROM scheduled_posts ORDER BY id",
    "items": "SELECT revision_id, asset_id, position FROM post_media_items ORDER BY revision_id, position",
}


def _snapshot_0003(c) -> dict:
    return {k: [tuple(r) for r in c.execute(text(q))] for k, q in _SNAPSHOT_0003.items()}


def test_seeded_0003_database_upgrades_to_0004_without_losing_data():
    # T4-17: seeded 0003 -> head, repeat, rollback and forward. Drafts, revisions, asset digests,
    # memberships and connection state are compared field by field. Clean install: blank-database test.
    name = pgtest.create_database()
    url = pgtest.url_for(name)
    eng = create_engine(url)
    try:
        pgtest.upgrade(url, "0001")
        with eng.begin() as c:
            c.execute(text(_SEED_0001))
        pgtest.upgrade(url, "0002")
        with eng.begin() as c:
            c.execute(text(_SEED_0002))
        pgtest.upgrade(url, "0003")
        with eng.begin() as c:
            c.execute(text(_SEED_0003))
        with eng.connect() as c:
            before = _snapshot_0003(c)
        assert len(before["drafts"]) == 5 and len(before["revisions_full"]) == 7 and len(before["items"]) == 2

        pgtest.upgrade(url, "0004")  # 0003 -> 0004
        with eng.connect() as c:
            assert c.scalar(text("SELECT version_num FROM alembic_version")) == "0004"
            assert _snapshot_0003(c) == before, "upgrade changed existing rows"
            new_cols = c.execute(text(
                "SELECT count(*) FROM scheduled_posts WHERE scheduled_revision_no IS NOT NULL "
                "OR target_environment IS NOT NULL OR external_id IS NOT NULL OR import_batch_id IS NOT NULL")).scalar()
            assert new_cols == 0  # nothing was backfilled or invented for existing drafts
            tables = set(inspect(c).get_table_names())
            checks = {r[0] for r in c.execute(text("SELECT conname FROM pg_constraint WHERE contype='c'"))}
            triggers = {r[0] for r in c.execute(text("SELECT tgname FROM pg_trigger WHERE NOT tgisinternal"))}
        assert {"import_previews", "import_preview_assets", "import_batches", "import_records"} <= tables
        assert {"ck_scheduled_posts_target_identity_complete", "ck_post_revisions_target_identity_complete",
                "ck_import_batches_counts_add_up"} <= checks
        assert {"trg_import_batches_immutable", "trg_import_records_immutable",
                "trg_post_revisions_immutable"} <= triggers

        pgtest.upgrade(url, "0004")  # repeat: no-op
        with eng.connect() as c:
            assert _snapshot_0003(c) == before
        pgtest.downgrade(url, "0003")
        with eng.connect() as c:
            assert _snapshot_0003(c) == before
            assert "import_batches" not in inspect(c).get_table_names()
        pgtest.upgrade(url)
        with eng.connect() as c:
            assert _snapshot_0003(c) == before
    finally:
        eng.dispose()
        pgtest.drop_database(name)


# ------------------------------------------------------------------------------- T5-18: 0004 -> 0005
def _fingerprint(c, tables: dict[str, list[str]]) -> dict:
    """Row count + md5 over EVERY column a table had at 0004, per table: any changed, lost or added row in
    any Prompt 1-4 table changes it."""
    out = {}
    for t, cols in tables.items():
        row = ", ".join(f'"{x}"' for x in cols)
        out[t] = tuple(c.execute(text(
            f"SELECT count(*), coalesce(md5(string_agg(r, '|' ORDER BY r)), '') "
            f"FROM (SELECT ROW({row})::text AS r FROM {t}) s")).one())
    return out


def _tables_at(c) -> dict[str, list[str]]:
    rows = c.execute(text("SELECT table_name, column_name FROM information_schema.columns "
                          "WHERE table_schema = 'public' AND table_name <> 'alembic_version' "
                          "ORDER BY table_name, ordinal_position")).all()
    out: dict[str, list[str]] = {}
    for t, col in rows:
        out.setdefault(t, []).append(col)
    return out


def test_t5_18_real_prompt4_data_upgrades_0004_to_0005_unchanged(world, session_for, sim, monkeypatch):
    """Prompt 1-4 data made by the REAL flows (simulated connections, verified uploads, a 31-row monthly
    import with its receipt, approval, cancel, plain drafts), copied to an isolated database, taken back to
    0004, fingerprinted, then upgraded to 0005, repeated, rolled back and upgraded again.

    T6-24 (same data, continued): a Phase 5 handoff record (prepared + handed off, with its SUCCEEDED
    actions and executions) is added at 0005, fingerprinted, upgraded to 0006 (head) unchanged, the
    head schema matches the models, nothing is authorized or publish-related, and 0006 can be rolled back
    only while no publish state exists."""
    from flipos_instagram.db import get_engine
    from tests.support import schedflow as sf

    sf.freeze(monkeypatch)
    s, cid, dest = sf.connect(world, session_for, sim)
    ids = sf.images(s, cid, sf.MONTH_FILES)
    pv = sf.preview(s, cid, sf.to_csv(sf.month_rows()), ids.values()).json()
    assert sf.commit(s, cid, pv, key="t5-18-jan").status_code == 201
    one = sf.image_draft(s, cid, next(iter(ids.values())), caption="manual ✓")
    assert sf.schedule(s, cid, one, dest, sf.when("2027-02-01", "10:00")).status_code == 200
    assert s.create_draft(cid, "plain draft").status_code == 201
    # an approval-required client: submitted, approved; another awaiting approval; one cancelled
    sb, cb, db_ = sf.connect(world, session_for, sim, who="carol", client="b", username="acme_newhandle_sim",
                             person="morgan")
    pic = next(iter(sf.images(sb, cb, ["b1.jpg"]).values()))
    d1, d2, d3 = (sf.image_draft(sb, cb, pic, caption=x) for x in ("approve me", "waiting", "cancel me"))
    r = sf.schedule(sb, cb, d1, db_, sf.when("2027-01-10", "09:00"), op="submit")
    assert r.status_code == 200, r.text
    ok = sb.client.post(f"/api/clients/{cb}/drafts/{d1['id']}/approve", headers=sb.h("t5-18-approve"),
                        json={"expected_version": r.json()["version"], "revision_no": r.json()["revision"]})
    assert ok.status_code == 200 and ok.json()["status"] == "PENDING"
    assert sf.schedule(sb, cb, d2, db_, sf.when("2027-01-11", "09:00"), op="submit").status_code == 200
    c3 = sb.client.post(f"/api/clients/{cb}/drafts/{d3['id']}/transitions", headers=sb.h("t5-18-cancel"),
                        json={"action": "cancel", "expected_version": d3["version"]})
    assert c3.status_code == 200

    source = get_engine().url.database
    get_engine().dispose()                               # TEMPLATE needs no open connections to the source
    name = pgtest.create_database()
    pgtest.drop_database(name)
    admin = create_engine(pgtest.admin_url(), isolation_level="AUTOCOMMIT")
    with admin.connect() as c:
        c.execute(text(f'CREATE DATABASE "{name}" TEMPLATE "{source}"'))
    admin.dispose()
    url = pgtest.url_for(name)
    eng = create_engine(url)
    try:
        pgtest.downgrade(url, "0004")
        with eng.connect() as c:
            assert c.scalar(text("SELECT version_num FROM alembic_version")) == "0004"
            tables = _tables_at(c)
            before = _fingerprint(c, tables)
            counts = dict(c.execute(text("SELECT status, count(*) FROM scheduled_posts GROUP BY status")).all())
        assert not any(t.startswith("dispatch_") for t in tables)
        assert counts == {"PENDING": 33, "DRAFT": 1, "AWAITING_APPROVAL": 1, "CANCELLED": 1}
        assert before["import_records"][0] == 31 and before["idempotency_receipts"][0] >= 3
        assert before["upload_assets"][0] == len(sf.MONTH_FILES) + 1 and before["instagram_connections"][0] >= 4

        pgtest.upgrade(url, "0005")                           # 0004 -> 0005
        with eng.connect() as c:
            assert c.scalar(text("SELECT version_num FROM alembic_version")) == "0005"
            assert _fingerprint(c, tables) == before, "upgrade changed existing rows"
            assert c.scalar(text("SELECT count(*) FROM scheduled_posts WHERE dispatch_reason IS NOT NULL OR "
                                 "prepared_at IS NOT NULL OR handed_off_at IS NOT NULL OR missed_at IS NOT NULL")) == 0
            for t in ("dispatch_actions", "dispatch_outbox", "dispatch_executions", "dispatch_deliveries",
                      "dispatch_pauses", "dispatch_control_events", "dispatch_heartbeats"):
                assert c.scalar(text(f"SELECT count(*) FROM {t}")) == 0, t
            triggers = {r[0] for r in c.execute(text("SELECT tgname FROM pg_trigger WHERE NOT tgisinternal"))}
        # (models now describe 0006: the model/migration comparison runs at head, below and in T1-11)
        assert {"trg_dispatch_executions_immutable", "trg_dispatch_deliveries_immutable",
                "trg_dispatch_control_events_immutable"} <= triggers
        pgtest.upgrade(url, "0005")                           # repeat: no-op
        with eng.connect() as c:
            assert _fingerprint(c, tables) == before
        # a handed-off post cannot be silently downgraded into a schema that has no such status
        with eng.begin() as c:
            c.execute(text("UPDATE scheduled_posts SET status = 'AWAITING_PUBLISHER' WHERE id = "
                           "(SELECT id FROM scheduled_posts WHERE status = 'PENDING' ORDER BY id LIMIT 1)"))
        with pytest.raises(Exception, match=r"AWAITING_PUBLISHER|PREPARED|refus"):
            pgtest.downgrade(url, "0004")
        with eng.begin() as c:
            c.execute(text("UPDATE scheduled_posts SET status = 'PENDING' WHERE status = 'AWAITING_PUBLISHER'"))
        pgtest.downgrade(url, "0004")
        with eng.connect() as c:
            assert _fingerprint(c, tables) == before
        pgtest.upgrade(url, "0005")
        with eng.connect() as c:
            assert _fingerprint(c, tables) == before
        _t6_24_upgrade_0005_to_0006(eng, url)
    finally:
        eng.dispose()
        pgtest.drop_database(name)


def _t6_24_upgrade_0005_to_0006(eng, url) -> None:
    with eng.begin() as c:   # a Phase 5 handoff record, exactly as the Phase 5 dispatcher writes it
        post = c.execute(text("SELECT id, client_id, current_revision_no, generation, scheduled_at, "
                              "target_connection_generation FROM scheduled_posts WHERE status = 'PENDING' "
                              "ORDER BY id LIMIT 1")).one()
        c.execute(text("UPDATE scheduled_posts SET status = 'AWAITING_PUBLISHER', prepared_at = now(), "
                       "handed_off_at = now() WHERE id = :p"), {"p": post.id})
        for step in ("PREPARE", "HANDOFF"):
            aid = c.execute(text(
                "INSERT INTO dispatch_actions (client_id, post_id, revision_no, schedule_generation, "
                "connection_generation, step, status, delivery_seq, fence, attempts, deliveries, due_at, eligible_at, "
                "completed_at) VALUES (:c, :p, :r, :g, :cg, :s, 'SUCCEEDED', 1, 1, 1, 1, :due, :due, now()) "
                "RETURNING id"), {"c": post.client_id, "p": post.id, "r": post.current_revision_no,
                                  "g": post.generation, "cg": post.target_connection_generation or 0, "s": step,
                                  "due": post.scheduled_at}).scalar_one()
            c.execute(text("INSERT INTO dispatch_executions (client_id, post_id, revision_no, schedule_generation, "
                           "step, action_id, fence, mode, details, observed_at) VALUES (:c, :p, :r, :g, :s, :a, 1, "
                           "'simulated', '{}'::jsonb, now())"),
                      {"c": post.client_id, "p": post.id, "r": post.current_revision_no, "g": post.generation,
                       "s": step, "a": aid})
    with eng.connect() as c:
        tables = _tables_at(c)
        before = _fingerprint(c, tables)
    assert not any(t.startswith("publish_") and t != "publish_audit_logs" for t in tables)
    pgtest.upgrade(url, "0006")                               # 0005 -> 0006
    with eng.connect() as c:
        assert c.scalar(text("SELECT version_num FROM alembic_version")) == "0006"
        assert _fingerprint(c, tables) == before, "0005 -> 0006 changed existing rows"
        # nothing was authorized retroactively: the historical handoff stays a record, never sent
        assert c.scalar(text("SELECT count(*) FROM scheduled_posts WHERE publish_mode IS NOT NULL OR "
                             "publish_barrier_at IS NOT NULL OR publish_next_at IS NOT NULL")) == 0
        assert c.scalar(text("SELECT count(*) FROM dispatch_actions WHERE work_key <> ''")) == 0
        for t in ("publish_containers", "publish_intents", "publish_evidence", "publish_quota_observations",
                  "publish_quota_reservations"):
            assert c.scalar(text(f"SELECT count(*) FROM {t}")) == 0, t
        triggers = {r[0] for r in c.execute(text("SELECT tgname FROM pg_trigger WHERE NOT tgisinternal"))}
    assert {"trg_scheduled_posts_publish_barrier", "trg_publish_intents_guard"} <= triggers, triggers
    pgtest.upgrade(url, "0006")                               # repeat: no-op
    with eng.connect() as c:
        assert _fingerprint(c, tables) == before
    pgtest.downgrade(url, "0005")                             # no publish state: reversible
    with eng.connect() as c:
        assert _fingerprint(c, tables) == before
    pgtest.upgrade(url, "0006")
    _upgrade_0006_to_0007(eng, url)
    with eng.begin() as c:   # any publish state makes the rollback refuse (it would drop evidence)
        c.execute(text("INSERT INTO publish_quota_observations (provider_environment, provider_account_id, outcome, "
                       "observed_at) VALUES ('simulated', 'sim:1', 'quota_unavailable', now())"))
    with pytest.raises(Exception, match=r"refus|publish"):
        pgtest.downgrade(url, "0005")
    with eng.connect() as c:
        assert _fingerprint(c, tables) == before


def _upgrade_0006_to_0007(eng, url) -> None:
    """The same seeded data through 0007 (live mode, audio): unchanged, nothing authorized, reversible until used."""
    with eng.connect() as c:
        tables = _tables_at(c)
        before = _fingerprint(c, tables)
    pgtest.upgrade(url, "0007")
    with eng.connect() as c:
        assert c.scalar(text("SELECT count(*) FROM scheduled_posts WHERE publish_mode IS NOT NULL")) == 0
        assert c.scalar(text("SELECT count(*) FROM post_revisions WHERE audio IS NOT NULL")) == 0
    _upgrade_0007_to_0008(eng, url)
    pgtest.downgrade(url, "0006")
    with eng.connect() as c:
        assert _fingerprint(c, tables) == before, "0006 -> 0007 -> 0006 changed existing rows"
    pgtest.upgrade(url, "0007")
    with eng.begin() as c:
        client, user = c.execute(text("SELECT client_id, user_id FROM memberships LIMIT 1")).one()
        c.execute(text("INSERT INTO media_uploads (client_id, created_by_user_id, purpose, declared_content_type, "
                       "declared_size, reserved_bytes, staging_key, expires_at) VALUES (:c, :u, 'AUDIO', 'audio/mpeg', 10, 10, 's/x', now())"),
                  {"c": client, "u": user})
    with pytest.raises(Exception, match="refused"):          # audio choices would be lost
        pgtest.downgrade(url, "0006")
    with eng.begin() as c:
        c.execute(text("DELETE FROM media_uploads WHERE purpose = 'AUDIO'"))
    pgtest.downgrade(url, "0006")


def _upgrade_0007_to_0008(eng, url) -> None:
    """Facebook sign-in: nobody is linked by the upgrade, and it is reversible until an account depends on it."""
    with eng.connect() as c:
        tables = _tables_at(c)
        before = _fingerprint(c, tables)
    pgtest.upgrade(url)
    with eng.connect() as c:
        assert c.scalar(text("SELECT version_num FROM alembic_version")) == HEAD
        assert c.scalar(text("SELECT count(*) FROM users WHERE facebook_user_id IS NOT NULL")) == 0
        diff = compare_metadata(MigrationContext.configure(c, opts={"compare_type": True}), Base.metadata)
    assert diff == [], f"models and migrations disagree after 0007 -> 0008: {diff}"
    with eng.begin() as c:
        c.execute(text("INSERT INTO users(email,display_name,password_hash,auth_issuer,facebook_user_id) "
                       "VALUES ('fb@example.test','F','h','facebook','1')"))
    with pytest.raises(Exception, match="refused"):
        pgtest.downgrade(url, "0007")
    with eng.begin() as c:
        c.execute(text("DELETE FROM users WHERE auth_issuer = 'facebook'"))
    pgtest.downgrade(url, "0007")
    with eng.connect() as c:
        assert _fingerprint(c, tables) == before, "0007 -> 0008 -> 0007 changed existing rows"


# Convention for later phases: add a test here that upgrades a scratch DB to the PREVIOUS head,
# inserts representative seeded rows, then upgrades to the new head and asserts the rows survive.
# 0001 -> 0002, 0002 -> 0003, 0003 -> 0004, 0004 -> 0005, 0005 -> 0006 (T6-24), 0006 -> 0007 and 0007 -> 0008 are covered above.
def test_previous_revision_upgrade_hook_is_ready():
    from alembic.config import Config
    from alembic.script import ScriptDirectory
    cfg = Config()
    cfg.set_main_option("script_location", str(get_settings().migrations_dir))
    heads = ScriptDirectory.from_config(cfg).get_heads()
    assert heads == [HEAD], "new revision added: add a seeded prior-revision upgrade test for it"


def test_dispatch_processes_expect_the_current_migration_head():
    """Found by the Prompt 6 live run: the dispatch loops idled ('schema_not_at_head') against 0006 because
    their expected head was still 0005. The constant must follow the migration head."""
    from flipos_instagram.dispatch import health

    assert health.EXPECTED_HEAD == HEAD
