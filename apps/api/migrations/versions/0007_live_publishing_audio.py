"""live publishing mode, uploaded music, audio renders, audio configuration on revisions

Revision ID: 0007
Revises: 0006

Additive. No existing row changes value, and nothing is authorized, scheduled or published by it:
- ``scheduled_posts.publish_mode`` and ``dispatch_executions.mode`` may also be ``live``. A post only gets a mode
  when the dispatcher prepares it, so existing posts are never authorized for Instagram retroactively. Every
  barrier, intent and evidence rule of 0006 applies to live posts unchanged.
- ``account_type`` may be ``PROFESSIONAL``: the Facebook Login API says an account is professional, not whether it
  is Business or Creator, and nothing is guessed.
- ``upload_assets.kind`` / ``media_uploads.purpose`` may be ``AUDIO`` (music library uploads).
- ``post_revisions.audio``: the exact audio choice, immutable with the revision (NULL for all old revisions).
- New tables ``audio_tracks`` (music library with the rights confirmation) and ``media_renders`` (durable FFmpeg
  work; a finished render points at a NEW immutable asset, never at an overwritten original).

Rollback (``alembic downgrade 0006``): refused, changing nothing, while any row uses the new values.
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = '0007'
down_revision = '0006'
branch_labels = None
depends_on = None

TS = dict(server_default=sa.text('now()'), nullable=False)
# (table, constraint suffix, old expression, new expression)
CHECKS = (
    ('scheduled_posts', 'publish_mode_valid', "publish_mode IS NULL OR publish_mode = 'simulated'",
     "publish_mode IS NULL OR publish_mode IN ('live', 'simulated')"),
    ('upload_assets', 'kind_valid', "kind IN ('IMAGE', 'VIDEO')", "kind IN ('AUDIO', 'IMAGE', 'VIDEO')"),
    ('media_uploads', 'purpose_valid', "purpose IN ('CAROUSEL', 'FEED_IMAGE', 'REEL', 'STORY')",
     "purpose IN ('AUDIO', 'CAROUSEL', 'FEED_IMAGE', 'REEL', 'STORY')"),
    ('instagram_connections', 'account_type_valid', "account_type IS NULL OR account_type IN ('BUSINESS', 'CREATOR')",
     "account_type IS NULL OR account_type IN ('BUSINESS', 'CREATOR', 'PROFESSIONAL')"),
)


def _check(table: str, name: str, expr: str) -> None:
    op.drop_constraint(op.f(f'ck_{table}_{name}'), table, type_='check')
    op.create_check_constraint(op.f(f'ck_{table}_{name}'), table, expr)


def upgrade() -> None:
    for table, name, _old, new in CHECKS:
        _check(table, name, new)
    op.drop_constraint(op.f('ck_dispatch_executions_mode_simulated_only'), 'dispatch_executions', type_='check')
    op.create_check_constraint(op.f('ck_dispatch_executions_mode_valid'), 'dispatch_executions',
                               "mode IN ('live', 'simulated')")
    op.add_column('post_revisions', sa.Column('audio', postgresql.JSONB(astext_type=sa.Text()), nullable=True))

    op.create_table(
        'audio_tracks',
        sa.Column('id', sa.UUID(), server_default=sa.text('gen_random_uuid()'), nullable=False),
        sa.Column('client_id', sa.UUID(), nullable=False),
        sa.Column('asset_id', sa.UUID(), nullable=False),
        sa.Column('title', sa.String(length=200), nullable=False),
        sa.Column('artist', sa.String(length=200), nullable=True),
        sa.Column('rights_basis', sa.String(length=20), nullable=False),
        sa.Column('rights_note', sa.String(length=500), nullable=True),
        sa.Column('rights_confirmed_by_user_id', sa.UUID(), nullable=False),
        sa.Column('rights_confirmed_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), **TS),
        sa.Column('archived_at', sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("rights_basis IN ('licensed', 'owned', 'royalty_free')",
                           name=op.f('ck_audio_tracks_rights_basis_valid')),
        sa.ForeignKeyConstraint(['client_id'], ['client_accounts.id'], ondelete='CASCADE',
                                name=op.f('fk_audio_tracks_client_id_client_accounts')),
        sa.ForeignKeyConstraint(['asset_id', 'client_id'], ['upload_assets.id', 'upload_assets.client_id'],
                                name='fk_audio_tracks_asset'),
        sa.ForeignKeyConstraint(['rights_confirmed_by_user_id'], ['users.id'],
                                name=op.f('fk_audio_tracks_rights_confirmed_by_user_id_users')),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_audio_tracks')),
        sa.UniqueConstraint('asset_id', name='uq_audio_tracks_asset_id'),
        sa.UniqueConstraint('id', 'client_id', name='uq_audio_tracks_id_client_id'),
    )
    op.create_index('ix_audio_tracks_client', 'audio_tracks', ['client_id', sa.text('created_at DESC')])

    op.create_table(
        'media_renders',
        sa.Column('id', sa.UUID(), server_default=sa.text('gen_random_uuid()'), nullable=False),
        sa.Column('client_id', sa.UUID(), nullable=False),
        sa.Column('post_id', sa.UUID(), nullable=False),
        sa.Column('kind', sa.String(length=12), nullable=False),
        sa.Column('source_asset_id', sa.UUID(), nullable=False),
        sa.Column('audio_asset_id', sa.UUID(), nullable=True),
        sa.Column('config', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column('config_hash', sa.String(length=64), nullable=False),
        sa.Column('status', sa.String(length=10), server_default='QUEUED', nullable=False),
        sa.Column('error_code', sa.String(length=48), nullable=True),
        sa.Column('attempts', sa.SmallInteger(), server_default='0', nullable=False),
        sa.Column('max_attempts', sa.SmallInteger(), server_default='3', nullable=False),
        sa.Column('run_after', sa.DateTime(timezone=True), **TS),
        sa.Column('lease_owner', sa.String(length=80), nullable=True),
        sa.Column('lease_token', sa.UUID(), nullable=True),
        sa.Column('lease_expires_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('output_asset_id', sa.UUID(), nullable=True),
        sa.Column('created_by_user_id', sa.UUID(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), **TS),
        sa.Column('updated_at', sa.DateTime(timezone=True), **TS),
        sa.Column('finished_at', sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("kind IN ('IMAGE_REEL', 'VIDEO_MIX')", name=op.f('ck_media_renders_kind_valid')),
        sa.CheckConstraint("status IN ('DONE', 'FAILED', 'QUEUED', 'RUNNING')", name=op.f('ck_media_renders_status_valid')),
        sa.CheckConstraint("(status = 'DONE') = (output_asset_id IS NOT NULL)",
                           name=op.f('ck_media_renders_done_has_output')),
        sa.CheckConstraint("status <> 'RUNNING' OR (lease_token IS NOT NULL AND lease_expires_at IS NOT NULL)",
                           name=op.f('ck_media_renders_running_has_lease')),
        sa.CheckConstraint("kind <> 'IMAGE_REEL' OR audio_asset_id IS NOT NULL",
                           name=op.f('ck_media_renders_image_reel_has_audio')),
        sa.CheckConstraint('attempts >= 0 AND max_attempts >= 1', name=op.f('ck_media_renders_attempts_valid')),
        sa.ForeignKeyConstraint(['post_id', 'client_id'], ['scheduled_posts.id', 'scheduled_posts.client_id'],
                                name='fk_media_renders_post'),
        sa.ForeignKeyConstraint(['source_asset_id', 'client_id'], ['upload_assets.id', 'upload_assets.client_id'],
                                name='fk_media_renders_source'),
        sa.ForeignKeyConstraint(['audio_asset_id', 'client_id'], ['upload_assets.id', 'upload_assets.client_id'],
                                name='fk_media_renders_audio'),
        sa.ForeignKeyConstraint(['output_asset_id', 'client_id'], ['upload_assets.id', 'upload_assets.client_id'],
                                name='fk_media_renders_output'),
        sa.ForeignKeyConstraint(['created_by_user_id'], ['users.id'],
                                name=op.f('fk_media_renders_created_by_user_id_users')),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_media_renders')),
        sa.UniqueConstraint('output_asset_id', name='uq_media_renders_output_asset_id'),
        sa.UniqueConstraint('id', 'client_id', name='uq_media_renders_id_client_id'),
    )
    op.create_index('ix_media_renders_ready', 'media_renders', ['run_after'],
                    postgresql_where=sa.text("status = 'QUEUED'"))
    op.create_index('ix_media_renders_post', 'media_renders', ['post_id', sa.text('created_at DESC')])


def downgrade() -> None:
    held = op.get_bind().execute(sa.text(
        "SELECT (SELECT count(*) FROM scheduled_posts WHERE publish_mode = 'live') "
        "+ (SELECT count(*) FROM dispatch_executions WHERE mode = 'live') "
        "+ (SELECT count(*) FROM upload_assets WHERE kind = 'AUDIO') "
        "+ (SELECT count(*) FROM media_uploads WHERE purpose = 'AUDIO') "
        "+ (SELECT count(*) FROM instagram_connections WHERE account_type = 'PROFESSIONAL') "
        "+ (SELECT count(*) FROM post_revisions WHERE audio IS NOT NULL) "
        "+ (SELECT count(*) FROM audio_tracks) + (SELECT count(*) FROM media_renders)")).scalar()
    if held:
        raise RuntimeError(f"downgrade to 0006 refused: {held} row(s) use live publishing or audio features that 0006 "
                           "cannot represent. Nothing was changed.")
    op.drop_index('ix_media_renders_post', table_name='media_renders')
    op.drop_index('ix_media_renders_ready', table_name='media_renders')
    op.drop_table('media_renders')
    op.drop_index('ix_audio_tracks_client', table_name='audio_tracks')
    op.drop_table('audio_tracks')
    op.drop_column('post_revisions', 'audio')
    op.drop_constraint(op.f('ck_dispatch_executions_mode_valid'), 'dispatch_executions', type_='check')
    op.create_check_constraint(op.f('ck_dispatch_executions_mode_simulated_only'), 'dispatch_executions',
                               "mode = 'simulated'")
    for table, name, old, _new in CHECKS:
        _check(table, name, old)
