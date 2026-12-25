from alembic import context
from sqlalchemy import create_engine

from taskflow.config import Settings
from taskflow.db.models import Base

# Offline (--sql) mode is not supported.
engine = create_engine(Settings().database_url.get_secret_value())
with engine.connect() as connection:
    context.configure(connection=connection, target_metadata=Base.metadata)
    with context.begin_transaction():
        context.run_migrations()
engine.dispose()
