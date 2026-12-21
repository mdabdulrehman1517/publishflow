"""simulated publishing: provider containers, publish intents, evidence, quota, work identity, barrier

Revision ID: 0006
Revises: 0005

Additive. Nothing is scheduled, sent or published by this migration, and no existing row changes value:
- ``dispatch_actions`` / ``dispatch_executions``: ``step`` widened to 20 characters, new ``work_key`` (NOT
  NULL, default ''). The logical unique keys gain ``work_key``; every existing row keeps ``''``, so every
  Phase 5 identity (post, revision, generation, PREPARE/HANDOFF) is exactly what it was. New provider
  steps (CREATE_CONTAINER, POLL_CONTAINER, PUBLISH, RECONCILE) must carry a non-empty work key (CHECK).
- ``scheduled_posts``: status ``PUBLISHED_ID_PENDING``; nullable publish columns (all NULL / 0 for old
  rows: no historical handoff is authorized to publish); the logical-post publish barrier
  (``publish_barrier_at``) enforced by a trigger; media id unique per provider environment + account.
- New tables: ``publish_containers``, ``publish_intents`` (ONE per logical post, ever),
  ``publish_evidence`` and ``publish_quota_observations`` (append-only), ``publish_quota_reservations``.

Rollback (``alembic downgrade 0005``): refused, changing nothing, while any post has a publish barrier, a
publish authorization, a provider work action or the new status. Otherwise it drops the new tables and
columns. Take a backup first; prefer a forward fix (0007).
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = '0006'
down_revision = '0005'
branch_labels = None
depends_on = None

OLD_STATUSES = ("'AWAITING_APPROVAL', 'AWAITING_PUBLISHER', 'BLOCKED_AUTH', 'CANCELLED', 'DRAFT', 'FAILED', "
                "'MISSED', 'NEEDS_REVIEW', 'PENDING', 'PREPARED', 'PREPARING', 'PUBLISHED', 'PUBLISHING', 'QUEUED', "
                "'READY', 'RETRY_WAIT', 'UNKNOWN_PUBLISH'")
NEW_STATUSES = ("'AWAITING_APPROVAL', 'AWAITING_PUBLISHER', 'BLOCKED_AUTH', 'CANCELLED', 'DRAFT', 'FAILED', "
                "'MISSED', 'NEEDS_REVIEW', 'PENDING', 'PREPARED', 'PREPARING', 'PUBLISHED', 'PUBLISHED_ID_PENDING', "
                "'PUBLISHING', 'QUEUED', 'READY', 'RETRY_WAIT', 'UNKNOWN_PUBLISH'")
OLD_STEPS = "step IN ('HANDOFF', 'PREPARE')"
NEW_STEPS = "step IN ('CREATE_CONTAINER', 'HANDOFF', 'POLL_CONTAINER', 'PREPARE', 'PUBLISH', 'RECONCILE')"
WORK_KEY = "(step IN ('PREPARE', 'HANDOFF')) = (work_key = '') AND work_key ~ '^[a-z0-9.]{0,64}$'"
APPEND_ONLY = ('publish_evidence', 'publish_quota_observations')
TS = dict(server_default=sa.text('now()'), nullable=False)
POST_INTENT = "('PUBLISHING', 'UNKNOWN_PUBLISH', 'PUBLISHED_ID_PENDING', 'PUBLISHED')"

BARRIER_FN = f"""
CREATE OR REPLACE FUNCTION flipos_publish_barrier() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP = 'DELETE' THEN
    IF OLD.publish_barrier_at IS NOT NULL THEN
      RAISE EXCEPTION 'publish barrier: post % has a committed publish intent and cannot be deleted', OLD.id;
    END IF;
    RETURN OLD;
  END IF;
  -- A confirmation can only be ENTERED (UPDATE) from a committed intent, with authoritative evidence.
  -- Existing rows are untouched. A raw INSERT of a historical-shape PUBLISHED row (no publish mode) stays
  -- possible for imports/legacy data; a simulated-mode or ID-pending row can never be inserted confirmed.
  IF NEW.status IN ('PUBLISHED', 'PUBLISHED_ID_PENDING')
     AND ((TG_OP = 'UPDATE' AND NEW.status IS DISTINCT FROM OLD.status)
          OR (TG_OP = 'INSERT' AND (NEW.publish_mode IS NOT NULL OR NEW.status = 'PUBLISHED_ID_PENDING')))
     AND (NEW.publish_barrier_at IS NULL OR NEW.publish_evidence_id IS NULL) THEN
    RAISE EXCEPTION 'publish evidence: post % cannot become % without a committed intent and authoritative evidence',
                    NEW.id, NEW.status;
  END IF;
  IF TG_OP = 'INSERT' THEN
    IF NEW.publish_barrier_at IS NOT NULL OR NEW.publish_evidence_id IS NOT NULL THEN
      RAISE EXCEPTION 'publish barrier: a new post cannot carry a publish barrier or evidence';
    END IF;
    RETURN NEW;
  END IF;
  IF OLD.publish_barrier_at IS NOT NULL THEN
    IF NEW.publish_barrier_at IS DISTINCT FROM OLD.publish_barrier_at
       OR NEW.generation <> OLD.generation
       OR NEW.current_revision_no <> OLD.current_revision_no
       OR NEW.scheduled_revision_no IS DISTINCT FROM OLD.scheduled_revision_no
       OR NEW.scheduled_at IS DISTINCT FROM OLD.scheduled_at
       OR NEW.target_connection_id IS DISTINCT FROM OLD.target_connection_id
       OR NEW.target_environment IS DISTINCT FROM OLD.target_environment
       OR NEW.target_account_id IS DISTINCT FROM OLD.target_account_id
       OR NEW.target_connection_generation IS DISTINCT FROM OLD.target_connection_generation
       OR NEW.status NOT IN {POST_INTENT}
       OR (OLD.status = 'PUBLISHED' AND NEW.status <> 'PUBLISHED')
       OR (OLD.provider_media_id IS NOT NULL AND NEW.provider_media_id IS DISTINCT FROM OLD.provider_media_id)
    THEN
      RAISE EXCEPTION 'publish barrier: post % has a committed publish intent (no edit, reschedule, cancel, '
                      'retry or recovery can reopen it)', OLD.id;
    END IF;
  ELSIF NEW.publish_barrier_at IS NOT NULL THEN
    IF NOT EXISTS (SELECT 1 FROM publish_intents i WHERE i.post_id = NEW.id AND i.client_id = NEW.client_id) THEN
      RAISE EXCEPTION 'publish barrier: post % has no committed intent', NEW.id;
    END IF;
  END IF;
  IF NEW.publish_evidence_id IS NOT NULL AND NEW.publish_evidence_id IS DISTINCT FROM OLD.publish_evidence_id THEN
    IF NOT EXISTS (SELECT 1 FROM publish_evidence e WHERE e.id = NEW.publish_evidence_id AND e.post_id = NEW.id
                   AND e.authoritative) THEN
      RAISE EXCEPTION 'publish evidence: % is not authoritative evidence for post %', NEW.publish_evidence_id, NEW.id;
    END IF;
  END IF;
  RETURN NEW;
END $$;
"""

# Send authority lives in this row: SENDING can only be reached from COMMITTED, once; nothing moves back.
INTENT_FN = """
CREATE OR REPLACE FUNCTION flipos_publish_intent_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP = 'DELETE' THEN
    RAISE EXCEPTION 'publish_intents rows are permanent';
  END IF;
  IF (NEW.id, NEW.client_id, NEW.post_id, NEW.revision_no, NEW.schedule_generation, NEW.provider_environment,
      NEW.provider_account_id, NEW.connection_id, NEW.connection_generation, NEW.container_id,
      NEW.provider_container_id, NEW.action_id, NEW.fence, NEW.permit, NEW.sender, NEW.committed_at)
     IS DISTINCT FROM
     (OLD.id, OLD.client_id, OLD.post_id, OLD.revision_no, OLD.schedule_generation, OLD.provider_environment,
      OLD.provider_account_id, OLD.connection_id, OLD.connection_generation, OLD.container_id,
      OLD.provider_container_id, OLD.action_id, OLD.fence, OLD.permit, OLD.sender, OLD.committed_at) THEN
    RAISE EXCEPTION 'publish_intents identity columns are immutable';
  END IF;
  IF OLD.send_started_at IS NOT NULL AND NEW.send_started_at IS DISTINCT FROM OLD.send_started_at THEN
    RAISE EXCEPTION 'publish_intents.send_started_at is written once';
  END IF;
  IF NEW.status <> OLD.status AND NOT (
       (OLD.status = 'COMMITTED' AND NEW.status IN ('SENDING', 'WITHHELD', 'ABANDONED'))
    OR (OLD.status = 'SENDING' AND NEW.status IN ('CONFIRMED', 'CONFIRMED_ID_PENDING', 'UNCERTAIN'))
    OR (OLD.status = 'UNCERTAIN' AND NEW.status IN ('CONFIRMED', 'CONFIRMED_ID_PENDING'))
    OR (OLD.status = 'CONFIRMED_ID_PENDING' AND NEW.status = 'CONFIRMED')) THEN
    RAISE EXCEPTION 'publish_intents: % -> % is not allowed', OLD.status, NEW.status;
  END IF;
  RETURN NEW;
END $$;
"""


def _post_status_check(statuses: str) -> None:
    op.drop_constraint(op.f('ck_scheduled_posts_status_valid'), 'scheduled_posts', type_='check')
    op.create_check_constraint(op.f('ck_scheduled_posts_status_valid'), 'scheduled_posts', f"status IN ({statuses})")


def _work_identity(table: str, up: bool) -> None:
    uq = 'uq_dispatch_actions_logical' if table == 'dispatch_actions' else 'uq_dispatch_executions_once'
    op.drop_constraint(uq, table, type_='unique')
    op.drop_constraint(op.f(f'ck_{table}_step_valid'), table, type_='check')
    if up:
        op.alter_column(table, 'step', type_=sa.String(length=20), existing_type=sa.String(length=12),
                        existing_nullable=False)
        op.add_column(table, sa.Column('work_key', sa.String(length=64), server_default='', nullable=False))
        op.create_unique_constraint(uq, table, ['post_id', 'revision_no', 'schedule_generation', 'step', 'work_key'])
        op.create_check_constraint(op.f(f'ck_{table}_step_valid'), table, NEW_STEPS)
        op.create_check_constraint(op.f(f'ck_{table}_work_key_valid'), table, WORK_KEY)
    else:
        op.drop_constraint(op.f(f'ck_{table}_work_key_valid'), table, type_='check')
        op.drop_column(table, 'work_key')
        op.alter_column(table, 'step', type_=sa.String(length=12), existing_type=sa.String(length=20),
                        existing_nullable=False)
        op.create_unique_constraint(uq, table, ['post_id', 'revision_no', 'schedule_generation', 'step'])
        op.create_check_constraint(op.f(f'ck_{table}_step_valid'), table, OLD_STEPS)


def upgrade() -> None:
    # dispatch_executions is append-only (row trigger). ALTER TABLE ... ADD COLUMN with a constant default
    # does not fire row triggers and rewrites no row values.
    _work_identity('dispatch_actions', up=True)
    _work_identity('dispatch_executions', up=True)

    _post_status_check(NEW_STATUSES)
    for name, typ in (('publish_mode', sa.String(length=12)), ('publish_generation', sa.Integer()),
                      ('publish_stage', sa.String(length=32)), ('publish_reason', sa.String(length=48)),
                      ('publish_next_at', sa.DateTime(timezone=True)), ('publish_barrier_at', sa.DateTime(timezone=True)),
                      ('publish_confirmed_at', sa.DateTime(timezone=True)),
                      ('provider_published_at', sa.DateTime(timezone=True)), ('publish_evidence_id', sa.BigInteger())):
        op.add_column('scheduled_posts', sa.Column(name, typ, nullable=True))
    op.add_column('scheduled_posts', sa.Column('reconcile_reads', sa.SmallInteger(), server_default='0', nullable=False))
    op.add_column('scheduled_posts', sa.Column('reconcile_budget', sa.SmallInteger(), server_default='0', nullable=False))
    op.create_check_constraint(
        op.f('ck_scheduled_posts_uncertain_needs_barrier'), 'scheduled_posts',
        "status NOT IN ('PUBLISHING', 'UNKNOWN_PUBLISH', 'PUBLISHED_ID_PENDING') OR publish_barrier_at IS NOT NULL")
    op.create_check_constraint(op.f('ck_scheduled_posts_barrier_holds_post_intent_status'), 'scheduled_posts',
                               f"publish_barrier_at IS NULL OR status IN {POST_INTENT}")
    op.create_check_constraint(
        op.f('ck_scheduled_posts_id_pending_needs_evidence'), 'scheduled_posts',
        "status <> 'PUBLISHED_ID_PENDING' OR (publish_evidence_id IS NOT NULL AND publish_confirmed_at IS NOT NULL "
        "AND provider_media_id IS NULL)")
    op.create_check_constraint(op.f('ck_scheduled_posts_published_has_evidence_row'), 'scheduled_posts',
                               "status <> 'PUBLISHED' OR publish_barrier_at IS NULL OR publish_evidence_id IS NOT NULL")
    op.create_check_constraint(op.f('ck_scheduled_posts_publish_mode_valid'), 'scheduled_posts',
                               "publish_mode IS NULL OR publish_mode = 'simulated'")
    op.create_check_constraint(op.f('ck_scheduled_posts_publish_mode_bound'), 'scheduled_posts',
                               "(publish_mode IS NULL) = (publish_generation IS NULL)")
    op.create_index('uq_scheduled_posts_media_per_destination', 'scheduled_posts',
                    ['target_environment', 'target_account_id', 'provider_media_id'], unique=True,
                    postgresql_where=sa.text('provider_media_id IS NOT NULL'))
    op.create_index('ix_scheduled_posts_publish_next', 'scheduled_posts', ['publish_next_at'],
                    postgresql_where=sa.text('publish_next_at IS NOT NULL'))

    op.create_table(
        'publish_containers',
        sa.Column('id', sa.UUID(), server_default=sa.text('gen_random_uuid()'), nullable=False),
        sa.Column('client_id', sa.UUID(), nullable=False),
        sa.Column('post_id', sa.UUID(), nullable=False),
        sa.Column('revision_no', sa.Integer(), nullable=False),
        sa.Column('schedule_generation', sa.Integer(), nullable=False),
        sa.Column('ordinal', sa.SmallInteger(), nullable=False),
        sa.Column('build', sa.SmallInteger(), nullable=False),
        sa.Column('wire_kind', sa.String(length=16), nullable=False),
        sa.Column('asset_id', sa.UUID(), nullable=True),
        sa.Column('asset_sha256', sa.String(length=64), nullable=True),
        sa.Column('provider_environment', sa.String(length=20), nullable=False),
        sa.Column('provider_account_id', sa.Text(), nullable=False),
        sa.Column('connection_id', sa.UUID(), nullable=False),
        sa.Column('connection_generation', sa.Integer(), nullable=False),
        sa.Column('provider_container_id', sa.Text(), nullable=True),
        sa.Column('children', postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'[]'::jsonb"),
                  nullable=False),
        sa.Column('status', sa.String(length=16), server_default='CREATING', nullable=False),
        sa.Column('provider_status', sa.String(length=24), nullable=True),
        sa.Column('error_code', sa.String(length=48), nullable=True),
        sa.Column('polls', sa.SmallInteger(), server_default='0', nullable=False),
        sa.Column('action_id', sa.UUID(), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), **TS),
        sa.Column('provider_created_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('finished_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('last_read_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('updated_at', sa.DateTime(timezone=True), **TS),
        sa.CheckConstraint("status IN ('CREATE_UNKNOWN', 'CREATING', 'ERROR', 'EXPIRED', 'FINISHED', 'IN_PROGRESS', "
                           "'PUBLISHED', 'UNKNOWN')", name=op.f('ck_publish_containers_status_valid')),
        sa.CheckConstraint("wire_kind IN ('CAROUSEL', 'CAROUSEL_IMAGE', 'CAROUSEL_VIDEO', 'IMAGE', 'REELS', 'STORIES')",
                           name=op.f('ck_publish_containers_wire_kind_valid')),
        sa.CheckConstraint('ordinal >= 0 AND build >= 1 AND polls >= 0', name=op.f('ck_publish_containers_counters_valid')),
        sa.CheckConstraint("(ordinal = 0) = (wire_kind NOT IN ('CAROUSEL_IMAGE', 'CAROUSEL_VIDEO'))",
                           name=op.f('ck_publish_containers_children_are_items')),
        sa.CheckConstraint("status IN ('CREATING', 'CREATE_UNKNOWN') OR provider_container_id IS NOT NULL",
                           name=op.f('ck_publish_containers_created_has_id')),
        sa.CheckConstraint("provider_environment IN ('simulated', 'live')",
                           name=op.f('ck_publish_containers_environment_valid')),
        sa.ForeignKeyConstraint(['post_id', 'client_id'], ['scheduled_posts.id', 'scheduled_posts.client_id'],
                                name='fk_publish_containers_post'),
        sa.ForeignKeyConstraint(['asset_id', 'client_id'], ['upload_assets.id', 'upload_assets.client_id'],
                                name='fk_publish_containers_asset'),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_publish_containers')),
        sa.UniqueConstraint('id', 'client_id', name='uq_publish_containers_id_client_id'),
        sa.UniqueConstraint('post_id', 'revision_no', 'schedule_generation', 'ordinal', 'build',
                            name='uq_publish_containers_build'),
    )
    op.create_index('uq_publish_containers_provider_id', 'publish_containers',
                    ['provider_environment', 'provider_account_id', 'provider_container_id'], unique=True,
                    postgresql_where=sa.text('provider_container_id IS NOT NULL'))
    op.create_index('ix_publish_containers_post', 'publish_containers', ['post_id', 'schedule_generation', 'ordinal'])

    op.create_table(
        'publish_intents',
        sa.Column('id', sa.UUID(), server_default=sa.text('gen_random_uuid()'), nullable=False),
        sa.Column('client_id', sa.UUID(), nullable=False),
        sa.Column('post_id', sa.UUID(), nullable=False),
        sa.Column('revision_no', sa.Integer(), nullable=False),
        sa.Column('schedule_generation', sa.Integer(), nullable=False),
        sa.Column('provider_environment', sa.String(length=20), nullable=False),
        sa.Column('provider_account_id', sa.Text(), nullable=False),
        sa.Column('connection_id', sa.UUID(), nullable=False),
        sa.Column('connection_generation', sa.Integer(), nullable=False),
        sa.Column('container_id', sa.UUID(), nullable=False),
        sa.Column('provider_container_id', sa.Text(), nullable=False),
        sa.Column('action_id', sa.UUID(), nullable=False),
        sa.Column('fence', sa.BigInteger(), nullable=False),
        sa.Column('permit', sa.UUID(), nullable=False),
        sa.Column('sender', sa.String(length=80), nullable=False),
        sa.Column('status', sa.String(length=24), server_default='COMMITTED', nullable=False),
        sa.Column('committed_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('send_started_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('resolved_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('outcome_code', sa.String(length=48), nullable=True),
        sa.Column('provider_media_id', sa.Text(), nullable=True),
        sa.Column('updated_at', sa.DateTime(timezone=True), **TS),
        sa.CheckConstraint("status IN ('ABANDONED', 'COMMITTED', 'CONFIRMED', 'CONFIRMED_ID_PENDING', 'SENDING', "
                           "'UNCERTAIN', 'WITHHELD')", name=op.f('ck_publish_intents_status_valid')),
        sa.CheckConstraint("provider_environment IN ('simulated', 'live')", name=op.f('ck_publish_intents_environment_valid')),
        sa.CheckConstraint("(status IN ('COMMITTED', 'WITHHELD', 'ABANDONED')) = (send_started_at IS NULL)",
                           name=op.f('ck_publish_intents_send_started_consistent')),
        sa.CheckConstraint("status <> 'CONFIRMED' OR provider_media_id IS NOT NULL",
                           name=op.f('ck_publish_intents_confirmed_has_media_id')),
        sa.ForeignKeyConstraint(['post_id', 'client_id'], ['scheduled_posts.id', 'scheduled_posts.client_id'],
                                name='fk_publish_intents_post'),
        sa.ForeignKeyConstraint(['container_id', 'client_id'], ['publish_containers.id', 'publish_containers.client_id'],
                                name='fk_publish_intents_container'),
        sa.ForeignKeyConstraint(['action_id', 'client_id'], ['dispatch_actions.id', 'dispatch_actions.client_id'],
                                name='fk_publish_intents_action'),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_publish_intents')),
        sa.UniqueConstraint('id', 'client_id', name='uq_publish_intents_id_client_id'),
        sa.UniqueConstraint('post_id', name='uq_publish_intents_post'),
        sa.UniqueConstraint('permit', name='uq_publish_intents_permit'),
    )
    op.create_index('ix_publish_intents_open', 'publish_intents', ['status'],
                    postgresql_where=sa.text("status IN ('COMMITTED', 'SENDING')"))

    op.create_table(
        'publish_evidence',
        sa.Column('id', sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column('client_id', sa.UUID(), nullable=False),
        sa.Column('post_id', sa.UUID(), nullable=False),
        sa.Column('intent_id', sa.UUID(), nullable=True),
        sa.Column('container_id', sa.UUID(), nullable=True),
        sa.Column('kind', sa.String(length=20), nullable=False),
        sa.Column('outcome', sa.String(length=48), nullable=False),
        sa.Column('provider_status', sa.String(length=24), nullable=True),
        sa.Column('provider_media_id', sa.Text(), nullable=True),
        sa.Column('authoritative', sa.Boolean(), server_default=sa.text('false'), nullable=False),
        sa.Column('mode', sa.String(length=12), server_default='simulated', nullable=False),
        sa.Column('actor_user_id', sa.UUID(), nullable=True),
        sa.Column('action_id', sa.UUID(), nullable=True),
        sa.Column('fence', sa.BigInteger(), nullable=True),
        sa.Column('latency_ms', sa.Integer(), nullable=True),
        sa.Column('details', postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'{}'::jsonb"),
                  nullable=False),
        sa.Column('observed_at', sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("kind IN ('CREATE', 'PUBLISH_RESPONSE', 'QUOTA_READ', 'RECONCILE_READ', 'REVIEW_NOTE', "
                           "'SENDER_LOST', 'SEND_WITHHELD', 'STATUS_READ')", name=op.f('ck_publish_evidence_kind_valid')),
        sa.ForeignKeyConstraint(['post_id', 'client_id'], ['scheduled_posts.id', 'scheduled_posts.client_id'],
                                name='fk_publish_evidence_post'),
        sa.ForeignKeyConstraint(['actor_user_id'], ['users.id'], name=op.f('fk_publish_evidence_actor_user_id_users')),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_publish_evidence')),
        sa.UniqueConstraint('id', 'post_id', name='uq_publish_evidence_id_post'),
    )
    op.create_index('ix_publish_evidence_post', 'publish_evidence', ['post_id', 'id'])

    op.create_table(
        'publish_quota_observations',
        sa.Column('id', sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column('provider_environment', sa.String(length=20), nullable=False),
        sa.Column('provider_account_id', sa.Text(), nullable=False),
        sa.Column('outcome', sa.String(length=32), nullable=False),
        sa.Column('quota_usage', sa.Integer(), nullable=True),
        sa.Column('quota_total', sa.Integer(), nullable=True),
        sa.Column('quota_duration_s', sa.Integer(), nullable=True),
        sa.Column('observed_at', sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("provider_environment IN ('simulated', 'live')",
                           name=op.f('ck_publish_quota_observations_environment_valid')),
        sa.CheckConstraint("(outcome = 'ok') = (quota_usage IS NOT NULL AND quota_total IS NOT NULL)",
                           name=op.f('ck_publish_quota_observations_ok_has_values')),
        sa.CheckConstraint('quota_usage IS NULL OR (quota_usage >= 0 AND quota_total >= 1)',
                           name=op.f('ck_publish_quota_observations_values_valid')),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_publish_quota_observations')),
    )
    op.create_index('ix_publish_quota_observations_dest', 'publish_quota_observations',
                    ['provider_environment', 'provider_account_id', sa.text('observed_at DESC')])

    op.create_table(
        'publish_quota_reservations',
        sa.Column('id', sa.UUID(), server_default=sa.text('gen_random_uuid()'), nullable=False),
        sa.Column('client_id', sa.UUID(), nullable=False),
        sa.Column('post_id', sa.UUID(), nullable=False),
        sa.Column('provider_environment', sa.String(length=20), nullable=False),
        sa.Column('provider_account_id', sa.Text(), nullable=False),
        sa.Column('status', sa.String(length=12), nullable=False),
        sa.Column('window_s', sa.Integer(), nullable=False),
        sa.Column('reserved_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('resolved_at', sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("status IN ('CONSUMED', 'HELD', 'RELEASED', 'UNCERTAIN')",
                           name=op.f('ck_publish_quota_reservations_status_valid')),
        sa.CheckConstraint("provider_environment IN ('simulated', 'live')",
                           name=op.f('ck_publish_quota_reservations_environment_valid')),
        sa.ForeignKeyConstraint(['post_id', 'client_id'], ['scheduled_posts.id', 'scheduled_posts.client_id'],
                                name='fk_publish_quota_reservations_post'),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_publish_quota_reservations')),
        sa.UniqueConstraint('post_id', name='uq_publish_quota_reservations_post'),
    )
    op.create_index('ix_publish_quota_reservations_dest', 'publish_quota_reservations',
                    ['provider_environment', 'provider_account_id', 'status'])

    for table in APPEND_ONLY:
        op.execute(f"CREATE TRIGGER trg_{table}_immutable BEFORE UPDATE OR DELETE ON {table} "
                   "FOR EACH ROW EXECUTE FUNCTION flipos_forbid_mutation()")
    op.execute(BARRIER_FN)
    op.execute("CREATE TRIGGER trg_scheduled_posts_publish_barrier BEFORE INSERT OR UPDATE OR DELETE ON scheduled_posts "
               "FOR EACH ROW EXECUTE FUNCTION flipos_publish_barrier()")
    op.execute(INTENT_FN)
    op.execute("CREATE TRIGGER trg_publish_intents_guard BEFORE UPDATE OR DELETE ON publish_intents "
               "FOR EACH ROW EXECUTE FUNCTION flipos_publish_intent_guard()")


def downgrade() -> None:
    held = op.get_bind().execute(sa.text(
        "SELECT (SELECT count(*) FROM scheduled_posts WHERE publish_barrier_at IS NOT NULL OR publish_mode IS NOT NULL "
        "OR status = 'PUBLISHED_ID_PENDING') + (SELECT count(*) FROM dispatch_actions WHERE work_key <> '') "
        "+ (SELECT count(*) FROM dispatch_executions WHERE work_key <> '') "
        "+ (SELECT count(*) FROM publish_containers) + (SELECT count(*) FROM publish_intents) "
        "+ (SELECT count(*) FROM publish_evidence) + (SELECT count(*) FROM publish_quota_observations) "
        "+ (SELECT count(*) FROM publish_quota_reservations)")).scalar()
    if held:
        raise RuntimeError(f"downgrade to 0005 refused: {held} row(s) carry simulated-publishing state that 0005 "
                           "cannot represent (intents, authorizations or provider work). Nothing was changed.")
    op.execute("DROP TRIGGER IF EXISTS trg_publish_intents_guard ON publish_intents")
    op.execute("DROP TRIGGER IF EXISTS trg_scheduled_posts_publish_barrier ON scheduled_posts")
    op.execute("DROP FUNCTION IF EXISTS flipos_publish_intent_guard()")
    op.execute("DROP FUNCTION IF EXISTS flipos_publish_barrier()")
    for table in APPEND_ONLY:
        op.execute(f"DROP TRIGGER IF EXISTS trg_{table}_immutable ON {table}")
    op.drop_index('ix_publish_quota_reservations_dest', table_name='publish_quota_reservations')
    op.drop_table('publish_quota_reservations')
    op.drop_index('ix_publish_quota_observations_dest', table_name='publish_quota_observations')
    op.drop_table('publish_quota_observations')
    op.drop_index('ix_publish_evidence_post', table_name='publish_evidence')
    op.drop_table('publish_evidence')
    op.drop_index('ix_publish_intents_open', table_name='publish_intents')
    op.drop_table('publish_intents')
    op.drop_index('ix_publish_containers_post', table_name='publish_containers')
    op.drop_index('uq_publish_containers_provider_id', table_name='publish_containers')
    op.drop_table('publish_containers')
    op.drop_index('ix_scheduled_posts_publish_next', table_name='scheduled_posts')
    op.drop_index('uq_scheduled_posts_media_per_destination', table_name='scheduled_posts')
    for ck in ('publish_mode_bound', 'publish_mode_valid', 'published_has_evidence_row', 'id_pending_needs_evidence',
               'barrier_holds_post_intent_status', 'uncertain_needs_barrier'):
        op.drop_constraint(op.f(f'ck_scheduled_posts_{ck}'), 'scheduled_posts', type_='check')
    for name in ('reconcile_budget', 'reconcile_reads', 'publish_evidence_id', 'provider_published_at',
                 'publish_confirmed_at', 'publish_barrier_at', 'publish_next_at', 'publish_reason', 'publish_stage',
                 'publish_generation', 'publish_mode'):
        op.drop_column('scheduled_posts', name)
    _post_status_check(OLD_STATUSES)
    _work_identity('dispatch_executions', up=False)
    _work_identity('dispatch_actions', up=False)
