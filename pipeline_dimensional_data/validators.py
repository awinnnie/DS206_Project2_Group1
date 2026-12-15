"""Row-level data quality validation for the ten raw staging tables.

Public interface (shared contract, "Importable names"):

    MODEL_REGISTRY, PRIMARY_KEY_FIELDS, validate_rows(table_name, rows)

``validate_rows`` returns a dict with three keys:

    valid    rows (as given) that passed every check
    invalid  one entry per rejected raw row::

                 {"staging_raw_id_sk": int,
                  "errors": [{"field": str, "reason": str,
                              "severity": "CRITICAL" | "QUARANTINE",
                              "original_value": str | None}, ...]}

    halt     True when at least one error is CRITICAL (missing/malformed
             entity primary key or duplicate primary key)

Severity rules (contract, "Workbook and staging"):
    * missing / malformed primary key fields and duplicate primary keys are
      CRITICAL and halt the batch;
    * every other invalid attribute is QUARANTINE (the row is excluded from
      the clean targets, but the batch stays safe).

Order-side references (Orders.CustomerID, EmployeeID, ShipVia, TerritoryID) are
nullable on purpose: a well-formed value that matches no dimension row, or a
NULL, is routed to ``fact_error`` by the SQL layer, so it is NOT a validation
failure here.

The module also exposes ``coerce_row`` (checked Excel -> typed staging value
conversion, used by ``tasks.load_staging``) and ``find_orphan_details`` (the
cross-sheet "detail without a usable order header" rule).

Only the standard library and pydantic v2 are used.
"""

from __future__ import annotations

import math
import re
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Annotated, Any, Optional

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

CRITICAL = "CRITICAL"
QUARANTINE = "QUARANTINE"

_INT_MIN = -(2**31)
_INT_MAX = 2**31 - 1
_SQL_DATETIME_MIN = datetime(1753, 1, 1)
_SQL_DATETIME_MAX = datetime(9999, 12, 31, 23, 59, 59, 997000)
_MAX_REASON_LENGTH = 1000
_IDENTIFIER = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")

# --------------------------------------------------------------------------- #
# Shared field types
# --------------------------------------------------------------------------- #
KeyInt = Annotated[int, Field(ge=1, le=_INT_MAX)]
IntOrNone = Annotated[Optional[int], Field(ge=_INT_MIN, le=_INT_MAX)]
CountOrNone = Annotated[Optional[int], Field(ge=0, le=_INT_MAX)]
Price = Annotated[Optional[Decimal], Field(ge=0, max_digits=10, decimal_places=4)]
FreightAmount = Annotated[Optional[Decimal], Field(ge=0, max_digits=10, decimal_places=2)]
DiscountRate = Annotated[Optional[Decimal], Field(ge=0, le=1, max_digits=5, decimal_places=4)]


def _text(max_length: int | None) -> Any:
    """Nullable text field limited to the staging column width."""
    return Field(default=None, max_length=max_length)


def _check_key_text(value: str) -> str:
    if value == "" or value.strip() != value:
        raise ValueError("must be non-blank text without leading or trailing spaces")
    return value


class _StagingModel(BaseModel):
    """Strict base: no implicit type coercion, unknown fields rejected."""

    model_config = ConfigDict(strict=True, extra="forbid")


# --------------------------------------------------------------------------- #
# One strict model per workbook sheet / staging table
# --------------------------------------------------------------------------- #
class CategoryRow(_StagingModel):
    CategoryID: KeyInt
    CategoryName: Optional[str] = _text(50)
    Description: Optional[str] = _text(None)


class CustomerRow(_StagingModel):
    CustomerID: Annotated[str, Field(min_length=1, max_length=10)]
    CompanyName: Optional[str] = _text(100)
    ContactName: Optional[str] = _text(100)
    ContactTitle: Optional[str] = _text(100)
    Address: Optional[str] = _text(200)
    City: Optional[str] = _text(50)
    Region: Optional[str] = _text(50)
    PostalCode: Optional[str] = _text(20)
    Country: Optional[str] = _text(50)
    Phone: Optional[str] = _text(30)
    Fax: Optional[str] = _text(30)

    _key = field_validator("CustomerID")(_check_key_text)


class EmployeeRow(_StagingModel):
    EmployeeID: KeyInt
    LastName: Optional[str] = _text(50)
    FirstName: Optional[str] = _text(50)
    Title: Optional[str] = _text(100)
    TitleOfCourtesy: Optional[str] = _text(25)
    BirthDate: Optional[datetime] = None
    HireDate: Optional[datetime] = None
    Address: Optional[str] = _text(200)
    City: Optional[str] = _text(50)
    Region: Optional[str] = _text(50)
    PostalCode: Optional[str] = _text(20)
    Country: Optional[str] = _text(50)
    HomePhone: Optional[str] = _text(30)
    Extension: Optional[str] = _text(10)
    Notes: Optional[str] = _text(None)
    ReportsTo: IntOrNone = None  # one valid blank (the top manager)
    PhotoPath: Optional[str] = _text(255)

    @field_validator("HireDate")
    @classmethod
    def _hired_after_birth(cls, value, info):
        birth = info.data.get("BirthDate")
        if value is not None and birth is not None and value <= birth:
            raise ValueError("HireDate must be after BirthDate")
        return value

    @field_validator("ReportsTo")
    @classmethod
    def _not_own_manager(cls, value, info):
        if value is not None and value == info.data.get("EmployeeID"):
            raise ValueError("an employee cannot report to themselves")
        return value


class OrderDetailRow(_StagingModel):
    OrderID: KeyInt
    ProductID: KeyInt
    UnitPrice: Annotated[Decimal, Field(gt=0, max_digits=10, decimal_places=4)]
    Quantity: Annotated[int, Field(gt=0, le=_INT_MAX)]
    Discount: DiscountRate = None


class OrderRow(_StagingModel):
    OrderID: KeyInt
    CustomerID: Optional[str] = _text(10)
    EmployeeID: IntOrNone = None
    OrderDate: datetime  # required: it places the order in a date window
    RequiredDate: Optional[datetime] = None
    ShippedDate: Optional[datetime] = None  # blank = not shipped yet (21 in the workbook)
    ShipVia: IntOrNone = None
    Freight: FreightAmount = None
    ShipName: Optional[str] = _text(100)
    ShipAddress: Optional[str] = _text(200)
    ShipCity: Optional[str] = _text(50)
    ShipRegion: Optional[str] = _text(50)
    ShipPostalCode: Optional[str] = _text(20)
    ShipCountry: Optional[str] = _text(50)
    TerritoryID: Optional[str] = _text(5)  # text: '01581' keeps its leading zero

    @field_validator("ShippedDate")
    @classmethod
    def _shipped_not_before_order(cls, value, info):
        order_date = info.data.get("OrderDate")
        if value is not None and order_date is not None and value < order_date:
            raise ValueError("ShippedDate cannot be before OrderDate")
        return value


class ProductRow(_StagingModel):
    ProductID: KeyInt
    ProductName: Optional[str] = _text(100)
    SupplierID: IntOrNone = None
    CategoryID: IntOrNone = None
    QuantityPerUnit: Optional[str] = _text(50)
    UnitPrice: Price = None
    UnitsInStock: CountOrNone = None
    UnitsOnOrder: CountOrNone = None
    ReorderLevel: CountOrNone = None
    Discontinued: Optional[bool] = None


class RegionRow(_StagingModel):
    RegionID: KeyInt
    RegionDescription: Optional[str] = _text(50)
    RegionCategory: Optional[str] = _text(50)
    RegionImportance: Optional[str] = _text(50)


class ShipperRow(_StagingModel):
    ShipperID: KeyInt
    CompanyName: Optional[str] = _text(100)
    Phone: Optional[str] = _text(30)


class SupplierRow(_StagingModel):
    SupplierID: KeyInt
    CompanyName: Optional[str] = _text(100)
    ContactName: Optional[str] = _text(100)
    ContactTitle: Optional[str] = _text(100)
    Address: Optional[str] = _text(200)
    City: Optional[str] = _text(50)
    Region: Optional[str] = _text(50)
    PostalCode: Optional[str] = _text(20)
    Country: Optional[str] = _text(50)
    Phone: Optional[str] = _text(30)
    Fax: Optional[str] = _text(30)
    HomePage: Optional[str] = _text(None)


class TerritoryRow(_StagingModel):
    TerritoryID: Annotated[str, Field(min_length=1, max_length=5)]  # text, never int
    TerritoryDescription: Optional[str] = _text(100)
    TerritoryCode: Optional[str] = _text(10)
    RegionID: IntOrNone = None

    _key = field_validator("TerritoryID")(_check_key_text)


# Staging table name -> model
MODEL_REGISTRY: dict[str, type[BaseModel]] = {
    "staging_raw_Categories": CategoryRow,
    "staging_raw_Customers": CustomerRow,
    "staging_raw_Employees": EmployeeRow,
    "staging_raw_OrderDetails": OrderDetailRow,
    "staging_raw_Orders": OrderRow,
    "staging_raw_Products": ProductRow,
    "staging_raw_Region": RegionRow,
    "staging_raw_Shippers": ShipperRow,
    "staging_raw_Suppliers": SupplierRow,
    "staging_raw_Territories": TerritoryRow,
}

# Staging table name -> business key columns
PRIMARY_KEY_FIELDS: dict[str, tuple[str, ...]] = {
    "staging_raw_Categories": ("CategoryID",),
    "staging_raw_Customers": ("CustomerID",),
    "staging_raw_Employees": ("EmployeeID",),
    "staging_raw_OrderDetails": ("OrderID", "ProductID"),
    "staging_raw_Orders": ("OrderID",),
    "staging_raw_Products": ("ProductID",),
    "staging_raw_Region": ("RegionID",),
    "staging_raw_Shippers": ("ShipperID",),
    "staging_raw_Suppliers": ("SupplierID",),
    "staging_raw_Territories": ("TerritoryID",),
}

# Excel sheet name -> staging table name (same mapping as config.STAGING_TABLES)
SHEET_TO_TABLE: dict[str, str] = {
    name: f"staging_raw_{name}"
    for name in (
        "Categories", "Customers", "Employees", "OrderDetails", "Orders",
        "Products", "Region", "Shippers", "Suppliers", "Territories",
    )
}

# Text business keys are compared the way SQL Server's default collation does
# (case-insensitive, trailing spaces ignored) when looking for duplicates.
_TEXT_KEYS = {"staging_raw_Customers", "staging_raw_Territories"}

# --------------------------------------------------------------------------- #
# Column specs (staging column order and types) for checked conversion
# --------------------------------------------------------------------------- #
_INT = ("int",)
_BIT = ("bit",)
_DATETIME = ("datetime",)


def _str(length: int | None) -> tuple:
    return ("str", length)


def _dec(precision: int, scale: int) -> tuple:
    return ("decimal", precision, scale)


COLUMN_SPECS: dict[str, dict[str, tuple]] = {
    "staging_raw_Categories": {
        "CategoryID": _INT, "CategoryName": _str(50), "Description": _str(None),
    },
    "staging_raw_Customers": {
        "CustomerID": _str(10), "CompanyName": _str(100), "ContactName": _str(100),
        "ContactTitle": _str(100), "Address": _str(200), "City": _str(50),
        "Region": _str(50), "PostalCode": _str(20), "Country": _str(50),
        "Phone": _str(30), "Fax": _str(30),
    },
    "staging_raw_Employees": {
        "EmployeeID": _INT, "LastName": _str(50), "FirstName": _str(50),
        "Title": _str(100), "TitleOfCourtesy": _str(25), "BirthDate": _DATETIME,
        "HireDate": _DATETIME, "Address": _str(200), "City": _str(50),
        "Region": _str(50), "PostalCode": _str(20), "Country": _str(50),
        "HomePhone": _str(30), "Extension": _str(10), "Notes": _str(None),
        "ReportsTo": _INT, "PhotoPath": _str(255),
    },
    "staging_raw_OrderDetails": {
        "OrderID": _INT, "ProductID": _INT, "UnitPrice": _dec(10, 4),
        "Quantity": _INT, "Discount": _dec(5, 4),
    },
    "staging_raw_Orders": {
        "OrderID": _INT, "CustomerID": _str(10), "EmployeeID": _INT,
        "OrderDate": _DATETIME, "RequiredDate": _DATETIME, "ShippedDate": _DATETIME,
        "ShipVia": _INT, "Freight": _dec(10, 2), "ShipName": _str(100),
        "ShipAddress": _str(200), "ShipCity": _str(50), "ShipRegion": _str(50),
        "ShipPostalCode": _str(20), "ShipCountry": _str(50), "TerritoryID": _str(5),
    },
    "staging_raw_Products": {
        "ProductID": _INT, "ProductName": _str(100), "SupplierID": _INT,
        "CategoryID": _INT, "QuantityPerUnit": _str(50), "UnitPrice": _dec(10, 4),
        "UnitsInStock": _INT, "UnitsOnOrder": _INT, "ReorderLevel": _INT,
        "Discontinued": _BIT,
    },
    "staging_raw_Region": {
        "RegionID": _INT, "RegionDescription": _str(50), "RegionCategory": _str(50),
        "RegionImportance": _str(50),
    },
    "staging_raw_Shippers": {
        "ShipperID": _INT, "CompanyName": _str(100), "Phone": _str(30),
    },
    "staging_raw_Suppliers": {
        "SupplierID": _INT, "CompanyName": _str(100), "ContactName": _str(100),
        "ContactTitle": _str(100), "Address": _str(200), "City": _str(50),
        "Region": _str(50), "PostalCode": _str(20), "Country": _str(50),
        "Phone": _str(30), "Fax": _str(30), "HomePage": _str(None),
    },
    "staging_raw_Territories": {
        "TerritoryID": _str(5), "TerritoryDescription": _str(100),
        "TerritoryCode": _str(10), "RegionID": _INT,
    },
}

# Column names are interpolated into INSERT statements by tasks.py, so they must
# be plain identifiers.
for _table, _columns in COLUMN_SPECS.items():
    for _column in (_table, *_columns):
        if not _IDENTIFIER.match(_column):
            raise ValueError(f"Invalid SQL identifier in column specs: {_column}")


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #
def resolve_table_name(table_name: str) -> str:
    """Accept a staging table name or a workbook sheet name."""
    if table_name in MODEL_REGISTRY:
        return table_name
    if table_name in SHEET_TO_TABLE:
        return SHEET_TO_TABLE[table_name]
    raise ValueError(f"Unknown staging table: {table_name!r}")


def severity_for(table_name: str, field: str) -> str:
    """CRITICAL for primary key fields, QUARANTINE for every other field."""
    return CRITICAL if field in PRIMARY_KEY_FIELDS[resolve_table_name(table_name)] else QUARANTINE


def _original_text(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    return str(value)


def _error(
    table_name: str, field: str, reason: str, value: Any, severity: str | None = None
) -> dict[str, Any]:
    return {
        "field": field,
        "reason": reason[:_MAX_REASON_LENGTH],
        "severity": severity or severity_for(table_name, field),
        "original_value": _original_text(value),
    }


def _unwrap_scalar(value: Any) -> Any:
    """Turn numpy/pandas scalars into plain Python values without importing numpy."""
    if type(value).__name__ == "NaTType":
        return None
    if type(value).__module__ == "numpy" and hasattr(value, "item"):
        return value.item()
    if hasattr(value, "to_pydatetime"):  # pandas.Timestamp
        return value.to_pydatetime()
    return value


# --------------------------------------------------------------------------- #
# Checked conversion (Excel value -> typed staging value)
# --------------------------------------------------------------------------- #
class ConversionError(ValueError):
    """A single cell cannot be represented in its typed staging column."""


def _convert_int(value: Any) -> int:
    if isinstance(value, bool):
        raise ConversionError("a boolean is not a valid integer")
    if isinstance(value, int):
        number = value
    elif isinstance(value, (float, Decimal)):
        if not math.isfinite(value) or value != int(value):
            raise ConversionError("not a whole number")
        number = int(value)
    elif isinstance(value, str):
        text = value.strip()
        if not re.fullmatch(r"[+-]?\d+(\.0+)?", text):
            raise ConversionError("not a valid integer")
        number = int(text.split(".")[0])
    else:
        raise ConversionError(f"cannot convert {type(value).__name__} to an integer")
    if not _INT_MIN <= number <= _INT_MAX:
        raise ConversionError("integer is outside the 32-bit range")
    return number


def _convert_decimal(value: Any, precision: int, scale: int) -> Decimal:
    if isinstance(value, bool):
        raise ConversionError("a boolean is not a valid decimal")
    try:
        if isinstance(value, Decimal):
            number = value
        elif isinstance(value, int):
            number = Decimal(value)
        elif isinstance(value, float):
            number = Decimal(repr(value))
            # Excel stores some values (e.g. discounts) as single-precision floats,
            # giving 0.05000000074505806 for 0.05. Round away that representation
            # noise only; a genuine extra digit (e.g. 0.0512) is still rejected.
            rounded = round(number, scale)
            if number != rounded and abs(number - rounded) < Decimal("0.000001"):
                number = rounded
        elif isinstance(value, str):
            number = Decimal(value.strip())
        else:
            raise ConversionError(f"cannot convert {type(value).__name__} to a decimal")
    except InvalidOperation:
        raise ConversionError("not a valid decimal number") from None
    if not number.is_finite():
        raise ConversionError("decimal must be finite")
    _, digits, exponent = number.normalize().as_tuple()
    places = max(0, -exponent)
    whole_digits = max(0, len(digits) + exponent)
    if places > scale:
        raise ConversionError(f"more than {scale} decimal places")
    if whole_digits > precision - scale:
        raise ConversionError(f"more than {precision - scale} digits before the decimal point")
    return number


def _convert_datetime(value: Any) -> datetime:
    if isinstance(value, datetime):
        result = value
    elif isinstance(value, date):
        result = datetime(value.year, value.month, value.day)
    elif isinstance(value, str):
        try:
            result = datetime.fromisoformat(value.strip())
        except ValueError:
            raise ConversionError("not a valid ISO date/time") from None
    else:
        raise ConversionError(f"cannot convert {type(value).__name__} to a date/time")
    if result.tzinfo is not None:
        raise ConversionError("time zone aware values are not supported")
    if not _SQL_DATETIME_MIN <= result <= _SQL_DATETIME_MAX:
        raise ConversionError("date is outside the SQL Server DATETIME range")
    return result


def _convert_bit(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, int) and value in (0, 1):
        return bool(value)
    if isinstance(value, float) and value in (0.0, 1.0):
        return bool(value)
    if isinstance(value, str):
        text = value.strip().lower()
        if text in ("1", "true", "yes", "y"):
            return True
        if text in ("0", "false", "no", "n"):
            return False
    raise ConversionError("not a valid yes/no value")


def _convert_str(value: Any, max_length: int | None) -> str:
    if isinstance(value, str):
        text = value
    elif isinstance(value, bool):
        raise ConversionError("a boolean is not valid text")
    elif isinstance(value, int):
        text = str(value)
    elif isinstance(value, float):
        text = str(int(value)) if value.is_integer() else repr(value)
    elif isinstance(value, Decimal):
        text = format(value, "f")
    else:
        raise ConversionError(f"cannot convert {type(value).__name__} to text")
    if max_length is not None and len(text.encode("utf-16-le")) // 2 > max_length:
        raise ConversionError(f"text is longer than {max_length} characters")
    return text


def coerce_row(table_name: str, raw_row: dict[str, Any]) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Convert one raw Excel row into typed staging values.

    Returns ``(values, errors)``. ``values`` has one entry per staging payload
    column (None for blank cells and for cells that failed conversion).
    ``errors`` lists each failed cell with ``field``, ``reason``, ``severity``
    and the untouched ``original_value`` so the caller can keep the evidence in
    ``audit.staging_issues``. Nothing is rounded, truncated or guessed.
    """
    table = resolve_table_name(table_name)
    values: dict[str, Any] = {}
    errors: list[dict[str, Any]] = []

    for column, spec in COLUMN_SPECS[table].items():
        original = _unwrap_scalar(raw_row.get(column))
        if original is None or (isinstance(original, float) and math.isnan(original)):
            values[column] = None
            continue
        if isinstance(original, str) and original.strip() == "":
            values[column] = None  # blank cell -> NULL
            continue
        kind = spec[0]
        try:
            if kind == "int":
                values[column] = _convert_int(original)
            elif kind == "decimal":
                values[column] = _convert_decimal(original, spec[1], spec[2])
            elif kind == "datetime":
                values[column] = _convert_datetime(original)
            elif kind == "bit":
                values[column] = _convert_bit(original)
            else:
                values[column] = _convert_str(original, spec[1])
        except ConversionError as exc:
            values[column] = None
            errors.append(_error(table, column, f"Conversion failed: {exc}", original))
    return values, errors


# --------------------------------------------------------------------------- #
# Row validation
# --------------------------------------------------------------------------- #
def _key_value(table: str, row: dict[str, Any]) -> tuple | None:
    """Comparable key for duplicate detection, or None when the key is unusable."""
    parts = []
    for field in PRIMARY_KEY_FIELDS[table]:
        value = row.get(field)
        if value is None:
            return None
        if isinstance(value, str):
            value = value.rstrip().casefold() if table in _TEXT_KEYS else value
        parts.append(value)
    return tuple(parts)


def _model_errors(table: str, row: dict[str, Any], exc: ValidationError) -> list[dict[str, Any]]:
    errors = []
    for item in exc.errors():
        field = str(item["loc"][0]) if item["loc"] else "(row)"
        value = row.get(field)
        if value is None and field in MODEL_REGISTRY[table].model_fields:
            reason = "A value is required (NULL or missing)"
        else:
            reason = item["msg"]
        errors.append(_error(table, field, reason, value))
    return errors


def validate_rows(table_name: str, rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Validate raw staging rows with the strict Pydantic model of ``table_name``.

    Each row is a dict holding ``staging_raw_id_sk`` plus the table's payload
    columns (native database types: int, str, Decimal, datetime, bool, None).
    Other keys, such as ``execution_id`` and ``source_row_number``, are ignored.
    """
    table = resolve_table_name(table_name)
    model = MODEL_REGISTRY[table]
    payload_fields = list(model.model_fields)
    key_fields = PRIMARY_KEY_FIELDS[table]

    invalid: dict[int, dict[str, Any]] = {}
    clean_candidates: list[dict[str, Any]] = []

    for row in rows:
        if "staging_raw_id_sk" not in row or row["staging_raw_id_sk"] is None:
            raise ValueError("Every row needs a staging_raw_id_sk.")
        raw_id = row["staging_raw_id_sk"]
        try:
            model.model_validate({field: row.get(field) for field in payload_fields})
        except ValidationError as exc:
            invalid[raw_id] = {
                "staging_raw_id_sk": raw_id,
                "errors": _model_errors(table, row, exc),
            }
        else:
            clean_candidates.append(row)

    # Duplicate primary keys are CRITICAL for every row that shares the key.
    groups: dict[tuple, list[dict[str, Any]]] = {}
    for row in rows:
        key = _key_value(table, row)
        if key is not None and not _has_key_error(invalid.get(row["staging_raw_id_sk"]), key_fields):
            groups.setdefault(key, []).append(row)
    duplicate_rows = {
        row["staging_raw_id_sk"]: key
        for key, members in groups.items()
        if len(members) > 1
        for row in members
    }
    for raw_id, key in duplicate_rows.items():
        entry = invalid.setdefault(raw_id, {"staging_raw_id_sk": raw_id, "errors": []})
        row = next(r for r in rows if r["staging_raw_id_sk"] == raw_id)
        entry["errors"].append(
            {
                "field": ",".join(key_fields),
                "reason": "Duplicate primary key within the batch",
                "severity": CRITICAL,
                "original_value": ",".join(str(row.get(f)) for f in key_fields),
            }
        )

    valid = [row for row in clean_candidates if row["staging_raw_id_sk"] not in invalid]
    ordered_invalid = [invalid[raw_id] for raw_id in sorted(invalid)]
    halt = any(error["severity"] == CRITICAL for entry in ordered_invalid for error in entry["errors"])
    return {"valid": valid, "invalid": ordered_invalid, "halt": halt}


def _has_key_error(entry: dict[str, Any] | None, key_fields: tuple[str, ...]) -> bool:
    if entry is None:
        return False
    return any(error["field"] in key_fields for error in entry["errors"])


def find_orphan_details(
    detail_rows: list[dict[str, Any]], usable_order_ids: set[int]
) -> list[dict[str, Any]]:
    """Order details whose order has no usable (valid) header row.

    Without a header there is no OrderDate, so the line cannot be placed in a
    date window. It is quarantined here instead of being lost by an inner join.
    """
    invalid = []
    for row in detail_rows:
        order_id = row.get("OrderID")
        if order_id is None or order_id in usable_order_ids:
            continue  # a missing OrderID is already a CRITICAL key failure
        invalid.append(
            {
                "staging_raw_id_sk": row["staging_raw_id_sk"],
                "errors": [
                    _error(
                        "staging_raw_OrderDetails",
                        "OrderID",
                        "No usable order header for this order detail",
                        order_id,
                        severity=QUARANTINE,  # OrderID is well-formed, so the batch stays safe
                    )
                ],
            }
        )
    return invalid


def merge_invalid(*groups: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Combine invalid entries by raw row id, keeping every error once."""
    merged: dict[int, dict[str, Any]] = {}
    for group in groups:
        for entry in group:
            target = merged.setdefault(
                entry["staging_raw_id_sk"],
                {"staging_raw_id_sk": entry["staging_raw_id_sk"], "errors": []},
            )
            for error in entry["errors"]:
                if not any(
                    e["field"] == error["field"] and e["reason"] == error["reason"]
                    for e in target["errors"]
                ):
                    target["errors"].append(error)
    return [merged[raw_id] for raw_id in sorted(merged)]
