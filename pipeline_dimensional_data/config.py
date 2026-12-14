"""Flow configuration: paths, database names, staging tables and task order.

Only names defined here (validated below) may be substituted into SQL identifiers
({database_name}, {schema_name}, {table_name}). Data values are always bound as parameters.
"""
import os
import re
from pathlib import Path

# Paths (portable, can be overridden by environment variables, e.g. inside Docker)
PROJECT_ROOT = Path(__file__).resolve().parent.parent
CONFIG_FILE = Path(os.environ.get("DS206_CONFIG_FILE", PROJECT_ROOT / "sql_server_config.cfg"))
RAW_DATA_FILE = Path(os.environ.get("DS206_RAW_DATA_FILE", PROJECT_ROOT / "data" / "raw_data_source.xlsx"))
QUERIES_DIR = PROJECT_ROOT / "pipeline_dimensional_data" / "queries"

# Database
DATABASE_NAME = "ORDER_DDS"
SCHEMA_NAME = "dbo"

# Excel sheet name -> staging table name
STAGING_TABLES = {
    "Categories": "staging_raw_Categories",
    "Customers": "staging_raw_Customers",
    "Employees": "staging_raw_Employees",
    "OrderDetails": "staging_raw_OrderDetails",
    "Orders": "staging_raw_Orders",
    "Products": "staging_raw_Products",
    "Region": "staging_raw_Region",
    "Shippers": "staging_raw_Shippers",
    "Suppliers": "staging_raw_Suppliers",
    "Territories": "staging_raw_Territories",
}

# Dimension tasks, in dependency order
# Categories, Region, Shippers and Suppliers load first (they are looked up by later dimensions)
# Products needs Suppliers and Categories, Territories needs Region.
_DIMENSIONS = [
    ("update_dim_categories", "staging_raw_Categories", "DimCategories"),
    ("update_dim_region", "staging_raw_Region", "DimRegion"),
    ("update_dim_shippers", "staging_raw_Shippers", "DimShippers"),
    ("update_dim_suppliers", "staging_raw_Suppliers", "DimSuppliers"),
    ("update_dim_employees", "staging_raw_Employees", "DimEmployees"),
    ("update_dim_territories", "staging_raw_Territories", "DimTerritories"),
    ("update_dim_products", "staging_raw_Products", "DimProducts"),
    ("update_dim_customers", "staging_raw_Customers", "DimCustomers"),
]

DIMENSION_TASKS = [
    {
        "task_name": task_name,
        "query_file": f"{task_name}.sql",
        "source_table": source_table,
        "target_table": target_table,
    }
    for task_name, source_table, target_table in _DIMENSIONS
]

# Fact tasks (run together as one atomic unit by tasks.run_fact_tasks)
FACT_SOURCE_LABEL = "staging_raw_Orders+staging_raw_OrderDetails"

FACT_TASK = {
    "task_name": "update_fact",
    "query_file": "update_fact.sql",
    "source_table": FACT_SOURCE_LABEL,
    "target_table": "FactOrders",
}

FACT_ERROR_TASK = {
    "task_name": "update_fact_error",
    "query_file": "update_fact_error.sql",
    "source_table": FACT_SOURCE_LABEL,
    "target_table": "fact_error",
}

# Safety check: every SQL identifier we substitute must be a plain name
_IDENTIFIER = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def _validate_identifiers() -> None:
    names = [DATABASE_NAME, SCHEMA_NAME, *STAGING_TABLES.values()]
    names += [t["target_table"] for t in DIMENSION_TASKS + [FACT_TASK, FACT_ERROR_TASK]]
    names += [t["task_name"] for t in DIMENSION_TASKS + [FACT_TASK, FACT_ERROR_TASK]]
    bad = [n for n in names if not _IDENTIFIER.match(n)]
    if bad:
        raise ValueError(f"Invalid SQL identifier(s) in config: {bad}")


_validate_identifiers()