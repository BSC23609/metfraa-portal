"""Metfraa Portal — main FastAPI application.

One app, one login: KPI Tracker + Expense + EHS. Built on the KPI Tracker
foundation — KPI routes stay flat so existing bookmarks keep working.
"""
import os
from contextlib import asynccontextmanager
from fastapi import Depends, FastAPI, Request
from fastapi.responses import HTMLResponse, RedirectResponse
import logging
import pathlib
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from sqlalchemy.orm import Session

from .config import get_settings
from .database import Base, engine, get_db
from .deps import get_optional_user
from .models import Employee
from .routes import auth as auth_routes
from .routes import dashboard as dashboard_routes
from .routes import admin as admin_routes
from .routes import reports as reports_routes
from .routes import task_reports as task_reports_routes
from .routes import monthly_kpi as monthly_kpi_routes
from .routes import site_visits as site_visits_routes
from .routes import cron as cron_routes
from .routes import gatepass as gatepass_routes
from .routes import plant as plant_routes
from .routes import project_ops as project_ops_routes
from .routes import site_works as site_works_routes
from .routes import maint as maint_routes
from .routes import spares as spares_routes
from .routes import indent as indent_routes
from .routes import sales_training as sales_training_routes
from .routes import design_training as design_training_routes
from .routes import crm as crm_routes
from .routes import ledger as ledger_routes
from .routes import code_books as code_books_routes
from .routes import party as party_routes
from .routes import gatepass_public as gatepass_public_routes
from .routes import tgt26 as tgt26_routes
from .routes import ehs as ehs_routes
from .routes import ehs_ui as ehs_ui_routes
from .routes import expense as expense_routes
from .routes import expense_ui as expense_ui_routes
from .routes import people as people_routes
from .services.scheduler import start_scheduler
from .startup_migrations import run_startup_migrations, ensure_schema

settings = get_settings()

IS_VERCEL = bool(os.getenv("VERCEL"))


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Init DB + scheduler. On Vercel: skip create_all unless INIT_DB=true,
    never run APScheduler (vercel.json crons hit /cron/* instead)."""
    if not IS_VERCEL:
        data_dir = os.path.join(os.path.dirname(__file__), "data")
        os.makedirs(data_dir, exist_ok=True)

    # Schema is kept current automatically: ensure_schema() fingerprints the
    # models + migration list and only does real work when something changed, so
    # new tables/columns self-apply on the first cold start after a deploy — no
    # INIT_DB dance. INIT_DB=true still forces a full apply + reseed if ever needed.
    force_init = os.getenv("INIT_DB", "").lower() in ("1", "true")
    schema_changed = False
    try:
        schema_changed = ensure_schema(force=force_init)
    except Exception as e:
        print(f"[startup] ensure_schema failed: {e}")

    # Seeds are heavier (data loads) and self-guarded; run them when the schema
    # changed, when forced, or in local dev.
    if schema_changed or force_init or not IS_VERCEL:
        try:
            from .spare_parts_seed import seed_spare_parts
            seeded = seed_spare_parts()
            if seeded:
                print(f"[startup] Spare parts seeded: {seeded} rows")
        except Exception as e:
            print(f"[startup] Spare parts seed skipped: {e}")
        try:
            from .maint_register_seed import seed_maint_register
            n = seed_maint_register()
            if n:
                print(f"[startup] Maintenance register imported: {n} events")
        except Exception as e:
            print(f"[startup] Maintenance register seed skipped: {e}")
        try:
            from .maint_types_seed import seed_reading_types
            n = seed_reading_types()
            if n:
                print(f"[startup] Reading machine-types configured: {n} changes")
        except Exception as e:
            print(f"[startup] Reading machine-types seed skipped: {e}")
        try:
            from .maint_pm_checklist_seed import seed_pm_checklists
            n = seed_pm_checklists()
            if n:
                print(f"[startup] PM checklist items seeded: {n}")
        except Exception as e:
            print(f"[startup] PM checklist seed skipped: {e}")
        try:
            from .sales_training_seed import seed_sales_training
            n = seed_sales_training()
            if n:
                print(f"[startup] Sales training content seeded: {n}")
        except Exception as e:
            print(f"[startup] Sales training seed skipped: {e}")
        try:
            from .design_training_seed import seed_design_training
            n = seed_design_training()
            if n:
                print(f"[startup] Design training content seeded: {n}")
        except Exception as e:
            print(f"[startup] Design training seed skipped: {e}")

    sched = None
    if IS_VERCEL:
        print("[startup] Vercel detected — APScheduler off, using /cron endpoints")
    elif os.getenv("DISABLE_SCHEDULER", "").lower() in ("1", "true", "yes"):
        print("[startup] Scheduler disabled via DISABLE_SCHEDULER env var")
    else:
        try:
            sched = start_scheduler()
        except Exception as e:
            print(f"[startup] Scheduler not started: {e}")

    yield

    if sched:
        sched.shutdown(wait=False)


app = FastAPI(
    title="Metfraa Portal",
    description="KPIs, Expenses & EHS for Metfraa Steel Buildings — one login, one home.",
    version="3.1.0",
    lifespan=lifespan,
)



@app.middleware("http")
async def _hub_frame(request: Request, call_next):
    # The group hub (app.thebharatsteelgroup.com) may show the portal in its own tabs; no other site may frame it.
    resp = await call_next(request)
    resp.headers["Content-Security-Policy"] = ("frame-ancestors 'self' https://app.thebharatsteelgroup.com "
                                               "https://bsg-hub-one.vercel.app")
    return resp


_STATIC = pathlib.Path(__file__).resolve().parent / "static"
app.mount("/static", StaticFiles(directory=str(_STATIC)), name="static")
# EHS parity assets — reference served these at /css /js /img; prefixed with /ehs.
# Guarded: StaticFiles raises at import if a directory is absent, which would
# crash every route in the portal, not just EHS.
_EHS_STATIC = _STATIC / "ehs"
for _sub in ("css", "js", "img"):
    _dir = _EHS_STATIC / _sub
    if _dir.is_dir():
        app.mount(f"/ehs/{_sub}", StaticFiles(directory=str(_dir)), name=f"ehs-{_sub}")
    else:
        logging.getLogger(__name__).error(
            "EHS static dir missing, /ehs/%s will 404: %s", _sub, _dir)

# Expense parity assets — reference served these at /css /js /assets.
_EXP_STATIC = _STATIC / "expense"
for _sub in ("css", "js", "assets"):
    _dir = _EXP_STATIC / _sub
    if _dir.is_dir():
        app.mount(f"/expense/{_sub}", StaticFiles(directory=str(_dir)), name=f"expense-{_sub}")
    else:
        logging.getLogger(__name__).error(
            "Expense static dir missing, /expense/%s will 404: %s", _sub, _dir)
templates = Jinja2Templates(directory=str(pathlib.Path(__file__).resolve().parent / "templates"))

# Routers
app.include_router(auth_routes.router)
app.include_router(dashboard_routes.router)
app.include_router(admin_routes.router)
app.include_router(reports_routes.router)
app.include_router(task_reports_routes.router)
app.include_router(monthly_kpi_routes.router)
app.include_router(site_visits_routes.router)
app.include_router(cron_routes.router)
app.include_router(gatepass_routes.router)
app.include_router(plant_routes.router)
app.include_router(project_ops_routes.router)
app.include_router(site_works_routes.router)
app.include_router(maint_routes.router)
app.include_router(spares_routes.router)
app.include_router(indent_routes.router)
app.include_router(sales_training_routes.router)
app.include_router(design_training_routes.router)
app.include_router(crm_routes.router)
app.include_router(ledger_routes.router)
app.include_router(code_books_routes.router)
app.include_router(party_routes.router)
app.include_router(party_routes.public_router)
# Root-mounted: WhatsApp button URLs may only vary in the last path segment.
app.include_router(gatepass_public_routes.router)
app.include_router(tgt26_routes.router)   # Team Get Together 2026 passes (same rationale)
app.include_router(ehs_ui_routes.router)   # parity pages + contract (must precede ehs_routes)
app.include_router(ehs_routes.router)
app.include_router(expense_ui_routes.router)   # parity SPA + bootstrap (precedes expense_routes)
app.include_router(expense_routes.router)
app.include_router(people_routes.router)


@app.api_route("/", methods=["GET", "HEAD"], response_class=HTMLResponse)
def root(
    request: Request,
    user: Employee | None = Depends(get_optional_user),
    db: Session = Depends(get_db),
):
    """Portal home — 3 module tiles. Admins additionally see live task counts."""
    if not user:
        return RedirectResponse("/auth/login", status_code=303)
    if user.must_reset_password:
        return RedirectResponse("/auth/change-password", status_code=303)

    from .access import get_access

    access = get_access(db, user)
    admin_stats = None
    if access.any_admin:
        from datetime import date

        from .models import (
            MonthlyKPIActual,
            PasswordResetRequest,
            SiteVisit,
            UnlockRequest,
        )

        today = date.today()
        try:
            pending_unlocks = (
                db.query(UnlockRequest)
                .filter(UnlockRequest.status == "pending")
                .count()
            )
            pending_resets = (
                db.query(PasswordResetRequest)
                .filter(PasswordResetRequest.status == "pending")
                .count()
            )
            kpi_submitted = (
                db.query(MonthlyKPIActual.employee_id)
                .filter(
                    MonthlyKPIActual.year == today.year,
                    MonthlyKPIActual.month == today.month,
                )
                .distinct()
                .count()
            )
            kpi_total = (
                db.query(Employee)
                .filter(Employee.is_active == True, Employee.is_admin == False)  # noqa: E712
                .count()
            )
            draft_visits = (
                db.query(SiteVisit).filter(SiteVisit.status == "draft").count()
            )
        except Exception:
            pending_unlocks = pending_resets = kpi_submitted = kpi_total = draft_visits = 0

        try:
            from .models import ExpenseSubmission

            exp_pending = (
                db.query(ExpenseSubmission)
                .filter(ExpenseSubmission.status == "pending")
                .count()
            )
        except Exception:
            exp_pending = 0

        try:
            from .models import EHSSubmission

            ehs_pending = (
                db.query(EHSSubmission)
                .filter(EHSSubmission.status == "pending")
                .count()
            )
        except Exception:
            ehs_pending = 0

        # Guarded like the others: a module whose tables aren't migrated yet
        # must not take down the whole home page.
        try:
            from .models import OutpassRequest
            gatepass_open = (
                db.query(OutpassRequest)
                .filter(OutpassRequest.type == "gatepass",
                        OutpassRequest.status == "approved",
                        OutpassRequest.returned_at.is_(None))
                .count()
            )
            gatepass_pending = (
                db.query(OutpassRequest)
                .filter(OutpassRequest.status == "pending")
                .count()
            )
        except Exception:
            db.rollback()
            gatepass_open = gatepass_pending = 0

        admin_stats = {
            "gatepass_open": gatepass_open,
            "gatepass_pending": gatepass_pending,
            "exp_pending": exp_pending,
            "ehs_pending": ehs_pending,
            "pending_unlocks": pending_unlocks,
            "pending_resets": pending_resets,
            "kpi_submitted": kpi_submitted,
            "kpi_total": kpi_total,
            "draft_visits": draft_visits,
        }

    return templates.TemplateResponse(
        request,
        "home.html",
        {"user": user, "admin_stats": admin_stats, "access": access},
    )




@app.get("/sw.js", include_in_schema=False)
def service_worker():
    from fastapi.responses import FileResponse

    return FileResponse(str(_STATIC / "sw.js"), media_type="application/javascript",
                        headers={"Service-Worker-Allowed": "/", "Cache-Control": "no-cache"})


@app.get("/manifest.json", include_in_schema=False)
def manifest():
    from fastapi.responses import FileResponse

    return FileResponse(str(_STATIC / "manifest.json"), media_type="application/manifest+json")


@app.get("/downloads", response_class=HTMLResponse)
def downloads(request: Request, user: Employee | None = Depends(get_optional_user)):
    """Download Center — company profiles + code books, for logged-in staff."""
    if not user:
        return RedirectResponse("/auth/login", status_code=303)
    return templates.TemplateResponse(request, "downloads.html", {"user": user})


@app.get("/health")
def health():
    return {"status": "ok"}


# ---- TEMPORARY: logs DATABASE_URL to Vercel's private logs only. REMOVE after use. ----
@app.get("/__tmp-dburl", include_in_schema=False)
def __tmp_dburl():
    import os

    print("TMP_DBURL_START>>>", os.environ.get("DATABASE_URL"), "<<<TMP_DBURL_END")
    return {"ok": True}
