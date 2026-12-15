-- SCD Type 2: DimCustomers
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

DROP TABLE IF EXISTS #ChangedCustomers;
DROP TABLE IF EXISTS #AcceptedCustomers;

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
WHERE staging_raw_table_name = 'staging_raw_Customers';

IF @SOR_SK IS NULL
    THROW 50001, 'SOR key not found for Customers.', 1;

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
    SELECT CustomerID
    FROM [{database_name}].[{schema_name}].[staging_raw_Customers]
    WHERE execution_id = @ExecutionID
    GROUP BY CustomerID
    HAVING CustomerID IS NULL OR COUNT(*) > 1
)
    THROW 50003, 'Invalid or duplicate CustomerID.', 1;

-- Read accepted rows from this run, preserving their original staging lineage.
SELECT
    s.CustomerID,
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
    s.staging_raw_id_sk
INTO #AcceptedCustomers
FROM [{database_name}].[{schema_name}].[staging_raw_Customers] AS s
WHERE s.execution_id = @ExecutionID
  AND NOT EXISTS (
      SELECT 1
      FROM [{database_name}].[audit].[staging_issues] AS i
      WHERE i.execution_id = @ExecutionID
        AND i.source_table = 'staging_raw_Customers'
        AND i.staging_raw_id_sk = s.staging_raw_id_sk
        AND i.severity IN ('CRITICAL', 'QUARANTINE')
  );

SET @RowsRead = @@ROWCOUNT;

-- Select new and changed versions while locking the current and historical lookups.
-- A returning natural key keeps the durable key of its latest historical version.
SELECT s.*, COALESCE(t.CustomerID_DURABLE_SK, h.CustomerID_DURABLE_SK) AS CustomerID_DURABLE_SK
INTO #ChangedCustomers
FROM #AcceptedCustomers AS s
LEFT JOIN [{database_name}].[{schema_name}].[{table_name}] AS t WITH (UPDLOCK, HOLDLOCK)
    ON t.CustomerID_NK = s.CustomerID AND t.IsCurrent = 1
OUTER APPLY (
    SELECT TOP (1) history.CustomerID_DURABLE_SK
    FROM [{database_name}].[{schema_name}].[{table_name}] AS history WITH (UPDLOCK, HOLDLOCK)
    WHERE history.CustomerID_NK = s.CustomerID
      AND t.CustomerID_TABLE_SK IS NULL
    ORDER BY history.CustomerID_TABLE_SK DESC
) AS h
WHERE t.CustomerID_TABLE_SK IS NULL
   OR EXISTS (
       SELECT t.CompanyName, t.ContactName, t.ContactTitle, t.Address, t.City, t.Region, t.PostalCode,
              t.Country, t.Phone, t.Fax
       EXCEPT
       SELECT s.CompanyName, s.ContactName, s.ContactTitle, s.Address, s.City, s.Region, s.PostalCode,
              s.Country, s.Phone, s.Fax
   );

DECLARE @EffectiveAt DATETIME2 = SYSDATETIME();

-- Expire old versions on change or true source absence. A quarantined key is present.
UPDATE t
SET t.ValidTo = @EffectiveAt, t.IsCurrent = 0
FROM [{database_name}].[{schema_name}].[{table_name}] AS t
WHERE t.IsCurrent = 1
  AND (
      EXISTS (
          SELECT 1 FROM #ChangedCustomers AS s WHERE s.CustomerID = t.CustomerID_NK
      )
      OR NOT EXISTS (
          SELECT 1
          FROM [{database_name}].[{schema_name}].[staging_raw_Customers] AS raw
          WHERE raw.execution_id = @ExecutionID
            AND raw.CustomerID = t.CustomerID_NK
      )
  );

SET @RowsUpdated = @@ROWCOUNT;

UPDATE #ChangedCustomers
SET CustomerID_DURABLE_SK = NEXT VALUE FOR [{database_name}].[{schema_name}].[CustomerID_DURABLE_SK_Seq]
WHERE CustomerID_DURABLE_SK IS NULL;

INSERT INTO [{database_name}].[{schema_name}].[{table_name}] (
    CustomerID_DURABLE_SK,
    CustomerID_NK,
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
    SOR_SK,
    staging_raw_id_nk,
    ValidFrom,
    ValidTo,
    IsCurrent
)
SELECT
    s.CustomerID_DURABLE_SK,
    s.CustomerID,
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
    @SOR_SK,
    s.staging_raw_id_sk,
    @EffectiveAt,
    NULL,
    1
FROM #ChangedCustomers AS s;

SET @RowsInserted = @@ROWCOUNT;

DROP TABLE #ChangedCustomers;
DROP TABLE #AcceptedCustomers;

-- Return the five required audit counters.
SELECT
    @RowsRead AS rows_read,
    @RowsInserted AS rows_inserted,
    @RowsUpdated AS rows_updated,
    @RowsDeleted AS rows_deleted,
    @RowsQuarantined AS rows_quarantined;
