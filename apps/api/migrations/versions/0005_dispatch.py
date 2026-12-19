"""durable local dispatch: actions, outbox, executions, deliveries, pauses, heartbeats

Revision ID: 0005
Revises: 0004

Additive. New tables:
- ``dispatch_actions``: one logical step (PREPARE, HANDOFF) per post, revision and schedule generation,
  with leases, fences and delivery sequences;
- ``dispatch_outbox``: the transactional outbox the relay sends from;
- ``dispatch_executions``: unique local completion records, append-only;
- ``dispatch_deliveries``: every received broker message, append-only;
- ``dispatch_pauses`` and ``dispatch_control_events``: durable pause controls and their audit, append-only;
- ``dispatch_heartbeats``.

``scheduled_posts`` gains four NULLABLE columns: ``dispatch_reason``, ``prepared_at``, ``handed_off_at`` and
``missed_at``. Its status check gains ``PREPARED`` and ``AWAITING_PUBLISHER``, and its next-action check
gains ``HANDOFF``. No existing row is updated and nothing is scheduled or started by this migration:
the dispatch services start only after ``migrate`` exits, and they also refuse to work unless the schema
is at this head.

Rollback (``alembic downgrade 0004``): refused, with nothing changed, while any post is PREPARED or
AWAITING_PUBLISHER. Otherwise it drops the seven tables (dispatch history is DELETED) and the four
columns. Take a backup first; prefer a forward fix (0006).
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = '0005'
down_revision = '0004'
branch_labels = None
depends_on = None

OLD_STATUSES = ("'AWAITING_APPROVAL', 'BLOCKED_AUTH', 'CANCELLED', 'DRAFT', 'FAILED', 'MISSED', 'NEEDS_REVIEW', "
                "'PENDING', 'PREPARING', 'PUBLISHED', 'PUBLISHING', 'QUEUED', 'READY', 'RETRY_WAIT', 'UNKNOWN_PUBLISH'")
NEW_STATUSES = ("'AWAITING_APPROVAL', 'AWAITING_PUBLISHER', 'BLOCKED_AUTH', 'CANCELLED', 'DRAFT', 'FAILED', "
                "'MISSED', 'NEEDS_REVIEW', 'PENDING', 'PREPARED', 'PREPARING', 'PUBLISHED', 'PUBLISHING', 'QUEUED', "
                "'READY', 'RETRY_WAIT', 'UNKNOWN_PUBLISH'")
OLD_NEXT = "'CREATE_CONTAINER', 'ENQUEUE', 'POLL_CONTAINER', 'PREPARE', 'PUBLISH', 'RECONCILE'"
NEW_NEXT = "'CREATE_CONTAINER', 'ENQUEUE', 'HANDOFF', 'POLL_CONTAINER', 'PREPARE', 'PUBLISH', 'RECONCILE'"
APPEND_ONLY = ('dispatch_executions', 'dispatch_deliveries', 'dispatch_control_events')
TS = dict(server_default=sa.text('now()'), nullable=False)


def _status_checks(statuses: str, nxt: str) -> None:
    # op.f(): the names are final (the metadata naming convention must not prefix them a second time)
    op.drop_constraint(op.f('ck_scheduled_posts_status_valid'), 'scheduled_posts', type_='check')
    op.create_check_constraint(op.f('ck_scheduled_posts_status_valid'), 'scheduled_posts', f"status IN ({statuses})")
    op.drop_constraint(op.f('ck_scheduled_posts_next_action_valid'), 'scheduled_posts', type_='check')
    op.create_check_constraint(op.f('ck_scheduled_posts_next_action_valid'), 'scheduled_posts',
                               f"next_action IS NULL OR next_action IN ({nxt})")


def upgrade() -> None:
    _status_checks(NEW_STATUSES, NEW_NEXT)
    op.add_column('scheduled_posts', sa.Column('dispatch_reason', sa.String(length=48), nullable=True))
    for name in ('prepared_at', 'handed_off_at', 'missed_at'):
        op.add_column('scheduled_posts', sa.Column(name, sa.DateTime(timezone=True), nullable=True))

    op.create_table(
        'dispatch_actions',
        sa.Column('id', sa.UUID(), server_default=sa.text('gen_random_uuid()'), nullable=False),
        sa.Column('client_id', sa.UUID(), nullable=False),
        sa.Column('post_id', sa.UUID(), nullable=False),
        sa.Column('revision_no', sa.Integer(), nullable=False),
        sa.Column('schedule_generation', sa.Integer(), nullable=False),
        sa.Column('connection_generation', sa.Integer(), nullable=False),
        sa.Column('step', sa.String(length=12), nullable=False),
        sa.Column('status', sa.String(length=12), server_default='QUEUED', nullable=False),
        sa.Column('delivery_seq', sa.Integer(), server_default='0', nullable=False),
        sa.Column('fence', sa.BigInteger(), server_default='0', nullable=False),
        sa.Column('attempts', sa.SmallInteger(), server_default='0', nullable=False),
        sa.Column('deliveries', sa.SmallInteger(), server_default='0', nullable=False),
        sa.Column('due_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('eligible_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('next_attempt_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('lease_owner', sa.String(length=80), nullable=True),
        sa.Column('lease_expires_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('last_error_code', sa.String(length=48), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), **TS),
        sa.Column('updated_at', sa.DateTime(timezone=True), **TS),
        sa.Column('first_claimed_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('completed_at', sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("step IN ('HANDOFF', 'PREPARE')", name=op.f('ck_dispatch_actions_step_valid')),
        sa.CheckConstraint("status IN ('CLAIMED', 'EXHAUSTED', 'FAILED', 'QUEUED', 'RETRY_WAIT', 'SUCCEEDED', "
                           "'SUPERSEDED')", name=op.f('ck_dispatch_actions_status_valid')),
        sa.CheckConstraint('delivery_seq >= 0 AND fence >= 0 AND attempts >= 0 AND deliveries >= 0',
                           name=op.f('ck_dispatch_actions_counters_valid')),
        sa.CheckConstraint("status <> 'CLAIMED' OR (lease_owner IS NOT NULL AND lease_expires_at IS NOT NULL)",
                           name=op.f('ck_dispatch_actions_claimed_has_lease')),
        sa.CheckConstraint("status <> 'RETRY_WAIT' OR next_attempt_at IS NOT NULL",
                           name=op.f('ck_dispatch_actions_retry_has_time')),
        sa.ForeignKeyConstraint(['post_id', 'client_id'], ['scheduled_posts.id', 'scheduled_posts.client_id'],
                                name='fk_dispatch_actions_post'),
        sa.ForeignKeyConstraint(['post_id', 'revision_no'], ['post_revisions.post_id', 'post_revisions.revision_no'],
                                name='fk_dispatch_actions_revision'),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_dispatch_actions')),
        sa.UniqueConstraint('id', 'client_id', name='uq_dispatch_actions_id_client_id'),
        sa.UniqueConstraint('post_id', 'revision_no', 'schedule_generation', 'step',
                            name='uq_dispatch_actions_logical'),
    )
    op.create_index('ix_dispatch_actions_retry_due', 'dispatch_actions', ['next_attempt_at'],
                    postgresql_where=sa.text("status = 'RETRY_WAIT'"))
    op.create_index('ix_dispatch_actions_claim_expiry', 'dispatch_actions', ['lease_expires_at'],
                    postgresql_where=sa.text("status = 'CLAIMED'"))
    op.create_index('ix_dispatch_actions_open_by_client', 'dispatch_actions', ['client_id', 'status'],
                    postgresql_where=sa.text("status IN ('QUEUED', 'CLAIMED', 'RETRY_WAIT')"))
    op.create_index('ix_dispatch_actions_post', 'dispatch_actions', ['post_id', 'schedule_generation'])

    op.create_table(
        'dispatch_outbox',
        sa.Column('id', sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column('message_id', sa.UUID(), server_default=sa.text('gen_random_uuid()'), nullable=False),
        sa.Column('client_id', sa.UUID(), nullable=False),
        sa.Column('action_id', sa.UUID(), nullable=False),
        sa.Column('delivery_seq', sa.Integer(), nullable=False),
        sa.Column('status', sa.String(length=10), server_default='PENDING', nullable=False),
        sa.Column('send_attempts', sa.SmallInteger(), server_default='0', nullable=False),
        sa.Column('next_attempt_at', sa.DateTime(timezone=True), **TS),
        sa.Column('lease_owner', sa.String(length=80), nullable=True),
        sa.Column('lease_token', sa.UUID(), nullable=True),
        sa.Column('lease_expires_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('sent_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('last_error_code', sa.String(length=48), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), **TS),
        sa.CheckConstraint("status IN ('ABANDONED', 'LEASED', 'PENDING', 'SENT')",
                           name=op.f('ck_dispatch_outbox_status_valid')),
        sa.CheckConstraint("status <> 'LEASED' OR (lease_token IS NOT NULL AND lease_expires_at IS NOT NULL)",
                           name=op.f('ck_dispatch_outbox_leased_has_lease')),
        sa.CheckConstraint("status <> 'SENT' OR sent_at IS NOT NULL", name=op.f('ck_dispatch_outbox_sent_has_time')),
        sa.ForeignKeyConstraint(['action_id', 'client_id'], ['dispatch_actions.id', 'dispatch_actions.client_id'],
                                name='fk_dispatch_outbox_action'),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_dispatch_outbox')),
        sa.UniqueConstraint('message_id', name='uq_dispatch_outbox_message_id'),
        sa.UniqueConstraint('action_id', 'delivery_seq', name='uq_dispatch_outbox_action_seq'),
    )
    op.create_index('ix_dispatch_outbox_pending', 'dispatch_outbox', ['next_attempt_at'],
                    postgresql_where=sa.text("status = 'PENDING'"))
    op.create_index('ix_dispatch_outbox_leased', 'dispatch_outbox', ['lease_expires_at'],
                    postgresql_where=sa.text("status = 'LEASED'"))
    op.create_index('ix_dispatch_outbox_sent_action', 'dispatch_outbox', ['action_id'],
                    postgresql_where=sa.text("status = 'SENT'"))

    op.create_table(
        'dispatch_executions',
        sa.Column('id', sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column('client_id', sa.UUID(), nullable=False),
        sa.Column('post_id', sa.UUID(), nullable=False),
        sa.Column('revision_no', sa.Integer(), nullable=False),
        sa.Column('schedule_generation', sa.Integer(), nullable=False),
        sa.Column('step', sa.String(length=12), nullable=False),
        sa.Column('action_id', sa.UUID(), nullable=False),
        sa.Column('fence', sa.BigInteger(), nullable=False),
        sa.Column('mode', sa.String(length=12), nullable=False),
        sa.Column('details', postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'{}'::jsonb"),
                  nullable=False),
        sa.Column('observed_at', sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("step IN ('HANDOFF', 'PREPARE')", name=op.f('ck_dispatch_executions_step_valid')),
        sa.CheckConstraint("mode = 'simulated'", name=op.f('ck_dispatch_executions_mode_simulated_only')),
        sa.ForeignKeyConstraint(['action_id', 'client_id'], ['dispatch_actions.id', 'dispatch_actions.client_id'],
                                name='fk_dispatch_executions_action'),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_dispatch_executions')),
        sa.UniqueConstraint('post_id', 'revision_no', 'schedule_generation', 'step',
                            name='uq_dispatch_executions_once'),
    )
    op.create_index('ix_dispatch_executions_client', 'dispatch_executions', ['client_id', sa.text('observed_at DESC')])

    op.create_table(
        'dispatch_deliveries',
        sa.Column('id', sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column('message_id', sa.UUID(), nullable=True),
        sa.Column('action_id', sa.UUID(), nullable=True),
        sa.Column('client_id', sa.UUID(), nullable=True),
        sa.Column('delivery_seq', sa.Integer(), nullable=True),
        sa.Column('outcome', sa.String(length=48), nullable=False),
        sa.Column('worker', sa.String(length=80), nullable=True),
        sa.Column('received_at', sa.DateTime(timezone=True), **TS),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_dispatch_deliveries')),
    )
    op.create_index('ix_dispatch_deliveries_action', 'dispatch_deliveries', ['action_id'])

    op.create_table(
        'dispatch_pauses',
        sa.Column('id', sa.UUID(), server_default=sa.text('gen_random_uuid()'), nullable=False),
        sa.Column('scope', sa.String(length=8), nullable=False),
        sa.Column('client_id', sa.UUID(), nullable=True),
        sa.Column('target_environment', sa.String(length=20), nullable=True),
        sa.Column('target_account_id', sa.Text(), nullable=True),
        sa.Column('reason', sa.String(length=200), nullable=True),
        sa.Column('created_by_user_id', sa.UUID(), nullable=True),
        sa.Column('created_via', sa.String(length=8), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), **TS),
        sa.Column('released_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('released_by_user_id', sa.UUID(), nullable=True),
        sa.CheckConstraint("scope IN ('ACCOUNT', 'CLIENT', 'GLOBAL')", name=op.f('ck_dispatch_pauses_scope_valid')),
        sa.CheckConstraint(
            "(scope = 'GLOBAL' AND client_id IS NULL AND target_account_id IS NULL) OR "
            "(scope = 'CLIENT' AND client_id IS NOT NULL AND target_account_id IS NULL) OR "
            "(scope = 'ACCOUNT' AND client_id IS NOT NULL AND target_account_id IS NOT NULL "
            "AND target_environment IS NOT NULL)", name=op.f('ck_dispatch_pauses_scope_shape')),
        sa.ForeignKeyConstraint(['client_id'], ['client_accounts.id'], name=op.f('fk_dispatch_pauses_client_id_client_accounts'),
                                ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['created_by_user_id'], ['users.id'],
                                name=op.f('fk_dispatch_pauses_created_by_user_id_users')),
        sa.ForeignKeyConstraint(['released_by_user_id'], ['users.id'],
                                name=op.f('fk_dispatch_pauses_released_by_user_id_users')),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_dispatch_pauses')),
    )
    op.create_index('uq_dispatch_pauses_active', 'dispatch_pauses',
                    ['scope', sa.text("coalesce(client_id::text, '')"), sa.text("coalesce(target_account_id, '')")],
                    unique=True, postgresql_where=sa.text('released_at IS NULL'))

    op.create_table(
        'dispatch_control_events',
        sa.Column('id', sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column('client_id', sa.UUID(), nullable=True),
        sa.Column('actor_user_id', sa.UUID(), nullable=True),
        sa.Column('actor_via', sa.String(length=8), nullable=False),
        sa.Column('event_type', sa.String(length=40), nullable=False),
        sa.Column('details', postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'{}'::jsonb"),
                  nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), **TS),
        sa.ForeignKeyConstraint(['client_id'], ['client_accounts.id'],
                                name=op.f('fk_dispatch_control_events_client_id_client_accounts'), ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['actor_user_id'], ['users.id'],
                                name=op.f('fk_dispatch_control_events_actor_user_id_users')),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_dispatch_control_events')),
    )
    op.create_index('ix_dispatch_control_events_client', 'dispatch_control_events',
                    ['client_id', sa.text('created_at DESC')])

    op.create_table(
        'dispatch_heartbeats',
        sa.Column('component', sa.String(length=16), nullable=False),
        sa.Column('instance', sa.String(length=80), nullable=False),
        sa.Column('state', sa.String(length=40), nullable=False),
        sa.Column('details', postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'{}'::jsonb"),
                  nullable=False),
        sa.Column('started_at', sa.DateTime(timezone=True), **TS),
        sa.Column('seen_at', sa.DateTime(timezone=True), **TS),
        sa.PrimaryKeyConstraint('component', 'instance', name=op.f('pk_dispatch_heartbeats')),
    )

    # Completion records, received-message records and control audit are append-only (function from 0001).
    for table in APPEND_ONLY:
        op.execute(f"CREATE TRIGGER trg_{table}_immutable BEFORE UPDATE OR DELETE ON {table} "
                   "FOR EACH ROW EXECUTE FUNCTION flipos_forbid_mutation()")


def downgrade() -> None:
    held = op.get_bind().execute(sa.text(
        "SELECT count(*) FROM scheduled_posts WHERE status IN ('PREPARED', 'AWAITING_PUBLISHER') "
        "OR next_action = 'HANDOFF'")).scalar()
    if held:
        raise RuntimeError(f"downgrade to 0004 refused: {held} post(s) are PREPARED or AWAITING_PUBLISHER, which "
                           "0004 cannot represent. Unschedule or cancel them first; nothing was changed.")
    for table in APPEND_ONLY:
        op.execute(f"DROP TRIGGER IF EXISTS trg_{table}_immutable ON {table}")
    op.drop_table('dispatch_heartbeats')
    op.drop_index('ix_dispatch_control_events_client', table_name='dispatch_control_events')
    op.drop_table('dispatch_control_events')
    op.drop_index('uq_dispatch_pauses_active', table_name='dispatch_pauses')
    op.drop_table('dispatch_pauses')
    op.drop_index('ix_dispatch_deliveries_action', table_name='dispatch_deliveries')
    op.drop_table('dispatch_deliveries')
    op.drop_index('ix_dispatch_executions_client', table_name='dispatch_executions')
    op.drop_table('dispatch_executions')
    for ix in ('ix_dispatch_outbox_sent_action', 'ix_dispatch_outbox_leased', 'ix_dispatch_outbox_pending'):
        op.drop_index(ix, table_name='dispatch_outbox')
    op.drop_table('dispatch_outbox')
    for ix in ('ix_dispatch_actions_post', 'ix_dispatch_actions_open_by_client', 'ix_dispatch_actions_claim_expiry',
               'ix_dispatch_actions_retry_due'):
        op.drop_index(ix, table_name='dispatch_actions')
    op.drop_table('dispatch_actions')
    for name in ('missed_at', 'handed_off_at', 'prepared_at', 'dispatch_reason'):
        op.drop_column('scheduled_posts', name)
    _status_checks(OLD_STATUSES, OLD_NEXT)
