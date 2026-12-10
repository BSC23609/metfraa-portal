"""Plant Operations — labour & contractor daily attendance.

First feature of the Plant Operations module in the Metfraa portal. Records:
  * own labour — named present/absent/half per day (P / A / H)
  * contractor teams — a split skilled+helper headcount per day (no names)

Admin masters manage the labour roster (name, designation, per-day salary) and
the contractor list (name, per-day rate). Salary/rate are stored now so the
payable report the user will build later needs no schema change.
"""
import logging
from datetime import date, datetime

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, Response
from fastapi.templating import Jinja2Templates
from sqlalchemy import or_
from sqlalchemy.orm import Session

from ..access import get_access
from ..database import get_db
from ..deps import get_current_user
from ..models import (Employee, PlantContractor, PlantContractorAttendance, PlantDay,
                      PlantContractorWorkLog, PlantJob, PlantLabour, PlantLabourAttendance,
                      PlantLabourWorkLog)
from ..services import onedrive as _od

PLANT_ROOT = "Plant Operation/Attendance and Work Log"
DAILY_DIR = PLANT_ROOT + "/DAILY REPORT"
MONTHLY_DIR = PLANT_ROOT + "/MONTHLY REPORT"

router = APIRouter(prefix="/plant", tags=["plant"])
log = logging.getLogger("plant")
templates = Jinja2Templates(directory="app/templates")

VALID = {"P", "A", "H", "O"}   # O = off-day OT (weekoff/holiday)


def _ot_hours(v):
    """Snap OT hours to the nearest 0.5, non-negative."""
    try:
        h = float(v or 0)
    except (TypeError, ValueError):
        return 0.0
    return round(h * 2) / 2 if h > 0 else 0.0


def _clock_minutes(start, end):
    """Minutes between two HH:MM clock strings; crosses midnight if end < start."""
    def _m(t):
        try:
            h, mi = str(t).split(":")[:2]
            return int(h) * 60 + int(mi)
        except Exception:
            return None
    a, b = _m(start), _m(end)
    if a is None or b is None:
        return None
    diff = b - a
    return diff + 1440 if diff < 0 else diff


def _compute_sessions(raw_sessions, rate_per_hour):
    """Normalise a list of OT sessions (clock-time based) into
    [{persons, from, to, hours, amount}] plus the cache sums.
    Each session's hours = (to - from) in hours; amount = persons * rate * hours.
    A session with no from/to but an explicit 'hours' keeps that (legacy/manual)."""
    out, t_persons, t_hours, t_amount = [], 0, 0.0, 0.0
    for r in (raw_sessions or []):
        try:
            persons = max(0, int(r.get("persons") or 0))
        except (TypeError, ValueError):
            persons = 0
        frm = (r.get("from") or r.get("from_time") or "").strip() or None
        to = (r.get("to") or r.get("to_time") or "").strip() or None
        mins = _clock_minutes(frm, to)
        if mins is not None:
            hours = round(mins / 60.0, 2)
        else:
            try:
                hours = max(0.0, float(r.get("hours") or 0))
            except (TypeError, ValueError):
                hours = 0.0
        if not (persons or hours or frm or to):
            continue
        amount = round(persons * (rate_per_hour or 0) * hours, 2)
        out.append({"persons": persons, "from": frm, "to": to,
                    "hours": hours, "amount": amount})
        t_persons += persons
        t_hours += hours
        t_amount += amount
    return out, t_persons, round(t_hours, 2), round(t_amount, 2)


def _sessions_for(a):
    """Read stored OT sessions for an attendance row; if none but a legacy OT
    cache exists, synthesise a single session so old data still shows/totals."""
    ss = a.ot_sessions if isinstance(a.ot_sessions, list) else None
    if ss:
        return ss
    if a.ot and (a.ot_persons or a.ot_amount or a.ot_hours):
        return [{"persons": a.ot_persons or 0, "from": None, "to": None,
                 "hours": a.ot_hours or 0, "amount": a.ot_amount or 0}]
    return []


def _month_window(year: int, month: int):
    """Calendar month window: 1st to last day of (year, month)."""
    from datetime import date as _d, timedelta as _td
    start = _d(year, month, 1)
    ny, nm = (year + 1, 1) if month == 12 else (year, month + 1)
    end = _d(ny, nm, 1) - _td(days=1)
    return start, end


def _month_label(year: int, month: int) -> str:
    start, end = _month_window(year, month)
    return f"{start.strftime('%d %b')} – {end.strftime('%d %b %Y')}"


def _month_filename(year: int, month: int) -> str:
    start, end = _month_window(year, month)
    return f"{start.strftime('%d %b')}-{end.strftime('%d %b %Y')} Contractors.pdf"


def _guard(db: Session, user: Employee):
    if not get_access(db, user).can_admin_plant:
        raise HTTPException(status_code=403, detail="Plant Operations access only")


def _parse_date(s: str | None) -> date:
    if not s:
        return datetime.utcnow().date()
    try:
        return datetime.strptime(s[:10], "%Y-%m-%d").date()
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid date (YYYY-MM-DD)")


# ------------------------------------------------------------------ page

@router.get("/", response_class=HTMLResponse)
def page(request: Request, user: Employee = Depends(get_current_user),
         db: Session = Depends(get_db)):
    _guard(db, user)
    return templates.TemplateResponse(request, "plant.html", {"user": user})


# ---------------------------------------------------------- daily attendance

@router.get("/api/day")
def api_day(date: str | None = None, user: Employee = Depends(get_current_user),
            db: Session = Depends(get_db)):
    """The roster + contractor list for one day, pre-filled with any saved marks.
    Absent labour defaults to P (present) in the UI; unsaved contractors to 0."""
    _guard(db, user)
    d = _parse_date(date)

    # Only labourers who had joined by this date appear — a new joiner must not
    # show up (and default to present) on days before their start date.
    labour = (db.query(PlantLabour)
              .filter(PlantLabour.active == True,  # noqa: E712
                      or_(PlantLabour.start_date == None,  # noqa: E711
                          PlantLabour.start_date <= d))
              .order_by(PlantLabour.id).all())
    lmarks = {a.labour_id: a.status for a in
              db.query(PlantLabourAttendance)
              .filter(PlantLabourAttendance.att_date == d).all()}
    contractors = (db.query(PlantContractor).filter(PlantContractor.active == True)  # noqa: E712
                   .order_by(PlantContractor.id).all())
    cmarks = {a.contractor_id: a for a in
              db.query(PlantContractorAttendance)
              .filter(PlantContractorAttendance.att_date == d).all()}

    lrec = {a.labour_id: a for a in
            db.query(PlantLabourAttendance)
            .filter(PlantLabourAttendance.att_date == d).all()}
    lwh = {l.id: l.working_hours for l in labour}
    return {
        "date": d.isoformat(),
        "day_type": _day_type(db, d),
        "labour": [{"id": l.id, "name": l.name, "designation": l.designation or "",
                    "status": lmarks.get(l.id, "P"),
                    "half_part": (lrec[l.id].half_part if l.id in lrec else None),
                    "per_day_salary": l.per_day_salary, "working_hours": l.working_hours,
                    "ot_category": l.ot_category, "ot_flat_rate": l.ot_flat_rate,
                    "ot": bool(lrec[l.id].ot) if l.id in lrec else False,
                    "ot_hours": (lrec[l.id].ot_hours if l.id in lrec else 0)}
                   for l in labour],
        "contractors": [{"id": c.id, "name": c.name,
                         "per_day_rate": c.per_day_rate, "working_hours": c.working_hours,
                         "skilled": cmarks[c.id].skilled if c.id in cmarks else 0,
                         "helper": cmarks[c.id].helper if c.id in cmarks else 0,
                         "absent_skilled": cmarks[c.id].absent_skilled if c.id in cmarks else 0,
                         "absent_helper": cmarks[c.id].absent_helper if c.id in cmarks else 0,
                         "half1_skilled": cmarks[c.id].half1_skilled if c.id in cmarks else 0,
                         "half1_helper": cmarks[c.id].half1_helper if c.id in cmarks else 0,
                         "half2_skilled": cmarks[c.id].half2_skilled if c.id in cmarks else 0,
                         "half2_helper": cmarks[c.id].half2_helper if c.id in cmarks else 0,
                         "absent_remarks": (cmarks[c.id].absent_remarks if c.id in cmarks else "") or "",
                         "half1_remarks": (cmarks[c.id].half1_remarks if c.id in cmarks else "") or "",
                         "half2_remarks": (cmarks[c.id].half2_remarks if c.id in cmarks else "") or "",
                         "ot": bool(cmarks[c.id].ot) if c.id in cmarks else False,
                         "ot_persons": cmarks[c.id].ot_persons if c.id in cmarks else 0,
                         "ot_hours": (cmarks[c.id].ot_hours if c.id in cmarks else 0),
                         "ot_sessions": (_sessions_for(cmarks[c.id]) if c.id in cmarks else [])}
                        for c in contractors],
        "jobs": [{"id": j.id, "code": j.job_code or "", "name": j.name}
                 for j in db.query(PlantJob).filter(PlantJob.active == True)  # noqa: E712
                 .order_by(PlantJob.id).all()],
        "labour_worklog": [{"job_id": w.job_id, "nature_of_work": w.nature_of_work or "",
                            "stage": w.stage or "",
                            "skilled": w.skilled, "helper": w.helper,
                            "qty_nos": w.qty_nos, "weight_kg": w.weight_kg,
                            "remarks": w.remarks or ""}
                           for w in db.query(PlantLabourWorkLog)
                           .filter(PlantLabourWorkLog.log_date == d)
                           .order_by(PlantLabourWorkLog.seq, PlantLabourWorkLog.id).all()],
        "contractor_worklog": [{"contractor_id": w.contractor_id, "job_id": w.job_id,
                                "nature_of_work": w.nature_of_work or "",
                                "stage": w.stage or "",
                                "workers": w.workers,
                                "qty_nos": w.qty_nos, "weight_kg": w.weight_kg,
                                "remarks": w.remarks or ""}
                               for w in db.query(PlantContractorWorkLog)
                               .filter(PlantContractorWorkLog.log_date == d)
                               .order_by(PlantContractorWorkLog.seq, PlantContractorWorkLog.id).all()],
        "saved": bool(lmarks or cmarks),
    }


@router.post("/api/day")
async def api_save_day(request: Request, user: Employee = Depends(get_current_user),
                       db: Session = Depends(get_db)):
    """Upsert a whole day's marks. Body:
       { date, labour: [{id, status}], contractors: [{id, skilled, helper}] }"""
    _guard(db, user)
    b = await request.json()
    return _save_day(db, b, user)


def _day_type(db: Session, d) -> str:
    pd = db.query(PlantDay).filter(PlantDay.att_date == d).first()
    return pd.day_type if pd else "work"


def _save_day(db: Session, b: dict, user: Employee) -> dict:
    d = _parse_date(b.get("date"))
    now = datetime.utcnow()

    day_type = (b.get("day_type") or "work").lower()
    if day_type not in ("work", "weekoff", "holiday"):
        day_type = "work"
    ot_only = day_type in ("weekoff", "holiday")   # only OT paid, no regular
    _pd = db.query(PlantDay).filter(PlantDay.att_date == d).first()
    if _pd:
        _pd.day_type = day_type
    else:
        db.add(PlantDay(att_date=d, day_type=day_type))

    valid_labour = {row[0] for row in db.query(PlantLabour.id).all()}
    valid_contr = {row[0] for row in db.query(PlantContractor.id).all()}
    valid_jobs = {row[0] for row in db.query(PlantJob.id).all()}

    lmap = {l.id: l for l in db.query(PlantLabour).all()}
    for row in (b.get("labour") or []):
        lid = row.get("id")
        st = "O" if ot_only else (row.get("status") or "P").upper()
        if lid not in valid_labour:
            continue
        if st not in VALID:
            raise HTTPException(status_code=400, detail=f"Bad status {st!r}")
        half_part = row.get("half_part") if st == "H" else None
        if half_part not in (1, 2, None):
            half_part = None
        ot = bool(row.get("ot"))
        oth = _ot_hours(row.get("ot_hours")) if ot else 0.0
        lab = lmap.get(lid)
        if lab and lab.ot_category == "flat":
            rate = lab.ot_flat_rate or 100          # ₹/hour, flat
        else:
            wh = (lab.working_hours or 8) if lab else 8
            rate = (lab.per_day_salary or 0) / wh if (lab and wh) else 0
        amt = round(rate * oth, 2)
        rec = (db.query(PlantLabourAttendance)
               .filter(PlantLabourAttendance.labour_id == lid,
                       PlantLabourAttendance.att_date == d).first())
        if rec:
            rec.status = st
            rec.half_part = half_part
            rec.ot, rec.ot_hours, rec.ot_amount = ot, oth, amt
            rec.marked_by = user.employee_code
            rec.updated_at = now
        else:
            db.add(PlantLabourAttendance(labour_id=lid, att_date=d, status=st,
                                         half_part=half_part, ot=ot, ot_hours=oth,
                                         ot_amount=amt, marked_by=user.employee_code))

    def _int(v):
        try:
            return max(0, int(v))
        except (TypeError, ValueError):
            return 0

    cmap = {c.id: c for c in db.query(PlantContractor).all()}
    for row in (b.get("contractors") or []):
        cid = row.get("id")
        if cid not in valid_contr:
            continue
        sk, hp = _int(row.get("skilled")), _int(row.get("helper"))
        ab_sk, ab_hp = _int(row.get("absent_skilled")), _int(row.get("absent_helper"))
        h1_sk, h1_hp = _int(row.get("half1_skilled")), _int(row.get("half1_helper"))
        h2_sk, h2_hp = _int(row.get("half2_skilled")), _int(row.get("half2_helper"))
        ab_rem = (row.get("absent_remarks") or "").strip() or None
        h1_rem = (row.get("half1_remarks") or "").strip() or None
        h2_rem = (row.get("half2_remarks") or "").strip() or None
        c_ = cmap.get(cid)
        wh = (c_.working_hours or 8) if c_ else 8
        rate = (c_.per_day_rate or 0) / wh if (c_ and wh) else 0
        if "ot_sessions" in row:
            sessions_json, ot_persons, oth, camt = _compute_sessions(row.get("ot_sessions"), rate)
            ot = bool(sessions_json)
        else:   # legacy single-block payload
            ot = bool(row.get("ot"))
            ot_persons = _int(row.get("ot_persons")) if ot else 0
            oth = _ot_hours(row.get("ot_hours")) if ot else 0.0
            camt = round(ot_persons * rate * oth, 2)
            sessions_json = ([{"persons": ot_persons, "from": None, "to": None,
                               "hours": oth, "amount": camt}] if ot else [])
        any_count = (sk or hp or ab_sk or ab_hp or h1_sk or h1_hp or h2_sk or h2_hp or ot or ab_rem or h1_rem or h2_rem)
        rec = (db.query(PlantContractorAttendance)
               .filter(PlantContractorAttendance.contractor_id == cid,
                       PlantContractorAttendance.att_date == d).first())
        if rec:
            rec.skilled, rec.helper = sk, hp
            rec.absent_skilled, rec.absent_helper, rec.absent_remarks = ab_sk, ab_hp, ab_rem
            rec.half1_skilled, rec.half1_helper, rec.half1_remarks = h1_sk, h1_hp, h1_rem
            rec.half2_skilled, rec.half2_helper, rec.half2_remarks = h2_sk, h2_hp, h2_rem
            rec.ot, rec.ot_persons, rec.ot_hours, rec.ot_amount = ot, ot_persons, oth, camt
            rec.ot_sessions = sessions_json
            rec.marked_by = user.employee_code
            rec.updated_at = now
        elif any_count:
            db.add(PlantContractorAttendance(contractor_id=cid, att_date=d,
                                             skilled=sk, helper=hp,
                                             absent_skilled=ab_sk, absent_helper=ab_hp,
                                             absent_remarks=ab_rem,
                                             half1_skilled=h1_sk, half1_helper=h1_hp,
                                             half1_remarks=h1_rem,
                                             half2_skilled=h2_sk, half2_helper=h2_hp,
                                             half2_remarks=h2_rem,
                                             ot=ot, ot_persons=ot_persons, ot_hours=oth,
                                             ot_amount=camt, ot_sessions=sessions_json,
                                             marked_by=user.employee_code))

    # Work logs: full-replace for the day (the screen edits the whole day).
    def _fnum(v):
        if v in (None, ""):
            return None
        try:
            return float(v)
        except (TypeError, ValueError):
            return None

    if "labour_worklog" in b:
        db.query(PlantLabourWorkLog).filter(PlantLabourWorkLog.log_date == d).delete()
        for i, w in enumerate(b.get("labour_worklog") or []):
            now_row = PlantLabourWorkLog(
                log_date=d, job_id=(w.get("job_id") if w.get("job_id") in valid_jobs else None),
                nature_of_work=(w.get("nature_of_work") or "").strip() or None,
                stage=(w.get("stage") or "").strip() or None,
                skilled=_int(w.get("skilled")), helper=_int(w.get("helper")),
                qty_nos=_fnum(w.get("qty_nos")), weight_kg=_fnum(w.get("weight_kg")),
                remarks=(w.get("remarks") or "").strip() or None, seq=i,
                marked_by=user.employee_code)
            # skip wholly-empty rows
            if (now_row.job_id or now_row.nature_of_work or now_row.stage or now_row.skilled or now_row.helper
                    or now_row.qty_nos or now_row.weight_kg or now_row.remarks):
                db.add(now_row)

    if "contractor_worklog" in b:
        db.query(PlantContractorWorkLog).filter(PlantContractorWorkLog.log_date == d).delete()
        for i, w in enumerate(b.get("contractor_worklog") or []):
            cid = w.get("contractor_id")
            cid = cid if cid in valid_contr else None
            row = PlantContractorWorkLog(
                log_date=d, contractor_id=cid, job_id=(w.get("job_id") if w.get("job_id") in valid_jobs else None),
                nature_of_work=(w.get("nature_of_work") or "").strip() or None,
                stage=(w.get("stage") or "").strip() or None,
                workers=_int(w.get("workers")),
                qty_nos=_fnum(w.get("qty_nos")), weight_kg=_fnum(w.get("weight_kg")),
                remarks=(w.get("remarks") or "").strip() or None, seq=i,
                marked_by=user.employee_code)
            if (row.contractor_id or row.job_id or row.nature_of_work or row.stage or row.workers
                    or row.qty_nos or row.weight_kg or row.remarks):
                db.add(row)

    db.commit()
    return {"ok": True, "date": d.isoformat()}


def _gather_day(db: Session, d):
    """Assemble the daily report data (resolved names, computed summary)."""
    lmap = {l.id: l for l in db.query(PlantLabour).all()}
    la = (db.query(PlantLabourAttendance)
          .filter(PlantLabourAttendance.att_date == d)
          .order_by(PlantLabourAttendance.labour_id).all())
    def _lreg(a):
        sal = (lmap[a.labour_id].per_day_salary or 0) if a.labour_id in lmap else 0
        return sal if a.status == "P" else (round(sal * 0.5, 2) if a.status == "H" else 0.0)
    labour = [{"name": lmap[a.labour_id].name if a.labour_id in lmap else "—",
               "designation": (lmap[a.labour_id].designation or "") if a.labour_id in lmap else "",
               "status": a.status, "half_part": a.half_part, "ot": bool(a.ot),
               "ot_hours": a.ot_hours, "ot_amount": a.ot_amount,
               "regular": _lreg(a), "total": round(_lreg(a) + a.ot_amount, 2)} for a in la]
    cmap = {c.id: c for c in db.query(PlantContractor).all()}
    ca = (db.query(PlantContractorAttendance)
          .filter(PlantContractorAttendance.att_date == d)
          .order_by(PlantContractorAttendance.contractor_id).all())
    def _creg(a):
        rate = (cmap[a.contractor_id].per_day_rate or 0) if a.contractor_id in cmap else 0
        present = a.skilled + a.helper
        half = a.half1_skilled + a.half1_helper + a.half2_skilled + a.half2_helper
        return round((present + 0.5 * half) * rate, 2)
    contractors = [{"name": cmap[a.contractor_id].name if a.contractor_id in cmap else "—",
                    "skilled": a.skilled, "helper": a.helper,
                    "absent": a.absent_skilled + a.absent_helper,
                    "half": a.half1_skilled + a.half1_helper + a.half2_skilled + a.half2_helper,
                    "absent_remarks": " · ".join(x for x in [a.absent_remarks, a.half1_remarks, a.half2_remarks] if x),
                    "ot": bool(a.ot), "ot_persons": a.ot_persons, "ot_hours": a.ot_hours,
                    "ot_amount": a.ot_amount,
                    "regular": _creg(a), "total": round(_creg(a) + a.ot_amount, 2)} for a in ca]
    jmap = {j.id: (f"{j.job_code} · {j.name}" if j.job_code else j.name)
            for j in db.query(PlantJob).all()}
    lwl = [{"job": jmap.get(w.job_id, ""), "nature_of_work": w.nature_of_work or "",
            "stage": w.stage or "",
            "skilled": w.skilled, "helper": w.helper, "qty_nos": w.qty_nos,
            "weight_kg": w.weight_kg, "remarks": w.remarks or ""}
           for w in db.query(PlantLabourWorkLog)
           .filter(PlantLabourWorkLog.log_date == d)
           .order_by(PlantLabourWorkLog.seq, PlantLabourWorkLog.id).all()]
    cwl = [{"contractor": cmap[w.contractor_id].name if w.contractor_id in cmap else "—",
            "job": jmap.get(w.job_id, ""),
            "nature_of_work": w.nature_of_work or "", "stage": w.stage or "", "workers": w.workers,
            "qty_nos": w.qty_nos, "weight_kg": w.weight_kg, "remarks": w.remarks or ""}
           for w in db.query(PlantContractorWorkLog)
           .filter(PlantContractorWorkLog.log_date == d)
           .order_by(PlantContractorWorkLog.seq, PlantContractorWorkLog.id).all()]
    summary = {"present": sum(1 for a in la if a.status == "P"),
               "half": sum(1 for a in la if a.status == "H"),
               "absent": sum(1 for a in la if a.status == "A"),
               "ot_amount": sum(a.ot_amount for a in la) + sum(a.ot_amount for a in ca)}
    return labour, contractors, lwl, cwl, summary, bool(la or ca or lwl or cwl)


@router.post("/api/day/submit")
async def api_submit_day(request: Request, user: Employee = Depends(get_current_user),
                         db: Session = Depends(get_db)):
    """Save the day then render its PDF and upload to OneDrive under
    DAILY REPORT/YYYY-MM/YYYY-MM-DD.pdf."""
    _guard(db, user)
    b = await request.json()
    save_res = _save_day(db, b, user)   # commits the day
    d = _parse_date(save_res["date"])

    labour, contractors, lwl, cwl, summary, has_data = _gather_day(db, d)
    if not has_data:
        return {"ok": True, "date": d.isoformat(), "uploaded": False,
                "message": "Saved. Nothing to submit — the day is empty."}
    try:
        from ..services.plant_pdf import build_daily_pdf
        pdf = build_daily_pdf(d, labour, contractors, lwl, cwl, summary)
        path = f"{DAILY_DIR}/{d.strftime('%Y-%m')}/{d.isoformat()}.pdf"
        info = _od.upload_to_path(pdf, path, "application/pdf")
        url = (info or {}).get("webUrl")
        return {"ok": True, "date": d.isoformat(), "uploaded": True,
                "url": url, "message": "Saved and submitted to OneDrive."}
    except Exception as e:
        log.error("[plant] daily submit failed for %s: %s", d, e, exc_info=True)
        return {"ok": True, "date": d.isoformat(), "uploaded": False,
                "message": f"Saved, but the OneDrive upload failed: {e}"}


@router.get("/api/day/pdf")
def api_day_pdf(date: str | None = None,
                user: Employee = Depends(get_current_user),
                db: Session = Depends(get_db)):
    """Render a day's report fresh and return it inline (for in-app viewing)."""
    _guard(db, user)
    d = _parse_date(date)
    labour, contractors, lwl, cwl, summary, has_data = _gather_day(db, d)
    if not has_data:
        raise HTTPException(status_code=404, detail="Nothing recorded on this day.")
    from ..services.plant_pdf import build_daily_pdf
    pdf = build_daily_pdf(d, labour, contractors, lwl, cwl, summary)
    return Response(content=pdf, media_type="application/pdf",
                    headers={"Content-Disposition":
                             f'inline; filename="plant-daily-{d.isoformat()}.pdf"'})


# --------------------------------------------------------------- masters

@router.get("/api/labour")
def api_labour_list(include_inactive: str | None = None,
                    user: Employee = Depends(get_current_user),
                    db: Session = Depends(get_db)):
    _guard(db, user)
    q = db.query(PlantLabour)
    if str(include_inactive or "").lower() not in ("1", "true", "yes"):
        q = q.filter(PlantLabour.active == True)  # noqa: E712
    rows = q.order_by(PlantLabour.active.desc(), PlantLabour.id).all()
    return {"labour": [{"id": l.id, "name": l.name, "designation": l.designation or "",
                        "per_day_salary": l.per_day_salary,
                        "working_hours": l.working_hours,
                        "ot_category": l.ot_category, "ot_flat_rate": l.ot_flat_rate,
                        "start_date": l.start_date.isoformat() if l.start_date else None,
                        "active": l.active}
                       for l in rows]}


@router.get("/api/labour/prejoin-audit")
def api_labour_prejoin_audit(user: Employee = Depends(get_current_user),
                             db: Session = Depends(get_db)):
    """Report attendance rows dated before each labourer's join date — the
    phantom 'present on earlier days' rows the old behaviour created. Read-only;
    answers 'has this happened for other entries too?'."""
    _guard(db, user)
    rows = (db.query(PlantLabourAttendance, PlantLabour)
            .join(PlantLabour, PlantLabourAttendance.labour_id == PlantLabour.id)
            .filter(PlantLabour.start_date != None,  # noqa: E711
                    PlantLabourAttendance.att_date < PlantLabour.start_date).all())
    by = {}
    for a, l in rows:
        e = by.setdefault(l.id, {"labour_id": l.id, "name": l.name,
                                 "start_date": l.start_date.isoformat() if l.start_date else None,
                                 "rows": 0, "present": 0,
                                 "earliest": None, "latest": None})
        e["rows"] += 1
        if a.status == "P":
            e["present"] += 1
        iso = a.att_date.isoformat()
        if e["earliest"] is None or iso < e["earliest"]:
            e["earliest"] = iso
        if e["latest"] is None or iso > e["latest"]:
            e["latest"] = iso
    items = sorted(by.values(), key=lambda x: -x["rows"])
    return {"total_rows": sum(x["rows"] for x in items),
            "affected_labour": len(items), "items": items}


@router.post("/api/labour/prejoin-cleanup")
def api_labour_prejoin_cleanup(user: Employee = Depends(get_current_user),
                               db: Session = Depends(get_db)):
    """Admin-triggered one-time fix: remove attendance rows dated before a
    labourer's join date (they cannot have attended before joining)."""
    _guard(db, user)
    ids = [r[0] for r in
           db.query(PlantLabourAttendance.id)
           .join(PlantLabour, PlantLabourAttendance.labour_id == PlantLabour.id)
           .filter(PlantLabour.start_date != None,  # noqa: E711
                   PlantLabourAttendance.att_date < PlantLabour.start_date).all()]
    if ids:
        (db.query(PlantLabourAttendance)
         .filter(PlantLabourAttendance.id.in_(ids))
         .delete(synchronize_session=False))
        db.commit()
    return {"ok": True, "removed": len(ids)}


@router.post("/api/labour")
async def api_labour_save(request: Request, user: Employee = Depends(get_current_user),
                          db: Session = Depends(get_db)):
    _guard(db, user)
    b = await request.json()
    name = (b.get("name") or "").strip()
    if not name:
        raise HTTPException(status_code=400, detail="Name is required")

    def _sal(v):
        try:
            return max(0.0, float(v or 0))
        except (TypeError, ValueError):
            raise HTTPException(status_code=400, detail="Invalid salary")

    def _wh_l(v):
        try:
            h = float(v) if v not in (None, "") else 8.0
        except (TypeError, ValueError):
            raise HTTPException(status_code=400, detail="Invalid working hours")
        return h if h > 0 else 8.0

    def _flat_l(v):
        try:
            r = float(v) if v not in (None, "") else 100.0
        except (TypeError, ValueError):
            return 100.0
        return r if r > 0 else 100.0

    def _join(v, fallback):
        if v in (None, ""):
            return fallback
        try:
            return datetime.strptime(str(v)[:10], "%Y-%m-%d").date()
        except ValueError:
            raise HTTPException(status_code=400, detail="Invalid join date (YYYY-MM-DD)")

    lid = b.get("id")
    if lid:
        l = db.query(PlantLabour).filter(PlantLabour.id == lid).first()
        if not l:
            raise HTTPException(status_code=404, detail="Labour not found")
        l.name = name
        l.designation = (b.get("designation") or "").strip() or None
        l.per_day_salary = _sal(b.get("per_day_salary"))
        l.working_hours = _wh_l(b.get("working_hours"))
        l.ot_category = "flat" if (b.get("ot_category") == "flat") else "salary"
        l.ot_flat_rate = _flat_l(b.get("ot_flat_rate"))
        if "start_date" in b:
            l.start_date = _join(b.get("start_date"), l.start_date)
        if "active" in b:
            l.active = bool(b["active"])
    else:
        db.add(PlantLabour(name=name,
                           designation=(b.get("designation") or "").strip() or None,
                           per_day_salary=_sal(b.get("per_day_salary")),
                           working_hours=_wh_l(b.get("working_hours")),
                           ot_category=("flat" if b.get("ot_category") == "flat" else "salary"),
                           ot_flat_rate=_flat_l(b.get("ot_flat_rate")),
                           start_date=_join(b.get("start_date"), datetime.utcnow().date()),
                           active=bool(b.get("active", True))))
    db.commit()
    return {"ok": True}


@router.delete("/api/labour/{lid}")
def api_labour_delete(lid: int, user: Employee = Depends(get_current_user),
                      db: Session = Depends(get_db)):
    """Soft-delete: deactivate so historic attendance is preserved. A labourer
    with no attendance at all is removed outright."""
    _guard(db, user)
    l = db.query(PlantLabour).filter(PlantLabour.id == lid).first()
    if not l:
        raise HTTPException(status_code=404, detail="Not found")
    has_history = (db.query(PlantLabourAttendance)
                   .filter(PlantLabourAttendance.labour_id == lid).first() is not None)
    if has_history:
        l.active = False
        db.commit()
        return {"ok": True, "deactivated": True}
    db.delete(l)
    db.commit()
    return {"ok": True, "deleted": True}


@router.get("/api/contractors")
def api_contractor_list(include_inactive: str | None = None,
                        user: Employee = Depends(get_current_user),
                        db: Session = Depends(get_db)):
    _guard(db, user)
    q = db.query(PlantContractor)
    if str(include_inactive or "").lower() not in ("1", "true", "yes"):
        q = q.filter(PlantContractor.active == True)  # noqa: E712
    rows = q.order_by(PlantContractor.active.desc(), PlantContractor.id).all()
    return {"contractors": [{"id": c.id, "name": c.name,
                             "per_day_rate": c.per_day_rate,
                             "working_hours": c.working_hours,
                             "active": c.active}
                            for c in rows]}


@router.post("/api/contractors")
async def api_contractor_save(request: Request,
                              user: Employee = Depends(get_current_user),
                              db: Session = Depends(get_db)):
    _guard(db, user)
    b = await request.json()
    name = (b.get("name") or "").strip()
    if not name:
        raise HTTPException(status_code=400, detail="Name is required")

    def _rate(v):
        try:
            return max(0.0, float(v or 0))
        except (TypeError, ValueError):
            raise HTTPException(status_code=400, detail="Invalid rate")

    def _wh(v):
        try:
            h = float(v) if v not in (None, "") else 8.0
        except (TypeError, ValueError):
            raise HTTPException(status_code=400, detail="Invalid working hours")
        return h if h > 0 else 8.0
    wh = _wh(b.get("working_hours"))
    cid = b.get("id")
    if cid:
        c = db.query(PlantContractor).filter(PlantContractor.id == cid).first()
        if not c:
            raise HTTPException(status_code=404, detail="Contractor not found")
        c.name = name
        c.per_day_rate = _rate(b.get("per_day_rate"))
        c.working_hours = wh
        if "active" in b:
            c.active = bool(b["active"])
    else:
        db.add(PlantContractor(name=name, per_day_rate=_rate(b.get("per_day_rate")),
                               working_hours=wh,
                               active=bool(b.get("active", True))))
    db.commit()
    return {"ok": True}


@router.delete("/api/contractors/{cid}")
def api_contractor_delete(cid: int, user: Employee = Depends(get_current_user),
                          db: Session = Depends(get_db)):
    _guard(db, user)
    c = db.query(PlantContractor).filter(PlantContractor.id == cid).first()
    if not c:
        raise HTTPException(status_code=404, detail="Not found")
    has_history = (db.query(PlantContractorAttendance)
                   .filter(PlantContractorAttendance.contractor_id == cid)
                   .first() is not None)
    if has_history:
        c.active = False
        db.commit()
        return {"ok": True, "deactivated": True}
    db.delete(c)
    db.commit()
    return {"ok": True, "deleted": True}


# --------------------------------------------------------------- job master

@router.get("/api/jobs")
def api_jobs_list(include_inactive: str | None = None,
                  user: Employee = Depends(get_current_user),
                  db: Session = Depends(get_db)):
    _guard(db, user)
    q = db.query(PlantJob)
    if str(include_inactive or "").lower() not in ("1", "true", "yes"):
        q = q.filter(PlantJob.active == True)  # noqa: E712
    rows = q.order_by(PlantJob.active.desc(), PlantJob.id).all()
    return {"jobs": [{"id": j.id, "job_code": j.job_code or "", "name": j.name,
                      "active": j.active} for j in rows]}


@router.post("/api/jobs")
async def api_jobs_save(request: Request, user: Employee = Depends(get_current_user),
                        db: Session = Depends(get_db)):
    _guard(db, user)
    b = await request.json()
    name = (b.get("name") or "").strip()
    if not name:
        raise HTTPException(status_code=400, detail="Job name is required")
    code = (b.get("job_code") or "").strip() or None
    jid = b.get("id")
    if jid:
        j = db.query(PlantJob).filter(PlantJob.id == jid).first()
        if not j:
            raise HTTPException(status_code=404, detail="Job not found")
        j.name = name
        j.job_code = code
        if "active" in b:
            j.active = bool(b["active"])
    else:
        db.add(PlantJob(name=name, job_code=code, active=bool(b.get("active", True))))
    db.commit()
    return {"ok": True}


@router.delete("/api/jobs/{jid}")
def api_jobs_delete(jid: int, user: Employee = Depends(get_current_user),
                    db: Session = Depends(get_db)):
    """Soft-delete: a job used on any work-log line is deactivated (history
    preserved); an unused job is removed outright."""
    _guard(db, user)
    j = db.query(PlantJob).filter(PlantJob.id == jid).first()
    if not j:
        raise HTTPException(status_code=404, detail="Not found")
    used = (db.query(PlantLabourWorkLog).filter(PlantLabourWorkLog.job_id == jid).first()
            or db.query(PlantContractorWorkLog).filter(PlantContractorWorkLog.job_id == jid).first())
    if used:
        j.active = False
        db.commit()
        return {"ok": True, "deactivated": True}
    db.delete(j)
    db.commit()
    return {"ok": True, "deleted": True}


# --------------------------------------------------------------- browse

@router.get("/api/browse/day")
def api_browse_day(date: str | None = None,
                   user: Employee = Depends(get_current_user),
                   db: Session = Depends(get_db)):
    """Read-only view of one day: attendance (labour + contractors) and both
    work logs, with names resolved and OT/half shown."""
    _guard(db, user)
    d = _parse_date(date)

    lmap = {l.id: l for l in db.query(PlantLabour).all()}
    la = (db.query(PlantLabourAttendance)
          .filter(PlantLabourAttendance.att_date == d)
          .order_by(PlantLabourAttendance.labour_id).all())
    def _lab_regular(a):
        sal = (lmap[a.labour_id].per_day_salary or 0) if a.labour_id in lmap else 0
        if a.status == "P":
            return sal
        if a.status == "H":
            return round(sal * 0.5, 2)
        return 0.0
    labour = [{"name": lmap[a.labour_id].name if a.labour_id in lmap else "—",
               "designation": (lmap[a.labour_id].designation or "") if a.labour_id in lmap else "",
               "status": a.status, "half_part": a.half_part,
               "ot": bool(a.ot), "ot_hours": a.ot_hours, "ot_amount": a.ot_amount,
               "regular": _lab_regular(a), "total": round(_lab_regular(a) + a.ot_amount, 2)}
              for a in la]

    cmap = {c.id: c for c in db.query(PlantContractor).all()}
    ca = (db.query(PlantContractorAttendance)
          .filter(PlantContractorAttendance.att_date == d)
          .order_by(PlantContractorAttendance.contractor_id).all())
    def _con_regular(a):
        rate = (cmap[a.contractor_id].per_day_rate or 0) if a.contractor_id in cmap else 0
        present = a.skilled + a.helper
        half = a.half1_skilled + a.half1_helper + a.half2_skilled + a.half2_helper
        return round((present + 0.5 * half) * rate, 2)
    contractors = [{"name": cmap[a.contractor_id].name if a.contractor_id in cmap else "—",
                    "skilled": a.skilled, "helper": a.helper,
                    "absent": a.absent_skilled + a.absent_helper,
                    "half": a.half1_skilled + a.half1_helper + a.half2_skilled + a.half2_helper,
                    "absent_remarks": " · ".join(x for x in [a.absent_remarks, a.half1_remarks, a.half2_remarks] if x),
                    "ot": bool(a.ot), "ot_persons": a.ot_persons,
                    "ot_hours": a.ot_hours, "ot_amount": a.ot_amount,
                    "regular": _con_regular(a), "total": round(_con_regular(a) + a.ot_amount, 2)}
                   for a in ca]

    jmap = {j.id: (f"{j.job_code} · {j.name}" if j.job_code else j.name)
            for j in db.query(PlantJob).all()}
    lwl = [{"job": jmap.get(w.job_id, ""), "nature_of_work": w.nature_of_work or "",
            "stage": w.stage or "",
            "skilled": w.skilled, "helper": w.helper, "qty_nos": w.qty_nos,
            "weight_kg": w.weight_kg, "remarks": w.remarks or ""}
           for w in db.query(PlantLabourWorkLog)
           .filter(PlantLabourWorkLog.log_date == d)
           .order_by(PlantLabourWorkLog.seq, PlantLabourWorkLog.id).all()]
    cwl = [{"contractor": cmap[w.contractor_id].name if w.contractor_id in cmap else "—",
            "job": jmap.get(w.job_id, ""),
            "nature_of_work": w.nature_of_work or "", "stage": w.stage or "", "workers": w.workers,
            "qty_nos": w.qty_nos, "weight_kg": w.weight_kg, "remarks": w.remarks or ""}
           for w in db.query(PlantContractorWorkLog)
           .filter(PlantContractorWorkLog.log_date == d)
           .order_by(PlantContractorWorkLog.seq, PlantContractorWorkLog.id).all()]

    from collections import defaultdict as _dd
    jobwork = _dd(lambda: {"qty": 0.0, "weight": 0.0, "lines": 0})
    for w in (db.query(PlantLabourWorkLog).filter(PlantLabourWorkLog.log_date == d).all()):
        k = jmap.get(w.job_id, "No job")
        jobwork[k]["qty"] += w.qty_nos or 0
        jobwork[k]["weight"] += w.weight_kg or 0
        jobwork[k]["lines"] += 1
    for w in (db.query(PlantContractorWorkLog).filter(PlantContractorWorkLog.log_date == d).all()):
        k = jmap.get(w.job_id, "No job")
        jobwork[k]["qty"] += w.qty_nos or 0
        jobwork[k]["weight"] += w.weight_kg or 0
        jobwork[k]["lines"] += 1
    job_breakdown = sorted(({"job": k, "qty": round(v["qty"], 2),
                             "weight": round(v["weight"], 2), "lines": v["lines"]}
                            for k, v in jobwork.items()),
                           key=lambda r: r["weight"], reverse=True)

    present = sum(1 for a in la if a.status == "P")
    half = sum(1 for a in la if a.status == "H")
    absent = sum(1 for a in la if a.status == "A")
    ot_total = sum(a.ot_amount for a in la) + sum(a.ot_amount for a in ca)
    reg_total = sum(x["regular"] for x in labour) + sum(x["regular"] for x in contractors)
    pay_total = round(reg_total + ot_total, 2)
    contr_head = sum(a.skilled + a.helper for a in ca)

    return {
        "date": d.isoformat(),
        "summary": {"present": present, "half": half, "absent": absent,
                    "contractor_headcount": contr_head, "ot_amount": ot_total,
                    "regular_amount": round(reg_total, 2), "pay_amount": pay_total,
                    "has_data": bool(la or ca or lwl or cwl)},
        "labour": labour, "contractors": contractors,
        "job_breakdown": job_breakdown,
        "labour_worklog": lwl, "contractor_worklog": cwl,
    }


@router.get("/api/browse/range")
def api_browse_range(start: str | None = None, end: str | None = None,
                     user: Employee = Depends(get_current_user),
                     db: Session = Depends(get_db)):
    """A per-day roll-up across a date range: attendance counts, contractor
    headcount, and total qty/weight of work done. Newest day first."""
    _guard(db, user)
    e = _parse_date(end)
    s_ = _parse_date(start)
    if s_ > e:
        s_, e = e, s_

    from collections import defaultdict
    days = defaultdict(lambda: {"present": 0, "half": 0, "absent": 0,
                                "contractor_headcount": 0, "qty_nos": 0.0,
                                "weight_kg": 0.0, "work_lines": 0})

    for a in (db.query(PlantLabourAttendance)
              .filter(PlantLabourAttendance.att_date >= s_,
                      PlantLabourAttendance.att_date <= e).all()):
        k = a.att_date.isoformat()
        if a.status == "P": days[k]["present"] += 1
        elif a.status == "H": days[k]["half"] += 1
        elif a.status == "A": days[k]["absent"] += 1

    for a in (db.query(PlantContractorAttendance)
              .filter(PlantContractorAttendance.att_date >= s_,
                      PlantContractorAttendance.att_date <= e).all()):
        days[a.att_date.isoformat()]["contractor_headcount"] += a.skilled + a.helper

    for w in (db.query(PlantLabourWorkLog)
              .filter(PlantLabourWorkLog.log_date >= s_,
                      PlantLabourWorkLog.log_date <= e).all()):
        k = w.log_date.isoformat()
        days[k]["qty_nos"] += w.qty_nos or 0
        days[k]["weight_kg"] += w.weight_kg or 0
        days[k]["work_lines"] += 1
    for w in (db.query(PlantContractorWorkLog)
              .filter(PlantContractorWorkLog.log_date >= s_,
                      PlantContractorWorkLog.log_date <= e).all()):
        k = w.log_date.isoformat()
        days[k]["qty_nos"] += w.qty_nos or 0
        days[k]["weight_kg"] += w.weight_kg or 0
        days[k]["work_lines"] += 1

    rows = [{"date": k, **v} for k, v in days.items()]
    rows.sort(key=lambda r: r["date"], reverse=True)
    return {"start": s_.isoformat(), "end": e.isoformat(), "days": rows}



# --------------------------------------------------------------- dashboard

@router.get("/api/dashboard")
def api_dashboard(start: str | None = None, end: str | None = None,
                  user: Employee = Depends(get_current_user),
                  db: Session = Depends(get_db)):
    """Aggregates for the dashboard over a date range:
      * daily attendance trend (present/half/absent + contractor headcount)
      * qty & weight produced per day (own team + contractors combined)
      * qty & weight totals per contractor team (own team shown as 'Metfraa Team')
      * headline totals for the range."""
    _guard(db, user)
    e = _parse_date(end)
    s_ = _parse_date(start)
    if s_ > e:
        s_, e = e, s_

    from collections import defaultdict
    trend = defaultdict(lambda: {"present": 0, "half": 0, "absent": 0,
                                 "contractor": 0, "qty": 0.0, "weight": 0.0})

    for a in (db.query(PlantLabourAttendance)
              .filter(PlantLabourAttendance.att_date >= s_,
                      PlantLabourAttendance.att_date <= e).all()):
        k = a.att_date.isoformat()
        if a.status == "P": trend[k]["present"] += 1
        elif a.status == "H": trend[k]["half"] += 1
        elif a.status == "A": trend[k]["absent"] += 1
    for a in (db.query(PlantContractorAttendance)
              .filter(PlantContractorAttendance.att_date >= s_,
                      PlantContractorAttendance.att_date <= e).all()):
        trend[a.att_date.isoformat()]["contractor"] += a.skilled + a.helper

    cmap = {c.id: c.name for c in db.query(PlantContractor).all()}
    jmap = {j.id: (f"{j.job_code} · {j.name}" if j.job_code else j.name)
            for j in db.query(PlantJob).all()}
    per_team = defaultdict(lambda: {"qty": 0.0, "weight": 0.0})
    # job -> team -> {qty, weight}
    job_team = defaultdict(lambda: defaultdict(lambda: {"qty": 0.0, "weight": 0.0}))
    # production stage -> {qty, weight, lines}
    stagework = defaultdict(lambda: {"qty": 0.0, "weight": 0.0, "lines": 0})
    # team -> stage -> {qty, weight, lines}
    stage_team = defaultdict(lambda: defaultdict(lambda: {"qty": 0.0, "weight": 0.0, "lines": 0}))
    # team -> project(job) -> stage -> {qty, weight}
    team_proj_stage = defaultdict(lambda: defaultdict(lambda: defaultdict(lambda: {"qty": 0.0, "weight": 0.0})))

    for w in (db.query(PlantLabourWorkLog)
              .filter(PlantLabourWorkLog.log_date >= s_,
                      PlantLabourWorkLog.log_date <= e).all()):
        k = w.log_date.isoformat()
        trend[k]["qty"] += w.qty_nos or 0
        trend[k]["weight"] += w.weight_kg or 0
        per_team["Metfraa Team"]["qty"] += w.qty_nos or 0
        per_team["Metfraa Team"]["weight"] += w.weight_kg or 0
        jn = jmap.get(w.job_id, "No job")
        job_team[jn]["Metfraa Team"]["qty"] += w.qty_nos or 0
        job_team[jn]["Metfraa Team"]["weight"] += w.weight_kg or 0
        st = w.stage or "Unstaged"
        stagework[st]["qty"] += w.qty_nos or 0
        stagework[st]["weight"] += w.weight_kg or 0
        stagework[st]["lines"] += 1
        stage_team["Metfraa Team"][st]["qty"] += w.qty_nos or 0
        stage_team["Metfraa Team"][st]["weight"] += w.weight_kg or 0
        stage_team["Metfraa Team"][st]["lines"] += 1
        team_proj_stage["Metfraa Team"][jn][st]["qty"] += w.qty_nos or 0
        team_proj_stage["Metfraa Team"][jn][st]["weight"] += w.weight_kg or 0
    for w in (db.query(PlantContractorWorkLog)
              .filter(PlantContractorWorkLog.log_date >= s_,
                      PlantContractorWorkLog.log_date <= e).all()):
        k = w.log_date.isoformat()
        trend[k]["qty"] += w.qty_nos or 0
        trend[k]["weight"] += w.weight_kg or 0
        name = cmap.get(w.contractor_id, "Unassigned")
        per_team[name]["qty"] += w.qty_nos or 0
        per_team[name]["weight"] += w.weight_kg or 0
        jn = jmap.get(w.job_id, "No job")
        job_team[jn][name]["qty"] += w.qty_nos or 0
        job_team[jn][name]["weight"] += w.weight_kg or 0
        st = w.stage or "Unstaged"
        stagework[st]["qty"] += w.qty_nos or 0
        stagework[st]["weight"] += w.weight_kg or 0
        stagework[st]["lines"] += 1
        stage_team[name][st]["qty"] += w.qty_nos or 0
        stage_team[name][st]["weight"] += w.weight_kg or 0
        stage_team[name][st]["lines"] += 1
        team_proj_stage[name][jn][st]["qty"] += w.qty_nos or 0
        team_proj_stage[name][jn][st]["weight"] += w.weight_kg or 0

    # fill every calendar day in range so the trend line has no gaps
    from datetime import timedelta
    days = []
    cur = s_
    while cur <= e:
        k = cur.isoformat()
        t = trend.get(k, {"present": 0, "half": 0, "absent": 0,
                          "contractor": 0, "qty": 0.0, "weight": 0.0})
        days.append({"date": k, **t})
        cur += timedelta(days=1)

    teams = sorted(({"team": n, "qty": round(v["qty"], 2),
                     "weight": round(v["weight"], 2)}
                    for n, v in per_team.items()),
                   key=lambda r: r["weight"], reverse=True)

    # job-wise breakdown: the set of teams that did any work, and per job the
    # qty/weight each team contributed (0 where a team didn't touch that job).
    team_names = [t["team"] for t in teams]
    job_rows = []
    for jn, teams_map in job_team.items():
        jtot = sum(v["weight"] for v in teams_map.values())
        job_rows.append({
            "job": jn,
            "total_qty": round(sum(v["qty"] for v in teams_map.values()), 2),
            "total_weight": round(jtot, 2),
            "by_team": {tn: {"qty": round(teams_map.get(tn, {}).get("qty", 0), 2),
                             "weight": round(teams_map.get(tn, {}).get("weight", 0), 2)}
                        for tn in team_names},
        })
    job_rows.sort(key=lambda r: r["total_weight"], reverse=True)
    job_breakdown = {"teams": team_names, "jobs": job_rows}

    # stage-wise production as a TEAM × STAGE matrix (rows = teams, cols = stages),
    # stages in the real process order (Cutting → … → Painting), Unstaged last.
    STAGE_ORDER = ["Cutting", "H-Beam", "Fitup", "Welding", "Finishing", "Shotblasting", "Painting"]
    _sord = {s: i for i, s in enumerate(STAGE_ORDER)}
    present_stages = sorted(stagework.keys(),
                            key=lambda s: (99 if s == "Unstaged" else _sord.get(s, 98), s))
    stage_team_order = (["Metfraa Team"] if "Metfraa Team" in team_names else []) + \
                       [t for t in team_names if t != "Metfraa Team"]
    stage_rows = []
    for tn in stage_team_order:
        bs = stage_team.get(tn, {})
        # project split for this team: each job -> per-stage qty/weight
        pjs = team_proj_stage.get(tn, {})
        proj_rows = []
        for jn, jbs in pjs.items():
            proj_rows.append({
                "project": jn,
                "by_stage": {st: {"qty": round(jbs.get(st, {}).get("qty", 0), 2),
                                  "weight": round(jbs.get(st, {}).get("weight", 0), 2)}
                             for st in present_stages},
                "qty": round(sum(jbs.get(st, {}).get("qty", 0) for st in present_stages), 2),
                "weight": round(sum(jbs.get(st, {}).get("weight", 0) for st in present_stages), 2),
            })
        proj_rows.sort(key=lambda r: r["weight"], reverse=True)
        stage_rows.append({
            "team": tn,
            "by_stage": {st: {"qty": round(bs.get(st, {}).get("qty", 0), 2),
                              "weight": round(bs.get(st, {}).get("weight", 0), 2)}
                         for st in present_stages},
            "qty": round(sum(bs.get(st, {}).get("qty", 0) for st in present_stages), 2),
            "weight": round(sum(bs.get(st, {}).get("weight", 0) for st in present_stages), 2),
            "projects": proj_rows,
        })
    stage_breakdown = {
        "stages": present_stages,
        "teams": stage_rows,
        "totals": {st: {"qty": round(stagework[st]["qty"], 2),
                        "weight": round(stagework[st]["weight"], 2)} for st in present_stages},
        "grand": {"qty": round(sum(stagework[s]["qty"] for s in present_stages), 2),
                  "weight": round(sum(stagework[s]["weight"] for s in present_stages), 2)},
    }

    totals = {
        "present": sum(d["present"] for d in days),
        "half": sum(d["half"] for d in days),
        "absent": sum(d["absent"] for d in days),
        "contractor_mandays": sum(d["contractor"] for d in days),
        "qty": round(sum(d["qty"] for d in days), 2),
        "weight": round(sum(d["weight"] for d in days), 2),
    }
    return {"start": s_.isoformat(), "end": e.isoformat(),
            "days": days, "teams": teams, "totals": totals,
            "job_breakdown": job_breakdown, "stage_breakdown": stage_breakdown}


# --------------------------------------------------------------- monthly

def _prev_month(today=None):
    from datetime import date as _d
    t = today or _d.today()
    y, m = (t.year - 1, 12) if t.month == 1 else (t.year, t.month - 1)
    return y, m


def _cycle_window(year: int, month: int):
    """The pay cycle identified by (year, month) runs 26th of the PREVIOUS
    month to 25th of (year, month). So (2026, 10) -> 26 Sep 2026 .. 25 Oct 2026."""
    from datetime import date as _d
    end = _d(year, month, 25)
    py, pm = (year - 1, 12) if month == 1 else (year, month - 1)
    start = _d(py, pm, 26)
    return start, end


def _current_cycle(today=None):
    """Most recently COMPLETED cycle, by end month (year, month). Cycles end on
    the 25th. On/after the 26th the cycle ending the 25th of THIS month just
    closed -> (this year, this month). Before the 26th it is still open, so the
    last completed one ended the 25th of LAST month."""
    from datetime import date as _d
    t = today or _d.today()
    if t.day >= 26:
        return t.year, t.month
    return (t.year - 1, 12) if t.month == 1 else (t.year, t.month - 1)


def _cycle_label(year: int, month: int) -> str:
    start, end = _cycle_window(year, month)
    if start.year == end.year:
        return f"{start.strftime('%d %b')} – {end.strftime('%d %b %Y')}"
    return f"{start.strftime('%d %b %Y')} – {end.strftime('%d %b %Y')}"


def _cycle_filename(year: int, month: int) -> str:
    start, end = _cycle_window(year, month)
    return f"{start.strftime('%d %b')}-{end.strftime('%d %b %Y')}.pdf"


def _build_monthly(db: Session, year: int, month: int):
    """Compute the monthly payroll + work figures from stored data.
    Money: labour amount = present-day-equivalent (H=0.5) * per_day_salary + OT;
    contractor total = man-days * per_day_rate + OT."""
    start, end = _cycle_window(year, month)

    # --- company (own labour) ---
    lmap = {l.id: l for l in db.query(PlantLabour).all()}
    la = (db.query(PlantLabourAttendance)
          .filter(PlantLabourAttendance.att_date >= start,
                  PlantLabourAttendance.att_date <= end).all())
    per = {}   # labour_id -> {grid, present_equiv, ot_hours, ot_amount}
    for a in la:
        rec = per.setdefault(a.labour_id, {"grid": {}, "present_equiv": 0.0,
                                           "ot_hours": 0, "ot_amount": 0.0})
        rec["grid"][a.att_date.isoformat()] = a.status
        if a.status == "P":
            rec["present_equiv"] += 1
        elif a.status == "H":
            rec["present_equiv"] += 0.5
        rec["ot_hours"] += a.ot_hours
        rec["ot_amount"] += a.ot_amount
    rows = []
    tot = {"workers": 0, "present_days": 0.0, "ot_hours": 0, "ot_amount": 0.0,
           "salary": 0.0, "grand": 0.0}
    for lid, rec in sorted(per.items(), key=lambda kv: lmap[kv[0]].name if kv[0] in lmap else ""):
        l = lmap.get(lid)
        if not l:
            continue
        salary = rec["present_equiv"] * (l.per_day_salary or 0)
        grand = salary + rec["ot_amount"]
        rows.append({"name": l.name, "grid": rec["grid"],
                     "days": rec["present_equiv"], "amount": salary,
                     "ot_hours": rec["ot_hours"], "ot_amount": rec["ot_amount"]})
        tot["workers"] += 1
        tot["present_days"] += rec["present_equiv"]
        tot["ot_hours"] += rec["ot_hours"]
        tot["ot_amount"] += rec["ot_amount"]
        tot["salary"] += salary
        tot["grand"] += grand
    company = {"rows": rows, "totals": tot}

    # --- contractors (one sheet each, skip those with no activity) ---
    cmap = {c.id: c for c in db.query(PlantContractor).all()}
    c_start, c_end = _month_window(year, month)   # contractors run calendar-month
    ca = (db.query(PlantContractorAttendance)
          .filter(PlantContractorAttendance.att_date >= c_start,
                  PlantContractorAttendance.att_date <= c_end)
          .order_by(PlantContractorAttendance.att_date).all())
    by_c = {}
    for a in ca:
        by_c.setdefault(a.contractor_id, []).append(a)
    contractors = []
    for cid, recs in by_c.items():
        c = cmap.get(cid)
        if not c:
            continue
        crows, mandays, ot_amt = [], 0.0, 0.0
        tot_reg_hours, tot_ot_hours = 0.0, 0.0
        wh = c.working_hours or 8
        for a in sorted(recs, key=lambda r: r.att_date):
            present = a.skilled + a.helper
            half = (a.half1_skilled + a.half1_helper + a.half2_skilled + a.half2_helper)
            absent = a.absent_skilled + a.absent_helper
            # payable man-days: present count as 1, half-day as 0.5, absent as 0
            day_md = present + 0.5 * half
            mandays += day_md
            ot_amt += a.ot_amount
            day_reg = round(day_md * (c.per_day_rate or 0), 2)
            reg_hours = round(day_md * wh, 2)
            sessions = _sessions_for(a)
            # OT hours are man-hours: persons × session length, summed (matches the amount)
            ot_hours = round(sum(float(x.get("persons") or 0) * float(x.get("hours") or 0) for x in sessions), 2)
            tot_reg_hours += reg_hours
            tot_ot_hours += ot_hours
            crows.append({"date": a.att_date.strftime("%d %b %Y"),
                          "skilled": a.skilled, "helper": a.helper, "total": present,
                          "half": half, "absent": absent, "mandays": day_md,
                          "reg_hours": reg_hours,
                          "ot_sessions": sessions,
                          "ot_persons": a.ot_persons if a.ot else 0,
                          "ot_hours": ot_hours,
                          "ot_amount": a.ot_amount,
                          "reg_amount": day_reg,
                          "day_hours": round(reg_hours + ot_hours, 2),
                          "day_amount": round(day_reg + a.ot_amount, 2)})
        base = round(mandays * (c.per_day_rate or 0), 2)
        contractors.append({"name": c.name, "rows": crows,
                            "totals": {"mandays": mandays, "base": base,
                                       "reg_hours": round(tot_reg_hours, 2),
                                       "ot_hours": round(tot_ot_hours, 2),
                                       "ot_amount": ot_amt, "grand": base + ot_amt}})
    contractors.sort(key=lambda x: x["name"])

    # --- team-wise work summary ---
    from collections import defaultdict
    ts = defaultdict(lambda: {"work_lines": 0, "qty": 0.0, "weight": 0.0})
    for w in (db.query(PlantLabourWorkLog)
              .filter(PlantLabourWorkLog.log_date >= start,
                      PlantLabourWorkLog.log_date <= end).all()):
        ts["Metfraa Team"]["work_lines"] += 1
        ts["Metfraa Team"]["qty"] += w.qty_nos or 0
        ts["Metfraa Team"]["weight"] += w.weight_kg or 0
    for w in (db.query(PlantContractorWorkLog)
              .filter(PlantContractorWorkLog.log_date >= start,
                      PlantContractorWorkLog.log_date <= end).all()):
        name = cmap[w.contractor_id].name if w.contractor_id in cmap else "Unassigned"
        ts[name]["work_lines"] += 1
        ts[name]["qty"] += w.qty_nos or 0
        ts[name]["weight"] += w.weight_kg or 0
    work_summary = sorted(({"team": n, **v} for n, v in ts.items()),
                          key=lambda r: r["weight"], reverse=True)
    total_weight = sum(w["weight"] for w in work_summary)

    has_data = bool(rows or contractors or work_summary)
    return company, contractors, work_summary, total_weight, has_data


def _prod_log(db: Session, year: int, month: int):
    """Date-wise production log for the team report — per (date, stage) qty &
    weight, combining own-team and contractor work lines over the team cycle."""
    from collections import defaultdict
    start, end = _cycle_window(year, month)
    agg = defaultdict(lambda: {"qty": 0.0, "weight": 0.0, "lines": 0})
    for w in (db.query(PlantLabourWorkLog)
              .filter(PlantLabourWorkLog.log_date >= start,
                      PlantLabourWorkLog.log_date <= end).all()):
        k = (w.log_date, w.stage or "Unstaged")
        agg[k]["qty"] += w.qty_nos or 0
        agg[k]["weight"] += w.weight_kg or 0
        agg[k]["lines"] += 1
    for w in (db.query(PlantContractorWorkLog)
              .filter(PlantContractorWorkLog.log_date >= start,
                      PlantContractorWorkLog.log_date <= end).all()):
        k = (w.log_date, w.stage or "Unstaged")
        agg[k]["qty"] += w.qty_nos or 0
        agg[k]["weight"] += w.weight_kg or 0
        agg[k]["lines"] += 1
    order = ["Cutting", "H-Beam", "Fitup", "Welding", "Finishing", "Shotblasting", "Painting"]
    _o = {s: i for i, s in enumerate(order)}
    rows = [{"date": d.strftime("%d %b %Y"), "date_raw": d.isoformat(), "stage": st,
             "qty": round(v["qty"], 2), "weight": round(v["weight"], 2), "lines": v["lines"]}
            for (d, st), v in agg.items()]
    rows.sort(key=lambda r: (r["date_raw"], _o.get(r["stage"], 99), r["stage"]))
    return rows


def _monthly_screen_breakdown(db: Session, year: int, month: int):
    """Day-wise spend + team x project weight for the on-SCREEN monthly tab
    only. Does NOT feed the PDF (the report is unchanged). Figures reconcile to
    the summary cards: sum of labour day-totals == company grand; sum of the
    contractor column totals == contractor grand. Column totals are the plain
    sum of the rounded daily cells, so every table visibly adds up."""
    from collections import defaultdict
    start, end = _cycle_window(year, month)

    # ---- own labour: spend per day (whole pool) ----
    lmap = {l.id: l for l in db.query(PlantLabour).all()}
    la = (db.query(PlantLabourAttendance)
          .filter(PlantLabourAttendance.att_date >= start,
                  PlantLabourAttendance.att_date <= end).all())
    lday = defaultdict(lambda: {"regular": 0.0, "ot": 0.0})
    for a in la:
        l = lmap.get(a.labour_id)
        if not l:
            continue
        sal = l.per_day_salary or 0
        reg = sal if a.status == "P" else (0.5 * sal if a.status == "H" else 0.0)
        lday[a.att_date]["regular"] += reg
        lday[a.att_date]["ot"] += a.ot_amount
    labour_daily = [{"date": d.strftime("%d %b"),
                     "regular": round(v["regular"], 2),
                     "ot": round(v["ot"], 2),
                     "total": round(v["regular"] + v["ot"], 2)}
                    for d, v in sorted(lday.items())]
    labour_totals = {
        "regular": round(sum(x["regular"] for x in labour_daily), 2),
        "ot": round(sum(x["ot"] for x in labour_daily), 2),
        "total": round(sum(x["total"] for x in labour_daily), 2),
    }

    # ---- contractors: spend per day, one column per contractor ----
    cmap = {c.id: c for c in db.query(PlantContractor).all()}
    ca = (db.query(PlantContractorAttendance)
          .filter(PlantContractorAttendance.att_date >= start,
                  PlantContractorAttendance.att_date <= end).all())
    cids = sorted({a.contractor_id for a in ca if a.contractor_id in cmap},
                  key=lambda i: cmap[i].name)
    cday = defaultdict(lambda: defaultdict(float))   # date -> cid -> amount
    for a in ca:
        c = cmap.get(a.contractor_id)
        if not c:
            continue
        present = a.skilled + a.helper
        half = (a.half1_skilled + a.half1_helper
                + a.half2_skilled + a.half2_helper)
        md = present + 0.5 * half
        cday[a.att_date][a.contractor_id] += round(md * (c.per_day_rate or 0), 2) + a.ot_amount
    contractor_names = [cmap[i].name for i in cids]
    contractor_daily = []
    for d in sorted(cday.keys()):
        amts = [round(cday[d].get(i, 0.0), 2) for i in cids]
        contractor_daily.append({"date": d.strftime("%d %b"), "amounts": amts,
                                 "total": round(sum(amts), 2)})
    contractor_col_totals = [round(sum(r["amounts"][k] for r in contractor_daily), 2)
                             for k in range(len(cids))]
    contractor_grand = round(sum(contractor_col_totals), 2)

    # ---- weight done: team (rows) x project/job (columns), in Kg ----
    jmap = {j.id: (f"{j.job_code} · {j.name}" if j.job_code else j.name)
            for j in db.query(PlantJob).all()}
    wcell = defaultdict(lambda: defaultdict(float))   # team -> project -> weight
    projects = set()
    for w in (db.query(PlantLabourWorkLog)
              .filter(PlantLabourWorkLog.log_date >= start,
                      PlantLabourWorkLog.log_date <= end).all()):
        proj = jmap.get(w.job_id, "No job")
        wcell["Metfraa Team"][proj] += w.weight_kg or 0
        projects.add(proj)
    for w in (db.query(PlantContractorWorkLog)
              .filter(PlantContractorWorkLog.log_date >= start,
                      PlantContractorWorkLog.log_date <= end).all()):
        proj = jmap.get(w.job_id, "No job")
        team = cmap[w.contractor_id].name if w.contractor_id in cmap else "Unassigned"
        wcell[team][proj] += w.weight_kg or 0
        projects.add(proj)
    weight_projects = sorted(projects)
    weight_rows = []
    for t in sorted(wcell.keys()):
        vals = [round(wcell[t].get(p, 0.0), 2) for p in weight_projects]
        weight_rows.append({"team": t, "weights": vals, "total": round(sum(vals), 2)})
    weight_col_totals = [round(sum(r["weights"][k] for r in weight_rows), 2)
                         for k in range(len(weight_projects))]
    weight_grand = round(sum(weight_col_totals), 2)

    return {
        "labour_daily": labour_daily, "labour_totals": labour_totals,
        "contractor_names": contractor_names, "contractor_daily": contractor_daily,
        "contractor_col_totals": contractor_col_totals, "contractor_grand": contractor_grand,
        "weight_projects": weight_projects, "weight_rows": weight_rows,
        "weight_col_totals": weight_col_totals, "weight_grand": weight_grand,
    }


@router.get("/api/contractor-ot")
def api_contractor_ot(month: str | None = None,
                      user: Employee = Depends(get_current_user),
                      db: Session = Depends(get_db)):
    """Backlog view: for a calendar month (YYYY-MM), every contractor with any
    attendance, each with its dated rows and OT sessions (synthesised from the
    legacy cache when no sessions are stored yet)."""
    _guard(db, user)
    if month:
        try:
            year, mon = (int(x) for x in month.split("-"))
        except ValueError:
            raise HTTPException(status_code=400, detail="month must be YYYY-MM")
    else:
        from datetime import date as _d
        t = _d.today(); year, mon = t.year, t.month
    start, end = _month_window(year, mon)
    cmap = {c.id: c for c in db.query(PlantContractor).all()}
    ca = (db.query(PlantContractorAttendance)
          .filter(PlantContractorAttendance.att_date >= start,
                  PlantContractorAttendance.att_date <= end)
          .order_by(PlantContractorAttendance.att_date).all())
    by_c = {}
    for a in ca:
        by_c.setdefault(a.contractor_id, []).append(a)
    out = []
    for cid, recs in by_c.items():
        c = cmap.get(cid)
        if not c:
            continue
        rows = [{"date": a.att_date.isoformat(),
                 "present": a.skilled + a.helper,
                 "sessions": _sessions_for(a),
                 "ot_amount": a.ot_amount} for a in sorted(recs, key=lambda r: r.att_date)]
        out.append({"contractor_id": cid, "name": c.name,
                    "per_day_rate": c.per_day_rate, "working_hours": c.working_hours,
                    "rows": rows})
    out.sort(key=lambda x: x["name"])
    return {"month": f"{year:04d}-{mon:02d}",
            "label": _month_label(year, mon), "contractors": out}


@router.post("/api/contractor-ot")
async def api_contractor_ot_save(request: Request,
                                 user: Employee = Depends(get_current_user),
                                 db: Session = Depends(get_db)):
    """Upsert the OT sessions for one contractor on one date (used by the backlog
    screen). Recomputes the OT cache; creates an OT-only attendance row if none."""
    _guard(db, user)
    b = await request.json()
    try:
        cid = int(b.get("contractor_id"))
        d = datetime.strptime(b.get("date"), "%Y-%m-%d").date()
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="contractor_id and date (YYYY-MM-DD) required")
    c_ = db.get(PlantContractor, cid)
    if not c_:
        raise HTTPException(status_code=404, detail="Contractor not found")
    wh = c_.working_hours or 8
    rate = (c_.per_day_rate or 0) / wh if wh else 0
    sessions_json, ot_persons, oth, camt = _compute_sessions(b.get("sessions"), rate)
    ot = bool(sessions_json)
    rec = (db.query(PlantContractorAttendance)
           .filter(PlantContractorAttendance.contractor_id == cid,
                   PlantContractorAttendance.att_date == d).first())
    if rec:
        rec.ot, rec.ot_persons, rec.ot_hours, rec.ot_amount = ot, ot_persons, oth, camt
        rec.ot_sessions = sessions_json
        rec.marked_by = user.employee_code
        rec.updated_at = datetime.utcnow()
    else:
        db.add(PlantContractorAttendance(contractor_id=cid, att_date=d,
                                         ot=ot, ot_persons=ot_persons, ot_hours=oth,
                                         ot_amount=camt, ot_sessions=sessions_json,
                                         marked_by=user.employee_code))
    db.commit()
    return {"ok": True, "ot_persons": ot_persons, "ot_hours": oth,
            "ot_amount": camt, "sessions": sessions_json}


@router.get("/api/monthly")
def api_monthly_preview(period: str | None = None,
                        user: Employee = Depends(get_current_user),
                        db: Session = Depends(get_db)):
    """Headline figures for the monthly screen (no PDF). period=YYYY-MM;
    defaults to the previous month."""
    _guard(db, user)
    if period:
        try:
            year, month = (int(x) for x in period.split("-"))
        except ValueError:
            raise HTTPException(status_code=400, detail="period must be YYYY-MM")
    else:
        year, month = _current_cycle()
    company, contractors, work_summary, total_weight, has_data = _build_monthly(db, year, month)
    brk = _monthly_screen_breakdown(db, year, month)
    return {
        "period": f"{year:04d}-{month:02d}",
        "default_period": f"{_current_cycle()[0]:04d}-{_current_cycle()[1]:02d}",
        "cycle_label": _cycle_label(year, month),
        "contractor_label": _month_label(year, month),
        "has_data": has_data,
        "team_has_data": bool(company["rows"]),
        "contractor_has_data": bool(contractors),
        "company_total": company["totals"]["grand"],
        "company_workers": company["totals"]["workers"],
        "contractor_count": len(contractors),
        "contractor_total": sum(c["totals"]["grand"] for c in contractors),
        "contractors": contractors,
        "total_weight": total_weight,
        **brk,
    }


@router.post("/api/monthly/submit")
async def api_monthly_submit(request: Request,
                             user: Employee = Depends(get_current_user),
                             db: Session = Depends(get_db)):
    """Render the monthly PDF and upload to MONTHLY REPORT/<YYYY-MM> Plant Report.pdf."""
    _guard(db, user)
    b = await request.json()
    period = b.get("period")
    if period:
        try:
            year, month = (int(x) for x in period.split("-"))
        except ValueError:
            raise HTTPException(status_code=400, detail="period must be YYYY-MM")
    else:
        year, month = _current_cycle()
    company, contractors, work_summary, total_weight, has_data = _build_monthly(db, year, month)
    if not has_data:
        return {"ok": True, "uploaded": False,
                "message": "Nothing recorded for this cycle — nothing to submit."}
    try:
        from ..services.plant_pdf import build_monthly_pdf
        pdf = build_monthly_pdf(year, month, company, contractors, work_summary, total_weight)
        path = f"{MONTHLY_DIR}/{_cycle_filename(year, month)}"
        info = _od.upload_to_path(pdf, path, "application/pdf")
        return {"ok": True, "uploaded": True, "url": (info or {}).get("webUrl"),
                "message": "Monthly report submitted to OneDrive."}
    except Exception as e:
        log.error("[plant] monthly submit failed for %s-%s: %s", year, month, e, exc_info=True)
        return {"ok": True, "uploaded": False,
                "message": f"The OneDrive upload failed: {e}"}


@router.get("/api/monthly/pdf")
def api_monthly_pdf(period: str | None = None,
                    user: Employee = Depends(get_current_user),
                    db: Session = Depends(get_db)):
    """Render the monthly report fresh and return it inline (for in-app viewing)."""
    _guard(db, user)
    if period:
        try:
            year, month = (int(x) for x in period.split("-"))
        except ValueError:
            raise HTTPException(status_code=400, detail="period must be YYYY-MM")
    else:
        year, month = _current_cycle()
    company, contractors, work_summary, total_weight, has_data = _build_monthly(db, year, month)
    if not has_data:
        raise HTTPException(status_code=404, detail="Nothing recorded for this cycle.")
    from ..services.plant_pdf import build_monthly_pdf
    pdf = build_monthly_pdf(year, month, company, contractors, work_summary, total_weight)
    return Response(content=pdf, media_type="application/pdf",
                    headers={"Content-Disposition":
                             f'inline; filename="{_cycle_filename(year, month)}"'})


PLANT_HR_TO = "admin@metfraa.com"
PLANT_HR_CC = ["gopi@metfraa.com", "thangaraj@metfraa.com",
               "arasu@metfraa.com", "info@metfraa.com"]


@router.post("/api/monthly/send-hr")
async def api_monthly_send_hr(request: Request,
                             user: Employee = Depends(get_current_user),
                             db: Session = Depends(get_db)):
    """Render the monthly PDF and email it to HR (admin@) with CC to the
    management group."""
    _guard(db, user)
    b = await request.json()
    period = b.get("period")
    if period:
        try:
            year, month = (int(x) for x in period.split("-"))
        except ValueError:
            raise HTTPException(status_code=400, detail="period must be YYYY-MM")
    else:
        year, month = _current_cycle()
    company, contractors, work_summary, total_weight, has_data = _build_monthly(db, year, month)
    if not has_data:
        return {"ok": True, "sent": False,
                "message": "Nothing recorded for this cycle — nothing to send."}
    try:
        from ..services.plant_pdf import build_monthly_pdf
        pdf = build_monthly_pdf(year, month, company, contractors, work_summary, total_weight)
    except Exception as e:
        log.error("[plant] monthly PDF build failed for HR mail: %s", e, exc_info=True)
        return {"ok": False, "sent": False, "message": f"Could not build the report: {e}"}

    mlabel = _cycle_label(year, month)
    grand = company["totals"]["grand"] + sum(c["totals"]["grand"] for c in contractors)
    subject = f"[Metfraa] Plant Attendance & Work Report — {mlabel}"
    html = f"""<div style="font-family:Arial,sans-serif;color:#0d1421;max-width:600px">
      <div style="border-top:4px solid #1F7CCB;padding-top:14px">
        <div style="font-family:monospace;font-size:11px;letter-spacing:.15em;color:#6b7689;text-transform:uppercase">Metfraa · Plant Operations</div>
        <h2 style="margin:6px 0 0;font-size:20px">Monthly Plant Report — {mlabel}</h2>
      </div>
      <p style="font-size:14px;line-height:1.6">The consolidated plant attendance and work report for
      <b>{mlabel}</b> is attached.</p>
      <table style="font-size:13px;border-collapse:collapse;margin:16px 0">
        <tr><td style="color:#6b7689;padding:3px 16px 3px 0">Company payable</td><td style="font-weight:700">INR {company['totals']['grand']:,.0f}</td></tr>
        <tr><td style="color:#6b7689;padding:3px 16px 3px 0">Contractor payable</td><td style="font-weight:700">INR {sum(c['totals']['grand'] for c in contractors):,.0f}</td></tr>
        <tr><td style="color:#6b7689;padding:3px 16px 3px 0">Total weight produced</td><td style="font-weight:700">{total_weight:,.2f} Kg</td></tr>
        <tr><td style="color:#6b7689;padding:6px 16px 3px 0;border-top:1px solid #d6dde6">Grand total</td><td style="font-weight:700;font-size:15px;border-top:1px solid #d6dde6;padding-top:6px">INR {grand:,.0f}</td></tr>
      </table>
      <p style="font-size:11px;color:#6b7689;font-family:monospace;letter-spacing:.05em;border-top:1px dashed #d6dde6;padding-top:12px">
        METFRAA · PLANT OPERATIONS · AUTOMATED MESSAGE</p>
    </div>"""
    fname = _cycle_filename(year, month)
    try:
        from ..services.email_service import send_email_async
        ok = await send_email_async(
            PLANT_HR_TO, subject, html, cc=PLANT_HR_CC,
            attachments=[(fname, pdf, "application/pdf")])
        if not ok:
            return {"ok": True, "sent": False,
                    "message": "Send failed — check SMTP configuration."}
        return {"ok": True, "sent": True,
                "message": f"Sent to {PLANT_HR_TO} (CC: {', '.join(PLANT_HR_CC)})."}
    except Exception as e:
        log.error("[plant] monthly HR mail failed: %s", e, exc_info=True)
        return {"ok": True, "sent": False, "message": f"Send failed: {e}"}


# ------------------------------------------------------------------ split reports
def _period_ym(period):
    if period:
        try:
            y, m = (int(x) for x in period.split("-"))
            return y, m
        except ValueError:
            raise HTTPException(status_code=400, detail="period must be YYYY-MM")
    return _current_cycle()


def _team_filename(year, month):
    start, end = _cycle_window(year, month)
    return f"{start.strftime('%d %b')}-{end.strftime('%d %b %Y')} Metfraa Team.pdf"


@router.get("/api/monthly/team/pdf")
def api_monthly_team_pdf(period: str | None = None,
                         user: Employee = Depends(get_current_user),
                         db: Session = Depends(get_db)):
    _guard(db, user)
    year, month = _period_ym(period)
    company, contractors, work_summary, total_weight, has_data = _build_monthly(db, year, month)
    if not company["rows"]:
        raise HTTPException(status_code=404, detail="No Metfraa Team attendance for this cycle.")
    from ..services.plant_pdf import build_team_monthly_pdf
    pdf = build_team_monthly_pdf(year, month, company, work_summary, total_weight, _prod_log(db, year, month))
    return Response(content=pdf, media_type="application/pdf",
                    headers={"Content-Disposition": f'inline; filename="{_team_filename(year, month)}"'})


@router.get("/api/monthly/contractor/pdf")
def api_monthly_contractor_pdf(period: str | None = None,
                               user: Employee = Depends(get_current_user),
                               db: Session = Depends(get_db)):
    _guard(db, user)
    year, month = _period_ym(period)
    company, contractors, work_summary, total_weight, has_data = _build_monthly(db, year, month)
    if not contractors:
        raise HTTPException(status_code=404, detail="No contractor activity for this month.")
    from ..services.plant_pdf import build_contractor_monthly_pdf
    pdf = build_contractor_monthly_pdf(year, month, contractors, _month_label(year, month))
    return Response(content=pdf, media_type="application/pdf",
                    headers={"Content-Disposition": f'inline; filename="{_month_filename(year, month)}"'})


@router.post("/api/monthly/team/submit")
async def api_monthly_team_submit(request: Request,
                                  user: Employee = Depends(get_current_user),
                                  db: Session = Depends(get_db)):
    _guard(db, user)
    b = await request.json()
    year, month = _period_ym(b.get("period"))
    company, contractors, work_summary, total_weight, has_data = _build_monthly(db, year, month)
    if not company["rows"]:
        return {"ok": True, "uploaded": False, "message": "Nothing recorded for the Metfraa Team this cycle."}
    try:
        from ..services.plant_pdf import build_team_monthly_pdf
        pdf = build_team_monthly_pdf(year, month, company, work_summary, total_weight)
        info = _od.upload_to_path(pdf, f"{MONTHLY_DIR}/{_team_filename(year, month)}", "application/pdf")
        return {"ok": True, "uploaded": True, "url": (info or {}).get("webUrl"),
                "message": "Metfraa Team report submitted to OneDrive."}
    except Exception as e:
        log.error("[plant] team submit failed %s-%s: %s", year, month, e, exc_info=True)
        return {"ok": True, "uploaded": False, "message": f"The OneDrive upload failed: {e}"}


@router.post("/api/monthly/contractor/submit")
async def api_monthly_contractor_submit(request: Request,
                                        user: Employee = Depends(get_current_user),
                                        db: Session = Depends(get_db)):
    _guard(db, user)
    b = await request.json()
    year, month = _period_ym(b.get("period"))
    company, contractors, work_summary, total_weight, has_data = _build_monthly(db, year, month)
    if not contractors:
        return {"ok": True, "uploaded": False, "message": "No contractor activity this month."}
    try:
        from ..services.plant_pdf import build_contractor_monthly_pdf
        pdf = build_contractor_monthly_pdf(year, month, contractors, _month_label(year, month))
        info = _od.upload_to_path(pdf, f"{MONTHLY_DIR}/{_month_filename(year, month)}", "application/pdf")
        return {"ok": True, "uploaded": True, "url": (info or {}).get("webUrl"),
                "message": "Contractor report submitted to OneDrive."}
    except Exception as e:
        log.error("[plant] contractor submit failed %s-%s: %s", year, month, e, exc_info=True)
        return {"ok": True, "uploaded": False, "message": f"The OneDrive upload failed: {e}"}


def _hr_mail_html(title, label, lines):
    rows = "".join(
        f'<tr><td style="color:#6b7689;padding:3px 16px 3px 0">{k}</td>'
        f'<td style="font-weight:700">{v}</td></tr>' for k, v in lines)
    return f"""<div style="font-family:Arial,sans-serif;color:#0d1421;max-width:600px">
      <div style="border-top:4px solid #1F7CCB;padding-top:14px">
        <div style="font-family:monospace;font-size:11px;letter-spacing:.15em;color:#6b7689;text-transform:uppercase">Metfraa · Plant Operations</div>
        <h2 style="margin:6px 0 0;font-size:20px">{title} — {label}</h2>
      </div>
      <p style="font-size:14px;line-height:1.6">The {title.lower()} for <b>{label}</b> is attached.</p>
      <table style="font-size:13px;border-collapse:collapse;margin:16px 0">{rows}</table>
      <p style="font-size:11px;color:#6b7689;font-family:monospace;letter-spacing:.05em;border-top:1px dashed #d6dde6;padding-top:12px">
        METFRAA · PLANT OPERATIONS · AUTOMATED MESSAGE</p></div>"""


async def _send_hr(fname, subject, html, pdf):
    try:
        from ..services.email_service import send_email_async
        ok = await send_email_async(PLANT_HR_TO, subject, html, cc=PLANT_HR_CC,
                                    attachments=[(fname, pdf, "application/pdf")])
        if not ok:
            return {"ok": True, "sent": False, "message": "Send failed — check SMTP configuration."}
        return {"ok": True, "sent": True,
                "message": f"Sent to {PLANT_HR_TO} (CC: {', '.join(PLANT_HR_CC)})."}
    except Exception as e:
        log.error("[plant] HR mail failed: %s", e, exc_info=True)
        return {"ok": True, "sent": False, "message": f"Send failed: {e}"}


@router.post("/api/monthly/team/send-hr")
async def api_monthly_team_send_hr(request: Request,
                                   user: Employee = Depends(get_current_user),
                                   db: Session = Depends(get_db)):
    _guard(db, user)
    b = await request.json()
    year, month = _period_ym(b.get("period"))
    company, contractors, work_summary, total_weight, has_data = _build_monthly(db, year, month)
    if not company["rows"]:
        return {"ok": True, "sent": False, "message": "Nothing recorded for the Metfraa Team this cycle."}
    try:
        from ..services.plant_pdf import build_team_monthly_pdf
        pdf = build_team_monthly_pdf(year, month, company, work_summary, total_weight)
    except Exception as e:
        return {"ok": False, "sent": False, "message": f"Could not build the report: {e}"}
    label = _cycle_label(year, month)
    html = _hr_mail_html("Metfraa Team Report", label,
                         [("Team payable", f"INR {company['totals']['grand']:,.0f}"),
                          ("Total weight produced", f"{total_weight:,.2f} Kg")])
    return await _send_hr(_team_filename(year, month),
                          f"[Metfraa] Metfraa Team Report — {label}", html, pdf)


@router.post("/api/monthly/contractor/send-hr")
async def api_monthly_contractor_send_hr(request: Request,
                                         user: Employee = Depends(get_current_user),
                                         db: Session = Depends(get_db)):
    _guard(db, user)
    b = await request.json()
    year, month = _period_ym(b.get("period"))
    company, contractors, work_summary, total_weight, has_data = _build_monthly(db, year, month)
    if not contractors:
        return {"ok": True, "sent": False, "message": "No contractor activity this month."}
    try:
        from ..services.plant_pdf import build_contractor_monthly_pdf
        pdf = build_contractor_monthly_pdf(year, month, contractors, _month_label(year, month))
    except Exception as e:
        return {"ok": False, "sent": False, "message": f"Could not build the report: {e}"}
    label = _month_label(year, month)
    html = _hr_mail_html("Contractor Report", label,
                         [("Contractor payable",
                           f"INR {sum(c['totals']['grand'] for c in contractors):,.0f}")])
    return await _send_hr(_month_filename(year, month),
                          f"[Metfraa] Contractor Report — {label}", html, pdf)

