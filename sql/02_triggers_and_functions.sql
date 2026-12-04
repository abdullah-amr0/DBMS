-- ============================================================================
-- Multi-Facility Correctional Management System (Prison Chain DBMS)
-- File: 02_triggers_and_functions.sql (PL/pgSQL Business Logic & Triggers)
-- Engine: PostgreSQL 18
-- Standard: Aligned with Dr. Nermeen Gamal Course & Business Integrity Rules
-- ============================================================================

-- Clean existing triggers and functions if re-running
DROP TRIGGER IF EXISTS trg_validate_inmate_subtype ON INMATE;
DROP TRIGGER IF EXISTS trg_validate_officer_subtype ON OFFICER;
DROP TRIGGER IF EXISTS trg_validate_visitor_subtype ON VISITOR;
DROP TRIGGER IF EXISTS trg_check_cell_assignment_before ON CELL_ASSIGNMENT;
DROP TRIGGER IF EXISTS trg_update_cell_status_after ON CELL_ASSIGNMENT;
DROP TRIGGER IF EXISTS trg_validate_visit_before ON VISIT_LOG;
DROP TRIGGER IF EXISTS trg_audit_cell_assignment ON CELL_ASSIGNMENT;
DROP TRIGGER IF EXISTS trg_audit_inmate_status ON INMATE;
DROP TRIGGER IF EXISTS trg_protect_audit_log ON AUDIT_LOG;

DROP FUNCTION IF EXISTS fn_validate_subtype() CASCADE;
DROP FUNCTION IF EXISTS fn_check_cell_assignment_before() CASCADE;
DROP FUNCTION IF EXISTS fn_update_cell_status_after() CASCADE;
DROP FUNCTION IF EXISTS fn_validate_visit_before() CASCADE;
DROP FUNCTION IF EXISTS fn_audit_cell_assignment() CASCADE;
DROP FUNCTION IF EXISTS fn_audit_inmate_status() CASCADE;
DROP FUNCTION IF EXISTS fn_protect_audit_log() CASCADE;

-- ============================================================================
-- 1. SUBTYPE INTEGRITY TRIGGER (Enforces Disjoint Specialization Rule)
-- ============================================================================
CREATE OR REPLACE FUNCTION fn_validate_subtype()
RETURNS TRIGGER AS $$
DECLARE
    v_person_type CHAR(1);
    v_expected_type CHAR(1) := TG_ARGV[0];
BEGIN
    SELECT Person_Type INTO v_person_type
    FROM PERSON
    WHERE National_ID = NEW.National_ID;

    IF v_person_type IS NULL THEN
        RAISE EXCEPTION 'Subtype Violation: National_ID % does not exist in PERSON.', NEW.National_ID;
    END IF;

    IF v_person_type <> v_expected_type THEN
        RAISE EXCEPTION 'Disjoint Specialization Violation: National_ID % has Person_Type "%" in PERSON, expected "%" for table %.',
            NEW.National_ID, v_person_type, v_expected_type, TG_TABLE_NAME;
    END IF;

    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER trg_validate_inmate_subtype
    BEFORE INSERT OR UPDATE OF National_ID ON INMATE
    FOR EACH ROW EXECUTE FUNCTION fn_validate_subtype('I');

CREATE TRIGGER trg_validate_officer_subtype
    BEFORE INSERT OR UPDATE OF National_ID ON OFFICER
    FOR EACH ROW EXECUTE FUNCTION fn_validate_subtype('O');

CREATE TRIGGER trg_validate_visitor_subtype
    BEFORE INSERT OR UPDATE OF National_ID ON VISITOR
    FOR EACH ROW EXECUTE FUNCTION fn_validate_subtype('V');

-- ============================================================================
-- 2. CELL ASSIGNMENT & CONFLICT PREVENTION TRIGGER (Before Insert/Update)
-- ============================================================================
CREATE OR REPLACE FUNCTION fn_check_cell_assignment_before()
RETURNS TRIGGER AS $$
DECLARE
    v_inmate_status   VARCHAR(20);
    v_cell_status     VARCHAR(20);
    v_max_capacity    INT;
    v_current_count   INT;
    v_conflict_exists BOOLEAN;
    v_existing_open   INT;
BEGIN
    IF NEW.End_Date IS NULL THEN
        SELECT Current_Status INTO v_inmate_status
        FROM INMATE
        WHERE National_ID = NEW.Inmate_NID;

        IF v_inmate_status IS NULL THEN
            RAISE EXCEPTION 'Assignment Rejected: Inmate % does not exist.', NEW.Inmate_NID;
        END IF;

        IF v_inmate_status <> 'Active' THEN
            RAISE EXCEPTION 'Assignment Rejected: Inmate % has status "%" and cannot be placed in a cell.',
                NEW.Inmate_NID, v_inmate_status;
        END IF;

        SELECT COUNT(*) INTO v_existing_open
        FROM CELL_ASSIGNMENT
        WHERE Inmate_NID = NEW.Inmate_NID
          AND End_Date IS NULL
          AND Assignment_ID <> COALESCE(NEW.Assignment_ID, -1);

        IF v_existing_open > 0 THEN
            RAISE EXCEPTION 'Assignment Rejected: Inmate % already has an active cell assignment. Close previous assignment first.',
                NEW.Inmate_NID;
        END IF;

        SELECT Cell_Status, Max_Capacity
        INTO v_cell_status, v_max_capacity
        FROM CELL
        WHERE Prison_ID = NEW.Prison_ID
          AND Wing_Number = NEW.Wing_Number
          AND Cell_Number = NEW.Cell_Number;

        IF v_cell_status IS NULL THEN
            RAISE EXCEPTION 'Assignment Rejected: Target Cell (% - % - %) does not exist.',
                NEW.Prison_ID, NEW.Wing_Number, NEW.Cell_Number;
        END IF;

        IF v_cell_status = 'Maintenance' THEN
            RAISE EXCEPTION 'Assignment Rejected: Cell (% - % - %) is currently under Maintenance.',
                NEW.Prison_ID, NEW.Wing_Number, NEW.Cell_Number;
        END IF;

        SELECT COUNT(*) INTO v_current_count
        FROM CELL_ASSIGNMENT
        WHERE Prison_ID = NEW.Prison_ID
          AND Wing_Number = NEW.Wing_Number
          AND Cell_Number = NEW.Cell_Number
          AND End_Date IS NULL
          AND Assignment_ID <> COALESCE(NEW.Assignment_ID, -1);

        IF v_current_count >= v_max_capacity THEN
            RAISE EXCEPTION 'Capacity Exceeded: Cell (% - % - %) has reached its maximum capacity of %.',
                NEW.Prison_ID, NEW.Wing_Number, NEW.Cell_Number, v_max_capacity;
        END IF;

        SELECT EXISTS (
            SELECT 1
            FROM CELL_ASSIGNMENT ca
            JOIN INMATE_CONFLICT ic
              ON (ic.Inmate_A_NID = LEAST(NEW.Inmate_NID, ca.Inmate_NID)
              AND ic.Inmate_B_NID = GREATEST(NEW.Inmate_NID, ca.Inmate_NID))
            WHERE ca.Prison_ID = NEW.Prison_ID
              AND ca.Wing_Number = NEW.Wing_Number
              AND ca.Cell_Number = NEW.Cell_Number
              AND ca.End_Date IS NULL
              AND ca.Inmate_NID <> NEW.Inmate_NID
        ) INTO v_conflict_exists;

        IF v_conflict_exists THEN
            RAISE EXCEPTION 'Security Alert (Conflict Detected): Inmate % has a documented conflict with a current occupant of Cell (% - % - %).',
                NEW.Inmate_NID, NEW.Prison_ID, NEW.Wing_Number, NEW.Cell_Number;
        END IF;
    END IF;

    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER trg_check_cell_assignment_before
    BEFORE INSERT OR UPDATE ON CELL_ASSIGNMENT
    FOR EACH ROW EXECUTE FUNCTION fn_check_cell_assignment_before();

-- ============================================================================
-- 3. AUTO-UPDATE CELL STATUS TRIGGER (After Insert/Update/Delete)
-- ============================================================================
CREATE OR REPLACE FUNCTION fn_update_cell_status_after()
RETURNS TRIGGER AS $$
DECLARE
    v_prison_id   INT;
    v_wing_num    VARCHAR(10);
    v_cell_num    VARCHAR(15);
    v_max_cap     INT;
    v_cur_count   INT;
    v_cur_status  VARCHAR(20);
BEGIN
    IF TG_OP = 'DELETE' THEN
        v_prison_id := OLD.Prison_ID;
        v_wing_num  := OLD.Wing_Number;
        v_cell_num  := OLD.Cell_Number;
    ELSE
        v_prison_id := NEW.Prison_ID;
        v_wing_num  := NEW.Wing_Number;
        v_cell_num  := NEW.Cell_Number;
    END IF;

    SELECT Max_Capacity, Cell_Status
    INTO v_max_cap, v_cur_status
    FROM CELL
    WHERE Prison_ID = v_prison_id
      AND Wing_Number = v_wing_num
      AND Cell_Number = v_cell_num;

    IF v_cur_status IS NOT NULL AND v_cur_status <> 'Maintenance' THEN
        SELECT COUNT(*) INTO v_cur_count
        FROM CELL_ASSIGNMENT
        WHERE Prison_ID = v_prison_id
          AND Wing_Number = v_wing_num
          AND Cell_Number = v_cell_num
          AND End_Date IS NULL;

        IF v_cur_count >= v_max_cap THEN
            UPDATE CELL SET Cell_Status = 'Full'
            WHERE Prison_ID = v_prison_id AND Wing_Number = v_wing_num AND Cell_Number = v_cell_num;
        ELSE
            UPDATE CELL SET Cell_Status = 'Available'
            WHERE Prison_ID = v_prison_id AND Wing_Number = v_wing_num AND Cell_Number = v_cell_num;
        END IF;
    END IF;

    RETURN NULL;
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER trg_update_cell_status_after
    AFTER INSERT OR UPDATE OR DELETE ON CELL_ASSIGNMENT
    FOR EACH ROW EXECUTE FUNCTION fn_update_cell_status_after();

-- ============================================================================
-- 4. VISIT CLEARANCE & SOLITARY RESTRICTION TRIGGER
-- ============================================================================
CREATE OR REPLACE FUNCTION fn_validate_visit_before()
RETURNS TRIGGER AS $$
DECLARE
    v_clearance     VARCHAR(20);
    v_inmate_status VARCHAR(20);
    v_cell_type     VARCHAR(20);
BEGIN
    IF NEW.Visit_Status IN ('Approved', 'Completed') THEN
        SELECT Clearance_Status INTO v_clearance
        FROM VISITOR
        WHERE National_ID = NEW.Visitor_NID;

        IF v_clearance IS NULL OR v_clearance <> 'Cleared' THEN
            RAISE EXCEPTION 'Visit Denied: Visitor % has clearance status "%" (must be Cleared).',
                NEW.Visitor_NID, COALESCE(v_clearance, 'Unknown');
        END IF;

        SELECT Current_Status INTO v_inmate_status
        FROM INMATE
        WHERE National_ID = NEW.Inmate_NID;

        IF v_inmate_status IS NULL OR v_inmate_status <> 'Active' THEN
            RAISE EXCEPTION 'Visit Denied: Inmate % is not Active (Current Status: "%").',
                NEW.Inmate_NID, COALESCE(v_inmate_status, 'Unknown');
        END IF;

        SELECT c.Cell_Type INTO v_cell_type
        FROM CELL_ASSIGNMENT ca
        JOIN CELL c
          ON ca.Prison_ID = c.Prison_ID
         AND ca.Wing_Number = c.Wing_Number
         AND ca.Cell_Number = c.Cell_Number
        WHERE ca.Inmate_NID = NEW.Inmate_NID
          AND ca.End_Date IS NULL
        LIMIT 1;

        IF v_cell_type = 'Solitary' THEN
            RAISE EXCEPTION 'Visit Denied: Inmate % is currently in Solitary confinement and barred from visits.',
                NEW.Inmate_NID;
        END IF;
    END IF;

    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER trg_validate_visit_before
    BEFORE INSERT OR UPDATE ON VISIT_LOG
    FOR EACH ROW EXECUTE FUNCTION fn_validate_visit_before();

-- ============================================================================
-- 5. IMMUTABLE SECURITY AUDIT TRAIL TRIGGERS
-- ============================================================================
CREATE OR REPLACE FUNCTION fn_audit_cell_assignment()
RETURNS TRIGGER AS $$
BEGIN
    IF TG_OP = 'INSERT' THEN
        INSERT INTO AUDIT_LOG (Table_Name, Operation_Type, Record_ID, Action_Details)
        VALUES (
            'CELL_ASSIGNMENT',
            'INSERT',
            NEW.Assignment_ID::TEXT,
            FORMAT('Inmate %s assigned to Prison %s, Wing %s, Cell %s (Reason: %s)',
                   NEW.Inmate_NID, NEW.Prison_ID, NEW.Wing_Number, NEW.Cell_Number, NEW.Transfer_Reason)
        );
    ELSIF TG_OP = 'UPDATE' AND OLD.End_Date IS NULL AND NEW.End_Date IS NOT NULL THEN
        INSERT INTO AUDIT_LOG (Table_Name, Operation_Type, Record_ID, Action_Details)
        VALUES (
            'CELL_ASSIGNMENT',
            'CHECKOUT',
            NEW.Assignment_ID::TEXT,
            FORMAT('Inmate %s checked out from Prison %s, Wing %s, Cell %s on %s',
                   NEW.Inmate_NID, NEW.Prison_ID, NEW.Wing_Number, NEW.Cell_Number, NEW.End_Date)
        );
    ELSIF TG_OP = 'UPDATE' AND OLD.End_Date IS NULL AND NEW.End_Date IS NULL
          AND (OLD.Prison_ID <> NEW.Prison_ID OR OLD.Wing_Number <> NEW.Wing_Number OR OLD.Cell_Number <> NEW.Cell_Number) THEN
        INSERT INTO AUDIT_LOG (Table_Name, Operation_Type, Record_ID, Action_Details)
        VALUES (
            'CELL_ASSIGNMENT',
            'UPDATE',
            NEW.Assignment_ID::TEXT,
            FORMAT('Inmate %s moved from (%s-%s-%s) to (%s-%s-%s) (Reason: %s)',
                   NEW.Inmate_NID, OLD.Prison_ID, OLD.Wing_Number, OLD.Cell_Number,
                   NEW.Prison_ID, NEW.Wing_Number, NEW.Cell_Number, NEW.Transfer_Reason)
        );
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER trg_audit_cell_assignment
    AFTER INSERT OR UPDATE ON CELL_ASSIGNMENT
    FOR EACH ROW EXECUTE FUNCTION fn_audit_cell_assignment();

CREATE OR REPLACE FUNCTION fn_audit_inmate_status()
RETURNS TRIGGER AS $$
BEGIN
    IF OLD.Current_Status <> NEW.Current_Status THEN
        INSERT INTO AUDIT_LOG (Table_Name, Operation_Type, Record_ID, Action_Details)
        VALUES (
            'INMATE',
            'STATUS_CHANGE',
            NEW.National_ID,
            FORMAT('Inmate %s status changed from %s to %s',
                   NEW.National_ID, OLD.Current_Status, NEW.Current_Status)
        );
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER trg_audit_inmate_status
    AFTER UPDATE OF Current_Status ON INMATE
    FOR EACH ROW EXECUTE FUNCTION fn_audit_inmate_status();

CREATE OR REPLACE FUNCTION fn_protect_audit_log()
RETURNS TRIGGER AS $$
BEGIN
    RAISE EXCEPTION 'Security Violation: AUDIT_LOG records are immutable and cannot be updated or deleted.';
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER trg_protect_audit_log
    BEFORE UPDATE OR DELETE ON AUDIT_LOG
    FOR EACH ROW EXECUTE FUNCTION fn_protect_audit_log();