"""Additional live review scenarios. Run each on a fresh test volume."""

from datetime import datetime
import shutil

import pytest
from openpyxl import load_workbook

from tests.test_integration import (
    END, SEED_ORDER, START, _append_fixture_row, _change_source,
    _fact_keys, _run_workbook, _seed_workbook,
)

pytestmark = pytest.mark.integration


def _two_orders(path, **control_fields):
    _seed_workbook(path, [2])
    workbook = load_workbook(path)
    _append_fixture_row(workbook["Orders"], OrderID=SEED_ORDER + 1, **control_fields)
    _append_fixture_row(workbook["OrderDetails"], OrderID=SEED_ORDER + 1)
    return workbook


def test_territory_source_removal_archives_only_its_fact(warehouse, tmp_path, monkeypatch):
    path = tmp_path / "territory.xlsx"
    workbook = _two_orders(path)
    territories = workbook["Territories"]
    _append_fixture_row(territories, TerritoryID="99001")
    _change_source(workbook["Orders"], SEED_ORDER, "TerritoryID", "99001")
    workbook.save(path)
    _run_workbook(warehouse, monkeypatch, path)
    assert _fact_keys(warehouse) == [(SEED_ORDER, 1), (SEED_ORDER + 1, 1)]
    [(fact_key, territory_key)] = warehouse(
        "SELECT FactOrders_SK, TerritoryID_DURABLE_SK_FK FROM dbo.FactOrders WHERE OrderID_NK = ?",
        SEED_ORDER,
    )
    control = warehouse("SELECT * FROM dbo.FactOrders WHERE OrderID_NK = ?", SEED_ORDER + 1)

    territories.delete_rows(territories.max_row)
    workbook.save(path)
    _run_workbook(warehouse, monkeypatch, path)
    assert warehouse("SELECT COUNT(*) FROM dbo.DimTerritories WHERE TerritoryID_NK = '99001'") == [(0,)]
    assert warehouse(
        "SELECT TerritoryID_DURABLE_SK FROM dbo.DimTerritories_deleted WHERE TerritoryID_NK = '99001'"
    ) == [(territory_key,)]
    assert warehouse(
        "SELECT FactOrders_SK, TerritoryID_DURABLE_SK_FK FROM dbo.FactOrders_deleted WHERE OrderID_NK = ?",
        SEED_ORDER,
    ) == [(fact_key, territory_key)]
    assert _fact_keys(warehouse) == [(SEED_ORDER + 1, 1)]
    assert warehouse("SELECT * FROM dbo.FactOrders WHERE OrderID_NK = ?", SEED_ORDER + 1) == control


def test_invalidated_fact_respects_date_window(warehouse, tmp_path, monkeypatch):
    from pipeline_dimensional_data import tasks
    from pipeline_dimensional_data.flow import DimensionalDataFlow

    path = tmp_path / "window.xlsx"
    workbook = _two_orders(
        path, OrderDate=datetime(1997, 2, 1),
        RequiredDate=datetime(1997, 2, 15), ShippedDate=datetime(1997, 2, 5),
    )
    workbook.save(path)
    _run_workbook(warehouse, monkeypatch, path)
    assert _fact_keys(warehouse) == [(SEED_ORDER, 1), (SEED_ORDER + 1, 1)]
    control = warehouse("SELECT * FROM dbo.FactOrders WHERE OrderID_NK = ?", SEED_ORDER + 1)

    _change_source(workbook["Orders"], SEED_ORDER, "CustomerID", "ZZZZZ")
    _change_source(workbook["Orders"], SEED_ORDER + 1, "CustomerID", "ZZZZZ")
    workbook.save(path)
    with monkeypatch.context() as override:
        override.setattr(tasks, "RAW_DATA_FILE", path)
        result = DimensionalDataFlow().exec("1997-01-01", "1997-01-31")

    assert result["success"] is True, result
    assert _fact_keys(warehouse) == [(SEED_ORDER + 1, 1)]
    assert warehouse(
        "SELECT OrderID_NK, ProductID_NK, CustomerID_NK FROM dbo.fact_error"
    ) == [(SEED_ORDER, 1, "ZZZZZ")]
    assert warehouse("SELECT * FROM dbo.FactOrders WHERE OrderID_NK = ?", SEED_ORDER + 1) == control


def test_fact_error_failure_rolls_back_live_fact_write(warehouse, tmp_path, monkeypatch):
    from pipeline_dimensional_data import tasks
    from pipeline_dimensional_data.flow import DimensionalDataFlow

    path = tmp_path / "rollback.xlsx"
    _seed_workbook(path, [2])
    queries = tmp_path / "queries"
    shutil.copytree(tasks.QUERIES_DIR, queries)
    (queries / "update_fact_error.sql").write_text(
        """
        SET NOCOUNT ON;
        DECLARE @execution_id UNIQUEIDENTIFIER = ?;
        DECLARE @start_date DATE = ?;
        DECLARE @end_date DATE = ?;
        IF EXISTS (SELECT 1 FROM dbo.FactOrders WHERE OrderID_NK = 990001)
            THROW 51030, 'Intentional failure after fact write', 1;
        THROW 51031, 'Fact write was not visible before the failure', 1;
        """,
        encoding="utf-8",
    )

    with monkeypatch.context() as override:
        override.setattr(tasks, "RAW_DATA_FILE", path)
        override.setattr(tasks, "QUERIES_DIR", queries)
        result = DimensionalDataFlow().exec(START, END)

    assert result["success"] is False, result
    execution_id = str(result["execution_id"])
    [(status, error)] = warehouse(
        "SELECT status, error_message FROM audit.pipeline_runs WHERE execution_id = ?", execution_id
    )
    assert status == "FAILED"
    assert error and "Intentional failure after fact write" in error
    assert _fact_keys(warehouse) == []
    assert warehouse("SELECT COUNT(*) FROM dbo.fact_error") == [(0,)]
