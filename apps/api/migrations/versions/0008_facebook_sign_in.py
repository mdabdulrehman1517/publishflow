"""Facebook sign-in and workspace invites

Revision ID: 0008
Revises: 0007

Additive. ``users.facebook_user_id`` links a person's Facebook identity (an id that is specific to our Meta app) to
their PublishFlow account; it stays NULL until they link it or accept an invite. ``workspace_invites`` holds one-time
invites; only a digest of the link's token is stored. No existing row changes.

Rollback (``alembic downgrade 0007``): refused, changing nothing, while an account can only sign in with Facebook.
"""
import sqlalchemy as sa
from alembic import op

revision = '0008'
down_revision = '0007'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column('users', sa.Column('facebook_user_id', sa.String(length=40), nullable=True))
    op.create_unique_constraint('uq_users_facebook_user_id', 'users', ['facebook_user_id'])
    op.create_table(
        'workspace_invites',
        sa.Column('id', sa.UUID(), server_default=sa.text('gen_random_uuid()'), nullable=False),
        sa.Column('client_id', sa.UUID(), nullable=False),
        sa.Column('email', sa.String(length=320), nullable=False),
        sa.Column('role', sa.String(length=20), nullable=False),
        sa.Column('token_hash', sa.String(length=64), nullable=False),
        sa.Column('invited_by_user_id', sa.UUID(), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('expires_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('accepted_at', sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("role IN ('admin', 'approver', 'editor', 'viewer')",
                           name=op.f('ck_workspace_invites_role_valid')),
        sa.CheckConstraint('email = lower(email)', name=op.f('ck_workspace_invites_email_lowercase')),
        sa.ForeignKeyConstraint(['client_id'], ['client_accounts.id'], ondelete='CASCADE',
                                name=op.f('fk_workspace_invites_client_id_client_accounts')),
        sa.ForeignKeyConstraint(['invited_by_user_id'], ['users.id'], ondelete='SET NULL',
                                name=op.f('fk_workspace_invites_invited_by_user_id_users')),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_workspace_invites')),
        sa.UniqueConstraint('token_hash', name='uq_workspace_invites_token_hash'),
    )
    op.create_index('ix_workspace_invites_client_id', 'workspace_invites', ['client_id'])


def downgrade() -> None:
    n = op.get_bind().scalar(sa.text("SELECT count(*) FROM users WHERE auth_issuer = 'facebook'"))
    if n:
        raise RuntimeError(f"downgrade refused: {n} account(s) can only sign in with Facebook")
    op.drop_index('ix_workspace_invites_client_id', table_name='workspace_invites')
    op.drop_table('workspace_invites')
    op.drop_constraint('uq_users_facebook_user_id', 'users', type_='unique')
    op.drop_column('users', 'facebook_user_id')
