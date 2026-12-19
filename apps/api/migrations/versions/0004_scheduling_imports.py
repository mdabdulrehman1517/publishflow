"""scheduling and monthly import: destination identity on posts/revisions, import previews and receipts

Revision ID: 0004
Revises: 0003

Additive only. ``scheduled_posts`` gains the exact scheduled revision, the destination identity
(environment, opaque account id, connection generation), the approved schedule generation and import
provenance (external id, batch, canonical content hash, imported revision). ``post_revisions`` gains
the destination identity and the validation profile version frozen with the content. Every new
column is nullable, so existing drafts (all DRAFT, no target) stay valid unchanged; no row is updated.
New tables: ``import_previews`` (short-lived review snapshots), ``import_preview_assets`` (assets an
open preview relies on), ``import_batches`` and ``import_records`` (durable, append-only receipts).

Rollback (``alembic downgrade 0003``): drops the four import tables (previews, receipts and per-row
outcomes are DELETED) and the new columns (destination identity and import provenance of scheduled
posts are lost; the posts, revisions and media items themselves stay). Take a backup first; prefer a
forward fix (0005).
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = '0004'
down_revision = '0003'
branch_labels = None
depends_on = None

TARGET_OK = (
    "(target_environment IS NULL AND target_account_id IS NULL AND target_connection_generation IS NULL)"
    " OR (target_connection_id IS NOT NULL AND target_environment IN ('simulated', 'live')"
    " AND target_account_id IS NOT NULL AND target_connection_generation >= 1)"
)


def _target_cols() -> list[sa.Column]:
    return [sa.Column('target_environment', sa.String(length=20), nullable=True),
            sa.Column('target_account_id', sa.Text(), nullable=True),
            sa.Column('target_connection_generation', sa.Integer(), nullable=True)]


def upgrade() -> None:
    # --- import previews / assets / batches / records -------------------------------------------
    op.create_table(
        'import_previews',
        sa.Column('id', sa.UUID(), server_default=sa.text('gen_random_uuid()'), nullable=False),
        sa.Column('client_id', sa.UUID(), nullable=False),
        sa.Column('created_by_user_id', sa.UUID(), nullable=False),
        sa.Column('status', sa.String(length=12), server_default='OPEN', nullable=False),
        sa.Column('file_name', sa.String(length=255), nullable=True),
        sa.Column('file_sha256', sa.String(length=64), nullable=False),
        sa.Column('file_bytes', sa.Integer(), nullable=False),
        sa.Column('selection', postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column('content_hash', sa.String(length=64), nullable=False),
        sa.Column('row_count', sa.Integer(), nullable=False),
        sa.Column('valid_count', sa.Integer(), nullable=False),
        sa.Column('error_count', sa.Integer(), nullable=False),
        sa.Column('warning_count', sa.Integer(), nullable=False),
        sa.Column('can_commit', sa.Boolean(), nullable=False),
        sa.Column('target_connection_id', sa.UUID(), nullable=False),
        sa.Column('target_environment', sa.String(length=20), nullable=False),
        sa.Column('target_account_id', sa.Text(), nullable=False),
        sa.Column('target_connection_generation', sa.Integer(), nullable=False),
        sa.Column('target_handle', sa.Text(), nullable=True),
        sa.Column('requires_approval', sa.Boolean(), nullable=False),
        sa.Column('actor_role', sa.String(length=20), nullable=False),
        sa.Column('versions', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column('rows', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('expires_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('committed_batch_id', sa.UUID(), nullable=True),
        sa.Column('closed_at', sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("status IN ('COMMITTED', 'EXPIRED', 'OPEN', 'SUPERSEDED')",
                           name=op.f('ck_import_previews_status_valid')),
        sa.CheckConstraint("target_environment IN ('simulated', 'live')",
                           name=op.f('ck_import_previews_target_environment_valid')),
        sa.CheckConstraint('row_count >= 0 AND valid_count >= 0 AND error_count >= 0 AND warning_count >= 0',
                           name=op.f('ck_import_previews_counts_valid')),
        sa.ForeignKeyConstraint(['client_id'], ['client_accounts.id'], ondelete='CASCADE',
                                name=op.f('fk_import_previews_client_id_client_accounts')),
        sa.ForeignKeyConstraint(['created_by_user_id'], ['users.id'],
                                name=op.f('fk_import_previews_created_by_user_id_users')),
        sa.ForeignKeyConstraint(['target_connection_id', 'client_id'],
                                ['instagram_connections.id', 'instagram_connections.client_id'],
                                name='fk_import_previews_target_connection'),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_import_previews')),
        sa.UniqueConstraint('id', 'client_id', name='uq_import_previews_id_client_id'),
    )
    op.create_index('ix_import_previews_client_created', 'import_previews',
                    ['client_id', sa.text('created_at DESC')], unique=False)
    op.create_index('ix_import_previews_open_expiry', 'import_previews', ['expires_at'], unique=False,
                    postgresql_where=sa.text("status = 'OPEN'"))

    op.create_table(
        'import_preview_assets',
        sa.Column('preview_id', sa.UUID(), nullable=False),
        sa.Column('asset_id', sa.UUID(), nullable=False),
        sa.Column('client_id', sa.UUID(), nullable=False),
        sa.Column('sha256', sa.String(length=64), nullable=False),
        sa.CheckConstraint('char_length(sha256) = 64', name=op.f('ck_import_preview_assets_sha256_len')),
        sa.ForeignKeyConstraint(['preview_id', 'client_id'], ['import_previews.id', 'import_previews.client_id'],
                                name='fk_import_preview_assets_preview', ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['asset_id', 'client_id'], ['upload_assets.id', 'upload_assets.client_id'],
                                name='fk_import_preview_assets_asset'),
        sa.PrimaryKeyConstraint('preview_id', 'asset_id', name=op.f('pk_import_preview_assets')),
    )
    op.create_index('ix_import_preview_assets_asset', 'import_preview_assets', ['asset_id'], unique=False)

    op.create_table(
        'import_batches',
        sa.Column('id', sa.UUID(), server_default=sa.text('gen_random_uuid()'), nullable=False),
        sa.Column('client_id', sa.UUID(), nullable=False),
        sa.Column('preview_id', sa.UUID(), nullable=False),
        sa.Column('created_by_user_id', sa.UUID(), nullable=False),
        sa.Column('idempotency_key', sa.String(length=128), nullable=False),
        sa.Column('request_hash', sa.String(length=64), nullable=False),
        sa.Column('content_hash', sa.String(length=64), nullable=False),
        sa.Column('file_name', sa.String(length=255), nullable=True),
        sa.Column('file_sha256', sa.String(length=64), nullable=False),
        sa.Column('target_connection_id', sa.UUID(), nullable=False),
        sa.Column('target_environment', sa.String(length=20), nullable=False),
        sa.Column('target_account_id', sa.Text(), nullable=False),
        sa.Column('target_connection_generation', sa.Integer(), nullable=False),
        sa.Column('requires_approval', sa.Boolean(), nullable=False),
        sa.Column('row_count', sa.Integer(), nullable=False),
        sa.Column('created_count', sa.Integer(), nullable=False),
        sa.Column('unchanged_count', sa.Integer(), nullable=False),
        sa.Column('kept_count', sa.Integer(), nullable=False),
        sa.Column('committed_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.CheckConstraint('row_count = created_count + unchanged_count + kept_count',
                           name=op.f('ck_import_batches_counts_add_up')),
        sa.ForeignKeyConstraint(['client_id'], ['client_accounts.id'], ondelete='CASCADE',
                                name=op.f('fk_import_batches_client_id_client_accounts')),
        sa.ForeignKeyConstraint(['created_by_user_id'], ['users.id'],
                                name=op.f('fk_import_batches_created_by_user_id_users')),
        sa.ForeignKeyConstraint(['preview_id', 'client_id'], ['import_previews.id', 'import_previews.client_id'],
                                name='fk_import_batches_preview'),
        sa.ForeignKeyConstraint(['target_connection_id', 'client_id'],
                                ['instagram_connections.id', 'instagram_connections.client_id'],
                                name='fk_import_batches_target_connection'),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_import_batches')),
        sa.UniqueConstraint('id', 'client_id', name='uq_import_batches_id_client_id'),
        sa.UniqueConstraint('client_id', 'idempotency_key', name='uq_import_batches_client_id_idempotency_key'),
    )
    op.create_index('ix_import_batches_client_committed', 'import_batches',
                    ['client_id', sa.text('committed_at DESC')], unique=False)

    # --- posts and revisions --------------------------------------------------------------------
    for col in [sa.Column('scheduled_revision_no', sa.Integer(), nullable=True), *_target_cols(),
                sa.Column('approved_generation', sa.Integer(), nullable=True),
                sa.Column('external_id', sa.String(length=100), nullable=True),
                sa.Column('import_batch_id', sa.UUID(), nullable=True),
                sa.Column('import_content_hash', sa.String(length=64), nullable=True),
                sa.Column('imported_revision_no', sa.Integer(), nullable=True)]:
        op.add_column('scheduled_posts', col)
    op.create_foreign_key('fk_scheduled_posts_import_batch', 'scheduled_posts', 'import_batches',
                          ['import_batch_id', 'client_id'], ['id', 'client_id'])
    op.create_check_constraint(op.f('ck_scheduled_posts_target_identity_complete'), 'scheduled_posts', TARGET_OK)
    op.create_check_constraint(op.f('ck_scheduled_posts_external_id_has_target'), 'scheduled_posts',
                               'external_id IS NULL OR target_account_id IS NOT NULL')
    op.create_check_constraint(op.f('ck_scheduled_posts_approval_binds_revision'), 'scheduled_posts',
                               'approved_generation IS NULL OR approved_revision_no IS NOT NULL')
    op.create_index('uq_scheduled_posts_external_id', 'scheduled_posts',
                    ['client_id', 'target_environment', 'target_account_id', 'external_id'], unique=True,
                    postgresql_where=sa.text('external_id IS NOT NULL'))

    for col in [*_target_cols(), sa.Column('profile_version', sa.String(length=40), nullable=True)]:
        op.add_column('post_revisions', col)
    op.create_check_constraint(op.f('ck_post_revisions_target_identity_complete'), 'post_revisions', TARGET_OK)

    op.create_table(
        'import_records',
        sa.Column('id', sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column('client_id', sa.UUID(), nullable=False),
        sa.Column('batch_id', sa.UUID(), nullable=False),
        sa.Column('row_no', sa.Integer(), nullable=False),
        sa.Column('external_id', sa.String(length=100), nullable=False),
        sa.Column('outcome', sa.String(length=16), nullable=False),
        sa.Column('post_id', sa.UUID(), nullable=False),
        sa.Column('revision_no', sa.Integer(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.CheckConstraint("outcome IN ('CREATED', 'KEPT_CANCELLED', 'KEPT_EDITED', 'UNCHANGED')",
                           name=op.f('ck_import_records_outcome_valid')),
        sa.CheckConstraint('row_no >= 1', name=op.f('ck_import_records_row_positive')),
        sa.ForeignKeyConstraint(['batch_id', 'client_id'], ['import_batches.id', 'import_batches.client_id'],
                                name='fk_import_records_batch'),
        sa.ForeignKeyConstraint(['post_id', 'client_id'], ['scheduled_posts.id', 'scheduled_posts.client_id'],
                                name='fk_import_records_post'),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_import_records')),
        sa.UniqueConstraint('batch_id', 'row_no', name='uq_import_records_batch_id_row_no'),
    )
    op.create_index('ix_import_records_post', 'import_records', ['post_id'], unique=False)

    # Receipts are append-only, like revisions and the audit log (function from 0001).
    for table in ('import_batches', 'import_records'):
        op.execute(f"CREATE TRIGGER trg_{table}_immutable BEFORE UPDATE OR DELETE ON {table} "
                   "FOR EACH ROW EXECUTE FUNCTION flipos_forbid_mutation()")


def downgrade() -> None:
    for table in ('import_batches', 'import_records'):
        op.execute(f"DROP TRIGGER IF EXISTS trg_{table}_immutable ON {table}")
    op.drop_index('ix_import_records_post', table_name='import_records')
    op.drop_table('import_records')

    op.drop_constraint(op.f('ck_post_revisions_target_identity_complete'), 'post_revisions', type_='check')
    for name in ('profile_version', 'target_connection_generation', 'target_account_id', 'target_environment'):
        op.drop_column('post_revisions', name)

    op.drop_index('uq_scheduled_posts_external_id', table_name='scheduled_posts',
                  postgresql_where=sa.text('external_id IS NOT NULL'))
    for ck in ('ck_scheduled_posts_approval_binds_revision', 'ck_scheduled_posts_external_id_has_target',
               'ck_scheduled_posts_target_identity_complete'):
        op.drop_constraint(op.f(ck), 'scheduled_posts', type_='check')
    op.drop_constraint('fk_scheduled_posts_import_batch', 'scheduled_posts', type_='foreignkey')
    for name in ('imported_revision_no', 'import_content_hash', 'import_batch_id', 'external_id',
                 'approved_generation', 'target_connection_generation', 'target_account_id', 'target_environment',
                 'scheduled_revision_no'):
        op.drop_column('scheduled_posts', name)

    op.drop_index('ix_import_batches_client_committed', table_name='import_batches')
    op.drop_table('import_batches')
    op.drop_index('ix_import_preview_assets_asset', table_name='import_preview_assets')
    op.drop_table('import_preview_assets')
    op.drop_index('ix_import_previews_open_expiry', table_name='import_previews',
                  postgresql_where=sa.text("status = 'OPEN'"))
    op.drop_index('ix_import_previews_client_created', table_name='import_previews')
    op.drop_table('import_previews')
