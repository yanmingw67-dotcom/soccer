import logging

from alembic import context
from sqlalchemy.exc import SQLAlchemyError

from backend.app.config.logging import configure_logging
from backend.app.config.settings import Settings
from backend.app.db.connection import build_engine

settings = Settings()
configure_logging(settings.log_level)

if context.is_offline_mode():
    context.configure(dialect_name="postgresql", version_table_schema="fra")
    with context.begin_transaction():
        context.run_migrations()
else:
    logger = logging.getLogger(__name__)
    logger.info("migration_running")
    engine = build_engine(settings)
    try:
        with engine.connect() as connection:
            context.configure(connection=connection, version_table_schema="fra")
            with context.begin_transaction():
                context.run_migrations()
    except SQLAlchemyError:
        logger.error("database_unavailable")
        raise RuntimeError("Database migration or inspection failed") from None
    finally:
        engine.dispose()
