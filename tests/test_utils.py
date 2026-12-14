import logging
import uuid
from unittest.mock import MagicMock, patch

import pytest
from openpyxl import Workbook

import logger
import utils


@pytest.fixture
def config_file(tmp_path, monkeypatch):
    path = tmp_path / "sql_server_config.cfg"
    path.write_text(
        "[SQL_SERVER]\n"
        "driver = ODBC Driver 18 for SQL Server\n"
        "server = localhost\nport = 1433\ndatabase = ORDER_DDS\nschema = dbo\n"
        "username = sa\npassword_env_var = TEST_DS206_PASSWORD\n"
        "trust_server_certificate = yes\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("TEST_DS206_PASSWORD", "mock-password")
    monkeypatch.delenv("SQL_SERVER_HOST", raising=False)
    return path


def test_read_sql_file(tmp_path):
    path = tmp_path / "test.sql"
    path.write_text("SELECT 1;\n", encoding="utf-8")
    assert utils.read_sql_file(path) == "SELECT 1;\n"


def test_read_sql_file_missing(tmp_path):
    with pytest.raises(FileNotFoundError):
        utils.read_sql_file(tmp_path / "missing.sql")


def test_read_sql_file_empty(tmp_path):
    path = tmp_path / "empty.sql"
    path.write_text(" \n", encoding="utf-8")
    with pytest.raises(ValueError, match="empty"):
        utils.read_sql_file(path)


def test_config_missing_file(tmp_path):
    with pytest.raises(FileNotFoundError):
        utils.load_db_config(tmp_path / "missing.cfg")


@pytest.mark.parametrize("contents", ["[Other]\nvalue = 1", "[SQL_SERVER]\n"])
def test_config_missing_or_empty_section(config_file, contents):
    config_file.write_text(contents, encoding="utf-8")
    with pytest.raises(ValueError):
        utils.load_db_config(config_file)


def test_config_missing_password(config_file, monkeypatch):
    monkeypatch.delenv("TEST_DS206_PASSWORD")
    with pytest.raises(ValueError, match="TEST_DS206_PASSWORD"):
        utils.load_db_config(config_file)


def test_config_host_override(config_file, monkeypatch):
    assert utils.load_db_config(config_file)["server"] == "localhost"
    monkeypatch.setenv("SQL_SERVER_HOST", "sqlserver")
    assert utils.load_db_config(config_file)["server"] == "sqlserver"


@pytest.mark.parametrize("key, value", [("port", "65536"), ("port", "unknown"),
                                        ("trust_server_certificate", "maybe")])
def test_connection_options_reject_invalid_values(config_file, key, value):
    config = utils.load_db_config(config_file)
    config[key] = value
    with pytest.raises(ValueError, match=key):
        utils.build_connection_string(config)


def test_connection_string_escapes_special_characters(config_file):
    config = utils.load_db_config(config_file)
    config["password"] = "p;word}"
    result = utils.build_connection_string(config)
    assert "DRIVER={ODBC Driver 18 for SQL Server};" in result
    assert "SERVER=localhost,1433;DATABASE=ORDER_DDS;UID=sa;" in result
    assert "PWD={p;word}}};TrustServerCertificate=yes;" in result


def test_connection_database_override(config_file):
    config = utils.load_db_config(config_file)
    with patch("utils.pyodbc.connect") as connect:
        assert utils.get_connection(config, autocommit=True, database="master") is connect.return_value
    assert "DATABASE=master;" in connect.call_args.args[0]
    assert connect.call_args.kwargs == {"autocommit": True}
    assert config["database"] == "ORDER_DDS"


def test_connection_error_does_not_log_credentials(config_file, caplog):
    config = utils.load_db_config(config_file)
    with patch("utils.pyodbc.connect", side_effect=utils.pyodbc.Error("mock-password")):
        with pytest.raises(utils.pyodbc.Error):
            utils.get_connection(config)
    assert "Could not connect" in caplog.text
    assert "mock-password" not in caplog.text


def test_render_sql_preserves_bound_date_placeholders():
    template = "SELECT * FROM [{database_name}].[{schema_name}].[{table_name}] WHERE OrderDate >= ?"
    params = {"database_name": "ORDER_DDS", "schema_name": "dbo", "table_name": "FactOrders"}
    assert utils.render_sql(template, params) == (
        "SELECT * FROM [ORDER_DDS].[dbo].[FactOrders] WHERE OrderDate >= ?"
    )


@pytest.mark.parametrize(
    "template, params",
    [
        ("[{table_name}]", {}),
        ("[{table_name}]", {"table_name": None}),
        ("[{table_name}]", {"schema_name": "dbo"}),
        ("[{table_name}]", {"table_name": "x]; DROP TABLE x"}),
        ("SELECT {start_date}", {"start_date": "2026-12-13"}),
        ("SELECT {table_name.__class__}", {"table_name": "Orders"}),
    ],
)
def test_render_sql_rejects_invalid_identifiers_and_data(template, params):
    with pytest.raises(ValueError):
        utils.render_sql(template, params)


def test_generate_uuid():
    first = uuid.UUID(utils.generate_uuid())
    assert first.version == 4
    assert first != uuid.UUID(utils.generate_uuid())


def test_read_excel_sheets_preserves_text_codes_and_nulls(tmp_path):
    wb = Workbook()
    wb.active.title = "Territories"
    wb.active.append(["TerritoryID", "TerritoryDescription"])
    wb.active.append(["01581", "NA"])
    orders = wb.create_sheet("Orders")
    orders.append(["OrderID", "TerritoryID", "ShipPostalCode"])
    orders.append([10248, "01581", "00123"])
    orders.append([10249, None, None])
    path = tmp_path / "sample.xlsx"
    wb.save(path)

    sheets = utils.read_excel_sheets(path)
    assert list(sheets) == ["Territories", "Orders"]
    assert sheets["Territories"].iloc[0].tolist() == ["01581", "NA"]
    assert sheets["Orders"].iloc[0].tolist() == [10248, "01581", "00123"]
    assert sheets["Orders"].iloc[1].tolist() == [10249, None, None]


def test_read_excel_missing_file(tmp_path):
    with pytest.raises(FileNotFoundError):
        utils.read_excel_sheets(tmp_path / "missing.xlsx")


@pytest.mark.parametrize("run_fails", [False, True])
def test_run_lock_releases_and_closes_connection(config_file, run_fails):
    config = utils.load_db_config(config_file)
    db = MagicMock()
    cursor = db.cursor.return_value
    cursor.fetchone.side_effect = [(0,), (0,)]
    with patch("utils.get_connection", return_value=db) as connect:
        if run_fails:
            with pytest.raises(ValueError, match="pipeline failed"):
                with utils.pipeline_run_lock(config):
                    raise ValueError("pipeline failed")
        else:
            with utils.pipeline_run_lock(config):
                assert cursor.execute.call_count == 1
    connect.assert_called_once_with(config, autocommit=True)
    assert "sp_getapplock" in cursor.execute.call_args_list[0].args[0]
    assert "sp_releaseapplock" in cursor.execute.call_args_list[1].args[0]
    assert cursor.execute.call_args_list[0].args[1] == cursor.execute.call_args_list[1].args[1]
    cursor.close.assert_called_once()
    db.close.assert_called_once()


def test_failed_lock_does_not_start_pipeline(config_file):
    db = MagicMock()
    db.cursor.return_value.fetchone.return_value = (-1,)
    with patch("utils.get_connection", return_value=db):
        with pytest.raises(RuntimeError, match="result -1"):
            with utils.pipeline_run_lock(utils.load_db_config(config_file)):
                pytest.fail("run started without a lock")
    db.cursor.return_value.execute.assert_called_once()
    db.close.assert_called_once()


def test_logger_tags_helper_records_and_keeps_one_copy(tmp_path):
    path = tmp_path / "logs" / "pipeline.txt"
    root = logging.getLogger()
    prior_level = root.level
    prior_handlers = root.handlers.copy()
    token = logger._execution_id.set(None)
    try:
        first = logger.get_logger("test-123", log_file=path)
        first.info("first run")
        logger.get_logger("test-456", log_file=path)
        second = logger.get_logger("test-456", log_file=path)
        second.info("second run")
        logging.getLogger("pipeline_dimensional_data.tasks").warning("helper message")
        lines = path.read_text(encoding="utf-8").splitlines()
        assert len(lines) == 3
        assert "INFO | execution_id=test-123" in lines[0]
        assert "INFO | execution_id=test-456" in lines[1]
        assert "WARNING | execution_id=test-456 | pipeline_dimensional_data.tasks" in lines[2]
    finally:
        for handler in root.handlers.copy():
            if handler not in prior_handlers:
                root.removeHandler(handler)
                handler.close()
        root.setLevel(prior_level)
        logger._execution_id.reset(token)
