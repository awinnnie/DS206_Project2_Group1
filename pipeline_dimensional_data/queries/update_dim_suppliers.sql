-- SCD Type 4: supplier current and history
-- Identifier parameters: database_name, schema_name
-- The task label DimSuppliers represents both physical supplier tables.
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

DROP TABLE IF EXISTS #ChangedSuppliers;
DROP TABLE IF EXISTS #AcceptedSuppliers;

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
WHERE staging_raw_table_name = 'staging_raw_Suppliers';

IF @SOR_SK IS NULL
    THROW 50001, 'SOR key not found for Suppliers.', 1;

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
    SELECT SupplierID
    FROM [{database_name}].[{schema_name}].[staging_raw_Suppliers]
    WHERE execution_id = @ExecutionID
    GROUP BY SupplierID
    HAVING SupplierID IS NULL OR COUNT(*) > 1
)
    THROW 50003, 'Invalid or duplicate SupplierID.', 1;

-- Read accepted rows from this run, preserving their original staging lineage.
SELECT
    s.SupplierID,
    s.CompanyName,
    s.ContactName,
    s.ContactTitle,
    s.Address,
    s.City,
    s.Region,
    s.PostalCode,
    s.Country,
    s.Phone,
    s.Fax,
    s.HomePage,
    s.staging_raw_id_sk
INTO #AcceptedSuppliers
FROM [{database_name}].[{schema_name}].[staging_raw_Suppliers] AS s
WHERE s.execution_id = @ExecutionID
  AND NOT EXISTS (
      SELECT 1
      FROM [{database_name}].[audit].[staging_issues] AS i
      WHERE i.execution_id = @ExecutionID
        AND i.source_table = 'staging_raw_Suppliers'
        AND i.staging_raw_id_sk = s.staging_raw_id_sk
        AND i.severity IN ('CRITICAL', 'QUARANTINE')
  );

SET @RowsRead = @@ROWCOUNT;

-- Keep a returning supplier's durable key, even after removal from the current table.
SELECT s.*, COALESCE(t.SupplierID_DURABLE_SK, h.SupplierID_DURABLE_SK) AS SupplierID_DURABLE_SK
INTO #ChangedSuppliers
FROM #AcceptedSuppliers AS s
LEFT JOIN [{database_name}].[{schema_name}].[DimSuppliers_Current] AS t WITH (UPDLOCK, HOLDLOCK)
    ON t.SupplierID_NK = s.SupplierID
OUTER APPLY (
    SELECT TOP (1) history.SupplierID_DURABLE_SK
    FROM [{database_name}].[{schema_name}].[DimSuppliers_History] AS history WITH (UPDLOCK, HOLDLOCK)
    WHERE history.SupplierID_NK = s.SupplierID
      AND t.SupplierID_NK IS NULL
    ORDER BY history.SupplierID_TABLE_SK DESC
) AS h
WHERE t.SupplierID_NK IS NULL
   OR EXISTS (
       SELECT t.CompanyName, t.ContactName, t.ContactTitle, t.Address, t.City, t.Region, t.PostalCode,
              t.Country, t.Phone, t.Fax, t.HomePage
       EXCEPT
       SELECT s.CompanyName, s.ContactName, s.ContactTitle, s.Address, s.City, s.Region, s.PostalCode,
              s.Country, s.Phone, s.Fax, s.HomePage
   );

DECLARE @EffectiveAt DATETIME2 = SYSDATETIME();

-- Close history for changed or missing suppliers before inserting an open version.
UPDATE t
SET t.ValidTo = @EffectiveAt, t.IsCurrent = 0
FROM [{database_name}].[{schema_name}].[DimSuppliers_History] AS t
WHERE t.IsCurrent = 1
  AND (
      EXISTS (
          SELECT 1 FROM #ChangedSuppliers AS s WHERE s.SupplierID = t.SupplierID_NK
      )
      OR NOT EXISTS (
          SELECT 1
          FROM [{database_name}].[{schema_name}].[staging_raw_Suppliers] AS raw
          WHERE raw.execution_id = @ExecutionID
            AND raw.SupplierID = t.SupplierID_NK
      )
  );

SET @RowsUpdated = @@ROWCOUNT;

UPDATE #ChangedSuppliers
SET SupplierID_DURABLE_SK = NEXT VALUE FOR [{database_name}].[{schema_name}].[SupplierID_DURABLE_SK_Seq]
WHERE SupplierID_DURABLE_SK IS NULL;

UPDATE t
SET
    t.CompanyName = s.CompanyName,
    t.ContactName = s.ContactName,
    t.ContactTitle = s.ContactTitle,
    t.Address = s.Address,
    t.City = s.City,
    t.Region = s.Region,
    t.PostalCode = s.PostalCode,
    t.Country = s.Country,
    t.Phone = s.Phone,
    t.Fax = s.Fax,
    t.HomePage = s.HomePage,
    t.SOR_SK = @SOR_SK,
    t.staging_raw_id_nk = s.staging_raw_id_sk
FROM [{database_name}].[{schema_name}].[DimSuppliers_Current] AS t
INNER JOIN #ChangedSuppliers AS s ON s.SupplierID = t.SupplierID_NK;

SET @RowsUpdated += @@ROWCOUNT;

INSERT INTO [{database_name}].[{schema_name}].[DimSuppliers_Current] (
    SupplierID_DURABLE_SK,
    SupplierID_NK,
    CompanyName,
    ContactName,
    ContactTitle,
    Address,
    City,
    Region,
    PostalCode,
    Country,
    Phone,
    Fax,
    HomePage,
    SOR_SK,
    staging_raw_id_nk
)
SELECT
    s.SupplierID_DURABLE_SK,
    s.SupplierID,
    s.CompanyName,
    s.ContactName,
    s.ContactTitle,
    s.Address,
    s.City,
    s.Region,
    s.PostalCode,
    s.Country,
    s.Phone,
    s.Fax,
    s.HomePage,
    @SOR_SK,
    s.staging_raw_id_sk
FROM #ChangedSuppliers AS s
WHERE NOT EXISTS (
    SELECT 1
    FROM [{database_name}].[{schema_name}].[DimSuppliers_Current] AS t WITH (UPDLOCK, HOLDLOCK)
    WHERE t.SupplierID_NK = s.SupplierID
);

SET @RowsInserted = @@ROWCOUNT;

INSERT INTO [{database_name}].[{schema_name}].[DimSuppliers_History] (
    SupplierID_DURABLE_SK,
    SupplierID_NK,
    CompanyName,
    ContactName,
    ContactTitle,
    Address,
    City,
    Region,
    PostalCode,
    Country,
    Phone,
    Fax,
    HomePage,
    SOR_SK,
    staging_raw_id_nk,
    ValidFrom,
    ValidTo,
    IsCurrent
)
SELECT
    s.SupplierID_DURABLE_SK,
    s.SupplierID,
    s.CompanyName,
    s.ContactName,
    s.ContactTitle,
    s.Address,
    s.City,
    s.Region,
    s.PostalCode,
    s.Country,
    s.Phone,
    s.Fax,
    s.HomePage,
    @SOR_SK,
    s.staging_raw_id_sk,
    @EffectiveAt,
    NULL,
    1
FROM #ChangedSuppliers AS s;

SET @RowsInserted += @@ROWCOUNT;

DELETE t
FROM [{database_name}].[{schema_name}].[DimSuppliers_Current] AS t
WHERE NOT EXISTS (
    SELECT 1
    FROM [{database_name}].[{schema_name}].[staging_raw_Suppliers] AS raw
    WHERE raw.execution_id = @ExecutionID
      AND raw.SupplierID = t.SupplierID_NK
);

SET @RowsDeleted = @@ROWCOUNT;

DROP TABLE #ChangedSuppliers;
DROP TABLE #AcceptedSuppliers;

-- Return the five required audit counters.
SELECT
    @RowsRead AS rows_read,
    @RowsInserted AS rows_inserted,
    @RowsUpdated AS rows_updated,
    @RowsDeleted AS rows_deleted,
    @RowsQuarantined AS rows_quarantined;
