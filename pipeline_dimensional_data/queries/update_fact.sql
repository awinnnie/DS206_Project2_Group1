
-- FactOrders accumulating snapshot
-- Grain: OrderID + ProductID
-- Identifier parameters: database_name, schema_name, table_name
-- Bound parameters: execution_id, start_date, end_date
-- Transaction is managed by Python.

SET NOCOUNT ON;
SET XACT_ABORT ON;
DROP TABLE IF EXISTS #ValidFacts;
DROP TABLE IF EXISTS #FactCandidates;
DROP TABLE IF EXISTS #AcceptedOrderLines;

DECLARE @ExecutionID UNIQUEIDENTIFIER = ?;
DECLARE @StartDate DATE = ?;
DECLARE @EndDate DATE = ?;
DECLARE @SOR_SK INT;
DECLARE @SnapshotDate DATETIME2 = SYSDATETIME();

DECLARE @RowsRead INT = 0;
DECLARE @RowsInserted INT = 0;
DECLARE @RowsUpdated INT = 0;
DECLARE @RowsDeleted INT = 0;
DECLARE @RowsQuarantined INT = 0;

-- Validate the date interval.
IF @StartDate IS NULL
   OR @EndDate IS NULL
   OR @StartDate > @EndDate
    THROW 50010, 'Invalid fact date interval.', 1;

DECLARE @StartBoundary DATETIME2 =
    CONVERT(DATETIME2, @StartDate);

DECLARE @EndExclusive DATETIME2 =
    DATEADD(
        DAY,
        1,
        CONVERT(
            DATETIME2,
            NULLIF(@EndDate, CONVERT(DATE, '99991231', 112))
        )
    );

-- Resolve the System of Record key.
SELECT @SOR_SK = SOR_SK
FROM [{database_name}].[{schema_name}].[Dim_SOR]
WHERE staging_raw_table_name = 'staging_raw_OrderDetails';

IF @SOR_SK IS NULL
    THROW 50011, 'SOR key not found for OrderDetails.', 1;

-- Reject batches with critical validation failures.
IF EXISTS (
    SELECT 1
    FROM [{database_name}].[audit].[staging_issues]
    WHERE execution_id = @ExecutionID
      AND severity = 'CRITICAL'
)
    THROW 50012, 'Critical staging validation failure.', 1;

-- Reject invalid or duplicate order keys.
IF EXISTS (
    SELECT OrderID
    FROM [{database_name}].[{schema_name}].[staging_raw_Orders]
    WHERE execution_id = @ExecutionID
    GROUP BY OrderID
    HAVING OrderID IS NULL OR COUNT(*) > 1
)
    THROW 50013, 'Invalid or duplicate OrderID.', 1;

-- Reject invalid or duplicate order-detail keys.
IF EXISTS (
    SELECT OrderID, ProductID
    FROM [{database_name}].[{schema_name}].[staging_raw_OrderDetails]
    WHERE execution_id = @ExecutionID
    GROUP BY OrderID, ProductID
    HAVING OrderID IS NULL
        OR ProductID IS NULL
        OR COUNT(*) > 1
)
    THROW 50014, 'Invalid or duplicate order-detail key.', 1;

-- Join accepted order headers and details from the same execution.
SELECT
    d.OrderID AS OrderID_NK,
    d.ProductID AS ProductID_NK,
    o.CustomerID AS CustomerID_NK,
    o.EmployeeID AS EmployeeID_NK,
    o.ShipVia AS ShipperID_NK,
    o.TerritoryID AS TerritoryID_NK,
    o.OrderDate,
    o.RequiredDate,
    o.ShippedDate,
    o.Freight,
    o.ShipName,
    o.ShipAddress,
    o.ShipCity,
    o.ShipRegion,
    o.ShipPostalCode,
    o.ShipCountry,
    d.UnitPrice,
    d.Quantity,
    d.Discount,
    d.staging_raw_id_sk
INTO #AcceptedOrderLines
FROM [{database_name}].[{schema_name}].[staging_raw_OrderDetails] AS d
INNER JOIN [{database_name}].[{schema_name}].[staging_raw_Orders] AS o
    ON o.OrderID = d.OrderID
   AND o.execution_id = d.execution_id
WHERE d.execution_id = @ExecutionID
  AND o.OrderDate IS NOT NULL
  AND NOT EXISTS (
      SELECT 1
      FROM [{database_name}].[audit].[staging_issues] AS i
      WHERE i.execution_id = @ExecutionID
        AND i.source_table = 'staging_raw_Orders'
        AND i.staging_raw_id_sk = o.staging_raw_id_sk
        AND i.severity IN ('CRITICAL', 'QUARANTINE')
  )
  AND NOT EXISTS (
      SELECT 1
      FROM [{database_name}].[audit].[staging_issues] AS i
      WHERE i.execution_id = @ExecutionID
        AND i.source_table = 'staging_raw_OrderDetails'
        AND i.staging_raw_id_sk = d.staging_raw_id_sk
        AND i.severity IN ('CRITICAL', 'QUARANTINE')
  );

-- Resolve dimension surrogate keys.
-- Existing facts retain their original SCD2 versions when
-- the corresponding natural keys remain unchanged.
-- New facts use the current dimension versions.
-- Previously archived facts can supply historical attribution
-- when a line is restored.

SELECT
    s.OrderID_NK,
    s.ProductID_NK,

    COALESCE(
        pc.CustomerID_TABLE_SK,
        c.CustomerID_TABLE_SK
    ) AS CustomerID_TABLE_SK_FK,

    COALESCE(
        pc.CustomerID_DURABLE_SK,
        c.CustomerID_DURABLE_SK
    ) AS CustomerID_DURABLE_SK_FK,

    COALESCE(
        pp.ProductID_TABLE_SK,
        p.ProductID_TABLE_SK
    ) AS ProductID_TABLE_SK_FK,

    COALESCE(
        pp.ProductID_DURABLE_SK,
        p.ProductID_DURABLE_SK
    ) AS ProductID_DURABLE_SK_FK,

    e.EmployeeID_DURABLE_SK AS EmployeeID_DURABLE_SK_FK,
    sh.ShipperID_DURABLE_SK AS ShipperID_DURABLE_SK_FK,
    tr.TerritoryID_DURABLE_SK AS TerritoryID_DURABLE_SK_FK,

    s.OrderDate,
    s.RequiredDate,
    s.ShippedDate,
    s.Freight,
    s.ShipName,
    s.ShipAddress,
    s.ShipCity,
    s.ShipRegion,
    s.ShipPostalCode,
    s.ShipCountry,
    s.UnitPrice,
    s.Quantity,
    s.Discount,
    @SOR_SK AS SOR_SK,
    s.staging_raw_id_sk,
    @SnapshotDate AS SnapshotDate

INTO #FactCandidates

FROM #AcceptedOrderLines AS s

LEFT JOIN [{database_name}].[{schema_name}].[{table_name}] AS f
    ON f.OrderID_NK = s.OrderID_NK
   AND f.ProductID_NK = s.ProductID_NK

OUTER APPLY (
    SELECT TOP (1)
        a.CustomerID_TABLE_SK_FK,
        a.ProductID_TABLE_SK_FK
    FROM [{database_name}].[{schema_name}].[FactOrders_deleted] AS a
    WHERE a.OrderID_NK = s.OrderID_NK
      AND a.ProductID_NK = s.ProductID_NK
      AND f.FactOrders_SK IS NULL
    ORDER BY a.DeletedFact_SK DESC
) AS previous_fact

LEFT JOIN [{database_name}].[{schema_name}].[DimCustomers] AS pc
    ON pc.CustomerID_TABLE_SK = COALESCE(
        f.CustomerID_TABLE_SK_FK,
        previous_fact.CustomerID_TABLE_SK_FK
    )
   AND pc.CustomerID_NK = s.CustomerID_NK

LEFT JOIN [{database_name}].[{schema_name}].[DimProducts] AS pp
    ON pp.ProductID_TABLE_SK = COALESCE(
        f.ProductID_TABLE_SK_FK,
        previous_fact.ProductID_TABLE_SK_FK
    )
   AND pp.ProductID_NK = s.ProductID_NK

LEFT JOIN [{database_name}].[{schema_name}].[DimCustomers] AS c
    ON c.CustomerID_NK = s.CustomerID_NK
   AND c.IsCurrent = 1

LEFT JOIN [{database_name}].[{schema_name}].[DimProducts] AS p
    ON p.ProductID_NK = s.ProductID_NK
   AND p.IsCurrent = 1

LEFT JOIN [{database_name}].[{schema_name}].[DimEmployees] AS e
    ON e.EmployeeID_NK = s.EmployeeID_NK

LEFT JOIN [{database_name}].[{schema_name}].[DimShippers] AS sh
    ON sh.ShipperID_NK = s.ShipperID_NK

LEFT JOIN [{database_name}].[{schema_name}].[DimTerritories] AS tr
    ON tr.TerritoryID_NK = s.TerritoryID_NK

WHERE s.OrderDate >= @StartBoundary
  AND (
      @EndExclusive IS NULL
      OR s.OrderDate < @EndExclusive
  );

-- Count all evaluated candidates, including unresolved references.
SELECT @RowsRead = COUNT(*)
FROM #FactCandidates;

-- Only fully resolved candidates may enter FactOrders.
SELECT *
INTO #ValidFacts
FROM #FactCandidates
WHERE CustomerID_TABLE_SK_FK IS NOT NULL
  AND CustomerID_DURABLE_SK_FK IS NOT NULL
  AND ProductID_TABLE_SK_FK IS NOT NULL
  AND ProductID_DURABLE_SK_FK IS NOT NULL
  AND EmployeeID_DURABLE_SK_FK IS NOT NULL
  AND ShipperID_DURABLE_SK_FK IS NOT NULL
  AND TerritoryID_DURABLE_SK_FK IS NOT NULL;

DECLARE @MergeActions TABLE (
    ActionName NVARCHAR(10) NOT NULL
);

-- Insert new facts and update changed existing facts.
MERGE INTO [{database_name}].[{schema_name}].[{table_name}]
    WITH (HOLDLOCK) AS t
USING #ValidFacts AS s

ON t.OrderID_NK = s.OrderID_NK
AND t.ProductID_NK = s.ProductID_NK

WHEN MATCHED AND EXISTS (
    SELECT
        t.CustomerID_TABLE_SK_FK,
        t.CustomerID_DURABLE_SK_FK,
        t.ProductID_TABLE_SK_FK,
        t.ProductID_DURABLE_SK_FK,
        t.EmployeeID_DURABLE_SK_FK,
        t.ShipperID_DURABLE_SK_FK,
        t.TerritoryID_DURABLE_SK_FK,
        t.OrderDate,
        t.RequiredDate,
        t.ShippedDate,
        t.Freight,
        t.ShipName,
        t.ShipAddress,
        t.ShipCity,
        t.ShipRegion,
        t.ShipPostalCode,
        t.ShipCountry,
        t.UnitPrice,
        t.Quantity,
        t.Discount

    EXCEPT

    SELECT
        s.CustomerID_TABLE_SK_FK,
        s.CustomerID_DURABLE_SK_FK,
        s.ProductID_TABLE_SK_FK,
        s.ProductID_DURABLE_SK_FK,
        s.EmployeeID_DURABLE_SK_FK,
        s.ShipperID_DURABLE_SK_FK,
        s.TerritoryID_DURABLE_SK_FK,
        s.OrderDate,
        s.RequiredDate,
        s.ShippedDate,
        s.Freight,
        s.ShipName,
        s.ShipAddress,
        s.ShipCity,
        s.ShipRegion,
        s.ShipPostalCode,
        s.ShipCountry,
        s.UnitPrice,
        s.Quantity,
        s.Discount
)

THEN UPDATE SET
    t.CustomerID_TABLE_SK_FK = s.CustomerID_TABLE_SK_FK,
    t.CustomerID_DURABLE_SK_FK = s.CustomerID_DURABLE_SK_FK,
    t.ProductID_TABLE_SK_FK = s.ProductID_TABLE_SK_FK,
    t.ProductID_DURABLE_SK_FK = s.ProductID_DURABLE_SK_FK,
    t.EmployeeID_DURABLE_SK_FK = s.EmployeeID_DURABLE_SK_FK,
    t.ShipperID_DURABLE_SK_FK = s.ShipperID_DURABLE_SK_FK,
    t.TerritoryID_DURABLE_SK_FK = s.TerritoryID_DURABLE_SK_FK,
    t.OrderDate = s.OrderDate,
    t.RequiredDate = s.RequiredDate,
    t.ShippedDate = s.ShippedDate,
    t.Freight = s.Freight,
    t.ShipName = s.ShipName,
    t.ShipAddress = s.ShipAddress,
    t.ShipCity = s.ShipCity,
    t.ShipRegion = s.ShipRegion,
    t.ShipPostalCode = s.ShipPostalCode,
    t.ShipCountry = s.ShipCountry,
    t.UnitPrice = s.UnitPrice,
    t.Quantity = s.Quantity,
    t.Discount = s.Discount,
    t.SOR_SK = s.SOR_SK,
    t.staging_raw_id_sk = s.staging_raw_id_sk,
    t.SnapshotDate = s.SnapshotDate

WHEN NOT MATCHED BY TARGET

THEN INSERT (
    OrderID_NK,
    ProductID_NK,
    CustomerID_TABLE_SK_FK,
    CustomerID_DURABLE_SK_FK,
    ProductID_TABLE_SK_FK,
    ProductID_DURABLE_SK_FK,
    EmployeeID_DURABLE_SK_FK,
    ShipperID_DURABLE_SK_FK,
    TerritoryID_DURABLE_SK_FK,
    OrderDate,
    RequiredDate,
    ShippedDate,
    Freight,
    ShipName,
    ShipAddress,
    ShipCity,
    ShipRegion,
    ShipPostalCode,
    ShipCountry,
    UnitPrice,
    Quantity,
    Discount,
    SOR_SK,
    staging_raw_id_sk,
    SnapshotDate
)

VALUES (
    s.OrderID_NK,
    s.ProductID_NK,
    s.CustomerID_TABLE_SK_FK,
    s.CustomerID_DURABLE_SK_FK,
    s.ProductID_TABLE_SK_FK,
    s.ProductID_DURABLE_SK_FK,
    s.EmployeeID_DURABLE_SK_FK,
    s.ShipperID_DURABLE_SK_FK,
    s.TerritoryID_DURABLE_SK_FK,
    s.OrderDate,
    s.RequiredDate,
    s.ShippedDate,
    s.Freight,
    s.ShipName,
    s.ShipAddress,
    s.ShipCity,
    s.ShipRegion,
    s.ShipPostalCode,
    s.ShipCountry,
    s.UnitPrice,
    s.Quantity,
    s.Discount,
    s.SOR_SK,
    s.staging_raw_id_sk,
    s.SnapshotDate
)

OUTPUT $action INTO @MergeActions (ActionName);

-- Count actual MERGE operations.
SELECT @RowsInserted = COUNT(*)
FROM @MergeActions
WHERE ActionName = 'INSERT';

SELECT @RowsUpdated = COUNT(*)
FROM @MergeActions
WHERE ActionName = 'UPDATE';

-- Reconcile facts that are no longer valid.
-- Delete previously valid lines with unresolved references
-- in the evaluated window.
-- Also reconcile genuinely removed details and accepted
-- lines that moved outside the date window.
-- Preserve unrelated facts and quarantined raw records.
-- Deleted facts are archived by the existing AFTER DELETE trigger.

DELETE t
FROM [{database_name}].[{schema_name}].[{table_name}] AS t
WHERE EXISTS (
    SELECT 1
    FROM #FactCandidates AS s
    WHERE s.OrderID_NK = t.OrderID_NK
      AND s.ProductID_NK = t.ProductID_NK
      AND (
          s.CustomerID_TABLE_SK_FK IS NULL
          OR s.CustomerID_DURABLE_SK_FK IS NULL
          OR s.ProductID_TABLE_SK_FK IS NULL
          OR s.ProductID_DURABLE_SK_FK IS NULL
          OR s.EmployeeID_DURABLE_SK_FK IS NULL
          OR s.ShipperID_DURABLE_SK_FK IS NULL
          OR s.TerritoryID_DURABLE_SK_FK IS NULL
      )
)
OR (
    t.OrderDate >= @StartBoundary
    AND (
        @EndExclusive IS NULL
        OR t.OrderDate < @EndExclusive
    )
    AND (
        NOT EXISTS (
            SELECT 1
            FROM [{database_name}].[{schema_name}].[staging_raw_OrderDetails] AS d
            WHERE d.execution_id = @ExecutionID
              AND d.OrderID = t.OrderID_NK
              AND d.ProductID = t.ProductID_NK
        )
        OR EXISTS (
            SELECT 1
            FROM #AcceptedOrderLines AS s
            WHERE s.OrderID_NK = t.OrderID_NK
              AND s.ProductID_NK = t.ProductID_NK
              AND (
                  s.OrderDate < @StartBoundary
                  OR (
                      @EndExclusive IS NOT NULL
                      AND s.OrderDate >= @EndExclusive
                  )
              )
        )
    )
);

SET @RowsDeleted = @@ROWCOUNT;

-- Unresolved candidates are counted by update_fact_error.sql.
-- Validation quarantines are counted by the validation task.

DROP TABLE #ValidFacts;
DROP TABLE #FactCandidates;
DROP TABLE #AcceptedOrderLines;

-- Return the five required audit counters.
SELECT
    @RowsRead AS rows_read,
    @RowsInserted AS rows_inserted,
    @RowsUpdated AS rows_updated,
    @RowsDeleted AS rows_deleted,
    @RowsQuarantined AS rows_quarantined;
