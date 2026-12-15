-- SCD Type 2: DimProducts
-- Identifier parameters: database_name, schema_name, table_name
-- Bound parameter 1: execution_id
-- Transaction is managed by Python.

SET NOCOUNT ON;
SET XACT_ABORT ON;

-- Match the warehouse DDL's filtered-index session settings.
SET ANSI_NULLS ON;
SET ANSI_PADDING ON;
SET ANSI_WARNINGS ON;
SET ARITHABORT ON;
SET CONCAT_NULL_YIELDS_NULL ON;
SET NUMERIC_ROUNDABORT OFF;
SET QUOTED_IDENTIFIER ON;

DROP TABLE IF EXISTS #ChangedProducts;
DROP TABLE IF EXISTS #AcceptedProducts;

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
WHERE staging_raw_table_name = 'staging_raw_Products';

IF @SOR_SK IS NULL
    THROW 50001, 'SOR key not found for Products.', 1;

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
    SELECT ProductID
    FROM [{database_name}].[{schema_name}].[staging_raw_Products]
    WHERE execution_id = @ExecutionID
    GROUP BY ProductID
    HAVING ProductID IS NULL OR COUNT(*) > 1
)
    THROW 50003, 'Invalid or duplicate ProductID.', 1;

-- Read accepted rows from this run, preserving their original staging lineage.
SELECT
    s.ProductID,
    s.ProductName,
    s.SupplierID AS SupplierID_NK,
    sup.SupplierID_DURABLE_SK,
    s.CategoryID AS CategoryID_NK,
    cat.CategoryID_DURABLE_SK,
    s.QuantityPerUnit,
    s.UnitPrice,
    s.UnitsInStock,
    s.UnitsOnOrder,
    s.ReorderLevel,
    s.Discontinued,
    s.staging_raw_id_sk
INTO #AcceptedProducts
FROM [{database_name}].[{schema_name}].[staging_raw_Products] AS s
LEFT JOIN [{database_name}].[{schema_name}].[DimSuppliers_Current] AS sup ON sup.SupplierID_NK = s.SupplierID
LEFT JOIN [{database_name}].[{schema_name}].[DimCategories] AS cat ON cat.CategoryID_NK = s.CategoryID
WHERE s.execution_id = @ExecutionID
  AND NOT EXISTS (
      SELECT 1
      FROM [{database_name}].[audit].[staging_issues] AS i
      WHERE i.execution_id = @ExecutionID
        AND i.source_table = 'staging_raw_Products'
        AND i.staging_raw_id_sk = s.staging_raw_id_sk
        AND i.severity IN ('CRITICAL', 'QUARANTINE')
  );

SET @RowsRead = @@ROWCOUNT;

-- Select new and changed versions while locking the current and historical lookups.
-- A returning natural key keeps the durable key of its latest historical version.
SELECT s.*, COALESCE(t.ProductID_DURABLE_SK, h.ProductID_DURABLE_SK) AS ProductID_DURABLE_SK
INTO #ChangedProducts
FROM #AcceptedProducts AS s
LEFT JOIN [{database_name}].[{schema_name}].[{table_name}] AS t WITH (UPDLOCK, HOLDLOCK)
    ON t.ProductID_NK = s.ProductID AND t.IsCurrent = 1
OUTER APPLY (
    SELECT TOP (1) history.ProductID_DURABLE_SK
    FROM [{database_name}].[{schema_name}].[{table_name}] AS history WITH (UPDLOCK, HOLDLOCK)
    WHERE history.ProductID_NK = s.ProductID
      AND t.ProductID_TABLE_SK IS NULL
    ORDER BY history.ProductID_TABLE_SK DESC
) AS h
WHERE t.ProductID_TABLE_SK IS NULL
   OR EXISTS (
       SELECT t.ProductName, t.SupplierID_NK, t.SupplierID_DURABLE_SK, t.CategoryID_NK,
              t.CategoryID_DURABLE_SK, t.QuantityPerUnit, t.UnitPrice, t.UnitsInStock, t.UnitsOnOrder,
              t.ReorderLevel, t.Discontinued
       EXCEPT
       SELECT s.ProductName, s.SupplierID_NK, s.SupplierID_DURABLE_SK, s.CategoryID_NK,
              s.CategoryID_DURABLE_SK, s.QuantityPerUnit, s.UnitPrice, s.UnitsInStock, s.UnitsOnOrder,
              s.ReorderLevel, s.Discontinued
   );

DECLARE @EffectiveAt DATETIME2 = SYSDATETIME();

-- Expire old versions on change or true source absence. A quarantined key is present.
UPDATE t
SET t.ValidTo = @EffectiveAt, t.IsCurrent = 0
FROM [{database_name}].[{schema_name}].[{table_name}] AS t
WHERE t.IsCurrent = 1
  AND (
      EXISTS (
          SELECT 1 FROM #ChangedProducts AS s WHERE s.ProductID = t.ProductID_NK
      )
      OR NOT EXISTS (
          SELECT 1
          FROM [{database_name}].[{schema_name}].[staging_raw_Products] AS raw
          WHERE raw.execution_id = @ExecutionID
            AND raw.ProductID = t.ProductID_NK
      )
  );

SET @RowsUpdated = @@ROWCOUNT;

UPDATE #ChangedProducts
SET ProductID_DURABLE_SK = NEXT VALUE FOR [{database_name}].[{schema_name}].[ProductID_DURABLE_SK_Seq]
WHERE ProductID_DURABLE_SK IS NULL;

INSERT INTO [{database_name}].[{schema_name}].[{table_name}] (
    ProductID_DURABLE_SK,
    ProductID_NK,
    ProductName,
    SupplierID_NK,
    SupplierID_DURABLE_SK,
    CategoryID_NK,
    CategoryID_DURABLE_SK,
    QuantityPerUnit,
    UnitPrice,
    UnitsInStock,
    UnitsOnOrder,
    ReorderLevel,
    Discontinued,
    SOR_SK,
    staging_raw_id_nk,
    ValidFrom,
    ValidTo,
    IsCurrent
)
SELECT
    s.ProductID_DURABLE_SK,
    s.ProductID,
    s.ProductName,
    s.SupplierID_NK,
    s.SupplierID_DURABLE_SK,
    s.CategoryID_NK,
    s.CategoryID_DURABLE_SK,
    s.QuantityPerUnit,
    s.UnitPrice,
    s.UnitsInStock,
    s.UnitsOnOrder,
    s.ReorderLevel,
    s.Discontinued,
    @SOR_SK,
    s.staging_raw_id_sk,
    @EffectiveAt,
    NULL,
    1
FROM #ChangedProducts AS s;

SET @RowsInserted = @@ROWCOUNT;

DROP TABLE #ChangedProducts;
DROP TABLE #AcceptedProducts;

-- Return the five required audit counters.
SELECT
    @RowsRead AS rows_read,
    @RowsInserted AS rows_inserted,
    @RowsUpdated AS rows_updated,
    @RowsDeleted AS rows_deleted,
    @RowsQuarantined AS rows_quarantined;
