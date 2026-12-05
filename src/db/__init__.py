"""Everything that touches SQLite.

engine.py          connection, schema, migrations
tables/            ORM table definitions, one module per writer
ingest/            the write side for business tables: CSV import and UI table edits
snapshots.py       publish / read DataSnapshots (the read side)
simulation_store.py, agent_store.py   side records written by Scenario Lab and the AI

Import from the defining module, not from this package.
"""
