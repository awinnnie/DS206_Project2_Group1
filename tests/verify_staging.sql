-- Run manually in SSMS after both creation scripts.
SELECT DB_ID(N'ORDER_DDS') AS OrderDDS_DatabaseID;
GO

USE ORDER_DDS;
GO

-- Expect 10 tables with the staging identity column and a primary key.
SELECT
    t.name AS StagingTable,
    c.name AS IdentityColumn,
    i.name AS PrimaryKeyName
FROM sys.tables AS t
LEFT JOIN sys.columns AS c
    ON c.object_id = t.object_id
    AND c.name = N'staging_raw_id_sk'
    AND c.is_identity = 1
LEFT JOIN sys.indexes AS i
    ON i.object_id = t.object_id
    AND i.is_primary_key = 1
WHERE t.object_id IN (
    OBJECT_ID(N'dbo.staging_raw_Categories'),
    OBJECT_ID(N'dbo.staging_raw_Customers'),
    OBJECT_ID(N'dbo.staging_raw_Employees'),
    OBJECT_ID(N'dbo.staging_raw_OrderDetails'),
    OBJECT_ID(N'dbo.staging_raw_Orders'),
    OBJECT_ID(N'dbo.staging_raw_Products'),
    OBJECT_ID(N'dbo.staging_raw_Region'),
    OBJECT_ID(N'dbo.staging_raw_Shippers'),
    OBJECT_ID(N'dbo.staging_raw_Suppliers'),
    OBJECT_ID(N'dbo.staging_raw_Territories')
)
ORDER BY t.name;
GO

-- Expect zero in each table before the workbook is loaded.
SELECT N'staging_raw_Categories' AS StagingTable, COUNT(*) AS StagedRows
FROM dbo.staging_raw_Categories
UNION ALL
SELECT N'staging_raw_Customers', COUNT(*)
FROM dbo.staging_raw_Customers
UNION ALL
SELECT N'staging_raw_Employees', COUNT(*)
FROM dbo.staging_raw_Employees
UNION ALL
SELECT N'staging_raw_OrderDetails', COUNT(*)
FROM dbo.staging_raw_OrderDetails
UNION ALL
SELECT N'staging_raw_Orders', COUNT(*)
FROM dbo.staging_raw_Orders
UNION ALL
SELECT N'staging_raw_Products', COUNT(*)
FROM dbo.staging_raw_Products
UNION ALL
SELECT N'staging_raw_Region', COUNT(*)
FROM dbo.staging_raw_Region
UNION ALL
SELECT N'staging_raw_Shippers', COUNT(*)
FROM dbo.staging_raw_Shippers
UNION ALL
SELECT N'staging_raw_Suppliers', COUNT(*)
FROM dbo.staging_raw_Suppliers
UNION ALL
SELECT N'staging_raw_Territories', COUNT(*)
FROM dbo.staging_raw_Territories
ORDER BY StagingTable;
GO
