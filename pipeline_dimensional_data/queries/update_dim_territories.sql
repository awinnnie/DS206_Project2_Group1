-- SCD Type 3 with deletion: DimTerritories
-- Identifier parameters: database_name, schema_name, table_name
-- Bound parameter 1: execution_id
-- Transaction is managed by Python.

SET NOCOUNT ON;
SET XACT_ABORT ON;
DROP TABLE IF EXISTS #AcceptedTerritories;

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
WHERE staging_raw_table_name = 'staging_raw_Territories';

IF @SOR_SK IS NULL
    THROW 50001, 'SOR key not found for Territories.', 1;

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
    SELECT TerritoryID
    FROM [{database_name}].[{schema_name}].[staging_raw_Territories]
    WHERE execution_id = @ExecutionID
    GROUP BY TerritoryID
    HAVING TerritoryID IS NULL OR COUNT(*) > 1
)
    THROW 50003, 'Invalid or duplicate TerritoryID.', 1;

-- Read accepted rows from this run, preserving their original staging lineage.
SELECT
    s.TerritoryID,
    s.TerritoryDescription,
    s.TerritoryCode,
    s.RegionID AS RegionID_NK,
    r.RegionID_DURABLE_SK,
    s.staging_raw_id_sk
INTO #AcceptedTerritories
FROM [{database_name}].[{schema_name}].[staging_raw_Territories] AS s
LEFT JOIN [{database_name}].[{schema_name}].[DimRegion] AS r ON r.RegionID_NK = s.RegionID
WHERE s.execution_id = @ExecutionID
  AND NOT EXISTS (
      SELECT 1
      FROM [{database_name}].[audit].[staging_issues] AS i
      WHERE i.execution_id = @ExecutionID
        AND i.source_table = 'staging_raw_Territories'
        AND i.staging_raw_id_sk = s.staging_raw_id_sk
        AND i.severity IN ('CRITICAL', 'QUARANTINE')
  );

SET @RowsRead = @@ROWCOUNT;

DECLARE @EffectiveAt DATETIME2 = SYSDATETIME();

-- Preserve the previous description on changes to other territory attributes.
UPDATE t
SET
    t.TerritoryDescription_Prev1 = CASE WHEN description_change.DescriptionChanged = 1
        THEN t.TerritoryDescription ELSE t.TerritoryDescription_Prev1 END,
    t.TerritoryDescription_Prev1_ValidTo = CASE WHEN description_change.DescriptionChanged = 1
        THEN @EffectiveAt ELSE t.TerritoryDescription_Prev1_ValidTo END,
    t.TerritoryDescription = s.TerritoryDescription,
    t.TerritoryCode = s.TerritoryCode,
    t.RegionID_NK = s.RegionID_NK,
    t.RegionID_DURABLE_SK = s.RegionID_DURABLE_SK,
    t.SOR_SK = @SOR_SK,
    t.staging_raw_id_nk = s.staging_raw_id_sk
FROM [{database_name}].[{schema_name}].[{table_name}] AS t WITH (UPDLOCK, HOLDLOCK)
INNER JOIN #AcceptedTerritories AS s ON s.TerritoryID = t.TerritoryID_NK
CROSS APPLY (VALUES (CASE WHEN EXISTS (
    SELECT t.TerritoryDescription
    EXCEPT
    SELECT s.TerritoryDescription
) THEN 1 ELSE 0 END)) AS description_change (DescriptionChanged)
WHERE EXISTS (
    SELECT t.TerritoryDescription, t.TerritoryCode, t.RegionID_NK, t.RegionID_DURABLE_SK
    EXCEPT
    SELECT s.TerritoryDescription, s.TerritoryCode, s.RegionID_NK, s.RegionID_DURABLE_SK
);

SET @RowsUpdated = @@ROWCOUNT;

INSERT INTO [{database_name}].[{schema_name}].[{table_name}] (
    TerritoryID_NK,
    TerritoryDescription,
    TerritoryCode,
    RegionID_NK,
    RegionID_DURABLE_SK,
    SOR_SK,
    staging_raw_id_nk
)
SELECT
    s.TerritoryID,
    s.TerritoryDescription,
    s.TerritoryCode,
    s.RegionID_NK,
    s.RegionID_DURABLE_SK,
    @SOR_SK,
    s.staging_raw_id_sk
FROM #AcceptedTerritories AS s
WHERE NOT EXISTS (
    SELECT 1
    FROM [{database_name}].[{schema_name}].[{table_name}] AS t WITH (UPDLOCK, HOLDLOCK)
    WHERE t.TerritoryID_NK = s.TerritoryID
);

SET @RowsInserted = @@ROWCOUNT;

-- The warehouse FK cascades to FactOrders and the DDL triggers archive the deletes.
DELETE t
FROM [{database_name}].[{schema_name}].[{table_name}] AS t
WHERE NOT EXISTS (
    SELECT 1
    FROM [{database_name}].[{schema_name}].[staging_raw_Territories] AS raw
    WHERE raw.execution_id = @ExecutionID
      AND raw.TerritoryID = t.TerritoryID_NK
);

SET @RowsDeleted = @@ROWCOUNT;

DROP TABLE #AcceptedTerritories;

-- Return the five required audit counters.
SELECT
    @RowsRead AS rows_read,
    @RowsInserted AS rows_inserted,
    @RowsUpdated AS rows_updated,
    @RowsDeleted AS rows_deleted,
    @RowsQuarantined AS rows_quarantined;
