"""Establish the Alembic baseline in the provisioned FRA schema."""

revision = "0001_p0_baseline"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Track the baseline in Alembic's version table."""


def downgrade() -> None:
    """Clear the baseline revision through Alembic."""
