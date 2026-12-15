"""Unit tests for pipeline_dimensional_data.validators (no database needed).

Run from the project root:  python -m pytest tests/test_validators.py -v
"""

import sys
from datetime import datetime
from decimal import Decimal
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from pipeline_dimensional_data import validators as v  # noqa: E402
from pipeline_dimensional_data.validators import (  # noqa: E402
    COLUMN_SPECS,
    MODEL_REGISTRY,
    PRIMARY_KEY_FIELDS,
    coerce_row,
    find_orphan_details,
    merge_invalid,
    validate_rows,
)

RAW_DATA_FILE = PROJECT_ROOT / "data" / "raw_data_source.xlsx"


# --------------------------------------------------------------------------- #
# One valid row per sheet (native database types)
# --------------------------------------------------------------------------- #
VALID_ROWS = {
    "staging_raw_Categories": {
        "CategoryID": 1, "CategoryName": "Beverages", "Description": "Soft drinks",
    },
    "staging_raw_Customers": {
        "CustomerID": "ALFKI", "CompanyName": "Alfreds Futterkiste", "ContactName": "Maria Anders",
        "ContactTitle": "Sales Representative", "Address": "Obere Str. 57", "City": "Berlin",
        "Region": None, "PostalCode": "12209", "Country": "Germany",
        "Phone": "030-0074321", "Fax": None,
    },
    "staging_raw_Employees": {
        "EmployeeID": 1, "LastName": "Davolio", "FirstName": "Nancy", "Title": "Sales Representative",
        "TitleOfCourtesy": "Ms.", "BirthDate": datetime(1948, 12, 8), "HireDate": datetime(1992, 5, 1),
        "Address": "507 20th Ave. E.", "City": "Seattle", "Region": "WA", "PostalCode": "98122",
        "Country": "USA", "HomePhone": "(206) 555-9857", "Extension": "5467", "Notes": "Notes",
        "ReportsTo": 2, "PhotoPath": "http://accweb/emmployees/davolio.bmp",
    },
    "staging_raw_OrderDetails": {
        "OrderID": 10248, "ProductID": 11, "UnitPrice": Decimal("14.0000"),
        "Quantity": 12, "Discount": Decimal("0.0500"),
    },
    "staging_raw_Orders": {
        "OrderID": 10248, "CustomerID": "VINET", "EmployeeID": 5,
        "OrderDate": datetime(1996, 7, 4), "RequiredDate": datetime(1996, 8, 1),
        "ShippedDate": datetime(1996, 7, 16), "ShipVia": 3, "Freight": Decimal("32.38"),
        "ShipName": "Vins et alcools Chevalier", "ShipAddress": "59 rue de l'Abbaye",
        "ShipCity": "Reims", "ShipRegion": None, "ShipPostalCode": "51100",
        "ShipCountry": "France", "TerritoryID": "01581",
    },
    "staging_raw_Products": {
        "ProductID": 1, "ProductName": "Chai", "SupplierID": 1, "CategoryID": 1,
        "QuantityPerUnit": "10 boxes x 20 bags", "UnitPrice": Decimal("18.0000"),
        "UnitsInStock": 39, "UnitsOnOrder": 0, "ReorderLevel": 10, "Discontinued": False,
    },
    "staging_raw_Region": {
        "RegionID": 1, "RegionDescription": "Eastern", "RegionCategory": "Gold",
        "RegionImportance": "High",
    },
    "staging_raw_Shippers": {"ShipperID": 1, "CompanyName": "Speedy Express", "Phone": "(503) 555-9831"},
    "staging_raw_Suppliers": {
        "SupplierID": 1, "CompanyName": "Exotic Liquids", "ContactName": "Charlotte Cooper",
        "ContactTitle": "Purchasing Manager", "Address": "49 Gilbert St.", "City": "London",
        "Region": None, "PostalCode": "EC1 4SD", "Country": "UK", "Phone": "(171) 555-2222",
        "Fax": None, "HomePage": None,
    },
    "staging_raw_Territories": {
        "TerritoryID": "01581", "TerritoryDescription": "Westboro", "TerritoryCode": "WE", "RegionID": 1,
    },
}


def make_row(table, raw_id=1, **overrides):
    row = {"staging_raw_id_sk": raw_id, **VALID_ROWS[table]}
    row.update(overrides)
    return row


def only_error(result):
    assert len(result["invalid"]) == 1
    errors = result["invalid"][0]["errors"]
    assert len(errors) == 1
    return errors[0]


# --------------------------------------------------------------------------- #
# Registry consistency
# --------------------------------------------------------------------------- #
def test_registry_covers_ten_tables_and_matches_column_specs():
    assert len(MODEL_REGISTRY) == 10
    assert set(MODEL_REGISTRY) == set(PRIMARY_KEY_FIELDS) == set(COLUMN_SPECS) == set(VALID_ROWS)
    for table, model in MODEL_REGISTRY.items():
        assert list(model.model_fields) == list(COLUMN_SPECS[table])
        assert set(PRIMARY_KEY_FIELDS[table]) <= set(model.model_fields)


def test_sheet_names_are_accepted_and_unknown_tables_rejected():
    result = validate_rows("Territories", [make_row("staging_raw_Territories")])
    assert len(result["valid"]) == 1
    with pytest.raises(ValueError):
        validate_rows("staging_raw_Nope", [])


def test_every_row_needs_a_raw_id():
    with pytest.raises(ValueError):
        validate_rows("staging_raw_Region", [dict(VALID_ROWS["staging_raw_Region"])])


# --------------------------------------------------------------------------- #
# Valid rows
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("table", sorted(VALID_ROWS))
def test_valid_row_passes_for_every_sheet(table):
    result = validate_rows(table, [make_row(table)])
    assert result == {"valid": [make_row(table)], "invalid": [], "halt": False}


def test_empty_batch_is_valid():
    assert validate_rows("staging_raw_Region", []) == {"valid": [], "invalid": [], "halt": False}


def test_extra_metadata_columns_are_ignored():
    row = make_row("staging_raw_Region", execution_id="abc", source_row_number=2)
    assert validate_rows("staging_raw_Region", [row])["halt"] is False


def test_blank_reports_to_is_valid():
    row = make_row("staging_raw_Employees", ReportsTo=None)
    assert validate_rows("staging_raw_Employees", [row])["invalid"] == []


def test_blank_shipped_date_is_valid():
    row = make_row("staging_raw_Orders", ShippedDate=None)
    assert validate_rows("staging_raw_Orders", [row])["invalid"] == []


def test_territory_id_text_keeps_leading_zero_in_both_sheets():
    territories = validate_rows("staging_raw_Territories", [make_row("staging_raw_Territories")])
    orders = validate_rows("staging_raw_Orders", [make_row("staging_raw_Orders")])
    assert territories["valid"][0]["TerritoryID"] == "01581"
    assert orders["valid"][0]["TerritoryID"] == "01581"


def test_territory_id_integer_is_rejected_not_coerced():
    result = validate_rows("staging_raw_Territories", [make_row("staging_raw_Territories", TerritoryID=1581)])
    error = only_error(result)
    assert error["field"] == "TerritoryID"
    assert error["severity"] == "CRITICAL"
    assert result["halt"] is True


def test_orders_territory_id_integer_is_quarantined():
    result = validate_rows("staging_raw_Orders", [make_row("staging_raw_Orders", TerritoryID=1581)])
    assert only_error(result)["field"] == "TerritoryID"
    assert result["halt"] is False


@pytest.mark.parametrize("field", ["CustomerID", "EmployeeID", "ShipVia", "TerritoryID"])
def test_unmatched_or_null_order_references_stay_valid_for_fact_error(field):
    # A well-formed unmatched value (or NULL) is routed to fact_error by SQL, not rejected here.
    for value in (None, {"CustomerID": "ZZZZZ", "EmployeeID": 999, "ShipVia": 99, "TerritoryID": "99999"}[field]):
        row = make_row("staging_raw_Orders", **{field: value})
        assert validate_rows("staging_raw_Orders", [row])["invalid"] == []


# --------------------------------------------------------------------------- #
# CRITICAL cases: missing/malformed primary keys and duplicates
# --------------------------------------------------------------------------- #
PK_CASES = [
    ("staging_raw_Categories", "CategoryID"),
    ("staging_raw_Customers", "CustomerID"),
    ("staging_raw_Employees", "EmployeeID"),
    ("staging_raw_OrderDetails", "OrderID"),
    ("staging_raw_OrderDetails", "ProductID"),
    ("staging_raw_Orders", "OrderID"),
    ("staging_raw_Products", "ProductID"),
    ("staging_raw_Region", "RegionID"),
    ("staging_raw_Shippers", "ShipperID"),
    ("staging_raw_Suppliers", "SupplierID"),
    ("staging_raw_Territories", "TerritoryID"),
]


@pytest.mark.parametrize("table,field", PK_CASES)
def test_missing_primary_key_is_critical_and_halts(table, field):
    result = validate_rows(table, [make_row(table, **{field: None})])
    error = only_error(result)
    assert error["field"] == field
    assert error["severity"] == "CRITICAL"
    assert result["halt"] is True
    assert result["valid"] == []
    assert result["invalid"][0]["staging_raw_id_sk"] == 1


@pytest.mark.parametrize(
    "table,field,value",
    [
        ("staging_raw_Categories", "CategoryID", 0),
        ("staging_raw_Categories", "CategoryID", -3),
        ("staging_raw_Categories", "CategoryID", "1"),
        ("staging_raw_Orders", "OrderID", 1.5),
        ("staging_raw_OrderDetails", "ProductID", True),
        ("staging_raw_Customers", "CustomerID", ""),
        ("staging_raw_Customers", "CustomerID", " ALFKI"),
        ("staging_raw_Customers", "CustomerID", "TOOLONGKEY01"),
        ("staging_raw_Territories", "TerritoryID", "123456"),
    ],
)
def test_malformed_primary_key_is_critical(table, field, value):
    result = validate_rows(table, [make_row(table, **{field: value})])
    assert only_error(result)["severity"] == "CRITICAL"
    assert result["halt"] is True


def test_duplicate_primary_key_marks_every_row_critical():
    rows = [make_row("staging_raw_Shippers", 1), make_row("staging_raw_Shippers", 2),
            make_row("staging_raw_Shippers", 3, ShipperID=2)]
    result = validate_rows("staging_raw_Shippers", rows)
    assert result["halt"] is True
    assert [entry["staging_raw_id_sk"] for entry in result["invalid"]] == [1, 2]
    for entry in result["invalid"]:
        assert entry["errors"][0]["severity"] == "CRITICAL"
        assert "Duplicate" in entry["errors"][0]["reason"]
    assert [row["staging_raw_id_sk"] for row in result["valid"]] == [3]


def test_duplicate_composite_key_in_order_details():
    rows = [make_row("staging_raw_OrderDetails", 1), make_row("staging_raw_OrderDetails", 2),
            make_row("staging_raw_OrderDetails", 3, ProductID=12)]
    result = validate_rows("staging_raw_OrderDetails", rows)
    assert result["halt"] is True
    assert {entry["staging_raw_id_sk"] for entry in result["invalid"]} == {1, 2}
    assert result["invalid"][0]["errors"][0]["field"] == "OrderID,ProductID"


def test_same_order_with_different_products_is_not_a_duplicate():
    rows = [make_row("staging_raw_OrderDetails", 1), make_row("staging_raw_OrderDetails", 2, ProductID=12)]
    assert validate_rows("staging_raw_OrderDetails", rows)["halt"] is False


@pytest.mark.parametrize("second_id", ["alfki", "ALFKI "])
def test_text_key_duplicates_follow_sql_server_collation(second_id):
    rows = [make_row("staging_raw_Customers", 1), make_row("staging_raw_Customers", 2, CustomerID=second_id)]
    result = validate_rows("staging_raw_Customers", rows)
    # "ALFKI " fails the key format check itself; "alfki" is a case-insensitive duplicate.
    assert result["halt"] is True


def test_rows_with_unusable_keys_do_not_trigger_duplicate_errors():
    rows = [make_row("staging_raw_Region", 1, RegionID=None), make_row("staging_raw_Region", 2, RegionID=None)]
    result = validate_rows("staging_raw_Region", rows)
    assert all(len(entry["errors"]) == 1 for entry in result["invalid"])


# --------------------------------------------------------------------------- #
# QUARANTINE cases: invalid attributes with a safe batch
# --------------------------------------------------------------------------- #
QUARANTINE_CASES = [
    ("staging_raw_Categories", "CategoryName", "x" * 51),
    ("staging_raw_Customers", "PostalCode", "x" * 21),
    ("staging_raw_Customers", "CompanyName", 123),
    ("staging_raw_Employees", "BirthDate", "1948-12-08"),
    ("staging_raw_Employees", "HireDate", datetime(1940, 1, 1)),
    ("staging_raw_Employees", "ReportsTo", 1),
    ("staging_raw_Employees", "Extension", "x" * 11),
    ("staging_raw_OrderDetails", "UnitPrice", Decimal("-1.0000")),
    ("staging_raw_OrderDetails", "UnitPrice", 18.5),
    ("staging_raw_OrderDetails", "Quantity", -5),
    ("staging_raw_OrderDetails", "Quantity", 0),
    ("staging_raw_OrderDetails", "Quantity", None),
    ("staging_raw_OrderDetails", "UnitPrice", Decimal("0.0000")),
    ("staging_raw_OrderDetails", "UnitPrice", None),
    ("staging_raw_OrderDetails", "Quantity", "twelve"),
    ("staging_raw_OrderDetails", "Discount", Decimal("1.5000")),
    ("staging_raw_OrderDetails", "Discount", Decimal("-0.1000")),
    ("staging_raw_Orders", "OrderDate", None),
    ("staging_raw_Orders", "OrderDate", "1996-07-04"),
    ("staging_raw_Orders", "ShippedDate", datetime(1996, 7, 1)),
    ("staging_raw_Orders", "Freight", Decimal("-2.00")),
    ("staging_raw_Orders", "Freight", Decimal("1.234")),
    ("staging_raw_Orders", "TerritoryID", "123456"),
    ("staging_raw_Orders", "CustomerID", "x" * 11),
    ("staging_raw_Products", "ProductName", "x" * 101),
    ("staging_raw_Products", "UnitsInStock", -1),
    ("staging_raw_Products", "Discontinued", "no"),
    ("staging_raw_Products", "UnitPrice", Decimal("-0.5000")),
    ("staging_raw_Region", "RegionDescription", "x" * 51),
    ("staging_raw_Shippers", "Phone", "x" * 31),
    ("staging_raw_Suppliers", "CompanyName", "x" * 101),
    ("staging_raw_Territories", "TerritoryCode", "x" * 11),
    ("staging_raw_Territories", "RegionID", "one"),
]


@pytest.mark.parametrize("table,field,value", QUARANTINE_CASES)
def test_invalid_attribute_is_quarantined_without_halting(table, field, value):
    result = validate_rows(table, [make_row(table, **{field: value})])
    error = only_error(result)
    assert error["field"] == field
    assert error["severity"] == "QUARANTINE"
    assert result["halt"] is False
    assert result["valid"] == []


def test_error_carries_original_value_and_reason():
    result = validate_rows("staging_raw_OrderDetails", [make_row("staging_raw_OrderDetails", Quantity="twelve")])
    error = only_error(result)
    assert error["original_value"] == "twelve"
    assert error["reason"]


def test_null_required_value_has_clear_reason():
    result = validate_rows("staging_raw_Orders", [make_row("staging_raw_Orders", OrderDate=None)])
    error = only_error(result)
    assert "required" in error["reason"].lower()
    assert error["original_value"] is None


def test_several_bad_fields_give_one_invalid_entry_with_several_errors():
    row = make_row("staging_raw_OrderDetails", UnitPrice=Decimal("-1"), Quantity=-1, Discount=Decimal("2"))
    result = validate_rows("staging_raw_OrderDetails", [row])
    assert len(result["invalid"]) == 1
    assert {e["field"] for e in result["invalid"][0]["errors"]} == {"UnitPrice", "Quantity", "Discount"}


def test_controlled_batch_three_valid_one_invalid():
    rows = [make_row("staging_raw_Products", i, ProductID=i) for i in (1, 2, 3)]
    rows.append(make_row("staging_raw_Products", 4, ProductID=4, UnitsInStock=-9))
    result = validate_rows("staging_raw_Products", rows)
    assert [r["staging_raw_id_sk"] for r in result["valid"]] == [1, 2, 3]
    assert [r["staging_raw_id_sk"] for r in result["invalid"]] == [4]
    assert result["halt"] is False


def test_critical_and_quarantine_in_same_batch_halts():
    rows = [make_row("staging_raw_Region", 1, RegionDescription="x" * 51),
            make_row("staging_raw_Region", 2, RegionID=None)]
    result = validate_rows("staging_raw_Region", rows)
    assert result["halt"] is True
    severities = {e["severity"] for entry in result["invalid"] for e in entry["errors"]}
    assert severities == {"CRITICAL", "QUARANTINE"}


# --------------------------------------------------------------------------- #
# Detail without usable order header
# --------------------------------------------------------------------------- #
def test_detail_without_order_header_is_quarantined():
    details = [make_row("staging_raw_OrderDetails", 1, OrderID=10248),
               make_row("staging_raw_OrderDetails", 2, OrderID=99999)]
    invalid = find_orphan_details(details, {10248})
    assert [entry["staging_raw_id_sk"] for entry in invalid] == [2]
    error = invalid[0]["errors"][0]
    assert error["field"] == "OrderID"
    assert error["severity"] == "QUARANTINE"
    assert "order header" in error["reason"]


def test_detail_with_missing_order_id_is_left_to_key_validation():
    assert find_orphan_details([make_row("staging_raw_OrderDetails", 1, OrderID=None)], set()) == []


def test_merge_invalid_combines_entries_once():
    first = [{"staging_raw_id_sk": 1, "errors": [{"field": "a", "reason": "r", "severity": "QUARANTINE",
                                                  "original_value": None}]}]
    second = [{"staging_raw_id_sk": 1, "errors": [{"field": "a", "reason": "r", "severity": "QUARANTINE",
                                                   "original_value": None},
                                                  {"field": "b", "reason": "s", "severity": "QUARANTINE",
                                                   "original_value": None}]},
              {"staging_raw_id_sk": 2, "errors": []}]
    merged = merge_invalid(first, second)
    assert [m["staging_raw_id_sk"] for m in merged] == [1, 2]
    assert [e["field"] for e in merged[0]["errors"]] == ["a", "b"]


# --------------------------------------------------------------------------- #
# Checked conversion (used by load_staging)
# --------------------------------------------------------------------------- #
def test_coerce_keeps_text_identifiers_and_blanks():
    values, errors = coerce_row("staging_raw_Territories",
                                {"TerritoryID": "01581", "TerritoryDescription": "   ",
                                 "TerritoryCode": None, "RegionID": 1.0})
    assert errors == []
    assert values == {"TerritoryID": "01581", "TerritoryDescription": None,
                      "TerritoryCode": None, "RegionID": 1}


def test_coerce_rounds_float_noise_but_not_real_extra_digits():
    values, errors = coerce_row("staging_raw_OrderDetails",
                                {"OrderID": 1, "ProductID": 2, "UnitPrice": 14.4,
                                 "Quantity": 3, "Discount": 0.05000000074505806})
    assert errors == []
    assert values["Discount"] == Decimal("0.0500")
    assert values["UnitPrice"] == Decimal("14.4")

    values, errors = coerce_row("staging_raw_OrderDetails",
                                {"OrderID": 1, "ProductID": 2, "UnitPrice": 1, "Quantity": 3, "Discount": 0.05123})
    assert values["Discount"] is None
    assert errors[0]["field"] == "Discount"
    assert errors[0]["original_value"] == "0.05123"
    assert errors[0]["severity"] == "QUARANTINE"


@pytest.mark.parametrize(
    "table,column,value",
    [
        ("staging_raw_Orders", "OrderID", "abc"),
        ("staging_raw_Orders", "OrderID", 1.5),
        ("staging_raw_Orders", "OrderID", 2**40),
        ("staging_raw_Orders", "OrderDate", "not a date"),
        ("staging_raw_Orders", "OrderDate", datetime(1500, 1, 1)),
        ("staging_raw_Orders", "Freight", "cheap"),
        ("staging_raw_Orders", "Freight", Decimal("123456789.5")),
        ("staging_raw_Orders", "CustomerID", "x" * 11),
        ("staging_raw_Products", "Discontinued", "maybe"),
    ],
)
def test_coerce_reports_failures_with_original_value(table, column, value):
    values, errors = coerce_row(table, {column: value})
    assert values[column] is None
    assert len(errors) == 1
    assert errors[0]["field"] == column
    assert errors[0]["original_value"] == str(value) if not isinstance(value, datetime) else True
    assert errors[0]["reason"].startswith("Conversion failed")


def test_coerce_failed_key_is_critical():
    _, errors = coerce_row("staging_raw_Orders", {"OrderID": "abc"})
    assert errors[0]["severity"] == "CRITICAL"


def test_coerce_converts_common_valid_forms():
    values, errors = coerce_row("staging_raw_Products",
                                {"ProductID": "7", "Discontinued": 1, "UnitPrice": 18, "SupplierID": 3.0})
    assert errors == []
    assert values["ProductID"] == 7
    assert values["Discontinued"] is True
    assert values["UnitPrice"] == Decimal("18")
    assert values["SupplierID"] == 3


# --------------------------------------------------------------------------- #
# Real workbook (skipped when the file or pandas stack is unavailable)
# --------------------------------------------------------------------------- #
@pytest.mark.skipif(not RAW_DATA_FILE.exists(), reason="data/raw_data_source.xlsx not available")
def test_real_workbook_has_zero_validation_failures():
    pd = pytest.importorskip("pandas")
    pytest.importorskip("openpyxl")
    sheets = pd.read_excel(RAW_DATA_FILE, sheet_name=None, dtype=object, keep_default_na=False)
    expected_rows = {"Categories": 8, "Customers": 91, "Employees": 9, "OrderDetails": 2155,
                     "Orders": 830, "Products": 77, "Region": 4, "Shippers": 3,
                     "Suppliers": 29, "Territories": 53}
    typed = {}
    for sheet, frame in sheets.items():
        table = v.SHEET_TO_TABLE[sheet]
        assert len(frame) == expected_rows[sheet]
        rows = []
        for number, raw in enumerate(frame.to_dict("records"), start=1):
            values, errors = coerce_row(table, raw)
            assert errors == [], (sheet, number, errors)
            rows.append({"staging_raw_id_sk": number, **values})
        result = validate_rows(table, rows)
        assert result["invalid"] == [], sheet
        assert result["halt"] is False
        typed[table] = rows

    assert find_orphan_details(typed["staging_raw_OrderDetails"],
                               {r["OrderID"] for r in typed["staging_raw_Orders"]}) == []
    assert sum(r["ShippedDate"] is None for r in typed["staging_raw_Orders"]) == 21
    assert sum(r["ReportsTo"] is None for r in typed["staging_raw_Employees"]) == 1
    assert any(r["TerritoryID"] == "01581" for r in typed["staging_raw_Territories"])
