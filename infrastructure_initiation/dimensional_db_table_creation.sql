/*
    dimensional_db_table_creation.sql
    ORDER_DDS dimensional schema (Group 1). Restart-safe: tables are created only if missing.
    Creates Dim_SOR, durable-key sequences, 8 dimensions, FactOrders (accumulating snapshot),
    fact_error, soft-delete archive tables with triggers, and the audit schema
    (pipeline_runs, task_logs, staging_issues).

    Keys: *_TABLE_SK = row/version key, *_DURABLE_SK = stable entity key, *_NK = source natural key.
    Facts store both TABLE_SK and DURABLE_SK for SCD2 dimensions (Customers, Products).

    Design decisions:
      - DimSuppliers (SCD4) = current table + history table, linked by SupplierID_DURABLE_SK.
      - Deleting an employee or territory cascades to FactOrders; AFTER DELETE triggers move every
        deleted employee, territory and fact row into *_deleted archive tables (soft delete).
*/
USE ORDER_DDS;
GO

-- Required session settings: filtered indexes fail with Msg 1934 if QUOTED_IDENTIFIER is OFF (sqlcmd default)
SET ANSI_NULLS ON;
SET ANSI_PADDING ON;
SET ANSI_WARNINGS ON;
SET ARITHABORT ON;
SET CONCAT_NULL_YIELDS_NULL ON;
SET NUMERIC_ROUNDABORT OFF;
SET QUOTED_IDENTIFIER ON;
GO

/* ============================ Dim_SOR ============================ */
IF OBJECT_ID('dbo.Dim_SOR', 'U') IS NULL
BEGIN
    CREATE TABLE dbo.Dim_SOR (
        SOR_SK                 INT IDENTITY(1,1) NOT NULL CONSTRAINT PK_Dim_SOR PRIMARY KEY,
        staging_raw_table_name NVARCHAR(100)     NOT NULL CONSTRAINT UQ_Dim_SOR_table UNIQUE
    );
END
GO

INSERT INTO dbo.Dim_SOR (staging_raw_table_name)
SELECT v.name
FROM (VALUES
    ('staging_raw_Categories'), ('staging_raw_Customers'), ('staging_raw_Employees'),
    ('staging_raw_OrderDetails'), ('staging_raw_Orders'), ('staging_raw_Products'),
    ('staging_raw_Region'), ('staging_raw_Shippers'), ('staging_raw_Suppliers'),
    ('staging_raw_Territories')
) AS v(name)
WHERE NOT EXISTS (SELECT 1 FROM dbo.Dim_SOR s WHERE s.staging_raw_table_name = v.name);
GO

/* ============================ Sequences for durable keys ============================ */
IF OBJECT_ID('dbo.CustomerID_DURABLE_SK_Seq', 'SO') IS NULL
    EXEC('CREATE SEQUENCE dbo.CustomerID_DURABLE_SK_Seq AS INT START WITH 1 INCREMENT BY 1');
IF OBJECT_ID('dbo.ProductID_DURABLE_SK_Seq', 'SO') IS NULL
    EXEC('CREATE SEQUENCE dbo.ProductID_DURABLE_SK_Seq AS INT START WITH 1 INCREMENT BY 1');
IF OBJECT_ID('dbo.SupplierID_DURABLE_SK_Seq', 'SO') IS NULL
    EXEC('CREATE SEQUENCE dbo.SupplierID_DURABLE_SK_Seq AS INT START WITH 1 INCREMENT BY 1');
GO

/* ============================ DimCategories — SCD1 with delete ============================ */
IF OBJECT_ID('dbo.DimCategories', 'U') IS NULL
BEGIN
    CREATE TABLE dbo.DimCategories (
        CategoryID_DURABLE_SK INT IDENTITY(1,1) NOT NULL CONSTRAINT PK_DimCategories PRIMARY KEY,
        CategoryID_NK         INT               NOT NULL CONSTRAINT UQ_DimCategories_NK UNIQUE,
        CategoryName          NVARCHAR(50)      NULL,
        Description           NVARCHAR(MAX)     NULL,
        SOR_SK                INT               NOT NULL CONSTRAINT FK_DimCategories_SOR REFERENCES dbo.Dim_SOR (SOR_SK),
        staging_raw_id_nk     INT               NOT NULL
    );
END
GO

/* ============================ DimCustomers — SCD2 ============================ */
IF OBJECT_ID('dbo.DimCustomers', 'U') IS NULL
BEGIN
    CREATE TABLE dbo.DimCustomers (
        CustomerID_TABLE_SK   INT IDENTITY(1,1) NOT NULL CONSTRAINT PK_DimCustomers PRIMARY KEY,
        CustomerID_DURABLE_SK INT               NOT NULL,   -- from dbo.CustomerID_DURABLE_SK_Seq
        CustomerID_NK         NVARCHAR(10)      NOT NULL,
        CompanyName           NVARCHAR(100)     NULL,
        ContactName           NVARCHAR(100)     NULL,
        ContactTitle          NVARCHAR(100)     NULL,
        Address               NVARCHAR(200)     NULL,
        City                  NVARCHAR(50)      NULL,
        Region                NVARCHAR(50)      NULL,
        PostalCode            NVARCHAR(20)      NULL,
        Country               NVARCHAR(50)      NULL,
        Phone                 NVARCHAR(30)      NULL,
        Fax                   NVARCHAR(30)      NULL,
        SOR_SK                INT               NOT NULL CONSTRAINT FK_DimCustomers_SOR REFERENCES dbo.Dim_SOR (SOR_SK),
        staging_raw_id_nk     INT               NOT NULL,
        ValidFrom             DATETIME2         NOT NULL,
        ValidTo               DATETIME2         NULL,
        IsCurrent             BIT               NOT NULL
    );
    CREATE UNIQUE INDEX UX_DimCustomers_NK_Current ON dbo.DimCustomers (CustomerID_NK) WHERE IsCurrent = 1;
    CREATE INDEX IX_DimCustomers_Durable ON dbo.DimCustomers (CustomerID_DURABLE_SK);
END
GO

/* ============================ DimEmployees — SCD1 with delete ============================ */
IF OBJECT_ID('dbo.DimEmployees', 'U') IS NULL
BEGIN
    CREATE TABLE dbo.DimEmployees (
        EmployeeID_DURABLE_SK INT IDENTITY(1,1) NOT NULL CONSTRAINT PK_DimEmployees PRIMARY KEY,
        EmployeeID_NK         INT               NOT NULL CONSTRAINT UQ_DimEmployees_NK UNIQUE,
        LastName              NVARCHAR(50)      NULL,
        FirstName             NVARCHAR(50)      NULL,
        Title                 NVARCHAR(100)     NULL,
        TitleOfCourtesy       NVARCHAR(25)      NULL,
        BirthDate             DATETIME          NULL,
        HireDate              DATETIME          NULL,
        Address               NVARCHAR(200)     NULL,
        City                  NVARCHAR(50)      NULL,
        Region                NVARCHAR(50)      NULL,
        PostalCode            NVARCHAR(20)      NULL,
        Country               NVARCHAR(50)      NULL,
        HomePhone             NVARCHAR(30)      NULL,
        Extension             NVARCHAR(10)      NULL,
        Notes                 NVARCHAR(MAX)     NULL,
        ReportsTo_NK          INT               NULL,   -- manager natural key (one valid blank)
        ReportsTo_DURABLE_SK  INT               NULL,   -- manager durable key (self-reference; SQL Server cannot cascade it, so no FK)
        PhotoPath             NVARCHAR(255)     NULL,
        SOR_SK                INT               NOT NULL CONSTRAINT FK_DimEmployees_SOR REFERENCES dbo.Dim_SOR (SOR_SK),
        staging_raw_id_nk     INT               NOT NULL
    );
END
GO

/* ============================ DimProducts — SCD2 ============================ */
IF OBJECT_ID('dbo.DimProducts', 'U') IS NULL
BEGIN
    CREATE TABLE dbo.DimProducts (
        ProductID_TABLE_SK    INT IDENTITY(1,1) NOT NULL CONSTRAINT PK_DimProducts PRIMARY KEY,
        ProductID_DURABLE_SK  INT               NOT NULL,   -- from dbo.ProductID_DURABLE_SK_Seq
        ProductID_NK          INT               NOT NULL,
        ProductName           NVARCHAR(100)     NULL,
        SupplierID_NK         INT               NULL,
        SupplierID_DURABLE_SK INT               NULL,
        CategoryID_NK         INT               NULL,
        CategoryID_DURABLE_SK INT               NULL,       -- no FK: a deleted category must not wipe product history
        QuantityPerUnit       NVARCHAR(50)      NULL,
        UnitPrice             DECIMAL(10,4)     NULL,
        UnitsInStock          INT               NULL,
        UnitsOnOrder          INT               NULL,
        ReorderLevel          INT               NULL,
        Discontinued          BIT               NULL,
        SOR_SK                INT               NOT NULL CONSTRAINT FK_DimProducts_SOR REFERENCES dbo.Dim_SOR (SOR_SK),
        staging_raw_id_nk     INT               NOT NULL,
        ValidFrom             DATETIME2         NOT NULL,
        ValidTo               DATETIME2         NULL,
        IsCurrent             BIT               NOT NULL
    );
    CREATE UNIQUE INDEX UX_DimProducts_NK_Current ON dbo.DimProducts (ProductID_NK) WHERE IsCurrent = 1;
    CREATE INDEX IX_DimProducts_Durable ON dbo.DimProducts (ProductID_DURABLE_SK);
END
GO

/* ============================ DimRegion — SCD1 ============================ */
IF OBJECT_ID('dbo.DimRegion', 'U') IS NULL
BEGIN
    CREATE TABLE dbo.DimRegion (
        RegionID_DURABLE_SK   INT IDENTITY(1,1) NOT NULL CONSTRAINT PK_DimRegion PRIMARY KEY,
        RegionID_NK           INT               NOT NULL CONSTRAINT UQ_DimRegion_NK UNIQUE,
        RegionDescription     NVARCHAR(50)      NULL,
        RegionCategory        NVARCHAR(50)      NULL,
        RegionImportance      NVARCHAR(50)      NULL,
        SOR_SK                INT               NOT NULL CONSTRAINT FK_DimRegion_SOR REFERENCES dbo.Dim_SOR (SOR_SK),
        staging_raw_id_nk     INT               NOT NULL
    );
END
GO

/* ============================ DimShippers — SCD1 ============================ */
IF OBJECT_ID('dbo.DimShippers', 'U') IS NULL
BEGIN
    CREATE TABLE dbo.DimShippers (
        ShipperID_DURABLE_SK  INT IDENTITY(1,1) NOT NULL CONSTRAINT PK_DimShippers PRIMARY KEY,
        ShipperID_NK          INT               NOT NULL CONSTRAINT UQ_DimShippers_NK UNIQUE,
        CompanyName           NVARCHAR(100)     NULL,
        Phone                 NVARCHAR(30)      NULL,
        SOR_SK                INT               NOT NULL CONSTRAINT FK_DimShippers_SOR REFERENCES dbo.Dim_SOR (SOR_SK),
        staging_raw_id_nk     INT               NOT NULL
    );
END
GO

/* ============================ DimSuppliers — SCD4: current + history ============================ */
IF OBJECT_ID('dbo.DimSuppliers_Current', 'U') IS NULL
BEGIN
    CREATE TABLE dbo.DimSuppliers_Current (
        SupplierID_DURABLE_SK INT               NOT NULL CONSTRAINT PK_DimSuppliers_Current PRIMARY KEY,  -- from dbo.SupplierID_DURABLE_SK_Seq
        SupplierID_NK         INT               NOT NULL CONSTRAINT UQ_DimSuppliers_Current_NK UNIQUE,
        CompanyName           NVARCHAR(100)     NULL,
        ContactName           NVARCHAR(100)     NULL,
        ContactTitle          NVARCHAR(100)     NULL,
        Address               NVARCHAR(200)     NULL,
        City                  NVARCHAR(50)      NULL,
        Region                NVARCHAR(50)      NULL,
        PostalCode            NVARCHAR(20)      NULL,
        Country               NVARCHAR(50)      NULL,
        Phone                 NVARCHAR(30)      NULL,
        Fax                   NVARCHAR(30)      NULL,
        HomePage              NVARCHAR(MAX)     NULL,
        SOR_SK                INT               NOT NULL CONSTRAINT FK_DimSuppliers_Current_SOR REFERENCES dbo.Dim_SOR (SOR_SK),
        staging_raw_id_nk     INT               NOT NULL
    );
END
GO

IF OBJECT_ID('dbo.DimSuppliers_History', 'U') IS NULL
BEGIN
    CREATE TABLE dbo.DimSuppliers_History (
        SupplierID_TABLE_SK   INT IDENTITY(1,1) NOT NULL CONSTRAINT PK_DimSuppliers_History PRIMARY KEY,
        SupplierID_DURABLE_SK INT               NOT NULL,   -- shared with DimSuppliers_Current; no FK so removed suppliers keep history
        SupplierID_NK         INT               NOT NULL,
        CompanyName           NVARCHAR(100)     NULL,
        ContactName           NVARCHAR(100)     NULL,
        ContactTitle          NVARCHAR(100)     NULL,
        Address               NVARCHAR(200)     NULL,
        City                  NVARCHAR(50)      NULL,
        Region                NVARCHAR(50)      NULL,
        PostalCode            NVARCHAR(20)      NULL,
        Country               NVARCHAR(50)      NULL,
        Phone                 NVARCHAR(30)      NULL,
        Fax                   NVARCHAR(30)      NULL,
        HomePage              NVARCHAR(MAX)     NULL,
        SOR_SK                INT               NOT NULL CONSTRAINT FK_DimSuppliers_History_SOR REFERENCES dbo.Dim_SOR (SOR_SK),
        staging_raw_id_nk     INT               NOT NULL,
        ValidFrom             DATETIME2         NOT NULL,
        ValidTo               DATETIME2         NULL,
        IsCurrent             BIT               NOT NULL
    );
    CREATE UNIQUE INDEX UX_DimSuppliers_History_NK_Current ON dbo.DimSuppliers_History (SupplierID_NK) WHERE IsCurrent = 1;
    CREATE INDEX IX_DimSuppliers_History_Durable ON dbo.DimSuppliers_History (SupplierID_DURABLE_SK);
END
GO

/* ============================ DimTerritories — SCD3 with delete ============================ */
IF OBJECT_ID('dbo.DimTerritories', 'U') IS NULL
BEGIN
    CREATE TABLE dbo.DimTerritories (
        TerritoryID_DURABLE_SK             INT IDENTITY(1,1) NOT NULL CONSTRAINT PK_DimTerritories PRIMARY KEY,
        TerritoryID_NK                     NVARCHAR(5)       NOT NULL CONSTRAINT UQ_DimTerritories_NK UNIQUE,  -- text, e.g. '01581'
        TerritoryDescription               NVARCHAR(100)     NULL,   -- current value
        TerritoryDescription_Prev1         NVARCHAR(100)     NULL,   -- one prior value
        TerritoryDescription_Prev1_ValidTo DATETIME2         NULL,
        TerritoryCode                      NVARCHAR(10)      NULL,
        RegionID_NK                        INT               NULL,
        RegionID_DURABLE_SK                INT               NULL,
        SOR_SK                             INT               NOT NULL CONSTRAINT FK_DimTerritories_SOR REFERENCES dbo.Dim_SOR (SOR_SK),
        staging_raw_id_nk                  INT               NOT NULL
    );
END
GO

/* ============================ FactOrders — accumulating snapshot, grain = OrderID + ProductID ============================ */
IF OBJECT_ID('dbo.FactOrders', 'U') IS NULL
BEGIN
    CREATE TABLE dbo.FactOrders (
        FactOrders_SK             INT IDENTITY(1,1) NOT NULL CONSTRAINT PK_FactOrders PRIMARY KEY,
        OrderID_NK                INT               NOT NULL,
        ProductID_NK              INT               NOT NULL,
        CustomerID_TABLE_SK_FK    INT               NOT NULL CONSTRAINT FK_FactOrders_Customer REFERENCES dbo.DimCustomers (CustomerID_TABLE_SK),
        CustomerID_DURABLE_SK_FK  INT               NOT NULL,   -- durable customer key (stable across SCD2 versions)
        ProductID_TABLE_SK_FK     INT               NOT NULL CONSTRAINT FK_FactOrders_Product  REFERENCES dbo.DimProducts (ProductID_TABLE_SK),
        ProductID_DURABLE_SK_FK   INT               NOT NULL,   -- durable product key (stable across SCD2 versions)
        EmployeeID_DURABLE_SK_FK  INT               NOT NULL CONSTRAINT FK_FactOrders_Employee  REFERENCES dbo.DimEmployees (EmployeeID_DURABLE_SK) ON DELETE CASCADE,
        ShipperID_DURABLE_SK_FK   INT               NOT NULL CONSTRAINT FK_FactOrders_Shipper   REFERENCES dbo.DimShippers (ShipperID_DURABLE_SK),
        TerritoryID_DURABLE_SK_FK INT               NOT NULL CONSTRAINT FK_FactOrders_Territory REFERENCES dbo.DimTerritories (TerritoryID_DURABLE_SK) ON DELETE CASCADE,
        OrderDate                 DATETIME          NOT NULL,
        RequiredDate              DATETIME          NULL,
        ShippedDate               DATETIME          NULL,
        Freight                   DECIMAL(10,2)     NULL,       -- order-header value repeated per line; report at order grain
        ShipName                  NVARCHAR(100)     NULL,
        ShipAddress               NVARCHAR(200)     NULL,
        ShipCity                  NVARCHAR(50)      NULL,
        ShipRegion                NVARCHAR(50)      NULL,
        ShipPostalCode            NVARCHAR(20)      NULL,
        ShipCountry               NVARCHAR(50)      NULL,
        UnitPrice                 DECIMAL(10,4)     NULL,       -- source order-detail sale price
        Quantity                  INT               NULL,
        Discount                  DECIMAL(5,4)      NULL,
        SOR_SK                    INT               NOT NULL CONSTRAINT FK_FactOrders_SOR REFERENCES dbo.Dim_SOR (SOR_SK),
        staging_raw_id_sk         INT               NOT NULL,   -- OrderDetails raw row
        SnapshotDate              DATETIME2         NOT NULL CONSTRAINT DF_FactOrders_SnapshotDate DEFAULT SYSDATETIME(),
        CONSTRAINT UQ_FactOrders_Line UNIQUE (OrderID_NK, ProductID_NK)
    );
    CREATE INDEX IX_FactOrders_CustomerDurable ON dbo.FactOrders (CustomerID_DURABLE_SK_FK);
    CREATE INDEX IX_FactOrders_ProductDurable  ON dbo.FactOrders (ProductID_DURABLE_SK_FK);
END
GO

/* ============================ fact_error — order lines with missing/invalid natural references ============================ */
IF OBJECT_ID('dbo.fact_error', 'U') IS NULL
BEGIN
    CREATE TABLE dbo.fact_error (
        FactError_SK              INT IDENTITY(1,1) NOT NULL CONSTRAINT PK_fact_error PRIMARY KEY,
        OrderID_NK                INT               NOT NULL,
        ProductID_NK              INT               NOT NULL,
        CustomerID_NK             NVARCHAR(10)      NULL,
        EmployeeID_NK             INT               NULL,
        ShipperID_NK              INT               NULL,
        TerritoryID_NK            NVARCHAR(5)       NULL,       -- text
        CustomerID_TABLE_SK_FK    INT               NULL,       -- resolved keys where available (no FKs)
        CustomerID_DURABLE_SK_FK  INT               NULL,
        ProductID_TABLE_SK_FK     INT               NULL,
        ProductID_DURABLE_SK_FK   INT               NULL,
        EmployeeID_DURABLE_SK_FK  INT               NULL,
        ShipperID_DURABLE_SK_FK   INT               NULL,
        TerritoryID_DURABLE_SK_FK INT               NULL,
        OrderDate                 DATETIME          NULL,
        RequiredDate              DATETIME          NULL,
        ShippedDate               DATETIME          NULL,
        Freight                   DECIMAL(10,2)     NULL,
        ShipName                  NVARCHAR(100)     NULL,
        ShipAddress               NVARCHAR(200)     NULL,
        ShipCity                  NVARCHAR(50)      NULL,
        ShipRegion                NVARCHAR(50)      NULL,
        ShipPostalCode            NVARCHAR(20)      NULL,
        ShipCountry               NVARCHAR(50)      NULL,
        UnitPrice                 DECIMAL(10,4)     NULL,
        Quantity                  INT               NULL,
        Discount                  DECIMAL(5,4)      NULL,
        ErrorReason               NVARCHAR(400)     NOT NULL,   -- one reason per missing dimension
        SOR_SK                    INT               NOT NULL CONSTRAINT FK_fact_error_SOR REFERENCES dbo.Dim_SOR (SOR_SK),
        staging_raw_id            INT               NOT NULL,   -- OrderDetails raw row
        SnapshotDate              DATETIME2         NOT NULL CONSTRAINT DF_fact_error_SnapshotDate DEFAULT SYSDATETIME(),
        CONSTRAINT UQ_fact_error_Line UNIQUE (OrderID_NK, ProductID_NK)   -- one active error per grain
    );
END
GO

/* ============================ Soft-delete archive tables ============================ */
IF OBJECT_ID('dbo.DimEmployees_deleted', 'U') IS NULL
BEGIN
    CREATE TABLE dbo.DimEmployees_deleted (
        DeletedEmployee_SK    INT IDENTITY(1,1) NOT NULL CONSTRAINT PK_DimEmployees_deleted PRIMARY KEY,
        EmployeeID_DURABLE_SK INT               NOT NULL,
        EmployeeID_NK         INT               NOT NULL,
        LastName              NVARCHAR(50)      NULL,
        FirstName             NVARCHAR(50)      NULL,
        Title                 NVARCHAR(100)     NULL,
        TitleOfCourtesy       NVARCHAR(25)      NULL,
        BirthDate             DATETIME          NULL,
        HireDate              DATETIME          NULL,
        Address               NVARCHAR(200)     NULL,
        City                  NVARCHAR(50)      NULL,
        Region                NVARCHAR(50)      NULL,
        PostalCode            NVARCHAR(20)      NULL,
        Country               NVARCHAR(50)      NULL,
        HomePhone             NVARCHAR(30)      NULL,
        Extension             NVARCHAR(10)      NULL,
        Notes                 NVARCHAR(MAX)     NULL,
        ReportsTo_NK          INT               NULL,
        ReportsTo_DURABLE_SK  INT               NULL,
        PhotoPath             NVARCHAR(255)     NULL,
        SOR_SK                INT               NOT NULL,
        staging_raw_id_nk     INT               NOT NULL,
        DeletedAt             DATETIME2         NOT NULL CONSTRAINT DF_DimEmployees_deleted_at DEFAULT SYSDATETIME()
    );
END
GO

IF OBJECT_ID('dbo.DimTerritories_deleted', 'U') IS NULL
BEGIN
    CREATE TABLE dbo.DimTerritories_deleted (
        DeletedTerritory_SK                INT IDENTITY(1,1) NOT NULL CONSTRAINT PK_DimTerritories_deleted PRIMARY KEY,
        TerritoryID_DURABLE_SK             INT               NOT NULL,
        TerritoryID_NK                     NVARCHAR(5)       NOT NULL,
        TerritoryDescription               NVARCHAR(100)     NULL,
        TerritoryDescription_Prev1         NVARCHAR(100)     NULL,
        TerritoryDescription_Prev1_ValidTo DATETIME2         NULL,
        TerritoryCode                      NVARCHAR(10)      NULL,
        RegionID_NK                        INT               NULL,
        RegionID_DURABLE_SK                INT               NULL,
        SOR_SK                             INT               NOT NULL,
        staging_raw_id_nk                  INT               NOT NULL,
        DeletedAt                          DATETIME2         NOT NULL CONSTRAINT DF_DimTerritories_deleted_at DEFAULT SYSDATETIME()
    );
END
GO

IF OBJECT_ID('dbo.FactOrders_deleted', 'U') IS NULL
BEGIN
    CREATE TABLE dbo.FactOrders_deleted (
        DeletedFact_SK            INT IDENTITY(1,1) NOT NULL CONSTRAINT PK_FactOrders_deleted PRIMARY KEY,
        FactOrders_SK             INT               NOT NULL,
        OrderID_NK                INT               NOT NULL,
        ProductID_NK              INT               NOT NULL,
        CustomerID_TABLE_SK_FK    INT               NOT NULL,
        CustomerID_DURABLE_SK_FK  INT               NOT NULL,
        ProductID_TABLE_SK_FK     INT               NOT NULL,
        ProductID_DURABLE_SK_FK   INT               NOT NULL,
        EmployeeID_DURABLE_SK_FK  INT               NOT NULL,
        ShipperID_DURABLE_SK_FK   INT               NOT NULL,
        TerritoryID_DURABLE_SK_FK INT               NOT NULL,
        OrderDate                 DATETIME          NOT NULL,
        RequiredDate              DATETIME          NULL,
        ShippedDate               DATETIME          NULL,
        Freight                   DECIMAL(10,2)     NULL,
        ShipName                  NVARCHAR(100)     NULL,
        ShipAddress               NVARCHAR(200)     NULL,
        ShipCity                  NVARCHAR(50)      NULL,
        ShipRegion                NVARCHAR(50)      NULL,
        ShipPostalCode            NVARCHAR(20)      NULL,
        ShipCountry               NVARCHAR(50)      NULL,
        UnitPrice                 DECIMAL(10,4)     NULL,
        Quantity                  INT               NULL,
        Discount                  DECIMAL(5,4)      NULL,
        SOR_SK                    INT               NOT NULL,
        staging_raw_id_sk         INT               NOT NULL,
        SnapshotDate              DATETIME2         NOT NULL,
        DeletedAt                 DATETIME2         NOT NULL CONSTRAINT DF_FactOrders_deleted_at DEFAULT SYSDATETIME()
    );
END
GO

/* ============================ Soft-delete triggers (also fire for cascaded fact deletes) ============================ */
CREATE OR ALTER TRIGGER dbo.trg_DimEmployees_AfterDelete
ON dbo.DimEmployees
AFTER DELETE
AS
BEGIN
    SET NOCOUNT ON;
    INSERT INTO dbo.DimEmployees_deleted
        (EmployeeID_DURABLE_SK, EmployeeID_NK, LastName, FirstName, Title, TitleOfCourtesy, BirthDate, HireDate,
         Address, City, Region, PostalCode, Country, HomePhone, Extension, Notes, ReportsTo_NK, ReportsTo_DURABLE_SK,
         PhotoPath, SOR_SK, staging_raw_id_nk)
    SELECT EmployeeID_DURABLE_SK, EmployeeID_NK, LastName, FirstName, Title, TitleOfCourtesy, BirthDate, HireDate,
           Address, City, Region, PostalCode, Country, HomePhone, Extension, Notes, ReportsTo_NK, ReportsTo_DURABLE_SK,
           PhotoPath, SOR_SK, staging_raw_id_nk
    FROM deleted;
END;
GO

CREATE OR ALTER TRIGGER dbo.trg_DimTerritories_AfterDelete
ON dbo.DimTerritories
AFTER DELETE
AS
BEGIN
    SET NOCOUNT ON;
    INSERT INTO dbo.DimTerritories_deleted
        (TerritoryID_DURABLE_SK, TerritoryID_NK, TerritoryDescription, TerritoryDescription_Prev1,
         TerritoryDescription_Prev1_ValidTo, TerritoryCode, RegionID_NK, RegionID_DURABLE_SK, SOR_SK, staging_raw_id_nk)
    SELECT TerritoryID_DURABLE_SK, TerritoryID_NK, TerritoryDescription, TerritoryDescription_Prev1,
           TerritoryDescription_Prev1_ValidTo, TerritoryCode, RegionID_NK, RegionID_DURABLE_SK, SOR_SK, staging_raw_id_nk
    FROM deleted;
END;
GO

CREATE OR ALTER TRIGGER dbo.trg_FactOrders_AfterDelete
ON dbo.FactOrders
AFTER DELETE
AS
BEGIN
    SET NOCOUNT ON;
    INSERT INTO dbo.FactOrders_deleted
        (FactOrders_SK, OrderID_NK, ProductID_NK, CustomerID_TABLE_SK_FK, CustomerID_DURABLE_SK_FK,
         ProductID_TABLE_SK_FK, ProductID_DURABLE_SK_FK, EmployeeID_DURABLE_SK_FK, ShipperID_DURABLE_SK_FK,
         TerritoryID_DURABLE_SK_FK, OrderDate, RequiredDate, ShippedDate, Freight, ShipName, ShipAddress, ShipCity,
         ShipRegion, ShipPostalCode, ShipCountry, UnitPrice, Quantity, Discount, SOR_SK, staging_raw_id_sk, SnapshotDate)
    SELECT FactOrders_SK, OrderID_NK, ProductID_NK, CustomerID_TABLE_SK_FK, CustomerID_DURABLE_SK_FK,
           ProductID_TABLE_SK_FK, ProductID_DURABLE_SK_FK, EmployeeID_DURABLE_SK_FK, ShipperID_DURABLE_SK_FK,
           TerritoryID_DURABLE_SK_FK, OrderDate, RequiredDate, ShippedDate, Freight, ShipName, ShipAddress, ShipCity,
           ShipRegion, ShipPostalCode, ShipCountry, UnitPrice, Quantity, Discount, SOR_SK, staging_raw_id_sk, SnapshotDate
    FROM deleted;
END;
GO

/* ============================ Audit schema ============================ */
IF SCHEMA_ID('audit') IS NULL
    EXEC('CREATE SCHEMA audit');
GO

IF OBJECT_ID('audit.pipeline_runs', 'U') IS NULL
BEGIN
    CREATE TABLE audit.pipeline_runs (
        execution_id      UNIQUEIDENTIFIER NOT NULL CONSTRAINT PK_pipeline_runs PRIMARY KEY,
        start_date_param  DATE             NULL,
        end_date_param    DATE             NULL,
        started_at        DATETIME2        NOT NULL,
        ended_at          DATETIME2        NULL,
        status            NVARCHAR(10)     NOT NULL CONSTRAINT CK_pipeline_runs_status CHECK (status IN ('RUNNING', 'SUCCESS', 'FAILED')),
        error_message     NVARCHAR(MAX)    NULL
    );
END
GO

IF OBJECT_ID('audit.task_logs', 'U') IS NULL
BEGIN
    CREATE TABLE audit.task_logs (
        task_log_id       INT IDENTITY(1,1) NOT NULL CONSTRAINT PK_task_logs PRIMARY KEY,
        execution_id      UNIQUEIDENTIFIER  NOT NULL CONSTRAINT FK_task_logs_run REFERENCES audit.pipeline_runs (execution_id),
        task_name         NVARCHAR(100)     NOT NULL,
        source_table      NVARCHAR(128)     NULL,
        target_table      NVARCHAR(128)     NULL,
        started_at        DATETIME2         NOT NULL,
        ended_at          DATETIME2         NULL,
        rows_read         INT               NOT NULL CONSTRAINT DF_task_logs_read DEFAULT 0,
        rows_inserted     INT               NOT NULL CONSTRAINT DF_task_logs_ins  DEFAULT 0,
        rows_updated      INT               NOT NULL CONSTRAINT DF_task_logs_upd  DEFAULT 0,
        rows_deleted      INT               NOT NULL CONSTRAINT DF_task_logs_del  DEFAULT 0,
        rows_quarantined  INT               NOT NULL CONSTRAINT DF_task_logs_quar DEFAULT 0,
        status            NVARCHAR(10)      NOT NULL CONSTRAINT CK_task_logs_status CHECK (status IN ('SUCCESS', 'FAILED'))
    );
END
GO

IF OBJECT_ID('audit.staging_issues', 'U') IS NULL
BEGIN
    CREATE TABLE audit.staging_issues (
        staging_issue_id  INT IDENTITY(1,1) NOT NULL CONSTRAINT PK_staging_issues PRIMARY KEY,
        execution_id      UNIQUEIDENTIFIER  NOT NULL CONSTRAINT FK_staging_issues_run REFERENCES audit.pipeline_runs (execution_id),
        source_table      NVARCHAR(128)     NOT NULL,
        staging_raw_id_sk INT               NOT NULL,
        field_name        NVARCHAR(128)     NULL,
        reason            NVARCHAR(1000)    NOT NULL,
        severity          NVARCHAR(10)      NOT NULL CONSTRAINT CK_staging_issues_severity CHECK (severity IN ('CRITICAL', 'QUARANTINE')),
        original_value    NVARCHAR(MAX)     NULL,
        created_at        DATETIME2         NOT NULL CONSTRAINT DF_staging_issues_created DEFAULT SYSDATETIME()
    );
    CREATE INDEX IX_staging_issues_run_table ON audit.staging_issues (execution_id, source_table, staging_raw_id_sk);
END
GO