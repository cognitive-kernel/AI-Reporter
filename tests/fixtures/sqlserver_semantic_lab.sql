/*
  AI-Reporter semantic lab (SQL Server)
  Safe creation: refuses to overwrite an existing database.
  Run this file in SSMS or sqlcmd using an account allowed to CREATE DATABASE.
*/
IF DB_ID(N'AIReporter_SemanticLab') IS NOT NULL
    THROW 51000, 'AIReporter_SemanticLab already exists; refusing to modify it.', 1;
GO
CREATE DATABASE AIReporter_SemanticLab;
GO
USE AIReporter_SemanticLab;
GO
CREATE SCHEMA lab;
GO

-- Deliberately opaque names: structure and identifiers alone are insufficient.
CREATE TABLE lab.a17 (
    k1 int NOT NULL PRIMARY KEY,
    k2 int NOT NULL,
    k3 datetime2(0) NOT NULL,
    k4 nvarchar(20) NOT NULL
);
CREATE TABLE lab.b29 (
    k5 int NOT NULL PRIMARY KEY,
    k6 int NOT NULL,
    k7 decimal(12,2) NOT NULL,
    k8 int NOT NULL
);
CREATE TABLE lab.c41 (
    k9 int NOT NULL PRIMARY KEY,
    k10 int NOT NULL,
    k11 decimal(12,2) NOT NULL,
    k12 nvarchar(20) NOT NULL
);
CREATE TABLE lab.d53 (
    k13 int NOT NULL PRIMARY KEY,
    k14 int NOT NULL,
    k15 decimal(12,2) NOT NULL
);
GO

-- There are intentionally no foreign keys between these tables.
INSERT lab.a17 VALUES
 (1,7001,'2026-01-01','A'),(2,7002,'2026-01-02','A'),
 (3,7003,'2026-01-03','B'),(4,7004,'2026-01-04','B');
INSERT lab.b29 VALUES
 (11,1,100.00,1),(12,1,25.00,-1),(13,2,80.00,1),
 (14,3,40.00,1),(15,3,10.00,-1),(16,4,50.00,1);
INSERT lab.c41 VALUES
 (21,1,1.00,N'OPEN'),(22,2,1.00,N'OPEN'),
 (23,3,0.00,N'CLOSED'),(24,4,1.00,N'OPEN');
INSERT lab.d53 VALUES
 (31,7001,10.00),(32,7001,5.00),(33,7002,20.00),
 (34,7003,2.00),(35,7004,1.00);
GO

-- This view gives a derived interpretation that is not present in any one table.
CREATE VIEW lab.vx AS
WITH activity AS (
    SELECT k6 AS entity_ref, SUM(k7 * k8) AS signed_activity
    FROM lab.b29
    GROUP BY k6
),
adjustments AS (
    SELECT k14 AS opaque_group_ref, SUM(k15) AS adjustment_total
    FROM lab.d53
    GROUP BY k14
)
SELECT
    a.k1 AS entity_ref,
    a.k2 AS opaque_group_ref,
    a.k3 AS occurred_at,
    c.k12 AS state_label,
    COALESCE(b.signed_activity, 0) AS signed_activity,
    COALESCE(d.adjustment_total, 0) AS adjustment_total,
    COALESCE(b.signed_activity, 0) - COALESCE(d.adjustment_total, 0) AS derived_position
FROM lab.a17 AS a
JOIN activity AS b ON b.entity_ref = a.k1
JOIN lab.c41 AS c ON c.k10 = a.k1
LEFT JOIN adjustments AS d ON d.opaque_group_ref = a.k2;
GO

-- The consumer procedure applies business rules after reading the stored data.
CREATE PROCEDURE lab.px
    @include_closed bit = 0
AS
BEGIN
    SET NOCOUNT ON;
    SELECT
        entity_ref,
        occurred_at,
        state_label,
        derived_position,
        CASE
            WHEN state_label = N'OPEN' AND derived_position > 0 THEN N'REQUIRES_ACTION'
            WHEN state_label = N'CLOSED' OR derived_position <= 0 THEN N'NO_ACTION'
            ELSE N'UNCLASSIFIED'
        END AS processing_result
    FROM lab.vx
    WHERE @include_closed = 1 OR state_label <> N'CLOSED'
    ORDER BY occurred_at, entity_ref;
END;
GO
