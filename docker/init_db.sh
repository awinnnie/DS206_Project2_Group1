#!/usr/bin/env bash
set -euo pipefail

: "${MSSQL_SA_PASSWORD:?Set MSSQL_SA_PASSWORD before database initialization.}"

sql_server_host="${SQL_SERVER_HOST:-sqlserver}"
ddl_dir="${DDL_DIR:-/usr/src/infrastructure_initiation}"
sqlcmd="${SQLCMD_PATH:-/opt/mssql-tools18/bin/sqlcmd}"

if [[ ! -x "$sqlcmd" ]]; then
    printf 'sqlcmd executable not found: %s\n' "$sqlcmd" >&2
    exit 1
fi

ddl_files=(
    dimensional_db_creation.sql
    staging_raw_table_creation.sql
    dimensional_db_table_creation.sql
)

for ddl_file in "${ddl_files[@]}"; do
    if [[ ! -r "$ddl_dir/$ddl_file" ]]; then
        printf 'Required SQL file is missing or unreadable: %s\n' "$ddl_dir/$ddl_file" >&2
        exit 1
    fi
done

export SQLCMDPASSWORD="$MSSQL_SA_PASSWORD"
connection_args=(-S "$sql_server_host" -U sa -d master -C -b)

max_attempts=30
for ((attempt = 1; attempt <= max_attempts; attempt++)); do
    if "$sqlcmd" "${connection_args[@]}" -l 2 -t 2 -Q 'SELECT 1;' >/dev/null 2>&1; then
        break
    fi
    if ((attempt == max_attempts)); then
        printf 'SQL Server did not become ready at %s. Check the server logs and connection settings.\n' "$sql_server_host" >&2
        exit 1
    fi
    sleep 2
done

for ddl_file in "${ddl_files[@]}"; do
    printf 'Running %s\n' "$ddl_file"
    if ! "$sqlcmd" "${connection_args[@]}" -i "$ddl_dir/$ddl_file"; then
        printf 'Database initialization failed while running %s.\n' "$ddl_file" >&2
        exit 1
    fi
done

printf 'ORDER_DDS initialization completed.\n'
