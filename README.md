# DS206 Group Project 2 — Group 1

This pipeline loads the Northwind workbook in `data/raw_data_source.xlsx` into the SQL Server warehouse `ORDER_DDS`. The workbook contains ten worksheets, 3,259 source rows, 830 orders, and 2,155 order lines. The fact grain is one row per order and product pair.

## Architecture

1. Docker Compose starts SQL Server 2022. The `db-init` service runs `dimensional_db_creation.sql`, `staging_raw_table_creation.sql`, and `dimensional_db_table_creation.sql` from `infrastructure_initiation/` in that order. The Python service waits for initialization to succeed.
2. The Python flow appends the workbook to raw staging, preserving the execution ID, Excel row number, and staging identity. Pydantic validates the staged rows before the dimension and fact tasks run.
3. Category and Employee use SCD1 with source deletes. Region and Shipper use SCD1 updates. Customer and Product use SCD2. Territory uses SCD3 with a previous description and source deletes. Supplier uses separate current and history tables with a common durable key.
4. `FactOrders` stores Customer and Product version and durable keys. Employee and Territory deletes cascade to related facts and triggers archive the deleted rows. Accepted order lines with unresolved references enter `fact_error`. The fact and fact-error tasks commit or roll back together.
5. Each run acquires a database application lock and uses one execution UUID in the audit tables and pipeline log.

## Docker setup and execution

Use Docker with Compose v2 and an x86-64 Docker host for SQL Server. Run the commands from the root of this repository.

Create a local `.env` file in the repository root with a strong password of your own. Set a different host port if 1433 is already in use.

```dotenv
MSSQL_SA_PASSWORD='ReplaceWithYourOwnStrongPassword'
SQL_SERVER_PORT=1433
```

```bash
docker compose --env-file .env -f docker/docker-compose.yml config --quiet
docker compose --env-file .env -f docker/docker-compose.yml run --rm --build pipeline --start_date=1996-01-01 --end_date=1998-12-31
```

Both dates are required in `YYYY-MM-DD` format. The fact date window includes both endpoints. On a clean database, this window produces 2,155 active fact rows and zero fact errors. An unchanged rerun adds a staging batch and audit run while leaving the warehouse rows unchanged. SQL Server data persists in the `mssql_data` volume. Python logs are available at `logs/logs_dimensional_data_pipeline.txt`.

## Local Python setup

Install Python 3.11 and Microsoft ODBC Driver 18 for SQL Server. Start SQL Server and run the three initialization scripts in the order above. To initialize through Compose:

```bash
docker compose --env-file .env -f docker/docker-compose.yml up -d sqlserver
docker compose --env-file .env -f docker/docker-compose.yml run --rm --no-deps db-init
```

The checked-in `sql_server_config.cfg` defaults to `localhost,1433`, login `sa`, and database `ORDER_DDS`. If you changed the published port, set that port in your local config. Use the same password you configured for SQL Server when setting `MSSQL_SA_PASSWORD` in your shell.

macOS or Linux:

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
export MSSQL_SA_PASSWORD='ReplaceWithYourOwnStrongPassword'
python main.py --start_date=1996-01-01 --end_date=1998-12-31
```

Windows PowerShell:

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
$env:MSSQL_SA_PASSWORD = 'ReplaceWithYourOwnStrongPassword'
.\.venv\Scripts\python.exe main.py --start_date=1996-01-01 --end_date=1998-12-31
```

## Data quality

- The loader checks for missing sheets, missing columns, and empty sheets before loading a batch.
- Missing, malformed, or duplicate natural keys are critical and halt the run. An order line uses the pair of order and product IDs as its natural key.
- Order-line quantity and unit price must be positive. Supplied discounts must be between 0 and 1. Territory IDs are text so leading zeros survive ingestion.
- Quarantined rows remain in raw staging and are excluded from downstream processing. The audit schema preserves the source row and field-level reason.
- Valid order lines with unresolved dimension references are recorded in `fact_error`. Repairing a reference lets the line move into `FactOrders` on a later run.

## Audit schema

| Table | Contents |
| --- | --- |
| `audit.pipeline_runs` | Execution UUID, requested dates, timestamps, status, and error message. |
| `audit.task_logs` | Task status, source and target, timestamps, and counts for rows read, inserted, updated, deleted, and quarantined. |
| `audit.staging_issues` | Execution UUID, source table, staging row identity, field, severity, reason, and original value where available. |

Run these queries in `ORDER_DDS` to inspect the latest execution:

```sql
DECLARE @execution_id UNIQUEIDENTIFIER =
    (SELECT TOP (1) execution_id FROM audit.pipeline_runs ORDER BY started_at DESC);

SELECT * FROM audit.pipeline_runs WHERE execution_id = @execution_id;
SELECT * FROM audit.task_logs WHERE execution_id = @execution_id ORDER BY task_log_id;
SELECT * FROM audit.staging_issues WHERE execution_id = @execution_id ORDER BY staging_issue_id;
```

Use `tests/verify_staging.sql` in a SQL client to check the ten raw staging tables and their row counts.

## Tests

From the configured Python environment, run unit tests and list integration scenarios:

```bash
python -m pytest -q -m "not integration"
python -m pytest --collect-only -q -m integration
```

Run each live scenario on its own fresh SQL Server volume. This example runs the full-workbook and unchanged-rerun test. For another scenario, change the value passed to `-k` and use a new Compose project name in all four commands. Compose `down` retains the volume.

```bash
docker compose --env-file .env -f docker/docker-compose.yml -p ds206-it-workbook up -d sqlserver
docker compose --env-file .env -f docker/docker-compose.yml -p ds206-it-workbook run --rm --no-deps db-init
docker compose --env-file .env -f docker/docker-compose.yml -p ds206-it-workbook run --rm --no-deps --build --entrypoint python pipeline -m pytest -q -m integration --ds206-disposable-db -k test_workbook_load_and_rerun -p no:cacheprovider
docker compose --env-file .env -f docker/docker-compose.yml -p ds206-it-workbook down
```

The integration suites check the full workbook and rerun, quarantine, error repair, SCD1–3 changes, Supplier current/history, Employee and Territory cascade and archive behavior, date-window isolation, and rollback of the fact/error transaction.

## Power BI dashboard (bonus)

File: `dashboard/group1_dashboard.pbix`

**Source:** the dimensional database produced by this pipeline (not the source Excel file).
- Server: `127.0.0.1,1433` (the Docker SQL Server container)
- Database: `ORDER_DDS`
- Tables: `FactOrders`, `DimCustomers`, `DimProducts`, `DimCategories`, `DimEmployees`, `DimShippers`, `DimSuppliers_Current`, `DimTerritories`, `DimRegion` (no Power Query transformations)
- Authentication: SQL Server login `sa`, password = your local `MSSQL_SA_PASSWORD` from `.env` (never stored in the repo)

**To refresh:** run the pipeline (`./run_pipeline.sh`), keep the `sqlserver` container running, open the `.pbix`, then Home → Refresh. If prompted, enter credentials under Database authentication.

**Model notes**
- `FactOrders` → `DimCustomers` / `DimProducts` join on `*_TABLE_SK` (SCD2 "as was" version at order time); `*_DURABLE_SK` is also stored on the fact for "as is" / lifetime analysis (e.g. `Customer Count` uses the customer durable key so versions are not double-counted).
- `DimDate` is a DAX calendar table (1996–1998, `DateKey` = YYYYMMDD) marked as the date table and related to `FactOrders[OrderDate]`.
- `Total Freight` is summed once per order because freight is stored at order level but repeated on each order line.

**Pages:** *Sales Overview* (sales trend vs prior year, category, time-intelligence table, top 10 countries) and *Operations* (freight by shipper, orders by region, employee performance, discounted/bulk sales). Each page has two slicers and a Reset All Slicers button; right-click a category on page 1 → Drill through → Operations.