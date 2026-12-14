
-- SCD Type 1 without deletion: DimShippers
-- Identifier parameters: database_name, schema_name, table_name
-- Bound parameter 1: execution_id
-- Transaction is managed by Python.

SET NOCOUNT ON;
SET XACT_ABORT ON;
DROP TABLE IF EXISTS #AcceptedShippers;

DECLARE @ExecutionID UNIQUEIDENTIFIER = ?;
DECLARE @SOR_SK INT;

DECLARE @RowsRead INT = 0;
DECLARE @RowsInserted INT = 0;
DECLARE @RowsUpdated INT = 0;
DECLARE @RowsDeleted INT = 0;
DECLARE @RowsQuarantined INT = 0;

-- Resolve the System of Record key.
SELECT @SOR_SK = SOR_SK
FROM [{database_name}].[{schema_name}].[Dim_SOR]
WHERE staging_raw_table_name = 'staging_raw_Shippers';

IF @SOR_SK IS NULL
    THROW 50001, 'SOR key not found for Shippers.', 1;

-- Reject batches with critical validation failures.
IF EXISTS (
    SELECT 1
    FROM [{database_name}].[audit].[staging_issues]
    WHERE execution_id = @ExecutionID
      AND severity = 'CRITICAL'
)
    THROW 50002, 'Critical staging validation failure.', 1;

-- Reject missing or duplicate shipper natural keys.
IF EXISTS (
    SELECT ShipperID
    FROM [{database_name}].[{schema_name}].[staging_raw_Shippers]
    WHERE execution_id = @ExecutionID
    GROUP BY ShipperID
    HAVING ShipperID IS NULL OR COUNT(*) > 1
)
    THROW 50003, 'Invalid or duplicate ShipperID.', 1;

-- Select accepted source rows from the current execution.
SELECT
    s.ShipperID,
    s.CompanyName,
    s.Phone,
    s.staging_raw_id_sk
INTO #AcceptedShippers
FROM [{database_name}].[{schema_name}].[staging_raw_Shippers] AS s
WHERE s.execution_id = @ExecutionID
  AND NOT EXISTS (
      SELECT 1
      FROM [{database_name}].[audit].[staging_issues] AS i
      WHERE i.execution_id = @ExecutionID
        AND i.source_table = 'staging_raw_Shippers'
        AND i.staging_raw_id_sk = s.staging_raw_id_sk
        AND i.severity IN ('CRITICAL', 'QUARANTINE')
  );

SELECT @RowsRead = COUNT(*)
FROM #AcceptedShippers;

-- Update existing shippers only when attributes change.
UPDATE t
SET
    CompanyName = s.CompanyName,
    Phone = s.Phone,
    SOR_SK = @SOR_SK,
    staging_raw_id_nk = s.staging_raw_id_sk
FROM [{database_name}].[{schema_name}].[{table_name}] AS t
INNER JOIN #AcceptedShippers AS s
    ON t.ShipperID_NK = s.ShipperID
WHERE EXISTS (
    SELECT t.CompanyName, t.Phone
    EXCEPT
    SELECT s.CompanyName, s.Phone
);

SET @RowsUpdated = @@ROWCOUNT;

-- Insert new shippers.
INSERT INTO [{database_name}].[{schema_name}].[{table_name}]
(
    ShipperID_NK,
    CompanyName,
    Phone,
    SOR_SK,
    staging_raw_id_nk
)
SELECT
    s.ShipperID,
    s.CompanyName,
    s.Phone,
    @SOR_SK,
    s.staging_raw_id_sk
FROM #AcceptedShippers AS s
WHERE NOT EXISTS (
    SELECT 1
    FROM [{database_name}].[{schema_name}].[{table_name}] AS t
        WITH (UPDLOCK, HOLDLOCK)
    WHERE t.ShipperID_NK = s.ShipperID
);

SET @RowsInserted = @@ROWCOUNT;

-- SCD Type 1 without deletion:
-- Existing shippers absent from the source remain unchanged.
-- Quarantined rows are counted by the validation task.

DROP TABLE #AcceptedShippers;

-- Return the five required audit counters.
SELECT
    @RowsRead AS rows_read,
    @RowsInserted AS rows_inserted,
    @RowsUpdated AS rows_updated,
    @RowsDeleted AS rows_deleted,
    @RowsQuarantined AS rows_quarantined;
