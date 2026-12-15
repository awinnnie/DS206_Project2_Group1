"""Unit tests for pipeline_dimensional_data.tasks. No real database is used.

utils, the database connection, the SQL files, the workbook reader and the logger
are all replaced with in-memory fakes, so these tests check the Python side only:
bound parameters, identifier rendering, transactions, audit rows and error paths.
Real SQL Server behavior is covered by the Docker integration tests.

Run from the project root:  python -m pytest tests/test_tasks.py -v
"""

import sys
import uuid
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from unittest.mock import MagicMock

import pandas as pd
import pyodbc
import pytest

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from pipeline_dimensional_data import tasks  # noqa: E402
from pipeline_dimensional_data.config import (  # noqa: E402
    DIMENSION_TASKS,
    FACT_ERROR_TASK,
    FACT_TASK,
    STAGING_TABLES,
)
from pipeline_dimensional_data.validators import COLUMN_SPECS  # noqa: E402

EXEC_ID = str(uuid.uuid4())
COUNTER_NAMES = ["rows_read", "rows_inserted", "rows_updated", "rows_deleted", "rows_quarantined"]
SQL_MARKERS = {
    "update_fact.sql": "/*FACTSQL*/ MERGE [{database_name}].[{schema_name}].[{table_name}] ?",
    "update_fact_error.sql": "/*ERRORSQL*/ MERGE [{database_name}].[{schema_name}].[{table_name}] ?",
}
DIM_TASK = DIMENSION_TASKS[0]  # update_dim_categories


def counters(read=10, inserted=2, updated=1, deleted=0, quarantined=0):
    return [(COUNTER_NAMES, [(read, inserted, updated, deleted, quarantined)])]


# --------------------------------------------------------------------------- #
# Fake database
# --------------------------------------------------------------------------- #
class FakeCursor:
    def __init__(self, connection):
        self.connection = connection
        self.description = None
        self.rowcount = -1
        self._sets = []

    def execute(self, sql, *params):
        db = self.connection.db
        db.events.append(("execute", self.connection.index, sql, params))
        sets, rowcount = db.handle(sql, params, self.connection.index)
        self._sets = list(sets)
        self.rowcount = rowcount
        self._load_current()
        return self

    def executemany(self, sql, seq):
        db = self.connection.db
        rows = [tuple(p) for p in seq]
        db.events.append(("executemany", self.connection.index, sql, rows))
        db.handle(sql, rows, self.connection.index)

    def _load_current(self):
        if self._sets:
            names, _ = self._sets[0]
            self.description = [(name,) for name in names]
        else:
            self.description = None

    def fetchall(self):
        return list(self._sets[0][1]) if self._sets else []

    def nextset(self):
        if len(self._sets) > 1:
            self._sets.pop(0)
            self._load_current()
            return True
        self._sets = []
        self.description = None
        return False


class FakeConnection:
    def __init__(self, db, index):
        self.db = db
        self.index = index

    def cursor(self):
        return FakeCursor(self)

    def commit(self):
        self.db.events.append(("commit", self.index))

    def rollback(self):
        self.db.events.append(("rollback", self.index))

    def close(self):
        self.db.events.append(("close", self.index))


class FakeDB:
    """Scripted SQL Server: matches SQL text and returns result sets or raises."""

    def __init__(self):
        self.events = []
        self.connections = 0
        self.connect_calls = []
        self.raises = []  # (substring, exception, connection index or None)
        self.scripts = {}  # marker -> result sets
        self.rowcount = 1
        self.staged = {}  # table -> (columns, rows)
        self.existing_issues = []
        self.raw_ids = []
        self.connect_error = None

    def handle(self, sql, params, index):
        for substring, exc, only_index in self.raises:
            if substring in sql and (only_index is None or only_index == index):
                raise exc
        for marker, sets in self.scripts.items():
            if marker in sql:
                return sets, -1
        for marker, default in (
            ("/*FACTSQL*/", counters()),
            ("/*ERRORSQL*/", counters(3, 1, 0, 0, 3)),
            ("/*DIMSQL*/", counters()),
        ):
            if marker in sql:
                return default, -1
        if "source_row_number FROM" in sql:
            return [(["staging_raw_id_sk", "source_row_number"], self.raw_ids)], -1
        if "[audit].[staging_issues] WHERE execution_id" in sql:
            return [(["source_table", "staging_raw_id_sk", "field_name", "severity"], self.existing_issues)], -1
        if "ORDER BY staging_raw_id_sk" in sql:
            table = sql.split("[dbo].[")[1].split("]")[0]
            columns, rows = self.staged[table]
            return [(columns, rows)], -1
        return [], self.rowcount

    # helpers for assertions
    def statements(self, kind="execute"):
        return [e for e in self.events if e[0] == kind]

    def task_logs(self):
        return [e for e in self.statements() if "[audit].[task_logs]" in e[2]]

    def issue_inserts(self):
        rows = []
        for e in self.statements("executemany"):
            if "[audit].[staging_issues]" in e[2]:
                rows.extend(e[3])
        return rows

    def commits(self, index=None):
        return [e for e in self.events if e[0] == "commit" and (index is None or e[1] == index)]

    def rollbacks(self, index=None):
        return [e for e in self.events if e[0] == "rollback" and (index is None or e[1] == index)]


@pytest.fixture
def db(monkeypatch):
    fake = FakeDB()

    def fake_get_connection(config, autocommit=False, database=None):
        fake.connect_calls.append({"autocommit": autocommit, "database": database})
        if fake.connect_error is not None:
            raise fake.connect_error
        fake.connections += 1
        return FakeConnection(fake, fake.connections - 1)

    def fake_read_sql_file(path):
        name = Path(path).name
        if name in SQL_MARKERS:
            return SQL_MARKERS[name]
        return f"/*DIMSQL*/ MERGE [{{database_name}}].[{{schema_name}}].[{{table_name}}] ? -- {name}"

    monkeypatch.setattr(tasks, "get_connection", fake_get_connection)
    monkeypatch.setattr(tasks, "load_db_config", lambda path: {"database": "ORDER_DDS"})
    monkeypatch.setattr(tasks, "read_sql_file", fake_read_sql_file)
    monkeypatch.setattr(tasks, "get_logger", lambda execution_id, *a, **k: MagicMock())
    return fake


# --------------------------------------------------------------------------- #
# register_pipeline_run / complete_pipeline_run
# --------------------------------------------------------------------------- #
def test_register_inserts_running_row_with_bound_values_and_commits(db):
    result = tasks.register_pipeline_run(EXEC_ID, "1996-07-01", "1996-07-31")
    assert result == {"success": True}
    (event,) = db.statements()
    _, _, sql, params = event
    assert "[ORDER_DDS].[audit].[pipeline_runs]" in sql
    assert "RUNNING" in sql
    assert "1996-07-01" not in sql and EXEC_ID not in sql  # nothing interpolated
    assert params[0] == EXEC_ID
    assert params[1] == date(1996, 7, 1) and params[2] == date(1996, 7, 31)
    assert isinstance(params[3], datetime)
    assert len(db.commits()) == 1
    assert db.connect_calls == [{"autocommit": False, "database": None}]


@pytest.mark.parametrize(
    "execution_id,start,end",
    [
        ("not-a-uuid", "2020-01-01", "2020-01-02"),
        (EXEC_ID, "01/02/2020", "2020-01-02"),
        (EXEC_ID, "2020-01-01", "2020-1-2"),
        (EXEC_ID, "2020-02-30", "2020-03-01"),
        (EXEC_ID, "2020-03-02", "2020-03-01"),
        (EXEC_ID, None, "2020-03-01"),
        (EXEC_ID, 20200101, "2020-03-01"),
    ],
)
def test_register_rejects_bad_input_before_touching_the_database(db, execution_id, start, end):
    result = tasks.register_pipeline_run(execution_id, start, end)
    assert result["success"] is False and result["error"]
    assert db.connections == 0


def test_register_reports_connection_error(db):
    db.connect_error = pyodbc.OperationalError("08001", "cannot connect")
    result = tasks.register_pipeline_run(EXEC_ID, "2020-01-01", "2020-01-02")
    assert result["success"] is False
    assert "OperationalError" in result["error"]


def test_register_fails_and_rolls_back_when_no_row_inserted(db):
    db.rowcount = 0
    result = tasks.register_pipeline_run(EXEC_ID, "2020-01-01", "2020-01-02")
    assert result["success"] is False
    assert db.commits() == [] and len(db.rollbacks()) == 1


def test_register_reports_duplicate_run_error(db):
    db.raises.append(("pipeline_runs", pyodbc.IntegrityError("23000", "duplicate key"), None))
    result = tasks.register_pipeline_run(EXEC_ID, "2020-01-01", "2020-01-02")
    assert result["success"] is False and "IntegrityError" in result["error"]
    assert db.commits() == []


def test_complete_updates_running_row_with_bound_values(db):
    assert tasks.complete_pipeline_run(EXEC_ID, "FAILED", error_message="boom") == {"success": True}
    (event,) = db.statements()
    _, _, sql, params = event
    assert "UPDATE [ORDER_DDS].[audit].[pipeline_runs]" in sql
    assert "status = 'RUNNING'" in sql
    assert params[1] == "FAILED" and params[2] == "boom" and params[3] == EXEC_ID
    assert len(db.commits()) == 1


def test_complete_success_has_null_error_message(db):
    assert tasks.complete_pipeline_run(EXEC_ID, "SUCCESS")["success"] is True
    assert db.statements()[0][3][2] is None


def test_complete_rejects_unknown_status(db):
    result = tasks.complete_pipeline_run(EXEC_ID, "DONE")
    assert result["success"] is False and db.connections == 0


def test_complete_surfaces_missing_run_as_failure(db):
    db.rowcount = 0
    result = tasks.complete_pipeline_run(EXEC_ID, "SUCCESS")
    assert result["success"] is False
    assert "No RUNNING pipeline run" in result["error"]
    assert db.commits() == []


def test_complete_surfaces_odbc_error(db):
    db.raises.append(("pipeline_runs", pyodbc.Error("HY000", "lost connection"), None))
    result = tasks.complete_pipeline_run(EXEC_ID, "SUCCESS")
    assert result["success"] is False and "lost connection" in result["error"]


# --------------------------------------------------------------------------- #
# Dimension tasks
# --------------------------------------------------------------------------- #
def test_dimension_task_runs_script_logs_audit_and_commits_once(db):
    db.scripts["/*DIMSQL*/"] = counters(8, 3, 2, 1, 0)
    result = tasks.run_dimension_task(EXEC_ID, DIM_TASK)

    assert result == {"success": True, "rows_read": 8, "rows_inserted": 3, "rows_updated": 2,
                      "rows_deleted": 1, "rows_quarantined": 0}
    script, task_log = db.statements()
    # identifiers rendered from config, execution id bound (not interpolated)
    assert "[ORDER_DDS].[dbo].[DimCategories]" in script[2]
    assert "{" not in script[2]
    assert script[3] == (EXEC_ID,)
    assert EXEC_ID not in script[2]
    # successful audit row is in the same transaction, before the single commit
    assert "[audit].[task_logs]" in task_log[2]
    assert task_log[3][0] == EXEC_ID and task_log[3][1] == "update_dim_categories"
    assert task_log[3][2:4] == ("staging_raw_Categories", "DimCategories")
    assert task_log[3][6:11] == (8, 3, 2, 1, 0) and task_log[3][11] == "SUCCESS"
    kinds = [e[0] for e in db.events]
    assert kinds.index("commit") > kinds.index("execute") and len(db.commits()) == 1
    assert db.rollbacks() == []
    assert db.connect_calls == [{"autocommit": False, "database": None}]
    assert db.connections == 1


def test_dimension_task_never_issues_destructive_or_transaction_statements(db):
    tasks.run_dimension_task(EXEC_ID, DIM_TASK)
    for event in db.statements():
        text = event[2].upper()
        assert "TRUNCATE" not in text and "DELETE FROM" not in text
        assert "COMMIT" not in text and "ROLLBACK" not in text


@pytest.mark.parametrize("task", DIMENSION_TASKS)
def test_every_configured_dimension_task_is_accepted(db, task):
    result = tasks.run_dimension_task(EXEC_ID, task)
    assert result["success"] is True
    assert f"[{task['target_table']}]" in db.statements()[0][2]


@pytest.mark.parametrize(
    "bad_task",
    [
        None,
        "update_dim_categories",
        {k: v for k, v in DIM_TASK.items() if k != "target_table"},
        {**DIM_TASK, "target_table": "DimCategories; DROP TABLE x"},
        {**DIM_TASK, "task_name": "update dim"},
        {**DIM_TASK, "query_file": "../update_dim_categories.sql"},
        {**DIM_TASK, "query_file": "other.sql"},
        {**DIM_TASK, "source_table": ""},
    ],
)
def test_dimension_task_rejects_invalid_task_definition(db, bad_task):
    result = tasks.run_dimension_task(EXEC_ID, bad_task)
    assert result["success"] is False and result["error"]
    assert all(result[name] == 0 for name in COUNTER_NAMES)
    assert db.connections == 0


def test_dimension_task_rejects_invalid_execution_id(db):
    assert tasks.run_dimension_task("nope", DIM_TASK)["success"] is False
    assert db.connections == 0


def test_dimension_task_reads_all_result_sets_and_finds_counters(db):
    db.scripts["/*DIMSQL*/"] = [(["unrelated"], [(1,)])] + counters(5, 5, 0, 0, 0)
    result = tasks.run_dimension_task(EXEC_ID, DIM_TASK)
    assert result["success"] is True and result["rows_inserted"] == 5


@pytest.mark.parametrize(
    "sets",
    [
        [],
        [(["rows_read"], [(1,)])],
        [(COUNTER_NAMES, [])],
        [(COUNTER_NAMES, [(1, 1, 1, 1, 1), (2, 2, 2, 2, 2)])],
        [(COUNTER_NAMES, [(1, 1, 1, 1, 1)]), (COUNTER_NAMES, [(1, 1, 1, 1, 1)])],
        [(COUNTER_NAMES, [(1, 1, 1, 1, -1)])],
        [(COUNTER_NAMES, [(1, 1, 1, 1, "x")])],
        [(COUNTER_NAMES, [(1, 1, 1, 1, None)])],
        [(COUNTER_NAMES, [(1, 1, True, 1, 1)])],
        [(list(reversed(COUNTER_NAMES)), [(1, 1, 1, 1, 1)])],
    ],
)
def test_dimension_task_validates_result_shape_and_rolls_back(db, sets):
    db.scripts["/*DIMSQL*/"] = sets
    result = tasks.run_dimension_task(EXEC_ID, DIM_TASK)
    assert result["success"] is False and result["error"]
    assert all(result[name] == 0 for name in COUNTER_NAMES)
    assert db.commits(0) == [] and len(db.rollbacks(0)) == 1


def test_failed_dimension_task_writes_failed_audit_on_separate_connection_after_rollback(db):
    db.raises.append(("/*DIMSQL*/", pyodbc.ProgrammingError("42000", "Invalid column name"), None))
    result = tasks.run_dimension_task(EXEC_ID, DIM_TASK)

    assert result["success"] is False and "Invalid column name" in result["error"]
    assert db.connections == 2
    # rollback happened on connection 0 and nothing was committed there
    assert len(db.rollbacks(0)) == 1 and db.commits(0) == []
    # the FAILED audit row is on connection 1, committed, with zero counts
    (log_event,) = db.task_logs()
    assert log_event[1] == 1
    assert log_event[3][6:11] == (0, 0, 0, 0, 0) and log_event[3][11] == "FAILED"
    assert len(db.commits(1)) == 1
    kinds = [e[0] for e in db.events if e[0] in ("rollback", "commit")]
    assert kinds == ["rollback", "commit"]


def test_audit_insert_failure_fails_the_task_and_is_not_swallowed(db):
    db.raises.append(("[audit].[task_logs]", pyodbc.Error("HY000", "audit table locked"), 0))
    result = tasks.run_dimension_task(EXEC_ID, DIM_TASK)
    assert result["success"] is False
    assert "audit table locked" in result["error"]
    assert db.commits(0) == [] and len(db.rollbacks(0)) == 1  # the work was rolled back too


def test_error_reports_both_failures_when_failed_audit_cannot_be_written(db):
    db.raises.append(("/*DIMSQL*/", pyodbc.Error("HY000", "script failed"), None))
    db.raises.append(("[audit].[task_logs]", pyodbc.Error("HY000", "audit down"), 1))
    result = tasks.run_dimension_task(EXEC_ID, DIM_TASK)
    assert result["success"] is False
    assert "script failed" in result["error"] and "audit down" in result["error"]
    assert db.commits() == []


def test_dimension_task_reports_connection_error_without_audit(db):
    db.connect_error = pyodbc.OperationalError("08001", "server unreachable")
    result = tasks.run_dimension_task(EXEC_ID, DIM_TASK)
    assert result["success"] is False and "server unreachable" in result["error"]
    assert db.events == []


@pytest.mark.parametrize("error", [FileNotFoundError("missing.sql"), ValueError("SQL file is empty")])
def test_dimension_task_reports_sql_file_errors(db, monkeypatch, error):
    def broken(path):
        raise error

    monkeypatch.setattr(tasks, "read_sql_file", broken)
    result = tasks.run_dimension_task(EXEC_ID, DIM_TASK)
    assert result["success"] is False
    assert type(error).__name__ in result["error"]
    assert db.commits(0) == []


def test_sql_error_raised_while_reading_later_result_sets_is_caught(db, monkeypatch):
    original = FakeCursor.nextset

    def failing_nextset(self):
        raise pyodbc.Error("HY000", "error in second batch")

    monkeypatch.setattr(FakeCursor, "nextset", failing_nextset)
    result = tasks.run_dimension_task(EXEC_ID, DIM_TASK)
    monkeypatch.setattr(FakeCursor, "nextset", original)
    assert result["success"] is False and "second batch" in result["error"]
    assert db.commits(0) == []


# --------------------------------------------------------------------------- #
# Fact + fact_error pair
# --------------------------------------------------------------------------- #
def test_fact_pair_runs_in_one_transaction_and_commits_together(db):
    db.scripts["/*FACTSQL*/"] = counters(100, 90, 5, 2, 0)
    db.scripts["/*ERRORSQL*/"] = counters(100, 4, 1, 0, 6)
    result = tasks.run_fact_tasks(EXEC_ID, "1996-07-01", "1996-12-31")

    assert result["success"] is True and result["failed_task"] is None
    assert list(result["task_counts"]) == ["update_fact", "update_fact_error"]
    assert result["task_counts"]["update_fact"] == dict(zip(COUNTER_NAMES, (100, 90, 5, 2, 0)))
    assert result["task_counts"]["update_fact_error"] == dict(zip(COUNTER_NAMES, (100, 4, 1, 0, 6)))

    fact, error, log_fact, log_error = db.statements()
    assert "/*FACTSQL*/" in fact[2] and "[FactOrders]" in fact[2]
    assert "/*ERRORSQL*/" in error[2] and "[fact_error]" in error[2]
    # bound values: execution id first, then real dates (not strings) second/third
    for event in (fact, error):
        assert event[3] == (EXEC_ID, date(1996, 7, 1), date(1996, 12, 31))
        assert "1996-07-01" not in event[2]
    # separate task logs, both written before the single commit
    assert log_fact[3][1] == "update_fact" and log_fact[3][6:11] == (100, 90, 5, 2, 0)
    assert log_error[3][1] == "update_fact_error" and log_error[3][6:11] == (100, 4, 1, 0, 6)
    assert log_fact[3][11] == log_error[3][11] == "SUCCESS"
    assert db.connections == 1 and len(db.commits()) == 1 and db.rollbacks() == []
    assert db.events.index(("commit", 0)) > db.events.index(log_error)
    assert db.connect_calls == [{"autocommit": False, "database": None}]


def test_fact_pair_accepts_date_objects(db):
    result = tasks.run_fact_tasks(EXEC_ID, date(2020, 1, 1), datetime(2020, 1, 31, 12, 0))
    assert result["success"] is True
    assert db.statements()[0][3] == (EXEC_ID, date(2020, 1, 1), date(2020, 1, 31))


def test_fact_failure_skips_error_step_and_rolls_back_with_zero_counts(db):
    db.raises.append(("/*FACTSQL*/", pyodbc.Error("23000", "FK violation"), 0))
    result = tasks.run_fact_tasks(EXEC_ID, "1996-07-01", "1996-12-31")

    assert result["success"] is False
    assert result["failed_task"] == "update_fact"
    assert "FK violation" in result["error"]
    assert result["task_counts"] == {"update_fact": dict.fromkeys(COUNTER_NAMES, 0)}  # error step omitted
    assert not any("/*ERRORSQL*/" in e[2] for e in db.statements())
    assert db.commits(0) == [] and len(db.rollbacks(0)) == 1
    (failed_log,) = db.task_logs()
    assert failed_log[1] == 1 and failed_log[3][1] == "update_fact" and failed_log[3][11] == "FAILED"
    assert failed_log[3][6:11] == (0, 0, 0, 0, 0)


def test_error_step_failure_rolls_back_the_fact_step_too(db):
    db.scripts["/*FACTSQL*/"] = counters(100, 90, 5, 2, 0)
    db.raises.append(("/*ERRORSQL*/", pyodbc.Error("HY000", "deadlock victim"), 0))
    result = tasks.run_fact_tasks(EXEC_ID, "1996-07-01", "1996-12-31")

    assert result["success"] is False and result["failed_task"] == "update_fact_error"
    # the fact step ran but its committed change count is zero because it rolled back
    assert result["task_counts"] == {
        "update_fact": dict.fromkeys(COUNTER_NAMES, 0),
        "update_fact_error": dict.fromkeys(COUNTER_NAMES, 0),
    }
    assert db.commits(0) == [] and len(db.rollbacks(0)) == 1
    logs = db.task_logs()
    assert [(e[3][1], e[3][11]) for e in logs] == [("update_fact", "FAILED"), ("update_fact_error", "FAILED")]
    assert all(e[1] == 1 and e[3][6:11] == (0, 0, 0, 0, 0) for e in logs)
    assert len(db.commits(1)) == 1


def test_error_step_bad_result_shape_rolls_back_both(db):
    db.scripts["/*ERRORSQL*/"] = [(["rows_read"], [(1,)])]
    result = tasks.run_fact_tasks(EXEC_ID, "1996-07-01", "1996-12-31")
    assert result["success"] is False and result["failed_task"] == "update_fact_error"
    assert db.commits(0) == []


def test_fact_audit_failure_rolls_back_both_steps(db):
    db.raises.append(("[audit].[task_logs]", pyodbc.Error("HY000", "audit full"), 0))
    result = tasks.run_fact_tasks(EXEC_ID, "1996-07-01", "1996-12-31")
    assert result["success"] is False and "audit full" in result["error"]
    assert db.commits(0) == [] and len(db.rollbacks(0)) == 1


@pytest.mark.parametrize(
    "execution_id,start,end",
    [("bad", "2020-01-01", "2020-01-02"), (EXEC_ID, "2020/01/01", "2020-01-02"),
     (EXEC_ID, "2020-01-03", "2020-01-02"), (EXEC_ID, "2020-01-01", None)],
)
def test_fact_pair_validates_input_before_any_sql(db, execution_id, start, end):
    result = tasks.run_fact_tasks(execution_id, start, end)
    assert result["success"] is False and result["failed_task"] == "run_fact_tasks"
    assert result["task_counts"] == {} and result["error"]
    assert db.connections == 0


def test_fact_pair_connection_error_reports_first_task(db):
    db.connect_error = pyodbc.OperationalError("08001", "unreachable")
    result = tasks.run_fact_tasks(EXEC_ID, "2020-01-01", "2020-01-02")
    assert result["success"] is False and result["failed_task"] == "update_fact"
    assert result["task_counts"] == {}


def test_fact_task_definitions_come_from_config():
    assert FACT_TASK["task_name"] == "update_fact" and FACT_ERROR_TASK["task_name"] == "update_fact_error"


# --------------------------------------------------------------------------- #
# load_staging
# --------------------------------------------------------------------------- #
MINIMAL = {
    "staging_raw_Categories": {"CategoryID": 1, "CategoryName": "Beverages"},
    "staging_raw_Customers": {"CustomerID": "ALFKI"},
    "staging_raw_Employees": {"EmployeeID": 1, "ReportsTo": None},
    "staging_raw_OrderDetails": {"OrderID": 10248, "ProductID": 11, "UnitPrice": 14, "Quantity": 12, "Discount": 0.0},
    "staging_raw_Orders": {"OrderID": 10248, "OrderDate": datetime(1996, 7, 4), "ShippedDate": None,
                           "TerritoryID": "01581"},
    "staging_raw_Products": {"ProductID": 11, "Discontinued": False},
    "staging_raw_Region": {"RegionID": 1},
    "staging_raw_Shippers": {"ShipperID": 1},
    "staging_raw_Suppliers": {"SupplierID": 1},
    "staging_raw_Territories": {"TerritoryID": "01581", "RegionID": 1},
}


def make_workbook(**overrides):
    """Sheet name -> DataFrame with every workbook column, one data row each."""
    sheets = {}
    for sheet, table in STAGING_TABLES.items():
        row = {**MINIMAL[table], **overrides.get(sheet, {})}
        columns = list(COLUMN_SPECS[table])
        sheets[sheet] = pd.DataFrame([[row.get(c) for c in columns]], columns=columns, dtype=object)
    return sheets


@pytest.fixture
def workbook(monkeypatch):
    holder = {"sheets": make_workbook()}
    monkeypatch.setattr(tasks, "read_excel_sheets", lambda path: holder["sheets"])
    return holder


def test_load_staging_appends_run_scoped_rows_with_preserved_text(db, workbook):
    result = tasks.load_staging(EXEC_ID)
    assert result["success"] is True and result["rows_loaded"] == 10
    assert set(result["tables"]) == set(STAGING_TABLES.values())

    inserts = db.statements("executemany")
    assert len(inserts) == 10
    for _, _, sql, rows in inserts:
        assert sql.startswith("INSERT INTO [ORDER_DDS].[dbo].[staging_raw_")
        assert "execution_id, source_row_number" in sql
        assert rows[0][0] == EXEC_ID and rows[0][1] == 2  # first data row is Excel row 2
        assert sql.count("?") == len(rows[0])
    territories = next(r for _, _, sql, r in inserts if "staging_raw_Territories" in sql)
    assert territories[0][2] == "01581"  # leading zero survives
    orders = next(r for _, _, sql, r in inserts if "staging_raw_Orders" in sql)
    assert None in orders[0]  # the blank ShippedDate stays NULL
    # task audit in the same transaction, one commit, no destructive SQL
    (log_event,) = db.task_logs()
    assert log_event[3][1] == "load_staging" and log_event[3][11] == "SUCCESS"
    assert log_event[3][6:11] == (10, 10, 0, 0, 0)
    assert len(db.commits()) == 1 and db.rollbacks() == []
    for event in db.statements() + db.statements("executemany"):
        assert "TRUNCATE" not in event[2].upper() and "DELETE FROM" not in event[2].upper()


def test_load_staging_numbers_rows_by_excel_row(db, workbook):
    frame = workbook["sheets"]["Region"]
    workbook["sheets"]["Region"] = pd.concat(
        [frame, pd.DataFrame([[2, None, None, None]], columns=frame.columns, dtype=object)], ignore_index=True
    )
    assert tasks.load_staging(EXEC_ID)["rows_loaded"] == 11
    region = next(r for _, _, sql, r in db.statements("executemany") if "staging_raw_Region" in sql)
    assert [row[1] for row in region] == [2, 3]


def test_load_staging_keeps_original_value_of_unconvertible_cell(db, workbook):
    workbook["sheets"] = make_workbook(OrderDetails={"Quantity": "twelve"})
    db.raw_ids = [(900, 2)]
    result = tasks.load_staging(EXEC_ID)
    assert result["success"] is True

    details = next(r for _, _, sql, r in db.statements("executemany") if "staging_raw_OrderDetails" in sql)
    columns = list(COLUMN_SPECS["staging_raw_OrderDetails"])
    assert details[0][2 + columns.index("Quantity")] is None  # NULL in typed staging
    (issue,) = db.issue_inserts()
    assert issue == (EXEC_ID, "staging_raw_OrderDetails", 900, "Quantity",
                     "Conversion failed: not a valid integer", "QUARANTINE", "twelve")


def test_load_staging_failed_key_conversion_is_critical(db, workbook):
    workbook["sheets"] = make_workbook(Orders={"OrderID": "A1"})
    db.raw_ids = [(7, 2)]
    tasks.load_staging(EXEC_ID)
    (issue,) = db.issue_inserts()
    assert issue[3] == "OrderID" and issue[5] == "CRITICAL" and issue[6] == "A1"


def test_load_staging_rounds_excel_float_noise_in_discounts(db, workbook):
    workbook["sheets"] = make_workbook(OrderDetails={"Discount": 0.05000000074505806})
    assert tasks.load_staging(EXEC_ID)["success"] is True
    details = next(r for _, _, sql, r in db.statements("executemany") if "staging_raw_OrderDetails" in sql)
    columns = list(COLUMN_SPECS["staging_raw_OrderDetails"])
    assert details[0][2 + columns.index("Discount")] == Decimal("0.0500")
    assert db.issue_inserts() == []


def test_load_staging_fails_before_inserting_when_a_sheet_is_missing(db, workbook):
    del workbook["sheets"]["Shippers"]
    result = tasks.load_staging(EXEC_ID)
    assert result["success"] is False and "Shippers" in result["error"]
    assert result["rows_loaded"] == 0
    assert db.statements("executemany") == []
    assert db.commits(0) == [] and len(db.rollbacks(0)) == 1


def test_load_staging_fails_when_a_column_is_missing(db, workbook):
    workbook["sheets"]["Orders"] = workbook["sheets"]["Orders"].drop(columns=["TerritoryID"])
    result = tasks.load_staging(EXEC_ID)
    assert result["success"] is False and "TerritoryID" in result["error"]
    assert db.statements("executemany") == []


def test_load_staging_refuses_an_empty_sheet(db, workbook):
    workbook["sheets"]["Categories"] = workbook["sheets"]["Categories"].iloc[0:0]
    result = tasks.load_staging(EXEC_ID)
    assert result["success"] is False and "no data rows" in result["error"]
    assert db.statements("executemany") == []


@pytest.mark.parametrize("error", [FileNotFoundError("raw_data_source.xlsx"), PermissionError("locked"),
                                   ValueError("not an Excel file")])
def test_load_staging_reports_workbook_read_errors(db, monkeypatch, error):
    def broken(path):
        raise error

    monkeypatch.setattr(tasks, "read_excel_sheets", broken)
    result = tasks.load_staging(EXEC_ID)
    assert result["success"] is False and type(error).__name__ in result["error"]
    assert db.commits(0) == []


def test_load_staging_odbc_error_rolls_back_all_tables_and_audits_failure(db, workbook):
    db.raises.append(("staging_raw_Products", pyodbc.Error("22001", "string truncation"), 0))
    result = tasks.load_staging(EXEC_ID)
    assert result["success"] is False and "string truncation" in result["error"]
    assert db.commits(0) == [] and len(db.rollbacks(0)) == 1
    (log_event,) = db.task_logs()
    assert log_event[1] == 1 and log_event[3][11] == "FAILED" and log_event[3][6:11] == (0, 0, 0, 0, 0)


def test_load_staging_rejects_bad_execution_id(db, workbook):
    assert tasks.load_staging("x")["success"] is False
    assert db.connections == 0


# --------------------------------------------------------------------------- #
# validate_staging
# --------------------------------------------------------------------------- #
def stage_valid(db, **overrides):
    """Load the fake DB with one valid row per staging table (raw id 1)."""
    for table in STAGING_TABLES.values():
        row = {**MINIMAL[table], **overrides.get(table, {})}
        if table == "staging_raw_OrderDetails":
            row = {**row, "UnitPrice": Decimal(str(row["UnitPrice"])), "Discount": Decimal(str(row["Discount"]))}
        columns = ["staging_raw_id_sk", *COLUMN_SPECS[table]]
        db.staged[table] = (columns, [(1, *[row.get(c) for c in COLUMN_SPECS[table]])])


def test_validate_staging_all_valid(db):
    stage_valid(db)
    result = tasks.validate_staging(EXEC_ID)
    assert result == {"success": True, "rows_valid": 10, "rows_quarantined": 0}
    assert db.issue_inserts() == []
    (log_event,) = db.task_logs()
    assert log_event[3][1] == "validate_staging" and log_event[3][11] == "SUCCESS"
    assert log_event[3][6:11] == (10, 0, 0, 0, 0)
    assert len(db.commits()) == 1 and db.rollbacks() == []


def test_validate_staging_reads_only_this_executions_rows_with_bound_id(db):
    stage_valid(db)
    tasks.validate_staging(EXEC_ID)
    reads = [e for e in db.statements() if "ORDER BY staging_raw_id_sk" in e[2]]
    assert len(reads) == 10
    assert all(e[3] == (EXEC_ID,) and "execution_id = ?" in e[2] for e in reads)


def test_validate_staging_quarantines_bad_attribute_and_continues(db):
    stage_valid(db, staging_raw_OrderDetails={"Quantity": -5})
    result = tasks.validate_staging(EXEC_ID)
    assert result == {"success": True, "rows_valid": 9, "rows_quarantined": 1}
    (issue,) = db.issue_inserts()
    assert issue[:2] == (EXEC_ID, "staging_raw_OrderDetails")
    assert issue[2] == 1 and issue[3] == "Quantity" and issue[5] == "QUARANTINE" and issue[6] == "-5"
    (log_event,) = db.task_logs()
    assert log_event[3][6:11] == (10, 1, 0, 0, 1) and log_event[3][11] == "SUCCESS"
    assert len(db.commits()) == 1


def test_validate_staging_counts_a_row_once_even_with_several_bad_fields(db):
    stage_valid(db, staging_raw_OrderDetails={"Quantity": -5, "UnitPrice": Decimal("-1")})
    result = tasks.validate_staging(EXEC_ID)
    assert result["rows_quarantined"] == 1
    assert len(db.issue_inserts()) == 2


def test_validate_staging_quarantines_detail_without_order_header(db):
    stage_valid(db, staging_raw_OrderDetails={"OrderID": 99999})
    result = tasks.validate_staging(EXEC_ID)
    assert result["success"] is True and result["rows_quarantined"] == 1
    (issue,) = db.issue_inserts()
    assert issue[1] == "staging_raw_OrderDetails" and "order header" in issue[4]


def test_validate_staging_critical_failure_keeps_evidence_but_reports_failure(db):
    stage_valid(db)
    columns = db.staged["staging_raw_Shippers"][0]
    db.staged["staging_raw_Shippers"] = (columns, [(1, 1, "A", None), (2, 1, "B", None)])
    result = tasks.validate_staging(EXEC_ID)

    assert result["success"] is False and "Critical" in result["error"]
    assert result["rows_quarantined"] == 2
    issues = db.issue_inserts()
    assert len(issues) == 2 and {i[5] for i in issues} == {"CRITICAL"}
    assert {i[2] for i in issues} == {1, 2}
    (log_event,) = db.task_logs()
    assert log_event[3][11] == "FAILED"
    assert len(db.commits(0)) == 1  # issues and the FAILED log are committed as evidence


def test_validate_staging_missing_primary_key_is_critical(db):
    stage_valid(db, staging_raw_Orders={"OrderID": None})
    result = tasks.validate_staging(EXEC_ID)
    assert result["success"] is False
    assert any(i[1] == "staging_raw_Orders" and i[3] == "OrderID" and i[5] == "CRITICAL"
               for i in db.issue_inserts())


def test_validate_staging_does_not_duplicate_issues_recorded_at_load(db):
    stage_valid(db, staging_raw_OrderDetails={"Quantity": None})
    db.existing_issues = [("staging_raw_OrderDetails", 1, "Quantity", "QUARANTINE")]
    # NULL quantity is a valid nullable value, so validation adds nothing; the row stays quarantined once
    result = tasks.validate_staging(EXEC_ID)
    assert result == {"success": True, "rows_valid": 9, "rows_quarantined": 1}
    assert db.issue_inserts() == []


def test_validate_staging_counts_row_once_when_load_and_validation_both_flag_it(db):
    stage_valid(db, staging_raw_OrderDetails={"Quantity": -2})
    db.existing_issues = [("staging_raw_OrderDetails", 1, "UnitPrice", "QUARANTINE")]
    result = tasks.validate_staging(EXEC_ID)
    assert result["rows_quarantined"] == 1 and len(db.issue_inserts()) == 1


def test_validate_staging_critical_conversion_issue_from_load_halts(db):
    stage_valid(db)
    db.existing_issues = [("staging_raw_Orders", 1, "OrderID", "CRITICAL")]
    result = tasks.validate_staging(EXEC_ID)
    assert result["success"] is False and result["rows_quarantined"] == 1


def test_validate_staging_fails_when_a_staging_table_has_no_rows_for_the_run(db):
    stage_valid(db)
    columns = db.staged["staging_raw_Region"][0]
    db.staged["staging_raw_Region"] = (columns, [])
    result = tasks.validate_staging(EXEC_ID)
    assert result["success"] is False and "staging_raw_Region" in result["error"]
    assert db.commits(0) == [] and len(db.rollbacks(0)) == 1


def test_validate_staging_reports_odbc_error(db):
    stage_valid(db)
    db.raises.append(("staging_raw_Customers", pyodbc.Error("HY000", "read failed"), 0))
    result = tasks.validate_staging(EXEC_ID)
    assert result["success"] is False and "read failed" in result["error"]
    assert db.commits(0) == []


def test_validate_staging_audit_failure_is_surfaced(db):
    stage_valid(db)
    db.raises.append(("[audit].[task_logs]", pyodbc.Error("HY000", "audit write failed"), 0))
    result = tasks.validate_staging(EXEC_ID)
    assert result["success"] is False and "audit write failed" in result["error"]


def test_validate_staging_rejects_bad_execution_id(db):
    assert tasks.validate_staging("x")["success"] is False
    assert db.connections == 0


# --------------------------------------------------------------------------- #
# Contract-level checks
# --------------------------------------------------------------------------- #
def test_identifier_substitution_is_limited_to_allowed_names(db):
    tasks.run_dimension_task(EXEC_ID, DIM_TASK)
    assert "ORDER_DDS" in db.statements()[0][2] and "DimCategories" in db.statements()[0][2]


def test_public_function_names_match_the_contract():
    for name in ("register_pipeline_run", "complete_pipeline_run", "load_staging",
                 "validate_staging", "run_dimension_task", "run_fact_tasks"):
        assert callable(getattr(tasks, name))
    assert not hasattr(tasks, "run_fact_task")  # superseded by the paired run_fact_tasks
