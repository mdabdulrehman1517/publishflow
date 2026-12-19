"""initial_foundation: users, clients, memberships, sessions, posts, revisions, media, audit, idempotency

Revision ID: 0001
Revises:

Rollback: ``downgrade`` drops every table created here (DATA LOSS). Prefer forward recovery:
add a new revision that fixes the problem. See docs/instagram/migrations.md.
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = '0001'
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table('client_accounts',
    sa.Column('id', sa.UUID(), server_default=sa.text('gen_random_uuid()'), nullable=False),
    sa.Column('slug', sa.String(length=80), nullable=False),
    sa.Column('name', sa.String(length=200), nullable=False),
    sa.Column('timezone', sa.String(length=64), nullable=False),
    sa.Column('requires_approval', sa.Boolean(), server_default=sa.text('false'), nullable=False),
    sa.Column('is_active', sa.Boolean(), server_default=sa.text('true'), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_client_accounts')),
    sa.UniqueConstraint('slug', name='uq_client_accounts_slug')
    )
    op.create_table('users',
    sa.Column('id', sa.UUID(), server_default=sa.text('gen_random_uuid()'), nullable=False),
    sa.Column('email', sa.String(length=320), nullable=False),
    sa.Column('display_name', sa.String(length=200), nullable=False),
    sa.Column('password_hash', sa.Text(), nullable=False),
    sa.Column('is_active', sa.Boolean(), server_default=sa.text('true'), nullable=False),
    sa.Column('auth_issuer', sa.String(length=40), server_default='local-only', nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint('email = lower(email)', name=op.f('ck_users_email_lowercase')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_users')),
    sa.UniqueConstraint('email', name='uq_users_email')
    )
    op.create_table('auth_sessions',
    sa.Column('id', sa.UUID(), server_default=sa.text('gen_random_uuid()'), nullable=False),
    sa.Column('user_id', sa.UUID(), nullable=False),
    sa.Column('token_hash', sa.String(length=64), nullable=False),
    sa.Column('active_client_id', sa.UUID(), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('expires_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('last_seen_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('revoked_at', sa.DateTime(timezone=True), nullable=True),
    sa.ForeignKeyConstraint(['active_client_id'], ['client_accounts.id'], name=op.f('fk_auth_sessions_active_client_id_client_accounts'), ondelete='SET NULL'),
    sa.ForeignKeyConstraint(['user_id'], ['users.id'], name=op.f('fk_auth_sessions_user_id_users'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_auth_sessions')),
    sa.UniqueConstraint('token_hash', name='uq_auth_sessions_token_hash')
    )
    op.create_index('ix_auth_sessions_user_id', 'auth_sessions', ['user_id'], unique=False)
    op.create_table('idempotency_receipts',
    sa.Column('id', sa.UUID(), server_default=sa.text('gen_random_uuid()'), nullable=False),
    sa.Column('client_id', sa.UUID(), nullable=False),
    sa.Column('target', sa.String(length=80), nullable=False),
    sa.Column('operation', sa.String(length=60), nullable=False),
    sa.Column('key', sa.String(length=128), nullable=False),
    sa.Column('request_hash', sa.String(length=64), nullable=False),
    sa.Column('status_code', sa.SmallInteger(), nullable=False),
    sa.Column('response_body', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
    sa.Column('resource_type', sa.String(length=40), nullable=True),
    sa.Column('resource_id', sa.UUID(), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('expires_at', sa.DateTime(timezone=True), nullable=False),
    sa.CheckConstraint('char_length(key) BETWEEN 1 AND 128', name=op.f('ck_idempotency_receipts_key_length')),
    sa.ForeignKeyConstraint(['client_id'], ['client_accounts.id'], name=op.f('fk_idempotency_receipts_client_id_client_accounts'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_idempotency_receipts')),
    sa.UniqueConstraint('client_id', 'target', 'operation', 'key', name='uq_idempotency_receipts_scope')
    )
    op.create_index('ix_idempotency_receipts_expires_at', 'idempotency_receipts', ['expires_at'], unique=False)
    op.create_table('instagram_connections',
    sa.Column('id', sa.UUID(), server_default=sa.text('gen_random_uuid()'), nullable=False),
    sa.Column('client_id', sa.UUID(), nullable=False),
    sa.Column('provider_account_id', sa.Text(), nullable=False),
    sa.Column('display_username', sa.Text(), nullable=True),
    sa.Column('status', sa.String(length=20), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint("status IN ('ACTIVE', 'DISCONNECTED', 'NEEDS_REAUTH', 'SYNTHETIC')", name=op.f('ck_instagram_connections_status_valid')),
    sa.ForeignKeyConstraint(['client_id'], ['client_accounts.id'], name=op.f('fk_instagram_connections_client_id_client_accounts'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_instagram_connections')),
    sa.UniqueConstraint('client_id', 'provider_account_id', name='uq_instagram_connections_client_id_provider'),
    sa.UniqueConstraint('id', 'client_id', name='uq_instagram_connections_id_client_id')
    )
    op.create_table('memberships',
    sa.Column('id', sa.UUID(), server_default=sa.text('gen_random_uuid()'), nullable=False),
    sa.Column('user_id', sa.UUID(), nullable=False),
    sa.Column('client_id', sa.UUID(), nullable=False),
    sa.Column('role', sa.String(length=20), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint("role IN ('admin', 'approver', 'editor', 'viewer')", name=op.f('ck_memberships_role_valid')),
    sa.ForeignKeyConstraint(['client_id'], ['client_accounts.id'], name=op.f('fk_memberships_client_id_client_accounts'), ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['user_id'], ['users.id'], name=op.f('fk_memberships_user_id_users'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_memberships')),
    sa.UniqueConstraint('user_id', 'client_id', name='uq_memberships_user_id_client_id')
    )
    op.create_index('ix_memberships_client_id', 'memberships', ['client_id'], unique=False)
    op.create_table('upload_assets',
    sa.Column('id', sa.UUID(), server_default=sa.text('gen_random_uuid()'), nullable=False),
    sa.Column('client_id', sa.UUID(), nullable=False),
    sa.Column('uploaded_by_user_id', sa.UUID(), nullable=True),
    sa.Column('kind', sa.String(length=10), nullable=False),
    sa.Column('content_type', sa.String(length=100), nullable=False),
    sa.Column('byte_size', sa.BigInteger(), nullable=False),
    sa.Column('sha256', sa.String(length=64), nullable=False),
    sa.Column('storage_key', sa.Text(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint("kind IN ('IMAGE', 'VIDEO')", name=op.f('ck_upload_assets_kind_valid')),
    sa.CheckConstraint('byte_size > 0', name=op.f('ck_upload_assets_byte_size_positive')),
    sa.CheckConstraint('char_length(sha256) = 64', name=op.f('ck_upload_assets_sha256_len')),
    sa.ForeignKeyConstraint(['client_id'], ['client_accounts.id'], name=op.f('fk_upload_assets_client_id_client_accounts'), ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['uploaded_by_user_id'], ['users.id'], name=op.f('fk_upload_assets_uploaded_by_user_id_users')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_upload_assets')),
    sa.UniqueConstraint('client_id', 'storage_key', name='uq_upload_assets_client_id_storage_key'),
    sa.UniqueConstraint('id', 'client_id', name='uq_upload_assets_id_client_id')
    )
    op.create_table('scheduled_posts',
    sa.Column('id', sa.UUID(), server_default=sa.text('gen_random_uuid()'), nullable=False),
    sa.Column('client_id', sa.UUID(), nullable=False),
    sa.Column('status', sa.String(length=24), server_default='DRAFT', nullable=False),
    sa.Column('format', sa.String(length=16), nullable=True),
    sa.Column('target_connection_id', sa.UUID(), nullable=True),
    sa.Column('current_revision_no', sa.Integer(), server_default='1', nullable=False),
    sa.Column('approved_revision_no', sa.Integer(), nullable=True),
    sa.Column('approved_by_user_id', sa.UUID(), nullable=True),
    sa.Column('approved_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('generation', sa.Integer(), server_default='1', nullable=False),
    sa.Column('version', sa.Integer(), server_default='1', nullable=False),
    sa.Column('scheduled_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('next_action', sa.String(length=20), nullable=True),
    sa.Column('next_action_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('resume_step', sa.String(length=20), nullable=True),
    sa.Column('attempt_count', sa.SmallInteger(), server_default='0', nullable=False),
    sa.Column('lease_owner', sa.Text(), nullable=True),
    sa.Column('lease_expires_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('provider_container_id', sa.Text(), nullable=True),
    sa.Column('provider_container_state', sa.Text(), nullable=True),
    sa.Column('provider_media_id', sa.Text(), nullable=True),
    sa.Column('permalink', sa.Text(), nullable=True),
    sa.Column('published_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('failure_category', sa.String(length=40), nullable=True),
    sa.Column('failure_message', sa.Text(), nullable=True),
    sa.Column('created_by_user_id', sa.UUID(), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('cancelled_at', sa.DateTime(timezone=True), nullable=True),
    sa.CheckConstraint("format IS NULL OR format IN ('CAROUSEL', 'FEED_IMAGE', 'REEL', 'STORY')", name=op.f('ck_scheduled_posts_format_valid')),
    sa.CheckConstraint("next_action IS NULL OR next_action IN ('CREATE_CONTAINER', 'ENQUEUE', 'POLL_CONTAINER', 'PREPARE', 'PUBLISH', 'RECONCILE')", name=op.f('ck_scheduled_posts_next_action_valid')),
    sa.CheckConstraint("resume_step IS NULL OR resume_step IN ('CREATE_CONTAINER', 'POLL_CONTAINER', 'PREPARE', 'PUBLISH')", name=op.f('ck_scheduled_posts_resume_step_valid')),
    sa.CheckConstraint("status <> 'PUBLISHED' OR (provider_media_id IS NOT NULL AND published_at IS NOT NULL)", name=op.f('ck_scheduled_posts_published_needs_evidence')),
    sa.CheckConstraint("status <> 'RETRY_WAIT' OR resume_step IS NOT NULL", name=op.f('ck_scheduled_posts_retry_has_resume')),
    sa.CheckConstraint("status IN ('AWAITING_APPROVAL', 'BLOCKED_AUTH', 'CANCELLED', 'DRAFT', 'FAILED', 'MISSED', 'NEEDS_REVIEW', 'PENDING', 'PREPARING', 'PUBLISHED', 'PUBLISHING', 'QUEUED', 'READY', 'RETRY_WAIT', 'UNKNOWN_PUBLISH')", name=op.f('ck_scheduled_posts_status_valid')),
    sa.CheckConstraint("status IN ('AWAITING_APPROVAL', 'CANCELLED', 'DRAFT') OR (scheduled_at IS NOT NULL AND target_connection_id IS NOT NULL)", name=op.f('ck_scheduled_posts_scheduled_needs_target_and_time')),
    sa.CheckConstraint('approved_revision_no IS NULL OR approved_revision_no <= current_revision_no', name=op.f('ck_scheduled_posts_approved_revision_known')),
    sa.CheckConstraint('attempt_count >= 0', name=op.f('ck_scheduled_posts_attempt_count_nonneg')),
    sa.CheckConstraint('current_revision_no >= 1', name=op.f('ck_scheduled_posts_revision_positive')),
    sa.CheckConstraint('version >= 1 AND generation >= 1', name=op.f('ck_scheduled_posts_counters_positive')),
    sa.ForeignKeyConstraint(['approved_by_user_id'], ['users.id'], name=op.f('fk_scheduled_posts_approved_by_user_id_users')),
    sa.ForeignKeyConstraint(['client_id'], ['client_accounts.id'], name=op.f('fk_scheduled_posts_client_id_client_accounts'), ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['created_by_user_id'], ['users.id'], name=op.f('fk_scheduled_posts_created_by_user_id_users')),
    sa.ForeignKeyConstraint(['target_connection_id', 'client_id'], ['instagram_connections.id', 'instagram_connections.client_id'], name='fk_scheduled_posts_target_connection'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_scheduled_posts')),
    sa.UniqueConstraint('id', 'client_id', name='uq_scheduled_posts_id_client_id')
    )
    op.create_index('ix_scheduled_posts_calendar', 'scheduled_posts', ['client_id', 'scheduled_at'], unique=False, postgresql_where=sa.text('scheduled_at IS NOT NULL'))
    op.create_index('ix_scheduled_posts_client_created', 'scheduled_posts', ['client_id', sa.literal_column('created_at DESC'), 'id'], unique=False)
    op.create_index('ix_scheduled_posts_due', 'scheduled_posts', ['scheduled_at'], unique=False, postgresql_where=sa.text("status = 'PENDING'"))
    op.create_index('ix_scheduled_posts_lease', 'scheduled_posts', ['lease_expires_at'], unique=False, postgresql_where=sa.text('lease_owner IS NOT NULL'))
    op.create_index('ix_scheduled_posts_next_action', 'scheduled_posts', ['next_action_at'], unique=False, postgresql_where=sa.text('next_action IS NOT NULL'))
    op.create_index('uq_scheduled_posts_known_provider_media', 'scheduled_posts', ['client_id', 'target_connection_id', 'provider_media_id'], unique=True, postgresql_where=sa.text('provider_media_id IS NOT NULL'))
    op.create_table('post_revisions',
    sa.Column('id', sa.UUID(), server_default=sa.text('gen_random_uuid()'), nullable=False),
    sa.Column('client_id', sa.UUID(), nullable=False),
    sa.Column('post_id', sa.UUID(), nullable=False),
    sa.Column('revision_no', sa.Integer(), nullable=False),
    sa.Column('composed_text', sa.Text(), nullable=False),
    sa.Column('format', sa.String(length=16), nullable=True),
    sa.Column('target_connection_id', sa.UUID(), nullable=True),
    sa.Column('scheduled_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('tz_name', sa.String(length=64), nullable=True),
    sa.Column('local_wall_time', sa.DateTime(), nullable=True),
    sa.Column('utc_offset_minutes', sa.SmallInteger(), nullable=True),
    sa.Column('created_by_user_id', sa.UUID(), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint("format IS NULL OR format IN ('CAROUSEL', 'FEED_IMAGE', 'REEL', 'STORY')", name=op.f('ck_post_revisions_format_valid')),
    sa.CheckConstraint('(tz_name IS NULL AND scheduled_at IS NULL AND local_wall_time IS NULL AND utc_offset_minutes IS NULL) OR (tz_name IS NOT NULL AND scheduled_at IS NOT NULL AND local_wall_time IS NOT NULL AND utc_offset_minutes IS NOT NULL)', name=op.f('ck_post_revisions_schedule_all_or_none')),
    sa.CheckConstraint('revision_no >= 1', name=op.f('ck_post_revisions_revision_positive')),
    sa.ForeignKeyConstraint(['created_by_user_id'], ['users.id'], name=op.f('fk_post_revisions_created_by_user_id_users')),
    sa.ForeignKeyConstraint(['post_id', 'client_id'], ['scheduled_posts.id', 'scheduled_posts.client_id'], name='fk_post_revisions_post'),
    sa.ForeignKeyConstraint(['target_connection_id', 'client_id'], ['instagram_connections.id', 'instagram_connections.client_id'], name='fk_post_revisions_target_connection'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_post_revisions')),
    sa.UniqueConstraint('id', 'client_id', name='uq_post_revisions_id_client_id'),
    sa.UniqueConstraint('post_id', 'revision_no', name='uq_post_revisions_post_id_revision_no')
    )
    op.create_table('publish_audit_logs',
    sa.Column('id', sa.BigInteger(), sa.Identity(always=True), nullable=False),
    sa.Column('client_id', sa.UUID(), nullable=False),
    sa.Column('post_id', sa.UUID(), nullable=True),
    sa.Column('actor_type', sa.String(length=10), nullable=False),
    sa.Column('actor_user_id', sa.UUID(), nullable=True),
    sa.Column('event_type', sa.String(length=60), nullable=False),
    sa.Column('from_status', sa.String(length=24), nullable=True),
    sa.Column('to_status', sa.String(length=24), nullable=True),
    sa.Column('revision_no', sa.Integer(), nullable=True),
    sa.Column('request_id', sa.String(length=64), nullable=True),
    sa.Column('details', postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'{}'::jsonb"), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint("actor_type IN ('SYSTEM', 'USER')", name=op.f('ck_publish_audit_logs_actor_type_valid')),
    sa.ForeignKeyConstraint(['actor_user_id'], ['users.id'], name=op.f('fk_publish_audit_logs_actor_user_id_users')),
    sa.ForeignKeyConstraint(['client_id'], ['client_accounts.id'], name=op.f('fk_publish_audit_logs_client_id_client_accounts')),
    sa.ForeignKeyConstraint(['post_id', 'client_id'], ['scheduled_posts.id', 'scheduled_posts.client_id'], name='fk_publish_audit_logs_post'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_publish_audit_logs'))
    )
    op.create_index('ix_publish_audit_logs_client_created', 'publish_audit_logs', ['client_id', sa.literal_column('created_at DESC'), 'id'], unique=False)
    op.create_index('ix_publish_audit_logs_post', 'publish_audit_logs', ['post_id', 'id'], unique=False)
    op.create_table('post_media_items',
    sa.Column('id', sa.UUID(), server_default=sa.text('gen_random_uuid()'), nullable=False),
    sa.Column('client_id', sa.UUID(), nullable=False),
    sa.Column('revision_id', sa.UUID(), nullable=False),
    sa.Column('asset_id', sa.UUID(), nullable=False),
    sa.Column('position', sa.SmallInteger(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint('position >= 1', name=op.f('ck_post_media_items_position_positive')),
    sa.ForeignKeyConstraint(['asset_id', 'client_id'], ['upload_assets.id', 'upload_assets.client_id'], name='fk_post_media_items_asset'),
    sa.ForeignKeyConstraint(['revision_id', 'client_id'], ['post_revisions.id', 'post_revisions.client_id'], name='fk_post_media_items_revision'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_post_media_items')),
    sa.UniqueConstraint('revision_id', 'position', name='uq_post_media_items_revision_position')
    )

    # Append-only / immutable tables are enforced by the database, not only by the application.
    op.execute("""
        CREATE FUNCTION flipos_forbid_mutation() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION '% on % is not allowed: rows are immutable', TG_OP, TG_TABLE_NAME
                USING ERRCODE = 'integrity_constraint_violation';
        END $$;
    """)
    for table in ("post_revisions", "post_media_items", "publish_audit_logs"):
        op.execute(
            f"CREATE TRIGGER trg_{table}_immutable BEFORE UPDATE OR DELETE ON {table} "
            "FOR EACH ROW EXECUTE FUNCTION flipos_forbid_mutation()"
        )


def downgrade() -> None:
    for table in ("post_revisions", "post_media_items", "publish_audit_logs"):
        op.execute(f"DROP TRIGGER IF EXISTS trg_{table}_immutable ON {table}")
    op.execute("DROP FUNCTION IF EXISTS flipos_forbid_mutation()")
    op.drop_table('post_media_items')
    op.drop_index('ix_publish_audit_logs_post', table_name='publish_audit_logs')
    op.drop_index('ix_publish_audit_logs_client_created', table_name='publish_audit_logs')
    op.drop_table('publish_audit_logs')
    op.drop_table('post_revisions')
    op.drop_index('uq_scheduled_posts_known_provider_media', table_name='scheduled_posts', postgresql_where=sa.text('provider_media_id IS NOT NULL'))
    op.drop_index('ix_scheduled_posts_next_action', table_name='scheduled_posts', postgresql_where=sa.text('next_action IS NOT NULL'))
    op.drop_index('ix_scheduled_posts_lease', table_name='scheduled_posts', postgresql_where=sa.text('lease_owner IS NOT NULL'))
    op.drop_index('ix_scheduled_posts_due', table_name='scheduled_posts', postgresql_where=sa.text("status = 'PENDING'"))
    op.drop_index('ix_scheduled_posts_client_created', table_name='scheduled_posts')
    op.drop_index('ix_scheduled_posts_calendar', table_name='scheduled_posts', postgresql_where=sa.text('scheduled_at IS NOT NULL'))
    op.drop_table('scheduled_posts')
    op.drop_table('upload_assets')
    op.drop_index('ix_memberships_client_id', table_name='memberships')
    op.drop_table('memberships')
    op.drop_table('instagram_connections')
    op.drop_index('ix_idempotency_receipts_expires_at', table_name='idempotency_receipts')
    op.drop_table('idempotency_receipts')
    op.drop_index('ix_auth_sessions_user_id', table_name='auth_sessions')
    op.drop_table('auth_sessions')
    op.drop_table('users')
    op.drop_table('client_accounts')
