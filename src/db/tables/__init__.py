"""ORM table definitions, one module per writer.

Import row classes from their module (``db.tables.business`` …). Importing this package
registers every table on ``Base.metadata`` (used by ``create_schema`` and Alembic).
"""

from db.tables import agent, business, simulation, snapshots
from db.tables.base import Base

__all__ = ["Base", "agent", "business", "simulation", "snapshots"]
