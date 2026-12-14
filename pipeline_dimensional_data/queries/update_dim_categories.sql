
-- SCD Type 1 with deletion: DimCategories
-- Identifier parameters: database_name, schema_name, table_name
-- Bound parameter 1: execution_id
-- Transaction is managed by Python.

SET NOCOUNT ON;
SET XACT_ABORT ON;
DROP TABLE IF EXISTS #AcceptedCategories;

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
WHERE staging_raw_table_name = 'staging_raw_Categories';

IF @SOR_SK IS NULL
    THROW 50001, 'SOR key not found for Categories.', 1;

-- Prevent processing a batch with critical validation failures.
IF EXISTS (
    SELECT 1
    FROM [{database_name}].[audit].[staging_issues]
    WHERE execution_id = @ExecutionID
      AND severity = 'CRITICAL'
)
    THROW 50002, 'Critical staging validation failure.', 1;

-- Reject missing or duplicate natural keys.
IF EXISTS (
    SELECT CategoryID
    FROM [{database_name}].[{schema_name}].[staging_raw_Categories]
    WHERE execution_id = @ExecutionID
    GROUP BY CategoryID
    HAVING CategoryID IS NULL OR COUNT(*) > 1
)
    THROW 50003, 'Invalid or duplicate CategoryID.', 1;

-- Select accepted source rows from the current execution.
SELECT
    s.CategoryID,
    s.CategoryName,
    s.Description,
    s.staging_raw_id_sk
INTO #AcceptedCategories
FROM [{database_name}].[{schema_name}].[staging_raw_Categories] AS s
WHERE s.execution_id = @ExecutionID
  AND NOT EXISTS (
      SELECT 1
      FROM [{database_name}].[audit].[staging_issues] AS i
      WHERE i.execution_id = @ExecutionID
        AND i.source_table = 'staging_raw_Categories'
        AND i.staging_raw_id_sk = s.staging_raw_id_sk
        AND i.severity IN ('CRITICAL', 'QUARANTINE')
  );

SELECT @RowsRead = COUNT(*)
FROM #AcceptedCategories;

-- Update existing categories only when attributes change.
UPDATE t
SET
    t.CategoryName = s.CategoryName,
    t.Description = s.Description,
    t.SOR_SK = @SOR_SK,
    t.staging_raw_id_nk = s.staging_raw_id_sk
FROM [{database_name}].[{schema_name}].[{table_name}] AS t
INNER JOIN #AcceptedCategories AS s
    ON t.CategoryID_NK = s.CategoryID
WHERE EXISTS (
    SELECT t.CategoryName, t.Description
    EXCEPT
    SELECT s.CategoryName, s.Description
);

SET @RowsUpdated = @@ROWCOUNT;

-- Insert new categories.
INSERT INTO [{database_name}].[{schema_name}].[{table_name}]
(
    CategoryID_NK,
    CategoryName,
    Description,
    SOR_SK,
    staging_raw_id_nk
)
SELECT
    s.CategoryID,
    s.CategoryName,
    s.Description,
    @SOR_SK,
    s.staging_raw_id_sk
FROM #AcceptedCategories AS s
WHERE NOT EXISTS (
    SELECT 1
    FROM [{database_name}].[{schema_name}].[{table_name}] AS t
    WHERE t.CategoryID_NK = s.CategoryID
);

SET @RowsInserted = @@ROWCOUNT;

-- Delete categories genuinely absent from the source batch.
-- Use all raw keys, including quarantined rows.
-- The staging and validation tasks must confirm that the
-- complete source snapshot was loaded before this task runs.
DELETE t
FROM [{database_name}].[{schema_name}].[{table_name}] AS t
WHERE NOT EXISTS (
    SELECT 1
    FROM [{database_name}].[{schema_name}].[staging_raw_Categories] AS s
    WHERE s.execution_id = @ExecutionID
      AND s.CategoryID = t.CategoryID_NK
);

SET @RowsDeleted = @@ROWCOUNT;

DROP TABLE #AcceptedCategories;

-- Return the five required audit counters.
SELECT
    @RowsRead AS rows_read,
    @RowsInserted AS rows_inserted,
    @RowsUpdated AS rows_updated,
    @RowsDeleted AS rows_deleted,
    @RowsQuarantined AS rows_quarantined;
