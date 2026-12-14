
-- SCD Type 1 without deletion: DimRegion
-- Identifier parameters: database_name, schema_name, table_name
-- Bound parameter 1: execution_id
-- Transaction is managed by Python.

SET NOCOUNT ON;
SET XACT_ABORT ON;
DROP TABLE IF EXISTS #AcceptedRegion;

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
WHERE staging_raw_table_name = 'staging_raw_Region';

IF @SOR_SK IS NULL
    THROW 50001, 'SOR key not found for Region.', 1;

-- Reject batches with critical validation failures.
IF EXISTS (
    SELECT 1
    FROM [{database_name}].[audit].[staging_issues]
    WHERE execution_id = @ExecutionID
      AND severity = 'CRITICAL'
)
    THROW 50002, 'Critical staging validation failure.', 1;

-- Reject missing or duplicate region natural keys.
IF EXISTS (
    SELECT RegionID
    FROM [{database_name}].[{schema_name}].[staging_raw_Region]
    WHERE execution_id = @ExecutionID
    GROUP BY RegionID
    HAVING RegionID IS NULL OR COUNT(*) > 1
)
    THROW 50003, 'Invalid or duplicate RegionID.', 1;

-- Select accepted source rows from the current execution.
SELECT
    s.RegionID,
    s.RegionDescription,
    s.RegionCategory,
    s.RegionImportance,
    s.staging_raw_id_sk
INTO #AcceptedRegion
FROM [{database_name}].[{schema_name}].[staging_raw_Region] AS s
WHERE s.execution_id = @ExecutionID
  AND NOT EXISTS (
      SELECT 1
      FROM [{database_name}].[audit].[staging_issues] AS i
      WHERE i.execution_id = @ExecutionID
        AND i.source_table = 'staging_raw_Region'
        AND i.staging_raw_id_sk = s.staging_raw_id_sk
        AND i.severity IN ('CRITICAL', 'QUARANTINE')
  );

SELECT @RowsRead = COUNT(*)
FROM #AcceptedRegion;

-- Update existing regions only when attributes change.
UPDATE t
SET
    RegionDescription = s.RegionDescription,
    RegionCategory = s.RegionCategory,
    RegionImportance = s.RegionImportance,
    SOR_SK = @SOR_SK,
    staging_raw_id_nk = s.staging_raw_id_sk
FROM [{database_name}].[{schema_name}].[{table_name}] AS t
INNER JOIN #AcceptedRegion AS s
    ON t.RegionID_NK = s.RegionID
WHERE EXISTS (
    SELECT
        t.RegionDescription,
        t.RegionCategory,
        t.RegionImportance
    EXCEPT
    SELECT
        s.RegionDescription,
        s.RegionCategory,
        s.RegionImportance
);

SET @RowsUpdated = @@ROWCOUNT;

-- Insert new regions.
INSERT INTO [{database_name}].[{schema_name}].[{table_name}]
(
    RegionID_NK,
    RegionDescription,
    RegionCategory,
    RegionImportance,
    SOR_SK,
    staging_raw_id_nk
)
SELECT
    s.RegionID,
    s.RegionDescription,
    s.RegionCategory,
    s.RegionImportance,
    @SOR_SK,
    s.staging_raw_id_sk
FROM #AcceptedRegion AS s
WHERE NOT EXISTS (
    SELECT 1
    FROM [{database_name}].[{schema_name}].[{table_name}] AS t
        WITH (UPDLOCK, HOLDLOCK)
    WHERE t.RegionID_NK = s.RegionID
);

SET @RowsInserted = @@ROWCOUNT;

-- SCD Type 1 without deletion:
-- Existing regions absent from the source remain unchanged.
-- Quarantined rows are counted by the validation task.

DROP TABLE #AcceptedRegion;

-- Return the five required audit counters.
SELECT
    @RowsRead AS rows_read,
    @RowsInserted AS rows_inserted,
    @RowsUpdated AS rows_updated,
    @RowsDeleted AS rows_deleted,
    @RowsQuarantined AS rows_quarantined;
