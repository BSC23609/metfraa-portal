"""Lightweight startup migrations for column additions.

Called from main.py on startup. Idempotent — safe to run every deploy.
Uses ALTER TABLE IF NOT EXISTS which never errors on existing schema.

Add new column additions here as we ship them.
"""
import logging
import time as _time
from sqlalchemy import text
from .database import engine

log = logging.getLogger(__name__)

# List of ALTER TABLE statements. Each is idempotent (IF NOT EXISTS).
# Add new ones at the bottom as features are shipped.
STARTUP_MIGRATIONS = [
    # --- 2A: task-report unlock support ---
    "ALTER TABLE unlock_requests ADD COLUMN IF NOT EXISTS kind VARCHAR(32) DEFAULT 'legacy_entry'",
    "ALTER TABLE unlock_requests ADD COLUMN IF NOT EXISTS decided_by_code VARCHAR(32)",
    # --- 5: monthly_reports columns ---
    "ALTER TABLE monthly_reports ADD COLUMN IF NOT EXISTS onedrive_path VARCHAR(1024)",
    "ALTER TABLE monthly_reports ADD COLUMN IF NOT EXISTS generated_by VARCHAR(255)",
    # --- 5-hotfix: kpis.target column (schema drift — original DB missing this) ---
    "ALTER TABLE kpis ADD COLUMN IF NOT EXISTS target FLOAT NOT NULL DEFAULT 0",
    # If your DB has monthly_target, copy it to target:
    "UPDATE kpis SET target = monthly_target WHERE target = 0 AND monthly_target IS NOT NULL",
    # --- 6-hotfix: legacy monthly_target column blocked new KPI inserts ---
    # Drop NOT NULL so new rows (which only write to `target`) can be inserted.
    # Optional: fully drop the column once you've verified no code reads it.
    "ALTER TABLE kpis ALTER COLUMN monthly_target DROP NOT NULL",
    # --- 6: KPI direction + bonus support ---
    "ALTER TABLE kpis ADD COLUMN IF NOT EXISTS direction VARCHAR(16) NOT NULL DEFAULT 'higher_better'",
    "ALTER TABLE kpis ADD COLUMN IF NOT EXISTS allow_bonus BOOLEAN NOT NULL DEFAULT FALSE",
    # Any future column additions go here.
]


# Some migrations are best-effort: if they reference columns/tables that don't
# exist, they should silently fail rather than crash startup.
OPTIONAL_MIGRATIONS = {
    "UPDATE kpis SET target = monthly_target WHERE target = 0 AND monthly_target IS NOT NULL",
    # monthly_target may not exist on fresh DBs — that's fine
    "ALTER TABLE kpis ALTER COLUMN monthly_target DROP NOT NULL",
}


# --- Expense parity Slice 0: advance chain, period lock, consolidation ---
EXPENSE_PARITY_MIGRATIONS = [
    "ALTER TABLE expense_submissions ADD COLUMN IF NOT EXISTS advance_stage VARCHAR(24)",
    "ALTER TABLE expense_submissions ADD COLUMN IF NOT EXISTS advance_hr_verified_by VARCHAR(200)",
    "ALTER TABLE expense_submissions ADD COLUMN IF NOT EXISTS advance_hr_verified_at VARCHAR(32)",
    "ALTER TABLE plant_labour_worklog ADD COLUMN IF NOT EXISTS stage VARCHAR(40)",
    "ALTER TABLE plant_contractor_worklog ADD COLUMN IF NOT EXISTS stage VARCHAR(40)",
    "ALTER TABLE expense_submissions ADD COLUMN IF NOT EXISTS advance_mgmt_approved_by VARCHAR(200)",
    "ALTER TABLE expense_submissions ADD COLUMN IF NOT EXISTS advance_mgmt_approved_at VARCHAR(32)",
    "ALTER TABLE expense_submissions ADD COLUMN IF NOT EXISTS advance_paid_by VARCHAR(200)",
    "ALTER TABLE expense_submissions ADD COLUMN IF NOT EXISTS advance_paid_at VARCHAR(32)",
    "ALTER TABLE expense_submissions ADD COLUMN IF NOT EXISTS trip_end_date VARCHAR(32)",
    "ALTER TABLE expense_submissions ADD COLUMN IF NOT EXISTS late_settlement BOOLEAN DEFAULT FALSE",
    "ALTER TABLE expense_submissions ADD COLUMN IF NOT EXISTS late_hours DOUBLE PRECISION",
    "ALTER TABLE expense_submissions ADD COLUMN IF NOT EXISTS differential_amount DOUBLE PRECISION",
    "ALTER TABLE expense_submissions ADD COLUMN IF NOT EXISTS deadline_bypass BOOLEAN DEFAULT FALSE",
    "ALTER TABLE expense_submissions ADD COLUMN IF NOT EXISTS purpose_category VARCHAR(32)",
    "ALTER TABLE expense_submissions ADD COLUMN IF NOT EXISTS purpose_other_reason TEXT",
    "CREATE INDEX IF NOT EXISTS ix_expense_submissions_advance_stage ON expense_submissions (advance_stage)",
    "CREATE INDEX IF NOT EXISTS ix_expense_submissions_purpose_category ON expense_submissions (purpose_category)",
    # Existing open advances predate the 3-stage chain; they sit at the pay step.
    "UPDATE expense_submissions SET advance_stage = 'accounts_pay' "
    "WHERE form_type = 'met_advance' AND status = 'advance_approved' AND advance_stage IS NULL",
]
EXPENSE_PARITY_MIGRATIONS += [
    "ALTER TABLE expense_monthly_payments ADD COLUMN IF NOT EXISTS email_sent_at VARCHAR(32)",
    "ALTER TABLE expense_monthly_payments ADD COLUMN IF NOT EXISTS email_error TEXT",
    "CREATE INDEX IF NOT EXISTS ix_expense_pending_uploads_token "
    "ON expense_pending_uploads (upload_token)",
]
# MonthlyReport.payload was declared on the model but never given a migration,
# so it exists in code and not in the database. Nothing reads or writes it
# today, but any query loading the whole model would fail on Postgres — the
# same class of break that took out the gatepass page.
MISC_MIGRATIONS = [
    "ALTER TABLE employee_access ADD COLUMN IF NOT EXISTS project_ops_admin BOOLEAN NOT NULL DEFAULT FALSE",
    "ALTER TABLE employee_access ADD COLUMN IF NOT EXISTS maint_admin BOOLEAN NOT NULL DEFAULT FALSE",
    "ALTER TABLE maint_pm_plans ADD COLUMN IF NOT EXISTS frequency VARCHAR(12)",
    "ALTER TABLE maint_pm_plans ADD COLUMN IF NOT EXISTS weekdays JSON",
    "ALTER TABLE maint_pm_plans ADD COLUMN IF NOT EXISTS day_of_month INTEGER",
    "ALTER TABLE maint_pm_plans ADD COLUMN IF NOT EXISTS quarter_months JSON",
    "ALTER TABLE maint_pm_plans ADD COLUMN IF NOT EXISTS start_date DATE",
    "ALTER TABLE maint_pm_plans ADD COLUMN IF NOT EXISTS end_date DATE",
    "ALTER TABLE plant_contractors ADD COLUMN IF NOT EXISTS ot_rate_per_half_hour DOUBLE PRECISION NOT NULL DEFAULT 50",
    "ALTER TABLE plant_labour ADD COLUMN IF NOT EXISTS working_hours DOUBLE PRECISION NOT NULL DEFAULT 8",
    "ALTER TABLE plant_labour ADD COLUMN IF NOT EXISTS ot_category VARCHAR(16) NOT NULL DEFAULT 'salary'",
    "ALTER TABLE plant_labour ADD COLUMN IF NOT EXISTS ot_flat_rate DOUBLE PRECISION NOT NULL DEFAULT 100",
    "ALTER TABLE plant_labour_worklog ADD COLUMN IF NOT EXISTS job_id INTEGER",
    "ALTER TABLE plant_contractor_worklog ADD COLUMN IF NOT EXISTS job_id INTEGER",
    "ALTER TABLE plant_contractors ADD COLUMN IF NOT EXISTS working_hours DOUBLE PRECISION NOT NULL DEFAULT 8",
    "ALTER TABLE plant_labour_attendance ADD COLUMN IF NOT EXISTS ot_hours DOUBLE PRECISION NOT NULL DEFAULT 0",
    "ALTER TABLE plant_contractor_attendance ADD COLUMN IF NOT EXISTS ot_hours DOUBLE PRECISION NOT NULL DEFAULT 0",
    "ALTER TABLE plant_contractor_attendance ADD COLUMN IF NOT EXISTS absent_skilled INTEGER NOT NULL DEFAULT 0",
    "ALTER TABLE plant_contractor_attendance ADD COLUMN IF NOT EXISTS absent_helper INTEGER NOT NULL DEFAULT 0",
    "ALTER TABLE plant_contractor_attendance ADD COLUMN IF NOT EXISTS half1_skilled INTEGER NOT NULL DEFAULT 0",
    "ALTER TABLE plant_contractor_attendance ADD COLUMN IF NOT EXISTS half1_helper INTEGER NOT NULL DEFAULT 0",
    "ALTER TABLE plant_contractor_attendance ADD COLUMN IF NOT EXISTS half2_skilled INTEGER NOT NULL DEFAULT 0",
    "ALTER TABLE plant_contractor_attendance ADD COLUMN IF NOT EXISTS half2_helper INTEGER NOT NULL DEFAULT 0",
    "ALTER TABLE plant_contractor_attendance ADD COLUMN IF NOT EXISTS absent_remarks TEXT",
    "ALTER TABLE plant_contractor_attendance ADD COLUMN IF NOT EXISTS half1_remarks TEXT",
    "ALTER TABLE plant_contractor_attendance ADD COLUMN IF NOT EXISTS half2_remarks TEXT",
    "ALTER TABLE plant_labour_attendance ADD COLUMN IF NOT EXISTS half_part INTEGER",
    "ALTER TABLE plant_labour_attendance ADD COLUMN IF NOT EXISTS ot BOOLEAN NOT NULL DEFAULT FALSE",
    "ALTER TABLE plant_labour_attendance ADD COLUMN IF NOT EXISTS ot_till VARCHAR(5)",
    "ALTER TABLE plant_labour_attendance ADD COLUMN IF NOT EXISTS ot_half_hours INTEGER NOT NULL DEFAULT 0",
    "ALTER TABLE plant_labour_attendance ADD COLUMN IF NOT EXISTS ot_amount DOUBLE PRECISION NOT NULL DEFAULT 0",
    "ALTER TABLE plant_contractor_attendance ADD COLUMN IF NOT EXISTS ot BOOLEAN NOT NULL DEFAULT FALSE",
    "ALTER TABLE plant_contractor_attendance ADD COLUMN IF NOT EXISTS ot_persons INTEGER NOT NULL DEFAULT 0",
    "ALTER TABLE plant_contractor_attendance ADD COLUMN IF NOT EXISTS ot_till VARCHAR(5)",
    "ALTER TABLE plant_contractor_attendance ADD COLUMN IF NOT EXISTS ot_half_hours INTEGER NOT NULL DEFAULT 0",
    "ALTER TABLE plant_contractor_attendance ADD COLUMN IF NOT EXISTS ot_amount DOUBLE PRECISION NOT NULL DEFAULT 0",
    "ALTER TABLE plant_contractor_attendance ADD COLUMN IF NOT EXISTS ot_sessions JSON",
    "ALTER TABLE maint_events ADD COLUMN IF NOT EXISTS operator VARCHAR(255)",
    "ALTER TABLE maint_events ADD COLUMN IF NOT EXISTS repaired_by VARCHAR(255)",
    "ALTER TABLE employee_access ADD COLUMN IF NOT EXISTS plant_admin "
    "BOOLEAN NOT NULL DEFAULT FALSE",
    "ALTER TABLE expense_consolidated_reports ADD COLUMN IF NOT EXISTS "
    "pdf_render_version INTEGER",
    # Allow more than one consolidated report per employee+month, so the
    # approved claims can be sent now and later-approved stragglers go in a
    # follow-up report. A submission is still only ever in one live report.
    "ALTER TABLE expense_consolidated_reports DROP CONSTRAINT IF EXISTS "
    "uq_expense_consolidated_employee_period",
    "ALTER TABLE monthly_reports ADD COLUMN IF NOT EXISTS payload JSONB",
]

GATEPASS_MIGRATIONS = [
    "ALTER TABLE employee_access ADD COLUMN IF NOT EXISTS gatepass_admin "
    "BOOLEAN NOT NULL DEFAULT FALSE",
    "CREATE INDEX IF NOT EXISTS idx_gp_emp_approver "
    "ON gatepass_employee_approvers (approver_emp_id)",
    "ALTER TABLE outpass_requests ADD COLUMN IF NOT EXISTS action_token VARCHAR(64)",
    "ALTER TABLE outpass_requests ADD COLUMN IF NOT EXISTS pdf_token VARCHAR(64)",
    "ALTER TABLE outpass_requests ADD COLUMN IF NOT EXISTS return_token VARCHAR(64)",
    "ALTER TABLE outpass_requests ADD COLUMN IF NOT EXISTS returned_via VARCHAR(16)",
    "ALTER TABLE outpass_requests ADD COLUMN IF NOT EXISTS return_verified BOOLEAN DEFAULT FALSE",
    "ALTER TABLE outpass_requests ADD COLUMN IF NOT EXISTS return_lat DOUBLE PRECISION",
    "ALTER TABLE outpass_requests ADD COLUMN IF NOT EXISTS return_lng DOUBLE PRECISION",
    "ALTER TABLE outpass_requests ADD COLUMN IF NOT EXISTS return_accuracy_m DOUBLE PRECISION",
    "ALTER TABLE outpass_requests ADD COLUMN IF NOT EXISTS return_distance_m INTEGER",
    "CREATE INDEX IF NOT EXISTS idx_outpass_return_token ON outpass_requests(return_token)",
    "CREATE INDEX IF NOT EXISTS idx_outpass_action_token ON outpass_requests(action_token)",
    "CREATE INDEX IF NOT EXISTS idx_outpass_pdf_token ON outpass_requests(pdf_token)",
    "CREATE INDEX IF NOT EXISTS idx_wa_log_created ON wa_log(created_at DESC)",
    "CREATE INDEX IF NOT EXISTS idx_outpass_open ON outpass_requests(returned_at) "
    "WHERE returned_at IS NULL",
    "CREATE INDEX IF NOT EXISTS idx_outpass_expected ON outpass_requests(expected_back_at)",
]
STARTUP_MIGRATIONS = (STARTUP_MIGRATIONS + EXPENSE_PARITY_MIGRATIONS
                      + GATEPASS_MIGRATIONS + MISC_MIGRATIONS)

# --- self-service OTP password reset ---
# CREATE TABLE IF NOT EXISTS so the table self-heals on every boot without the
# INIT_DB dance (Base.metadata.create_all is skipped on Vercel unless INIT_DB
# is set). Types mirror models.PasswordOtp.
OTP_MIGRATIONS = [
    "CREATE TABLE IF NOT EXISTS password_otps ("
    " id SERIAL PRIMARY KEY,"
    " employee_id INTEGER NOT NULL REFERENCES employees(id) ON DELETE CASCADE,"
    " flow_token VARCHAR(64) UNIQUE NOT NULL,"
    " code_hash VARCHAR(255) NOT NULL,"
    " expires_at TIMESTAMP NOT NULL,"
    " attempts INTEGER NOT NULL DEFAULT 0,"
    " verified_at TIMESTAMP,"
    " reset_token VARCHAR(64),"
    " reset_expires_at TIMESTAMP,"
    " consumed_at TIMESTAMP,"
    " created_at TIMESTAMP NOT NULL DEFAULT now())",
    "CREATE INDEX IF NOT EXISTS idx_password_otps_flow ON password_otps(flow_token)",
    "CREATE INDEX IF NOT EXISTS idx_password_otps_reset ON password_otps(reset_token)",
    "CREATE INDEX IF NOT EXISTS idx_password_otps_emp ON password_otps(employee_id)",
]
STARTUP_MIGRATIONS = STARTUP_MIGRATIONS + OTP_MIGRATIONS

# Spare parts inventory register. Types mirror models.MaintSparePart.
SPARES_MIGRATIONS = [
    "CREATE TABLE IF NOT EXISTS maint_spare_parts ("
    " id SERIAL PRIMARY KEY,"
    " part_code VARCHAR(60),"
    " part_name VARCHAR(255) NOT NULL,"
    " machine VARCHAR(255),"
    " manufacturer VARCHAR(255),"
    " unit VARCHAR(20),"
    " opening_qty DOUBLE PRECISION NOT NULL DEFAULT 0,"
    " qty_in DOUBLE PRECISION NOT NULL DEFAULT 0,"
    " qty_out DOUBLE PRECISION NOT NULL DEFAULT 0,"
    " min_stock_level DOUBLE PRECISION NOT NULL DEFAULT 0,"
    " unit_price DOUBLE PRECISION NOT NULL DEFAULT 0,"
    " supplier VARCHAR(255),"
    " last_purchase_date DATE,"
    " active BOOLEAN NOT NULL DEFAULT TRUE,"
    " created_at TIMESTAMP DEFAULT now(),"
    " updated_at TIMESTAMP DEFAULT now())",
    "CREATE INDEX IF NOT EXISTS idx_spare_parts_code ON maint_spare_parts(part_code)",
    "CREATE INDEX IF NOT EXISTS idx_spare_parts_active ON maint_spare_parts(active)",
    "ALTER TABLE maint_spare_parts ADD COLUMN IF NOT EXISTS reorder_alerted BOOLEAN NOT NULL DEFAULT FALSE",
    "ALTER TABLE maint_spare_parts ADD COLUMN IF NOT EXISTS store_location VARCHAR(255)",
    "ALTER TABLE maint_events ADD COLUMN IF NOT EXISTS parts_detail JSON",
    "ALTER TABLE maint_events ADD COLUMN IF NOT EXISTS ref_no VARCHAR(40)",
    "ALTER TABLE maint_events ADD COLUMN IF NOT EXISTS start_time VARCHAR(8)",
    "ALTER TABLE maint_events ADD COLUMN IF NOT EXISTS end_time VARCHAR(8)",
    "CREATE INDEX IF NOT EXISTS idx_maint_events_ref ON maint_events(ref_no)",
]
STARTUP_MIGRATIONS = STARTUP_MIGRATIONS + SPARES_MIGRATIONS

# Preventive Maintenance check-sheets. Mirror models.MaintPmChecklistItem / MaintPmCheck.
PM_CHECKLIST_MIGRATIONS = [
    "CREATE TABLE IF NOT EXISTS maint_pm_checklist_items ("
    " id SERIAL PRIMARY KEY,"
    " machine VARCHAR(120) NOT NULL,"
    " sn INTEGER,"
    " check_point TEXT NOT NULL,"
    " standard VARCHAR(255),"
    " frequency VARCHAR(4) DEFAULT 'M',"
    " sort_order INTEGER NOT NULL DEFAULT 0,"
    " active BOOLEAN NOT NULL DEFAULT TRUE)",
    "CREATE INDEX IF NOT EXISTS idx_pm_checklist_machine ON maint_pm_checklist_items(machine)",
    "CREATE TABLE IF NOT EXISTS maint_pm_checks ("
    " id SERIAL PRIMARY KEY,"
    " machine VARCHAR(120) NOT NULL,"
    " asset_id INTEGER REFERENCES maint_assets(id),"
    " check_date DATE NOT NULL,"
    " frequency VARCHAR(4) DEFAULT 'M',"
    " results JSON,"
    " inspected_by VARCHAR(120),"
    " verified_by VARCHAR(120),"
    " reviewed_by VARCHAR(120),"
    " approved_by VARCHAR(120),"
    " remarks TEXT,"
    " event_id INTEGER REFERENCES maint_events(id),"
    " created_by VARCHAR(120),"
    " created_at TIMESTAMP DEFAULT now())",
    "CREATE INDEX IF NOT EXISTS idx_pm_checks_machine ON maint_pm_checks(machine)",
    "CREATE INDEX IF NOT EXISTS idx_pm_checks_date ON maint_pm_checks(check_date)",
]
STARTUP_MIGRATIONS = STARTUP_MIGRATIONS + PM_CHECKLIST_MIGRATIONS

# Spare parts purchase indents. Mirror models.MaintIndent.
INDENT_MIGRATIONS = [
    "CREATE TABLE IF NOT EXISTS maint_indents ("
    " id SERIAL PRIMARY KEY,"
    " indent_no VARCHAR(40) UNIQUE,"
    " date_of_request DATE,"
    " department VARCHAR(160),"
    " requested_by VARCHAR(200),"
    " contact VARCHAR(200),"
    " purpose VARCHAR(80),"
    " purpose_other VARCHAR(200),"
    " required_by DATE,"
    " items JSON,"
    " remarks TEXT,"
    " status VARCHAR(30) NOT NULL DEFAULT 'Open',"
    " notified BOOLEAN NOT NULL DEFAULT FALSE,"
    " notified_at TIMESTAMP,"
    " created_by VARCHAR(120),"
    " created_at TIMESTAMP DEFAULT now(),"
    " updated_at TIMESTAMP DEFAULT now())",
    "CREATE INDEX IF NOT EXISTS idx_indent_no ON maint_indents(indent_no)",
]
STARTUP_MIGRATIONS = STARTUP_MIGRATIONS + INDENT_MIGRATIONS


SALES_TRAINING_MIGRATIONS = [
    "CREATE TABLE IF NOT EXISTS sales_lessons ("
    " id SERIAL PRIMARY KEY,"
    " code VARCHAR(40) UNIQUE,"
    " track VARCHAR(80) NOT NULL,"
    " track_order INTEGER NOT NULL DEFAULT 0,"
    " sort_order INTEGER NOT NULL DEFAULT 0,"
    " title VARCHAR(200) NOT NULL,"
    " summary VARCHAR(300),"
    " body TEXT,"
    " est_minutes INTEGER DEFAULT 5,"
    " level VARCHAR(24) DEFAULT 'All levels',"
    " active BOOLEAN NOT NULL DEFAULT TRUE,"
    " created_at TIMESTAMP DEFAULT now())",
    "CREATE INDEX IF NOT EXISTS idx_sales_lesson_code ON sales_lessons(code)",
    "CREATE TABLE IF NOT EXISTS sales_quiz_questions ("
    " id SERIAL PRIMARY KEY,"
    " code VARCHAR(40) UNIQUE,"
    " sort_order INTEGER NOT NULL DEFAULT 0,"
    " question TEXT NOT NULL,"
    " options JSON,"
    " correct_id VARCHAR(8) NOT NULL,"
    " explanation TEXT,"
    " active BOOLEAN NOT NULL DEFAULT TRUE)",
    "CREATE TABLE IF NOT EXISTS sales_lesson_progress ("
    " id SERIAL PRIMARY KEY,"
    " employee_id INTEGER NOT NULL REFERENCES employees(id),"
    " lesson_id INTEGER NOT NULL REFERENCES sales_lessons(id),"
    " completed_at TIMESTAMP DEFAULT now(),"
    " CONSTRAINT uq_sales_progress UNIQUE (employee_id, lesson_id))",
    "CREATE INDEX IF NOT EXISTS idx_sales_progress_emp ON sales_lesson_progress(employee_id)",
    "CREATE TABLE IF NOT EXISTS sales_quiz_attempts ("
    " id SERIAL PRIMARY KEY,"
    " employee_id INTEGER NOT NULL REFERENCES employees(id),"
    " score INTEGER NOT NULL DEFAULT 0,"
    " total INTEGER NOT NULL DEFAULT 0,"
    " answers JSON,"
    " attempted_at TIMESTAMP DEFAULT now())",
    "CREATE INDEX IF NOT EXISTS idx_sales_attempt_emp ON sales_quiz_attempts(employee_id)",
]
STARTUP_MIGRATIONS = STARTUP_MIGRATIONS + SALES_TRAINING_MIGRATIONS


DESIGN_TRAINING_MIGRATIONS = [
    "CREATE TABLE IF NOT EXISTS design_lessons ("
    " id SERIAL PRIMARY KEY,"
    " code VARCHAR(40) UNIQUE,"
    " track VARCHAR(80) NOT NULL,"
    " track_order INTEGER NOT NULL DEFAULT 0,"
    " sort_order INTEGER NOT NULL DEFAULT 0,"
    " title VARCHAR(200) NOT NULL,"
    " summary VARCHAR(300),"
    " body TEXT,"
    " est_minutes INTEGER DEFAULT 5,"
    " level VARCHAR(24) DEFAULT 'All levels',"
    " active BOOLEAN NOT NULL DEFAULT TRUE,"
    " created_at TIMESTAMP DEFAULT now())",
    "CREATE INDEX IF NOT EXISTS idx_design_lesson_code ON design_lessons(code)",
    "CREATE TABLE IF NOT EXISTS design_quiz_questions ("
    " id SERIAL PRIMARY KEY,"
    " code VARCHAR(40) UNIQUE,"
    " sort_order INTEGER NOT NULL DEFAULT 0,"
    " question TEXT NOT NULL,"
    " options JSON,"
    " correct_id VARCHAR(8) NOT NULL,"
    " explanation TEXT,"
    " active BOOLEAN NOT NULL DEFAULT TRUE)",
    "CREATE TABLE IF NOT EXISTS design_lesson_progress ("
    " id SERIAL PRIMARY KEY,"
    " employee_id INTEGER NOT NULL REFERENCES employees(id),"
    " lesson_id INTEGER NOT NULL REFERENCES design_lessons(id),"
    " completed_at TIMESTAMP DEFAULT now(),"
    " CONSTRAINT uq_design_progress UNIQUE (employee_id, lesson_id))",
    "CREATE INDEX IF NOT EXISTS idx_design_progress_emp ON design_lesson_progress(employee_id)",
    "CREATE TABLE IF NOT EXISTS design_quiz_attempts ("
    " id SERIAL PRIMARY KEY,"
    " employee_id INTEGER NOT NULL REFERENCES employees(id),"
    " score INTEGER NOT NULL DEFAULT 0,"
    " total INTEGER NOT NULL DEFAULT 0,"
    " answers JSON,"
    " attempted_at TIMESTAMP DEFAULT now())",
    "CREATE INDEX IF NOT EXISTS idx_design_attempt_emp ON design_quiz_attempts(employee_id)",
]
STARTUP_MIGRATIONS = STARTUP_MIGRATIONS + DESIGN_TRAINING_MIGRATIONS


CRM_MIGRATIONS = [
    "CREATE TABLE IF NOT EXISTS crm_leads ("
    " id SERIAL PRIMARY KEY,"
    " company VARCHAR(200),"
    " contact_name VARCHAR(160),"
    " phone VARCHAR(40),"
    " email VARCHAR(160),"
    " designation VARCHAR(120),"
    " source VARCHAR(40),"
    " location VARCHAR(160),"
    " stage VARCHAR(30) NOT NULL DEFAULT 'New',"
    " owner VARCHAR(120),"
    " est_value DOUBLE PRECISION,"
    " next_follow_up DATE,"
    " notes TEXT,"
    " lost_reason VARCHAR(300),"
    " created_by VARCHAR(120),"
    " created_at TIMESTAMP DEFAULT now(),"
    " updated_at TIMESTAMP DEFAULT now())",
    "CREATE INDEX IF NOT EXISTS idx_crm_lead_stage ON crm_leads(stage)",
    "CREATE TABLE IF NOT EXISTS crm_enquiries ("
    " id SERIAL PRIMARY KEY,"
    " enquiry_no VARCHAR(40) UNIQUE,"
    " lead_id INTEGER REFERENCES crm_leads(id),"
    " date DATE,"
    " building_use VARCHAR(160),"
    " length_m DOUBLE PRECISION,"
    " width_m DOUBLE PRECISION,"
    " eave_height_m DOUBLE PRECISION,"
    " bay_spacing_m DOUBLE PRECISION,"
    " clear_span BOOLEAN DEFAULT FALSE,"
    " crane BOOLEAN DEFAULT FALSE,"
    " crane_capacity VARCHAR(60),"
    " mezzanine BOOLEAN DEFAULT FALSE,"
    " cladding VARCHAR(200),"
    " location VARCHAR(160),"
    " required_by DATE,"
    " budget DOUBLE PRECISION,"
    " status VARCHAR(30) NOT NULL DEFAULT 'Open',"
    " notes TEXT,"
    " created_by VARCHAR(120),"
    " created_at TIMESTAMP DEFAULT now())",
    "CREATE INDEX IF NOT EXISTS idx_crm_enq_lead ON crm_enquiries(lead_id)",
    "CREATE TABLE IF NOT EXISTS crm_quotations ("
    " id SERIAL PRIMARY KEY,"
    " quote_no VARCHAR(40) UNIQUE,"
    " lead_id INTEGER REFERENCES crm_leads(id),"
    " enquiry_id INTEGER REFERENCES crm_enquiries(id),"
    " date DATE,"
    " valid_until DATE,"
    " customer_company VARCHAR(200),"
    " customer_name VARCHAR(160),"
    " customer_address TEXT,"
    " customer_contact VARCHAR(160),"
    " project VARCHAR(200),"
    " items JSON,"
    " discount DOUBLE PRECISION DEFAULT 0,"
    " gst_pct DOUBLE PRECISION DEFAULT 18,"
    " subtotal DOUBLE PRECISION DEFAULT 0,"
    " gst_amount DOUBLE PRECISION DEFAULT 0,"
    " total DOUBLE PRECISION DEFAULT 0,"
    " terms TEXT,"
    " status VARCHAR(30) NOT NULL DEFAULT 'Draft',"
    " sent_at TIMESTAMP,"
    " sent_to VARCHAR(200),"
    " created_by VARCHAR(120),"
    " created_at TIMESTAMP DEFAULT now(),"
    " updated_at TIMESTAMP DEFAULT now())",
    "CREATE INDEX IF NOT EXISTS idx_crm_quote_lead ON crm_quotations(lead_id)",
    "CREATE TABLE IF NOT EXISTS crm_enquiry_docs ("
    " id SERIAL PRIMARY KEY,"
    " enquiry_id INTEGER NOT NULL REFERENCES crm_enquiries(id),"
    " filename VARCHAR(300) NOT NULL,"
    " mime_type VARCHAR(100) DEFAULT 'application/octet-stream',"
    " size_bytes INTEGER DEFAULT 0,"
    " content BYTEA NOT NULL,"
    " uploaded_by VARCHAR(120),"
    " uploaded_at TIMESTAMP DEFAULT now())",
    "CREATE INDEX IF NOT EXISTS idx_crm_doc_enq ON crm_enquiry_docs(enquiry_id)",
    "CREATE TABLE IF NOT EXISTS crm_ledger_forms ("
    " id SERIAL PRIMARY KEY,"
    " ref VARCHAR(40) UNIQUE,"
    " token VARCHAR(40) UNIQUE,"
    " lead_id INTEGER REFERENCES crm_leads(id),"
    " quotation_id INTEGER REFERENCES crm_quotations(id),"
    " status VARCHAR(20) NOT NULL DEFAULT 'link_sent',"
    " company_name VARCHAR(200), company_type VARCHAR(160),"
    " contact_number VARCHAR(60), email VARCHAR(160), contact_person VARCHAR(160),"
    " type_of_buyer JSON, type_of_buyer_other VARCHAR(160),"
    " industry_segment VARCHAR(120), industry_segment_other VARCHAR(120),"
    " usage VARCHAR(40),"
    " billing_address TEXT, billing_pincode VARCHAR(20), billing_district VARCHAR(120),"
    " billing_state VARCHAR(120), billing_gstin VARCHAR(20), company_reg_type VARCHAR(60),"
    " bank_trade_name VARCHAR(200), bank_account_number VARCHAR(60), ifsc_code VARCHAR(20),"
    " shipping_same BOOLEAN DEFAULT FALSE, shipping_trade_name VARCHAR(200),"
    " shipping_address TEXT, shipping_pincode VARCHAR(20), shipping_district VARCHAR(120),"
    " shipping_state VARCHAR(120), shipping_gstin VARCHAR(20),"
    " remarks TEXT, reviewed_by VARCHAR(120), created_by VARCHAR(120),"
    " created_at TIMESTAMP DEFAULT now(), submitted_at TIMESTAMP,"
    " updated_at TIMESTAMP DEFAULT now())",
    "CREATE INDEX IF NOT EXISTS idx_crm_ledger_status ON crm_ledger_forms(status)",
    "CREATE TABLE IF NOT EXISTS crm_ledger_docs ("
    " id SERIAL PRIMARY KEY,"
    " ledger_id INTEGER NOT NULL REFERENCES crm_ledger_forms(id),"
    " kind VARCHAR(30),"
    " filename VARCHAR(300) NOT NULL,"
    " mime_type VARCHAR(100) DEFAULT 'application/octet-stream',"
    " size_bytes INTEGER DEFAULT 0,"
    " content BYTEA NOT NULL,"
    " uploaded_at TIMESTAMP DEFAULT now())",
    "CREATE INDEX IF NOT EXISTS idx_crm_ledger_doc ON crm_ledger_docs(ledger_id)",
]
STARTUP_MIGRATIONS = STARTUP_MIGRATIONS + CRM_MIGRATIONS


# --- Plant labour join date (fixes new joiners being marked present for days
# before they joined). Add the column and backfill start_date from created_at
# for existing labour. This is non-destructive. The one-time cleanup of the
# phantom pre-join attendance rows is a separate, admin-triggered action in the
# app (see plant.py: /api/labour/prejoin-audit and /prejoin-cleanup) so a
# person reviews and runs it, rather than deleting payroll data on deploy. ---
PLANT_JOINDATE_MIGRATIONS = [
    "ALTER TABLE plant_labour ADD COLUMN IF NOT EXISTS start_date DATE",
    "UPDATE plant_labour SET start_date = created_at::date "
    "WHERE start_date IS NULL AND created_at IS NOT NULL",
]
# Best-effort: skip quietly if plant_labour has no created_at on this DB.
OPTIONAL_MIGRATIONS = OPTIONAL_MIGRATIONS | {
    "UPDATE plant_labour SET start_date = created_at::date "
    "WHERE start_date IS NULL AND created_at IS NOT NULL",
}
STARTUP_MIGRATIONS = STARTUP_MIGRATIONS + PLANT_JOINDATE_MIGRATIONS

# Project Operations payroll (Slice 5): make PF %, ESI % and the pay-week
# start day editable per site on the existing pw_sites table.
PW_PAYROLL_CFG_MIGRATIONS = [
    "ALTER TABLE pw_sites ADD COLUMN IF NOT EXISTS pf_pct DOUBLE PRECISION DEFAULT 12",
    "ALTER TABLE pw_sites ADD COLUMN IF NOT EXISTS esi_pct DOUBLE PRECISION DEFAULT 0.75",
    "ALTER TABLE pw_sites ADD COLUMN IF NOT EXISTS week_start_dow INTEGER DEFAULT 5",
]
STARTUP_MIGRATIONS = STARTUP_MIGRATIONS + PW_PAYROLL_CFG_MIGRATIONS

# Project Operations full port: per-site rates, site dates, bill receipts.
PW_SITEWORKS_FULL_MIGRATIONS = [
    "ALTER TABLE pw_sites ADD COLUMN IF NOT EXISTS own_rates BOOLEAN DEFAULT FALSE",
    "ALTER TABLE pw_sites ADD COLUMN IF NOT EXISTS rates_json TEXT",
    "ALTER TABLE pw_sites ADD COLUMN IF NOT EXISTS start_date DATE",
    "ALTER TABLE pw_sites ADD COLUMN IF NOT EXISTS end_date DATE",
    "ALTER TABLE pw_bills ADD COLUMN IF NOT EXISTS received DOUBLE PRECISION DEFAULT 0",
    "ALTER TABLE pw_config ADD COLUMN IF NOT EXISTS show_peb BOOLEAN DEFAULT FALSE",
    "ALTER TABLE employee_access ADD COLUMN IF NOT EXISTS pw_verifier BOOLEAN NOT NULL DEFAULT FALSE",
    "ALTER TABLE employee_access ADD COLUMN IF NOT EXISTS pw_approver BOOLEAN NOT NULL DEFAULT FALSE",
    "ALTER TABLE pw_attn ADD COLUMN IF NOT EXISTS in_time VARCHAR(20)",
    "ALTER TABLE pw_attn ADD COLUMN IF NOT EXISTS out_time VARCHAR(20)",
    "ALTER TABLE pw_attn ADD COLUMN IF NOT EXISTS hrs_per_head DOUBLE PRECISION DEFAULT 8",
    "ALTER TABLE pw_attn ADD COLUMN IF NOT EXISTS total_hrs DOUBLE PRECISION DEFAULT 0",
    "ALTER TABLE pw_attn ALTER COLUMN note TYPE TEXT",
    "ALTER TABLE pw_machines ADD COLUMN IF NOT EXISTS vendor_id INTEGER",
    "ALTER TABLE pw_mac_usage ADD COLUMN IF NOT EXISTS vendor_id INTEGER",
    "ALTER TABLE pw_materials ADD COLUMN IF NOT EXISTS grade VARCHAR(160)",
    "ALTER TABLE pw_con_bills ADD COLUMN IF NOT EXISTS module VARCHAR(12) DEFAULT 'peb'",
    "ALTER TABLE pw_mat_moves ADD COLUMN IF NOT EXISTS photo_path VARCHAR(512)",
    "ALTER TABLE pw_mat_moves ADD COLUMN IF NOT EXISTS doc_path VARCHAR(512)",
    "ALTER TABLE pw_mat_moves ADD COLUMN IF NOT EXISTS doc_name VARCHAR(200)",
]
STARTUP_MIGRATIONS = STARTUP_MIGRATIONS + PW_SITEWORKS_FULL_MIGRATIONS


def run_startup_migrations() -> None:
    """Apply pending column additions. Runs on every startup — safe.

    Each statement runs in its own transaction so a failure on one doesn't
    prevent the others from running.
    """
    # One connection for every statement. Under NullPool (serverless) a fresh
    # engine.begin() per statement opens a new TLS connection to Neon, so 12
    # statements meant 12 round-trip handshakes on every cold start.
    _t0 = _time.time()
    with engine.connect() as conn:
        for stmt in STARTUP_MIGRATIONS:
            try:
                with conn.begin():
                    conn.execute(text(stmt))
                log.info(f"[migrate] applied: {stmt[:100]}")
            except Exception as e:
                # Optional migrations (like the monthly_target copy) can fail silently
                if stmt in OPTIONAL_MIGRATIONS:
                    log.info(f"[migrate] optional skipped: {stmt[:100]} — {e}")
                else:
                    log.error(f"[migrate] FAILED: {stmt} — {e}")
    log.warning(
        f"[migrate] startup migrations ran in {_time.time() - _t0:.2f}s. "
        "This runs on EVERY cold start while INIT_DB is set — "
        "unset INIT_DB in Vercel now that the schema is current."
    )


# ============================================================
# Automatic, signature-gated schema sync (replaces the INIT_DB dance).
#
# Instead of a human setting INIT_DB=true, deploying, then unsetting it, the
# app fingerprints the schema (the migration list + the set of model tables).
# On cold start it compares that fingerprint against the last-applied one stored
# in app_schema_meta. If unchanged it does nothing but one quick SELECT; if a
# table or migration was added/changed, it runs create_all + the migrations once
# and records the new fingerprint. No env toggling, and it is self-applying on
# the first request after any schema change ships.
# ============================================================
import hashlib as _hashlib


def schema_signature() -> str:
    from .database import Base
    parts = list(STARTUP_MIGRATIONS) + sorted(Base.metadata.tables.keys())
    return _hashlib.sha256("||".join(parts).encode("utf-8")).hexdigest()[:16]


def ensure_schema(force: bool = False) -> bool:
    """Create missing tables + apply migrations only when the schema fingerprint
    changed (or force=True). Returns True if it actually applied anything, so the
    caller can run the one-time seeds in the same pass. Never raises."""
    from .database import Base
    sig = schema_signature()
    current = None
    try:
        with engine.begin() as conn:
            conn.execute(text(
                "CREATE TABLE IF NOT EXISTS app_schema_meta "
                "(k VARCHAR(64) PRIMARY KEY, v VARCHAR(128))"))
            current = conn.execute(
                text("SELECT v FROM app_schema_meta WHERE k='schema_sig'")).scalar()
    except Exception as e:
        log.warning("[schema] meta check failed, will attempt apply: %s", e)

    # One-time data fixes, guarded by a marker so they run exactly once each,
    # independent of the schema fingerprint (and never undo a later user change).
    try:
        with engine.begin() as conn:
            done = conn.execute(
                text("SELECT v FROM app_schema_meta WHERE k='peb_hidden_v1'")).scalar()
            if not done:
                try:
                    conn.execute(text("UPDATE pw_config SET show_peb = FALSE"))
                except Exception:
                    pass  # pw_config may not exist yet on a fresh DB
                conn.execute(text(
                    "INSERT INTO app_schema_meta (k, v) VALUES ('peb_hidden_v1','1') "
                    "ON CONFLICT (k) DO UPDATE SET v='1'"))
                log.info("[schema] one-time: PM-PEB tile hidden by default")
    except Exception as e:
        log.warning("[schema] one-time fixes failed: %s", e)

    if not force and current == sig:
        return False  # already current — fast path, nothing to do

    try:
        Base.metadata.create_all(bind=engine)
    except Exception as e:
        log.error("[schema] create_all failed: %s", e)
    try:
        run_startup_migrations()
    except Exception as e:
        log.error("[schema] migrations failed: %s", e)
    try:
        with engine.begin() as conn:
            conn.execute(text(
                "INSERT INTO app_schema_meta (k, v) VALUES ('schema_sig', :v) "
                "ON CONFLICT (k) DO UPDATE SET v = :v"), {"v": sig})
    except Exception as e:
        log.warning("[schema] could not record fingerprint: %s", e)
    log.warning("[schema] applied schema sync (sig=%s)", sig)
    return True
