"""End-to-end tests. Run one named scenario per freshly initialized test volume."""

from datetime import date, datetime
import subprocess
import sys

from openpyxl import load_workbook
import pytest

from tests.conftest import ROOT, STAGING_COUNTS


pytestmark = pytest.mark.integration
WORKBOOK = ROOT / "data" / "raw_data_source.xlsx"
START = "1996-01-01"
END = "1998-12-31"
SEED_ORDER = 990001


def _assert_completed(warehouse, execution_id):
    [(status, start, end, finished_at)] = warehouse(
        """
        SELECT status, start_date_param, end_date_param, ended_at
        FROM audit.pipeline_runs WHERE execution_id = ?
        """,
        execution_id,
    )
    assert (status, start, end) == ("SUCCESS", date.fromisoformat(START), date.fromisoformat(END))
    assert finished_at is not None

    task_rows = warehouse(
        "SELECT task_name, status FROM audit.task_logs WHERE execution_id = ?",
        execution_id,
    )
    task_names = {task for task, _ in task_rows}
    assert {"load_staging", "validate_staging", "update_fact", "update_fact_error"} <= task_names
    assert sum(name.startswith("update_dim_") for name in task_names) == 8
    assert all(status == "SUCCESS" for _, status in task_rows)


def _run_cli(warehouse):
    previous = set(warehouse("SELECT execution_id FROM audit.pipeline_runs"))
    result = subprocess.run(
        [sys.executable, "main.py", f"--start_date={START}", f"--end_date={END}"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=240,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    [(execution_id,)] = set(warehouse("SELECT execution_id FROM audit.pipeline_runs")) - previous
    execution_id = str(execution_id)
    _assert_completed(warehouse, execution_id)
    return execution_id


def _run_workbook(warehouse, monkeypatch, workbook):
    from pipeline_dimensional_data import config
    from pipeline_dimensional_data.flow import DimensionalDataFlow

    with monkeypatch.context() as override:
        override.setattr(config, "RAW_DATA_FILE", workbook)
        result = DimensionalDataFlow().exec(START, END)
    assert result["success"] is True, result
    execution_id = str(result["execution_id"])
    _assert_completed(warehouse, execution_id)
    return execution_id


def _fact_keys(warehouse):
    return warehouse("SELECT OrderID_NK, ProductID_NK FROM dbo.FactOrders ORDER BY OrderID_NK, ProductID_NK")


def _assert_fact_durable_keys(warehouse):
    assert warehouse(
        """
        SELECT fact.OrderID_NK, fact.ProductID_NK
        FROM dbo.FactOrders AS fact
        LEFT JOIN dbo.DimCustomers AS customer
            ON customer.CustomerID_TABLE_SK = fact.CustomerID_TABLE_SK_FK
        LEFT JOIN dbo.DimProducts AS product
            ON product.ProductID_TABLE_SK = fact.ProductID_TABLE_SK_FK
        WHERE customer.CustomerID_TABLE_SK IS NULL
           OR product.ProductID_TABLE_SK IS NULL
           OR fact.CustomerID_DURABLE_SK_FK IS NULL
           OR fact.ProductID_DURABLE_SK_FK IS NULL
           OR fact.CustomerID_DURABLE_SK_FK <> customer.CustomerID_DURABLE_SK
           OR fact.ProductID_DURABLE_SK_FK <> product.ProductID_DURABLE_SK
        """
    ) == []


def _seed_workbook(path, lines, customer=None):
    """Keep original dimensions, replace order sheets in a temporary workbook."""
    workbook = load_workbook(WORKBOOK)
    orders = workbook["Orders"]
    headers = [cell.value for cell in orders[1]]
    header = dict(zip(headers, (cell.value for cell in orders[2])))
    header.update(
        OrderID=SEED_ORDER,
        OrderDate=datetime(1997, 1, 1),
        RequiredDate=datetime(1997, 1, 15),
        ShippedDate=datetime(1997, 1, 5),
    )
    if customer is not None:
        header["CustomerID"] = customer
    orders.delete_rows(2, orders.max_row - 1)
    orders.append([header[column] for column in headers])

    details = workbook["OrderDetails"]
    detail_headers = [cell.value for cell in details[1]]
    details.delete_rows(2, details.max_row - 1)
    for product_id, quantity in enumerate(lines, start=1):
        values = dict(OrderID=SEED_ORDER, ProductID=product_id, UnitPrice=10, Quantity=quantity, Discount=0)
        details.append([values[column] for column in detail_headers])
    workbook.save(path)
    return header["CustomerID"]


def test_workbook_load_and_rerun(warehouse):
    first = _run_cli(warehouse)
    for sheet, count in STAGING_COUNTS.items():
        assert warehouse(
            f"SELECT COUNT(*) FROM dbo.staging_raw_{sheet} WHERE execution_id = ?", first
        ) == [(count,)], sheet
    expected = warehouse(
        """
        SELECT detail.OrderID, detail.ProductID
        FROM dbo.staging_raw_OrderDetails AS detail
        JOIN dbo.staging_raw_Orders AS orders
            ON orders.OrderID = detail.OrderID AND orders.execution_id = detail.execution_id
        WHERE detail.execution_id = ?
        ORDER BY detail.OrderID, detail.ProductID
        """,
        first,
    )
    assert len(expected) == 2155 and len({order_id for order_id, _ in expected}) == 830
    assert _fact_keys(warehouse) == expected
    _assert_fact_durable_keys(warehouse)
    assert warehouse("SELECT COUNT(*) FROM dbo.fact_error") == [(0,)]
    assert warehouse("SELECT COUNT(*) FROM audit.staging_issues WHERE execution_id = ?", first) == [(0,)]
    assert warehouse(
        """
        SELECT COUNT(*)
        FROM dbo.FactOrders AS fact
        JOIN dbo.Dim_SOR AS sor ON sor.SOR_SK = fact.SOR_SK
        JOIN dbo.staging_raw_OrderDetails AS detail
            ON detail.staging_raw_id_sk = fact.staging_raw_id_sk
            AND detail.OrderID = fact.OrderID_NK AND detail.ProductID = fact.ProductID_NK
        WHERE sor.staging_raw_table_name = 'staging_raw_OrderDetails' AND detail.execution_id = ?
        """,
        first,
    ) == [(2155,)]
    before = warehouse("SELECT * FROM dbo.FactOrders ORDER BY OrderID_NK, ProductID_NK")
    second = _run_cli(warehouse)
    assert second != first
    _assert_fact_durable_keys(warehouse)
    assert warehouse("SELECT * FROM dbo.FactOrders ORDER BY OrderID_NK, ProductID_NK") == before
    assert warehouse("SELECT COUNT(*) FROM dbo.fact_error") == [(0,)]
    changes = warehouse(
        """
        SELECT task_name, rows_inserted, rows_updated, rows_deleted
        FROM audit.task_logs
        WHERE execution_id = ? AND
            (task_name LIKE 'update[_]dim[_]%' OR task_name IN ('update_fact', 'update_fact_error'))
        """,
        second,
    )
    assert {row[0] for row in changes} >= {"update_fact", "update_fact_error"}
    assert all(row[1:] == (0, 0, 0) for row in changes), changes


def test_quarantines_one_of_four_lines(warehouse, tmp_path, monkeypatch):
    path = tmp_path / "quarantine.xlsx"
    _seed_workbook(path, [2, 2, 2, 0])
    execution_id = _run_workbook(warehouse, monkeypatch, path)
    assert warehouse(
        """
        SELECT ProductID, Quantity FROM dbo.staging_raw_OrderDetails
        WHERE execution_id = ? AND OrderID = ?
        ORDER BY ProductID
        """,
        execution_id, SEED_ORDER,
    ) == [(1, 2), (2, 2), (3, 2), (4, 0)]
    assert _fact_keys(warehouse) == [(SEED_ORDER, p) for p in (1, 2, 3)]
    assert warehouse("SELECT COUNT(*) FROM dbo.fact_error") == [(0,)]
    assert warehouse(
        """
        SELECT DISTINCT detail.ProductID
        FROM audit.staging_issues AS issue
        JOIN dbo.staging_raw_OrderDetails AS detail
            ON detail.staging_raw_id_sk = issue.staging_raw_id_sk
            AND detail.execution_id = issue.execution_id
        WHERE issue.execution_id = ?
            AND issue.source_table = 'staging_raw_OrderDetails'
            AND issue.field_name = 'Quantity'
            AND issue.severity = 'QUARANTINE'
        """,
        execution_id,
    ) == [(4,)]


def test_fact_error_is_resolved_after_customer_repair(warehouse, tmp_path, monkeypatch):
    bad_path = tmp_path / "unresolved.xlsx"
    good_path = tmp_path / "repaired.xlsx"
    valid_customer = _seed_workbook(good_path, [2])
    assert valid_customer and valid_customer != "ZZZZZ"
    _seed_workbook(bad_path, [2], customer="ZZZZZ")
    first = _run_workbook(warehouse, monkeypatch, bad_path)
    assert _fact_keys(warehouse) == []
    [(customer, reason)] = warehouse(
        """
        SELECT CustomerID_NK, ErrorReason
        FROM dbo.fact_error
        WHERE OrderID_NK = ? AND ProductID_NK = 1
        """,
        SEED_ORDER,
    )
    assert customer == "ZZZZZ" and reason and "customer" in reason.lower()
    assert warehouse("SELECT COUNT(*) FROM audit.staging_issues WHERE execution_id = ?", first) == [(0,)]

    _run_workbook(warehouse, monkeypatch, good_path)
    assert _fact_keys(warehouse) == [(SEED_ORDER, 1)]
    assert warehouse("SELECT COUNT(*) FROM dbo.fact_error WHERE OrderID_NK = ?", SEED_ORDER) == [(0,)]


def _change_source(sheet, key, attribute, value):
    rows = sheet.iter_rows()
    headers = [cell.value for cell in next(rows)]
    target_column = headers.index(attribute)
    for row in rows:
        if row[0].value == key:
            row[target_column].value = value
            return
    pytest.fail(f"Missing fixture key {key!r} in {sheet.title}.")


def test_group1_scd1_scd2_scd3_changes(warehouse, tmp_path, monkeypatch):
    source = tmp_path / "initial.xlsx"
    altered_source = tmp_path / "altered.xlsx"
    _seed_workbook(source, [2])
    initial = load_workbook(source)
    # A new category without dependent products can be safely removed on the next load.
    initial["Categories"].append([990001, "Test category", "Unreferenced staging fixture"])
    initial.save(source)
    _run_workbook(warehouse, monkeypatch, source)
    assert warehouse("SELECT COUNT(*) FROM dbo.DimCategories WHERE CategoryID_NK = 990001") == [(1,)]
    [(region_key, old_region)] = warehouse(
        "SELECT RegionID_DURABLE_SK, RegionDescription FROM dbo.DimRegion WHERE RegionID_NK = 1"
    )
    [(customer_version, customer_key, old_city)] = warehouse(
        """
        SELECT CustomerID_TABLE_SK, CustomerID_DURABLE_SK, City
        FROM dbo.DimCustomers WHERE CustomerID_NK = 'ALFKI' AND IsCurrent = 1
        """
    )
    [(territory_key, old_description)] = warehouse(
        """
        SELECT TerritoryID_DURABLE_SK, TerritoryDescription
        FROM dbo.DimTerritories WHERE TerritoryID_NK = '01581'
        """
    )
    assert old_region != "Test Region" and old_city != "Test City" and old_description != "Test Territory"

    altered = load_workbook(source)
    altered["Categories"].delete_rows(altered["Categories"].max_row)
    _change_source(altered["Region"], 1, "RegionDescription", "Test Region")
    _change_source(altered["Customers"], "ALFKI", "City", "Test City")
    _change_source(altered["Territories"], "01581", "TerritoryDescription", "Test Territory")
    altered.save(altered_source)
    _run_workbook(warehouse, monkeypatch, altered_source)

    assert warehouse("SELECT COUNT(*) FROM dbo.DimCategories WHERE CategoryID_NK = 990001") == [(0,)]
    assert warehouse(
        "SELECT RegionID_DURABLE_SK, RegionDescription FROM dbo.DimRegion WHERE RegionID_NK = 1"
    ) == [(region_key, "Test Region")]
    versions = warehouse(
        """
        SELECT CustomerID_TABLE_SK, CustomerID_DURABLE_SK, City, IsCurrent
        FROM dbo.DimCustomers WHERE CustomerID_NK = 'ALFKI' ORDER BY IsCurrent
        """
    )
    assert len(versions) == 2
    assert versions[0] == (customer_version, customer_key, old_city, False)
    assert versions[1][0] != customer_version
    assert versions[1][1:] == (customer_key, "Test City", True)
    assert warehouse(
        """
        SELECT TerritoryID_DURABLE_SK, TerritoryDescription, TerritoryDescription_Prev1
        FROM dbo.DimTerritories WHERE TerritoryID_NK = '01581'
        """
    ) == [(territory_key, "Test Territory", old_description)]


def _append_fixture_row(sheet, **overrides):
    headers = [cell.value for cell in sheet[1]]
    assert overrides.keys() <= set(headers)
    original = dict(zip(headers, (cell.value for cell in sheet[2])))
    original.update(overrides)
    sheet.append([original[column] for column in headers])


def test_supplier_scd4_change_and_removal(warehouse, tmp_path, monkeypatch):
    source = tmp_path / "suppliers.xlsx"
    _seed_workbook(source, [2])
    workbook = load_workbook(source)
    supplier = 990001
    suppliers = workbook["Suppliers"]
    # Keep existing product references intact while testing a supplier's lifecycle.
    _append_fixture_row(suppliers, SupplierID=supplier, CompanyName="Test Supplier")
    workbook.save(source)
    _run_workbook(warehouse, monkeypatch, source)

    def current():
        return warehouse(
            """SELECT SupplierID_DURABLE_SK, CompanyName
               FROM dbo.DimSuppliers_Current WHERE SupplierID_NK = ?""",
            supplier,
        )

    def history():
        return warehouse(
            """SELECT SupplierID_TABLE_SK, SupplierID_DURABLE_SK, CompanyName,
                      IsCurrent, ValidTo
               FROM dbo.DimSuppliers_History WHERE SupplierID_NK = ?
               ORDER BY SupplierID_TABLE_SK""",
            supplier,
        )

    [(durable_key, company)] = current()
    [(original_version, original_key, original_company, is_current, valid_to)] = history()
    assert (original_key, original_company, is_current, valid_to) == (durable_key, company, True, None)

    changed_company = "Test Supplier Updated"
    _change_source(suppliers, supplier, "CompanyName", changed_company)
    workbook.save(source)
    _run_workbook(warehouse, monkeypatch, source)
    assert current() == [(durable_key, changed_company)]
    [old, new] = history()
    assert old[:4] == (original_version, durable_key, company, False)
    assert old[4] is not None
    assert new[0] != original_version
    assert new[1:] == (durable_key, changed_company, True, None)

    suppliers.delete_rows(suppliers.max_row)
    workbook.save(source)
    _run_workbook(warehouse, monkeypatch, source)
    assert current() == []
    [closed_old, closed_new] = history()
    assert closed_old == old
    assert closed_new[:4] == (new[0], durable_key, changed_company, False)
    assert closed_new[4] is not None


def test_missing_employee_cascades_and_archives_facts(warehouse, tmp_path, monkeypatch):
    source = tmp_path / "employee-removal.xlsx"
    _seed_workbook(source, [2, 3])
    workbook = load_workbook(source)
    employee = 990001
    control_order = SEED_ORDER + 1
    employees = workbook["Employees"]
    _append_fixture_row(employees, EmployeeID=employee, ReportsTo=None)
    _append_fixture_row(workbook["Orders"], OrderID=control_order)
    _change_source(workbook["Orders"], SEED_ORDER, "EmployeeID", employee)
    _append_fixture_row(workbook["OrderDetails"], OrderID=control_order)
    workbook.save(source)
    _run_workbook(warehouse, monkeypatch, source)
    assert _fact_keys(warehouse) == [(SEED_ORDER, 1), (SEED_ORDER, 2), (control_order, 1)]
    _assert_fact_durable_keys(warehouse)

    [(employee_key,)] = warehouse(
        "SELECT EmployeeID_DURABLE_SK FROM dbo.DimEmployees WHERE EmployeeID_NK = ?",
        employee,
    )
    fact_query = """SELECT FactOrders_SK, OrderID_NK, ProductID_NK, EmployeeID_DURABLE_SK_FK
                    FROM dbo.FactOrders WHERE OrderID_NK = ? ORDER BY ProductID_NK"""
    affected = warehouse(fact_query, SEED_ORDER)
    assert len(affected) == 2 and all(row[3] == employee_key for row in affected)
    control = warehouse(fact_query, control_order)
    assert len(control) == 1 and control[0][3] != employee_key

    # Leave the order lines in the source. Only the employee disappears.
    employees.delete_rows(employees.max_row)
    workbook.save(source)
    _run_workbook(warehouse, monkeypatch, source)
    assert warehouse(
        "SELECT EmployeeID_DURABLE_SK FROM dbo.DimEmployees WHERE EmployeeID_NK = ?", employee
    ) == []
    assert warehouse(
        "SELECT EmployeeID_DURABLE_SK FROM dbo.DimEmployees_deleted WHERE EmployeeID_NK = ?", employee
    ) == [(employee_key,)]
    assert warehouse(fact_query, SEED_ORDER) == []
    assert warehouse(
        """SELECT FactOrders_SK, OrderID_NK, ProductID_NK, EmployeeID_DURABLE_SK_FK
           FROM dbo.FactOrders_deleted WHERE OrderID_NK = ? ORDER BY ProductID_NK""",
        SEED_ORDER,
    ) == affected
    assert warehouse(fact_query, control_order) == control
    assert warehouse(
        "SELECT COUNT(*) FROM dbo.FactOrders_deleted WHERE OrderID_NK = ?", control_order
    ) == [(0,)]
    _assert_fact_durable_keys(warehouse)
