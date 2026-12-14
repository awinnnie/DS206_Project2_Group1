"""Shared helpers for the DS206 SQL Server pipeline."""

import configparser
import logging
import os
import re
import uuid
from contextlib import closing, contextmanager
from pathlib import Path
from string import Formatter
from typing import Iterator

import pandas as pd
import pyodbc


logger = logging.getLogger(__name__)
_SQL_IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,127}")
_IDENTIFIER_PARAMS = {"database_name", "schema_name", "table_name"}
_CONFIG_KEYS = (
    "driver", "server", "port", "database", "schema", "username",
    "trust_server_certificate",
)
_RUN_LOCK = "DS206_dimensional_pipeline"


def read_sql_file(path: str | Path) -> str:
    """Read a nonempty UTF-8 query file."""
    sql = Path(path).read_text(encoding="utf-8-sig")
    if not sql.strip():
        raise ValueError(f"SQL file is empty: {path}")
    return sql


def load_db_config(
    config_path: str | Path = "sql_server_config.cfg",
    section: str = "SQL_SERVER",
) -> dict[str, str]:
    """Read the course-style INI file and obtain credentials from the environment."""
    parser = configparser.ConfigParser(interpolation=None)
    with Path(config_path).open(encoding="utf-8-sig") as config_file:
        parser.read_file(config_file)

    if not parser.has_section(section):
        raise ValueError(f"Missing SQL configuration section: {section}")

    settings = parser[section]
    config = {key: settings.get(key, "").strip() for key in _CONFIG_KEYS}
    config["server"] = os.environ.get("SQL_SERVER_HOST", config["server"]).strip()

    missing = [key for key, value in config.items() if not value]
    if missing:
        raise ValueError(f"Missing SQL configuration values: {', '.join(missing)}")

    password_env_var = settings.get("password_env_var", "").strip()
    if not password_env_var:
        raise ValueError("Set password_env_var in the SQL configuration.")
    password = os.environ.get(password_env_var)
    if not password:
        raise ValueError(f"Set the environment variable {password_env_var}.")

    config["password"] = password
    config["trust_server_certificate"] = config["trust_server_certificate"].lower()
    _validate_connection_options(config)
    return config


def _validate_connection_options(config: dict[str, str]) -> None:
    if not re.fullmatch(r"[0-9]{1,5}", config["port"]) or not 1 <= int(config["port"]) <= 65535:
        raise ValueError("SQL Server port must be between 1 and 65535.")
    if config["trust_server_certificate"].lower() not in {"yes", "no"}:
        raise ValueError("trust_server_certificate must be yes or no.")


def _odbc_value(value: str) -> str:
    if value.strip() != value or any(character in value for character in ";{}"):
        return "{" + value.replace("}", "}}") + "}"
    return value


def build_connection_string(config: dict[str, str]) -> str:
    """Build an ODBC connection string without logging its contents."""
    required = ("driver", "server", "port", "database", "username", "password",
                "trust_server_certificate")
    missing = [key for key in required if not config.get(key)]
    if missing:
        raise ValueError(f"Missing ODBC configuration values: {', '.join(missing)}")
    _validate_connection_options(config)

    driver = config["driver"]
    if driver.startswith("{") and driver.endswith("}"):
        driver = driver[1:-1]
    driver = "{" + driver.replace("}", "}}") + "}"

    return (
        f"DRIVER={driver};"
        f"SERVER={_odbc_value(config['server'] + ',' + config['port'])};"
        f"DATABASE={_odbc_value(config['database'])};"
        f"UID={_odbc_value(config['username'])};"
        f"PWD={_odbc_value(config['password'])};"
        f"TrustServerCertificate={config['trust_server_certificate'].lower()};"
    )


def get_connection(
    config: dict[str, str],
    autocommit: bool = False,
    database: str | None = None,
) -> pyodbc.Connection:
    """Connect to SQL Server with the requested database and transaction mode."""
    effective_config = config if database is None else {**config, "database": database}
    try:
        return pyodbc.connect(build_connection_string(effective_config), autocommit=autocommit)
    except pyodbc.Error:
        logger.error("Could not connect to SQL Server. Check the server and ODBC settings.")
        raise


def render_sql(template: str, params: dict[str, str]) -> str:
    """Substitute trusted identifier fields. Bind data separately with pyodbc."""
    if not params:
        raise ValueError("SQL template parameters cannot be empty.")
    for key, value in params.items():
        if key not in _IDENTIFIER_PARAMS:
            raise ValueError(f"Unsupported SQL template parameter: {key}")
        if not isinstance(value, str) or not _SQL_IDENTIFIER.fullmatch(value):
            raise ValueError(f"Invalid SQL identifier for {key}.")

    for _, field, format_spec, conversion in Formatter().parse(template):
        if field is not None and (field not in params or format_spec or conversion):
            raise ValueError(f"Invalid or missing SQL template field: {field}")
    return template.format(**params)


def generate_uuid() -> str:
    """Generate a unique execution ID."""
    return str(uuid.uuid4())


def read_excel_sheets(path: str | Path) -> dict[str, pd.DataFrame]:
    """Read every worksheet while preserving Excel text and missing cells."""
    sheets = pd.read_excel(path, sheet_name=None, dtype=object, keep_default_na=False)
    return {name: frame.where(frame.ne(""), None) for name, frame in sheets.items()}


@contextmanager
def pipeline_run_lock(config: dict[str, str]) -> Iterator[None]:
    """Hold a database-scoped application lock for one complete pipeline run."""
    with closing(get_connection(config, autocommit=True)) as connection:
        with closing(connection.cursor()) as cursor:
            cursor.execute(
                """
                SET NOCOUNT ON;
                DECLARE @LockResult INT;
                EXEC @LockResult = sys.sp_getapplock
                    @Resource = ?,
                    @LockMode = 'Exclusive',
                    @LockOwner = 'Session',
                    @LockTimeout = 0;
                SELECT @LockResult;
                """,
                _RUN_LOCK,
            )
            result = cursor.fetchone()
            if result is None or result[0] is None or result[0] < 0:
                code = "unavailable" if result is None or result[0] is None else result[0]
                raise RuntimeError(f"Could not acquire the pipeline run lock (result {code}).")

            try:
                yield
            except BaseException:
                try:
                    _release_pipeline_lock(cursor)
                except (pyodbc.Error, RuntimeError):
                    logger.error("Could not release the run lock after the pipeline failed.")
                raise
            else:
                _release_pipeline_lock(cursor)


def _release_pipeline_lock(cursor: pyodbc.Cursor) -> None:
    cursor.execute(
        """
        SET NOCOUNT ON;
        DECLARE @LockResult INT;
        EXEC @LockResult = sys.sp_releaseapplock
            @Resource = ?,
            @LockOwner = 'Session';
        SELECT @LockResult;
        """,
        _RUN_LOCK,
    )
    release = cursor.fetchone()
    if release is None or release[0] is None or release[0] < 0:
        raise RuntimeError("Could not release the pipeline run lock.")
