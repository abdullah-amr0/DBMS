-- ============================================================================
-- Multi-Facility Correctional Management System (Prison Chain DBMS)
-- File: 01_schema.sql (DDL - Data Definition Language)
-- Engine: PostgreSQL 18
-- Standard: Aligned with Dr. Nermeen Gamal Course & BCNF Relational Schema
-- ============================================================================

-- Clean slate (drop tables in reverse dependency order if re-running)
DROP TABLE IF EXISTS AUDIT_LOG CASCADE;
DROP TABLE IF EXISTS VISIT_LOG CASCADE;
DROP TABLE IF EXISTS CELL_ASSIGNMENT CASCADE;
DROP TABLE IF EXISTS INMATE_CONFLICT CASCADE;
DROP TABLE IF EXISTS INMATE_CASE CASCADE;
DROP TABLE IF EXISTS CRIMINAL_CASE CASCADE;
DROP TABLE IF EXISTS VISITOR CASCADE;
DROP TABLE IF EXISTS INMATE CASCADE;
ALTER TABLE IF EXISTS PRISON DROP CONSTRAINT IF EXISTS fk_prison_manager;
DROP TABLE IF EXISTS OFFICER CASCADE;
DROP TABLE IF EXISTS PERSON_PHONE CASCADE;
DROP TABLE IF EXISTS PERSON CASCADE;
DROP TABLE IF EXISTS CELL CASCADE;
DROP TABLE IF EXISTS WING CASCADE;
DROP TABLE IF EXISTS PRISON CASCADE;

-- ============================================================================
-- 1. PRISON (Strong Entity)
-- ============================================================================
CREATE TABLE PRISON (
    Prison_ID        SERIAL PRIMARY KEY,
    Prison_Name      VARCHAR(120) NOT NULL UNIQUE,
    Street           VARCHAR(150) NOT NULL,
    District         VARCHAR(100) NOT NULL,
    City             VARCHAR(80)  NOT NULL,
    Postal_Code      VARCHAR(20),
    Security_Class   VARCHAR(20)  NOT NULL CHECK (Security_Class IN ('Low', 'Medium', 'High', 'Supermax')),
    Total_Capacity   INT          NOT NULL CHECK (Total_Capacity > 0),
    Manager_NID      CHAR(14)     UNIQUE, -- 1:1 Mandatory-Optional (FK added after OFFICER creation)
    Assigned_Date    DATE
);

-- ============================================================================
-- 2. WING (Weak Entity owned by PRISON)
-- ============================================================================
CREATE TABLE WING (
    Prison_ID        INT          NOT NULL,
    Wing_Number      VARCHAR(10)  NOT NULL,
    Wing_Name        VARCHAR(100) NOT NULL,
    Specialization   VARCHAR(30)  NOT NULL CHECK (Specialization IN ('Criminal', 'High_Security', 'Juvenile', 'Medical')),
    Floor_Count      INT          NOT NULL DEFAULT 1 CHECK (Floor_Count >= 1),
    PRIMARY KEY (Prison_ID, Wing_Number),
    CONSTRAINT fk_wing_prison
        FOREIGN KEY (Prison_ID) REFERENCES PRISON(Prison_ID)
        ON DELETE CASCADE ON UPDATE CASCADE
);

-- ============================================================================
-- 3. CELL (Weak Entity owned by WING)
-- ============================================================================
CREATE TABLE CELL (
    Prison_ID        INT          NOT NULL,
    Wing_Number      VARCHAR(10)  NOT NULL,
    Cell_Number      VARCHAR(15)  NOT NULL,
    Cell_Type        VARCHAR(20)  NOT NULL CHECK (Cell_Type IN ('Shared', 'Solitary')),
    Max_Capacity     INT          NOT NULL CHECK (Max_Capacity >= 1),
    Cell_Status      VARCHAR(20)  NOT NULL DEFAULT 'Available' CHECK (Cell_Status IN ('Available', 'Full', 'Maintenance')),
    PRIMARY KEY (Prison_ID, Wing_Number, Cell_Number),
    CONSTRAINT fk_cell_wing
        FOREIGN KEY (Prison_ID, Wing_Number) REFERENCES WING(Prison_ID, Wing_Number)
        ON DELETE CASCADE ON UPDATE CASCADE,
    -- Business Rule: Solitary confinement cells MUST have Max_Capacity = 1
    CONSTRAINT chk_solitary_capacity
        CHECK (
            (Cell_Type = 'Solitary' AND Max_Capacity = 1) OR
            (Cell_Type = 'Shared'   AND Max_Capacity >= 2)
        )
);

-- ============================================================================
-- 4. PERSON (Supertype Entity)
-- ============================================================================
CREATE TABLE PERSON (
    National_ID      CHAR(14)     PRIMARY KEY CHECK (National_ID ~ '^[0-9]{14}$'),
    First_Name       VARCHAR(50)  NOT NULL,
    Middle_Name      VARCHAR(50)  NOT NULL,
    Last_Name        VARCHAR(50)  NOT NULL,
    Date_of_Birth    DATE         NOT NULL CHECK (Date_of_Birth < CURRENT_DATE),
    Gender           VARCHAR(10)  NOT NULL CHECK (Gender IN ('Male', 'Female')),
    Street           VARCHAR(150) NOT NULL,
    District         VARCHAR(100) NOT NULL,
    City             VARCHAR(80)  NOT NULL,
    Postal_Code      VARCHAR(20),
    Person_Type      CHAR(1)      NOT NULL CHECK (Person_Type IN ('I', 'O', 'V'))
);

-- ============================================================================
-- 5. PERSON_PHONE (Multivalued Attribute Relation - 1NF)
-- ============================================================================
CREATE TABLE PERSON_PHONE (
    National_ID      CHAR(14)     NOT NULL,
    Phone_Number     VARCHAR(20)  NOT NULL,
    PRIMARY KEY (National_ID, Phone_Number),
    CONSTRAINT fk_phone_person
        FOREIGN KEY (National_ID) REFERENCES PERSON(National_ID)
        ON DELETE CASCADE ON UPDATE CASCADE
);

-- ============================================================================
-- 6. OFFICER (Subtype of PERSON where Person_Type = 'O')
-- ============================================================================
CREATE TABLE OFFICER (
    National_ID      CHAR(14)      PRIMARY KEY,
    Badge_Number     VARCHAR(30)   NOT NULL UNIQUE,
    Military_Rank    VARCHAR(50)   NOT NULL,
    Shift            VARCHAR(20)   NOT NULL CHECK (Shift IN ('Morning', 'Evening', 'Night')),
    Hire_Date        DATE          NOT NULL,
    Salary           NUMERIC(10,2) NOT NULL CHECK (Salary > 0),
    Prison_ID        INT           NOT NULL,
    CONSTRAINT fk_officer_person
        FOREIGN KEY (National_ID) REFERENCES PERSON(National_ID)
        ON DELETE CASCADE ON UPDATE CASCADE,
    CONSTRAINT fk_officer_prison
        FOREIGN KEY (Prison_ID) REFERENCES PRISON(Prison_ID)
        ON DELETE RESTRICT ON UPDATE CASCADE
);

-- Complete circular 1:1 MANAGES Foreign Key on PRISON
ALTER TABLE PRISON
    ADD CONSTRAINT fk_prison_manager
    FOREIGN KEY (Manager_NID) REFERENCES OFFICER(National_ID)
    ON DELETE SET NULL ON UPDATE CASCADE;

-- ============================================================================
-- 7. INMATE (Subtype of PERSON where Person_Type = 'I')
-- ============================================================================
CREATE TABLE INMATE (
    National_ID      CHAR(14)     PRIMARY KEY,
    Inmate_Code      VARCHAR(30)  NOT NULL UNIQUE,
    Danger_Level     INT          NOT NULL CHECK (Danger_Level BETWEEN 1 AND 5),
    Blood_Type       VARCHAR(5)   CHECK (Blood_Type IN ('A+', 'A-', 'B+', 'B-', 'AB+', 'AB-', 'O+', 'O-')),
    Medical_Notes    TEXT,
    Current_Status   VARCHAR(20)  NOT NULL DEFAULT 'Active' CHECK (Current_Status IN ('Active', 'Released', 'Transferred', 'Deceased')),
    CONSTRAINT fk_inmate_person
        FOREIGN KEY (National_ID) REFERENCES PERSON(National_ID)
        ON DELETE CASCADE ON UPDATE CASCADE
);

-- ============================================================================
-- 8. VISITOR (Subtype of PERSON where Person_Type = 'V')
-- ============================================================================
CREATE TABLE VISITOR (
    National_ID      CHAR(14)     PRIMARY KEY,
    Clearance_Status VARCHAR(20)  NOT NULL DEFAULT 'Pending' CHECK (Clearance_Status IN ('Cleared', 'Pending', 'Blacklisted')),
    Last_Check_Date  DATE,
    CONSTRAINT fk_visitor_person
        FOREIGN KEY (National_ID) REFERENCES PERSON(National_ID)
        ON DELETE CASCADE ON UPDATE CASCADE
);

-- ============================================================================
-- 9. CRIMINAL_CASE (Strong Entity)
-- ============================================================================
CREATE TABLE CRIMINAL_CASE (
    Case_Number      VARCHAR(40)  PRIMARY KEY,
    Crime_Type       VARCHAR(100) NOT NULL,
    Court_Name       VARCHAR(120) NOT NULL,
    Verdict_Date     DATE         NOT NULL,
    Sentence_Months  INT          NOT NULL CHECK (Sentence_Months > 0),
    Admission_Date   DATE         NOT NULL CHECK (Admission_Date >= Verdict_Date),
    Expected_Release DATE         NOT NULL CHECK (Expected_Release > Admission_Date)
);

-- ============================================================================
-- 10. INMATE_CASE (Binary M:N Relationship: CONVICTED_IN)
-- ============================================================================
CREATE TABLE INMATE_CASE (
    Inmate_NID       CHAR(14)     NOT NULL,
    Case_Number      VARCHAR(40)  NOT NULL,
    Role_In_Crime    VARCHAR(50)  NOT NULL DEFAULT 'Principal',
    PRIMARY KEY (Inmate_NID, Case_Number),
    CONSTRAINT fk_ic_inmate
        FOREIGN KEY (Inmate_NID) REFERENCES INMATE(National_ID)
        ON DELETE RESTRICT ON UPDATE CASCADE,
    CONSTRAINT fk_ic_case
        FOREIGN KEY (Case_Number) REFERENCES CRIMINAL_CASE(Case_Number)
        ON DELETE RESTRICT ON UPDATE CASCADE
);

-- ============================================================================
-- 11. INMATE_CONFLICT (Unary M:N Relationship: HAS_CONFLICT)
-- ============================================================================
CREATE TABLE INMATE_CONFLICT (
    Inmate_A_NID     CHAR(14)     NOT NULL,
    Inmate_B_NID     CHAR(14)     NOT NULL,
    Conflict_Reason  TEXT         NOT NULL,
    Severity         VARCHAR(20)  NOT NULL CHECK (Severity IN ('Low', 'Medium', 'High', 'Critical')),
    Reported_Date    DATE         NOT NULL DEFAULT CURRENT_DATE,
    PRIMARY KEY (Inmate_A_NID, Inmate_B_NID),
    CONSTRAINT fk_conflict_a
        FOREIGN KEY (Inmate_A_NID) REFERENCES INMATE(National_ID)
        ON DELETE CASCADE ON UPDATE CASCADE,
    CONSTRAINT fk_conflict_b
        FOREIGN KEY (Inmate_B_NID) REFERENCES INMATE(National_ID)
        ON DELETE CASCADE ON UPDATE CASCADE,
    -- Prevent self-conflict and duplicate reversed pairs (A,B) vs (B,A)
    CONSTRAINT chk_distinct_ordered_inmates
        CHECK (Inmate_A_NID < Inmate_B_NID)
);

-- ============================================================================
-- 12. CELL_ASSIGNMENT (Associative Entity with Assigned Surrogate PK)
-- ============================================================================
CREATE TABLE CELL_ASSIGNMENT (
    Assignment_ID    SERIAL       PRIMARY KEY,
    Inmate_NID       CHAR(14)     NOT NULL,
    Prison_ID        INT          NOT NULL,
    Wing_Number      VARCHAR(10)  NOT NULL,
    Cell_Number      VARCHAR(15)  NOT NULL,
    Start_Date       DATE         NOT NULL DEFAULT CURRENT_DATE,
    End_Date         DATE         CHECK (End_Date IS NULL OR End_Date >= Start_Date),
    Transfer_Reason  VARCHAR(150) NOT NULL DEFAULT 'Initial Admission',
    CONSTRAINT fk_assign_inmate
        FOREIGN KEY (Inmate_NID) REFERENCES INMATE(National_ID)
        ON DELETE RESTRICT ON UPDATE CASCADE,
    CONSTRAINT fk_assign_cell
        FOREIGN KEY (Prison_ID, Wing_Number, Cell_Number)
        REFERENCES CELL(Prison_ID, Wing_Number, Cell_Number)
        ON DELETE RESTRICT ON UPDATE CASCADE
);

-- ============================================================================
-- 13. VISIT_LOG (Ternary Associative Entity with Assigned Surrogate PK)
-- ============================================================================
CREATE TABLE VISIT_LOG (
    Visit_ID           SERIAL       PRIMARY KEY,
    Visitor_NID        CHAR(14)     NOT NULL,
    Inmate_NID         CHAR(14)     NOT NULL,
    Officer_NID        CHAR(14)     NOT NULL,
    Visit_Date         DATE         NOT NULL DEFAULT CURRENT_DATE,
    Start_Time         TIME         NOT NULL,
    Duration_Minutes   INT          NOT NULL CHECK (Duration_Minutes BETWEEN 10 AND 120),
    Relation_To_Inmate VARCHAR(50)  NOT NULL,
    Visit_Status       VARCHAR(20)  NOT NULL DEFAULT 'Approved' CHECK (Visit_Status IN ('Approved', 'Completed', 'Rejected', 'Cancelled')),
    Rejection_Reason   TEXT,
    CONSTRAINT fk_visit_visitor
        FOREIGN KEY (Visitor_NID) REFERENCES VISITOR(National_ID)
        ON DELETE RESTRICT ON UPDATE CASCADE,
    CONSTRAINT fk_visit_inmate
        FOREIGN KEY (Inmate_NID) REFERENCES INMATE(National_ID)
        ON DELETE RESTRICT ON UPDATE CASCADE,
    CONSTRAINT fk_visit_officer
        FOREIGN KEY (Officer_NID) REFERENCES OFFICER(National_ID)
        ON DELETE RESTRICT ON UPDATE CASCADE
);

-- ============================================================================
-- 14. AUDIT_LOG (Immutable Security & Movement Audit Trail)
-- ============================================================================
CREATE TABLE AUDIT_LOG (
    Log_ID           SERIAL       PRIMARY KEY,
    Table_Name       VARCHAR(50)  NOT NULL,
    Operation_Type   VARCHAR(20)  NOT NULL,
    Record_ID        VARCHAR(50)  NOT NULL,
    Action_Details   TEXT         NOT NULL,
    Performed_By     VARCHAR(80)  NOT NULL DEFAULT CURRENT_USER,
    Action_Timestamp TIMESTAMP    NOT NULL DEFAULT CURRENT_TIMESTAMP
);

-- ============================================================================
-- 15. PERFORMANCE INDEXES
-- ============================================================================
CREATE INDEX idx_person_name          ON PERSON(Last_Name, First_Name);
CREATE INDEX idx_inmate_status        ON INMATE(Current_Status);
CREATE INDEX idx_inmate_code          ON INMATE(Inmate_Code);
CREATE INDEX idx_officer_prison       ON OFFICER(Prison_ID);
CREATE INDEX idx_officer_prison_shift ON OFFICER(Prison_ID, Shift);
CREATE INDEX idx_assign_active        ON CELL_ASSIGNMENT(Inmate_NID) WHERE End_Date IS NULL;
CREATE INDEX idx_assign_cell_act      ON CELL_ASSIGNMENT(Prison_ID, Wing_Number, Cell_Number) WHERE End_Date IS NULL;
CREATE INDEX idx_visit_date           ON VISIT_LOG(Visit_Date);
CREATE INDEX idx_conflict_pair_lookup ON INMATE_CONFLICT(Inmate_A_NID, Inmate_B_NID);