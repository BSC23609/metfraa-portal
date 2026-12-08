"""Party Master — public partner (customer / vendor) onboarding.

A business partner opens the public link (or scans the QR), fills the form and
submits. On submit a Metfraa-branded PDF of the entries is generated, stored in
the database and uploaded to OneDrive ("Party Master Data" folder), and is then
viewable/downloadable from the admin page. Uploaded documents stay in the DB.
"""
import datetime
import io
import os
import pathlib
import re
import secrets

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, Response
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel
from sqlalchemy.orm import Session

from ..database import engine, get_db
from ..deps import get_current_user
from ..models import Employee, PartyMaster, PartyMasterDoc

router = APIRouter(prefix="/party", tags=["party-master"])
templates = Jinja2Templates(directory="app/templates")

PUBLIC_BASE = os.getenv("PUBLIC_BASE_URL", "https://app.metfraa.com").rstrip("/")
ONEDRIVE_FOLDER = os.getenv("PARTY_ONEDRIVE_FOLDER", "Party Master Data")
STATUSES = ["link_sent", "submitted", "approved", "rejected"]
STATUS_LABEL = {"link_sent": "Link sent", "submitted": "To review",
                "approved": "Approved", "rejected": "Rejected"}
MAX_UPLOAD = 4 * 1024 * 1024
DOC_KINDS = {"gst_certificate", "msme_certificate", "pan_card", "cancelled_cheque"}


def _ensure():
    for m in (PartyMaster, PartyMasterDoc):
        try:
            m.__table__.create(bind=engine, checkfirst=True)
        except Exception:
            pass


def _next_ref(db):
    yr = datetime.date.today().year
    pre = f"PM-{yr}-"
    last = None
    try:
        last = (db.query(PartyMaster).filter(PartyMaster.ref.like(pre + "%"))
                .order_by(PartyMaster.id.desc()).first())
    except Exception:
        db.rollback()
    n = 1
    if last and last.ref:
        try:
            n = int(last.ref.split("-")[-1]) + 1
        except Exception:
            n = 1
    return f"{pre}{n:04d}"


def _branded_qr_png(text: str) -> bytes:
    import qrcode
    from qrcode.constants import ERROR_CORRECT_H
    from PIL import Image, ImageDraw
    qr = qrcode.QRCode(error_correction=ERROR_CORRECT_H, box_size=12, border=2)
    qr.add_data(text)
    qr.make(fit=True)
    img = qr.make_image(fill_color=(10, 43, 102), back_color="white").convert("RGBA")
    w, h = img.size
    logo_path = pathlib.Path(__file__).resolve().parent.parent / "static" / "img" / "bsg_group_logo.png"
    try:
        if logo_path.exists():
            d = int(w * 0.26)
            badge = Image.new("RGBA", (d, d), (0, 0, 0, 0))
            ImageDraw.Draw(badge).ellipse([0, 0, d - 1, d - 1], fill=(255, 255, 255, 255))
            logo = Image.open(str(logo_path)).convert("RGBA")
            md = int(d * 0.74)
            lw, lh = logo.size
            r = min(md / lw, md / lh)
            logo = logo.resize((max(1, int(lw * r)), max(1, int(lh * r))), Image.LANCZOS)
            badge.alpha_composite(logo, ((d - logo.size[0]) // 2, (d - logo.size[1]) // 2))
            img.alpha_composite(badge, ((w - d) // 2, (h - d) // 2))
    except Exception:
        pass
    buf = io.BytesIO()
    img.convert("RGB").save(buf, format="PNG")
    return buf.getvalue()


# ============================= PUBLIC =============================

@router.get("/form", response_class=HTMLResponse)
@router.get("/form/{token}", response_class=HTMLResponse)
def public_form(request: Request, token: str = "", db: Session = Depends(get_db)):
    _ensure()
    return templates.TemplateResponse(request, "party_master_form.html", {"token": token})


@router.post("/public/start")
def public_start(db: Session = Depends(get_db)):
    _ensure()
    p = PartyMaster(ref=_next_ref(db), token=secrets.token_hex(16), status="link_sent")
    db.add(p)
    db.commit()
    return {"ok": True, "token": p.token, "ref": p.ref}


def _by_token(db, token) -> PartyMaster:
    p = db.query(PartyMaster).filter(PartyMaster.token == token).first()
    if not p:
        raise HTTPException(404, "This link is not valid.")
    return p


@router.post("/public/{token}/upload")
async def public_upload(token: str, kind: str = Form(""), file: UploadFile = File(...),
                        db: Session = Depends(get_db)):
    p = _by_token(db, token)
    if kind not in DOC_KINDS:
        raise HTTPException(400, "Unknown document type.")
    data = await file.read()
    if not data:
        raise HTTPException(400, "Empty file.")
    if len(data) > MAX_UPLOAD:
        raise HTTPException(413, f"{file.filename} is over 4 MB.")
    db.query(PartyMasterDoc).filter(PartyMasterDoc.party_id == p.id,
                                    PartyMasterDoc.kind == kind).delete()
    db.add(PartyMasterDoc(party_id=p.id, kind=kind, filename=file.filename,
                          mime_type=file.content_type or "application/octet-stream",
                          size_bytes=len(data), content=data))
    db.commit()
    return {"ok": True}


class SubmitIn(BaseModel):
    data: dict = {}


@router.post("/public/{token}/submit")
def public_submit(token: str, p_in: SubmitIn, db: Session = Depends(get_db)):
    p = _by_token(db, token)
    # Idempotent retry: if a previous attempt already committed the submission
    # (e.g. the response was lost to a network hiccup), just acknowledge it so
    # the vendor sees success instead of an error on a second tap. Only forms an
    # admin has already actioned (approved/rejected) are refused.
    if p.status in ("approved", "rejected"):
        raise HTTPException(400, "This registration has already been processed.")
    if p.status == "submitted":
        return {"ok": True, "ref": p.ref, "onedrive": bool(p.onedrive_url), "already": True}
    if p.status not in ("link_sent",):
        raise HTTPException(400, "This form has already been submitted.")
    d = p_in.data or {}
    p.party_type = (d.get("party_type") or "")[:20]
    p.party_name = (d.get("partyname") or "")[:200]
    p.display_name = (d.get("display_name") or "")[:200]
    p.gstin = (d.get("gstin") or "")[:20]
    p.city = (d.get("billing_city") or "")[:120]
    p.state = (d.get("billing_state") or "")[:120]
    p.email = (d.get("email") or "")[:160]
    contacts = d.get("contacts") or []
    if contacts:
        p.contact_number = ((contacts[0].get("pcontactcode") or "") + " "
                            + (contacts[0].get("pcontact") or "")).strip()[:60]
    p.data = d
    p.status = "submitted"
    p.submitted_at = datetime.datetime.utcnow()

    pdf, fname = _build_and_store_pdf(db, p)
    db.commit()

    # OneDrive upload is best-effort and MUST NOT stall the HTTP response:
    # the submission + PDF are already committed above, so even if Microsoft
    # Graph is slow we return promptly (Vercel kills the function near ~10s,
    # which the browser would otherwise see as "Failed to fetch"). We run the
    # upload with a hard time cap; anything that doesn't land in time is picked
    # up later by the admin "Sync to OneDrive" action.
    onedrive_ok = False
    if pdf is not None and fname:
        onedrive_ok = _try_onedrive_upload(db, p, pdf, fname, cap_seconds=6.0)

    return {"ok": True, "ref": p.ref, "onedrive": onedrive_ok}


def _build_and_store_pdf(db: Session, p):
    """(Re)build the combined 'Full form' PDF from p.data + stored docs and
    store it on p.pdf_content / p.pdf_filename. Returns (pdf_bytes, filename)
    or (None, None) on failure. Does not commit. party_type is read from
    p.data, so callers that change the type must update p.data first."""
    d = p.data or {}
    docs = db.query(PartyMasterDoc).filter(PartyMasterDoc.party_id == p.id).all()
    doclist = [{"kind": x.kind, "filename": x.filename} for x in docs]
    try:
        from ..services.party_master_pdf import build_party_full_pdf, build_party_master_pdf
        form_pdf = build_party_master_pdf(p.ref, d, doclist)
        # Combined "Full form" (form + attachments in order) — the ERP attachment.
        try:
            pdf = build_party_full_pdf(form_pdf, [
                {"kind": x.kind, "filename": x.filename, "mime_type": x.mime_type,
                 "content": x.content} for x in docs])
        except Exception as e:
            print(f"[party] PDF merge failed, using form only: {e}")
            pdf = form_pdf
        safe = re.sub(r"[^A-Za-z0-9._-]+", "_", (p.party_name or "party")).strip("_")[:60] or "party"
        fname = f"{p.ref}_{safe}.pdf"
        p.pdf_content = pdf
        p.pdf_filename = fname
        return pdf, fname
    except Exception as e:
        print(f"[party] PDF generation failed: {e}")
        return None, None


def _try_onedrive_upload(db: Session, p, pdf: bytes, fname: str, cap_seconds: float = 6.0) -> bool:
    """Upload the PDF to OneDrive without ever blocking the caller past the cap.

    The Graph call runs in a worker thread; if it doesn't finish within
    cap_seconds we give up and leave onedrive_url empty (the orphaned thread
    may still finish the PUT, but we don't touch the DB from it). Returns True
    only when the URL was recorded. Never raises.
    """
    import concurrent.futures

    def _do():
        from ..services import onedrive
        return onedrive.upload_to_path(
            pdf, f"{ONEDRIVE_FOLDER}/{fname}", "application/pdf", timeout=max(cap_seconds, 2.0))

    try:
        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as ex:
            info = ex.submit(_do).result(timeout=cap_seconds)
        p.onedrive_path = f"{ONEDRIVE_FOLDER}/{fname}"
        p.onedrive_url = (info or {}).get("webUrl")
        db.commit()
        return True
    except concurrent.futures.TimeoutError:
        print(f"[party] OneDrive upload exceeded {cap_seconds}s cap for {fname} — deferred to admin sync")
        return False
    except Exception as e:
        print(f"[party] OneDrive upload failed: {e}")
        return False


# ============================= ADMIN =============================

def _iso(dt):
    return dt.isoformat() if dt else None


@router.get("", response_class=HTMLResponse)
def admin_page(request: Request, user: Employee = Depends(get_current_user)):
    _ensure()
    return templates.TemplateResponse(request, "party_master_admin.html", {"user": user})


@router.get("/api/meta")
def admin_meta(user: Employee = Depends(get_current_user)):
    return {"public_link": f"{PUBLIC_BASE}/party/form", "statuses": STATUSES,
            "status_label": STATUS_LABEL, "onedrive_folder": ONEDRIVE_FOLDER}


@router.get("/api/list")
def admin_list(tab: str = "all", q: str = "",
               user: Employee = Depends(get_current_user), db: Session = Depends(get_db)):
    _ensure()
    try:
        rows = db.query(PartyMaster).order_by(PartyMaster.id.desc()).all()
    except Exception:
        db.rollback()
        rows = []
    counts = {s: 0 for s in STATUSES}
    for r in rows:
        counts[r.status] = counts.get(r.status, 0) + 1
    out = []
    ql = q.lower().strip()
    for r in rows:
        if tab != "all" and r.status != tab:
            continue
        if ql and ql not in " ".join(filter(None, [r.party_name, r.ref, r.gstin, r.city])).lower():
            continue
        out.append({"id": r.id, "ref": r.ref, "party_type": r.party_type,
                    "party_name": r.party_name or r.display_name, "gstin": r.gstin,
                    "city": r.city, "state": r.state, "status": r.status,
                    "status_label": STATUS_LABEL.get(r.status, r.status),
                    "submitted_at": _iso(r.submitted_at), "has_pdf": bool(r.pdf_content),
                    "onedrive_url": r.onedrive_url})
    return {"rows": out, "counts": counts, "submitted": counts.get("submitted", 0)}


@router.get("/api/form/{pid}")
def admin_detail(pid: int, user: Employee = Depends(get_current_user), db: Session = Depends(get_db)):
    p = db.query(PartyMaster).filter(PartyMaster.id == pid).first()
    if not p:
        raise HTTPException(404, "Not found")
    docs = db.query(PartyMasterDoc).filter(PartyMasterDoc.party_id == p.id).all()
    return {"id": p.id, "ref": p.ref, "status": p.status, "party_type": p.party_type,
            "party_name": p.party_name, "display_name": p.display_name, "gstin": p.gstin,
            "city": p.city, "state": p.state, "email": p.email, "contact_number": p.contact_number,
            "submitted_at": _iso(p.submitted_at), "remarks": p.remarks, "reviewed_by": p.reviewed_by,
            "onedrive_url": p.onedrive_url, "has_pdf": bool(p.pdf_content),
            "data": p.data or {},
            "docs": [{"id": d.id, "kind": d.kind, "filename": d.filename,
                      "size_bytes": d.size_bytes} for d in docs]}


@router.get("/api/pdf/{pid}")
def admin_pdf(pid: int, download: int = 0, user: Employee = Depends(get_current_user),
              db: Session = Depends(get_db)):
    p = db.query(PartyMaster).filter(PartyMaster.id == pid).first()
    if not p or not p.pdf_content:
        raise HTTPException(404, "No PDF")
    disp = "attachment" if download else "inline"
    fn = p.pdf_filename or f"{p.ref}.pdf"
    return Response(content=p.pdf_content, media_type="application/pdf",
                    headers={"Content-Disposition": f'{disp}; filename="{fn}"'})


@router.get("/api/doc/{doc_id}")
def admin_doc(doc_id: int, download: int = 0, user: Employee = Depends(get_current_user),
              db: Session = Depends(get_db)):
    d = db.query(PartyMasterDoc).filter(PartyMasterDoc.id == doc_id).first()
    if not d:
        raise HTTPException(404, "Not found")
    disp = "attachment" if download else "inline"
    return Response(content=d.content, media_type=d.mime_type or "application/octet-stream",
                    headers={"Content-Disposition": f'{disp}; filename="{d.filename}"'})


@router.post("/api/{pid}/status")
def admin_status(pid: int, payload: dict, user: Employee = Depends(get_current_user),
                 db: Session = Depends(get_db)):
    p = db.query(PartyMaster).filter(PartyMaster.id == pid).first()
    if not p:
        raise HTTPException(404, "Not found")
    st = (payload or {}).get("status")
    if st not in STATUSES:
        raise HTTPException(400, "Bad status")
    p.status = st
    p.reviewed_by = user.name
    if "remarks" in (payload or {}):
        p.remarks = payload.get("remarks")
    db.commit()
    return {"ok": True}


@router.post("/api/{pid}/party-type")
def admin_set_party_type(pid: int, payload: dict, user: Employee = Depends(get_current_user),
                         db: Session = Depends(get_db)):
    """Correct a submission's party type (customer <-> vendor), regenerate the
    stored PDF so the sheet reads correctly, and re-sync it to OneDrive.
    For parties that filled the wrong type on the public form."""
    p = db.query(PartyMaster).filter(PartyMaster.id == pid).first()
    if not p:
        raise HTTPException(404, "Not found")
    pt = ((payload or {}).get("party_type") or "").strip().lower()
    if pt not in ("customer", "vendor"):
        raise HTTPException(400, "party_type must be 'customer' or 'vendor'")
    d = dict(p.data or {})
    d["party_type"] = pt
    if pt == "customer":
        d.pop("vendor_type", None)   # vendor-only field no longer applies
    p.data = d
    p.party_type = pt
    # Rebuild the combined PDF from the corrected data + stored attachments.
    pdf, fname = _build_and_store_pdf(db, p)
    db.commit()
    # Re-upload to OneDrive (overwrites the same path). Blocking is fine here —
    # an admin is waiting and this isn't on the vendor's submit path.
    onedrive_ok = False
    if pdf and fname:
        try:
            from ..services import onedrive
            info = onedrive.upload_to_path(pdf, f"{ONEDRIVE_FOLDER}/{fname}", "application/pdf")
            p.onedrive_path = f"{ONEDRIVE_FOLDER}/{fname}"
            p.onedrive_url = (info or {}).get("webUrl")
            db.commit()
            onedrive_ok = True
        except Exception as e:
            print(f"[party] OneDrive re-upload after type change failed: {e}")
    return {"ok": True, "party_type": pt, "pdf": bool(pdf), "onedrive": onedrive_ok}


@router.post("/api/{pid}/delete")
def admin_delete(pid: int, user: Employee = Depends(get_current_user), db: Session = Depends(get_db)):
    db.query(PartyMasterDoc).filter(PartyMasterDoc.party_id == pid).delete()
    db.query(PartyMaster).filter(PartyMaster.id == pid).delete()
    db.commit()
    return {"ok": True}


@router.post("/api/{pid}/sync-onedrive")
def admin_sync_onedrive(pid: int, user: Employee = Depends(get_current_user),
                        db: Session = Depends(get_db)):
    """Retry the OneDrive upload for a submitted form whose PDF didn't land
    (e.g. a slow upload that was deferred during submit). Blocking is fine here
    — an admin is waiting and this route isn't on the vendor's submit path."""
    p = db.query(PartyMaster).filter(PartyMaster.id == pid).first()
    if not p:
        raise HTTPException(404, "Not found")
    if not p.pdf_content or not p.pdf_filename:
        raise HTTPException(400, "No PDF to sync. Form may not be submitted yet.")
    try:
        from ..services import onedrive
        info = onedrive.upload_to_path(
            p.pdf_content, f"{ONEDRIVE_FOLDER}/{p.pdf_filename}", "application/pdf")
        p.onedrive_path = f"{ONEDRIVE_FOLDER}/{p.pdf_filename}"
        p.onedrive_url = (info or {}).get("webUrl")
        db.commit()
        return {"ok": True, "onedrive_url": p.onedrive_url}
    except Exception as e:
        raise HTTPException(502, f"OneDrive upload failed: {e}")


@router.get("/qr.png")
def party_qr(download: int = 0, user: Employee = Depends(get_current_user)):
    data = _branded_qr_png(f"{PUBLIC_BASE}/party/form")
    disp = "attachment" if download else "inline"
    return Response(content=data, media_type="image/png",
                    headers={"Content-Disposition": f'{disp}; filename="metfraa-party-master-qr.png"'})


# Root-level public twin (same QR), kept outside the auth so it can be embedded.
public_router = APIRouter(tags=["party-master"])


@public_router.get("/party-qr.png")
def party_qr_public(download: int = 0):
    data = _branded_qr_png(f"{PUBLIC_BASE}/party/form")
    disp = "attachment" if download else "inline"
    return Response(content=data, media_type="image/png",
                    headers={"Content-Disposition": f'{disp}; filename="metfraa-party-master-qr.png"',
                             "Cache-Control": "public, max-age=86400"})
