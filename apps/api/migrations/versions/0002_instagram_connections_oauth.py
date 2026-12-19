"""instagram_connections_oauth: connection lifecycle, encrypted credentials, OAuth attempts, selection

Revision ID: 0002
Revises: 0001

Additive only. Existing rows are preserved: the two Prompt 1 seed placeholder connections become
``environment='local-seed'`` (status stays SYNTHETIC) through column defaults; drafts, revisions,
memberships and sessions are not touched. No existing draft needs a connection.

Rollback (``alembic downgrade 0001``): drops the three new tables (stored tokens, attempts and
candidates are DELETED, which is intended: they are re-creatable by reconnecting), maps
TEMP_UNAVAILABLE rows to NEEDS_REAUTH, drops the new columns and restores the 0001 CHECK. Drafts and
memberships survive (tested). Prefer forward recovery: add revision 0003 instead of editing this one.
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = '0002'
down_revision = '0001'
branch_labels = None
depends_on = None

_OLD_STATUS = "status IN ('ACTIVE', 'DISCONNECTED', 'NEEDS_REAUTH', 'SYNTHETIC')"
_NEW_STATUS = "status IN ('ACTIVE', 'DISCONNECTED', 'NEEDS_REAUTH', 'SYNTHETIC', 'TEMP_UNAVAILABLE')"


def upgrade() -> None:
    # --- instagram_connections: new columns (all defaulted or nullable: existing rows stay valid) ---
    op.add_column('instagram_connections', sa.Column('provider', sa.String(length=40), server_default='local-placeholder', nullable=False))
    op.add_column('instagram_connections', sa.Column('environment', sa.String(length=20), server_default='local-seed', nullable=False))
    op.add_column('instagram_connections', sa.Column('provider_user_id', sa.Text(), nullable=True))
    op.add_column('instagram_connections', sa.Column('page_id', sa.Text(), nullable=True))
    op.add_column('instagram_connections', sa.Column('page_name', sa.Text(), nullable=True))
    op.add_column('instagram_connections', sa.Column('account_type', sa.String(length=20), nullable=True))
    op.add_column('instagram_connections', sa.Column('granted_scopes', postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'[]'::jsonb"), nullable=False))
    op.add_column('instagram_connections', sa.Column('capabilities', postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'{}'::jsonb"), nullable=False))
    op.add_column('instagram_connections', sa.Column('token_class', sa.String(length=20), nullable=True))
    op.add_column('instagram_connections', sa.Column('token_expires_at', sa.DateTime(timezone=True), nullable=True))
    op.add_column('instagram_connections', sa.Column('data_access_expires_at', sa.DateTime(timezone=True), nullable=True))
    op.add_column('instagram_connections', sa.Column('generation', sa.Integer(), server_default='1', nullable=False))
    op.add_column('instagram_connections', sa.Column('connected_at', sa.DateTime(timezone=True), nullable=True))
    op.add_column('instagram_connections', sa.Column('connected_by_user_id', sa.UUID(), nullable=True))
    op.add_column('instagram_connections', sa.Column('disconnected_at', sa.DateTime(timezone=True), nullable=True))
    op.add_column('instagram_connections', sa.Column('disconnect_reason', sa.String(length=40), nullable=True))
    op.add_column('instagram_connections', sa.Column('last_health_at', sa.DateTime(timezone=True), nullable=True))
    op.add_column('instagram_connections', sa.Column('last_health_status', sa.String(length=30), nullable=True))
    op.add_column('instagram_connections', sa.Column('health_failures', sa.SmallInteger(), server_default='0', nullable=False))
    op.add_column('instagram_connections', sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False))
    op.create_foreign_key(op.f('fk_instagram_connections_connected_by_user_id_users'), 'instagram_connections', 'users', ['connected_by_user_id'], ['id'])

    # CHECK constraints (autogenerate does not detect these on an existing table).
    op.drop_constraint(op.f('ck_instagram_connections_status_valid'), 'instagram_connections', type_='check')
    op.create_check_constraint(op.f('ck_instagram_connections_status_valid'), 'instagram_connections', _NEW_STATUS)
    op.create_check_constraint(op.f('ck_instagram_connections_environment_valid'), 'instagram_connections',
                               "environment IN ('live', 'local-seed', 'simulated')")
    op.create_check_constraint(op.f('ck_instagram_connections_seed_rows_are_synthetic'), 'instagram_connections',
                               "(status = 'SYNTHETIC') = (environment = 'local-seed')")
    op.create_check_constraint(op.f('ck_instagram_connections_identity_namespace'), 'instagram_connections',
                               "(environment = 'simulated') = (left(provider_account_id, 4) = 'sim:')")
    op.create_check_constraint(op.f('ck_instagram_connections_account_type_valid'), 'instagram_connections',
                               "account_type IS NULL OR account_type IN ('BUSINESS', 'CREATOR')")
    op.create_check_constraint(op.f('ck_instagram_connections_counters_valid'), 'instagram_connections',
                               'generation >= 1 AND health_failures >= 0')
    op.create_index('ix_instagram_connections_provider_user', 'instagram_connections', ['provider_user_id'], unique=False, postgresql_where=sa.text('provider_user_id IS NOT NULL'))
    op.create_index('uq_instagram_connections_one_live_per_client', 'instagram_connections', ['client_id'], unique=True, postgresql_where=sa.text("status IN ('ACTIVE', 'NEEDS_REAUTH', 'TEMP_UNAVAILABLE')"))

    # Identity is immutable: no promotion from simulated to live, no moving a row between tenants.
    op.execute("""
        CREATE FUNCTION flipos_connection_identity_immutable() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF NEW.client_id IS DISTINCT FROM OLD.client_id
               OR NEW.environment IS DISTINCT FROM OLD.environment
               OR NEW.provider IS DISTINCT FROM OLD.provider
               OR NEW.provider_account_id IS DISTINCT FROM OLD.provider_account_id THEN
                RAISE EXCEPTION 'instagram_connections identity columns are immutable'
                    USING ERRCODE = 'integrity_constraint_violation';
            END IF;
            RETURN NEW;
        END $$;
    """)
    op.execute("CREATE TRIGGER trg_instagram_connections_identity BEFORE UPDATE ON instagram_connections "
               "FOR EACH ROW EXECUTE FUNCTION flipos_connection_identity_immutable()")

    # --- connection_credentials ---
    op.create_table('connection_credentials',
    sa.Column('id', sa.UUID(), server_default=sa.text('gen_random_uuid()'), nullable=False),
    sa.Column('client_id', sa.UUID(), nullable=False),
    sa.Column('connection_id', sa.UUID(), nullable=False),
    sa.Column('connection_generation', sa.Integer(), nullable=False),
    sa.Column('token_kind', sa.String(length=10), nullable=False),
    sa.Column('key_id', sa.String(length=40), nullable=False),
    sa.Column('ciphertext', sa.Text(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint("left(ciphertext, 3) = 'v1.'", name=op.f('ck_connection_credentials_ciphertext_is_envelope')),
    sa.CheckConstraint("token_kind IN ('page', 'user')", name=op.f('ck_connection_credentials_token_kind_valid')),
    sa.ForeignKeyConstraint(['connection_id', 'client_id'], ['instagram_connections.id', 'instagram_connections.client_id'], name='fk_connection_credentials_connection', ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_connection_credentials')),
    sa.UniqueConstraint('connection_id', 'token_kind', name='uq_connection_credentials_connection_kind')
    )
    op.create_index('ix_connection_credentials_key_id', 'connection_credentials', ['key_id'], unique=False)

    # --- oauth_attempts ---
    op.create_table('oauth_attempts',
    sa.Column('id', sa.UUID(), server_default=sa.text('gen_random_uuid()'), nullable=False),
    sa.Column('client_id', sa.UUID(), nullable=False),
    sa.Column('user_id', sa.UUID(), nullable=False),
    sa.Column('session_id', sa.UUID(), nullable=False),
    sa.Column('provider', sa.String(length=40), nullable=False),
    sa.Column('environment', sa.String(length=20), nullable=False),
    sa.Column('state_digest', sa.String(length=64), nullable=False),
    sa.Column('pkce_verifier_ct', sa.Text(), nullable=True),
    sa.Column('candidate_token_ct', sa.Text(), nullable=True),
    sa.Column('return_path', sa.String(length=200), nullable=False),
    sa.Column('replaces_connection_id', sa.UUID(), nullable=True),
    sa.Column('status', sa.String(length=24), server_default='PENDING', nullable=False),
    sa.Column('failure_code', sa.String(length=40), nullable=True),
    sa.Column('missing_scopes', postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'[]'::jsonb"), nullable=False),
    sa.Column('granted_scopes', postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'[]'::jsonb"), nullable=False),
    sa.Column('provider_user_id', sa.Text(), nullable=True),
    sa.Column('token_class', sa.String(length=20), nullable=True),
    sa.Column('token_expires_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('data_access_expires_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('skipped_incomplete', sa.SmallInteger(), server_default='0', nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('expires_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('consumed_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('selection_expires_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('finished_at', sa.DateTime(timezone=True), nullable=True),
    sa.CheckConstraint("environment IN ('live', 'simulated')", name=op.f('ck_oauth_attempts_environment_valid')),
    sa.CheckConstraint("status IN ('AWAITING_SELECTION', 'CANCELLED', 'COMPLETED', 'EXCHANGING', 'EXPIRED', 'FAILED', 'INVALIDATED', 'PENDING')", name=op.f('ck_oauth_attempts_status_valid')),
    sa.CheckConstraint("status IN ('AWAITING_SELECTION', 'EXCHANGING', 'PENDING') OR (pkce_verifier_ct IS NULL AND candidate_token_ct IS NULL)", name=op.f('ck_oauth_attempts_closed_attempt_has_no_secrets')),
    sa.ForeignKeyConstraint(['client_id'], ['client_accounts.id'], name=op.f('fk_oauth_attempts_client_id_client_accounts'), ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['replaces_connection_id', 'client_id'], ['instagram_connections.id', 'instagram_connections.client_id'], name='fk_oauth_attempts_replaces_connection'),
    sa.ForeignKeyConstraint(['session_id'], ['auth_sessions.id'], name=op.f('fk_oauth_attempts_session_id_auth_sessions'), ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['user_id'], ['users.id'], name=op.f('fk_oauth_attempts_user_id_users'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_oauth_attempts')),
    sa.UniqueConstraint('id', 'client_id', name='uq_oauth_attempts_id_client_id'),
    sa.UniqueConstraint('state_digest', name='uq_oauth_attempts_state_digest')
    )
    op.create_index('ix_oauth_attempts_client_status', 'oauth_attempts', ['client_id', 'status'], unique=False)
    op.create_index('ix_oauth_attempts_open_expiry', 'oauth_attempts', ['expires_at'], unique=False, postgresql_where=sa.text("status IN ('PENDING', 'EXCHANGING', 'AWAITING_SELECTION')"))
    op.create_index('ix_oauth_attempts_session', 'oauth_attempts', ['session_id'], unique=False)

    # --- oauth_selection_candidates ---
    op.create_table('oauth_selection_candidates',
    sa.Column('id', sa.UUID(), server_default=sa.text('gen_random_uuid()'), nullable=False),
    sa.Column('client_id', sa.UUID(), nullable=False),
    sa.Column('attempt_id', sa.UUID(), nullable=False),
    sa.Column('position', sa.SmallInteger(), nullable=False),
    sa.Column('handle_digest', sa.String(length=64), nullable=False),
    sa.Column('provider_account_id', sa.Text(), nullable=True),
    sa.Column('username', sa.Text(), nullable=True),
    sa.Column('account_type', sa.String(length=20), nullable=True),
    sa.Column('page_id', sa.Text(), nullable=True),
    sa.Column('page_name', sa.Text(), nullable=True),
    sa.Column('eligible', sa.Boolean(), nullable=False),
    sa.Column('ineligible_reason', sa.String(length=60), nullable=True),
    sa.Column('capabilities', postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'{}'::jsonb"), nullable=False),
    sa.Column('page_token_ct', sa.Text(), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.ForeignKeyConstraint(['attempt_id', 'client_id'], ['oauth_attempts.id', 'oauth_attempts.client_id'], name='fk_oauth_selection_candidates_attempt', ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_oauth_selection_candidates')),
    sa.UniqueConstraint('attempt_id', 'position', name='uq_oauth_selection_candidates_attempt_position'),
    sa.UniqueConstraint('handle_digest', name='uq_oauth_selection_candidates_handle_digest')
    )
    op.create_index('uq_oauth_selection_candidates_attempt_account', 'oauth_selection_candidates', ['attempt_id', 'provider_account_id'], unique=True, postgresql_where=sa.text('provider_account_id IS NOT NULL'))


def downgrade() -> None:
    op.drop_index('uq_oauth_selection_candidates_attempt_account', table_name='oauth_selection_candidates', postgresql_where=sa.text('provider_account_id IS NOT NULL'))
    op.drop_table('oauth_selection_candidates')
    op.drop_index('ix_oauth_attempts_session', table_name='oauth_attempts')
    op.drop_index('ix_oauth_attempts_open_expiry', table_name='oauth_attempts', postgresql_where=sa.text("status IN ('PENDING', 'EXCHANGING', 'AWAITING_SELECTION')"))
    op.drop_index('ix_oauth_attempts_client_status', table_name='oauth_attempts')
    op.drop_table('oauth_attempts')
    op.drop_index('ix_connection_credentials_key_id', table_name='connection_credentials')
    op.drop_table('connection_credentials')

    op.execute("DROP TRIGGER IF EXISTS trg_instagram_connections_identity ON instagram_connections")
    op.execute("DROP FUNCTION IF EXISTS flipos_connection_identity_immutable()")
    for name in ('counters_valid', 'account_type_valid', 'identity_namespace', 'seed_rows_are_synthetic',
                 'environment_valid', 'status_valid'):
        op.drop_constraint(op.f(f'ck_instagram_connections_{name}'), 'instagram_connections', type_='check')
    # 0001 has no TEMP_UNAVAILABLE; a temporarily unavailable connection must be re-checked anyway.
    op.execute("UPDATE instagram_connections SET status = 'NEEDS_REAUTH' WHERE status = 'TEMP_UNAVAILABLE'")
    op.create_check_constraint(op.f('ck_instagram_connections_status_valid'), 'instagram_connections', _OLD_STATUS)
    op.drop_index('uq_instagram_connections_one_live_per_client', table_name='instagram_connections', postgresql_where=sa.text("status IN ('ACTIVE', 'NEEDS_REAUTH', 'TEMP_UNAVAILABLE')"))
    op.drop_index('ix_instagram_connections_provider_user', table_name='instagram_connections', postgresql_where=sa.text('provider_user_id IS NOT NULL'))
    op.drop_constraint(op.f('fk_instagram_connections_connected_by_user_id_users'), 'instagram_connections', type_='foreignkey')
    for col in ('updated_at', 'health_failures', 'last_health_status', 'last_health_at', 'disconnect_reason',
                'disconnected_at', 'connected_by_user_id', 'connected_at', 'generation', 'data_access_expires_at',
                'token_expires_at', 'token_class', 'capabilities', 'granted_scopes', 'account_type', 'page_name',
                'page_id', 'provider_user_id', 'environment', 'provider'):
        op.drop_column('instagram_connections', col)
