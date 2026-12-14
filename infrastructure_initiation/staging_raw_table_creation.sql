USE ORDER_DDS;
GO

-- Workbook sheet: Categories.
IF OBJECT_ID(N'dbo.staging_raw_Categories') IS NULL
BEGIN
    CREATE TABLE [dbo].[staging_raw_Categories] (
        [staging_raw_id_sk] INT IDENTITY(1,1) NOT NULL,
        [execution_id] UNIQUEIDENTIFIER NOT NULL,
        [source_row_number] INT NOT NULL,
        [CategoryID] INT NULL,
        [CategoryName] NVARCHAR(50) NULL,
        [Description] NVARCHAR(MAX) NULL,
        CONSTRAINT [PK_staging_raw_Categories] PRIMARY KEY ([staging_raw_id_sk])
    );
END;
GO

-- Workbook sheet: Customers.
IF OBJECT_ID(N'dbo.staging_raw_Customers') IS NULL
BEGIN
    CREATE TABLE [dbo].[staging_raw_Customers] (
        [staging_raw_id_sk] INT IDENTITY(1,1) NOT NULL,
        [execution_id] UNIQUEIDENTIFIER NOT NULL,
        [source_row_number] INT NOT NULL,
        [CustomerID] NVARCHAR(10) NULL,
        [CompanyName] NVARCHAR(100) NULL,
        [ContactName] NVARCHAR(100) NULL,
        [ContactTitle] NVARCHAR(100) NULL,
        [Address] NVARCHAR(200) NULL,
        [City] NVARCHAR(50) NULL,
        [Region] NVARCHAR(50) NULL,
        [PostalCode] NVARCHAR(20) NULL,
        [Country] NVARCHAR(50) NULL,
        [Phone] NVARCHAR(30) NULL,
        [Fax] NVARCHAR(30) NULL,
        CONSTRAINT [PK_staging_raw_Customers] PRIMARY KEY ([staging_raw_id_sk])
    );
END;
GO

-- Workbook sheet: Employees.
IF OBJECT_ID(N'dbo.staging_raw_Employees') IS NULL
BEGIN
    CREATE TABLE [dbo].[staging_raw_Employees] (
        [staging_raw_id_sk] INT IDENTITY(1,1) NOT NULL,
        [execution_id] UNIQUEIDENTIFIER NOT NULL,
        [source_row_number] INT NOT NULL,
        [EmployeeID] INT NULL,
        [LastName] NVARCHAR(50) NULL,
        [FirstName] NVARCHAR(50) NULL,
        [Title] NVARCHAR(100) NULL,
        [TitleOfCourtesy] NVARCHAR(25) NULL,
        [BirthDate] DATETIME NULL,
        [HireDate] DATETIME NULL,
        [Address] NVARCHAR(200) NULL,
        [City] NVARCHAR(50) NULL,
        [Region] NVARCHAR(50) NULL,
        [PostalCode] NVARCHAR(20) NULL,
        [Country] NVARCHAR(50) NULL,
        [HomePhone] NVARCHAR(30) NULL,
        [Extension] NVARCHAR(10) NULL,
        [Notes] NVARCHAR(MAX) NULL,
        [ReportsTo] INT NULL,
        [PhotoPath] NVARCHAR(255) NULL,
        CONSTRAINT [PK_staging_raw_Employees] PRIMARY KEY ([staging_raw_id_sk])
    );
END;
GO

-- Workbook sheet: OrderDetails.
IF OBJECT_ID(N'dbo.staging_raw_OrderDetails') IS NULL
BEGIN
    CREATE TABLE [dbo].[staging_raw_OrderDetails] (
        [staging_raw_id_sk] INT IDENTITY(1,1) NOT NULL,
        [execution_id] UNIQUEIDENTIFIER NOT NULL,
        [source_row_number] INT NOT NULL,
        [OrderID] INT NULL,
        [ProductID] INT NULL,
        [UnitPrice] DECIMAL(10,4) NULL,
        [Quantity] INT NULL,
        [Discount] DECIMAL(5,4) NULL,
        CONSTRAINT [PK_staging_raw_OrderDetails] PRIMARY KEY ([staging_raw_id_sk])
    );
END;
GO

-- Workbook sheet: Orders.
IF OBJECT_ID(N'dbo.staging_raw_Orders') IS NULL
BEGIN
    CREATE TABLE [dbo].[staging_raw_Orders] (
        [staging_raw_id_sk] INT IDENTITY(1,1) NOT NULL,
        [execution_id] UNIQUEIDENTIFIER NOT NULL,
        [source_row_number] INT NOT NULL,
        [OrderID] INT NULL,
        [CustomerID] NVARCHAR(10) NULL,
        [EmployeeID] INT NULL,
        [OrderDate] DATETIME NULL,
        [RequiredDate] DATETIME NULL,
        [ShippedDate] DATETIME NULL,
        [ShipVia] INT NULL,
        [Freight] DECIMAL(10,2) NULL,
        [ShipName] NVARCHAR(100) NULL,
        [ShipAddress] NVARCHAR(200) NULL,
        [ShipCity] NVARCHAR(50) NULL,
        [ShipRegion] NVARCHAR(50) NULL,
        [ShipPostalCode] NVARCHAR(20) NULL,
        [ShipCountry] NVARCHAR(50) NULL,
        [TerritoryID] NVARCHAR(5) NULL,
        CONSTRAINT [PK_staging_raw_Orders] PRIMARY KEY ([staging_raw_id_sk])
    );
END;
GO

-- Workbook sheet: Products.
IF OBJECT_ID(N'dbo.staging_raw_Products') IS NULL
BEGIN
    CREATE TABLE [dbo].[staging_raw_Products] (
        [staging_raw_id_sk] INT IDENTITY(1,1) NOT NULL,
        [execution_id] UNIQUEIDENTIFIER NOT NULL,
        [source_row_number] INT NOT NULL,
        [ProductID] INT NULL,
        [ProductName] NVARCHAR(100) NULL,
        [SupplierID] INT NULL,
        [CategoryID] INT NULL,
        [QuantityPerUnit] NVARCHAR(50) NULL,
        [UnitPrice] DECIMAL(10,4) NULL,
        [UnitsInStock] INT NULL,
        [UnitsOnOrder] INT NULL,
        [ReorderLevel] INT NULL,
        [Discontinued] BIT NULL,
        CONSTRAINT [PK_staging_raw_Products] PRIMARY KEY ([staging_raw_id_sk])
    );
END;
GO

-- Workbook sheet: Region.
IF OBJECT_ID(N'dbo.staging_raw_Region') IS NULL
BEGIN
    CREATE TABLE [dbo].[staging_raw_Region] (
        [staging_raw_id_sk] INT IDENTITY(1,1) NOT NULL,
        [execution_id] UNIQUEIDENTIFIER NOT NULL,
        [source_row_number] INT NOT NULL,
        [RegionID] INT NULL,
        [RegionDescription] NVARCHAR(50) NULL,
        [RegionCategory] NVARCHAR(50) NULL,
        [RegionImportance] NVARCHAR(50) NULL,
        CONSTRAINT [PK_staging_raw_Region] PRIMARY KEY ([staging_raw_id_sk])
    );
END;
GO

-- Workbook sheet: Shippers.
IF OBJECT_ID(N'dbo.staging_raw_Shippers') IS NULL
BEGIN
    CREATE TABLE [dbo].[staging_raw_Shippers] (
        [staging_raw_id_sk] INT IDENTITY(1,1) NOT NULL,
        [execution_id] UNIQUEIDENTIFIER NOT NULL,
        [source_row_number] INT NOT NULL,
        [ShipperID] INT NULL,
        [CompanyName] NVARCHAR(100) NULL,
        [Phone] NVARCHAR(30) NULL,
        CONSTRAINT [PK_staging_raw_Shippers] PRIMARY KEY ([staging_raw_id_sk])
    );
END;
GO

-- Workbook sheet: Suppliers.
IF OBJECT_ID(N'dbo.staging_raw_Suppliers') IS NULL
BEGIN
    CREATE TABLE [dbo].[staging_raw_Suppliers] (
        [staging_raw_id_sk] INT IDENTITY(1,1) NOT NULL,
        [execution_id] UNIQUEIDENTIFIER NOT NULL,
        [source_row_number] INT NOT NULL,
        [SupplierID] INT NULL,
        [CompanyName] NVARCHAR(100) NULL,
        [ContactName] NVARCHAR(100) NULL,
        [ContactTitle] NVARCHAR(100) NULL,
        [Address] NVARCHAR(200) NULL,
        [City] NVARCHAR(50) NULL,
        [Region] NVARCHAR(50) NULL,
        [PostalCode] NVARCHAR(20) NULL,
        [Country] NVARCHAR(50) NULL,
        [Phone] NVARCHAR(30) NULL,
        [Fax] NVARCHAR(30) NULL,
        [HomePage] NVARCHAR(MAX) NULL,
        CONSTRAINT [PK_staging_raw_Suppliers] PRIMARY KEY ([staging_raw_id_sk])
    );
END;
GO

-- Workbook sheet: Territories.
IF OBJECT_ID(N'dbo.staging_raw_Territories') IS NULL
BEGIN
    CREATE TABLE [dbo].[staging_raw_Territories] (
        [staging_raw_id_sk] INT IDENTITY(1,1) NOT NULL,
        [execution_id] UNIQUEIDENTIFIER NOT NULL,
        [source_row_number] INT NOT NULL,
        [TerritoryID] NVARCHAR(5) NULL,
        [TerritoryDescription] NVARCHAR(100) NULL,
        [TerritoryCode] NVARCHAR(10) NULL,
        [RegionID] INT NULL,
        CONSTRAINT [PK_staging_raw_Territories] PRIMARY KEY ([staging_raw_id_sk])
    );
END;
GO
