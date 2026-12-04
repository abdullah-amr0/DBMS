from collections import deque
from datetime import date, datetime, time
from decimal import Decimal
import io
import os
import zipfile
from xml.etree.ElementTree import Element, SubElement, tostring
from flask import Flask, jsonify, render_template, request, send_file
from flask.json.provider import DefaultJSONProvider
import psycopg2
from psycopg2.extras import RealDictCursor


class CustomJSONProvider(DefaultJSONProvider):
    """ضمان تحويل أي تواريخ أو أوقات أو أرقام عشرية من PostgreSQL إلى JSON بأمان تام."""

    def default(self, obj):
        if isinstance(obj, (date, datetime)):
            return obj.isoformat()
        if isinstance(obj, time):
            return obj.strftime("%H:%M")
        if isinstance(obj, Decimal):
            return float(obj)
        return super().default(obj)


app = Flask(__name__)
app.json = CustomJSONProvider(app)

DB_CONFIG = {
    "host": os.getenv("DB_HOST", "127.0.0.1"),
    "port": os.getenv("DB_PORT", "5432"),
    "dbname": os.getenv("DB_NAME", "prison_chain_db"),
    "user": os.getenv("DB_USER", "postgres"),
    "password": os.getenv("DB_PASSWORD", "postgres"),
}

AUTO_INIT_SCHEMA = os.getenv("AUTO_INIT_SCHEMA", "false").strip().lower() in ("1", "true", "yes")


def get_db():
    return psycopg2.connect(**DB_CONFIG, cursor_factory=RealDictCursor)


def parse_pg_error(e):
    if hasattr(e, "diag") and e.diag and e.diag.message_primary:
        detail = f" ({e.diag.message_detail})" if e.diag.message_detail else ""
        return f"{e.diag.message_primary}{detail}"
    return str(e)


def clean_str(val):
    if val is None:
        return None
    s = str(val).strip()
    return s if s != "" else None


def _pg_ident(name):
    return '"' + str(name).replace('"', '""') + '"'


def cleanup_occupancy_triggers_and_functions(cur):
    """إسقاط أي Trigger أو Function يستدعي عمود current_occupancy غير الموجود."""
    cur.execute("""
        SELECT tg.tgname,
               cl.relname AS table_name,
               pg_get_triggerdef(tg.oid) AS tgdef,
               COALESCE(p.prosrc, '') AS prosrc
        FROM pg_trigger tg
        JOIN pg_class cl ON tg.tgrelid = cl.oid
        JOIN pg_namespace ns ON cl.relnamespace = ns.oid
        LEFT JOIN pg_proc p ON tg.tgfoid = p.oid
        WHERE ns.nspname = 'public' AND NOT tg.tgisinternal;
    """)
    for r in cur.fetchall():
        combined = f"{r['tgdef'] or ''} {r['prosrc'] or ''}"
        if "current_occupancy" in combined:
            cur.execute(f"DROP TRIGGER IF EXISTS {_pg_ident(r['tgname'])} ON {_pg_ident(r['table_name'])} CASCADE;")

    cur.execute("""
        SELECT p.oid, p.proname, pg_get_function_identity_arguments(p.oid) AS args,
               COALESCE(p.prosrc, '') AS prosrc
        FROM pg_proc p
        JOIN pg_namespace ns ON p.pronamespace = ns.oid
        WHERE ns.nspname = 'public' AND p.prosrc ILIKE '%current_occupancy%';
    """)
    for fn in cur.fetchall():
        cur.execute(f"DROP FUNCTION IF EXISTS {_pg_ident(fn['proname'])}({fn['args']}) CASCADE;")


def ensure_audit_table_and_protection(cur):
    """إنشاء جدول audit_log وتفعيل الحماية الصارمة ضد التعديل أو الحذف."""
    cur.execute("""
        CREATE TABLE IF NOT EXISTS audit_log (
            log_id SERIAL PRIMARY KEY,
            table_name VARCHAR(100) NOT NULL,
            operation_type VARCHAR(40) NOT NULL,
            record_id VARCHAR(120) NOT NULL,
            action_details TEXT NOT NULL,
            performed_by VARCHAR(100) NOT NULL DEFAULT 'SYSTEM',
            action_timestamp TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
        );
    """)
    cur.execute("""
        CREATE OR REPLACE FUNCTION prevent_audit_log_mutation()
        RETURNS TRIGGER AS $$
        BEGIN
            RAISE EXCEPTION 'سجل التدقيق والمراقبة محمي بالكامل ولا يمكن تعديله أو حذفه.';
        END;
        $$ LANGUAGE plpgsql;
    """)
    cur.execute("""
        DROP TRIGGER IF EXISTS trg_prevent_audit_log_mutation ON audit_log;
        CREATE TRIGGER trg_prevent_audit_log_mutation
        BEFORE UPDATE OR DELETE ON audit_log
        FOR EACH ROW
        EXECUTE FUNCTION prevent_audit_log_mutation();
    """)


def sync_cells_occupancy_status(cur, prison_id=None, wing_number=None, cell_number=None):
    """ضبط حالة الزنزانة تلقائياً بين Available و Full حسب الإشغال النشط الفعلي."""
    filters = ["c_orig.cell_status <> 'Maintenance'"]
    params = []
    if prison_id is not None:
        filters.append("c_orig.prison_id = %s")
        params.append(int(prison_id))
    if wing_number is not None:
        filters.append("c_orig.wing_number = %s")
        params.append(str(wing_number))
    if cell_number is not None:
        filters.append("c_orig.cell_number = %s")
        params.append(str(cell_number))

    where_sql = " AND ".join(filters)

    cur.execute(f"""
        WITH active_occ AS (
            SELECT prison_id, wing_number, cell_number, COUNT(*)::INT AS occ_count
            FROM cell_assignment
            WHERE end_date IS NULL
            GROUP BY prison_id, wing_number, cell_number
        )
        UPDATE cell c
        SET cell_status = CASE
            WHEN COALESCE(ao.occ_count, 0) >= c.max_capacity THEN 'Full'
            WHEN c.cell_status = 'Full' AND COALESCE(ao.occ_count, 0) < c.max_capacity THEN 'Available'
            ELSE c.cell_status
        END
        FROM cell c_orig
        LEFT JOIN active_occ ao
               ON ao.prison_id = c_orig.prison_id
              AND ao.wing_number = c_orig.wing_number
              AND ao.cell_number = c_orig.cell_number
        WHERE c.prison_id = c_orig.prison_id
          AND c.wing_number = c_orig.wing_number
          AND c.cell_number = c_orig.cell_number
          AND {where_sql};
    """, params)


def write_audit_log(cur, table_name, operation_type, record_id, action_details, performed_by="SYSTEM"):
    """إدراج سجل تدقيق جديد بأمان."""
    cur.execute("""
        INSERT INTO audit_log (table_name, operation_type, record_id, action_details, performed_by, action_timestamp)
        VALUES (%s, %s, %s, %s, %s, CURRENT_TIMESTAMP);
    """, (str(table_name), str(operation_type), str(record_id), str(action_details), str(performed_by)))


def ensure_clean_schema_state(cur):
    """تهيئة اختيارية للـ Schema والـ Triggers عند تفعيل AUTO_INIT_SCHEMA."""
    if not AUTO_INIT_SCHEMA:
        return
    cleanup_occupancy_triggers_and_functions(cur)
    ensure_audit_table_and_protection(cur)


def update_person_record(cur, nid, d):
    cur.execute("""
        UPDATE person
        SET first_name=%s, middle_name=%s, last_name=%s, date_of_birth=%s,
            gender=%s, street=%s, district=%s, city=%s, postal_code=%s
        WHERE TRIM(national_id)=%s;
    """, (
        d["first_name"].strip(),
        (d.get("middle_name") or "").strip(),
        d["last_name"].strip(),
        d["date_of_birth"],
        d["gender"],
        d["street"].strip(),
        d["district"].strip(),
        d["city"].strip(),
        clean_str(d.get("postal_code")),
        nid.strip(),
    ))


def sync_person_phones(cur, nid, phones_raw):
    clean_nid = nid.strip()
    cur.execute("DELETE FROM person_phone WHERE TRIM(national_id)=%s;", (clean_nid,))
    if phones_raw:
        for ph in [x.strip() for x in str(phones_raw).split(",") if x.strip()]:
            cur.execute(
                "INSERT INTO person_phone (national_id, phone_number) VALUES (%s, %s) ON CONFLICT DO NOTHING;",
                (clean_nid, ph),
            )


def delete_person_base_records(cur, nids):
    if not nids:
        return
    cur.execute("DELETE FROM person_phone WHERE TRIM(national_id) = ANY(%s);", (nids,))
    cur.execute("DELETE FROM person WHERE TRIM(national_id) = ANY(%s);", (nids,))


def delete_inmate_records(cur, nids):
    """حذف جميع السجلات التابعة لقائمة من الأرقام القومية للنزلاء بأمان."""
    if not nids:
        return
    cur.execute("DELETE FROM visit_log WHERE TRIM(inmate_nid) = ANY(%s);", (nids,))
    cur.execute("DELETE FROM inmate_case WHERE TRIM(inmate_nid) = ANY(%s);", (nids,))
    cur.execute(
        "DELETE FROM inmate_conflict WHERE TRIM(inmate_a_nid) = ANY(%s) OR TRIM(inmate_b_nid) = ANY(%s);",
        (nids, nids),
    )
    cur.execute("DELETE FROM cell_assignment WHERE TRIM(inmate_nid) = ANY(%s);", (nids,))
    cur.execute("DELETE FROM inmate WHERE TRIM(national_id) = ANY(%s);", (nids,))
    delete_person_base_records(cur, nids)


# ============================================================================
# مولّد ملفات XLSX حقيقي ومقسم للخلايا ومتوافق مع Excel العربي
# ============================================================================
def _col_letter(idx):
    letters = ""
    n = idx + 1
    while n > 0:
        n, rem = divmod(n - 1, 26)
        letters = chr(65 + rem) + letters
    return letters


def build_xlsx_bytes(sheet_title, headers, rows):
    forbidden = set(r"[]:*?/\\")
    safe_sheet = "".join(ch for ch in (sheet_title or "Sheet1") if ch not in forbidden)[:31] or "Sheet1"

    content_types = Element("Types", xmlns="http://schemas.openxmlformats.org/package/2006/content-types")
    SubElement(content_types, "Default", Extension="rels", ContentType="application/vnd.openxmlformats-package.relationships+xml")
    SubElement(content_types, "Default", Extension="xml", ContentType="application/xml")
    SubElement(
        content_types,
        "Override",
        PartName="/xl/workbook.xml",
        ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml",
    )
    SubElement(
        content_types,
        "Override",
        PartName="/xl/worksheets/sheet1.xml",
        ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml",
    )
    SubElement(
        content_types,
        "Override",
        PartName="/xl/styles.xml",
        ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml",
    )

    rels = Element("Relationships", xmlns="http://schemas.openxmlformats.org/package/2006/relationships")
    SubElement(
        rels,
        "Relationship",
        Id="rId1",
        Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument",
        Target="xl/workbook.xml",
    )

    wb = Element(
        "workbook",
        xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main",
        **{"xmlns:r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships"},
    )
    sheets = SubElement(wb, "sheets")
    SubElement(sheets, "sheet", name=safe_sheet, sheetId="1", **{"r:id": "rId1"})

    wb_rels = Element("Relationships", xmlns="http://schemas.openxmlformats.org/package/2006/relationships")
    SubElement(
        wb_rels,
        "Relationship",
        Id="rId1",
        Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet",
        Target="worksheets/sheet1.xml",
    )
    SubElement(
        wb_rels,
        "Relationship",
        Id="rId2",
        Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles",
        Target="styles.xml",
    )

    styles = Element("styleSheet", xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main")
    fonts = SubElement(styles, "fonts", count="2")
    f0 = SubElement(fonts, "font")
    SubElement(f0, "sz", val="11")
    SubElement(f0, "name", val="Tahoma")

    f1 = SubElement(fonts, "font")
    SubElement(f1, "b")
    SubElement(f1, "sz", val="11")
    SubElement(f1, "color", rgb="FFFFFFFF")
    SubElement(f1, "name", val="Tahoma")

    fills = SubElement(styles, "fills", count="3")
    fl0 = SubElement(fills, "fill")
    SubElement(fl0, "patternFill", patternType="none")

    fl1 = SubElement(fills, "fill")
    SubElement(fl1, "patternFill", patternType="gray125")

    fl2 = SubElement(fills, "fill")
    pf2 = SubElement(fl2, "patternFill", patternType="solid")
    SubElement(pf2, "fgColor", rgb="FF4C1D95")
    SubElement(pf2, "bgColor", indexed="64")

    borders = SubElement(styles, "borders", count="2")
    SubElement(borders, "border")
    b1 = SubElement(borders, "border")
    for side in ("left", "right", "top", "bottom"):
        b_side = SubElement(b1, side, style="thin")
        SubElement(b_side, "color", rgb="FFCBD5E1")

    cell_xfs = SubElement(styles, "cellXfs", count="2")
    xf0 = SubElement(cell_xfs, "xf", numFmtId="0", fontId="0", fillId="0", borderId="1", applyBorder="1", applyAlignment="1")
    SubElement(xf0, "alignment", horizontal="right", vertical="center", wrapText="1")

    xf1 = SubElement(cell_xfs, "xf", numFmtId="0", fontId="1", fillId="2", borderId="1", applyFont="1", applyFill="1", applyBorder="1", applyAlignment="1")
    SubElement(xf1, "alignment", horizontal="right", vertical="center", wrapText="1")

    ws = Element("worksheet", xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main")
    sheet_views = SubElement(ws, "sheetViews")
    SubElement(sheet_views, "sheetView", workbookViewId="0", rightToLeft="1")

    cols = SubElement(ws, "cols")
    for idx in range(max(len(headers), 1)):
        max_chars = len(str(headers[idx])) if idx < len(headers) else 12
        for r in rows:
            if idx < len(r):
                max_chars = max(max_chars, len(str(r[idx] or "")))
        width = min(max(max_chars + 5, 16), 55)
        SubElement(cols, "col", min=str(idx + 1), max=str(idx + 1), width=str(width), customWidth="1")

    sheet_data = SubElement(ws, "sheetData")

    def append_row(row_idx, values, is_header=False):
        row_attrs = {"r": str(row_idx), "ht": "24", "customHeight": "1"} if is_header else {"r": str(row_idx)}
        row_el = SubElement(sheet_data, "row", **row_attrs)
        for c_idx, val in enumerate(values):
            ref = f"{_col_letter(c_idx)}{row_idx}"
            text_val = "" if val is None else str(val)
            cell_el = SubElement(row_el, "c", r=ref, t="inlineStr", s="1" if is_header else "0")
            is_el = SubElement(cell_el, "is")
            t_el = SubElement(is_el, "t")
            t_el.text = text_val

    append_row(1, headers, is_header=True)
    for r_offset, r_vals in enumerate(rows):
        append_row(r_offset + 2, r_vals, is_header=False)

    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", tostring(content_types, encoding="utf-8", xml_declaration=True))
        zf.writestr("_rels/.rels", tostring(rels, encoding="utf-8", xml_declaration=True))
        zf.writestr("xl/workbook.xml", tostring(wb, encoding="utf-8", xml_declaration=True))
        zf.writestr("xl/_rels/workbook.xml.rels", tostring(wb_rels, encoding="utf-8", xml_declaration=True))
        zf.writestr("xl/styles.xml", tostring(styles, encoding="utf-8", xml_declaration=True))
        zf.writestr("xl/worksheets/sheet1.xml", tostring(ws, encoding="utf-8", xml_declaration=True))
    out.seek(0)
    return out


# ============================================================================
# محرك الاستعلام الديناميكي المخطط بالرسم البياني للعلاقات (Relational Join Graph)
# ============================================================================
QUERY_ENTITIES = [
    {"key": "inmate", "label": "النزلاء (inmate)"},
    {"key": "person", "label": "البيانات الشخصية (person)"},
    {"key": "cell_assignment", "label": "التسكين والنقل (cell_assignment)"},
    {"key": "cell", "label": "الزنازين (cell)"},
    {"key": "wing", "label": "العنابر (wing)"},
    {"key": "prison", "label": "السجون (prison)"},
    {"key": "officer", "label": "الضباط والمأمورون (officer)"},
    {"key": "criminal_case", "label": "القضايا الجنائية (criminal_case)"},
    {"key": "inmate_case", "label": "ربط النزلاء بالقضايا (inmate_case)"},
    {"key": "visitor", "label": "الزوار (visitor)"},
    {"key": "visit_log", "label": "سجل الزيارات (visit_log)"},
    {"key": "inmate_conflict", "label": "الخصومات الأمنية (inmate_conflict)"},
    {"key": "audit_log", "label": "سجل التدقيق (audit_log)"},
]

QUERY_CATALOG = [
    {"key": "inmate_national_id", "entity": "inmate", "label": "الرقم القومي للنزيل", "type": "text", "expr": "TRIM(i.national_id)"},
    {"key": "inmate_code", "entity": "inmate", "label": "كود النزيل", "type": "text", "expr": "i.inmate_code"},
    {"key": "inmate_danger_level", "entity": "inmate", "label": "درجة الخطورة (1-5)", "type": "number", "expr": "i.danger_level"},
    {"key": "inmate_blood_type", "entity": "inmate", "label": "فصيلة الدم", "type": "select",
     "options": ["O+", "O-", "A+", "A-", "B+", "B-", "AB+", "AB-"], "expr": "i.blood_type"},
    {"key": "inmate_medical_notes", "entity": "inmate", "label": "الملاحظات الطبية", "type": "text", "expr": "i.medical_notes"},
    {"key": "inmate_current_status", "entity": "inmate", "label": "حالة النزيل", "type": "select",
     "options": ["Active", "Released", "Transferred", "Deceased"], "expr": "i.current_status"},

    {"key": "person_national_id", "entity": "person", "label": "الرقم القومي (الشخص)", "type": "text", "expr": "TRIM(p.national_id)"},
    {"key": "person_first_name", "entity": "person", "label": "الاسم الأول", "type": "text", "expr": "p.first_name"},
    {"key": "person_middle_name", "entity": "person", "label": "الاسم الأوسط", "type": "text", "expr": "p.middle_name"},
    {"key": "person_last_name", "entity": "person", "label": "الاسم الأخير", "type": "text", "expr": "p.last_name"},
    {"key": "person_full_name", "entity": "person", "label": "الاسم الكامل", "type": "text", "expr": "CONCAT_WS(' ', p.first_name, NULLIF(p.middle_name, ''), p.last_name)"},
    {"key": "person_dob", "entity": "person", "label": "تاريخ الميلاد", "type": "date", "expr": "p.date_of_birth"},
    {"key": "person_age", "entity": "person", "label": "العمر المحسوب (سنة)", "type": "number", "expr": "EXTRACT(YEAR FROM AGE(CURRENT_DATE, p.date_of_birth))::INT"},
    {"key": "person_gender", "entity": "person", "label": "النوع", "type": "select",
     "options": ["Male", "Female"], "expr": "p.gender"},
    {"key": "person_street", "entity": "person", "label": "الشارع", "type": "text", "expr": "p.street"},
    {"key": "person_district", "entity": "person", "label": "الحي / المركز", "type": "text", "expr": "p.district"},
    {"key": "person_city", "entity": "person", "label": "المدينة / المحافظة", "type": "text", "expr": "p.city"},
    {"key": "person_postal_code", "entity": "person", "label": "الرمز البريدي", "type": "text", "expr": "p.postal_code"},
    {"key": "person_type", "entity": "person", "label": "تصنيف الشخص (I/O/V)", "type": "select",
     "options": ["I", "O", "V"], "expr": "p.person_type"},

    {"key": "ca_assignment_id", "entity": "cell_assignment", "label": "رقم حركة التسكين", "type": "number", "expr": "ca.assignment_id"},
    {"key": "ca_inmate_nid", "entity": "cell_assignment", "label": "الرقم القومي في التسكين", "type": "text", "expr": "TRIM(ca.inmate_nid)"},
    {"key": "ca_prison_id", "entity": "cell_assignment", "label": "رقم السجن في التسكين", "type": "number", "expr": "ca.prison_id"},
    {"key": "ca_wing_number", "entity": "cell_assignment", "label": "رقم العنبر في التسكين", "type": "text", "expr": "ca.wing_number"},
    {"key": "ca_cell_number", "entity": "cell_assignment", "label": "رقم الزنزانة في التسكين", "type": "text", "expr": "ca.cell_number"},
    {"key": "ca_start_date", "entity": "cell_assignment", "label": "تاريخ بدء الإقامة", "type": "date", "expr": "ca.start_date"},
    {"key": "ca_end_date", "entity": "cell_assignment", "label": "تاريخ نهاية الإقامة", "type": "date", "expr": "ca.end_date"},
    {"key": "ca_transfer_reason", "entity": "cell_assignment", "label": "سبب التسكين أو النقل", "type": "text", "expr": "ca.transfer_reason"},

    {"key": "cell_prison_id", "entity": "cell", "label": "معرّف السجن للزنزانة", "type": "number", "expr": "c.prison_id"},
    {"key": "cell_wing_number", "entity": "cell", "label": "رقم عنبر الزنزانة", "type": "text", "expr": "c.wing_number"},
    {"key": "cell_number", "entity": "cell", "label": "رقم الزنزانة", "type": "text", "expr": "c.cell_number"},
    {"key": "cell_type", "entity": "cell", "label": "نوع الزنزانة", "type": "select",
     "options": ["Shared", "Solitary"], "expr": "c.cell_type"},
    {"key": "cell_max_capacity", "entity": "cell", "label": "السعة القصوى للزنزانة", "type": "number", "expr": "c.max_capacity"},
    {"key": "cell_status", "entity": "cell", "label": "حالة الزنزانة", "type": "select",
     "options": ["Available", "Full", "Maintenance"], "expr": "c.cell_status"},

    {"key": "wing_prison_id", "entity": "wing", "label": "معرّف السجن للعنبر", "type": "number", "expr": "w.prison_id"},
    {"key": "wing_number", "entity": "wing", "label": "رقم العنبر", "type": "text", "expr": "w.wing_number"},
    {"key": "wing_name", "entity": "wing", "label": "اسم العنبر", "type": "text", "expr": "w.wing_name"},
    {"key": "wing_specialization", "entity": "wing", "label": "تخصص العنبر", "type": "select",
     "options": ["Criminal", "High_Security", "Medical", "Juvenile"], "expr": "w.specialization"},
    {"key": "wing_floor_count", "entity": "wing", "label": "عدد طوابق العنبر", "type": "number", "expr": "w.floor_count"},

    {"key": "prison_id", "entity": "prison", "label": "رقم السجن", "type": "number", "expr": "pr.prison_id"},
    {"key": "prison_name", "entity": "prison", "label": "اسم السجن", "type": "text", "expr": "pr.prison_name"},
    {"key": "prison_street", "entity": "prison", "label": "شارع السجن", "type": "text", "expr": "pr.street"},
    {"key": "prison_district", "entity": "prison", "label": "حي السجن", "type": "text", "expr": "pr.district"},
    {"key": "prison_city", "entity": "prison", "label": "مدينة السجن", "type": "text", "expr": "pr.city"},
    {"key": "prison_postal_code", "entity": "prison", "label": "الرمز البريدي للسجن", "type": "text", "expr": "pr.postal_code"},
    {"key": "prison_security_class", "entity": "prison", "label": "التصنيف الأمني للسجن", "type": "select",
     "options": ["Supermax", "High", "Medium", "Low"], "expr": "pr.security_class"},
    {"key": "prison_total_capacity", "entity": "prison", "label": "السعة الكلية للسجن", "type": "number", "expr": "pr.total_capacity"},
    {"key": "prison_manager_nid", "entity": "prison", "label": "الرقم القومي للمأمور", "type": "text", "expr": "TRIM(pr.manager_nid)"},
    {"key": "prison_assigned_date", "entity": "prison", "label": "تاريخ تكليف المأمور", "type": "date", "expr": "pr.assigned_date"},

    {"key": "officer_national_id", "entity": "officer", "label": "الرقم القومي للضابط", "type": "text", "expr": "TRIM(o.national_id)"},
    {"key": "officer_badge_number", "entity": "officer", "label": "رقم شارة الضابط", "type": "text", "expr": "o.badge_number"},
    {"key": "officer_military_rank", "entity": "officer", "label": "الرتبة العسكرية", "type": "text", "expr": "o.military_rank"},
    {"key": "officer_shift", "entity": "officer", "label": "وردية الضابط", "type": "select",
     "options": ["Morning", "Evening", "Night"], "expr": "o.shift"},
    {"key": "officer_hire_date", "entity": "officer", "label": "تاريخ تعيين الضابط", "type": "date", "expr": "o.hire_date"},
    {"key": "officer_salary", "entity": "officer", "label": "راتب الضابط", "type": "number", "expr": "o.salary::FLOAT"},
    {"key": "officer_prison_id", "entity": "officer", "label": "رقم سجن الضابط", "type": "number", "expr": "o.prison_id"},

    {"key": "case_number", "entity": "criminal_case", "label": "رقم القضية", "type": "text", "expr": "cc.case_number"},
    {"key": "case_crime_type", "entity": "criminal_case", "label": "نوع الجريمة / التهمة", "type": "text", "expr": "cc.crime_type"},
    {"key": "case_court_name", "entity": "criminal_case", "label": "اسم المحكمة", "type": "text", "expr": "cc.court_name"},
    {"key": "case_verdict_date", "entity": "criminal_case", "label": "تاريخ الحكم", "type": "date", "expr": "cc.verdict_date"},
    {"key": "case_sentence_months", "entity": "criminal_case", "label": "مدة الحكم (بالشهور)", "type": "number", "expr": "cc.sentence_months"},
    {"key": "case_admission_date", "entity": "criminal_case", "label": "تاريخ التنفيذ", "type": "date", "expr": "cc.admission_date"},
    {"key": "case_expected_release", "entity": "criminal_case", "label": "تاريخ الإفراج المتوقع", "type": "date", "expr": "cc.expected_release"},

    {"key": "ic_inmate_nid", "entity": "inmate_case", "label": "الرقم القومي في ربط القضية", "type": "text", "expr": "TRIM(ic.inmate_nid)"},
    {"key": "ic_case_number", "entity": "inmate_case", "label": "رقم القضية في الربط", "type": "text", "expr": "ic.case_number"},
    {"key": "ic_role_in_crime", "entity": "inmate_case", "label": "الدور في الجريمة", "type": "text", "expr": "ic.role_in_crime"},

    {"key": "visitor_national_id", "entity": "visitor", "label": "الرقم القومي للزائر", "type": "text", "expr": "TRIM(v.national_id)"},
    {"key": "visitor_clearance_status", "entity": "visitor", "label": "حالة التصريح الأمني للزائر", "type": "select",
     "options": ["Cleared", "Pending", "Blacklisted"], "expr": "v.clearance_status"},
    {"key": "visitor_last_check_date", "entity": "visitor", "label": "تاريخ آخر فحص أمني", "type": "date", "expr": "v.last_check_date"},

    {"key": "visit_id", "entity": "visit_log", "label": "رقم الزيارة", "type": "number", "expr": "vl.visit_id"},
    {"key": "visit_visitor_nid", "entity": "visit_log", "label": "الرقم القومي للزائر في الزيارة", "type": "text", "expr": "TRIM(vl.visitor_nid)"},
    {"key": "visit_inmate_nid", "entity": "visit_log", "label": "الرقم القومي للنزيل في الزيارة", "type": "text", "expr": "TRIM(vl.inmate_nid)"},
    {"key": "visit_officer_nid", "entity": "visit_log", "label": "الرقم القومي للضابط في الزيارة", "type": "text", "expr": "TRIM(vl.officer_nid)"},
    {"key": "visit_date", "entity": "visit_log", "label": "تاريخ الزيارة", "type": "date", "expr": "vl.visit_date"},
    {"key": "visit_start_time", "entity": "visit_log", "label": "وقت بدء الزيارة", "type": "time", "expr": "vl.start_time"},
    {"key": "visit_duration_minutes", "entity": "visit_log", "label": "مدة الزيارة (دقيقة)", "type": "number", "expr": "vl.duration_minutes"},
    {"key": "visit_relation", "entity": "visit_log", "label": "صلة القرابة بالنزيل", "type": "text", "expr": "vl.relation_to_inmate"},
    {"key": "visit_status", "entity": "visit_log", "label": "حالة الزيارة", "type": "select",
     "options": ["Approved", "Completed", "Rejected", "Cancelled"], "expr": "vl.visit_status"},
    {"key": "visit_rejection_reason", "entity": "visit_log", "label": "سبب الرفض", "type": "text", "expr": "vl.rejection_reason"},

    {"key": "conflict_a_nid", "entity": "inmate_conflict", "label": "الرقم القومي للنزيل الأول", "type": "text", "expr": "TRIM(icf.inmate_a_nid)"},
    {"key": "conflict_b_nid", "entity": "inmate_conflict", "label": "الرقم القومي للنزيل الثاني", "type": "text", "expr": "TRIM(icf.inmate_b_nid)"},
    {"key": "conflict_severity", "entity": "inmate_conflict", "label": "درجة خطورة الخصومة", "type": "select",
     "options": ["Critical", "High", "Medium", "Low"], "expr": "icf.severity"},
    {"key": "conflict_reason", "entity": "inmate_conflict", "label": "سبب الخصومة", "type": "text", "expr": "icf.conflict_reason"},
    {"key": "conflict_reported_date", "entity": "inmate_conflict", "label": "تاريخ بلاغ الخصومة", "type": "date", "expr": "icf.reported_date"},

    {"key": "audit_log_id", "entity": "audit_log", "label": "رقم سجل التدقيق", "type": "number", "expr": "al.log_id"},
    {"key": "audit_table_name", "entity": "audit_log", "label": "اسم الجدول المراقب", "type": "text", "expr": "al.table_name"},
    {"key": "audit_operation_type", "entity": "audit_log", "label": "نوع العملية", "type": "select",
     "options": ["INSERT", "UPDATE", "DELETE", "CHECKOUT", "STATUS_CHANGE"], "expr": "al.operation_type"},
    {"key": "audit_record_id", "entity": "audit_log", "label": "معرّف السجل", "type": "text", "expr": "al.record_id"},
    {"key": "audit_action_details", "entity": "audit_log", "label": "تفاصيل العملية", "type": "text", "expr": "al.action_details"},
    {"key": "audit_performed_by", "entity": "audit_log", "label": "المنفّذ", "type": "text", "expr": "al.performed_by"},
    {"key": "audit_action_timestamp", "entity": "audit_log", "label": "توقيت العملية", "type": "date", "expr": "al.action_timestamp::DATE"},
]

CATALOG_BY_KEY = {item["key"]: item for item in QUERY_CATALOG}
ENTITY_LABELS = {e["key"]: e["label"] for e in QUERY_ENTITIES}

ENTITY_TABLE_SQL = {
    "inmate": "inmate i",
    "person": "person p",
    "cell_assignment": "cell_assignment ca",
    "cell": "cell c",
    "wing": "wing w",
    "prison": "prison pr",
    "officer": "officer o",
    "criminal_case": "criminal_case cc",
    "inmate_case": "inmate_case ic",
    "visitor": "visitor v",
    "visit_log": "visit_log vl",
    "inmate_conflict": "inmate_conflict icf",
    "audit_log": "audit_log al",
}

SCHEMA_EDGES = {
    ("inmate", "person"): "TRIM(i.national_id) = TRIM(p.national_id)",
    ("person", "inmate"): "TRIM(p.national_id) = TRIM(i.national_id)",

    ("officer", "person"): "TRIM(o.national_id) = TRIM(p.national_id)",
    ("person", "officer"): "TRIM(p.national_id) = TRIM(o.national_id)",

    ("visitor", "person"): "TRIM(v.national_id) = TRIM(p.national_id)",
    ("person", "visitor"): "TRIM(p.national_id) = TRIM(v.national_id)",

    ("inmate", "cell_assignment"): "TRIM(i.national_id) = TRIM(ca.inmate_nid)",
    ("cell_assignment", "inmate"): "TRIM(ca.inmate_nid) = TRIM(i.national_id)",

    ("cell_assignment", "cell"): "ca.prison_id = c.prison_id AND ca.wing_number = c.wing_number AND ca.cell_number = c.cell_number",
    ("cell", "cell_assignment"): "c.prison_id = ca.prison_id AND c.wing_number = ca.wing_number AND c.cell_number = ca.cell_number",

    ("cell", "wing"): "c.prison_id = w.prison_id AND c.wing_number = w.wing_number",
    ("wing", "cell"): "w.prison_id = c.prison_id AND w.wing_number = c.wing_number",

    ("wing", "prison"): "w.prison_id = pr.prison_id",
    ("prison", "wing"): "pr.prison_id = w.prison_id",

    ("officer", "prison"): "o.prison_id = pr.prison_id",
    ("prison", "officer"): "pr.prison_id = o.prison_id",

    ("inmate", "inmate_case"): "TRIM(i.national_id) = TRIM(ic.inmate_nid)",
    ("inmate_case", "inmate"): "TRIM(ic.inmate_nid) = TRIM(i.national_id)",

    ("inmate_case", "criminal_case"): "ic.case_number = cc.case_number",
    ("criminal_case", "inmate_case"): "cc.case_number = ic.case_number",

    ("inmate", "inmate_conflict"): "(TRIM(i.national_id) = TRIM(icf.inmate_a_nid) OR TRIM(i.national_id) = TRIM(icf.inmate_b_nid))",
    ("inmate_conflict", "inmate"): "(TRIM(icf.inmate_a_nid) = TRIM(i.national_id) OR TRIM(icf.inmate_b_nid) = TRIM(i.national_id))",

    ("visit_log", "inmate"): "TRIM(vl.inmate_nid) = TRIM(i.national_id)",
    ("inmate", "visit_log"): "TRIM(i.national_id) = TRIM(vl.inmate_nid)",

    ("visit_log", "visitor"): "TRIM(vl.visitor_nid) = TRIM(v.national_id)",
    ("visitor", "visit_log"): "TRIM(v.national_id) = TRIM(vl.visitor_nid)",

    ("visit_log", "officer"): "TRIM(vl.officer_nid) = TRIM(o.national_id)",
    ("officer", "visit_log"): "TRIM(o.national_id) = TRIM(vl.officer_nid)",

    ("audit_log", "person"): "TRIM(al.record_id) = TRIM(p.national_id)",
    ("person", "audit_log"): "TRIM(p.national_id) = TRIM(al.record_id)",

    ("audit_log", "inmate"): "(TRIM(al.record_id) = TRIM(i.national_id) OR al.record_id = i.inmate_code)",
    ("inmate", "audit_log"): "(al.record_id = TRIM(i.national_id) OR al.record_id = i.inmate_code)",

    ("audit_log", "officer"): "(TRIM(al.record_id) = TRIM(o.national_id) OR al.record_id = o.badge_number)",
    ("officer", "audit_log"): "(al.record_id = TRIM(o.national_id) OR al.record_id = o.badge_number)",
}

ADJACENCY = {}
for (_u, _v) in SCHEMA_EDGES:
    ADJACENCY.setdefault(_u, []).append(_v)


def _find_join_path(start_entity, target_entity):
    if start_entity == target_entity:
        return [start_entity]
    queue = deque([[start_entity]])
    visited = {start_entity}
    while queue:
        path = queue.popleft()
        curr = path[-1]
        for nxt in ADJACENCY.get(curr, []):
            if nxt in visited:
                continue
            new_path = path + [nxt]
            if nxt == target_entity:
                return new_path
            visited.add(nxt)
            queue.append(new_path)
    return None


def _build_dynamic_from_and_joins(ordered_entities):
    """بناء جملة FROM و LEFT JOIN باستخدام أقصر مسار ربط بين الجدول المحوري وباقي الكيانات المطلوبة."""
    if not ordered_entities:
        return "FROM inmate i"

    priority_anchors = [
        "visit_log", "cell_assignment", "inmate", "officer", "visitor",
        "criminal_case", "cell", "wing", "prison", "inmate_conflict",
        "inmate_case", "audit_log", "person"
    ]
    anchor = ordered_entities[0]
    for cand in priority_anchors:
        if cand in ordered_entities:
            anchor = cand
            break

    joined = [anchor]
    joins_sql = [f"FROM {ENTITY_TABLE_SQL[anchor]}"]

    for target in ordered_entities:
        if target in joined:
            continue
        best_path = None
        for src in joined:
            p = _find_join_path(src, target)
            if p and (best_path is None or len(p) < len(best_path)):
                best_path = p

        if best_path:
            for idx in range(len(best_path) - 1):
                u = best_path[idx]
                v = best_path[idx + 1]
                if v not in joined:
                    cond = SCHEMA_EDGES[(u, v)]
                    joins_sql.append(f"LEFT JOIN {ENTITY_TABLE_SQL[v]} ON {cond}")
                    joined.append(v)
        else:
            joins_sql.append(f"LEFT JOIN {ENTITY_TABLE_SQL[target]} ON 1=1")
            joined.append(target)

    return "\n".join(joins_sql)


def _build_query_sql(payload):
    """بناء استعلام SQL ديناميكي آمن يضم فقط الجداول المرتبطة بالأعمدة والشروط المختارة."""
    requested_cols = payload.get("columns")
    if not isinstance(requested_cols, list) or not requested_cols:
        raise ValueError("يجب اختيار عمود واحد على الأقل لعرضه في النتيجة.")

    chosen_items = [CATALOG_BY_KEY[c] for c in requested_cols if c in CATALOG_BY_KEY]
    if not chosen_items:
        raise ValueError("الأعمدة المختارة غير صالحة.")

    match_mode = "OR" if str(payload.get("match_mode", "ALL")).upper() == "ANY" else "AND"
    raw_filters = payload.get("filters") or []

    ordered_entities = []
    for item in chosen_items:
        if item["entity"] not in ordered_entities:
            ordered_entities.append(item["entity"])
    for flt in raw_filters:
        f_key = flt.get("field")
        if f_key in CATALOG_BY_KEY:
            ent = CATALOG_BY_KEY[f_key]["entity"]
            if ent not in ordered_entities:
                ordered_entities.append(ent)

    select_parts = []
    alias_to_header = {}
    for idx, item in enumerate(chosen_items):
        alias = f"col_{idx}"
        short_ent = ENTITY_LABELS.get(item["entity"], item["entity"]).split(" (")[0]
        header = f"{item['label']} ({short_ent})"
        if header in alias_to_header.values():
            header = f"{item['label']} — {ENTITY_LABELS.get(item['entity'], item['entity'])}"
        select_parts.append(f'{item["expr"]} AS "{alias}"')
        alias_to_header[alias] = header

    order_parts = [f'"{alias}" ASC NULLS LAST' for alias in alias_to_header.keys()]
    order_by_sql = ", ".join(order_parts) if order_parts else '"col_0" ASC NULLS LAST'

    clauses = []
    params = []

    for flt in raw_filters:
        f_key = flt.get("field")
        if f_key not in CATALOG_BY_KEY:
            continue
        f_item = CATALOG_BY_KEY[f_key]
        f_type = f_item["type"]
        op = flt.get("op", "contains")
        val = flt.get("value")
        val_to = flt.get("value_to")
        col_ref = f"({f_item['expr']})"

        if op == "is_null":
            clauses.append(f"({col_ref} IS NULL OR TRIM({col_ref}::TEXT) = '')")
            continue
        if op == "is_not_null":
            clauses.append(f"({col_ref} IS NOT NULL AND TRIM({col_ref}::TEXT) <> '')")
            continue

        if f_type == "number":
            s_val = clean_str(val)
            if s_val is None:
                continue
            try:
                num_val = float(s_val)
            except ValueError:
                raise ValueError(f"القيمة المدخلة للحقل ({f_item['label']}) يجب أن تكون رقماً صحيحاً.")
            if op == "between":
                s_to = clean_str(val_to)
                if s_to is not None:
                    try:
                        num_to = float(s_to)
                    except ValueError:
                        raise ValueError(f"القيمة الثانية للحقل ({f_item['label']}) يجب أن تكون رقماً صحيحاً.")
                    clauses.append(f"({col_ref} IS NOT NULL AND {col_ref}::NUMERIC BETWEEN %s AND %s)")
                    params.extend([num_val, num_to])
            elif op in ("=", "!=", ">", ">=", "<", "<="):
                clauses.append(f"({col_ref} IS NOT NULL AND {col_ref}::NUMERIC {op} %s)")
                params.append(num_val)

        elif f_type == "date":
            s_val = clean_str(val)
            if op == "between":
                s_to = clean_str(val_to)
                if s_val and s_to:
                    clauses.append(f"({col_ref} IS NOT NULL AND {col_ref}::DATE BETWEEN %s::DATE AND %s::DATE)")
                    params.extend([s_val, s_to])
            else:
                if s_val is None:
                    continue
                if op in ("=", "!=", ">", ">=", "<", "<="):
                    clauses.append(f"({col_ref} IS NOT NULL AND {col_ref}::DATE {op} %s::DATE)")
                    params.append(s_val)

        elif f_type == "time":
            s_val = clean_str(val)
            if op == "between":
                s_to = clean_str(val_to)
                if s_val and s_to:
                    clauses.append(f"({col_ref} IS NOT NULL AND {col_ref}::TIME BETWEEN %s::TIME AND %s::TIME)")
                    params.extend([s_val, s_to])
            else:
                if s_val is None:
                    continue
                if op in ("=", "!=", ">", ">=", "<", "<="):
                    clauses.append(f"({col_ref} IS NOT NULL AND {col_ref}::TIME {op} %s::TIME)")
                    params.append(s_val)

        elif f_type == "select":
            s_val = clean_str(val)
            if s_val is None:
                continue
            if op == "=":
                clauses.append(f"(LOWER(TRIM(COALESCE({col_ref}::TEXT, ''))) = LOWER(%s))")
                params.append(s_val)
            elif op == "!=":
                clauses.append(f"(LOWER(TRIM(COALESCE({col_ref}::TEXT, ''))) <> LOWER(%s))")
                params.append(s_val)
            elif op == "contains":
                clauses.append(f"(COALESCE({col_ref}::TEXT, '') ILIKE %s)")
                params.append(f"%{s_val}%")

        else:
            s_val = clean_str(val)
            if s_val is None:
                continue
            if op == "contains":
                clauses.append(f"(COALESCE({col_ref}::TEXT, '') ILIKE %s)")
                params.append(f"%{s_val}%")
            elif op == "not_contains":
                clauses.append(f"(COALESCE({col_ref}::TEXT, '') NOT ILIKE %s)")
                params.append(f"%{s_val}%")
            elif op == "starts_with":
                clauses.append(f"(TRIM(COALESCE({col_ref}::TEXT, '')) ILIKE %s)")
                params.append(f"{s_val}%")
            elif op == "ends_with":
                clauses.append(f"(TRIM(COALESCE({col_ref}::TEXT, '')) ILIKE %s)")
                params.append(f"%{s_val}")
            elif op == "exact":
                clauses.append(f"(TRIM(COALESCE({col_ref}::TEXT, '')) = %s)")
                params.append(s_val)
            elif op == "not_exact":
                clauses.append(f"(TRIM(COALESCE({col_ref}::TEXT, '')) <> %s)")
                params.append(s_val)

    where_sql = f"\nWHERE ({f' {match_mode} '.join(clauses)})" if clauses else ""
    from_join_sql = _build_dynamic_from_and_joins(ordered_entities)

    try:
        limit_val = int(payload.get("limit") or 250)
    except (ValueError, TypeError):
        limit_val = 250
    limit_val = max(1, min(limit_val, 1000))

    sql = f"""SELECT DISTINCT {', '.join(select_parts)}
{from_join_sql}{where_sql}
ORDER BY {order_by_sql}
LIMIT %s;"""
    params.append(limit_val)
    return sql, params, alias_to_header


@app.route("/api/query", methods=["POST"])
def run_advanced_query():
    payload = request.get_json(silent=True) or {}
    conn = get_db()
    cur = conn.cursor()
    try:
        sql, params, alias_to_header = _build_query_sql(payload)
        cur.execute(sql, params)
        raw_rows = cur.fetchall()
        headers = list(alias_to_header.values())
        formatted_rows = []
        for r in raw_rows:
            row_obj = {}
            for alias, header in alias_to_header.items():
                row_obj[header] = r.get(alias)
            formatted_rows.append(row_obj)
        return jsonify({
            "success": True,
            "columns": headers,
            "rows": formatted_rows,
            "count": len(formatted_rows),
        })
    except ValueError as ve:
        return jsonify({"success": False, "message": str(ve)}), 400
    except psycopg2.Error as e:
        return jsonify({"success": False, "message": parse_pg_error(e)}), 400
    finally:
        cur.close()
        conn.close()


@app.route("/api/query/export", methods=["POST"])
def export_advanced_query():
    payload = request.get_json(silent=True) or {}
    conn = get_db()
    cur = conn.cursor()
    try:
        sql, params, alias_to_header = _build_query_sql(payload)
        cur.execute(sql, params)
        raw_rows = cur.fetchall()
        headers = list(alias_to_header.values()) or ["النتيجة"]
        excel_rows = [[r.get(alias) for alias in alias_to_header.keys()] for r in raw_rows]
        buf = build_xlsx_bytes("نتائج الاستعلام", headers, excel_rows)
        return send_file(
            buf,
            as_attachment=True,
            download_name="advanced_query_results.xlsx",
            mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )
    except ValueError as ve:
        return jsonify({"success": False, "message": str(ve)}), 400
    except psycopg2.Error as e:
        return jsonify({"success": False, "message": parse_pg_error(e)}), 400
    finally:
        cur.close()
        conn.close()


@app.route("/")
def index():
    return render_template("index.html")


def _build_query_schema_payload():
    grouped = []
    for ent in QUERY_ENTITIES:
        ent_cols = [
            {
                "key": item["key"],
                "entity": item["entity"],
                "label": item["label"],
                "type": item["type"],
                "options": item.get("options", []),
            }
            for item in QUERY_CATALOG
            if item["entity"] == ent["key"]
        ]
        grouped.append({
            "entity": ent["key"],
            "label": ent["label"],
            "columns": ent_cols,
        })
    return {"entities": grouped}


def get_list_rows(cur, list_key):
    if list_key == "facilities":
        cur.execute("""
            SELECT prison_id, prison_name, city, security_class,
                   total_wings::INT, total_cells::INT,
                   configured_cell_beds::INT, current_inmates::INT,
                   occupancy_percentage::FLOAT AS occupancy_percentage
            FROM vw_facility_occupancy
            ORDER BY prison_id;
        """)
        return cur.fetchall()

    if list_key == "prisons":
        cur.execute("""
            SELECT pr.prison_id, pr.prison_name, pr.street, pr.district, pr.city, pr.postal_code,
                   pr.security_class, pr.total_capacity, TRIM(pr.manager_nid) AS manager_nid,
                   TO_CHAR(pr.assigned_date, 'YYYY-MM-DD') AS assigned_date,
                   CONCAT_WS(' ', p.first_name, p.last_name) AS manager_name,
                   o.badge_number AS manager_badge
            FROM prison pr
            LEFT JOIN officer o ON pr.manager_nid = o.national_id
            LEFT JOIN person p ON o.national_id = p.national_id
            ORDER BY pr.prison_id;
        """)
        return cur.fetchall()

    if list_key == "wings":
        cur.execute("""
            SELECT w.prison_id, w.wing_number, w.wing_name, w.specialization, w.floor_count,
                   pr.prison_name
            FROM wing w
            JOIN prison pr ON w.prison_id = pr.prison_id
            ORDER BY w.prison_id, w.wing_number;
        """)
        return cur.fetchall()

    if list_key == "cells":
        cur.execute("""
            WITH active_occ AS (
                SELECT prison_id, wing_number, cell_number, COUNT(*)::INT AS current_occupancy
                FROM cell_assignment
                WHERE end_date IS NULL
                GROUP BY prison_id, wing_number, cell_number
            )
            SELECT c.prison_id, c.wing_number, c.cell_number, c.cell_type, c.max_capacity,
                   CASE
                       WHEN c.cell_status <> 'Maintenance'
                            AND COALESCE(ao.current_occupancy, 0) >= c.max_capacity THEN 'Full'
                       ELSE c.cell_status
                   END AS cell_status,
                   pr.prison_name, w.wing_name,
                   COALESCE(ao.current_occupancy, 0)::INT AS current_occupancy
            FROM cell c
            JOIN wing w ON c.prison_id = w.prison_id AND c.wing_number = w.wing_number
            JOIN prison pr ON w.prison_id = pr.prison_id
            LEFT JOIN active_occ ao
                   ON ao.prison_id = c.prison_id
                  AND ao.wing_number = c.wing_number
                  AND ao.cell_number = c.cell_number
            ORDER BY c.prison_id, c.wing_number, c.cell_number;
        """)
        return cur.fetchall()

    if list_key == "inmates":
        cur.execute("""
            SELECT TRIM(i.national_id) AS national_id, i.inmate_code, i.danger_level,
                   i.blood_type, i.medical_notes, i.current_status,
                   p.first_name, p.middle_name, p.last_name,
                   CONCAT_WS(' ', p.first_name, NULLIF(p.middle_name, ''), p.last_name) AS full_name,
                   TO_CHAR(p.date_of_birth, 'YYYY-MM-DD') AS date_of_birth,
                   EXTRACT(YEAR FROM AGE(CURRENT_DATE, p.date_of_birth))::INT AS age,
                   p.gender, p.street, p.district, p.city, p.postal_code,
                   pr.prison_id, pr.prison_name, w.wing_number, w.wing_name,
                   c.cell_number, c.cell_type, ca.assignment_id,
                   TO_CHAR(ca.start_date, 'YYYY-MM-DD') AS cell_since,
                   COALESCE((SELECT STRING_AGG(phone_number, ', ')
                             FROM person_phone pp
                             WHERE pp.national_id = i.national_id), '') AS phones
            FROM inmate i
            JOIN person p ON i.national_id = p.national_id
            LEFT JOIN cell_assignment ca ON i.national_id = ca.inmate_nid AND ca.end_date IS NULL
            LEFT JOIN cell c ON ca.prison_id = c.prison_id AND ca.wing_number = c.wing_number AND ca.cell_number = c.cell_number
            LEFT JOIN wing w ON c.prison_id = w.prison_id AND c.wing_number = w.wing_number
            LEFT JOIN prison pr ON w.prison_id = pr.prison_id
            ORDER BY i.danger_level DESC, i.inmate_code;
        """)
        return cur.fetchall()

    if list_key == "officers":
        cur.execute("""
            SELECT TRIM(o.national_id) AS national_id, o.badge_number, o.military_rank, o.shift,
                   TO_CHAR(o.hire_date, 'YYYY-MM-DD') AS hire_date,
                   o.salary::FLOAT AS salary, o.prison_id,
                   p.first_name, p.middle_name, p.last_name,
                   CONCAT_WS(' ', p.first_name, NULLIF(p.middle_name, ''), p.last_name) AS full_name,
                   TO_CHAR(p.date_of_birth, 'YYYY-MM-DD') AS date_of_birth,
                   p.gender, p.street, p.district, p.city, p.postal_code,
                   pr.prison_name,
                   COALESCE((SELECT STRING_AGG(phone_number, ', ')
                             FROM person_phone pp
                             WHERE pp.national_id = o.national_id), '') AS phones
            FROM officer o
            JOIN person p ON o.national_id = p.national_id
            LEFT JOIN prison pr ON o.prison_id = pr.prison_id
            ORDER BY o.prison_id, o.badge_number;
        """)
        return cur.fetchall()

    if list_key == "visitors":
        cur.execute("""
            SELECT TRIM(v.national_id) AS national_id, v.clearance_status,
                   TO_CHAR(v.last_check_date, 'YYYY-MM-DD') AS last_check_date,
                   p.first_name, p.middle_name, p.last_name,
                   CONCAT_WS(' ', p.first_name, NULLIF(p.middle_name, ''), p.last_name) AS full_name,
                   TO_CHAR(p.date_of_birth, 'YYYY-MM-DD') AS date_of_birth,
                   p.gender, p.street, p.district, p.city, p.postal_code,
                   COALESCE((SELECT STRING_AGG(phone_number, ', ')
                             FROM person_phone pp
                             WHERE pp.national_id = v.national_id), '') AS phones
            FROM visitor v
            JOIN person p ON v.national_id = p.national_id
            ORDER BY p.first_name;
        """)
        return cur.fetchall()

    if list_key == "cases":
        cur.execute("""
            SELECT cc.case_number, cc.crime_type, cc.court_name,
                   TO_CHAR(cc.verdict_date, 'YYYY-MM-DD') AS verdict_date,
                   cc.sentence_months,
                   TO_CHAR(cc.admission_date, 'YYYY-MM-DD') AS admission_date,
                   TO_CHAR(cc.expected_release, 'YYYY-MM-DD') AS expected_release,
                   COUNT(ic.inmate_nid)::INT AS linked_inmates_count
            FROM criminal_case cc
            LEFT JOIN inmate_case ic ON ic.case_number = cc.case_number
            GROUP BY cc.case_number, cc.crime_type, cc.court_name, cc.verdict_date,
                     cc.sentence_months, cc.admission_date, cc.expected_release
            ORDER BY cc.verdict_date DESC;
        """)
        return cur.fetchall()

    if list_key == "inmate_cases":
        cur.execute("""
            SELECT TRIM(ic.inmate_nid) AS inmate_nid, ic.case_number, ic.role_in_crime,
                   i.inmate_code, CONCAT_WS(' ', p.first_name, p.last_name) AS inmate_name,
                   cc.crime_type, cc.sentence_months
            FROM inmate_case ic
            JOIN inmate i ON ic.inmate_nid = i.national_id
            JOIN person p ON i.national_id = p.national_id
            JOIN criminal_case cc ON ic.case_number = cc.case_number
            ORDER BY ic.case_number;
        """)
        return cur.fetchall()

    if list_key == "conflicts":
        cur.execute("""
            SELECT TRIM(ic.inmate_a_nid) AS inmate_a_nid,
                   ia.inmate_code AS inmate_a_code,
                   CONCAT_WS(' ', pa.first_name, pa.last_name) AS inmate_a_name,
                   TRIM(ic.inmate_b_nid) AS inmate_b_nid,
                   ib.inmate_code AS inmate_b_code,
                   CONCAT_WS(' ', pb.first_name, pb.last_name) AS inmate_b_name,
                   ic.severity, ic.conflict_reason,
                   TO_CHAR(ic.reported_date, 'YYYY-MM-DD') AS reported_date
            FROM inmate_conflict ic
            JOIN inmate ia ON TRIM(ic.inmate_a_nid) = TRIM(ia.national_id)
            JOIN person pa ON ia.national_id = pa.national_id
            JOIN inmate ib ON TRIM(ic.inmate_b_nid) = TRIM(ib.national_id)
            JOIN person pb ON ib.national_id = pb.national_id
            ORDER BY ic.reported_date DESC;
        """)
        return cur.fetchall()

    if list_key == "visits":
        cur.execute("""
            SELECT vl.visit_id,
                   TO_CHAR(vl.visit_date, 'YYYY-MM-DD') AS visit_date,
                   TO_CHAR(vl.start_time, 'HH24:MI') AS start_time,
                   vl.duration_minutes,
                   vl.relation_to_inmate,
                   vl.visit_status,
                   vl.rejection_reason,
                   TRIM(vl.visitor_nid) AS visitor_nid,
                   CONCAT_WS(' ', pv.first_name, pv.last_name) AS visitor_name,
                   v.clearance_status,
                   TRIM(vl.inmate_nid) AS inmate_nid,
                   i.inmate_code,
                   CONCAT_WS(' ', pi.first_name, pi.last_name) AS inmate_name,
                   TRIM(vl.officer_nid) AS officer_nid,
                   o.badge_number AS officer_badge,
                   CONCAT_WS(' ', po.first_name, po.last_name) AS supervising_officer_name
            FROM visit_log vl
            JOIN visitor v ON TRIM(vl.visitor_nid) = TRIM(v.national_id)
            JOIN person pv ON v.national_id = pv.national_id
            JOIN inmate i ON TRIM(vl.inmate_nid) = TRIM(i.national_id)
            JOIN person pi ON i.national_id = pi.national_id
            JOIN officer o ON TRIM(vl.officer_nid) = TRIM(o.national_id)
            JOIN person po ON o.national_id = po.national_id
            ORDER BY vl.visit_id DESC;
        """)
        return cur.fetchall()

    if list_key == "assignments":
        cur.execute("""
            SELECT ca.assignment_id, TRIM(ca.inmate_nid) AS inmate_nid,
                   ca.prison_id, ca.wing_number, ca.cell_number,
                   TO_CHAR(ca.start_date, 'YYYY-MM-DD') AS start_date,
                   TO_CHAR(ca.end_date, 'YYYY-MM-DD') AS end_date,
                   ca.transfer_reason,
                   i.inmate_code, i.current_status AS inmate_status,
                   CONCAT_WS(' ', p.first_name, p.last_name) AS inmate_name,
                   pr.prison_name
            FROM cell_assignment ca
            JOIN inmate i ON ca.inmate_nid = i.national_id
            JOIN person p ON i.national_id = p.national_id
            JOIN prison pr ON ca.prison_id = pr.prison_id
            WHERE ca.end_date IS NULL
               OR DATE_TRUNC('month', ca.end_date) <> DATE_TRUNC('month', CURRENT_DATE) - INTERVAL '1 month'
            ORDER BY ca.assignment_id DESC
            LIMIT 100;
        """)
        return cur.fetchall()

    raise KeyError(list_key)


def _fetch_all_state_data(cur):
    cur.execute("""
        SELECT log_id, table_name, operation_type, record_id, action_details, performed_by,
               TO_CHAR(action_timestamp, 'YYYY-MM') AS month_key,
               TO_CHAR(action_timestamp, 'YYYY-MM-DD HH24:MI:SS') AS action_timestamp
        FROM audit_log
        ORDER BY log_id DESC
        LIMIT 500;
    """)
    audit_logs = cur.fetchall()

    return {
        "facilities": get_list_rows(cur, "facilities"),
        "prisons": get_list_rows(cur, "prisons"),
        "wings": get_list_rows(cur, "wings"),
        "cells": get_list_rows(cur, "cells"),
        "inmates": get_list_rows(cur, "inmates"),
        "officers": get_list_rows(cur, "officers"),
        "visitors": get_list_rows(cur, "visitors"),
        "cases": get_list_rows(cur, "cases"),
        "inmate_cases": get_list_rows(cur, "inmate_cases"),
        "conflicts": get_list_rows(cur, "conflicts"),
        "visits": get_list_rows(cur, "visits"),
        "assignments": get_list_rows(cur, "assignments"),
        "audit_logs": audit_logs,
        "query_schema": _build_query_schema_payload(),
    }


@app.route("/api/state", methods=["GET"])
def get_state():
    conn = get_db()
    cur = conn.cursor()
    try:
        ensure_clean_schema_state(cur)
        sync_cells_occupancy_status(cur)
        conn.commit()
        payload = _fetch_all_state_data(cur)
        payload["success"] = True
        return jsonify(payload)
    except psycopg2.Error as e:
        conn.rollback()
        return jsonify({"success": False, "message": parse_pg_error(e)}), 500
    finally:
        cur.close()
        conn.close()


@app.route("/api/prisons", methods=["POST"])
def create_prison():
    d = request.json
    conn = get_db()
    cur = conn.cursor()
    try:
        cur.execute("""
            INSERT INTO prison (prison_name, street, district, city, postal_code, security_class, total_capacity, manager_nid, assigned_date)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
            RETURNING prison_id;
        """, (
            d["prison_name"].strip(),
            d["street"].strip(),
            d["district"].strip(),
            d["city"].strip(),
            clean_str(d.get("postal_code")),
            d["security_class"],
            int(d["total_capacity"]),
            clean_str(d.get("manager_nid")),
            clean_str(d.get("assigned_date")),
        ))
        new_pid = cur.fetchone()["prison_id"]
        write_audit_log(cur, "prison", "INSERT", f"PRISON-{new_pid}", f"إضافة سجن جديد: {d['prison_name'].strip()} ({d['city'].strip()})")
        conn.commit()
        return jsonify({"success": True, "message": "تم إضافة السجن الجديد بنجاح."})
    except psycopg2.Error as e:
        conn.rollback()
        return jsonify({"success": False, "message": parse_pg_error(e)}), 400
    finally:
        cur.close()
        conn.close()


@app.route("/api/prisons/<int:pid>", methods=["PUT", "DELETE"])
def modify_prison(pid):
    conn = get_db()
    cur = conn.cursor()
    try:
        if request.method == "PUT":
            d = request.json
            cur.execute("""
                UPDATE prison
                SET prison_name=%s, street=%s, district=%s, city=%s, postal_code=%s,
                    security_class=%s, total_capacity=%s, manager_nid=%s, assigned_date=%s
                WHERE prison_id=%s;
            """, (
                d["prison_name"].strip(),
                d["street"].strip(),
                d["district"].strip(),
                d["city"].strip(),
                clean_str(d.get("postal_code")),
                d["security_class"],
                int(d["total_capacity"]),
                clean_str(d.get("manager_nid")),
                clean_str(d.get("assigned_date")),
                pid,
            ))
            if cur.rowcount == 0:
                conn.rollback()
                return jsonify({"success": False, "message": "السجن المطلوب تعديله غير موجود."}), 404
            write_audit_log(cur, "prison", "UPDATE", f"PRISON-{pid}", f"تحديث بيانات السجن: {d['prison_name'].strip()}")
            conn.commit()
            return jsonify({"success": True, "message": "تم تحديث بيانات السجن وتعيين المأمور بنجاح."})
        else:
            ensure_clean_schema_state(cur)
            cur.execute("SELECT DISTINCT TRIM(inmate_nid) AS nid FROM cell_assignment WHERE prison_id=%s;", (pid,))
            inmate_nids = [r["nid"] for r in cur.fetchall() if r["nid"]]

            cur.execute("""
                DELETE FROM visit_log
                WHERE TRIM(officer_nid) IN (SELECT TRIM(national_id) FROM officer WHERE prison_id=%s);
            """, (pid,))

            delete_inmate_records(cur, inmate_nids)

            cur.execute("DELETE FROM cell_assignment WHERE prison_id=%s;", (pid,))
            cur.execute("DELETE FROM cell WHERE prison_id=%s;", (pid,))
            cur.execute("DELETE FROM wing WHERE prison_id=%s;", (pid,))

            cur.execute("UPDATE prison SET manager_nid=NULL WHERE prison_id=%s;", (pid,))
            cur.execute("SELECT DISTINCT TRIM(national_id) AS nid FROM officer WHERE prison_id=%s;", (pid,))
            officer_nids = [r["nid"] for r in cur.fetchall() if r["nid"]]
            if officer_nids:
                cur.execute("UPDATE prison SET manager_nid=NULL WHERE TRIM(manager_nid) = ANY(%s);", (officer_nids,))
                cur.execute("DELETE FROM officer WHERE TRIM(national_id) = ANY(%s);", (officer_nids,))
                delete_person_base_records(cur, officer_nids)

            cur.execute("DELETE FROM prison WHERE prison_id=%s;", (pid,))
            write_audit_log(cur, "prison", "DELETE", f"PRISON-{pid}", f"حذف السجن رقم #{pid} وجميع متعلقاته")
            conn.commit()
            return jsonify({"success": True, "message": "تم حذف السجن وجميع عنابره وزنازينه ونزلائه ومتعلقاتهم بنجاح."})
    except psycopg2.Error as e:
        conn.rollback()
        return jsonify({"success": False, "message": parse_pg_error(e)}), 400
    finally:
        cur.close()
        conn.close()


@app.route("/api/wings", methods=["POST"])
def create_wing():
    d = request.json
    conn = get_db()
    cur = conn.cursor()
    try:
        cur.execute("""
            INSERT INTO wing (prison_id, wing_number, wing_name, specialization, floor_count)
            VALUES (%s, %s, %s, %s, %s);
        """, (
            int(d["prison_id"]),
            d["wing_number"].strip(),
            d["wing_name"].strip(),
            d["specialization"],
            int(d["floor_count"]),
        ))
        write_audit_log(cur, "wing", "INSERT", f"{d['prison_id']}/{d['wing_number'].strip()}", f"إضافة عنبر: {d['wing_name'].strip()}")
        conn.commit()
        return jsonify({"success": True, "message": "تم إضافة العنبر بنجاح."})
    except psycopg2.Error as e:
        conn.rollback()
        return jsonify({"success": False, "message": parse_pg_error(e)}), 400
    finally:
        cur.close()
        conn.close()


@app.route("/api/wings/<int:pid>/<wing_num>", methods=["PUT", "DELETE"])
def modify_wing(pid, wing_num):
    conn = get_db()
    cur = conn.cursor()
    try:
        if request.method == "PUT":
            d = request.json
            cur.execute("""
                UPDATE wing
                SET wing_name=%s, specialization=%s, floor_count=%s
                WHERE prison_id=%s AND wing_number=%s;
            """, (d["wing_name"].strip(), d["specialization"], int(d["floor_count"]), pid, wing_num))
            if cur.rowcount == 0:
                conn.rollback()
                return jsonify({"success": False, "message": "العنبر المطلوب تعديله غير موجود."}), 404
            write_audit_log(cur, "wing", "UPDATE", f"{pid}/{wing_num}", f"تعديل بيانات العنبر: {d['wing_name'].strip()}")
            conn.commit()
            return jsonify({"success": True, "message": "تم تعديل بيانات العنبر."})
        else:
            ensure_clean_schema_state(cur)
            cur.execute("""
                SELECT DISTINCT TRIM(inmate_nid) AS nid
                FROM cell_assignment
                WHERE prison_id=%s AND wing_number=%s;
            """, (pid, wing_num))
            inmate_nids = [r["nid"] for r in cur.fetchall() if r["nid"]]
            delete_inmate_records(cur, inmate_nids)
            cur.execute("DELETE FROM cell_assignment WHERE prison_id=%s AND wing_number=%s;", (pid, wing_num))
            cur.execute("DELETE FROM cell WHERE prison_id=%s AND wing_number=%s;", (pid, wing_num))
            cur.execute("DELETE FROM wing WHERE prison_id=%s AND wing_number=%s;", (pid, wing_num))
            write_audit_log(cur, "wing", "DELETE", f"{pid}/{wing_num}", f"حذف العنبر {wing_num} وزنازينه")
            conn.commit()
            return jsonify({"success": True, "message": "تم حذف العنبر وزنازينه ومتعلقاتها بنجاح."})
    except psycopg2.Error as e:
        conn.rollback()
        return jsonify({"success": False, "message": parse_pg_error(e)}), 400
    finally:
        cur.close()
        conn.close()


@app.route("/api/cells", methods=["POST"])
def create_cell():
    d = request.json
    conn = get_db()
    cur = conn.cursor()
    try:
        pid = int(d["prison_id"])
        wnum = d["wing_number"].strip()
        cnum = d["cell_number"].strip()
        cur.execute("""
            INSERT INTO cell (prison_id, wing_number, cell_number, cell_type, max_capacity, cell_status)
            VALUES (%s, %s, %s, %s, %s, %s);
        """, (
            pid,
            wnum,
            cnum,
            d["cell_type"],
            int(d["max_capacity"]),
            d.get("cell_status", "Available"),
        ))
        sync_cells_occupancy_status(cur, pid, wnum, cnum)
        write_audit_log(cur, "cell", "INSERT", f"{pid}/{wnum}/{cnum}", f"إنشاء زنزانة بسعة {d['max_capacity']}")
        conn.commit()
        return jsonify({"success": True, "message": "تم إنشاء الزنزانة بنجاح."})
    except psycopg2.Error as e:
        conn.rollback()
        return jsonify({"success": False, "message": parse_pg_error(e)}), 400
    finally:
        cur.close()
        conn.close()


@app.route("/api/cells/<int:pid>/<wing_num>/<cell_num>", methods=["PUT", "DELETE"])
def modify_cell(pid, wing_num, cell_num):
    conn = get_db()
    cur = conn.cursor()
    try:
        if request.method == "PUT":
            d = request.json
            cur.execute("""
                UPDATE cell
                SET cell_type=%s, max_capacity=%s, cell_status=%s
                WHERE prison_id=%s AND wing_number=%s AND cell_number=%s;
            """, (d["cell_type"], int(d["max_capacity"]), d["cell_status"], pid, wing_num, cell_num))
            if cur.rowcount == 0:
                conn.rollback()
                return jsonify({"success": False, "message": "الزنزانة المطلوبة غير موجودة."}), 404
            sync_cells_occupancy_status(cur, pid, wing_num, cell_num)
            write_audit_log(cur, "cell", "UPDATE", f"{pid}/{wing_num}/{cell_num}", f"تحديث حالة الزنزانة إلى {d['cell_status']} وسعة {d['max_capacity']}")
            conn.commit()
            return jsonify({"success": True, "message": "تم تحديث حالة وسعة الزنزانة."})
        else:
            ensure_clean_schema_state(cur)
            cur.execute("""
                SELECT DISTINCT TRIM(inmate_nid) AS nid
                FROM cell_assignment
                WHERE prison_id=%s AND wing_number=%s AND cell_number=%s;
            """, (pid, wing_num, cell_num))
            inmate_nids = [r["nid"] for r in cur.fetchall() if r["nid"]]
            delete_inmate_records(cur, inmate_nids)
            cur.execute(
                "DELETE FROM cell_assignment WHERE prison_id=%s AND wing_number=%s AND cell_number=%s;",
                (pid, wing_num, cell_num),
            )
            cur.execute(
                "DELETE FROM cell WHERE prison_id=%s AND wing_number=%s AND cell_number=%s;",
                (pid, wing_num, cell_num),
            )
            write_audit_log(cur, "cell", "DELETE", f"{pid}/{wing_num}/{cell_num}", f"حذف الزنزانة {cell_num}")
            conn.commit()
            return jsonify({"success": True, "message": "تم حذف الزنزانة ومتعلقاتها بنجاح."})
    except psycopg2.Error as e:
        conn.rollback()
        return jsonify({"success": False, "message": parse_pg_error(e)}), 400
    finally:
        cur.close()
        conn.close()


@app.route("/api/inmates", methods=["POST"])
def create_inmate():
    d = request.json
    conn = get_db()
    cur = conn.cursor()
    try:
        nid = d["national_id"].strip()
        code = d["inmate_code"].strip()
        full_nm = f"{d['first_name'].strip()} {d['last_name'].strip()}"
        cur.execute("""
            INSERT INTO person (national_id, first_name, middle_name, last_name, date_of_birth, gender, street, district, city, postal_code, person_type)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 'I');
        """, (
            nid,
            d["first_name"].strip(),
            (d.get("middle_name") or "").strip(),
            d["last_name"].strip(),
            d["date_of_birth"],
            d["gender"],
            d["street"].strip(),
            d["district"].strip(),
            d["city"].strip(),
            clean_str(d.get("postal_code")),
        ))

        cur.execute("""
            INSERT INTO inmate (national_id, inmate_code, danger_level, blood_type, medical_notes, current_status)
            VALUES (%s, %s, %s, %s, %s, %s);
        """, (
            nid,
            code,
            int(d["danger_level"]),
            clean_str(d.get("blood_type")),
            clean_str(d.get("medical_notes")),
            d.get("current_status", "Active"),
        ))

        if d.get("phones"):
            sync_person_phones(cur, nid, d["phones"])

        write_audit_log(cur, "inmate", "INSERT", code, f"تسجيل نزيل جديد: {full_nm} ({nid}) بحالة {d.get('current_status', 'Active')}")
        conn.commit()
        return jsonify({"success": True, "message": "تم تسجيل النزيل في PERSON و INMATE بنجاح."})
    except psycopg2.Error as e:
        conn.rollback()
        return jsonify({"success": False, "message": parse_pg_error(e)}), 400
    finally:
        cur.close()
        conn.close()


@app.route("/api/inmates/<nid>", methods=["PUT", "DELETE"])
def modify_inmate(nid):
    conn = get_db()
    cur = conn.cursor()
    try:
        clean_nid = nid.strip()
        if request.method == "PUT":
            ensure_clean_schema_state(cur)
            d = request.json
            new_status = d["current_status"]

            update_person_record(cur, clean_nid, d)

            cur.execute("""
                UPDATE inmate
                SET inmate_code=%s, danger_level=%s, blood_type=%s, medical_notes=%s, current_status=%s
                WHERE TRIM(national_id)=%s;
            """, (
                d["inmate_code"].strip(),
                int(d["danger_level"]),
                clean_str(d.get("blood_type")),
                clean_str(d.get("medical_notes")),
                new_status,
                clean_nid,
            ))
            if cur.rowcount == 0:
                conn.rollback()
                return jsonify({"success": False, "message": "النزيل المطلوب تعديله غير موجود."}), 404

            closed_msg = ""
            if new_status != "Active":
                status_ar = {
                    "Released": "إفراج عن النزيل",
                    "Transferred": "نقل خارجي للنزيل",
                    "Deceased": "وفاة النزيل",
                }.get(new_status, "تغيير حالة النزيل")
                cur.execute("""
                    UPDATE cell_assignment
                    SET end_date = CURRENT_DATE,
                        transfer_reason = CASE
                            WHEN transfer_reason IS NULL OR transfer_reason = '' THEN 'إغلاق تلقائي بسبب: ' || %s
                            ELSE transfer_reason || ' — إغلاق تلقائي بسبب: ' || %s
                        END
                    WHERE TRIM(inmate_nid) = %s AND end_date IS NULL;
                """, (status_ar, status_ar, clean_nid))
                if cur.rowcount > 0:
                    closed_msg = " وتم إغلاق تسكينه النشط تلقائياً."

            sync_cells_occupancy_status(cur)

            if "phones" in d:
                sync_person_phones(cur, clean_nid, d.get("phones"))

            write_audit_log(cur, "inmate", "UPDATE", d["inmate_code"].strip(), f"تحديث ملف النزيل ({clean_nid}) — الحالة: {new_status}{closed_msg}")
            conn.commit()
            return jsonify({"success": True, "message": f"تم تحديث ملف النزيل بنجاح.{closed_msg}"})
        else:
            ensure_clean_schema_state(cur)
            delete_inmate_records(cur, [clean_nid])
            sync_cells_occupancy_status(cur)
            write_audit_log(cur, "inmate", "DELETE", clean_nid, f"حذف النزيل ({clean_nid}) وجميع سجلاته")
            conn.commit()
            return jsonify({"success": True, "message": "تم حذف النزيل وجميع سجلاته وقضاياه وخصوماته وتسكينه بنجاح."})
    except psycopg2.Error as e:
        conn.rollback()
        return jsonify({"success": False, "message": parse_pg_error(e)}), 400
    finally:
        cur.close()
        conn.close()


@app.route("/api/officers", methods=["POST"])
def create_officer():
    d = request.json
    conn = get_db()
    cur = conn.cursor()
    try:
        nid = d["national_id"].strip()
        badge = d["badge_number"].strip()
        cur.execute("""
            INSERT INTO person (national_id, first_name, middle_name, last_name, date_of_birth, gender, street, district, city, postal_code, person_type)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 'O');
        """, (
            nid,
            d["first_name"].strip(),
            (d.get("middle_name") or "").strip(),
            d["last_name"].strip(),
            d["date_of_birth"],
            d["gender"],
            d["street"].strip(),
            d["district"].strip(),
            d["city"].strip(),
            clean_str(d.get("postal_code")),
        ))

        cur.execute("""
            INSERT INTO officer (national_id, badge_number, military_rank, shift, hire_date, salary, prison_id)
            VALUES (%s, %s, %s, %s, %s, %s, %s);
        """, (
            nid,
            badge,
            d["military_rank"].strip(),
            d["shift"],
            d["hire_date"],
            float(d["salary"]),
            int(d["prison_id"]),
        ))

        write_audit_log(cur, "officer", "INSERT", badge, f"تعيين ضابط جديد: {d['military_rank'].strip()} / {d['first_name'].strip()} {d['last_name'].strip()}")
        conn.commit()
        return jsonify({"success": True, "message": "تم تعيين الضابط الجديد بنجاح."})
    except psycopg2.Error as e:
        conn.rollback()
        return jsonify({"success": False, "message": parse_pg_error(e)}), 400
    finally:
        cur.close()
        conn.close()


@app.route("/api/officers/<nid>", methods=["PUT", "DELETE"])
def modify_officer(nid):
    conn = get_db()
    cur = conn.cursor()
    try:
        clean_nid = nid.strip()
        if request.method == "PUT":
            d = request.json
            update_person_record(cur, clean_nid, d)

            cur.execute("""
                UPDATE officer
                SET badge_number=%s, military_rank=%s, shift=%s, hire_date=%s, salary=%s, prison_id=%s
                WHERE TRIM(national_id)=%s;
            """, (
                d["badge_number"].strip(),
                d["military_rank"].strip(),
                d["shift"],
                d["hire_date"],
                float(d["salary"]),
                int(d["prison_id"]),
                clean_nid,
            ))
            if cur.rowcount == 0:
                conn.rollback()
                return jsonify({"success": False, "message": "الضابط المطلوب تعديله غير موجود."}), 404
            write_audit_log(cur, "officer", "UPDATE", d["badge_number"].strip(), f"تحديث بيانات الضابط ({clean_nid})")
            conn.commit()
            return jsonify({"success": True, "message": "تم تحديث بيانات الضابط بنجاح."})
        else:
            cur.execute("UPDATE prison SET manager_nid=NULL WHERE TRIM(manager_nid)=%s;", (clean_nid,))
            cur.execute("DELETE FROM visit_log WHERE TRIM(officer_nid)=%s;", (clean_nid,))
            cur.execute("DELETE FROM officer WHERE TRIM(national_id)=%s;", (clean_nid,))
            delete_person_base_records(cur, [clean_nid])
            write_audit_log(cur, "officer", "DELETE", clean_nid, f"حذف سجل الضابط ({clean_nid})")
            conn.commit()
            return jsonify({"success": True, "message": "تم حذف سجل الضابط ومتعلقاته بنجاح."})
    except psycopg2.Error as e:
        conn.rollback()
        return jsonify({"success": False, "message": parse_pg_error(e)}), 400
    finally:
        cur.close()
        conn.close()


@app.route("/api/visitors", methods=["POST"])
def create_visitor():
    d = request.json
    conn = get_db()
    cur = conn.cursor()
    try:
        nid = d["national_id"].strip()
        cur.execute("""
            INSERT INTO person (national_id, first_name, middle_name, last_name, date_of_birth, gender, street, district, city, postal_code, person_type)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 'V');
        """, (
            nid,
            d["first_name"].strip(),
            (d.get("middle_name") or "").strip(),
            d["last_name"].strip(),
            d["date_of_birth"],
            d["gender"],
            d["street"].strip(),
            d["district"].strip(),
            d["city"].strip(),
            clean_str(d.get("postal_code")),
        ))

        cur.execute("""
            INSERT INTO visitor (national_id, clearance_status, last_check_date)
            VALUES (%s, %s, %s);
        """, (nid, d["clearance_status"], clean_str(d.get("last_check_date"))))

        write_audit_log(cur, "visitor", "INSERT", nid, f"تسجيل زائر: {d['first_name'].strip()} {d['last_name'].strip()} — حالة التصريح: {d['clearance_status']}")
        conn.commit()
        return jsonify({"success": True, "message": "تم تسجيل الزائر بنجاح."})
    except psycopg2.Error as e:
        conn.rollback()
        return jsonify({"success": False, "message": parse_pg_error(e)}), 400
    finally:
        cur.close()
        conn.close()


@app.route("/api/visitors/<nid>", methods=["PUT", "DELETE"])
def modify_visitor(nid):
    conn = get_db()
    cur = conn.cursor()
    try:
        clean_nid = nid.strip()
        if request.method == "PUT":
            d = request.json
            update_person_record(cur, clean_nid, d)

            cur.execute("""
                UPDATE visitor
                SET clearance_status=%s, last_check_date=%s
                WHERE TRIM(national_id)=%s;
            """, (d["clearance_status"], clean_str(d.get("last_check_date")), clean_nid))
            if cur.rowcount == 0:
                conn.rollback()
                return jsonify({"success": False, "message": "الزائر المطلوب تعديله غير موجود."}), 404
            write_audit_log(cur, "visitor", "UPDATE", clean_nid, f"تحديث تصريح الزائر ({clean_nid}) إلى {d['clearance_status']}")
            conn.commit()
            return jsonify({"success": True, "message": "تم تحديث التصريح الأمني للزائر."})
        else:
            cur.execute("DELETE FROM visit_log WHERE TRIM(visitor_nid)=%s;", (clean_nid,))
            cur.execute("DELETE FROM visitor WHERE TRIM(national_id)=%s;", (clean_nid,))
            delete_person_base_records(cur, [clean_nid])
            write_audit_log(cur, "visitor", "DELETE", clean_nid, f"حذف الزائر ({clean_nid}) وزياراته")
            conn.commit()
            return jsonify({"success": True, "message": "تم حذف الزائر وسجلات زياراته بنجاح."})
    except psycopg2.Error as e:
        conn.rollback()
        return jsonify({"success": False, "message": parse_pg_error(e)}), 400
    finally:
        cur.close()
        conn.close()


def _check_visitor_cleared(cur, visitor_nid):
    cur.execute("""
        SELECT v.clearance_status, CONCAT_WS(' ', p.first_name, p.last_name) AS vname
        FROM visitor v
        JOIN person p ON v.national_id = p.national_id
        WHERE TRIM(v.national_id) = %s;
    """, (visitor_nid.strip(),))
    row = cur.fetchone()
    if not row:
        return False, "الزائر المحدد غير موجود."
    if row["clearance_status"] != "Cleared":
        clr_ar = {
            "Pending": "تحت المراجعة",
            "Blacklisted": "محظور أمنياً",
        }.get(row["clearance_status"], row["clearance_status"])
        return False, f"رفض تسجيل الزيارة: الزائر ({row['vname']}) حالته ({clr_ar}) ولا يُسمح بتسجيل زيارة إلا لمن تصريحه مصرّح له."
    return True, row["vname"]


@app.route("/api/visits", methods=["POST"])
def create_visit():
    d = request.json
    conn = get_db()
    cur = conn.cursor()
    try:
        v_nid = d["visitor_nid"].strip()
        ok, info = _check_visitor_cleared(cur, v_nid)
        if not ok:
            conn.rollback()
            return jsonify({"success": False, "message": info}), 400

        cur.execute("""
            INSERT INTO visit_log (visitor_nid, inmate_nid, officer_nid, visit_date, start_time, duration_minutes, relation_to_inmate, visit_status, rejection_reason)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
            RETURNING visit_id;
        """, (
            v_nid,
            d["inmate_nid"].strip(),
            d["officer_nid"].strip(),
            d["visit_date"],
            d["start_time"],
            int(d["duration_minutes"]),
            d["relation_to_inmate"].strip(),
            d.get("visit_status", "Approved"),
            clean_str(d.get("rejection_reason")),
        ))
        vid = cur.fetchone()["visit_id"]
        write_audit_log(cur, "visit_log", "INSERT", f"VISIT-{vid}", f"حجز زيارة للزائر ({info}) للنزيل ({d['inmate_nid'].strip()}) بتاريخ {d['visit_date']}")
        conn.commit()
        return jsonify({"success": True, "message": "تم تسجيل الزيارة واعتمادها بنجاح."})
    except psycopg2.Error as e:
        conn.rollback()
        return jsonify({"success": False, "message": parse_pg_error(e)}), 400
    finally:
        cur.close()
        conn.close()


@app.route("/api/visits/<int:vid>", methods=["PUT", "DELETE"])
def modify_visit(vid):
    conn = get_db()
    cur = conn.cursor()
    try:
        if request.method == "PUT":
            d = request.json
            if d.get("visit_status") == "Approved":
                cur.execute("SELECT TRIM(visitor_nid) AS visitor_nid FROM visit_log WHERE visit_id=%s;", (vid,))
                existing = cur.fetchone()
                if existing:
                    ok, info = _check_visitor_cleared(cur, existing["visitor_nid"])
                    if not ok:
                        conn.rollback()
                        return jsonify({"success": False, "message": info}), 400

            cur.execute("""
                UPDATE visit_log
                SET visit_date=%s, start_time=%s, duration_minutes=%s,
                    relation_to_inmate=%s, visit_status=%s, rejection_reason=%s
                WHERE visit_id=%s;
            """, (
                d["visit_date"],
                d["start_time"],
                int(d["duration_minutes"]),
                d["relation_to_inmate"].strip(),
                d["visit_status"],
                clean_str(d.get("rejection_reason")),
                vid,
            ))
            if cur.rowcount == 0:
                conn.rollback()
                return jsonify({"success": False, "message": "الزيارة المطلوبة غير موجودة."}), 404
            write_audit_log(cur, "visit_log", "UPDATE", f"VISIT-{vid}", f"تحديث بيانات الزيارة #{vid} — الحالة: {d['visit_status']}")
            conn.commit()
            return jsonify({"success": True, "message": "تم تحديث بيانات الزيارة."})
        else:
            cur.execute("DELETE FROM visit_log WHERE visit_id=%s;", (vid,))
            write_audit_log(cur, "visit_log", "DELETE", f"VISIT-{vid}", f"حذف سجل الزيارة #{vid}")
            conn.commit()
            return jsonify({"success": True, "message": "تم حذف سجل الزيارة."})
    except psycopg2.Error as e:
        conn.rollback()
        return jsonify({"success": False, "message": parse_pg_error(e)}), 400
    finally:
        cur.close()
        conn.close()


@app.route("/api/cases", methods=["POST"])
def create_case():
    d = request.json
    conn = get_db()
    cur = conn.cursor()
    try:
        cnum = d["case_number"].strip()
        cur.execute("""
            INSERT INTO criminal_case (case_number, crime_type, court_name, verdict_date, sentence_months, admission_date, expected_release)
            VALUES (%s, %s, %s, %s, %s, %s, %s);
        """, (
            cnum,
            d["crime_type"].strip(),
            d["court_name"].strip(),
            d["verdict_date"],
            int(d["sentence_months"]),
            d["admission_date"],
            d["expected_release"],
        ))
        write_audit_log(cur, "criminal_case", "INSERT", cnum, f"تسجيل قضية: {d['crime_type'].strip()} ({d['sentence_months']} شهر)")
        conn.commit()
        return jsonify({"success": True, "message": "تم تسجيل القضية الجنائية بنجاح."})
    except psycopg2.Error as e:
        conn.rollback()
        return jsonify({"success": False, "message": parse_pg_error(e)}), 400
    finally:
        cur.close()
        conn.close()


@app.route("/api/cases/<case_num>", methods=["PUT", "DELETE"])
def modify_case(case_num):
    conn = get_db()
    cur = conn.cursor()
    try:
        if request.method == "PUT":
            d = request.json
            cur.execute("""
                UPDATE criminal_case
                SET crime_type=%s, court_name=%s, verdict_date=%s, sentence_months=%s, admission_date=%s, expected_release=%s
                WHERE case_number=%s;
            """, (
                d["crime_type"].strip(),
                d["court_name"].strip(),
                d["verdict_date"],
                int(d["sentence_months"]),
                d["admission_date"],
                d["expected_release"],
                case_num,
            ))
            if cur.rowcount == 0:
                conn.rollback()
                return jsonify({"success": False, "message": "القضية المطلوبة غير موجودة."}), 404
            write_audit_log(cur, "criminal_case", "UPDATE", case_num, f"تعديل بيانات القضية {case_num}")
            conn.commit()
            return jsonify({"success": True, "message": "تم تعديل بيانات القضية."})
        else:
            cur.execute("DELETE FROM inmate_case WHERE case_number=%s;", (case_num,))
            cur.execute("DELETE FROM criminal_case WHERE case_number=%s;", (case_num,))
            write_audit_log(cur, "criminal_case", "DELETE", case_num, f"حذف القضية {case_num}")
            conn.commit()
            return jsonify({"success": True, "message": "تم حذف القضية وارتباطاتها بنجاح."})
    except psycopg2.Error as e:
        conn.rollback()
        return jsonify({"success": False, "message": parse_pg_error(e)}), 400
    finally:
        cur.close()
        conn.close()


@app.route("/api/inmate-cases", methods=["POST"])
def link_inmate_case():
    d = request.json
    conn = get_db()
    cur = conn.cursor()
    try:
        cur.execute("""
            INSERT INTO inmate_case (inmate_nid, case_number, role_in_crime)
            VALUES (%s, %s, %s);
        """, (d["inmate_nid"].strip(), d["case_number"].strip(), d.get("role_in_crime", "Principal").strip()))
        write_audit_log(cur, "inmate_case", "INSERT", f"{d['inmate_nid'].strip()}/{d['case_number'].strip()}", f"ربط نزيل بالقضية {d['case_number'].strip()}")
        conn.commit()
        return jsonify({"success": True, "message": "تم ربط النزيل بالقضية بنجاح."})
    except psycopg2.Error as e:
        conn.rollback()
        return jsonify({"success": False, "message": parse_pg_error(e)}), 400
    finally:
        cur.close()
        conn.close()


@app.route("/api/inmate-cases/<nid>/<case_num>", methods=["DELETE"])
def unlink_inmate_case(nid, case_num):
    conn = get_db()
    cur = conn.cursor()
    try:
        cur.execute("DELETE FROM inmate_case WHERE TRIM(inmate_nid)=%s AND case_number=%s;", (nid.strip(), case_num))
        write_audit_log(cur, "inmate_case", "DELETE", f"{nid.strip()}/{case_num}", f"فك ارتباط النزيل {nid.strip()} بالقضية {case_num}")
        conn.commit()
        return jsonify({"success": True, "message": "تم فك ارتباط النزيل بالقضية."})
    except psycopg2.Error as e:
        conn.rollback()
        return jsonify({"success": False, "message": parse_pg_error(e)}), 400
    finally:
        cur.close()
        conn.close()


def _execute_assignment(cur, d):
    inmate_nid = d["inmate_nid"].strip()
    prison_id = int(d["prison_id"])
    wing_number = d["wing_number"].strip()
    cell_number = d["cell_number"].strip()
    reason = clean_str(d.get("transfer_reason")) or "تسكين إداري"

    cur.execute("SELECT current_status, inmate_code FROM inmate WHERE TRIM(national_id) = %s;", (inmate_nid,))
    inmate_row = cur.fetchone()
    if not inmate_row:
        return False, "النزيل المحدد غير موجود في قاعدة البيانات."
    if inmate_row["current_status"] != "Active":
        status_map = {
            "Released": "مُفرج عنه",
            "Transferred": "منقول",
            "Deceased": "متوفى",
        }
        st_label = status_map.get(inmate_row["current_status"], inmate_row["current_status"])
        return False, f"رفض التسكين: النزيل ({inmate_row['inmate_code']}) حالته ({st_label}) ولا يمكن تسكينه إلا إذا كانت حالته نشط."

    cur.execute("""
        SELECT cell_status, max_capacity,
               (SELECT COUNT(*)::INT FROM cell_assignment ca
                WHERE ca.prison_id = c.prison_id
                  AND ca.wing_number = c.wing_number
                  AND ca.cell_number = c.cell_number
                  AND ca.end_date IS NULL) AS current_occ
        FROM cell c
        WHERE c.prison_id = %s AND c.wing_number = %s AND c.cell_number = %s;
    """, (prison_id, wing_number, cell_number))
    cell_row = cur.fetchone()
    if not cell_row:
        return False, "الزنزانة المحددة غير موجودة."
    if cell_row["cell_status"] == "Maintenance":
        return False, "رفض التسكين: هذه الزنزانة تحت الصيانة ولا يمكن التسكين بها."
    if cell_row["current_occ"] >= cell_row["max_capacity"]:
        sync_cells_occupancy_status(cur, prison_id, wing_number, cell_number)
        return False, "رفض التسكين: هذه الزنزانة ممتلئة بالكامل ولا توجد أسرة متاحة."

    cur.execute("""
        SELECT TRIM(ca.inmate_nid) AS occupant_nid,
               i.inmate_code AS occupant_code,
               CONCAT_WS(' ', p.first_name, p.last_name) AS occupant_name,
               ic.severity,
               ic.conflict_reason
        FROM cell_assignment ca
        JOIN inmate i ON TRIM(ca.inmate_nid) = TRIM(i.national_id)
        JOIN person p ON i.national_id = p.national_id
        JOIN inmate_conflict ic
          ON (
               (TRIM(ic.inmate_a_nid) = %s AND TRIM(ic.inmate_b_nid) = TRIM(ca.inmate_nid))
            OR (TRIM(ic.inmate_b_nid) = %s AND TRIM(ic.inmate_a_nid) = TRIM(ca.inmate_nid))
          )
        WHERE ca.prison_id = %s
          AND ca.wing_number = %s
          AND ca.cell_number = %s
          AND ca.end_date IS NULL
          AND TRIM(ca.inmate_nid) <> %s
        LIMIT 1;
    """, (inmate_nid, inmate_nid, prison_id, wing_number, cell_number, inmate_nid))
    conflict_row = cur.fetchone()
    if conflict_row:
        return False, (
            f"رفض التسكين: توجد خصومة أمنية ({conflict_row['severity']}) بين النزيل ({inmate_row['inmate_code']}) "
            f"والنزيل المقيم في الزنزانة ({conflict_row['occupant_code']} - {conflict_row['occupant_name']}) "
            f"بسبب: {conflict_row['conflict_reason']}."
        )

    closed_prev = False
    if d.get("close_previous", True):
        cur.execute("""
            UPDATE cell_assignment
            SET end_date = CURRENT_DATE,
                transfer_reason = CASE
                    WHEN transfer_reason IS NULL OR transfer_reason = '' THEN 'إغلاق تلقائي للنقل: ' || %s
                    ELSE transfer_reason || ' | إغلاق تلقائي للنقل: ' || %s
                END
            WHERE TRIM(inmate_nid) = %s AND end_date IS NULL;
        """, (reason, reason, inmate_nid))
        closed_prev = cur.rowcount > 0

    cur.execute("""
        INSERT INTO cell_assignment (inmate_nid, prison_id, wing_number, cell_number, transfer_reason)
        VALUES (%s, %s, %s, %s, %s)
        RETURNING assignment_id;
    """, (inmate_nid, prison_id, wing_number, cell_number, reason))
    aid = cur.fetchone()["assignment_id"]

    sync_cells_occupancy_status(cur)

    msg = "تم تسكين النزيل بنجاح" + (" وإغلاق تسكينه السابق تلقائياً." if closed_prev else ".")
    write_audit_log(cur, "cell_assignment", "INSERT", f"ASSIGN-{aid}", f"تسكين النزيل {inmate_row['inmate_code']} في ({prison_id}/{wing_number}/{cell_number}) — السبب: {reason}")
    return True, msg


@app.route("/api/assignments", methods=["POST"])
def create_assignment():
    d = request.json
    conn = get_db()
    cur = conn.cursor()
    try:
        ensure_clean_schema_state(cur)
        ok, msg = _execute_assignment(cur, d)
        if not ok:
            conn.rollback()
            return jsonify({"success": False, "message": msg}), 400
        conn.commit()
        return jsonify({"success": True, "message": msg})
    except psycopg2.Error as e:
        conn.rollback()
        err_text = parse_pg_error(e)
        if AUTO_INIT_SCHEMA and "current_occupancy" in err_text:
            try:
                cleanup_occupancy_triggers_and_functions(cur)
                ok, msg = _execute_assignment(cur, d)
                if not ok:
                    conn.rollback()
                    return jsonify({"success": False, "message": msg}), 400
                conn.commit()
                return jsonify({"success": True, "message": msg})
            except psycopg2.Error as e2:
                conn.rollback()
                return jsonify({"success": False, "message": parse_pg_error(e2)}), 400
        return jsonify({"success": False, "message": err_text}), 400
    finally:
        cur.close()
        conn.close()


@app.route("/api/assignments/<int:aid>/checkout", methods=["POST"])
def checkout_assignment(aid):
    d = request.json or {}
    new_status = clean_str(d.get("new_inmate_status"))
    reason = clean_str(d.get("checkout_reason")) or "إنهاء إقامة بالزنزانة"

    conn = get_db()
    cur = conn.cursor()
    try:
        ensure_clean_schema_state(cur)
        cur.execute("""
            UPDATE cell_assignment
            SET end_date = CURRENT_DATE,
                transfer_reason = CASE
                    WHEN transfer_reason IS NULL OR transfer_reason = '' THEN %s
                    ELSE transfer_reason || ' — ' || %s
                END
            WHERE assignment_id = %s AND end_date IS NULL
            RETURNING TRIM(inmate_nid) AS inmate_nid, prison_id, wing_number, cell_number;
        """, (reason, reason, aid))
        row = cur.fetchone()
        if not row:
            conn.rollback()
            return jsonify({"success": False, "message": "هذا التسكين مغلق بالفعل أو غير موجود."}), 400

        if new_status in ("Active", "Released", "Transferred", "Deceased"):
            cur.execute("UPDATE inmate SET current_status = %s WHERE TRIM(national_id) = %s;", (new_status, row["inmate_nid"]))

        sync_cells_occupancy_status(cur, row["prison_id"], row["wing_number"], row["cell_number"])

        write_audit_log(cur, "cell_assignment", "CHECKOUT", f"ASSIGN-{aid}", f"إنهاء إقامة للنزيل ({row['inmate_nid']}) — الحالة الجديدة: {new_status or 'ثابتة'}")
        conn.commit()
        return jsonify({"success": True, "message": "تم إنهاء إقامة النزيل في الزنزانة وتحديث حالته بنجاح."})
    except psycopg2.Error as e:
        conn.rollback()
        return jsonify({"success": False, "message": parse_pg_error(e)}), 400
    finally:
        cur.close()
        conn.close()


@app.route("/api/conflicts", methods=["POST"])
def create_conflict():
    d = request.json
    a = d["inmate_a"].strip()
    b = d["inmate_b"].strip()
    if a == b:
        return jsonify({"success": False, "message": "لا يمكن تسجيل خصومة بين النزيل ونفسه."}), 400
    nid_a, nid_b = (a, b) if a < b else (b, a)
    conn = get_db()
    cur = conn.cursor()
    try:
        cur.execute("""
            INSERT INTO inmate_conflict (inmate_a_nid, inmate_b_nid, conflict_reason, severity, reported_date)
            VALUES (%s, %s, %s, %s, CURRENT_DATE);
        """, (nid_a, nid_b, d["conflict_reason"].strip(), d["severity"]))
        write_audit_log(cur, "inmate_conflict", "INSERT", f"{nid_a}↔{nid_b}", f"تسجيل خصومة ({d['severity']}): {d['conflict_reason'].strip()}")
        conn.commit()
        return jsonify({"success": True, "message": "تم تسجيل الخصومة الأمنية بنجاح."})
    except psycopg2.Error as e:
        conn.rollback()
        return jsonify({"success": False, "message": parse_pg_error(e)}), 400
    finally:
        cur.close()
        conn.close()


@app.route("/api/conflicts/<nid_a>/<nid_b>", methods=["DELETE"])
def delete_conflict(nid_a, nid_b):
    conn = get_db()
    cur = conn.cursor()
    try:
        a, b = nid_a.strip(), nid_b.strip()
        cur.execute("""
            DELETE FROM inmate_conflict
            WHERE (TRIM(inmate_a_nid)=%s AND TRIM(inmate_b_nid)=%s)
               OR (TRIM(inmate_a_nid)=%s AND TRIM(inmate_b_nid)=%s);
        """, (a, b, b, a))
        write_audit_log(cur, "inmate_conflict", "DELETE", f"{a}↔{b}", f"رفع وحذف سجل الخصومة بين {a} و {b}")
        conn.commit()
        return jsonify({"success": True, "message": "تم رفع وحذف سجل الخصومة."})
    except psycopg2.Error as e:
        conn.rollback()
        return jsonify({"success": False, "message": parse_pg_error(e)}), 400
    finally:
        cur.close()
        conn.close()


@app.route("/api/audit/export", methods=["GET"])
def export_audit_excel():
    month_str = clean_str(request.args.get("month")) or date.today().strftime("%Y-%m")
    conn = get_db()
    cur = conn.cursor()
    try:
        cur.execute("""
            SELECT log_id, table_name, operation_type, record_id, action_details, performed_by,
                   TO_CHAR(action_timestamp, 'YYYY-MM-DD HH24:MI:SS') AS action_timestamp
            FROM audit_log
            WHERE TO_CHAR(action_timestamp, 'YYYY-MM') = %s
            ORDER BY log_id ASC;
        """, (month_str,))
        rows = cur.fetchall()

        headers = ["رقم السجل", "الجدول", "نوع العملية", "معرّف السجل", "التفاصيل", "المنفّذ", "التوقيت"]
        excel_rows = [
            [
                r["log_id"],
                r["table_name"],
                r["operation_type"],
                r["record_id"],
                r["action_details"],
                r["performed_by"],
                r["action_timestamp"],
            ]
            for r in rows
        ]
        buf = build_xlsx_bytes(f"سجل التدقيق {month_str}", headers, excel_rows)
        return send_file(
            buf,
            as_attachment=True,
            download_name=f"audit_log_{month_str}.xlsx",
            mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )
    except psycopg2.Error as e:
        return jsonify({"success": False, "message": parse_pg_error(e)}), 500
    finally:
        cur.close()
        conn.close()


@app.route("/api/export/<list_key>", methods=["GET"])
def export_any_list_excel(list_key):
    conn = get_db()
    cur = conn.cursor()
    try:
        try:
            items = get_list_rows(cur, list_key)
        except KeyError:
            return jsonify({"success": False, "message": "نوع القائمة غير معروف."}), 400

        export_specs = {
            "facilities": (
                ["السجن", "المدينة", "التصنيف الأمني", "العنابر", "الزنازين", "السعة المفعلة", "النزلاء الحاليون", "نسبة الإشغال %"],
                [[x["prison_name"], x["city"], x["security_class"], x["total_wings"], x["total_cells"], x["configured_cell_beds"], x["current_inmates"], x["occupancy_percentage"]] for x in items],
                "مؤشرات الإشغال",
                "facilities_occupancy.xlsx",
            ),
            "inmates": (
                ["كود النزيل", "الرقم القومي", "الاسم الكامل", "العمر", "درجة الخطورة", "السجن", "العنبر", "الزنزانة", "الهواتف", "الحالة", "الملاحظات الطبية"],
                [[x["inmate_code"], x["national_id"], x["full_name"], x["age"], x["danger_level"], x["prison_name"] or "", x["wing_number"] or "", x["cell_number"] or "", x["phones"] or "", x["current_status"], x["medical_notes"] or ""] for x in items],
                "سجل النزلاء",
                "inmates_list.xlsx",
            ),
            "prisons": (
                ["رقم السجن", "اسم السجن", "المدينة", "الحي", "الشارع", "التصنيف الأمني", "السعة", "المأمور المسؤول", "رقم شارة المأمور"],
                [[x["prison_id"], x["prison_name"], x["city"], x["district"], x["street"], x["security_class"], x["total_capacity"], x["manager_name"] or "", x["manager_badge"] or ""] for x in items],
                "السجون",
                "prisons_list.xlsx",
            ),
            "wings": (
                ["السجن", "رقم العنبر", "اسم العنبر", "التخصص", "عدد الطوابق"],
                [[x["prison_name"], x["wing_number"], x["wing_name"], x["specialization"], x["floor_count"]] for x in items],
                "العنابر",
                "wings_list.xlsx",
            ),
            "cells": (
                ["السجن", "العنبر", "رقم الزنزانة", "النوع", "الإشغال الحالي", "السعة القصوى", "الحالة"],
                [[x["prison_name"], x["wing_number"], x["cell_number"], x["cell_type"], x["current_occupancy"], x["max_capacity"], x["cell_status"]] for x in items],
                "الزنازين",
                "cells_list.xlsx",
            ),
            "assignments": (
                ["رقم الحركة", "كود النزيل", "اسم النزيل", "حالة النزيل", "السجن", "العنبر", "الزنزانة", "تاريخ الدخول", "تاريخ الخروج", "السبب"],
                [[x["assignment_id"], x["inmate_code"], x["inmate_name"], x["inmate_status"], x["prison_name"], x["wing_number"], x["cell_number"], x["start_date"], x["end_date"] or "مقيم حالياً", x["transfer_reason"] or ""] for x in items],
                "حركات التسكين",
                "assignments_list.xlsx",
            ),
            "conflicts": (
                ["كود النزيل الأول", "اسم النزيل الأول", "كود النزيل الثاني", "اسم النزيل الثاني", "درجة الخطورة", "السبب", "التاريخ"],
                [[x["inmate_a_code"], x["inmate_a_name"], x["inmate_b_code"], x["inmate_b_name"], x["severity"], x["conflict_reason"], x["reported_date"]] for x in items],
                "الخصومات الأمنية",
                "conflicts_list.xlsx",
            ),
            "officers": (
                ["رقم الشارة", "الرتبة", "الاسم الكامل", "الرقم القومي", "السجن", "الوردية", "الراتب", "تاريخ التعيين"],
                [[x["badge_number"], x["military_rank"], x["full_name"], x["national_id"], x["prison_name"] or "", x["shift"], x["salary"], x["hire_date"]] for x in items],
                "الضباط والمأمورون",
                "officers_list.xlsx",
            ),
            "visitors": (
                ["الرقم القومي", "الاسم الكامل", "حالة التصريح الأمني", "آخر فحص", "المدينة", "الهواتف"],
                [[x["national_id"], x["full_name"], x["clearance_status"], x["last_check_date"] or "", x["city"] or "", x["phones"] or ""] for x in items],
                "الزوار",
                "visitors_list.xlsx",
            ),
            "visits": (
                ["رقم الزيارة", "التاريخ", "وقت البدء", "المدة (دقيقة)", "الزائر", "النزيل", "الضابط المشرف", "صلة القرابة", "الحالة"],
                [[x["visit_id"], x["visit_date"], x["start_time"], x["duration_minutes"], x["visitor_name"], x["inmate_name"], x["supervising_officer_name"], x["relation_to_inmate"], x["visit_status"]] for x in items],
                "سجل الزيارات",
                "visits_list.xlsx",
            ),
            "cases": (
                ["رقم القضية", "التهمة", "المحكمة", "تاريخ الحكم", "المدة (شهور)", "تاريخ التنفيذ", "الإفراج المتوقع", "عدد النزلاء"],
                [[x["case_number"], x["crime_type"], x["court_name"], x["verdict_date"], x["sentence_months"], x["admission_date"], x["expected_release"], x["linked_inmates_count"]] for x in items],
                "القضايا الجنائية",
                "cases_list.xlsx",
            ),
            "inmate_cases": (
                ["رقم القضية", "التهمة", "كود النزيل", "اسم النزيل", "الدور في الجريمة"],
                [[x["case_number"], x["crime_type"], x["inmate_code"], x["inmate_name"], x["role_in_crime"]] for x in items],
                "ربط القضايا",
                "inmate_cases_list.xlsx",
            ),
        }

        headers, rows, title, fname = export_specs[list_key]
        buf = build_xlsx_bytes(title, headers, rows)
        return send_file(
            buf,
            as_attachment=True,
            download_name=fname,
            mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )
    except psycopg2.Error as e:
        return jsonify({"success": False, "message": parse_pg_error(e)}), 500
    finally:
        cur.close()
        conn.close()


@app.route("/api/audit/<int:log_id>", methods=["PUT", "DELETE"])
def block_audit_mutation(log_id):
    return jsonify({
        "success": False,
        "message": "سجل التدقيق والمراقبة محمي بالكامل ولا يمكن تعديله أو حذفه نهائياً.",
    }), 403


def init_app_database():
    if not AUTO_INIT_SCHEMA:
        return
    conn = get_db()
    cur = conn.cursor()
    try:
        cleanup_occupancy_triggers_and_functions(cur)
        ensure_audit_table_and_protection(cur)
        conn.commit()
    except psycopg2.Error:
        conn.rollback()
    finally:
        cur.close()
        conn.close()


if __name__ == "__main__":
    init_app_database()
    app.run(host="127.0.0.1", port=5000, debug=False)