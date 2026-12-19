"""media_uploads: upload attempts, verification queue, verified asset metadata

Revision ID: 0003
Revises: 0002

Additive only. ``upload_assets`` keeps every existing row and column; the new columns are nullable (or
defaulted: ``status`` READY, ``notes`` []) so pre-0003 rows stay valid. Two new tables:
``media_uploads`` (one upload attempt, client-scoped, with quota reservation) and ``media_jobs``
(database-backed verification queue with expiring leases). ``media_uploads.asset_id`` and
``upload_assets.upload_id`` reference each other through composite (id, client_id) keys, so the
asset FK is added after both tables exist. Drafts, revisions, post_media_items, connections and
memberships are not touched.

Rollback (``alembic downgrade 0002``): drops media_jobs and media_uploads (upload attempts and queued
verification are DELETED; verified assets stay as rows) and the new upload_assets columns (verified
metadata such as dimensions and codecs is lost, bytes on storage are not deleted). Prefer forward
recovery: add revision 0004 instead of editing this one.
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = '0003'
down_revision = '0002'
branch_labels = None
depends_on = None

UPLOAD_STATUSES = "'CANCELLED', 'EXPIRED', 'FAILED', 'ISSUED', 'READY', 'RECEIVED', 'REJECTED', 'VERIFYING'"
OPEN = "'ISSUED', 'RECEIVED', 'VERIFYING'"


def upgrade() -> None:
    op.create_table(
        'media_uploads',
        sa.Column('id', sa.UUID(), server_default=sa.text('gen_random_uuid()'), nullable=False),
        sa.Column('client_id', sa.UUID(), nullable=False),
        sa.Column('created_by_user_id', sa.UUID(), nullable=False),
        sa.Column('purpose', sa.String(length=16), nullable=False),
        sa.Column('declared_content_type', sa.String(length=100), nullable=False),
        sa.Column('declared_size', sa.BigInteger(), nullable=False),
        sa.Column('display_filename', sa.String(length=255), nullable=True),
        sa.Column('staging_key', sa.Text(), nullable=False),
        sa.Column('status', sa.String(length=12), server_default='ISSUED', nullable=False),
        sa.Column('error_code', sa.String(length=48), nullable=True),
        sa.Column('generation', sa.Integer(), server_default='1', nullable=False),
        sa.Column('replaces_upload_id', sa.UUID(), nullable=True),
        sa.Column('expires_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('completed_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('snapshot_key', sa.Text(), nullable=True),
        sa.Column('snapshot_size', sa.BigInteger(), nullable=True),
        sa.Column('asset_id', sa.UUID(), nullable=True),
        sa.Column('reserved_bytes', sa.BigInteger(), nullable=False),
        sa.Column('quota_released_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('finished_at', sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(f"status IN ({UPLOAD_STATUSES})", name=op.f('ck_media_uploads_status_valid')),
        sa.CheckConstraint("purpose IN ('CAROUSEL', 'FEED_IMAGE', 'REEL', 'STORY')",
                           name=op.f('ck_media_uploads_purpose_valid')),
        sa.CheckConstraint('declared_size > 0 AND reserved_bytes >= 0 AND generation >= 1',
                           name=op.f('ck_media_uploads_counters_valid')),
        sa.CheckConstraint("(status = 'READY') = (asset_id IS NOT NULL)", name=op.f('ck_media_uploads_ready_has_asset')),
        sa.CheckConstraint("status NOT IN ('RECEIVED', 'VERIFYING', 'READY') OR snapshot_key IS NOT NULL",
                           name=op.f('ck_media_uploads_received_has_snapshot')),
        sa.CheckConstraint(f"status IN ({OPEN}) OR quota_released_at IS NOT NULL",
                           name=op.f('ck_media_uploads_closed_releases_quota')),
        sa.ForeignKeyConstraint(['client_id'], ['client_accounts.id'], name=op.f('fk_media_uploads_client_id_client_accounts'),
                                ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['created_by_user_id'], ['users.id'], name=op.f('fk_media_uploads_created_by_user_id_users')),
        sa.ForeignKeyConstraint(['replaces_upload_id', 'client_id'], ['media_uploads.id', 'media_uploads.client_id'],
                                name='fk_media_uploads_replaces'),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_media_uploads')),
        sa.UniqueConstraint('id', 'client_id', name='uq_media_uploads_id_client_id'),
        sa.UniqueConstraint('staging_key', name='uq_media_uploads_staging_key'),
        sa.UniqueConstraint('snapshot_key', name='uq_media_uploads_snapshot_key'),
        sa.UniqueConstraint('asset_id', name='uq_media_uploads_asset_id'),
    )
    op.create_index('ix_media_uploads_client_open', 'media_uploads', ['client_id'], unique=False,
                    postgresql_where=sa.text(f"status IN ({OPEN})"))
    op.create_index('ix_media_uploads_expiry', 'media_uploads', ['expires_at'], unique=False,
                    postgresql_where=sa.text("status = 'ISSUED'"))

    # --- upload_assets: verified metadata (nullable so existing rows stay valid) ---
    op.add_column('upload_assets', sa.Column('upload_id', sa.UUID(), nullable=True))
    op.add_column('upload_assets', sa.Column('status', sa.String(length=10), server_default='READY', nullable=False))
    op.add_column('upload_assets', sa.Column('display_filename', sa.String(length=255), nullable=True))
    op.add_column('upload_assets', sa.Column('width', sa.Integer(), nullable=True))
    op.add_column('upload_assets', sa.Column('height', sa.Integer(), nullable=True))
    op.add_column('upload_assets', sa.Column('rotation', sa.SmallInteger(), nullable=True))
    op.add_column('upload_assets', sa.Column('duration_ms', sa.Integer(), nullable=True))
    op.add_column('upload_assets', sa.Column('container', sa.String(length=40), nullable=True))
    op.add_column('upload_assets', sa.Column('video_codec', sa.String(length=40), nullable=True))
    op.add_column('upload_assets', sa.Column('audio_codec', sa.String(length=40), nullable=True))
    op.add_column('upload_assets', sa.Column('frame_rate_milli', sa.Integer(), nullable=True))
    op.add_column('upload_assets', sa.Column('bit_rate', sa.BigInteger(), nullable=True))
    op.add_column('upload_assets', sa.Column('profile_version', sa.String(length=40), nullable=True))
    op.add_column('upload_assets', sa.Column('validator_version', sa.String(length=40), nullable=True))
    op.add_column('upload_assets', sa.Column('converted_from', sa.String(length=100), nullable=True))
    op.add_column('upload_assets', sa.Column('source_sha256', sa.String(length=64), nullable=True))
    op.add_column('upload_assets', sa.Column('notes', postgresql.JSONB(astext_type=sa.Text()),
                                             server_default=sa.text("'[]'::jsonb"), nullable=False))
    op.add_column('upload_assets', sa.Column('purged_at', sa.DateTime(timezone=True), nullable=True))
    op.create_unique_constraint('uq_upload_assets_upload_id', 'upload_assets', ['upload_id'])
    op.create_foreign_key('fk_upload_assets_upload', 'upload_assets', 'media_uploads',
                          ['upload_id', 'client_id'], ['id', 'client_id'])
    op.create_check_constraint(op.f('ck_upload_assets_status_valid'), 'upload_assets', "status IN ('PURGED', 'READY')")
    op.create_check_constraint(op.f('ck_upload_assets_purge_consistent'), 'upload_assets',
                               "(status = 'PURGED') = (purged_at IS NOT NULL)")
    op.create_check_constraint(op.f('ck_upload_assets_dimensions_valid'), 'upload_assets',
                               "(width IS NULL) = (height IS NULL) AND (width IS NULL OR (width > 0 AND height > 0))")
    op.create_check_constraint(op.f('ck_upload_assets_rotation_valid'), 'upload_assets',
                               'rotation IS NULL OR rotation IN (0, 90, 180, 270)')
    op.create_check_constraint(op.f('ck_upload_assets_duration_positive'), 'upload_assets',
                               'duration_ms IS NULL OR duration_ms > 0')
    op.create_index('ix_upload_assets_client_created', 'upload_assets', ['client_id', sa.text('created_at DESC')],
                    unique=False)

    # circular composite FK, added once both tables exist
    op.create_foreign_key('fk_media_uploads_asset', 'media_uploads', 'upload_assets',
                          ['asset_id', 'client_id'], ['id', 'client_id'])

    op.create_table(
        'media_jobs',
        sa.Column('id', sa.UUID(), server_default=sa.text('gen_random_uuid()'), nullable=False),
        sa.Column('client_id', sa.UUID(), nullable=False),
        sa.Column('upload_id', sa.UUID(), nullable=False),
        sa.Column('kind', sa.String(length=16), server_default='verify', nullable=False),
        sa.Column('status', sa.String(length=10), server_default='QUEUED', nullable=False),
        sa.Column('attempts', sa.SmallInteger(), server_default='0', nullable=False),
        sa.Column('max_attempts', sa.SmallInteger(), server_default='3', nullable=False),
        sa.Column('run_after', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('lease_owner', sa.String(length=80), nullable=True),
        sa.Column('lease_token', sa.UUID(), nullable=True),
        sa.Column('lease_expires_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('last_error_code', sa.String(length=48), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('finished_at', sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("status IN ('DONE', 'FAILED', 'QUEUED', 'RUNNING')", name=op.f('ck_media_jobs_status_valid')),
        sa.CheckConstraint("kind IN ('verify')", name=op.f('ck_media_jobs_kind_valid')),
        sa.CheckConstraint('attempts >= 0 AND max_attempts >= 1', name=op.f('ck_media_jobs_attempts_valid')),
        sa.CheckConstraint("status <> 'RUNNING' OR (lease_token IS NOT NULL AND lease_expires_at IS NOT NULL)",
                           name=op.f('ck_media_jobs_running_has_lease')),
        sa.ForeignKeyConstraint(['upload_id', 'client_id'], ['media_uploads.id', 'media_uploads.client_id'],
                                name='fk_media_jobs_upload', ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_media_jobs')),
        sa.UniqueConstraint('upload_id', 'kind', name='uq_media_jobs_upload_kind'),
    )
    op.create_index('ix_media_jobs_ready', 'media_jobs', ['run_after'], unique=False,
                    postgresql_where=sa.text("status = 'QUEUED'"))
    op.create_index('ix_media_jobs_lease', 'media_jobs', ['lease_expires_at'], unique=False,
                    postgresql_where=sa.text("status = 'RUNNING'"))


def downgrade() -> None:
    op.drop_index('ix_media_jobs_lease', table_name='media_jobs', postgresql_where=sa.text("status = 'RUNNING'"))
    op.drop_index('ix_media_jobs_ready', table_name='media_jobs', postgresql_where=sa.text("status = 'QUEUED'"))
    op.drop_table('media_jobs')
    op.drop_constraint('fk_media_uploads_asset', 'media_uploads', type_='foreignkey')
    op.drop_index('ix_upload_assets_client_created', table_name='upload_assets')
    for ck in ('duration_positive', 'rotation_valid', 'dimensions_valid', 'purge_consistent', 'status_valid'):
        op.drop_constraint(op.f(f'ck_upload_assets_{ck}'), 'upload_assets', type_='check')
    op.drop_constraint('fk_upload_assets_upload', 'upload_assets', type_='foreignkey')
    op.drop_constraint('uq_upload_assets_upload_id', 'upload_assets', type_='unique')
    for col in ('purged_at', 'notes', 'source_sha256', 'converted_from', 'validator_version', 'profile_version',
                'bit_rate', 'frame_rate_milli', 'audio_codec', 'video_codec', 'container', 'duration_ms',
                'rotation', 'height', 'width', 'display_filename', 'status', 'upload_id'):
        op.drop_column('upload_assets', col)
    op.drop_index('ix_media_uploads_expiry', table_name='media_uploads')
    op.drop_index('ix_media_uploads_client_open', table_name='media_uploads')
    op.drop_table('media_uploads')
