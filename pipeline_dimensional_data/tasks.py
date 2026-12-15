"""Pipeline tasks: run registration, staging load, validation, dimensions and facts.

Public interface (shared contract, "Importable names"). Every public task returns
a dict with ``success: bool`` and, on failure, an ``error`` string:

    register_pipeline_run(execution_id, start_date, end_date)
    complete_pipeline_run(execution_id, status, error_message=None)
    load_staging(execution_id)                  -> rows_loaded
    validate_staging(execution_id)              -> rows_valid, rows_quarantined
    run_dimension_task(execution_id, task)      -> the five query counters
    run_fact_tasks(execution_id, start_date, end_date)
                                                -> task_counts, failed_task

Design rules implemented here (contract, "SQL-to-Python execution" and "Audit"):

* Python owns the transaction. Each atomic unit uses ONE pyodbc connection with
  autocommit off. The SQL scripts never COMMIT or ROLLBACK.
* The successful task audit row is written in the SAME transaction as the work it
  measures, so an audit failure rolls the work back and is reported as a failure.
* After a rollback the FAILED audit row (zero committed counts) is written on a
  separate, fresh connection. If that write also fails, both errors are reported.
* Only the identifiers ``{database_name}``, ``{schema_name}`` and ``{table_name}``
  are substituted into SQL, and only from validated config / task definitions.
  Every data value (execution ID, dates, row values) is bound as a pyodbc
  parameter. Bound order: ``execution_id`` first; the fact scripts then bind
  ``start_date`` and ``end_date`` (``datetime.date`` objects).
* Query scripts must return exactly one result row named rows_read, rows_inserted,
  rows_updated, rows_deleted, rows_quarantined. All result sets are read before
  the unit is considered complete, and the row shape is validated.
* ``update_fact`` and ``update_fact_error`` run in one transaction (fact first,
  error second, gated on the fact step) and are committed together, with
  separate task logs.
* The raw workbook is APPENDED to the staging tables under the run's
  ``execution_id`` with its Excel row number. Nothing is truncated or deleted.
  Cells that cannot be converted are stored as NULL and their original value and
  reason go to ``audit.staging_issues``. Validation failures are recorded there
  as CRITICAL (halt) or QUARANTINE (row excluded by the SQL scripts).
"""

from __future__ import annotations

import re
import uuid
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Callable

from logger import get_logger
from pipeline_dimensional_data import validators
from pipeline_dimensional_data.config import (
    CONFIG_FILE,
    DATABASE_NAME,
    FACT_ERROR_TASK,
    FACT_TASK,
    QUERIES_DIR,
    RAW_DATA_FILE,
    SCHEMA_NAME,
    STAGING_TABLES,
)
from utils import (
    get_connection,
    load_db_config,
    read_excel_sheets,
    read_sql_file,
    render_sql,
)

COUNTER_COLUMNS = (
    "rows_read",
    "rows_inserted",
    "rows_updated",
    "rows_deleted",
    "rows_quarantined",
)
_IDENTIFIER = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_TASK_KEYS = ("task_name", "query_file", "source_table", "target_table")
_STATUS_KEY = "_task_status"  # lets a task commit its audit row yet report FAILED

_INSERT_RUN = (
    "INSERT INTO [{database_name}].[audit].[pipeline_runs] "
    "(execution_id, start_date_param, end_date_param, started_at, status) "
    "VALUES (?, ?, ?, ?, 'RUNNING')"
)
_COMPLETE_RUN = (
    "UPDATE [{database_name}].[audit].[pipeline_runs] "
    "SET ended_at = ?, status = ?, error_message = ? "
    "WHERE execution_id = ? AND status = 'RUNNING'"
)
_INSERT_TASK_LOG = (
    "INSERT INTO [{database_name}].[audit].[task_logs] "
    "(execution_id, task_name, source_table, target_table, started_at, ended_at, "
    "rows_read, rows_inserted, rows_updated, rows_deleted, rows_quarantined, status) "
    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
)
_INSERT_ISSUE = (
    "INSERT INTO [{database_name}].[audit].[staging_issues] "
    "(execution_id, source_table, staging_raw_id_sk, field_name, reason, severity, original_value) "
    "VALUES (?, ?, ?, ?, ?, ?, ?)"
)
_SELECT_ISSUES = (
    "SELECT source_table, staging_raw_id_sk, field_name, severity "
    "FROM [{database_name}].[audit].[staging_issues] WHERE execution_id = ?"
)
_SELECT_RAW_IDS = (
    "SELECT staging_raw_id_sk, source_row_number "
    "FROM [{database_name}].[{schema_name}].[{table_name}] WHERE execution_id = ?"
)


# --------------------------------------------------------------------------- #
# Small helpers
# --------------------------------------------------------------------------- #
def _now() -> datetime:
    """Naive UTC timestamp for DATETIME2 audit columns."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _zero_counters() -> dict[str, int]:
    return {name: 0 for name in COUNTER_COLUMNS}


def _describe(exc: BaseException) -> str:
    return f"{type(exc).__name__}: {exc}"


def _logger(execution_id: Any):
    return get_logger(str(execution_id))


def _parse_uuid(execution_id: Any) -> str:
    try:
        return str(uuid.UUID(str(execution_id)))
    except (ValueError, AttributeError, TypeError):
        raise ValueError("execution_id must be a valid UUID.") from None


def _parse_date(value: Any, name: str) -> date:
    """Return a date from a canonical YYYY-MM-DD string, date or datetime."""
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        try:
            parsed = date.fromisoformat(value)
        except ValueError:
            raise ValueError(f"{name} must use YYYY-MM-DD format.") from None
        if parsed.isoformat() != value:
            raise ValueError(f"{name} must use YYYY-MM-DD format.")
        return parsed
    raise ValueError(f"{name} must be a YYYY-MM-DD string.")


def _sql(template: str, table_name: str | None = None) -> str:
    """Render the allowed identifier placeholders from validated config only."""
    params = {"database_name": DATABASE_NAME}
    if "{schema_name}" in template:
        params["schema_name"] = SCHEMA_NAME
    if "{table_name}" in template:
        params["table_name"] = table_name
    return render_sql(template, params)


def _connect():
    """Open a new autocommit-off connection (Python owns the transaction)."""
    return get_connection(load_db_config(CONFIG_FILE), autocommit=False)


def _close(connection: Any) -> None:
    if connection is not None:
        try:
            connection.close()
        except Exception:  # noqa: BLE001 - closing must never mask the real error
            pass


def _rollback(connection: Any) -> None:
    if connection is not None:
        try:
            connection.rollback()
        except Exception:  # noqa: BLE001 - the connection may already be broken
            pass


def _validate_task(task: Any) -> dict[str, str]:
    """Check a task definition before any of it is used in a query or path."""
    if not isinstance(task, dict):
        raise ValueError("task must be a dictionary.")
    missing = [key for key in _TASK_KEYS if not isinstance(task.get(key), str) or not task[key]]
    if missing:
        raise ValueError(f"task is missing: {', '.join(missing)}")
    for key in ("task_name", "target_table"):
        if not _IDENTIFIER.match(task[key]):
            raise ValueError(f"task {key} is not a valid SQL identifier.")
    if task["query_file"] != f"{task['task_name']}.sql" or Path(task["query_file"]).name != task["query_file"]:
        raise ValueError("task query_file must be task_name plus .sql inside the queries directory.")
    return {key: task[key] for key in _TASK_KEYS}


def _read_counters(cursor: Any) -> dict[str, int]:
    """Read every result set and return the single five-counter row."""
    counters: dict[str, int] | None = None
    while True:
        if cursor.description is not None:
            names = [column[0] for column in cursor.description]
            rows = cursor.fetchall()
            if tuple(names) == COUNTER_COLUMNS:
                if counters is not None:
                    raise ValueError("Query returned more than one counter result.")
                if len(rows) != 1:
                    raise ValueError(f"Query counter result must have exactly one row, got {len(rows)}.")
                values = list(rows[0])
                for name, value in zip(COUNTER_COLUMNS, values):
                    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                        raise ValueError(f"Counter {name} must be a non-negative integer, got {value!r}.")
                counters = dict(zip(COUNTER_COLUMNS, values))
        if not cursor.nextset():
            break
    if counters is None:
        raise ValueError(
            "Query did not return the required result row: " + ", ".join(COUNTER_COLUMNS) + "."
        )
    return counters


def _execute_script(cursor: Any, task: dict[str, str], bound: tuple) -> dict[str, int]:
    """Run one parameterized query file inside the caller's transaction."""
    template = read_sql_file(Path(QUERIES_DIR) / task["query_file"])
    sql = _sql(template, task["target_table"])
    cursor.execute(sql, *bound)
    return _read_counters(cursor)


def _insert_task_log(
    cursor: Any,
    execution_id: str,
    meta: dict[str, str],
    started_at: datetime,
    ended_at: datetime,
    counters: dict[str, Any],
    status: str,
) -> None:
    cursor.execute(
        _sql(_INSERT_TASK_LOG),
        execution_id,
        meta["task_name"],
        meta["source_table"],
        meta["target_table"],
        started_at,
        ended_at,
        *[counters[name] for name in COUNTER_COLUMNS],
        status,
    )


def _atomic_unit(
    execution_id: str,
    steps: list[dict[str, Any]],
    log: Any,
) -> dict[str, Any]:
    """Run steps in ONE transaction and write their audit rows before committing.

    Each step is ``{"meta": {task_name, source_table, target_table},
    "run": callable(cursor) -> counters dict}``. Returns either
    ``{"success": True, "results": [...]}`` or ``{"success": False, "error": str,
    "failed_task": str, "attempted": [meta, ...]}`` after a rollback and a FAILED
    audit row for every attempted step on a separate connection.
    """
    connection = None
    executed: list[dict[str, Any]] = []
    current: dict[str, Any] | None = None
    current_started: datetime | None = None
    try:
        connection = _connect()
        cursor = connection.cursor()
        for step in steps:
            current, current_started = step, _now()
            counters = step["run"](cursor)
            executed.append(
                {"meta": step["meta"], "started_at": current_started, "ended_at": _now(), "counters": counters}
            )
            current = None
        for item in executed:
            current = {"meta": item["meta"]}
            status = item["counters"].get(_STATUS_KEY, "SUCCESS")
            _insert_task_log(
                cursor, execution_id, item["meta"], item["started_at"], item["ended_at"],
                item["counters"], status,
            )
        current = {"meta": executed[-1]["meta"]}  # a failed commit belongs to the last step
        connection.commit()
        return {"success": True, "results": executed}
    except Exception as exc:  # noqa: BLE001 - every failure becomes a failed task result
        _rollback(connection)
        message = _describe(exc)
        attempted = [item["meta"] for item in executed]
        if current is not None and current["meta"] not in attempted:
            attempted.append(current["meta"])
        failed_meta = current["meta"] if current is not None else None
        if failed_meta is None:
            failed_meta = steps[0]["meta"]  # the connection itself could not be opened
        log.error("Task %s failed and was rolled back: %s", failed_meta["task_name"], message)

        audit_error = _write_failed_audit(execution_id, attempted, executed, current_started, log)
        if audit_error:
            message = f"{message} | audit write failed: {audit_error}"
        return {
            "success": False,
            "error": message,
            "failed_task": failed_meta["task_name"],
            "attempted": attempted,
        }
    finally:
        _close(connection)


def _write_failed_audit(
    execution_id: str,
    attempted: list[dict[str, str]],
    executed: list[dict[str, Any]],
    current_started: datetime | None,
    log: Any,
) -> str | None:
    """Write zero-count FAILED task logs on a separate connection. Returns an error text or None."""
    if not attempted:
        return None
    started_by_task = {item["meta"]["task_name"]: item["started_at"] for item in executed}
    connection = None
    try:
        connection = _connect()
        cursor = connection.cursor()
        for meta in attempted:
            started = started_by_task.get(meta["task_name"]) or current_started or _now()
            _insert_task_log(cursor, execution_id, meta, started, _now(), _zero_counters(), "FAILED")
        connection.commit()
        return None
    except Exception as exc:  # noqa: BLE001
        _rollback(connection)
        log.error("Could not write the failed task audit: %s", _describe(exc))
        return _describe(exc)
    finally:
        _close(connection)


# --------------------------------------------------------------------------- #
# Pipeline run registration and completion
# --------------------------------------------------------------------------- #
def register_pipeline_run(execution_id: str, start_date: Any, end_date: Any) -> dict[str, Any]:
    """Insert the RUNNING audit.pipeline_runs row for this execution."""
    log = _logger(execution_id)
    connection = None
    try:
        execution_id = _parse_uuid(execution_id)
        start = _parse_date(start_date, "start_date")
        end = _parse_date(end_date, "end_date")
        if start > end:
            raise ValueError("start_date must be on or before end_date.")

        connection = _connect()
        cursor = connection.cursor()
        cursor.execute(_sql(_INSERT_RUN), execution_id, start, end, _now())
        if cursor.rowcount != 1:
            raise RuntimeError("The pipeline run row was not inserted.")
        connection.commit()
        log.info("Registered pipeline run for %s to %s.", start, end)
        return {"success": True}
    except Exception as exc:  # noqa: BLE001
        _rollback(connection)
        log.error("register_pipeline_run failed: %s", _describe(exc))
        return {"success": False, "error": _describe(exc)}
    finally:
        _close(connection)


def complete_pipeline_run(execution_id: str, status: str, error_message: str | None = None) -> dict[str, Any]:
    """Mark a RUNNING pipeline run SUCCESS or FAILED. A missing row is a failure."""
    log = _logger(execution_id)
    connection = None
    try:
        execution_id = _parse_uuid(execution_id)
        if status not in ("SUCCESS", "FAILED"):
            raise ValueError("status must be SUCCESS or FAILED.")

        connection = _connect()
        cursor = connection.cursor()
        cursor.execute(_sql(_COMPLETE_RUN), _now(), status, error_message, execution_id)
        if cursor.rowcount != 1:
            raise RuntimeError("No RUNNING pipeline run was found to complete.")
        connection.commit()
        log.info("Pipeline run marked %s.", status)
        return {"success": True}
    except Exception as exc:  # noqa: BLE001
        _rollback(connection)
        log.error("complete_pipeline_run failed: %s", _describe(exc))
        return {"success": False, "error": _describe(exc)}
    finally:
        _close(connection)


# --------------------------------------------------------------------------- #
# Staging load (append-only, run scoped)
# --------------------------------------------------------------------------- #
def _insert_issues(cursor: Any, execution_id: str, issues: list[tuple]) -> None:
    if issues:
        cursor.executemany(_sql(_INSERT_ISSUE), [(execution_id, *issue) for issue in issues])


def _load_all(cursor: Any, execution_id: str) -> dict[str, Any]:
    sheets = read_excel_sheets(RAW_DATA_FILE)
    missing = [sheet for sheet in STAGING_TABLES if sheet not in sheets]
    if missing:
        raise ValueError(f"Workbook is missing sheet(s): {', '.join(missing)}")

    # Check the whole workbook before inserting anything: an incomplete source
    # snapshot would make the delete-capable dimension scripts unsafe.
    for sheet, table in STAGING_TABLES.items():
        frame = sheets[sheet]
        absent = [column for column in validators.COLUMN_SPECS[table] if column not in frame.columns]
        if absent:
            raise ValueError(f"Sheet {sheet} is missing column(s): {', '.join(absent)}")
        if len(frame) == 0:
            raise ValueError(f"Sheet {sheet} has no data rows; refusing an incomplete batch.")

    per_table: dict[str, int] = {}
    for sheet, table in STAGING_TABLES.items():
        columns = list(validators.COLUMN_SPECS[table])
        records = sheets[sheet].to_dict("records")

        parameters = []
        conversion_issues: dict[int, list[dict[str, Any]]] = {}
        for index, record in enumerate(records):
            row_number = index + 2  # Excel row: header is row 1
            values, errors = validators.coerce_row(table, record)
            if errors:
                conversion_issues[row_number] = errors
            parameters.append((execution_id, row_number, *[values[column] for column in columns]))

        insert = _sql(
            "INSERT INTO [{database_name}].[{schema_name}].[{table_name}] "
            "(execution_id, source_row_number, "
            + ", ".join(f"[{column}]" for column in columns)
            + ") VALUES ("
            + ", ".join("?" for _ in range(len(columns) + 2))
            + ")",
            table,
        )
        cursor.executemany(insert, parameters)
        per_table[table] = len(parameters)

        if conversion_issues:
            cursor.execute(_sql(_SELECT_RAW_IDS, table), execution_id)
            raw_ids = {row_number: raw_id for raw_id, row_number in cursor.fetchall()}
            issues = []
            for row_number, errors in conversion_issues.items():
                for error in errors:
                    issues.append(
                        (table, raw_ids[row_number], error["field"], error["reason"],
                         error["severity"], error["original_value"])
                    )
            _insert_issues(cursor, execution_id, issues)

    total = sum(per_table.values())
    counters = {
        "rows_read": total,
        "rows_inserted": total,
        "rows_updated": 0,
        "rows_deleted": 0,
        "rows_quarantined": 0,  # validation counts quarantined rows
    }
    return {**counters, "tables": per_table}


def load_staging(execution_id: str) -> dict[str, Any]:
    """Append every workbook sheet to its staging table under this execution ID."""
    log = _logger(execution_id)
    try:
        execution_id = _parse_uuid(execution_id)
    except ValueError as exc:
        return {"success": False, "error": str(exc)}

    meta = {
        "task_name": "load_staging",
        "source_table": Path(RAW_DATA_FILE).name,
        "target_table": "staging_raw_*",
    }
    outcome = _atomic_unit(execution_id, [{"meta": meta, "run": lambda cur: _load_all(cur, execution_id)}], log)
    if not outcome["success"]:
        return {"success": False, "error": outcome["error"], "rows_loaded": 0}
    counters = outcome["results"][0]["counters"]
    log.info("Loaded %s raw rows into %s staging tables.", counters["rows_read"], len(counters["tables"]))
    return {"success": True, "rows_loaded": counters["rows_inserted"], "tables": counters["tables"]}


# --------------------------------------------------------------------------- #
# Validation
# --------------------------------------------------------------------------- #
def _validate_all(cursor: Any, execution_id: str) -> dict[str, Any]:
    cursor.execute(_sql(_SELECT_ISSUES), execution_id)
    existing = cursor.fetchall()
    known_fields = {(row[0], row[1], row[2]) for row in existing}
    rejected: dict[str, set[int]] = {table: set() for table in STAGING_TABLES.values()}
    halt = False
    for source_table, raw_id, _field, severity in existing:
        if source_table in rejected:
            rejected[source_table].add(raw_id)
        halt = halt or severity == validators.CRITICAL

    staged: dict[str, list[dict[str, Any]]] = {}
    results: dict[str, dict[str, Any]] = {}
    for table in STAGING_TABLES.values():
        columns = list(validators.COLUMN_SPECS[table])
        select = _sql(
            "SELECT [staging_raw_id_sk], "
            + ", ".join(f"[{column}]" for column in columns)
            + " FROM [{database_name}].[{schema_name}].[{table_name}] "
            "WHERE execution_id = ? ORDER BY staging_raw_id_sk",
            table,
        )
        cursor.execute(select, execution_id)
        names = [column[0] for column in cursor.description]
        rows = [dict(zip(names, row)) for row in cursor.fetchall()]
        if not rows:
            raise ValueError(f"No staged rows found for {table}; refusing an incomplete batch.")
        staged[table] = rows
        results[table] = validators.validate_rows(table, rows)

    # An order detail needs a usable header: without it there is no OrderDate.
    usable_orders = {row["OrderID"] for row in results["staging_raw_Orders"]["valid"]}
    orphans = validators.find_orphan_details(staged["staging_raw_OrderDetails"], usable_orders)
    results["staging_raw_OrderDetails"]["invalid"] = validators.merge_invalid(
        results["staging_raw_OrderDetails"]["invalid"], orphans
    )

    new_issues: list[tuple] = []
    for table, result in results.items():
        for entry in result["invalid"]:
            raw_id = entry["staging_raw_id_sk"]
            rejected[table].add(raw_id)
            for error in entry["errors"]:
                halt = halt or error["severity"] == validators.CRITICAL
                if (table, raw_id, error["field"]) in known_fields:
                    continue  # already recorded, e.g. a failed conversion at load time
                known_fields.add((table, raw_id, error["field"]))
                new_issues.append(
                    (table, raw_id, error["field"], error["reason"], error["severity"], error["original_value"])
                )
    _insert_issues(cursor, execution_id, new_issues)

    total_rows = sum(len(rows) for rows in staged.values())
    quarantined = sum(len(ids) for ids in rejected.values())
    return {
        "rows_read": total_rows,
        "rows_inserted": len(new_issues),
        "rows_updated": 0,
        "rows_deleted": 0,
        "rows_quarantined": quarantined,
        "rows_valid": total_rows - quarantined,
        "halt": halt,
        _STATUS_KEY: "FAILED" if halt else "SUCCESS",
    }


def validate_staging(execution_id: str) -> dict[str, Any]:
    """Validate this run's staged rows and record every issue in audit.staging_issues.

    CRITICAL issues (bad or duplicate primary keys) fail the task but the issue
    rows and a FAILED task log are still committed as evidence. QUARANTINE issues
    exclude the row from the SQL scripts and do not fail the task.
    """
    log = _logger(execution_id)
    try:
        execution_id = _parse_uuid(execution_id)
    except ValueError as exc:
        return {"success": False, "error": str(exc)}

    meta = {
        "task_name": "validate_staging",
        "source_table": "staging_raw_*",
        "target_table": "audit.staging_issues",
    }
    outcome = _atomic_unit(execution_id, [{"meta": meta, "run": lambda cur: _validate_all(cur, execution_id)}], log)
    if not outcome["success"]:
        return {"success": False, "error": outcome["error"], "rows_valid": 0, "rows_quarantined": 0}

    counters = outcome["results"][0]["counters"]
    result = {"rows_valid": counters["rows_valid"], "rows_quarantined": counters["rows_quarantined"]}
    if counters["halt"]:
        message = "Critical validation failure: see audit.staging_issues for this execution_id."
        log.error(message)
        return {"success": False, "error": message, **result}
    log.info("Validation passed: %s valid, %s quarantined.", result["rows_valid"], result["rows_quarantined"])
    return {"success": True, **result}


# --------------------------------------------------------------------------- #
# Dimension and fact tasks
# --------------------------------------------------------------------------- #
def run_dimension_task(execution_id: str, task: dict[str, str]) -> dict[str, Any]:
    """Run one update_dim_*.sql script and its audit row in a single transaction."""
    log = _logger(execution_id)
    try:
        execution_id = _parse_uuid(execution_id)
        meta = _validate_task(task)
    except ValueError as exc:
        return {"success": False, "error": str(exc), **_zero_counters()}

    step = {"meta": meta, "run": lambda cur: _execute_script(cur, meta, (execution_id,))}
    outcome = _atomic_unit(execution_id, [step], log)
    if not outcome["success"]:
        return {"success": False, "error": outcome["error"], **_zero_counters()}

    counters = outcome["results"][0]["counters"]
    log.info("Dimension task %s committed: %s", meta["task_name"], counters)
    return {"success": True, **counters}


def run_fact_tasks(execution_id: str, start_date: Any, end_date: Any) -> dict[str, Any]:
    """Run update_fact then update_fact_error as ONE atomic unit.

    Both scripts bind (execution_id, start_date, end_date). The error step only
    runs if the fact step succeeded, and both commit together with separate task
    logs. On failure everything is rolled back, ``task_counts`` holds zero counts
    for the steps that were attempted (never the unexecuted ones) and
    ``failed_task`` names the step that failed.
    """
    log = _logger(execution_id)
    try:
        execution_id = _parse_uuid(execution_id)
        start = _parse_date(start_date, "start_date")
        end = _parse_date(end_date, "end_date")
        if start > end:
            raise ValueError("start_date must be on or before end_date.")
        fact_meta = _validate_task(FACT_TASK)
        error_meta = _validate_task(FACT_ERROR_TASK)
    except ValueError as exc:
        return {"success": False, "task_counts": {}, "failed_task": "run_fact_tasks", "error": str(exc)}

    bound = (execution_id, start, end)

    def make_step(meta: dict[str, str]) -> dict[str, Any]:
        run: Callable[[Any], dict[str, int]] = lambda cur: _execute_script(cur, meta, bound)  # noqa: E731
        return {"meta": meta, "run": run}

    outcome = _atomic_unit(execution_id, [make_step(fact_meta), make_step(error_meta)], log)
    if not outcome["success"]:
        return {
            "success": False,
            "task_counts": {meta["task_name"]: _zero_counters() for meta in outcome["attempted"]},
            "failed_task": outcome["failed_task"],
            "error": outcome["error"],
        }

    task_counts = {item["meta"]["task_name"]: item["counters"] for item in outcome["results"]}
    log.info("Fact tasks committed together: %s", task_counts)
    return {"success": True, "task_counts": task_counts, "failed_task": None}
