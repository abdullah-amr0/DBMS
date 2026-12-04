-- ============================================================================
-- Multi-Facility Correctional Management System (Prison Chain DBMS)
-- File: 03_seed_data.sql (DML - Data Manipulation Language & Realistic Dataset)
-- Engine: PostgreSQL 18
-- Standard: Aligned with Dr. Nermeen Gamal Course & Integrity Testing
-- ============================================================================

-- Clean existing data in reverse dependency order before re-seeding
DELETE FROM VISIT_LOG;
DELETE FROM CELL_ASSIGNMENT;
DELETE FROM INMATE_CONFLICT;
DELETE FROM INMATE_CASE;
DELETE FROM CRIMINAL_CASE;
DELETE FROM VISITOR;
DELETE FROM INMATE;
UPDATE PRISON SET Manager_NID = NULL, Assigned_Date = NULL;
DELETE FROM OFFICER;
DELETE FROM PERSON_PHONE;
DELETE FROM PERSON;
DELETE FROM CELL;
DELETE FROM WING;
DELETE FROM PRISON;

-- Reset sequences
ALTER SEQUENCE prison_prison_id_seq RESTART WITH 1;
ALTER SEQUENCE cell_assignment_assignment_id_seq RESTART WITH 1;
ALTER SEQUENCE visit_log_visit_id_seq RESTART WITH 1;

-- ============================================================================
-- 1. INSERT PRISONS
-- ============================================================================
INSERT INTO PRISON (Prison_Name, Street, District, City, Postal_Code, Security_Class, Total_Capacity) VALUES
('Badr Correctional & Rehabilitation Complex', 'Suez Desert Road Km 45', 'Badr City', 'Cairo', '11829', 'Supermax', 1200),
('Borg El-Arab Central Facility', 'Alexandria-Matrouh Coastal Rd', 'Borg El-Arab', 'Alexandria', '21934', 'High', 850),
('Gamasa Reformatory & Rehabilitation Center', 'International Coastal Highway', 'Gamasa', 'Dakahlia', '35712', 'Medium', 600);

-- ============================================================================
-- 2. INSERT WINGS
-- ============================================================================
INSERT INTO WING (Prison_ID, Wing_Number, Wing_Name, Specialization, Floor_Count) VALUES
(1, 'W-A', 'Al-Nile High Security Wing', 'High_Security', 3),
(1, 'W-B', 'General Criminal Wing B', 'Criminal', 2),
(2, 'W-A', 'Northern Criminal Wing', 'Criminal', 2),
(2, 'W-M', 'Central Medical & Quarantine Wing', 'Medical', 1),
(3, 'W-J', 'Youth & Juvenile Rehabilitation Wing', 'Juvenile', 2),
(3, 'W-C', 'General Reform Wing C', 'Criminal', 2);

-- ============================================================================
-- 3. INSERT CELLS
-- ============================================================================
INSERT INTO CELL (Prison_ID, Wing_Number, Cell_Number, Cell_Type, Max_Capacity, Cell_Status) VALUES
(1, 'W-A', 'C-101', 'Solitary', 1, 'Available'),
(1, 'W-A', 'C-102', 'Solitary', 1, 'Available'),
(1, 'W-B', 'C-201', 'Shared',   4, 'Available'),
(1, 'W-B', 'C-202', 'Shared',   2, 'Available'),
(1, 'W-B', 'C-203', 'Shared',   4, 'Maintenance'),
(2, 'W-A', 'C-101', 'Shared',   4, 'Available'),
(2, 'W-A', 'C-102', 'Shared',   3, 'Available'),
(2, 'W-M', 'M-01',  'Solitary', 1, 'Available'),
(3, 'W-J', 'J-101', 'Shared',   4, 'Available'),
(3, 'W-C', 'C-301', 'Shared',   4, 'Available');

-- ============================================================================
-- 4. INSERT PERSONS
-- ============================================================================
INSERT INTO PERSON (National_ID, First_Name, Middle_Name, Last_Name, Date_of_Birth, Gender, Street, District, City, Postal_Code, Person_Type) VALUES
('28001150101234', 'Khaled',  'Mahmoud',  'Mansour',   '1980-01-15', 'Male',   '14 El-Thawra St',    'Heliopolis',    'Cairo',      '11341', 'O'),
('28205200202345', 'Tarek',   'Ibrahim',  'El-Shazly', '1982-05-20', 'Male',   '22 Fouad St',        'Al-Attarin',    'Alexandria', '21519', 'O'),
('28409101203456', 'Hossam',  'El-Din',   'Ghanem',    '1984-09-10', 'Male',   '8 Gomhoria St',      'Mansoura',      'Dakahlia',   '35511', 'O'),
('29003120104567', 'Amr',     'Saad',     'Nassar',    '1990-03-12', 'Male',   '5 Makram Ebeid',     'Nasr City',     'Cairo',      '11765', 'O'),
('29207250205678', 'Mona',    'Adel',     'Kamel',     '1992-07-25', 'Female', '19 Smouha Sq',       'Sidi Gaber',    'Alexandria', '21648', 'O'),
('29411081206789', 'Youssef', 'Hany',     'Barakat',   '1994-11-08', 'Male',   '31 Talkha Rd',       'Talkha',        'Dakahlia',   '35681', 'O'),

('29104100100001', 'Mostafa', 'Sayed',    'El-Gazzar', '1991-04-10', 'Male',   '12 Shubra St',       'Shubra',        'Cairo',      '11231', 'I'),
('29306180100002', 'Ramy',    'Gamal',    'Zaki',      '1993-06-18', 'Male',   '45 Haram St',        'Giza',          'Giza',       '12556', 'I'),
('29508220100003', 'Walid',   'Fathy',    'Darwish',   '1995-08-22', 'Male',   '9 Matariya Sq',      'Matariya',      'Cairo',      '11753', 'I'),
('29612010200004', 'Kareem',  'Nabil',    'Morsi',     '1996-12-01', 'Male',   '77 Bahary Rd',       'Anfoushi',      'Alexandria', '21511', 'I'),
('29802140200005', 'Sherif',  'Ashraf',   'Helmy',     '1998-02-14', 'Male',   '33 Miami St',        'Montaza',       'Alexandria', '21539', 'I'),
('30505191200006', 'Ziad',    'Tamer',    'Samy',      '2005-05-19', 'Male',   '11 Canal St',        'Mit Ghamr',     'Dakahlia',   '35611', 'I'),
('28909301200007', 'Hamdy',   'Reda',     'Awad',      '1989-09-30', 'Male',   '16 Sandoub St',      'Mansoura',      'Dakahlia',   '35516', 'I'),
('29401110100008', 'Sameh',   'Fouad',    'Lotfy',     '1994-01-11', 'Male',   '28 Ain Shams St',    'Ain Shams',     'Cairo',      '11772', 'I'),

('26503150109001', 'Fatma',   'Hassan',   'El-Gazzar', '1965-03-15', 'Female', '12 Shubra St',       'Shubra',        'Cairo',      '11231', 'V'),
('29510200109002', 'Noha',    'Mahmoud',  'Zaki',      '1995-10-20', 'Female', '45 Haram St',        'Giza',          'Giza',       '12556', 'V'),
('28804040209003', 'Adel',    'Nabil',    'Morsi',     '1988-04-04', 'Male',   '77 Bahary Rd',       'Anfoushi',      'Alexandria', '21511', 'V'),
('29008170109004', 'Samer',   'Kamal',    'Rizk',      '1990-08-17', 'Male',   '60 Gesr El-Suez',    'Heliopolis',    'Cairo',      '11351', 'V'),
('27211251209005', 'Hoda',    'Salem',    'Awad',      '1972-11-25', 'Female', '16 Sandoub St',      'Mansoura',      'Dakahlia',   '35516', 'V');

-- ============================================================================
-- 5. INSERT PERSON_PHONE
-- ============================================================================
INSERT INTO PERSON_PHONE (National_ID, Phone_Number) VALUES
('28001150101234', '01001112233'),
('28001150101234', '01112223344'),
('28205200202345', '01005556677'),
('28409101203456', '01223334455'),
('26503150109001', '01098765432'),
('29510200109002', '01145678901'),
('28804040209003', '01278901234');

-- ============================================================================
-- 6. INSERT OFFICERS & ASSIGN PRISON WARDENS
-- ============================================================================
INSERT INTO OFFICER (National_ID, Badge_Number, Military_Rank, Shift, Hire_Date, Salary, Prison_ID) VALUES
('28001150101234', 'OFF-CAI-001', 'Brigadier General', 'Morning', '2003-08-01', 28500.00, 1),
('28205200202345', 'OFF-ALX-001', 'Colonel',           'Morning', '2005-08-01', 24000.00, 2),
('28409101203456', 'OFF-DAK-001', 'Colonel',           'Morning', '2007-08-01', 23500.00, 3),
('29003120104567', 'OFF-CAI-014', 'Major',             'Evening', '2013-08-01', 16500.00, 1),
('29207250205678', 'OFF-ALX-022', 'Captain',           'Morning', '2015-08-01', 14200.00, 2),
('29411081206789', 'OFF-DAK-019', 'First Lieutenant',  'Night',   '2017-08-01', 12000.00, 3);

UPDATE PRISON SET Manager_NID = '28001150101234', Assigned_Date = '2023-01-15' WHERE Prison_ID = 1;
UPDATE PRISON SET Manager_NID = '28205200202345', Assigned_Date = '2023-06-01' WHERE Prison_ID = 2;
UPDATE PRISON SET Manager_NID = '28409101203456', Assigned_Date = '2024-02-10' WHERE Prison_ID = 3;

-- ============================================================================
-- 7. INSERT INMATES
-- ============================================================================
INSERT INTO INMATE (National_ID, Inmate_Code, Danger_Level, Blood_Type, Medical_Notes, Current_Status) VALUES
('29104100100001', 'INM-2024-001', 5, 'O+',  'High security risk; solitary confinement order', 'Active'),
('29306180100002', 'INM-2024-002', 3, 'A+',  'No chronic conditions', 'Active'),
('29508220100003', 'INM-2024-003', 4, 'B-',  'Known gang rival of INM-2024-002', 'Active'),
('29612010200004', 'INM-2024-004', 2, 'AB+', 'Mild asthma - requires inhaler', 'Active'),
('29802140200005', 'INM-2024-005', 3, 'O-',  'Recovering from leg fracture', 'Active'),
('30505191200006', 'INM-2025-006', 1, 'A-',  'Juvenile rehabilitation program', 'Active'),
('28909301200007', 'INM-2023-007', 2, 'B+',  'Hypertension medication', 'Active'),
('29401110100008', 'INM-2022-008', 2, 'O+',  'Completed sentence and released', 'Released');

-- ============================================================================
-- 8. INSERT VISITORS
-- ============================================================================
INSERT INTO VISITOR (National_ID, Clearance_Status, Last_Check_Date) VALUES
('26503150109001', 'Cleared',     '2026-10-01'),
('29510200109002', 'Cleared',     '2026-10-15'),
('28804040209003', 'Cleared',     '2026-11-01'),
('29008170109004', 'Blacklisted', '2026-09-12'),
('27211251209005', 'Pending',     '2026-11-20');

-- ============================================================================
-- 9. INSERT CRIMINAL CASES & INMATE_CASE
-- ============================================================================
INSERT INTO CRIMINAL_CASE (Case_Number, Crime_Type, Court_Name, Verdict_Date, Sentence_Months, Admission_Date, Expected_Release) VALUES
('CASE-CAI-2024-881', 'Armed Robbery & Illegal Weapons', 'Cairo Criminal Court',      '2024-02-10', 120, '2024-02-12', '2034-02-12'),
('CASE-CAI-2024-912', 'Organized Fraud & Embezzlement',  'Giza Criminal Court',       '2024-05-15', 36,  '2024-05-18', '2027-05-18'),
('CASE-ALX-2024-405', 'Narcotics Trafficking',           'Alexandria Criminal Court', '2024-07-01', 60,  '2024-07-03', '2029-07-03'),
('CASE-DAK-2025-119', 'Cybercrime & Identity Theft',     'Mansoura Juvenile Court',   '2025-01-20', 18,  '2025-01-22', '2026-07-22'),
('CASE-DAK-2023-302', 'Aggravated Assault',              'Mansoura Criminal Court',   '2023-09-10', 48,  '2023-09-12', '2027-09-12');

INSERT INTO INMATE_CASE (Inmate_NID, Case_Number, Role_In_Crime) VALUES
('29104100100001', 'CASE-CAI-2024-881', 'Mastermind'),
('29508220100003', 'CASE-CAI-2024-881', 'Accomplice'),
('29306180100002', 'CASE-CAI-2024-912', 'Principal'),
('29612010200004', 'CASE-ALX-2024-405', 'Principal'),
('29802140200005', 'CASE-ALX-2024-405', 'Co-Conspirator'),
('30505191200006', 'CASE-DAK-2025-119', 'Principal'),
('28909301200007', 'CASE-DAK-2023-302', 'Principal');

-- ============================================================================
-- 10. INSERT INMATE CONFLICTS
-- ============================================================================
INSERT INTO INMATE_CONFLICT (Inmate_A_NID, Inmate_B_NID, Conflict_Reason, Severity, Reported_Date) VALUES
('29306180100002', '29508220100003', 'Violent altercation during court transfer; rival neighborhood factions', 'Critical', '2024-06-01'),
('29612010200004', '29802140200005', 'Dispute over witness testimony in Case CASE-ALX-2024-405', 'High', '2024-07-10');

-- ============================================================================
-- 11. INSERT CELL ASSIGNMENTS
-- ============================================================================
INSERT INTO CELL_ASSIGNMENT (Inmate_NID, Prison_ID, Wing_Number, Cell_Number, Start_Date, End_Date, Transfer_Reason) VALUES
('29104100100001', 1, 'W-A', 'C-101', '2024-02-12', NULL, 'Initial High-Security Solitary Placement'),
('29306180100002', 1, 'W-B', 'C-201', '2024-05-18', NULL, 'Initial Admission'),
('29508220100003', 1, 'W-B', 'C-202', '2024-02-12', NULL, 'Separated from Rival INM-2024-002'),
('29612010200004', 2, 'W-A', 'C-101', '2024-07-03', NULL, 'Initial Admission'),
('29802140200005', 2, 'W-A', 'C-102', '2024-07-03', NULL, 'Separated from Co-Defendant Conflict'),
('30505191200006', 3, 'W-J', 'J-101', '2025-01-22', NULL, 'Juvenile Wing Placement'),
('28909301200007', 3, 'W-C', 'C-301', '2023-09-12', NULL, 'Initial Admission');

-- ============================================================================
-- 12. INSERT VALID VISITS
-- ============================================================================
INSERT INTO VISIT_LOG (Visitor_NID, Inmate_NID, Officer_NID, Visit_Date, Start_Time, Duration_Minutes, Relation_To_Inmate, Visit_Status) VALUES
('29510200109002', '29306180100002', '29003120104567', '2026-11-10', '10:00:00', 45, 'Sister',  'Completed'),
('28804040209003', '29612010200004', '29207250205678', '2026-11-15', '11:30:00', 30, 'Brother', 'Completed'),
('29510200109002', '29306180100002', '29003120104567', '2026-12-05', '10:30:00', 45, 'Sister',  'Approved');