"""Fixtures for tests that use a freshly bootstrapped Docker ORDER_DDS."""

from contextlib import closing
import os
from pathlib import Path

import pytest

import utils


ROOT = Path(__file__).resolve().parents[1]
STAGING_COUNTS = {
    "Categories": 8,
    "Customers": 91,
    "Employees": 9,
    "OrderDetails": 2155,
    "Orders": 830,
    "Products": 77,
    "Region": 4,
    "Shippers": 3,
    "Suppliers": 29,
    "Territories": 53,
}


def pytest_addoption(parser):
    parser.addoption(
        "--ds206-disposable-db",
        action="store_true",
        help="Allow one integration scenario in a fresh Docker project with its own SQL volume.",
    )


def pytest_configure(config):
    config.addinivalue_line("markers", "integration: requires an isolated Docker ORDER_DDS")


@pytest.fixture
def warehouse(pytestconfig):
    """Expose read queries and require a fresh, explicitly designated SQL instance."""
    if not pytestconfig.getoption("--ds206-disposable-db"):
        pytest.skip("Use a fresh, separate Docker project and pass --ds206-disposable-db.")
    if os.environ.get("SQL_SERVER_HOST") != "sqlserver":
        pytest.skip("Run the integration test inside the Compose pipeline service.")

    required_files = (
        "main.py",
        "pipeline_dimensional_data/config.py",
        "pipeline_dimensional_data/flow.py",
        "pipeline_dimensional_data/tasks.py",
        "infrastructure_initiation/dimensional_db_table_creation.sql",
    )
    missing = [name for name in required_files if not (ROOT / name).is_file()]
    if missing:
        pytest.fail("Merge the team files before running integration: " + ", ".join(missing))

    config = utils.load_db_config(ROOT / "sql_server_config.cfg")
    if config["database"] != "ORDER_DDS":
        pytest.fail("The integration fixture expects the test instance's ORDER_DDS database.")

    with closing(utils.get_connection(config, autocommit=True)) as connection:
        def fetch(sql, *params):
            with closing(connection.cursor()) as cursor:
                cursor.execute(sql, *params)
                return [tuple(row) for row in cursor.fetchall()]

        tables = [
            "audit.pipeline_runs",
            "audit.task_logs",
            "dbo.FactOrders",
            "dbo.fact_error",
            *[f"dbo.staging_raw_{sheet}" for sheet in STAGING_COUNTS],
        ]
        populated = [table for table in tables if fetch(f"SELECT COUNT(*) FROM {table}") != [(0,)]]
        if populated:
            pytest.fail("This instance already has data. Use a fresh test volume: " + ", ".join(populated))
        yield fetch
