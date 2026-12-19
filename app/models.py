"""SQLAlchemy models for Metfraa KPI Tracker."""

from datetime import datetime
from sqlalchemy import (
    Column, Integer, String, Float, Date, DateTime, Boolean, Text, LargeBinary,
    ForeignKey, JSON, UniqueConstraint,
)
from sqlalchemy.orm import relationship
from .database import Base


class Employee(Base):
    __tablename__ = "employees"

    id = Column(Integer, primary_key=True, index=True)

    # --- Login credentials ---
    employee_code = Column(String(32), unique=True, nullable=False, index=True)
    password_hash = Column(String(255), nullable=False)
    must_reset_password = Column(Boolean, default=True, nullable=False)

    # --- Identity ---
    name = Column(String(255), nullable=False)
    email = Column(String(255), nullable=True, index=True)
    phone = Column(String(32), nullable=True)
    designation = Column(String(255), nullable=True)
    department = Column(String(255), nullable=True)
    reports_to = Column(String(255), nullable=True)

    # --- Permissions ---
    is_admin = Column(Boolean, default=False, nullable=False)
    is_active = Column(Boolean, default=True, nullable=False)
    can_submit_task_report = Column(Boolean, default=True, nullable=False)

    # --- Metadata ---
    created_at = Column(DateTime, default=datetime.utcnow)
    last_login_at = Column(DateTime, nullable=True)

    jrr_text = Column(Text, nullable=True)

    kpis = relationship("KPI", back_populates="employee", cascade="all, delete-orphan")


class KPI(Base):
    __tablename__ = "kpis"

    id = Column(Integer, primary_key=True, index=True)
    employee_id = Column(Integer, ForeignKey("employees.id", ondelete="CASCADE"), nullable=False, index=True)

    name = Column(String(500), nullable=False)
    unit = Column(String(64), nullable=False, default="Count")
    weight = Column(Float, nullable=False, default=10.0)
    target = Column(Float, nullable=False, default=20.0)
    display_order = Column(Integer, default=0)

    # --- Direction & bonus (Phase 6) ---
    # direction: "higher_better" (default) — actual/target × 100
    #            "lower_better"  — target/actual × 100 (fewer complaints = better)
    direction = Column(String(16), nullable=False, default="higher_better")
    # allow_bonus: if True, achievement can exceed 100% (capped at 200%)
    #              if False (default), achievement is capped at 100%
    allow_bonus = Column(Boolean, nullable=False, default=False)

    created_at = Column(DateTime, default=datetime.utcnow)

    employee = relationship("Employee", back_populates="kpis")


# ============================================================
# LEGACY tables — kept for schema compatibility
# ============================================================

class DailyEntry(Base):
    __tablename__ = "daily_entries"

    id = Column(Integer, primary_key=True, index=True)
    employee_id = Column(Integer, ForeignKey("employees.id", ondelete="CASCADE"), nullable=False, index=True)
    entry_date = Column(Date, nullable=False)
    entry_type = Column(String(32), nullable=False, default="work")
    comments = Column(Text, nullable=True)
    submitted_at = Column(DateTime, default=datetime.utcnow)
    locked = Column(Boolean, default=True)

    kpi_values = relationship("KPIEntry", cascade="all, delete-orphan")

    __table_args__ = (UniqueConstraint("employee_id", "entry_date", name="uq_employee_date"),)


class KPIEntry(Base):
    __tablename__ = "kpi_entries"

    id = Column(Integer, primary_key=True, index=True)
    daily_entry_id = Column(Integer, ForeignKey("daily_entries.id", ondelete="CASCADE"), nullable=False, index=True)
    kpi_id = Column(Integer, ForeignKey("kpis.id", ondelete="CASCADE"), nullable=False, index=True)
    value = Column(Float, nullable=False, default=0)


class MonthlyReport(Base):
    """Existing table kept for backward compat. New reports (v2) write here too."""
    __tablename__ = "monthly_reports"

    id = Column(Integer, primary_key=True, index=True)
    employee_id = Column(Integer, ForeignKey("employees.id", ondelete="CASCADE"), nullable=False, index=True)
    year = Column(Integer, nullable=False)
    month = Column(Integer, nullable=False)
    final_score = Column(Float, nullable=False, default=0)
    generated_at = Column(DateTime, default=datetime.utcnow)
    pdf_url = Column(String(1024), nullable=True)
    onedrive_path = Column(String(1024), nullable=True)
    generated_by = Column(String(255), nullable=True)
    payload = Column(JSON, nullable=True)
    # NOTE: no .employee relationship — caused mapper init error.
    # Callers should manually join or query Employee by employee_id.


class UnlockRequest(Base):
    """kind: 'legacy_entry' | 'task_report' | 'monthly_kpi'"""
    __tablename__ = "unlock_requests"

    id = Column(Integer, primary_key=True, index=True)
    employee_id = Column(Integer, ForeignKey("employees.id", ondelete="CASCADE"), nullable=False, index=True)
    entry_date = Column(Date, nullable=False)
    kind = Column(String(32), default="task_report", nullable=False)
    reason = Column(Text, nullable=False)
    status = Column(String(20), nullable=False, default="pending")
    admin_response = Column(Text, nullable=True)
    decided_by_email = Column(String(255), nullable=True)
    decided_by_code = Column(String(32), nullable=True)
    requested_at = Column(DateTime, default=datetime.utcnow)
    decided_at = Column(DateTime, nullable=True)

    employee = relationship("Employee")


class PasswordResetRequest(Base):
    __tablename__ = "password_reset_requests"

    id = Column(Integer, primary_key=True, index=True)
    employee_id = Column(Integer, ForeignKey("employees.id", ondelete="CASCADE"), nullable=False, index=True)
    reason = Column(Text, nullable=True)
    token = Column(String(255), unique=True, nullable=False, index=True)
    status = Column(String(20), default="pending", nullable=False)
    requested_at = Column(DateTime, default=datetime.utcnow)
    fulfilled_at = Column(DateTime, nullable=True)
    fulfilled_by_code = Column(String(32), nullable=True)
    expires_at = Column(DateTime, nullable=False)

    employee = relationship("Employee")


class PasswordOtp(Base):
    """One-time-code self-service password reset over WhatsApp.

    The employee proves control of their on-file mobile by entering a 6-digit
    code we WhatsApp them, then sets a new password — no HR in the loop. The
    code is stored hashed (never plaintext); a short-lived reset_token bridges
    the verify step and the set-password step so the second POST can't be
    forged without having passed the first.
    """
    __tablename__ = "password_otps"

    id = Column(Integer, primary_key=True, index=True)
    employee_id = Column(Integer, ForeignKey("employees.id", ondelete="CASCADE"),
                         nullable=False, index=True)
    # Opaque handle carried through the flow so the employee's identity is never
    # exposed in a URL or hidden field.
    flow_token = Column(String(64), unique=True, nullable=False, index=True)
    code_hash = Column(String(255), nullable=False)
    expires_at = Column(DateTime, nullable=False)      # OTP validity window
    attempts = Column(Integer, default=0, nullable=False)  # wrong-code guesses
    verified_at = Column(DateTime, nullable=True)
    # Issued only after the code is verified; consumed when the password is set.
    reset_token = Column(String(64), nullable=True, index=True)
    reset_expires_at = Column(DateTime, nullable=True)
    consumed_at = Column(DateTime, nullable=True)       # password actually changed
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)

    employee = relationship("Employee")


class AuditLog(Base):
    __tablename__ = "audit_log"

    id = Column(Integer, primary_key=True, index=True)
    actor_email = Column(String(255), nullable=True)
    actor_code = Column(String(32), nullable=True)
    action = Column(String(255), nullable=False)
    details = Column(JSON, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)


# ============================================================
# Phase 2A — Daily Task Reports
# ============================================================

class DailyTaskReport(Base):
    __tablename__ = "daily_task_reports"

    id = Column(Integer, primary_key=True, index=True)
    employee_id = Column(Integer, ForeignKey("employees.id", ondelete="CASCADE"), nullable=False, index=True)
    report_date = Column(Date, nullable=False, index=True)
    tomorrow_plan = Column(Text, nullable=True)
    blockers = Column(Text, nullable=True)
    submitted_at = Column(DateTime, default=datetime.utcnow)
    last_edited_at = Column(DateTime, default=datetime.utcnow)
    locked = Column(Boolean, default=False, nullable=False)
    locked_at = Column(DateTime, nullable=True)

    items = relationship(
        "DailyTaskItem",
        back_populates="report",
        cascade="all, delete-orphan",
        order_by="DailyTaskItem.sequence",
    )
    employee = relationship("Employee")

    __table_args__ = (
        UniqueConstraint("employee_id", "report_date", name="uq_task_report_employee_date"),
    )


class DailyTaskItem(Base):
    __tablename__ = "daily_task_items"

    id = Column(Integer, primary_key=True, index=True)
    report_id = Column(
        Integer,
        ForeignKey("daily_task_reports.id", ondelete="CASCADE"),
        nullable=False, index=True,
    )
    sequence = Column(Integer, nullable=False, default=1)
    task_description = Column(Text, nullable=False)
    status = Column(String(16), nullable=False, default="pending")
    project = Column(String(255), nullable=True)
    remarks = Column(Text, nullable=True)

    report = relationship("DailyTaskReport", back_populates="items")


# ============================================================
# Phase 3 — Monthly KPI Actuals
# ============================================================

class MonthlyKPIActual(Base):
    """One row per employee×kpi×month, containing the actual value submitted."""
    __tablename__ = "monthly_kpi_actuals"

    id = Column(Integer, primary_key=True, index=True)
    employee_id = Column(Integer, ForeignKey("employees.id", ondelete="CASCADE"), nullable=False, index=True)
    kpi_id = Column(Integer, ForeignKey("kpis.id", ondelete="CASCADE"), nullable=False, index=True)
    year = Column(Integer, nullable=False, index=True)
    month = Column(Integer, nullable=False, index=True)

    actual_value = Column(Float, nullable=False, default=0)
    # Snapshotted from KPI at submission time so historical scores don't shift
    target_snapshot = Column(Float, nullable=False, default=0)
    weight_snapshot = Column(Float, nullable=False, default=0)
    unit_snapshot = Column(String(64), nullable=True)

    submitted_at = Column(DateTime, default=datetime.utcnow)
    last_edited_at = Column(DateTime, default=datetime.utcnow)

    __table_args__ = (
        UniqueConstraint("employee_id", "kpi_id", "year", "month", name="uq_monthly_kpi_actual"),
    )



# ============================================================
# Phase 4 — Site Visit CRM
# ============================================================

class SiteVisit(Base):
    """A field visit / lead capture. One per submission.

    Draft state: submitted_at is NULL, no PDF yet.
    Submitted: submitted_at set, PDF generated + emailed + archived.
    Per Q2: NO edit after submit (checked at API level).
    """
    __tablename__ = "site_visits"

    id = Column(Integer, primary_key=True, index=True)
    report_id = Column(String(32), unique=True, nullable=False, index=True)  # e.g. SV-20260720-3421
    employee_id = Column(Integer, ForeignKey("employees.id", ondelete="SET NULL"), nullable=True, index=True)

    # Visit + contact
    visit_date = Column(Date, nullable=True)
    visited_by = Column(String(255), nullable=True)
    company_name = Column(String(255), nullable=True)
    contact_person = Column(String(255), nullable=True)
    contact_phone = Column(String(64), nullable=True)
    contact_email = Column(String(255), nullable=True)
    site_address = Column(Text, nullable=True)

    # Requirement category
    category = Column(String(32), nullable=True)  # newshed | reroof | extension | other
    details_json = Column(JSON, nullable=True)  # per-category free-form

    # Discussion
    discussion_notes = Column(Text, nullable=True)
    next_steps = Column(Text, nullable=True)
    followup_date = Column(Date, nullable=True)
    priority = Column(String(16), nullable=True)  # Low | Medium | High

    # Lifecycle
    status = Column(String(16), default="draft", nullable=False)  # draft | submitted
    created_at = Column(DateTime, default=datetime.utcnow)
    last_edited_at = Column(DateTime, default=datetime.utcnow)
    submitted_at = Column(DateTime, nullable=True)

    # PDF / OneDrive
    pdf_filename = Column(String(255), nullable=True)
    pdf_onedrive_url = Column(String(1024), nullable=True)
    photos_onedrive_folder = Column(String(1024), nullable=True)

    photos = relationship("SiteVisitPhoto", back_populates="visit",
                          cascade="all, delete-orphan", order_by="SiteVisitPhoto.sequence")


class SiteVisitPhoto(Base):
    __tablename__ = "site_visit_photos"

    id = Column(Integer, primary_key=True, index=True)
    visit_id = Column(Integer, ForeignKey("site_visits.id", ondelete="CASCADE"), nullable=False, index=True)
    sequence = Column(Integer, nullable=False, default=1)

    caption = Column(String(255), nullable=True)
    original_filename = Column(String(255), nullable=True)
    mime_type = Column(String(64), nullable=True)
    size_bytes = Column(Integer, nullable=True)
    onedrive_url = Column(String(1024), nullable=True)
    onedrive_path = Column(String(1024), nullable=True)

    # Small thumbnail (base64) for the list view — keep tiny (<50KB)
    thumbnail_b64 = Column(Text, nullable=True)

    created_at = Column(DateTime, default=datetime.utcnow)

    visit = relationship("SiteVisit", back_populates="photos")


# ============================================================
# EHS module (Phase 1)
# ------------------------------------------------------------
# DB is the source of truth for submissions and workflow state.
# Photos, approval PDFs and per-form _MasterLog.xlsx live in
# OneDrive under Metfraa-EHS/ using the same folder layout the
# old Node app used, so nothing moves for the people using the
# OneDrive folders directly.
# ============================================================

from sqlalchemy import JSON  # noqa: E402


class EHSProject(Base):
    """Master project list for EHS form dropdowns (was _config/projects.json)."""

    __tablename__ = "ehs_projects"

    id = Column(Integer, primary_key=True)
    name = Column(String(200), nullable=False, unique=True)
    active = Column(Boolean, default=True, nullable=False)
    aliases = Column(JSON, default=list)  # legacy free-text names that map here
    created_by = Column(String(200), default="system")
    created_at = Column(DateTime, default=datetime.utcnow)


class EHSSubmission(Base):
    """One submitted EHS form of any type. Fields/checklist stored as JSON
    in the same shape the old app used, which makes the Phase 3 OneDrive
    JSON back-fill a straight import."""

    __tablename__ = "ehs_submissions"

    id = Column(Integer, primary_key=True)
    submission_id = Column(String(64), unique=True, nullable=False, index=True)  # e.g. TBT-20260723-101530-4821
    form_id = Column(String(64), nullable=False, index=True)     # e.g. "toolbox"
    form_code = Column(String(16), nullable=False)               # e.g. "TBT"
    form_title = Column(String(200), nullable=False)

    submitted_by_id = Column(Integer, ForeignKey("employees.id"), nullable=True)
    submitted_by_name = Column(String(200), nullable=False)
    submitted_by_email = Column(String(200), nullable=True)
    submitted_at_ist = Column(String(32), nullable=False)        # "YYYY-MM-DD HH:MM:SS" IST

    fields = Column(JSON, default=dict)       # {field_key: value}
    checklist = Column(JSON, default=list)    # [{result, remarks}, ...] aligned to form checklist
    photos = Column(JSON, default=dict)       # {"fields": {key: [{filename, path, webUrl}]}, "checklist": {idx: [...]}}

    status = Column(String(16), default="pending", nullable=False, index=True)  # pending/approved/rejected

    # Approval workflow
    reviewed_by_name = Column(String(200), nullable=True)
    reviewed_by_email = Column(String(200), nullable=True)
    reviewed_at_ist = Column(String(32), nullable=True)
    edits_made = Column(Text, nullable=True)          # audit trail "field: 'old' → 'new'; ..."
    reject_reason = Column(Text, nullable=True)
    pdf_web_url = Column(Text, nullable=True)         # link to the approval PDF in OneDrive

    created_at = Column(DateTime, default=datetime.utcnow)

    submitted_by = relationship("Employee", foreign_keys=[submitted_by_id])


# ============================================================
# Expense module (Phase 2) — Metfraa-only port of bsg-portal
# ============================================================

class ExpenseProject(Base):
    __tablename__ = "expense_projects"

    id = Column(Integer, primary_key=True)
    code = Column(String(32), nullable=True)
    name = Column(String(200), nullable=False)
    is_active = Column(Boolean, default=True, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow)


class ExpenseEmployeeMeta(Base):
    """Expense-policy level per employee (L1/L2/L3). Separate table so no
    ALTER on the shared employees table is needed. Missing row = L1."""

    __tablename__ = "expense_employee_meta"

    employee_id = Column(Integer, ForeignKey("employees.id"), primary_key=True)
    level = Column(String(8), default="L1", nullable=False)


class ExpenseSubmission(Base):
    __tablename__ = "expense_submissions"

    id = Column(Integer, primary_key=True)
    reference = Column(String(40), unique=True, nullable=False, index=True)   # MET-LTA-260723-A4F7
    employee_id = Column(Integer, ForeignKey("employees.id"), nullable=False, index=True)
    employee_name = Column(String(200), nullable=False)
    employee_email = Column(String(200), nullable=True)
    employee_level = Column(String(8), default="L1")
    form_type = Column(String(32), nullable=False, index=True)                # met_local | met_cab | ...
    period = Column(String(7), nullable=True, index=True)                     # YYYY-MM
    payload = Column(JSON, default=dict)                                      # validated form data (source of truth)
    total_amount = Column(Float, default=0.0, nullable=False)
    # pending | approved | draft (returned for edit) | rejected |
    # advance_approved | settlement_pending | settled | settlement_rejected |
    # advance_hr_verified | advance_mgmt_approved | settled_offline
    status = Column(String(24), default="pending", nullable=False, index=True)

    reviewed_by = Column(String(200), nullable=True)
    reviewed_at_ist = Column(String(32), nullable=True)
    review_note = Column(Text, nullable=True)
    changes_required = Column(Text, nullable=True)   # reject-to-draft message
    returned_at_ist = Column(String(32), nullable=True)

    # Travel-advance settlement (Phase 2B UI; columns ready)
    actuals = Column(JSON, nullable=True)
    settled_at_ist = Column(String(32), nullable=True)
    settlement_reviewed_by = Column(String(200), nullable=True)
    settlement_note = Column(Text, nullable=True)

    # --- Travel-advance 3-stage chain (source: submissions.advance_stage) ---
    #   'hr_review'    -> status pending
    #   'mgmt_review'  -> status advance_hr_verified
    #   'accounts_pay' -> status advance_mgmt_approved
    advance_stage = Column(String(24), nullable=True, index=True)
    advance_hr_verified_by = Column(String(200), nullable=True)
    advance_hr_verified_at = Column(String(32), nullable=True)
    advance_mgmt_approved_by = Column(String(200), nullable=True)
    advance_mgmt_approved_at = Column(String(32), nullable=True)
    advance_paid_by = Column(String(200), nullable=True)
    advance_paid_at = Column(String(32), nullable=True)

    # Settlement deadline = trip_end_date + 72h. Late settlements still go
    # through; the flag and delta are recorded, not blocked.
    trip_end_date = Column(String(32), nullable=True)
    late_settlement = Column(Boolean, default=False)
    late_hours = Column(Float, nullable=True)
    # Computed when HR approves the settlement (actuals vs advance).
    differential_amount = Column(Float, nullable=True)

    # 1 = period lock waived for this row (set when a consolidated report
    # is rejected and its submissions are returned to the employee).
    deadline_bypass = Column(Boolean, default=False)

    # Dashboard categorisation
    purpose_category = Column(String(32), nullable=True, index=True)
    purpose_other_reason = Column(Text, nullable=True)

    pdf_web_url = Column(Text, nullable=True)
    submitted_at_ist = Column(String(32), nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow)

    employee = relationship("Employee", foreign_keys=[employee_id])
    attachments = relationship("ExpenseAttachment", back_populates="submission", cascade="all, delete-orphan")


class ExpenseAttachment(Base):
    """Bill / receipt uploaded with a submission. File lives in OneDrive."""

    __tablename__ = "expense_attachments"

    id = Column(Integer, primary_key=True)
    submission_id = Column(Integer, ForeignKey("expense_submissions.id"), nullable=False, index=True)
    filename = Column(String(300), nullable=False)
    onedrive_path = Column(Text, nullable=False)
    web_url = Column(Text, nullable=True)
    mime_type = Column(String(100), default="image/jpeg")
    size_bytes = Column(Integer, default=0)
    row_idx = Column(Integer, nullable=True)          # DTR: which entry this bill belongs to
    label = Column(String(200), nullable=True)
    uploaded_at = Column(DateTime, default=datetime.utcnow)

    submission = relationship("ExpenseSubmission", back_populates="attachments")


class ExpenseMonthlyPayment(Base):
    """One row per (employee, year, month) once HR marks the payout complete."""

    __tablename__ = "expense_monthly_payments"

    id = Column(Integer, primary_key=True)
    employee_id = Column(Integer, ForeignKey("employees.id"), nullable=False)
    year = Column(Integer, nullable=False)
    month = Column(Integer, nullable=False)
    amount_paid = Column(Float, nullable=False)
    paid_by = Column(String(200), nullable=False)
    paid_at_ist = Column(String(32), nullable=False)
    # Payment is recorded even if the confirmation email fails — the error
    # is kept here rather than blocking the money workflow.
    email_sent_at = Column(String(32), nullable=True)
    email_error = Column(Text, nullable=True)

    __table_args__ = (UniqueConstraint("employee_id", "year", "month", name="uq_emp_month_payment"),)


# ============================================================
# Access control (Phase 2C) — roles + module access per employee
# ============================================================

class EmployeeAccess(Base):
    """One row per employee. No row = defaults (all modules visible, no roles;
    legacy employees.is_admin=True still acts as superadmin until a row exists)."""

    __tablename__ = "employee_access"

    employee_id = Column(Integer, ForeignKey("employees.id"), primary_key=True)
    is_superadmin = Column(Boolean, default=False, nullable=False)
    is_hr_admin = Column(Boolean, default=False, nullable=False)
    kpi_admin = Column(Boolean, default=False, nullable=False)
    expense_admin = Column(Boolean, default=False, nullable=False)
    ehs_admin = Column(Boolean, default=False, nullable=False)
    gatepass_admin = Column(Boolean, default=False, nullable=False)
    plant_admin = Column(Boolean, default=False, nullable=False)
    project_ops_admin = Column(Boolean, default=False, nullable=False)
    maint_admin = Column(Boolean, default=False, nullable=False)
    pw_verifier = Column(Boolean, default=False, nullable=False)
    pw_approver = Column(Boolean, default=False, nullable=False)
    kpi_access = Column(Boolean, default=True, nullable=False)
    expense_access = Column(Boolean, default=True, nullable=False)
    ehs_access = Column(Boolean, default=True, nullable=False)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class ExpensePeriodOverride(Base):
    """A time-boxed waiver of the monthly period lock.

    employee_id NULL means the override is global (applies to everyone).
    A row is inactive once now() >= expires_at, or once revoked_at is set.
    """
    __tablename__ = "expense_period_overrides"

    id = Column(Integer, primary_key=True)
    employee_id = Column(Integer, ForeignKey("employees.id"), nullable=True, index=True)
    period = Column(String(7), nullable=False, index=True)      # YYYY-MM
    expires_at = Column(String(32), nullable=False)
    granted_by = Column(String(200), nullable=False)
    granted_at = Column(String(32), nullable=False)
    revoked_at = Column(String(32), nullable=True)
    revoked_by = Column(String(200), nullable=True)
    reason = Column(Text, nullable=True)

    employee = relationship("Employee", foreign_keys=[employee_id])


class ExpenseConsolidatedReport(Base):
    """One consolidated monthly report per (employee, period).

    Aggregates that employee's approved submissions for the month into a
    single navigable PDF, then runs the HR -> Management -> Accounts chain:
      draft -> pending_hr -> pending_mgmt -> approved (sent to accounts)
      rejected at either stage returns the underlying submissions to the
      employee as draft with deadline_bypass set.
    """
    __tablename__ = "expense_consolidated_reports"
    # No longer unique on (employee_id, period): approved claims can be sent now
    # and later-approved stragglers go in a follow-up report for the same month.
    # The send logic guarantees a submission is in at most one live report.

    id = Column(Integer, primary_key=True)
    employee_id = Column(Integer, ForeignKey("employees.id"), nullable=False, index=True)
    period = Column(String(7), nullable=False, index=True)
    status = Column(String(24), nullable=False, default="draft", index=True)
    total_amount = Column(Float, nullable=False, default=0.0)
    submission_count = Column(Integer, nullable=False, default=0)
    submission_ids = Column(JSON, default=list)
    pdf_web_url = Column(Text, nullable=True)      # OneDrive path (Vercel has no disk)
    pdf_page_count = Column(Integer, nullable=True)
    # Which renderer built the stored PDF. Bumped when the layout changes, so a
    # report whose file predates the current renderer is rebuilt on next send
    # instead of serving a stale, differently-styled document.
    pdf_render_version = Column(Integer, nullable=True)
    generated_at = Column(String(32), nullable=False)
    generated_by = Column(String(200), nullable=True)   # 'cron' or an admin email

    hr_emailed_at = Column(String(32), nullable=True)
    hr_approved_by = Column(String(200), nullable=True)
    hr_approved_at = Column(String(32), nullable=True)
    hr_rejected_reason = Column(Text, nullable=True)
    mgmt_emailed_at = Column(String(32), nullable=True)
    mgmt_approved_by = Column(String(200), nullable=True)
    mgmt_approved_at = Column(String(32), nullable=True)
    mgmt_rejected_reason = Column(Text, nullable=True)
    accounts_sent_at = Column(String(32), nullable=True)
    accounts_email_error = Column(Text, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)

    employee = relationship("Employee", foreign_keys=[employee_id])


class ExpensePendingUpload(Base):
    """A bill uploaded before its submission exists.

    The source app wrote these to a mounted disk and kept the path. Vercel
    has no writable disk, so the bytes live here keyed by the SPA's
    upload_token and are moved to OneDrive when the form is submitted.
    Rows are deleted once claimed (or by the cleanup of an abandoned token).
    """
    __tablename__ = "expense_pending_uploads"

    id = Column(Integer, primary_key=True)
    upload_token = Column(String(64), nullable=False, index=True)
    employee_id = Column(Integer, ForeignKey("employees.id"), nullable=False, index=True)
    filename = Column(String(300), nullable=False)
    mime_type = Column(String(100), default="application/octet-stream")
    size_bytes = Column(Integer, default=0)
    row_idx = Column(Integer, nullable=True)
    content = Column(LargeBinary, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow)

    employee = relationship("Employee", foreign_keys=[employee_id])


# ===================== Outpass / Gatepass =====================
# Ported from the BSC Tickets Portal for Metfraa. Two differences from BSC,
# both deliberate:
#   * notifications are EMAIL (the portal's SMTP), not WATI WhatsApp
#   * routing uses a per-department approver table, seeded from employees.department

class DeptApprover(Base):
    """Who approves outpasses for a department.

    leave_cover_emp_id is used when the requester ticks "my manager is on
    leave", so a request never stalls because one person is away.
    """
    __tablename__ = "gatepass_dept_approvers"

    department = Column(String(255), primary_key=True)
    head_emp_id = Column(Integer, ForeignKey("employees.id"), nullable=True)
    leave_cover_emp_id = Column(Integer, ForeignKey("employees.id"), nullable=True)
    active = Column(Boolean, default=True)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    head = relationship("Employee", foreign_keys=[head_emp_id])
    leave_cover = relationship("Employee", foreign_keys=[leave_cover_emp_id])


class EmployeeApprover(Base):
    """Who approves passes for one specific employee.

    Replaces department-level routing as the primary mechanism: an approver
    follows the person, not their department label. The department table is
    kept as a fallback so a new joiner is covered before anyone sets them up
    individually.
    """
    __tablename__ = "gatepass_employee_approvers"

    employee_id = Column(Integer, ForeignKey("employees.id", ondelete="CASCADE"),
                         primary_key=True)
    approver_emp_id = Column(Integer, ForeignKey("employees.id"), nullable=True)
    leave_cover_emp_id = Column(Integer, ForeignKey("employees.id"), nullable=True)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    updated_by = Column(String(255), nullable=True)

    employee = relationship("Employee", foreign_keys=[employee_id])
    approver = relationship("Employee", foreign_keys=[approver_emp_id])
    leave_cover = relationship("Employee", foreign_keys=[leave_cover_emp_id])


class OutpassRequest(Base):
    """An outpass (leaving, no return expected today) or gatepass (out and back).

    Only a gatepass gets expected_back_at and therefore only a gatepass can go
    overdue. Times are stored as IST display strings plus resolved timestamps,
    matching BSC so the two systems stay legible side by side.
    """
    __tablename__ = "outpass_requests"

    id = Column(Integer, primary_key=True)
    ref_no = Column(String(64), unique=True, nullable=False, index=True)
    type = Column(String(16), nullable=False, default="outpass")   # outpass | gatepass
    on_duty = Column(Boolean, default=False)        # official work vs personal
    req_date = Column(Date, nullable=False)
    requester_id = Column(Integer, ForeignKey("employees.id"), nullable=False, index=True)
    purpose = Column(Text, nullable=False)
    out_time = Column(String(16))                    # 'HH:MM' as entered
    in_time = Column(String(16))                     # gatepass only

    approver_id = Column(Integer, ForeignKey("employees.id"), nullable=True, index=True)
    approver_label = Column(String(255))
    manager_on_leave = Column(Boolean, default=False)

    status = Column(String(16), nullable=False, default="pending", index=True)
    actioned_by_id = Column(Integer, ForeignKey("employees.id"), nullable=True)
    actioned_by_name = Column(String(255))
    actioned_at_ist = Column(String(32))
    reject_reason = Column(Text)

    # Return tracking (gatepass only)
    expected_back_at = Column(DateTime, nullable=True, index=True)
    returned_at = Column(DateTime, nullable=True, index=True)
    returned_by_name = Column(String(255))
    # How the return was recorded, and whether it was inside the geofence.
    # 'gps' = verified at the gate; 'self' = tapped but location unavailable or
    # too far; 'admin' = recorded on someone's behalf. Kept separate from
    # returned_at so a pass always closes, but an unverified close is visible.
    returned_via = Column(String(16), nullable=True)
    return_verified = Column(Boolean, default=False)
    return_lat = Column(Float, nullable=True)
    return_lng = Column(Float, nullable=True)
    return_accuracy_m = Column(Float, nullable=True)
    return_distance_m = Column(Integer, nullable=True)

    # One-tap WhatsApp approve/reject. The unguessable token IS the
    # authorisation — no login on a phone at a factory gate. Cleared once used.
    action_token = Column(String(64), nullable=True, index=True)
    # Unguessable link to the approved pass PDF, sent to the requester.
    pdf_token = Column(String(64), nullable=True, index=True)
    # One-tap "I'm back" from the return reminder. Minted on approval for a
    # gatepass, cleared once the return is recorded.
    return_token = Column(String(64), nullable=True, index=True)

    # Independent alert stamps — each retries until it actually sends, which is
    # the fix BSC needed when one failing send blocked the others.
    overdue_alert_at = Column(DateTime, nullable=True)   # approver told
    hr_alert_at = Column(DateTime, nullable=True)        # HR told
    requester_reminder_at = Column(DateTime, nullable=True)

    created_at = Column(DateTime, default=datetime.utcnow)

    requester = relationship("Employee", foreign_keys=[requester_id])
    approver = relationship("Employee", foreign_keys=[approver_id])


class WaLog(Base):
    """Every WATI send attempt, successful or not.

    BSC ran for weeks believing HR alerts were going out; this table is how
    the silence was finally proved and diagnosed. Cheap to write, invaluable.
    """
    __tablename__ = "wa_log"

    id = Column(Integer, primary_key=True)
    phone = Column(String(32))
    template = Column(String(64))
    result = Column(String(24), index=True)   # sent|declined|http_error|error|no_phone|skipped
    detail = Column(Text)
    created_at = Column(DateTime, default=datetime.utcnow, index=True)


class Tgt26Pass(Base):
    """Team Get Together 2026 — one row per registered employee's event pass.

    Seeded from scripts/tgt26_manifest.csv by scripts/tgt26_setup.py. The
    pass_id carries an unguessable hash suffix, which is the authorisation for
    the public verify/check-in/download routes (same principle as the gatepass
    return_token: forcing a login at a venue gate means the feature goes unused).
    """
    __tablename__ = "tgt26_passes"

    pass_id = Column(String(32), primary_key=True)
    sno = Column(Integer, nullable=False)
    company = Column(String(8), nullable=False)
    name = Column(String(120), nullable=False)
    designation = Column(String(120))
    department = Column(String(64))
    spouse = Column(Boolean, nullable=False, default=False)
    k5 = Column(Integer, nullable=False, default=0)      # kids under 5
    k12 = Column(Integer, nullable=False, default=0)     # kids under 12
    k12p = Column(Integer, nullable=False, default=0)    # kids above 12
    total_attendees = Column(Integer, nullable=False)
    mobile = Column(String(16), nullable=False, index=True)
    pass_sent_at = Column(DateTime, nullable=True)       # stamped by /tgt26/send-passes
    checked_in_at = Column(DateTime, nullable=True)      # stamped at the gate


class Tgt26ChangeRequest(Base):
    """Pass change requests captured from the WhatsApp "Need Changes" button.

    Two-step: the button tap creates a row with status=awaiting_details and the
    bot asks for specifics; the sender's next free-text message fills
    requested_change and flips status to received. HR reviews at
    /tgt26/change-requests and marks rows actioned.
    """
    __tablename__ = "tgt26_change_requests"

    id = Column(Integer, primary_key=True)
    created_at = Column(DateTime, default=datetime.utcnow, index=True)
    phone = Column(String(16), nullable=False, index=True)
    employee_name = Column(String(120))
    pass_id = Column(String(32))
    requested_change = Column(Text)
    status = Column(String(24), nullable=False, default="awaiting_details",
                    index=True)  # awaiting_details | received | actioned
    received_at = Column(DateTime, nullable=True)
    action_note = Column(Text)


# ===================== Plant Operations — Attendance =====================

class PlantLabour(Base):
    """Own-labour roster for daily attendance. per_day_salary drives the
    payable report (built later); kept here so no schema change is needed then."""
    __tablename__ = "plant_labour"

    id = Column(Integer, primary_key=True)
    name = Column(String(255), nullable=False)
    designation = Column(String(120), nullable=True)
    per_day_salary = Column(Float, nullable=False, default=0)
    working_hours = Column(Float, nullable=False, default=8)   # OT rate = salary / this
    # OT category: 'salary' = (salary / working_hours) per hour;
    #              'flat'   = fixed ₹100/hour (₹50 per 0.5 hour).
    ot_category = Column(String(16), nullable=False, default="salary")
    ot_flat_rate = Column(Float, nullable=False, default=100)   # ₹/hour when flat
    # Join date — the labourer counts for attendance only from this day onward.
    # They do not appear on (and are not marked present for) earlier days.
    start_date = Column(Date, nullable=True)
    active = Column(Boolean, default=True, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class PlantContractor(Base):
    """Contractor teams — only a headcount is recorded per day, not names.
    per_day_rate drives the payable report (built later)."""
    __tablename__ = "plant_contractors"

    id = Column(Integer, primary_key=True)
    name = Column(String(255), nullable=False)
    per_day_rate = Column(Float, nullable=False, default=0)
    working_hours = Column(Float, nullable=False, default=8)   # OT rate = rate / this
    active = Column(Boolean, default=True, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class PlantLabourAttendance(Base):
    """One row per labourer per day. status: P (present), A (absent), H (half)."""
    __tablename__ = "plant_labour_attendance"

    id = Column(Integer, primary_key=True)
    labour_id = Column(Integer, ForeignKey("plant_labour.id", ondelete="CASCADE"),
                       nullable=False, index=True)
    att_date = Column(Date, nullable=False, index=True)
    status = Column(String(1), nullable=False, default="P")   # P | A | H
    half_part = Column(Integer, nullable=True)   # when status=H: 1 (first) | 2 (second)
    # OT worked past the 7pm shift end. ot_till is 'HH:MM'; ot_half_hours is the
    # completed half-hour slots after 7pm (stored so the payable report and the
    # audit trail don't recompute); ot_amount = ot_half_hours * global rate.
    ot = Column(Boolean, default=False, nullable=False)
    ot_hours = Column(Float, nullable=False, default=0)
    ot_amount = Column(Float, nullable=False, default=0)
    marked_by = Column(String(255), nullable=True)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    labour = relationship("PlantLabour")
    __table_args__ = (UniqueConstraint("labour_id", "att_date",
                                       name="uq_plant_labour_day"),)


class PlantContractorAttendance(Base):
    """One row per contractor team per day — split skilled/helper headcount."""
    __tablename__ = "plant_contractor_attendance"

    id = Column(Integer, primary_key=True)
    contractor_id = Column(Integer, ForeignKey("plant_contractors.id", ondelete="CASCADE"),
                           nullable=False, index=True)
    att_date = Column(Date, nullable=False, index=True)
    skilled = Column(Integer, nullable=False, default=0)   # present
    helper = Column(Integer, nullable=False, default=0)    # present
    # Absent (informational — pays 0) and half-day counts, split skilled/helper.
    # Full-day absent (informational, pays 0) and half-day absent (pays 0.5 —
    # the person worked the other half). half1/half2 = 1st/2nd half absent.
    absent_skilled = Column(Integer, nullable=False, default=0)
    absent_helper = Column(Integer, nullable=False, default=0)
    absent_remarks = Column(Text, nullable=True)
    half1_skilled = Column(Integer, nullable=False, default=0)   # 1st half absent
    half1_helper = Column(Integer, nullable=False, default=0)
    half1_remarks = Column(Text, nullable=True)
    half2_skilled = Column(Integer, nullable=False, default=0)   # 2nd half absent
    half2_helper = Column(Integer, nullable=False, default=0)
    half2_remarks = Column(Text, nullable=True)
    # OT: how many of the team worked past 7pm, and till when.
    ot = Column(Boolean, default=False, nullable=False)
    ot_persons = Column(Integer, nullable=False, default=0)
    ot_hours = Column(Float, nullable=False, default=0)
    ot_amount = Column(Float, nullable=False, default=0)
    ot_sessions = Column(JSON, nullable=True)   # [{persons, from, to, hours, amount}] clock-time OT sessions
    marked_by = Column(String(255), nullable=True)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    contractor = relationship("PlantContractor")
    __table_args__ = (UniqueConstraint("contractor_id", "att_date",
                                       name="uq_plant_contractor_day"),)


class PlantDay(Base):
    """Per-date flag: work | weekoff | holiday. On weekoff/holiday only OT is
    paid (regular pay is zero) and that day's labour are stored with status 'O'."""
    __tablename__ = "plant_day"

    id = Column(Integer, primary_key=True)
    att_date = Column(Date, nullable=False, unique=True, index=True)
    day_type = Column(String(10), nullable=False, default="work")
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)



class PlantJob(Base):
    """Job master — a job the plant works on. Referenced by work-log lines so
    output can be traced to a job. job_code is the human ID, name the label."""
    __tablename__ = "plant_jobs"

    id = Column(Integer, primary_key=True)
    job_code = Column(String(64), nullable=True)
    name = Column(String(255), nullable=False)
    active = Column(Boolean, default=True, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class PlantLabourWorkLog(Base):
    """Own-team daily production lines. Many rows per day (add-row UI). Skilled
    and helper counts are per line; qty/weight are the produced quantities."""
    __tablename__ = "plant_labour_worklog"

    id = Column(Integer, primary_key=True)
    log_date = Column(Date, nullable=False, index=True)
    job_id = Column(Integer, ForeignKey("plant_jobs.id", ondelete="SET NULL"), nullable=True)
    nature_of_work = Column(Text, nullable=True)
    stage = Column(String(40), nullable=True)   # production stage: Cutting / H-Beam / Fitup / Welding / Finishing / Shotblasting / Painting
    skilled = Column(Integer, nullable=False, default=0)
    helper = Column(Integer, nullable=False, default=0)
    qty_nos = Column(Float, nullable=True)
    weight_kg = Column(Float, nullable=True)
    remarks = Column(Text, nullable=True)
    seq = Column(Integer, nullable=False, default=0)   # row order within the day
    marked_by = Column(String(255), nullable=True)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class PlantContractorWorkLog(Base):
    """Contractor daily production lines. Many rows per day; each row names a
    contractor (dropdown). Single worker count (no skilled/helper split)."""
    __tablename__ = "plant_contractor_worklog"

    id = Column(Integer, primary_key=True)
    log_date = Column(Date, nullable=False, index=True)
    contractor_id = Column(Integer, ForeignKey("plant_contractors.id", ondelete="SET NULL"),
                           nullable=True, index=True)
    job_id = Column(Integer, ForeignKey("plant_jobs.id", ondelete="SET NULL"), nullable=True)
    nature_of_work = Column(Text, nullable=True)
    stage = Column(String(40), nullable=True)   # production stage: Cutting / H-Beam / Fitup / Welding / Finishing / Shotblasting / Painting
    workers = Column(Integer, nullable=False, default=0)
    qty_nos = Column(Float, nullable=True)
    weight_kg = Column(Float, nullable=True)
    remarks = Column(Text, nullable=True)
    seq = Column(Integer, nullable=False, default=0)
    marked_by = Column(String(255), nullable=True)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    contractor = relationship("PlantContractor")


# ===================== Project Operations — Site attendance & work ==========

class ProjSite(Base):
    """Site / Job master — each project site has a Job ID (code) and a name."""
    __tablename__ = "proj_sites"

    id = Column(Integer, primary_key=True)
    job_id = Column(String(64), nullable=True)      # the human Job ID
    name = Column(String(255), nullable=False)
    active = Column(Boolean, default=True, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class ProjWorkerType(Base):
    """Worker type master — name + DEFAULT hourly rate applied to every
    contractor unless the contractor overrides it (see ProjContractorRate)."""
    __tablename__ = "proj_worker_types"

    id = Column(Integer, primary_key=True)
    name = Column(String(120), nullable=False)
    rate_per_hour = Column(Float, nullable=False, default=0)   # default rate
    active = Column(Boolean, default=True, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class ProjContractor(Base):
    """Contractor master — name + standard hours (drives the regular day and
    the OT-hour boundary). Per-type rate overrides live in ProjContractorRate;
    where none exists the worker-type default applies."""
    __tablename__ = "proj_contractors"

    id = Column(Integer, primary_key=True)
    name = Column(String(255), nullable=False)
    standard_hours = Column(Float, nullable=False, default=8)
    active = Column(Boolean, default=True, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class ProjContractorRate(Base):
    """A per-contractor override of a worker type's hourly rate. Absent = the
    worker type's default rate is used. Keeps the master a defaults-plus-
    overrides model rather than a full manual matrix."""
    __tablename__ = "proj_contractor_rates"

    id = Column(Integer, primary_key=True)
    contractor_id = Column(Integer, ForeignKey("proj_contractors.id", ondelete="CASCADE"),
                           nullable=False, index=True)
    worker_type_id = Column(Integer, ForeignKey("proj_worker_types.id", ondelete="CASCADE"),
                            nullable=False, index=True)
    rate_per_hour = Column(Float, nullable=False, default=0)
    __table_args__ = (UniqueConstraint("contractor_id", "worker_type_id",
                                       name="uq_proj_contractor_rate"),)


class ProjPartMark(Base):
    """Part mark master — STRICTLY linked to a site; only that site's parts show
    in the work-progress dropdown."""
    __tablename__ = "proj_part_marks"

    id = Column(Integer, primary_key=True)
    site_id = Column(Integer, ForeignKey("proj_sites.id", ondelete="CASCADE"),
                     nullable=False, index=True)
    mark = Column(String(120), nullable=False)
    description = Column(String(255), nullable=True)
    active = Column(Boolean, default=True, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow)


class ProjEquipment(Base):
    """Equipment master — flat list, multi-selected on work-progress lines."""
    __tablename__ = "proj_equipment"

    id = Column(Integer, primary_key=True)
    name = Column(String(255), nullable=False)
    active = Column(Boolean, default=True, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow)


class ProjSiteAttendance(Base):
    """Site attendance — one row per (date, site, contractor, worker_type).
    headcount drives regular pay = headcount x contractor.standard_hours x rate.
    OT is per type: ot_people x ot_hours x rate. Amounts are computed and stored
    at save time (rates resolved then), like the plant module."""
    __tablename__ = "proj_site_attendance"

    id = Column(Integer, primary_key=True)
    att_date = Column(Date, nullable=False, index=True)
    site_id = Column(Integer, ForeignKey("proj_sites.id", ondelete="CASCADE"),
                     nullable=False, index=True)
    contractor_id = Column(Integer, ForeignKey("proj_contractors.id", ondelete="CASCADE"),
                           nullable=False, index=True)
    worker_type_id = Column(Integer, ForeignKey("proj_worker_types.id", ondelete="CASCADE"),
                            nullable=False, index=True)
    headcount = Column(Integer, nullable=False, default=0)
    ot = Column(Boolean, nullable=False, default=False)
    ot_people = Column(Integer, nullable=False, default=0)
    ot_hours = Column(Float, nullable=False, default=0)
    rate_used = Column(Float, nullable=False, default=0)     # resolved rate at save
    regular_amount = Column(Float, nullable=False, default=0)
    ot_amount = Column(Float, nullable=False, default=0)
    marked_by = Column(String(255), nullable=True)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    __table_args__ = (UniqueConstraint("att_date", "site_id", "contractor_id",
                                       "worker_type_id", name="uq_proj_site_att"),)


class ProjWorkProgress(Base):
    """Work progress lines — many per day. Each line: site + contractor + nature
    of work, workers by type (JSON {worker_type_id: count}), a part mark (from
    that site), qty/weight produced, start/end time, equipment used (JSON list of
    equipment ids), remarks. No money here — attendance carries the pay."""
    __tablename__ = "proj_work_progress"

    id = Column(Integer, primary_key=True)
    log_date = Column(Date, nullable=False, index=True)
    site_id = Column(Integer, ForeignKey("proj_sites.id", ondelete="SET NULL"),
                     nullable=True, index=True)
    contractor_id = Column(Integer, ForeignKey("proj_contractors.id", ondelete="SET NULL"),
                           nullable=True, index=True)
    part_mark_id = Column(Integer, ForeignKey("proj_part_marks.id", ondelete="SET NULL"),
                          nullable=True)
    nature_of_work = Column(Text, nullable=True)
    workers = Column(JSON, nullable=True)        # {worker_type_id: count}
    qty_nos = Column(Float, nullable=True)
    weight_kg = Column(Float, nullable=True)
    start_time = Column(String(5), nullable=True)   # HH:MM
    end_time = Column(String(5), nullable=True)
    equipment_ids = Column(JSON, nullable=True)   # [equipment_id, ...]
    remarks = Column(Text, nullable=True)
    seq = Column(Integer, nullable=False, default=0)
    marked_by = Column(String(255), nullable=True)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class ProjReportRecipients(Base):
    """Single-row (id=1) editable recipients for the weekly HR email."""
    __tablename__ = "proj_report_recipients"

    id = Column(Integer, primary_key=True, default=1)
    to_email = Column(String(255), nullable=False, default="accounts@metfraa.com")
    cc_emails = Column(Text, nullable=True)   # comma-separated
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    updated_by = Column(String(255), nullable=True)


# ============================================================
# Maintenance module (CMMS) — assets, readings, events, PM plans
# ============================================================

class MaintMachineType(Base):
    """Machine type -> which reading fields apply. reading_params is a list of
    {code,label,unit}; meter_param names the cumulative meter (None = no meter)."""
    __tablename__ = "maint_machine_types"

    id = Column(Integer, primary_key=True)
    key = Column(String(40), unique=True, nullable=False)
    name = Column(String(120), nullable=False)
    reading_params = Column(JSON, nullable=False, default=list)
    meter_param = Column(String(40), nullable=True)
    active = Column(Boolean, default=True, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class MaintAsset(Base):
    """Equipment master -- one row per machine (seeded from the masterlist)."""
    __tablename__ = "maint_assets"

    id = Column(Integer, primary_key=True)
    asset_code = Column(String(20), unique=True, nullable=False)
    description = Column(String(255), nullable=False)
    category = Column(String(40), nullable=True)
    type_id = Column(Integer, ForeignKey("maint_machine_types.id"), nullable=True)
    serial_model_no = Column(String(255), nullable=True)
    manufacturer = Column(String(255), nullable=True)
    location = Column(String(120), nullable=True)
    acquisition_date = Column(Date, nullable=True)
    acquisition_value = Column(Float, nullable=True)
    capacity = Column(Float, nullable=True)
    capacity_unit = Column(String(20), nullable=True)
    mfg_year = Column(Integer, nullable=True)
    supplier = Column(String(255), nullable=True)
    warranty_until = Column(Date, nullable=True)
    date_installed = Column(Date, nullable=True)
    active = Column(Boolean, default=True, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    machine_type = relationship("MaintMachineType")


class MaintReading(Base):
    """Daily / run readings for metered assets. values keyed by the type's param
    codes; meter_value is the cumulative meter at this reading."""
    __tablename__ = "maint_readings"

    id = Column(Integer, primary_key=True)
    asset_id = Column(Integer, ForeignKey("maint_assets.id"), nullable=False)
    reading_date = Column(Date, nullable=False)
    start_time = Column(String(8), nullable=True)
    end_time = Column(String(8), nullable=True)
    values = Column(JSON, nullable=False, default=dict)
    meter_value = Column(Float, nullable=True)
    diff = Column(Float, nullable=True)
    remarks = Column(Text, nullable=True)
    entered_by = Column(String(255), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    asset = relationship("MaintAsset")


class MaintPMPlan(Base):
    """Preventive schedule -- due by date OR meter (whichever comes first)."""
    __tablename__ = "maint_pm_plans"

    id = Column(Integer, primary_key=True)
    asset_id = Column(Integer, ForeignKey("maint_assets.id"), nullable=False)
    task = Column(String(255), nullable=False)
    interval_days = Column(Integer, nullable=True)
    interval_meter = Column(Float, nullable=True)
    frequency = Column(String(12), nullable=True)      # daily / weekly / monthly / quarterly
    weekdays = Column(JSON, nullable=True)             # [0..6] for weekly (Mon=0)
    day_of_month = Column(Integer, nullable=True)      # 1..31 for monthly
    quarter_months = Column(JSON, nullable=True)       # e.g. [1,4,7,10]
    start_date = Column(Date, nullable=True)
    end_date = Column(Date, nullable=True)
    last_done_date = Column(Date, nullable=True)
    last_done_meter = Column(Float, nullable=True)
    active = Column(Boolean, default=True, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    asset = relationship("MaintAsset")


class MaintEvent(Base):
    """One store for maintenance events: PM (scheduled/unscheduled) + breakdown.
    Breakdowns use status/reported_at/restored_at; PM events leave them null.
    attended_by / verified_by reference the Plant team (plant_labour)."""
    __tablename__ = "maint_events"

    id = Column(Integer, primary_key=True)
    ref_no = Column(String(40), nullable=True, index=True)   # complaint no. from imported register
    asset_id = Column(Integer, ForeignKey("maint_assets.id"), nullable=False)
    event_date = Column(Date, nullable=False)
    category = Column(String(24), nullable=False)   # Breakdown / Scheduled PM / Unscheduled PM
    status = Column(String(16), nullable=True)       # Open / Under repair / Closed (breakdowns)
    reported_at = Column(DateTime, nullable=True)
    restored_at = Column(DateTime, nullable=True)
    start_time = Column(String(8), nullable=True)    # HH:MM work start
    end_time = Column(String(8), nullable=True)      # HH:MM work end
    downtime_hrs = Column(Float, nullable=True)
    complaint = Column(Text, nullable=True)
    cause = Column(Text, nullable=True)
    action = Column(Text, nullable=True)
    parts = Column(Text, nullable=True)
    parts_detail = Column(JSON, nullable=True)   # [{part_id, qty}] issued from spare parts inventory
    cost = Column(Float, nullable=True)
    meter_at_event = Column(Float, nullable=True)
    attended_by_id = Column(Integer, ForeignKey("plant_labour.id"), nullable=True)
    verified_by_id = Column(Integer, ForeignKey("plant_labour.id"), nullable=True)
    operator = Column(String(255), nullable=True)       # free-text operator name
    repaired_by = Column(String(255), nullable=True)    # free-text repaired-by name
    pm_plan_id = Column(Integer, ForeignKey("maint_pm_plans.id"), nullable=True)
    remarks = Column(Text, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    asset = relationship("MaintAsset")
    attended_by = relationship("PlantLabour", foreign_keys=[attended_by_id])
    verified_by = relationship("PlantLabour", foreign_keys=[verified_by_id])


class MaintReminderLog(Base):
    """One row per day a maintenance reminder was actually sent — makes the
    daily cron idempotent so repeat pings don't re-notify Ajoy."""
    __tablename__ = "maint_reminder_log"

    id = Column(Integer, primary_key=True)
    sent_date = Column(Date, nullable=False, unique=True)
    pm_due = Column(Integer, default=0)
    breakdowns_open = Column(Integer, default=0)
    email_ok = Column(Boolean, default=False)
    whatsapp_ok = Column(Boolean, default=False)
    created_at = Column(DateTime, default=datetime.utcnow)


class MaintHoliday(Base):
    """Holiday calendar for PM scheduling. A scheduled date landing on a Sunday
    or one of these dates rolls forward to the next working day."""
    __tablename__ = "maint_holidays"

    id = Column(Integer, primary_key=True)
    holiday_date = Column(Date, nullable=False, unique=True)
    name = Column(String(200), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)


class MaintEbReading(Base):
    """Daily EB (electricity) demand-controller reading. Cumulative active/apparent
    energy drive daily consumption; cost = daily kWh x rate_per_unit."""
    __tablename__ = "maint_eb_readings"

    id = Column(Integer, primary_key=True)
    reading_date = Column(Date, nullable=False, unique=True)
    reading_time = Column(String(8), nullable=True)
    active_mwh = Column(Float, nullable=True)      # cumulative active energy (MWh)
    apparent_mvah = Column(Float, nullable=True)   # cumulative apparent energy (MVAH)
    rate_per_unit = Column(Float, nullable=False, default=9.0)   # Rs per kWh
    md_kw = Column(Float, nullable=True)           # max demand kW
    md_kva = Column(Float, nullable=True)          # max demand kVA
    freq_hz = Column(Float, nullable=True)
    v_ry = Column(Float, nullable=True)
    v_yb = Column(Float, nullable=True)
    v_br = Column(Float, nullable=True)
    v_rn = Column(Float, nullable=True)
    v_yn = Column(Float, nullable=True)
    v_bn = Column(Float, nullable=True)
    remarks = Column(Text, nullable=True)
    entered_by = Column(String(255), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class MaintSparePart(Base):
    """Machine spare parts inventory register.

    Mirrors the group's Spare Parts Inventory workbook. Current stock, stock
    value and reorder status are DERIVED (opening + in - out, stock x price,
    stock <= min) and computed in the API, never stored, so they can never go
    stale. Stock in/out happen through /spares/api/{id}/move which bumps
    qty_in / qty_out.
    """
    __tablename__ = "maint_spare_parts"

    id = Column(Integer, primary_key=True)
    part_code = Column(String(60), nullable=True, index=True)
    part_name = Column(String(255), nullable=False)
    machine = Column(String(255), nullable=True)          # Machine / Equipment
    manufacturer = Column(String(255), nullable=True)
    unit = Column(String(20), nullable=True)              # No, Set, Mtr...
    opening_qty = Column(Float, nullable=False, default=0)
    qty_in = Column(Float, nullable=False, default=0)
    qty_out = Column(Float, nullable=False, default=0)
    min_stock_level = Column(Float, nullable=False, default=0)
    unit_price = Column(Float, nullable=False, default=0)
    supplier = Column(String(255), nullable=True)
    store_location = Column(String(255), nullable=True)   # Rack / bin / store location
    last_purchase_date = Column(Date, nullable=True)
    # True once a reorder alert has been sent; cleared when stock recovers so the
    # next dip alerts again (avoids re-pinging on every stock-out while low).
    reorder_alerted = Column(Boolean, default=False, nullable=False)
    active = Column(Boolean, default=True, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class MaintPmChecklistItem(Base):
    """A single check point in a machine's Preventive Maintenance check sheet
    (the template). Keyed by machine name so every unit of that machine shares
    one checklist."""
    __tablename__ = "maint_pm_checklist_items"

    id = Column(Integer, primary_key=True)
    machine = Column(String(120), nullable=False, index=True)   # e.g. "ARC WELDING"
    sn = Column(Integer, nullable=True)                          # printed S.N.
    check_point = Column(Text, nullable=False)
    standard = Column(String(255), nullable=True)
    frequency = Column(String(4), nullable=True, default="M")    # M / Y
    sort_order = Column(Integer, nullable=False, default=0)
    active = Column(Boolean, default=True, nullable=False)


class MaintPmCheck(Base):
    """A filled-in PM check sheet for one machine on one date."""
    __tablename__ = "maint_pm_checks"

    id = Column(Integer, primary_key=True)
    machine = Column(String(120), nullable=False, index=True)
    asset_id = Column(Integer, ForeignKey("maint_assets.id"), nullable=True)
    check_date = Column(Date, nullable=False, index=True)
    frequency = Column(String(4), nullable=True, default="M")
    # [{sn, check_point, standard, status: OK|NOT_OK|NA, remark}]
    results = Column(JSON, nullable=True)
    inspected_by = Column(String(120), nullable=True)   # operator
    verified_by = Column(String(120), nullable=True)    # engineer / incharge
    reviewed_by = Column(String(120), nullable=True)
    approved_by = Column(String(120), nullable=True)
    remarks = Column(Text, nullable=True)
    event_id = Column(Integer, ForeignKey("maint_events.id"), nullable=True)
    created_by = Column(String(120), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)

    asset = relationship("MaintAsset")


class MaintIndent(Base):
    """A Spare Parts Purchase Indent request (header + line items)."""
    __tablename__ = "maint_indents"

    id = Column(Integer, primary_key=True)
    indent_no = Column(String(40), unique=True, index=True)
    date_of_request = Column(Date, nullable=True)
    department = Column(String(160), nullable=True)
    requested_by = Column(String(200), nullable=True)   # Name & Emp. ID
    contact = Column(String(200), nullable=True)         # Contact No. / Email
    purpose = Column(String(80), nullable=True)          # Breakdown / Preventive / …
    purpose_other = Column(String(200), nullable=True)
    required_by = Column(Date, nullable=True)
    # [{sn, part_name, part_no, make, machine, unit, qty, stock, remarks}]
    items = Column(JSON, nullable=True)
    remarks = Column(Text, nullable=True)
    status = Column(String(30), nullable=False, default="Open")
    notified = Column(Boolean, default=False, nullable=False)
    notified_at = Column(DateTime, nullable=True)
    created_by = Column(String(120), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


# ---------------------------------------------------------------- Sales Training
class SalesLesson(Base):
    """A single lesson (chapter) in the Metfraa sales-training module."""
    __tablename__ = "sales_lessons"

    id = Column(Integer, primary_key=True)
    code = Column(String(40), unique=True, index=True)   # stable seed key
    track = Column(String(80), nullable=False)           # Foundations / Product & Value / Selling Metfraa
    track_order = Column(Integer, nullable=False, default=0)
    sort_order = Column(Integer, nullable=False, default=0)
    title = Column(String(200), nullable=False)
    summary = Column(String(300), nullable=True)
    body = Column(Text, nullable=True)                   # HTML
    est_minutes = Column(Integer, nullable=True, default=5)
    level = Column(String(24), nullable=True, default="All levels")  # New hire / All levels / Experienced
    active = Column(Boolean, nullable=False, default=True)
    created_at = Column(DateTime, default=datetime.utcnow)


class SalesQuizQuestion(Base):
    """A multiple-choice question in the sales-training quiz."""
    __tablename__ = "sales_quiz_questions"

    id = Column(Integer, primary_key=True)
    code = Column(String(40), unique=True, index=True)
    sort_order = Column(Integer, nullable=False, default=0)
    question = Column(Text, nullable=False)
    options = Column(JSON, nullable=True)                # [{id, text}, …]
    correct_id = Column(String(8), nullable=False)
    explanation = Column(Text, nullable=True)
    active = Column(Boolean, nullable=False, default=True)


class SalesLessonProgress(Base):
    """Marks a lesson as completed by an employee."""
    __tablename__ = "sales_lesson_progress"
    __table_args__ = (UniqueConstraint("employee_id", "lesson_id", name="uq_sales_progress"),)

    id = Column(Integer, primary_key=True)
    employee_id = Column(Integer, ForeignKey("employees.id"), nullable=False, index=True)
    lesson_id = Column(Integer, ForeignKey("sales_lessons.id"), nullable=False, index=True)
    completed_at = Column(DateTime, default=datetime.utcnow)


class SalesQuizAttempt(Base):
    """One recorded attempt at the sales-training quiz."""
    __tablename__ = "sales_quiz_attempts"

    id = Column(Integer, primary_key=True)
    employee_id = Column(Integer, ForeignKey("employees.id"), nullable=False, index=True)
    score = Column(Integer, nullable=False, default=0)
    total = Column(Integer, nullable=False, default=0)
    answers = Column(JSON, nullable=True)               # {question_code: chosen_id}
    attempted_at = Column(DateTime, default=datetime.utcnow)


# ---------------------------------------------------------------- Design Training
class DesignLesson(Base):
    """A lesson (chapter) in the Metfraa design-training course."""
    __tablename__ = "design_lessons"

    id = Column(Integer, primary_key=True)
    code = Column(String(40), unique=True, index=True)
    track = Column(String(80), nullable=False)
    track_order = Column(Integer, nullable=False, default=0)
    sort_order = Column(Integer, nullable=False, default=0)
    title = Column(String(200), nullable=False)
    summary = Column(String(300), nullable=True)
    body = Column(Text, nullable=True)
    est_minutes = Column(Integer, nullable=True, default=5)
    level = Column(String(24), nullable=True, default="All levels")
    active = Column(Boolean, nullable=False, default=True)
    created_at = Column(DateTime, default=datetime.utcnow)


class DesignQuizQuestion(Base):
    """A multiple-choice question in the design-training quiz."""
    __tablename__ = "design_quiz_questions"

    id = Column(Integer, primary_key=True)
    code = Column(String(40), unique=True, index=True)
    sort_order = Column(Integer, nullable=False, default=0)
    question = Column(Text, nullable=False)
    options = Column(JSON, nullable=True)
    correct_id = Column(String(8), nullable=False)
    explanation = Column(Text, nullable=True)
    active = Column(Boolean, nullable=False, default=True)


class DesignLessonProgress(Base):
    """Marks a design lesson as completed by an employee."""
    __tablename__ = "design_lesson_progress"
    __table_args__ = (UniqueConstraint("employee_id", "lesson_id", name="uq_design_progress"),)

    id = Column(Integer, primary_key=True)
    employee_id = Column(Integer, ForeignKey("employees.id"), nullable=False, index=True)
    lesson_id = Column(Integer, ForeignKey("design_lessons.id"), nullable=False, index=True)
    completed_at = Column(DateTime, default=datetime.utcnow)


class DesignQuizAttempt(Base):
    """One recorded attempt at the design-training quiz."""
    __tablename__ = "design_quiz_attempts"

    id = Column(Integer, primary_key=True)
    employee_id = Column(Integer, ForeignKey("employees.id"), nullable=False, index=True)
    score = Column(Integer, nullable=False, default=0)
    total = Column(Integer, nullable=False, default=0)
    answers = Column(JSON, nullable=True)
    attempted_at = Column(DateTime, default=datetime.utcnow)


# ---------------------------------------------------------------- CRM
class CrmLead(Base):
    """A sales lead / opportunity in the CRM pipeline."""
    __tablename__ = "crm_leads"

    id = Column(Integer, primary_key=True)
    company = Column(String(200), nullable=True)
    contact_name = Column(String(160), nullable=True)
    phone = Column(String(40), nullable=True)
    email = Column(String(160), nullable=True)
    designation = Column(String(120), nullable=True)
    source = Column(String(40), nullable=True)            # Website / Referral / …
    location = Column(String(160), nullable=True)
    stage = Column(String(30), nullable=False, default="New")
    owner = Column(String(120), nullable=True)            # salesperson
    est_value = Column(Float, nullable=True)
    next_follow_up = Column(Date, nullable=True)
    notes = Column(Text, nullable=True)
    lost_reason = Column(String(300), nullable=True)
    created_by = Column(String(120), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class CrmEnquiry(Base):
    """A building requirement (enquiry) raised against a lead."""
    __tablename__ = "crm_enquiries"

    id = Column(Integer, primary_key=True)
    enquiry_no = Column(String(40), unique=True, index=True)
    lead_id = Column(Integer, ForeignKey("crm_leads.id"), nullable=True, index=True)
    date = Column(Date, nullable=True)
    building_use = Column(String(160), nullable=True)      # warehouse / factory / …
    length_m = Column(Float, nullable=True)
    width_m = Column(Float, nullable=True)
    eave_height_m = Column(Float, nullable=True)
    bay_spacing_m = Column(Float, nullable=True)
    clear_span = Column(Boolean, default=False)
    crane = Column(Boolean, default=False)
    crane_capacity = Column(String(60), nullable=True)
    mezzanine = Column(Boolean, default=False)
    cladding = Column(String(200), nullable=True)
    location = Column(String(160), nullable=True)
    required_by = Column(Date, nullable=True)
    budget = Column(Float, nullable=True)
    status = Column(String(30), nullable=False, default="Open")   # Open / Quoted / Closed
    notes = Column(Text, nullable=True)
    created_by = Column(String(120), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)


class CrmQuotation(Base):
    """A quotation (header + line items) raised for a lead / enquiry."""
    __tablename__ = "crm_quotations"

    id = Column(Integer, primary_key=True)
    quote_no = Column(String(40), unique=True, index=True)
    lead_id = Column(Integer, ForeignKey("crm_leads.id"), nullable=True, index=True)
    enquiry_id = Column(Integer, ForeignKey("crm_enquiries.id"), nullable=True, index=True)
    date = Column(Date, nullable=True)
    valid_until = Column(Date, nullable=True)
    customer_company = Column(String(200), nullable=True)
    customer_name = Column(String(160), nullable=True)
    customer_address = Column(Text, nullable=True)
    customer_contact = Column(String(160), nullable=True)   # phone / email
    project = Column(String(200), nullable=True)
    # [{sn, description, qty, unit, rate, amount}]
    items = Column(JSON, nullable=True)
    discount = Column(Float, nullable=True, default=0)       # flat amount
    gst_pct = Column(Float, nullable=True, default=18)
    subtotal = Column(Float, nullable=True, default=0)
    gst_amount = Column(Float, nullable=True, default=0)
    total = Column(Float, nullable=True, default=0)
    terms = Column(Text, nullable=True)
    status = Column(String(30), nullable=False, default="Draft")  # Draft/Sent/Accepted/Rejected
    sent_at = Column(DateTime, nullable=True)
    sent_to = Column(String(200), nullable=True)
    created_by = Column(String(120), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class CrmEnquiryDoc(Base):
    """A document attached to a CRM enquiry (bytes stored in Postgres,
    following the ExpensePendingUpload pattern — Vercel has no writable disk)."""
    __tablename__ = "crm_enquiry_docs"

    id = Column(Integer, primary_key=True)
    enquiry_id = Column(Integer, ForeignKey("crm_enquiries.id"), nullable=False, index=True)
    filename = Column(String(300), nullable=False)
    mime_type = Column(String(100), default="application/octet-stream")
    size_bytes = Column(Integer, default=0)
    content = Column(LargeBinary, nullable=False)
    uploaded_by = Column(String(120), nullable=True)
    uploaded_at = Column(DateTime, default=datetime.utcnow)


# ---------------------------------------------------------------- CRM Ledger / KYC
class CrmLedgerForm(Base):
    """A customer ledger-creation (KYC) data sheet, usually generated after a
    quotation is confirmed. Filled by the customer on a public tokenised link."""
    __tablename__ = "crm_ledger_forms"

    id = Column(Integer, primary_key=True)
    ref = Column(String(40), unique=True, index=True)       # KYC-YYYY-####
    token = Column(String(40), unique=True, index=True)     # public link token
    lead_id = Column(Integer, ForeignKey("crm_leads.id"), nullable=True, index=True)
    quotation_id = Column(Integer, ForeignKey("crm_quotations.id"), nullable=True, index=True)
    # link_sent -> submitted -> approved / in_sap / rejected
    status = Column(String(20), nullable=False, default="link_sent")

    company_name = Column(String(200), nullable=True)
    company_type = Column(String(160), nullable=True)
    contact_number = Column(String(60), nullable=True)
    email = Column(String(160), nullable=True)
    contact_person = Column(String(160), nullable=True)
    type_of_buyer = Column(JSON, nullable=True)             # ["OEM", ...]
    type_of_buyer_other = Column(String(160), nullable=True)
    industry_segment = Column(String(120), nullable=True)
    industry_segment_other = Column(String(120), nullable=True)
    usage = Column(String(40), nullable=True)              # Once / Monthly Requirement

    billing_address = Column(Text, nullable=True)
    billing_pincode = Column(String(20), nullable=True)
    billing_district = Column(String(120), nullable=True)
    billing_state = Column(String(120), nullable=True)
    billing_gstin = Column(String(20), nullable=True)
    company_reg_type = Column(String(60), nullable=True)   # PVT LTD / GOVT PSU / LLP / Proprietorship

    bank_trade_name = Column(String(200), nullable=True)
    bank_account_number = Column(String(60), nullable=True)
    ifsc_code = Column(String(20), nullable=True)

    shipping_same = Column(Boolean, default=False)
    shipping_trade_name = Column(String(200), nullable=True)
    shipping_address = Column(Text, nullable=True)
    shipping_pincode = Column(String(20), nullable=True)
    shipping_district = Column(String(120), nullable=True)
    shipping_state = Column(String(120), nullable=True)
    shipping_gstin = Column(String(20), nullable=True)

    remarks = Column(Text, nullable=True)                  # admin notes
    reviewed_by = Column(String(120), nullable=True)
    created_by = Column(String(120), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    submitted_at = Column(DateTime, nullable=True)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class CrmLedgerDoc(Base):
    """A document uploaded against a ledger form (GST cert, cancelled cheque)."""
    __tablename__ = "crm_ledger_docs"

    id = Column(Integer, primary_key=True)
    ledger_id = Column(Integer, ForeignKey("crm_ledger_forms.id"), nullable=False, index=True)
    kind = Column(String(30), nullable=True)               # gst_billing / cheque / gst_shipping
    filename = Column(String(300), nullable=False)
    mime_type = Column(String(100), default="application/octet-stream")
    size_bytes = Column(Integer, default=0)
    content = Column(LargeBinary, nullable=False)
    uploaded_at = Column(DateTime, default=datetime.utcnow)


class CodeBook(Base):
    """A reference code book / standard (IS, ASCE, AISC …) linked by URL.

    The PDFs are large (10-30 MB each), so they live in external storage
    (Vercel Blob) rather than the app bundle; we keep only the public URL.
    """
    __tablename__ = "code_books"

    id = Column(Integer, primary_key=True)
    category = Column(String(120), default="Code Books", index=True)  # e.g. IS codes
    title = Column(String(300), nullable=False)
    url = Column(Text, nullable=False)                     # public view/download URL
    sort = Column(Integer, default=0)
    created_by = Column(String(120), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)


class PartyMaster(Base):
    """A business-partner (customer / vendor) onboarding submission, filled by
    the party on a public link. On submit a Metfraa-branded PDF is produced and
    stored in the DB and on OneDrive (folder 'Party Master Data')."""
    __tablename__ = "party_master_forms"

    id = Column(Integer, primary_key=True)
    ref = Column(String(40), unique=True, index=True)       # PM-YYYY-####
    token = Column(String(40), unique=True, index=True)     # public draft token
    status = Column(String(20), nullable=False, default="link_sent")  # link_sent/submitted/approved/rejected

    party_type = Column(String(20), nullable=True)          # customer / vendor
    party_name = Column(String(200), nullable=True)
    display_name = Column(String(200), nullable=True)
    gstin = Column(String(20), nullable=True)
    city = Column(String(120), nullable=True)
    state = Column(String(120), nullable=True)
    email = Column(String(160), nullable=True)
    contact_number = Column(String(60), nullable=True)

    data = Column(JSON, nullable=True)                      # full submitted payload

    pdf_content = Column(LargeBinary, nullable=True)
    pdf_filename = Column(String(300), nullable=True)
    onedrive_url = Column(Text, nullable=True)
    onedrive_path = Column(Text, nullable=True)

    reviewed_by = Column(String(120), nullable=True)
    remarks = Column(Text, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    submitted_at = Column(DateTime, nullable=True)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class PartyMasterDoc(Base):
    """A document uploaded against a party-master submission (GST/MSME/PAN/cheque)."""
    __tablename__ = "party_master_docs"

    id = Column(Integer, primary_key=True)
    party_id = Column(Integer, ForeignKey("party_master_forms.id"), nullable=False, index=True)
    kind = Column(String(40), nullable=True)               # gst_certificate / msme_certificate / pan_card / cancelled_cheque
    filename = Column(String(300), nullable=False)
    mime_type = Column(String(100), default="application/octet-stream")
    size_bytes = Column(Integer, default=0)
    content = Column(LargeBinary, nullable=False)
    uploaded_at = Column(DateTime, default=datetime.utcnow)


# ============================================================
# Project Billing / Site Works (new Project Operations) — Slice 1
# Self-contained module: its own sites + BOQ, separate from the legacy
# Proj* attendance tables (which are retired but kept for history).
# ============================================================

class PWSite(Base):
    __tablename__ = "pw_sites"
    id = Column(Integer, primary_key=True)
    name = Column(String(200), nullable=False)
    client = Column(String(200))
    wo_no = Column(String(120))          # work order / PO reference
    location = Column(String(200))
    status = Column(String(20), default="open", nullable=False)  # open / closed
    # Per-site billing rates — feed the RA bill deductions (Slice 3).
    retention_pct = Column(Float, default=5)
    cess_pct = Column(Float, default=1)
    tds_pct = Column(Float, default=2)
    gst_pct = Column(Float, default=18)
    # Per-site payroll config (Slice 5): statutory % and the pay-week start day.
    pf_pct = Column(Float, default=12)
    esi_pct = Column(Float, default=0.75)
    week_start_dow = Column(Integer, default=5)   # Mon=0 .. Sun=6 ; 5 = Saturday
    # Per-site daywork/hire rate override (Setup): own_rates true => use rates_json,
    # else fall back to the module default rates in pw_config.
    own_rates = Column(Boolean, default=False)
    rates_json = Column(Text)        # {"trades":{t:{pay,bill}},"machines":{m:{cost,bill}},"ot_rate":,"ot_bill":}
    start_date = Column(Date, nullable=True)   # mobilisation / site start
    end_date = Column(Date, nullable=True)     # contractual end
    po_filename = Column(String(255))
    po_content = Column(LargeBinary)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class PWBoqItem(Base):
    __tablename__ = "pw_boq_items"
    id = Column(Integer, primary_key=True)
    site_id = Column(Integer, ForeignKey("pw_sites.id"), index=True, nullable=False)
    sn = Column(Integer)
    code = Column(String(60))
    description = Column(Text, nullable=False)
    unit = Column(String(30))
    qty = Column(Float, default=0)
    rate = Column(Float, default=0)
    sort_order = Column(Integer, default=0)
    created_at = Column(DateTime, default=datetime.utcnow)


class PWJmr(Base):
    __tablename__ = "pw_jmr"
    id = Column(Integer, primary_key=True)
    site_id = Column(Integer, ForeignKey("pw_sites.id"), index=True, nullable=False)
    ref = Column(String(40))
    title = Column(String(200))
    jdate = Column(Date)
    status = Column(String(20), default="draft", nullable=False)  # draft / signed
    measured_by = Column(String(120))
    checked_by = Column(String(120))
    remarks = Column(Text)
    created_at = Column(DateTime, default=datetime.utcnow)
    signed_at = Column(DateTime)


class PWMeasurement(Base):
    __tablename__ = "pw_measurements"
    id = Column(Integer, primary_key=True)
    site_id = Column(Integer, ForeignKey("pw_sites.id"), index=True, nullable=False)
    boq_item_id = Column(Integer, ForeignKey("pw_boq_items.id"), index=True)  # nullable
    jmr_id = Column(Integer, ForeignKey("pw_jmr.id"), index=True)  # null = not yet in a JMR
    mdate = Column(Date)
    description = Column(Text)
    nos = Column(Float, default=1)      # No.
    length = Column(Float)              # L
    breadth = Column(Float)             # B
    depth = Column(Float)              # D
    unit = Column(String(30))
    qty = Column(Float, default=0)      # computed No x L x B x D (blank dim = 1)
    remarks = Column(String(300))
    sort_order = Column(Integer, default=0)
    created_at = Column(DateTime, default=datetime.utcnow)


class PWBill(Base):
    __tablename__ = "pw_bills"
    id = Column(Integer, primary_key=True)
    site_id = Column(Integer, ForeignKey("pw_sites.id"), index=True, nullable=False)
    ref = Column(String(40))
    bill_no = Column(Integer)
    bill_date = Column(Date)
    bill_type = Column(String(20), default="item_rate")  # item_rate / daywork
    status = Column(String(20), default="draft", nullable=False)  # draft / approved
    # Deduction rates snapshotted from the site at creation (editable per bill).
    retention_pct = Column(Float, default=5)
    cess_pct = Column(Float, default=1)
    tds_pct = Column(Float, default=2)
    gst_pct = Column(Float, default=18)
    advance_recovery = Column(Float, default=0)
    received = Column(Float, default=0)   # payment received against this bill (for dashboard)
    remarks = Column(Text)
    created_at = Column(DateTime, default=datetime.utcnow)
    approved_at = Column(DateTime)


class PWBillLine(Base):
    __tablename__ = "pw_bill_lines"
    id = Column(Integer, primary_key=True)
    bill_id = Column(Integer, ForeignKey("pw_bills.id"), index=True, nullable=False)
    boq_item_id = Column(Integer, ForeignKey("pw_boq_items.id"), index=True)  # nullable (daywork/extra)
    description = Column(Text)
    unit = Column(String(30))
    rate = Column(Float, default=0)
    qty = Column(Float, default=0)
    amount = Column(Float, default=0)
    sort_order = Column(Integer, default=0)


# ====================================================================
# Project Operations — Payroll (daily wages) : workers, teams,
# daily attendance (muster), advances, and weekly pay runs.
# Self-contained within the new /projects module; faithful to the
# Site Works artifact payroll model (Sat->Fri week, P/H/A + OT).
# ====================================================================

class PWGang(Base):
    """A team: a labour gang under a mukadam, or a labour sub-contractor
    paid in one go."""
    __tablename__ = "pw_gangs"
    id = Column(Integer, primary_key=True)
    site_id = Column(Integer, ForeignKey("pw_sites.id"), index=True, nullable=False)
    name = Column(String(160), nullable=False)
    gtype = Column(String(20), default="gang")       # gang / contractor
    leader = Column(String(160))
    phone = Column(String(40))
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class PWWorker(Base):
    __tablename__ = "pw_workers"
    id = Column(Integer, primary_key=True)
    site_id = Column(Integer, ForeignKey("pw_sites.id"), index=True, nullable=False)
    code = Column(String(40))
    name = Column(String(160), nullable=False)
    trade = Column(String(80))
    skill = Column(String(40))                        # skilled / semi / unskilled (free)
    wage = Column(Float, default=0)                   # fixed daily wage (required > 0)
    ot_rate = Column(Float, nullable=True)            # per hour; blank => wage / 8
    gang_id = Column(Integer, ForeignKey("pw_gangs.id"), index=True)   # nullable
    pay_to = Column(String(20), default="self")       # self / gang / contractor
    active = Column(Boolean, default=True, nullable=False)
    phone = Column(String(40))
    pay_ref = Column(String(120))                     # UPI id / last 4 (no full acct)
    join_date = Column(Date, nullable=True)
    pf = Column(Boolean, default=False)
    esi = Column(Boolean, default=False)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class PWAttendance(Base):
    """One row per worker per day. status P=present, H=half, A=absent."""
    __tablename__ = "pw_attendance"
    __table_args__ = (UniqueConstraint("site_id", "worker_id", "mdate",
                                       name="uq_pw_att_site_worker_date"),)
    id = Column(Integer, primary_key=True)
    site_id = Column(Integer, ForeignKey("pw_sites.id"), index=True, nullable=False)
    worker_id = Column(Integer, ForeignKey("pw_workers.id"), index=True, nullable=False)
    mdate = Column(Date, index=True, nullable=False)
    status = Column(String(2), default="A")           # P / H / A
    ot_hours = Column(Float, default=0)
    locked = Column(Boolean, default=False)           # set when its week is paid
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class PWAdvance(Base):
    __tablename__ = "pw_advances"
    id = Column(Integer, primary_key=True)
    site_id = Column(Integer, ForeignKey("pw_sites.id"), index=True, nullable=False)
    worker_id = Column(Integer, ForeignKey("pw_workers.id"), index=True, nullable=False)
    atype = Column(String(20), default="advance")     # advance/mess/tools/fine/other
    amount = Column(Float, default=0)
    adate = Column(Date, nullable=False)
    note = Column(String(300))
    pay_id = Column(Integer, ForeignKey("pw_pay_runs.id"), index=True)  # set when closed
    created_at = Column(DateTime, default=datetime.utcnow)


class PWPayRun(Base):
    __tablename__ = "pw_pay_runs"
    __table_args__ = (UniqueConstraint("site_id", "week_start",
                                       name="uq_pw_pay_site_week"),)
    id = Column(Integer, primary_key=True)
    site_id = Column(Integer, ForeignKey("pw_sites.id"), index=True, nullable=False)
    week_start = Column(Date, nullable=False)         # Saturday
    week_end = Column(Date, nullable=False)           # Friday
    status = Column(String(20), default="draft", nullable=False)   # draft / paid
    pf_pct = Column(Float, default=12)
    esi_pct = Column(Float, default=0.75)
    totals_json = Column(Text)                        # snapshot totals
    lines_json = Column(Text)                         # snapshot lines (locked at paid)
    generated_at = Column(DateTime, default=datetime.utcnow)
    paid_date = Column(Date, nullable=True)


# ====================================================================
# Project Operations — Setup/config, Daily report (DPR) and
# Mobilisation checklist. Completes the Site Works artifact port.
# ====================================================================

class PWConfig(Base):
    """Single-row (id=1) module config: firm details, trade/machine lists,
    default statutory % and default daywork/hire rates."""
    __tablename__ = "pw_config"
    id = Column(Integer, primary_key=True)
    company_name = Column(String(200))
    company_address = Column(String(400))
    gstin = Column(String(40))
    pan = Column(String(40))
    trades = Column(Text)        # one per line
    machines = Column(Text)      # one per line
    pf_pct = Column(Float, default=12)
    esi_pct = Column(Float, default=0.75)
    rates_json = Column(Text)    # default rates {"trades":{},"machines":{},"ot_rate":,"ot_bill":}
    show_peb = Column(Boolean, default=False)   # PM — PEB tile on the ops landing (hidden until enabled)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class PWDpr(Base):
    """Daily site report (DPR) — one per site per date."""
    __tablename__ = "pw_dpr"
    __table_args__ = (UniqueConstraint("site_id", "ddate", name="uq_pw_dpr_site_date"),)
    id = Column(Integer, primary_key=True)
    site_id = Column(Integer, ForeignKey("pw_sites.id"), index=True, nullable=False)
    ddate = Column(Date, index=True, nullable=False)
    labour_json = Column(Text)       # {trade: count}
    ot_total = Column(Float, default=0)
    machines_json = Column(Text)     # [{name, hours}]
    activities_json = Column(Text)   # [{boq_item_id, desc, qty, unit, location}]
    materials_json = Column(Text)    # [{item, qty, unit, challan, supplier}]
    night = Column(Float, default=0)
    shift_hours = Column(String(40))
    weather = Column(String(120))
    visitors = Column(String(300))
    remarks = Column(Text)
    hindrance = Column(Text)
    safety = Column(Text)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class PWChk(Base):
    """Mobilisation checklist item (per site)."""
    __tablename__ = "pw_chk"
    id = Column(Integer, primary_key=True)
    site_id = Column(Integer, ForeignKey("pw_sites.id"), index=True, nullable=False)
    sr = Column(Integer, default=0)
    title = Column(String(200), nullable=False)
    detail = Column(Text)
    category = Column(String(80), default="Other")
    owner = Column(String(120))
    due = Column(Date, nullable=True)
    ref = Column(String(160))
    critical = Column(Boolean, default=False)   # blocks mobilisation
    status = Column(String(20), default="pending")  # pending/doing/done/na
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


# ====================================================================
# Project Operations — Contractor-bill payroll (rebuilt Dec 2026 to
# match Metfraa's real site process): vendors/contractors raise weekly
# bills (mandays + OT + machine, or measured work), 1% TDS; a weekly
# payment run recommends -> approves against each bill with a running
# balance. Replaces the per-worker daily-muster model.
# ====================================================================

class PWVendor(Base):
    __tablename__ = "pw_vendors"
    id = Column(Integer, primary_key=True)
    name = Column(String(200), nullable=False)
    vtype = Column(String(20), default="labour")   # labour / supplier / machinery / vendor
    erp_no = Column(String(40))                     # SAP B1 business-partner code
    gstin = Column(String(40))
    tds_pct = Column(Float, default=1)
    phone = Column(String(40))
    pay_ref = Column(String(120))                   # UPI id / last 4 (no full acct)
    active = Column(Boolean, default=True, nullable=False)
    notes = Column(String(300))
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class PWConBill(Base):
    """A contractor/supplier weekly bill for a site."""
    __tablename__ = "pw_con_bills"
    id = Column(Integer, primary_key=True)
    site_id = Column(Integer, ForeignKey("pw_sites.id"), index=True, nullable=False)
    vendor_id = Column(Integer, ForeignKey("pw_vendors.id"), index=True, nullable=False)
    module = Column(String(12), default="peb", index=True)  # civil | peb
    category = Column(String(20), default="labour")   # labour / supplier / machinery / vendor
    bill_no = Column(String(80))
    bill_date = Column(Date, nullable=True)
    period_start = Column(Date, nullable=True)
    period_end = Column(Date, nullable=True)
    lines_json = Column(Text)        # [{desc, unit, qty, rate, amount}]
    gross = Column(Float, default=0)
    tds_pct = Column(Float, default=1)
    tds_amount = Column(Float, default=0)
    bill_value = Column(Float, default=0)   # gross - tds (what is payable)
    remarks = Column(String(400))
    status = Column(String(20), default="open")   # open / closed
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class PWPayApproval(Base):
    """One weekly recommend/approve against a bill. A weekly payment run
    is all approvals that share a week_date."""
    __tablename__ = "pw_pay_approvals"
    id = Column(Integer, primary_key=True)
    bill_id = Column(Integer, ForeignKey("pw_con_bills.id"), index=True, nullable=False)
    site_id = Column(Integer, ForeignKey("pw_sites.id"), index=True)
    vendor_id = Column(Integer, ForeignKey("pw_vendors.id"), index=True)
    week_date = Column(Date, index=True, nullable=False)
    recommended = Column(Float, default=0)
    approved = Column(Float, default=0)
    reason = Column(String(400))
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class PWManpower(Base):
    """Daily manpower / attendance log (NMR-style) — per site + contractor + date.
    No individual worker names (the site workbooks track head-count, not names)."""
    __tablename__ = "pw_manpower"
    __table_args__ = (UniqueConstraint("site_id", "vendor_id", "mdate",
                                       name="uq_pw_manpower_site_vendor_date"),)
    id = Column(Integer, primary_key=True)
    site_id = Column(Integer, ForeignKey("pw_sites.id"), index=True, nullable=False)
    vendor_id = Column(Integer, ForeignKey("pw_vendors.id"), index=True, nullable=True)
    mdate = Column(Date, index=True, nullable=False)
    manpower = Column(Float, default=0)       # head count that day
    in_time = Column(String(20))
    out_time = Column(String(20))
    hrs_per_head = Column(Float, default=8)
    total_hrs = Column(Float, default=0)      # manpower * hrs_per_head (auto if blank)
    remark = Column(String(200))
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class PWSiteVendor(Base):
    """A contractor assigned to a site, with how they're rated there:
    'category' (per-trade rate rows in pw_vendor_rates) or 'lump' (a single
    measured/unit rate, e.g. Rs 8.4/kg — counted as plain manpower)."""
    __tablename__ = "pw_site_vendors"
    __table_args__ = (UniqueConstraint("site_id", "vendor_id", name="uq_pw_site_vendor"),)
    id = Column(Integer, primary_key=True)
    site_id = Column(Integer, ForeignKey("pw_sites.id"), index=True, nullable=False)
    vendor_id = Column(Integer, ForeignKey("pw_vendors.id"), index=True, nullable=False)
    mode = Column(String(20), default="category")   # category / lump
    lump_unit = Column(String(20))                   # Kg, Sqm, MT, Nos …
    lump_rate = Column(Float, default=0)
    active = Column(Boolean, default=True, nullable=False)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class PWVendorRate(Base):
    """Per-category daily wage rate for a contractor at a site."""
    __tablename__ = "pw_vendor_rates"
    __table_args__ = (UniqueConstraint("site_id", "vendor_id", "category",
                                       name="uq_pw_vendor_rate"),)
    id = Column(Integer, primary_key=True)
    site_id = Column(Integer, ForeignKey("pw_sites.id"), index=True, nullable=False)
    vendor_id = Column(Integer, ForeignKey("pw_vendors.id"), index=True, nullable=False)
    category = Column(String(60), nullable=False)
    rate = Column(Float, default=0)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class PWAttn(Base):
    """Category-wise site attendance entered by the site engineer, with a
    mandatory photo (stored on OneDrive). module = civil | peb."""
    __tablename__ = "pw_attn"
    __table_args__ = (UniqueConstraint("site_id", "vendor_id", "adate",
                                       name="uq_pw_attn_site_vendor_date"),)
    id = Column(Integer, primary_key=True)
    site_id = Column(Integer, ForeignKey("pw_sites.id"), index=True, nullable=False)
    vendor_id = Column(Integer, ForeignKey("pw_vendors.id"), index=True, nullable=True)
    adate = Column(Date, index=True, nullable=False)
    module = Column(String(10), default="peb")        # civil | peb
    counts_json = Column(Text)                         # {category: count} (optional split)
    manpower = Column(Float, default=0)                # head count that day (NMR)
    in_time = Column(String(20))                       # start time (free text, e.g. 8:00)
    out_time = Column(String(20))                      # end time
    hrs_per_head = Column(Float, default=8)
    total_hrs = Column(Float, default=0)               # manpower * hrs_per_head (auto if blank)
    ot_hours = Column(Float, default=0)
    photo_path = Column(String(400))                   # OneDrive path
    note = Column(Text)                                # remark / activities (long, NMR-style)
    submitted_by_id = Column(Integer, index=True)      # Employee.id
    submitted_by_name = Column(String(160))
    submitted_at = Column(DateTime, default=datetime.utcnow)
    status = Column(String(20), default="submitted")   # submitted (payment carries approval)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class PWPayWeek(Base):
    """A weekly wage run for one payment cycle (Friday -> Thursday).

    Built from pw_attn x pw_vendor_rates for the week. Moves through the
    approval chain: draft -> verified (Projects team) -> approved (Management,
    which emails Accounts) -> sent. One run per (module, week_start)."""
    __tablename__ = "pw_pay_weeks"
    __table_args__ = (UniqueConstraint("module", "week_start",
                                       name="uq_pw_pay_week"),)
    id = Column(Integer, primary_key=True)
    module = Column(String(10), default="peb")          # civil | peb
    week_start = Column(Date, index=True, nullable=False)   # Friday
    week_end = Column(Date, nullable=False)                 # Thursday
    status = Column(String(20), default="draft")        # draft|verified|approved|sent
    total = Column(Float, default=0)                    # sum of line amounts
    built_at = Column(DateTime, default=datetime.utcnow)
    verified_by_id = Column(Integer)
    verified_by_name = Column(String(160))
    verified_at = Column(DateTime)
    approved_by_id = Column(Integer)
    approved_by_name = Column(String(160))
    approved_at = Column(DateTime)
    sent_at = Column(DateTime)
    note = Column(String(400))
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class PWPayLine(Base):
    """One contractor's line on a weekly pay run: computed from the week's
    attendance, with an editable final amount."""
    __tablename__ = "pw_pay_lines"
    id = Column(Integer, primary_key=True)
    week_id = Column(Integer, ForeignKey("pw_pay_weeks.id"), index=True, nullable=False)
    site_id = Column(Integer, ForeignKey("pw_sites.id"), index=True, nullable=False)
    vendor_id = Column(Integer, ForeignKey("pw_vendors.id"), index=True, nullable=False)
    site_name = Column(String(160))
    vendor_name = Column(String(160))
    detail_json = Column(Text)          # [{category, mandays, rate, amount}] or lump
    mandays = Column(Float, default=0)  # total mandays across categories
    ot_hours = Column(Float, default=0)
    computed = Column(Float, default=0) # amount the attendance x rate produced
    amount = Column(Float, default=0)   # final payable (editable, defaults = computed)
    tds_pct = Column(Float, default=1)
    note = Column(String(300))
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


# ==================================================================
# Project Management — new sub-modules (Material, Machinery, Misc)
# ==================================================================

class PWMaterial(Base):
    """Material master (common across sites)."""
    __tablename__ = "pw_materials"
    id = Column(Integer, primary_key=True)
    name = Column(String(160), nullable=False)
    unit = Column(String(24), default="nos")      # nos, kg, m, bag, ltr, cum ...
    category = Column(String(80))                 # 'Construction material' | 'Tools & Plants'
    grade = Column(String(160))                   # grade / specification (construction materials)
    active = Column(Boolean, default=True)
    notes = Column(String(300))
    created_at = Column(DateTime, default=datetime.utcnow)


class PWMatMove(Base):
    """A material movement at a site: receipt (+stock), issue (-stock) or usage
    (consumption). On-hand = receipts - issues."""
    __tablename__ = "pw_mat_moves"
    id = Column(Integer, primary_key=True)
    site_id = Column(Integer, ForeignKey("pw_sites.id"), index=True, nullable=False)
    material_id = Column(Integer, ForeignKey("pw_materials.id"), index=True, nullable=False)
    mdate = Column(Date, index=True, nullable=False)
    move_type = Column(String(10), default="receipt")   # receipt | issue | usage
    qty = Column(Float, default=0)
    ref = Column(String(120))          # DC / invoice / indent no
    party = Column(String(160))        # supplier (receipt) or work-area / gang (issue/usage)
    rate = Column(Float, default=0)    # optional, for valuation
    remark = Column(String(300))
    photo_path = Column(String(512))   # OneDrive path (receipt material photo)
    doc_path = Column(String(512))     # OneDrive path (receipt DC / invoice document)
    doc_name = Column(String(200))     # original document filename
    by_id = Column(Integer)
    by_name = Column(String(160))
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class PWMachine(Base):
    """Hired machinery master (common across sites)."""
    __tablename__ = "pw_machines"
    id = Column(Integer, primary_key=True)
    name = Column(String(160), nullable=False)    # e.g. JCB, Crane 20T, Hydra
    mtype = Column(String(80))
    vendor = Column(String(160))                  # legacy free-text (whom it is hired from)
    vendor_id = Column(Integer, ForeignKey("pw_vendors.id"), index=True)  # rental contractor
    day_rate = Column(Float, default=0)           # informational
    rate_basis = Column(String(20), default="day")  # day | hour | shift
    active = Column(Boolean, default=True)
    notes = Column(String(300))
    created_at = Column(DateTime, default=datetime.utcnow)


class PWMacUsage(Base):
    """Daily machinery usage log at a site (log only — no computed amount)."""
    __tablename__ = "pw_mac_usage"
    id = Column(Integer, primary_key=True)
    site_id = Column(Integer, ForeignKey("pw_sites.id"), index=True, nullable=False)
    machine_id = Column(Integer, ForeignKey("pw_machines.id"), index=True, nullable=False)
    vendor_id = Column(Integer, ForeignKey("pw_vendors.id"), index=True)  # rental contractor
    udate = Column(Date, index=True, nullable=False)
    qty = Column(Float, default=0)             # days / hours / shifts used
    basis = Column(String(20), default="day")
    meter_start = Column(Float)
    meter_end = Column(Float)
    operator = Column(String(160))
    remark = Column(String(300))
    by_id = Column(Integer)
    by_name = Column(String(160))
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class PWMacBill(Base):
    """A machinery hire bill (amount entered manually) going through the
    verify -> approve -> email-Accounts chain."""
    __tablename__ = "pw_mac_bills"
    id = Column(Integer, primary_key=True)
    site_id = Column(Integer, ForeignKey("pw_sites.id"), index=True, nullable=False)
    machine_id = Column(Integer, ForeignKey("pw_machines.id"))
    vendor = Column(String(160))
    bill_no = Column(String(120))
    bill_date = Column(Date, index=True)
    period_from = Column(Date)
    period_to = Column(Date)
    amount = Column(Float, default=0)          # manual
    remark = Column(String(400))
    status = Column(String(20), default="draft")   # draft|verified|approved|sent
    verified_by_id = Column(Integer); verified_by_name = Column(String(160)); verified_at = Column(DateTime)
    approved_by_id = Column(Integer); approved_by_name = Column(String(160)); approved_at = Column(DateTime)
    sent_at = Column(DateTime)
    by_id = Column(Integer); by_name = Column(String(160))
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class PWMiscExp(Base):
    """A miscellaneous site expenditure going through the verify -> approve ->
    email-Accounts chain."""
    __tablename__ = "pw_misc_exp"
    id = Column(Integer, primary_key=True)
    site_id = Column(Integer, ForeignKey("pw_sites.id"), index=True, nullable=False)
    edate = Column(Date, index=True, nullable=False)
    category = Column(String(80))              # food, transport, consumables, other ...
    description = Column(String(400))
    amount = Column(Float, default=0)
    paid_to = Column(String(160))
    bill_ref = Column(String(120))
    status = Column(String(20), default="draft")   # draft|verified|approved|sent
    verified_by_id = Column(Integer); verified_by_name = Column(String(160)); verified_at = Column(DateTime)
    approved_by_id = Column(Integer); approved_by_name = Column(String(160)); approved_at = Column(DateTime)
    sent_at = Column(DateTime)
    by_id = Column(Integer); by_name = Column(String(160))
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
