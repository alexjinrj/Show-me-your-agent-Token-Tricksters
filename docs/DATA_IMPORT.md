# CSV dataset import contract

Business data enters the app one way only: **import a whole dataset** of 8 CSV files.
There is no row editing, no single-table replacement and no custom tables. The flow is
import → analyse; "what if" changes happen only inside a simulation, on a copy.

`CsvImporter.import_dataset(...)` (`src/db/ingest/importer.py`) is the single entry point:

```text
for each of the 8 files: inspect -> resolve fields -> validate all rows
if any file is invalid: stop, nothing is written
else, in ONE transaction: clear the business tables -> commit the 8 files in order
                          -> record the import in dataset_imports
                          (a cross-file problem, e.g. an order for an unknown SKU, rolls back all)
then: publish a new immutable DataSnapshot
```

The 8 files (`db/ingest/contract.py: DATASET_FILE_ORDER`): `customers`, `suppliers`, `items`,
`inventory`, `sales_orders`, `purchase_orders`, `resources`, `opening_balances`. Required and
optional columns per file are returned by `GET /api/v1/data/schemas`, and an empty template per
file by `GET /api/v1/data/tables/{id}/template`.

Single-table replacement may come later; it needs a reconciliation step (checking the new table
against the other 7), so it is deliberately not offered now.

## Time semantics

- Transactions keep their business time in the source: sales and purchase orders require
  timezone-aware `order_date` and `due_date`; resources require `effective_at`.
- Customer and supplier masters do not require a row-level timestamp.
- The SQL lineage column `business_timestamp` is internal metadata, not a customer or supplier
  business attribute. When a snapshot-style upload does not provide it, the importer uses the
  approved batch `default_business_timestamp`; otherwise commit time is used.
- The AdventureWorks demo takes its batch time from `SOURCE_MANIFEST.json/transform/target_as_of`.

## Field matching

Matching is deterministic:

1. Canonical names are normalized for case and punctuation. For example, `Customer Number`
   matches `customer_number`.
2. Semantic aliases are explicit. For example, an upload using `Customer ID` must provide
   `{"customer_number": "Customer ID"}`.
3. `data_origin` defaults to `source`, and `source_record_id` defaults to the one-based data-row
   number when they are not uploaded.
4. Extra columns are not imported and are listed in `ignored_columns`.

The mapping direction is always `canonical_field -> uploaded_column`. An optional LLM mapping
assistant may propose a mapping in the future, but its proposal must still pass the same
deterministic validation before anything reaches the business tables.

## Python example

```python
from db.ingest.contract import DATASET_FILE_ORDER
from db.ingest.importer import CsvImporter

importer = CsvImporter(engine, source_system="my-erp")
result = importer.import_dataset(
    {name: Path(f"export/{name}.csv") for name in DATASET_FILE_ORDER},
    field_mappings={
        "customers": {"customer_number": "Customer ID", "name": "Customer Label"},
    },
)
# {"imported": bool, "batch_id": ..., "files": {name: {valid, row_count, issues, ignored_columns}}}
```

## HTTP workflow

```text
POST /api/v1/data/import         {"files": {"customers": "<csv text>", ... all 8 ...},
                                  "data_origin": "source"}
POST /api/v1/data/import/demo    {"dataset": "adventureworks_demo" | "synthetic_sme" | "northwind_mini"}
```

Both endpoints return `{"result": {...per-file report...}, "snapshot": {...} | null}`. A missing or
unknown file name is a 422; an invalid file returns `imported: false` with the issues and changes
nothing.

Authorization: if the backend-only `BC_UPLOAD_TOKEN` environment variable is set, the request must
carry a matching `X-Upload-Token` header. If it is not set, imports are allowed only when the
server listens on localhost. Do not place this token in source code, `.env.example`, browser
storage or Git.

The `dataset_imports` row (dataset name, batch ID, row counts, time) is what the app shows as
the loaded dataset, also after a restart. On first start with an empty database the app imports
`BC_DEMO_DATA_DIR`; a database that already holds data is never re-seeded.

A successful import publishes a new snapshot; new page loads and new AI turns read it, while an AI
turn already running keeps the snapshot it started with.
