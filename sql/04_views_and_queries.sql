-- ============================================================================
-- Multi-Facility Correctional Management System (Prison Chain DBMS)
-- File: 04_views_and_queries.sql (DQL, Dynamic Views & Analytical Queries)
-- Engine: PostgreSQL 18
-- Standard: Aligned with Dr. Nermeen Gamal Course & Application API Needs
-- ============================================================================

-- ============================================================================
-- PART A: DATABASE VIEWS (Virtual Tables for Application Dashboard & Reports)
-- ============================================================================

-- 1. VIEW: Comprehensive Inmate Profile (Computes Derived Attribute 'Age' dynamically!)
CREATE OR REPLACE VIEW vw_inmate_full_profile AS
SELECT
    i.National_ID,
    i.Inmate_Code,
    CONCAT_WS(' ', p.First_Name, p.Middle_Name, p.Last_Name) AS Full_Name,
    p.Date_of_Birth,
    EXTRACT(YEAR FROM AGE(CURRENT_DATE, p.Date_of_Birth))::INT AS Age,
    p.Gender,
    CONCAT_WS(', ', p.Street, p.District, p.City) AS Home_Address,
    i.Danger_Level,
    i.Blood_Type,
    i.Current_Status,
    pr.Prison_ID,
    pr.Prison_Name,
    w.Wing_Number,
    w.Wing_Name,
    c.Cell_Number,
    c.Cell_Type,
    ca.Start_Date AS Current_Cell_Since
FROM INMATE i
JOIN PERSON p ON i.National_ID = p.National_ID
LEFT JOIN CELL_ASSIGNMENT ca ON i.National_ID = ca.Inmate_NID AND ca.End_Date IS NULL
LEFT JOIN CELL c ON ca.Prison_ID = c.Prison_ID AND ca.Wing_Number = c.Wing_Number AND ca.Cell_Number = c.Cell_Number
LEFT JOIN WING w ON c.Prison_ID = w.Prison_ID AND c.Wing_Number = w.Wing_Number
LEFT JOIN PRISON pr ON w.Prison_ID = pr.Prison_ID;

-- 2. VIEW: Facility & Wing Occupancy Analytics
CREATE OR REPLACE VIEW vw_facility_occupancy AS
SELECT
    pr.Prison_ID,
    pr.Prison_Name,
    pr.City,
    pr.Security_Class,
    COUNT(DISTINCT w.Wing_Number) AS Total_Wings,
    COUNT(DISTINCT (c.Prison_ID, c.Wing_Number, c.Cell_Number)) AS Total_Cells,
    COALESCE(SUM(c.Max_Capacity), 0) AS Configured_Cell_Beds,
    COUNT(ca.Assignment_ID) AS Current_Inmates,
    ROUND(
        CASE WHEN COALESCE(SUM(c.Max_Capacity), 0) > 0
             THEN (COUNT(ca.Assignment_ID)::NUMERIC / SUM(c.Max_Capacity)) * 100
             ELSE 0
        END, 2
    ) AS Occupancy_Percentage
FROM PRISON pr
LEFT JOIN WING w ON pr.Prison_ID = w.Prison_ID
LEFT JOIN CELL c ON w.Prison_ID = c.Prison_ID AND w.Wing_Number = c.Wing_Number
LEFT JOIN CELL_ASSIGNMENT ca
       ON c.Prison_ID = ca.Prison_ID
      AND c.Wing_Number = ca.Wing_Number
      AND c.Cell_Number = ca.Cell_Number
      AND ca.End_Date IS NULL
GROUP BY pr.Prison_ID, pr.Prison_Name, pr.City, pr.Security_Class
ORDER BY pr.Prison_ID;

-- 3. VIEW: Detailed Visit Log Report
CREATE OR REPLACE VIEW vw_visit_schedule_details AS
SELECT
    v.Visit_ID,
    v.Visit_Date,
    v.Start_Time,
    v.Duration_Minutes,
    v.Visit_Status,
    v.Relation_To_Inmate,
    CONCAT_WS(' ', pv.First_Name, pv.Last_Name) AS Visitor_Name,
    vis.Clearance_Status AS Visitor_Clearance,
    i.Inmate_Code,
    CONCAT_WS(' ', pi.First_Name, pi.Last_Name) AS Inmate_Name,
    o.Badge_Number AS Supervising_Officer_Badge,
    CONCAT_WS(' ', po.First_Name, po.Last_Name) AS Supervising_Officer_Name
FROM VISIT_LOG v
JOIN VISITOR vis ON v.Visitor_NID = vis.National_ID
JOIN PERSON pv   ON vis.National_ID = pv.National_ID
JOIN INMATE i    ON v.Inmate_NID = i.National_ID
JOIN PERSON pi   ON i.National_ID = pi.National_ID
JOIN OFFICER o   ON v.Officer_NID = o.National_ID
JOIN PERSON po   ON o.National_ID = po.National_ID;

-- 4. VIEW: Active Inmate Conflicts Directory
CREATE OR REPLACE VIEW vw_active_conflicts AS
SELECT
    ic.Inmate_A_NID,
    ia.Inmate_Code AS Inmate_A_Code,
    CONCAT_WS(' ', pa.First_Name, pa.Last_Name) AS Inmate_A_Name,
    ic.Inmate_B_NID,
    ib.Inmate_Code AS Inmate_B_Code,
    CONCAT_WS(' ', pb.First_Name, pb.Last_Name) AS Inmate_B_Name,
    ic.Severity,
    ic.Conflict_Reason,
    ic.Reported_Date
FROM INMATE_CONFLICT ic
JOIN INMATE ia ON ic.Inmate_A_NID = ia.National_ID
JOIN PERSON pa ON ia.National_ID = pa.National_ID
JOIN INMATE ib ON ic.Inmate_B_NID = ib.National_ID
JOIN PERSON pb ON ib.National_ID = pb.National_ID;

-- ============================================================================
-- PART B: ANALYTICAL DQL QUERIES (Dr. Nermeen Gamal Syllabus Coverage)
-- ============================================================================

-- Q1: Display all Active Inmates with their dynamic Age, Prison, Wing, and Cell
SELECT Inmate_Code, Full_Name, Age, Danger_Level, Prison_Name, Wing_Name, Cell_Number, Cell_Type
FROM vw_inmate_full_profile
WHERE Current_Status = 'Active'
ORDER BY Danger_Level DESC, Inmate_Code;

-- Q2: Facility Occupancy & Capacity Utilization Report (Group By & Aggregates)
SELECT * FROM vw_facility_occupancy;

-- Q3: Prison Wardens (1:1 MANAGES Relationship) & Staff Count per Prison
SELECT
    pr.Prison_Name,
    pr.City,
    o.Badge_Number AS Warden_Badge,
    o.Military_Rank,
    CONCAT_WS(' ', p.First_Name, p.Last_Name) AS Warden_Name,
    pr.Assigned_Date,
    (SELECT COUNT(*) FROM OFFICER o2 WHERE o2.Prison_ID = pr.Prison_ID) AS Total_Assigned_Officers
FROM PRISON pr
LEFT JOIN OFFICER o ON pr.Manager_NID = o.National_ID
LEFT JOIN PERSON p  ON o.National_ID = p.National_ID;

-- Q4: Inmates with Multiple Criminal Cases or Longest Sentences (JOIN + GROUP BY)
SELECT
    i.Inmate_Code,
    CONCAT_WS(' ', p.First_Name, p.Last_Name) AS Inmate_Name,
    COUNT(ic.Case_Number) AS Total_Cases,
    SUM(cc.Sentence_Months) AS Total_Sentence_Months,
    MIN(cc.Expected_Release) AS Earliest_Release_Date
FROM INMATE i
JOIN PERSON p ON i.National_ID = p.National_ID
JOIN INMATE_CASE ic ON i.National_ID = ic.Inmate_NID
JOIN CRIMINAL_CASE cc ON ic.Case_Number = cc.Case_Number
GROUP BY i.Inmate_Code, p.First_Name, p.Last_Name
ORDER BY Total_Sentence_Months DESC;

-- Q5: Available Shared Cells with Remaining Bed Capacity (Subquery + HAVING)
SELECT
    pr.Prison_Name,
    c.Wing_Number,
    c.Cell_Number,
    c.Max_Capacity,
    COUNT(ca.Assignment_ID) AS Occupied_Beds,
    (c.Max_Capacity - COUNT(ca.Assignment_ID)) AS Free_Beds
FROM CELL c
JOIN PRISON pr ON c.Prison_ID = pr.Prison_ID
LEFT JOIN CELL_ASSIGNMENT ca
       ON c.Prison_ID = ca.Prison_ID
      AND c.Wing_Number = ca.Wing_Number
      AND c.Cell_Number = ca.Cell_Number
      AND ca.End_Date IS NULL
WHERE c.Cell_Type = 'Shared' AND c.Cell_Status = 'Available'
GROUP BY pr.Prison_Name, c.Wing_Number, c.Cell_Number, c.Max_Capacity
HAVING (c.Max_Capacity - COUNT(ca.Assignment_ID)) > 0
ORDER BY Free_Beds DESC;

-- Q6: Inspect Immutable Security Audit Trail (Generated automatically by Triggers!)
SELECT Log_ID, Table_Name, Operation_Type, Record_ID, Action_Details, Action_Timestamp
FROM AUDIT_LOG
ORDER BY Log_ID;