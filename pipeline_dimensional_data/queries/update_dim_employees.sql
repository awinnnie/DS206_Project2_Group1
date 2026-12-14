
-- SCD Type 1 with deletion: DimEmployees
-- Identifier parameters: database_name, schema_name, table_name
-- Bound parameter 1: execution_id
-- Transaction is managed by Python.

SET NOCOUNT ON;
SET XACT_ABORT ON;
DROP TABLE IF EXISTS #AcceptedEmployees;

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
WHERE staging_raw_table_name = 'staging_raw_Employees';

IF @SOR_SK IS NULL
    THROW 50001, 'SOR key not found for Employees.', 1;

-- Reject batches with critical validation failures.
IF EXISTS (
    SELECT 1
    FROM [{database_name}].[audit].[staging_issues]
    WHERE execution_id = @ExecutionID
      AND severity = 'CRITICAL'
)
    THROW 50002, 'Critical staging validation failure.', 1;

-- Reject missing or duplicate employee natural keys.
IF EXISTS (
    SELECT EmployeeID
    FROM [{database_name}].[{schema_name}].[staging_raw_Employees]
    WHERE execution_id = @ExecutionID
    GROUP BY EmployeeID
    HAVING EmployeeID IS NULL OR COUNT(*) > 1
)
    THROW 50003, 'Invalid or duplicate EmployeeID.', 1;

-- Select accepted employees from the current execution.
SELECT
    s.EmployeeID,
    s.LastName,
    s.FirstName,
    s.Title,
    s.TitleOfCourtesy,
    s.BirthDate,
    s.HireDate,
    s.Address,
    s.City,
    s.Region,
    s.PostalCode,
    s.Country,
    s.HomePhone,
    s.Extension,
    s.Notes,
    s.ReportsTo,
    s.PhotoPath,
    s.staging_raw_id_sk
INTO #AcceptedEmployees
FROM [{database_name}].[{schema_name}].[staging_raw_Employees] AS s
WHERE s.execution_id = @ExecutionID
  AND NOT EXISTS (
      SELECT 1
      FROM [{database_name}].[audit].[staging_issues] AS i
      WHERE i.execution_id = @ExecutionID
        AND i.source_table = 'staging_raw_Employees'
        AND i.staging_raw_id_sk = s.staging_raw_id_sk
        AND i.severity IN ('CRITICAL', 'QUARANTINE')
  );

SELECT @RowsRead = COUNT(*)
FROM #AcceptedEmployees;

-- Insert new employees before resolving manager keys.
INSERT INTO [{database_name}].[{schema_name}].[{table_name}]
(
    EmployeeID_NK,
    LastName,
    FirstName,
    Title,
    TitleOfCourtesy,
    BirthDate,
    HireDate,
    Address,
    City,
    Region,
    PostalCode,
    Country,
    HomePhone,
    Extension,
    Notes,
    ReportsTo_NK,
    ReportsTo_DURABLE_SK,
    PhotoPath,
    SOR_SK,
    staging_raw_id_nk
)
SELECT
    s.EmployeeID,
    s.LastName,
    s.FirstName,
    s.Title,
    s.TitleOfCourtesy,
    s.BirthDate,
    s.HireDate,
    s.Address,
    s.City,
    s.Region,
    s.PostalCode,
    s.Country,
    s.HomePhone,
    s.Extension,
    s.Notes,
    s.ReportsTo,
    NULL,
    s.PhotoPath,
    @SOR_SK,
    s.staging_raw_id_sk
FROM #AcceptedEmployees AS s
WHERE NOT EXISTS (
    SELECT 1
    FROM [{database_name}].[{schema_name}].[{table_name}] AS t
        WITH (UPDLOCK, HOLDLOCK)
    WHERE t.EmployeeID_NK = s.EmployeeID
);

SET @RowsInserted = @@ROWCOUNT;

-- Delete employees genuinely absent from the source.
-- Use all raw keys, including quarantined rows.
-- Staging and validation must confirm a complete source batch.
-- Fact deletions and archiving are handled by the existing
-- cascade constraints and AFTER DELETE triggers.

DELETE t
FROM [{database_name}].[{schema_name}].[{table_name}] AS t
WHERE NOT EXISTS (
    SELECT 1
    FROM [{database_name}].[{schema_name}].[staging_raw_Employees] AS s
    WHERE s.execution_id = @ExecutionID
      AND s.EmployeeID = t.EmployeeID_NK
);

SET @RowsDeleted = @@ROWCOUNT;

-- Update employee attributes and resolve manager durable keys.
-- All new employees have now received their surrogate keys.

UPDATE t
SET
    LastName = s.LastName,
    FirstName = s.FirstName,
    Title = s.Title,
    TitleOfCourtesy = s.TitleOfCourtesy,
    BirthDate = s.BirthDate,
    HireDate = s.HireDate,
    Address = s.Address,
    City = s.City,
    Region = s.Region,
    PostalCode = s.PostalCode,
    Country = s.Country,
    HomePhone = s.HomePhone,
    Extension = s.Extension,
    Notes = s.Notes,
    ReportsTo_NK = s.ReportsTo,
    ReportsTo_DURABLE_SK = m.EmployeeID_DURABLE_SK,
    PhotoPath = s.PhotoPath,
    SOR_SK = @SOR_SK,
    staging_raw_id_nk = s.staging_raw_id_sk
FROM [{database_name}].[{schema_name}].[{table_name}] AS t
INNER JOIN #AcceptedEmployees AS s
    ON t.EmployeeID_NK = s.EmployeeID
LEFT JOIN [{database_name}].[{schema_name}].[{table_name}] AS m
    ON m.EmployeeID_NK = s.ReportsTo
WHERE EXISTS (
    SELECT
        t.LastName,
        t.FirstName,
        t.Title,
        t.TitleOfCourtesy,
        t.BirthDate,
        t.HireDate,
        t.Address,
        t.City,
        t.Region,
        t.PostalCode,
        t.Country,
        t.HomePhone,
        t.Extension,
        t.Notes,
        t.ReportsTo_NK,
        t.ReportsTo_DURABLE_SK,
        t.PhotoPath
    EXCEPT
    SELECT
        s.LastName,
        s.FirstName,
        s.Title,
        s.TitleOfCourtesy,
        s.BirthDate,
        s.HireDate,
        s.Address,
        s.City,
        s.Region,
        s.PostalCode,
        s.Country,
        s.HomePhone,
        s.Extension,
        s.Notes,
        s.ReportsTo,
        m.EmployeeID_DURABLE_SK,
        s.PhotoPath
);

SET @RowsUpdated = @@ROWCOUNT;

DROP TABLE #AcceptedEmployees;

-- Return the five required audit counters.
SELECT
    @RowsRead AS rows_read,
    @RowsInserted AS rows_inserted,
    @RowsUpdated AS rows_updated,
    @RowsDeleted AS rows_deleted,
    @RowsQuarantined AS rows_quarantined;
