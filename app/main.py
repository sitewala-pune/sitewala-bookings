"""Sitewala Bookings - multi-tenant appointment booking for small businesses.

One service, many businesses. Each tenant has its own public booking page at
/b/{slug}, its own services, resources, opening hours and branding, and a
protected admin page at /admin/{slug}. All business time is Asia/Kolkata.
"""
from __future__ import annotations

import re
import secrets
from datetime import date, datetime, timedelta, timezone
from urllib.parse import quote

from contextlib import asynccontextmanager

from fastapi import BackgroundTasks, Depends, FastAPI, Form, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, Field
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session
from zoneinfo import ZoneInfo

from .config import settings
from .db import Base, SessionLocal, engine, get_session
from .mailer import send_email
from .models import Booking, Enquiry, Hours, Resource, Service, Tenant, now_utc
from .security import (
    admin_token_from_request, hash_token, rate_limit, set_admin_cookie, token_ok,
)
from .slots import as_utc, compute_slots, group_slots, hours_for, public_slots

IST = ZoneInfo("Asia/Kolkata")
WEEKDAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]

@asynccontextmanager
async def lifespan(_app: FastAPI):
    # Create tables on boot, but never refuse to start because the database is
    # briefly unreachable: /ping must stay answerable so the keep-alive can tell
    # a sleeping instance from a dead one, and Render can restart us cleanly.
    try:
        Base.metadata.create_all(engine)
    except Exception as exc:  # noqa: BLE001 - log and serve; data routes will error
        print(f"startup: could not reach the database yet: {type(exc).__name__}", flush=True)
    yield


app = FastAPI(title="Sitewala Bookings", version="0.1.0", docs_url=None, redoc_url=None, lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["GET", "POST"],
    allow_headers=["*"],
)

templates = Jinja2Templates(directory="app/templates")


# ---------------------------------------------------------------- helpers

def get_tenant(session: Session, slug: str) -> Tenant:
    tenant = session.scalar(select(Tenant).where(Tenant.slug == slug, Tenant.active.is_(True)))
    if not tenant:
        raise HTTPException(status_code=404, detail="Yeh business nahi mila.")
    return tenant


def norm_phone(raw: str) -> str:
    digits = re.sub(r"\D", "", raw or "")
    if len(digits) == 10:
        return "91" + digits
    if len(digits) == 11 and digits.startswith("0"):
        return "91" + digits[1:]
    if len(digits) == 12 and digits.startswith("91"):
        return digits
    if 10 <= len(digits) <= 15:
        return digits
    raise HTTPException(status_code=422, detail="Phone number theek nahi lag raha. 10 digit ka number bhejiye.")


def clean_text(value: str, field: str, min_len: int, max_len: int) -> str:
    out = re.sub(r"\s+", " ", (value or "").strip())
    if len(out) < min_len:
        raise HTTPException(status_code=422, detail=f"{field} chhota hai.")
    return out[:max_len]


def wa_link(phone: str, text: str) -> str:
    return f"https://wa.me/{re.sub(r'[^0-9]', '', phone)}?text={quote(text)}"


def fmt_when(dt: datetime) -> str:
    local = as_utc(dt).astimezone(IST)
    h = local.hour % 12 or 12
    ampm = "am" if local.hour < 12 else "pm"
    return f"{WEEKDAYS[local.weekday()]} {local.day} {local.strftime('%b')}, {h}:{local.minute:02d} {ampm}"


def brand_param(raw: str | None, limit: int) -> str:
    """Demo pages may pass their own business name so the booking page wears the same brand."""
    if not raw:
        return ""
    value = re.sub(r"[<>\x00-\x1f]", "", raw)
    value = re.sub(r"\s+", " ", value).strip()
    return value[:limit]


def money(paise: int | None) -> str:
    return f"₹{paise:,}" if paise else ""


def new_ref(session: Session, tenant: Tenant) -> str:
    for _ in range(12):
        ref = f"{tenant.ref_prefix or 'SW'}-{secrets.token_hex(2).upper()}"
        exists = session.scalar(select(func.count()).select_from(Booking).where(Booking.tenant_id == tenant.id, Booking.ref == ref))
        if not exists:
            return ref
    return f"{tenant.ref_prefix or 'SW'}-{secrets.token_hex(3).upper()}"


def require_admin(request: Request, slug: str, session: Session) -> Tenant:
    tenant = get_tenant(session, slug)
    rate_limit(request, f"adm:{slug}", 600, 3600)
    if not token_ok(admin_token_from_request(request, slug), tenant.admin_hash):
        raise HTTPException(status_code=401, detail="Admin token galat hai.")
    return tenant


# ---------------------------------------------------------------- schemas

class BookingIn(BaseModel):
    service_id: int
    brand: str = ""
    date: str = Field(..., description="YYYY-MM-DD")
    time: str = Field(..., description="HH:MM, 24h, Asia/Kolkata")
    name: str
    phone: str
    email: str = ""
    notes: str = ""


class EnquiryIn(BaseModel):
    name: str
    phone: str
    message: str = ""


class ServiceIn(BaseModel):
    id: int | None = None
    name: str
    note: str = ""
    duration_min: int = 30
    price_inr: int | None = None
    active: bool = True


class HourIn(BaseModel):
    weekday: int
    open: str = "10:00"
    close: str = "20:00"
    closed: bool = False


class SettingsIn(BaseModel):
    name: str | None = None
    tagline: str | None = None
    address: str | None = None
    phone: str | None = None
    email: str | None = None
    brand: str | None = None
    accent: str | None = None
    lead_minutes: int | None = None
    window_days: int | None = None
    slot_step: int | None = None


# ---------------------------------------------------------------- booking core

def create_booking(
    session: Session,
    tenant: Tenant,
    service: Service,
    day: date,
    time_str: str,
    name: str,
    phone: str,
    email: str,
    notes: str,
    source: str = "web",
    booked_as: str = "",
) -> Booking:
    """Validate against real availability, then take the first free resource.

    Two guards against double-booking: an advisory lock per resource on Postgres
    plus an overlap check inside the same transaction, and a partial unique index
    on (tenant, resource, starts_at) as the backstop.
    """
    slots = compute_slots(session, tenant, service, day)
    match = next((s for s in slots if s["t"] == time_str), None)
    if not match:
        raise HTTPException(status_code=409, detail="Yeh slot ab available nahi hai. Dusra slot chuniye.")

    start = datetime.fromisoformat(match["iso"])
    end = start + timedelta(minutes=service.duration_min)

    booking = None
    for resource_id in match["_free"]:
        if settings.is_postgres:
            session.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": int(resource_id)})
        clash = session.scalar(
            select(func.count())
            .select_from(Booking)
            .where(
                Booking.tenant_id == tenant.id,
                Booking.resource_id == resource_id,
                Booking.status == "booked",
                Booking.starts_at < end,
                Booking.ends_at > start,
            )
        )
        if clash:
            continue
        booking = Booking(
            tenant_id=tenant.id,
            service_id=service.id,
            resource_id=resource_id,
            starts_at=start,
            ends_at=end,
            name=name,
            phone=phone,
            email=email,
            notes=notes,
            ref=new_ref(session, tenant),
            booked_as=booked_as,
            status="booked",
            source=source,
        )
        session.add(booking)
        session.flush()
        break

    if booking is None:
        raise HTTPException(status_code=409, detail="Yeh slot abhi book ho gaya. Dusra slot chuniye.")
    return booking


def booking_payload(booking: Booking, tenant: Tenant, service: Service | None) -> dict:
    when = fmt_when(booking.starts_at)
    svc = service.name if service else "Appointment"
    shown_as = booking.booked_as or tenant.name
    customer_msg = (
        f"Namaste {booking.name.split()[0]}, aapki booking confirm hai.\n"
        f"{svc} - {when}\n{shown_as}"
        + (f", {tenant.address}" if tenant.address else "")
        + f"\nReference: {booking.ref}\nKuch badalna ho to is number par message kijiye."
    )
    owner_msg = (
        f"Nayi booking ({booking.source}): {booking.name} - {svc}\n"
        f"{when}\nPhone: +{booking.phone}\nRef: {booking.ref}"
        + (f"\nNote: {booking.notes}" if booking.notes else "")
    )
    return {
        "ref": booking.ref,
        "when": when,
        "starts_at": as_utc(booking.starts_at).isoformat(),
        "service": svc,
        "tenant": shown_as,
        "address": tenant.address or "",
        "whatsapp": {
            "owner": wa_link(tenant.phone, owner_msg) if tenant.phone else "",
            "customer": wa_link(booking.phone, customer_msg),
        },
        "email_ready": settings.email_ready,
    }


def send_booking_mail(booking_id: int) -> None:
    """Runs after the response. A failure here can never lose the booking."""
    session = SessionLocal()
    try:
        booking = session.get(Booking, booking_id)
        if not booking:
            return
        tenant = session.get(Tenant, booking.tenant_id)
        service = session.get(Service, booking.service_id) if booking.service_id else None
        if not settings.email_ready:
            booking.email_status = "skipped"
            session.commit()
            return
        status = "skipped"
        if booking.email:
            ok, _ = send_email(
                booking.email,
                f"Booking confirm - {tenant.name} ({booking.ref})",
                f"Namaste {booking.name},\n\nAapki booking confirm ho gayi hai.\n\n"
                f"Service: {service.name if service else 'Appointment'}\n"
                f"Kab: {fmt_when(booking.starts_at)}\n"
                f"Reference: {booking.ref}\n"
                f"Jagah: {tenant.name}{', ' + tenant.address if tenant.address else ''}\n\n"
                f"Kuch badalna ho to {tenant.phone} par WhatsApp kijiye.\n",
            )
            status = "sent" if ok else "failed"
        if tenant.email:
            ok, _ = send_email(
                tenant.email,
                f"Nayi booking: {booking.name} - {fmt_when(booking.starts_at)}",
                f"Service: {service.name if service else 'Appointment'}\n"
                f"Customer: {booking.name}\nPhone: +{booking.phone}\n"
                f"Kab: {fmt_when(booking.starts_at)}\nRef: {booking.ref}\n"
                f"Note: {booking.notes or '-'}\n",
            )
            if ok:
                status = "sent"
        booking.email_status = status
        session.commit()
    except Exception:
        session.rollback()
    finally:
        session.close()


# ---------------------------------------------------------------- public pages

@app.get("/ping")
def ping():
    """Cheapest liveness probe: no database, no auth, no side effects.

    The keep-alive workflow pings this every 10 minutes so the free Render
    instance does not sleep. It deliberately does not touch Postgres, so it
    cannot wake the database and burn its compute allowance.
    """
    return {"ok": True, "service": "sitewala-bookings"}


@app.get("/healthz")
def healthz(session: Session = Depends(get_session)):
    session.execute(select(1))
    return {"ok": True, "db": True, "email": settings.email_ready}


@app.get("/", response_class=HTMLResponse)
def home(session: Session = Depends(get_session)):
    tenants = session.scalars(select(Tenant).where(Tenant.active.is_(True)).order_by(Tenant.id)).all()
    items = "".join(
        f'<li><a href="/b/{t.slug}"><strong>{t.name}</strong></a>'
        f'<span>{t.tagline}</span></li>'
        for t in tenants
    )
    return HTMLResponse(
        "<!doctype html><html lang='en'><head><meta charset='utf-8'>"
        "<meta name='viewport' content='width=device-width,initial-scale=1'>"
        "<title>Sitewala Bookings</title><style>"
        "body{font-family:system-ui,-apple-system,'Segoe UI',sans-serif;margin:0;padding:32px 20px;"
        "background:#f6f8fb;color:#0f172a}h1{font-size:24px;margin:0 0 6px}p{color:#5b6478;margin:0 0 24px}"
        "ul{list-style:none;padding:0;margin:0;display:grid;gap:10px;max-width:560px}"
        "li{background:#fff;border:1px solid #e3e8f2;border-radius:14px;padding:14px 16px}"
        "li a{color:#1d4ed8;text-decoration:none}li span{display:block;color:#5b6478;font-size:14px;margin-top:2px}"
        "</style></head><body><h1>Sitewala Bookings</h1>"
        "<p>Multi-tenant appointment booking. Har business ka apna page.</p>"
        f"<ul>{items}</ul></body></html>"
    )


@app.get("/b/{slug}", response_class=HTMLResponse)
def booking_page(slug: str, request: Request, session: Session = Depends(get_session)):
    tenant = get_tenant(session, slug)
    brand_name = brand_param(request.query_params.get("n"), 60) or tenant.name
    area_param = brand_param(request.query_params.get("a"), 60)
    brand_area = area_param or tenant.address
    # A demo page's tagline names its own area, so drop ours when the area is overridden
    # unless the page passes its own tagline.
    brand_tagline = brand_param(request.query_params.get("t"), 100) or ("" if area_param else tenant.tagline)
    services = session.scalars(
        select(Service).where(Service.tenant_id == tenant.id, Service.active.is_(True)).order_by(Service.sort, Service.id)
    ).all()
    hours = hours_for(session, tenant.id)
    today = datetime.now(IST).date()
    days = []
    for i in range(14):
        d = today + timedelta(days=i)
        h = hours.get(d.weekday())
        days.append({"iso": d.isoformat(), "label": d.strftime("%a"), "num": d.day,
                     "open": bool(h and not h.closed)})
    hours_text = []
    for wd in range(7):
        h = hours.get(wd)
        if h and not h.closed:
            hours_text.append(f"{WEEKDAYS[wd]} {_hm(h.open_min)}-{_hm(h.close_min)}")
        else:
            hours_text.append(f"{WEEKDAYS[wd]} closed")
    return templates.TemplateResponse(
        request,
        "book.html",
        {
            "tenant": tenant,
            "brand_name": brand_name,
            "brand_area": brand_area,
            "brand_tagline": brand_tagline,
            "services": [{"id": s.id, "name": s.name, "note": s.note, "duration_min": s.duration_min,
                          "price": money(s.price_inr)} for s in services],
            "days": days,
            "hours_text": hours_text,
            "is_demo": tenant.is_demo,
        },
    )


def _hm(minutes: int) -> str:
    h, m = divmod(int(minutes), 60)
    ampm = "am" if h < 12 else "pm"
    return f"{h % 12 or 12}:{m:02d}{ampm}"


# ---------------------------------------------------------------- public API

@app.get("/api/{slug}")
def api_tenant(slug: str, session: Session = Depends(get_session)):
    tenant = get_tenant(session, slug)
    services = session.scalars(
        select(Service).where(Service.tenant_id == tenant.id, Service.active.is_(True)).order_by(Service.sort, Service.id)
    ).all()
    return {
        "slug": tenant.slug,
        "name": tenant.name,
        "tagline": tenant.tagline,
        "address": tenant.address,
        "brand": tenant.brand,
        "services": [
            {"id": s.id, "name": s.name, "note": s.note, "duration_min": s.duration_min, "price_inr": s.price_inr}
            for s in services
        ],
    }


@app.get("/api/{slug}/availability")
def api_availability(slug: str, request: Request, service_id: int = Query(...), date_str: str = Query(..., alias="date"), session: Session = Depends(get_session)):
    rate_limit(request, f"avail:{slug}", 240, 3600)
    tenant = get_tenant(session, slug)
    service = session.scalar(select(Service).where(Service.id == service_id, Service.tenant_id == tenant.id, Service.active.is_(True)))
    if not service:
        raise HTTPException(status_code=404, detail="Service nahi mila.")
    try:
        day = datetime.strptime(date_str, "%Y-%m-%d").date()
    except ValueError:
        raise HTTPException(status_code=422, detail="Date YYYY-MM-DD me bhejiye.")
    slots = compute_slots(session, tenant, service, day)
    return {
        "date": day.isoformat(),
        "service_id": service.id,
        "duration_min": service.duration_min,
        "groups": {k: public_slots(v) for k, v in group_slots(slots).items()},
        "count": len(slots),
    }


@app.post("/api/{slug}/bookings", status_code=201)
def api_book(slug: str, payload: BookingIn, request: Request, background: BackgroundTasks, session: Session = Depends(get_session)):
    rate_limit(request, f"book:{slug}", 12, 3600)
    tenant = get_tenant(session, slug)
    service = session.scalar(select(Service).where(Service.id == payload.service_id, Service.tenant_id == tenant.id, Service.active.is_(True)))
    if not service:
        raise HTTPException(status_code=404, detail="Service nahi mila.")
    try:
        day = datetime.strptime(payload.date, "%Y-%m-%d").date()
    except ValueError:
        raise HTTPException(status_code=422, detail="Date YYYY-MM-DD me bhejiye.")
    name = clean_text(payload.name, "Naam", 2, 80)
    phone = norm_phone(payload.phone)
    email = (payload.email or "").strip()
    if email and not re.match(r"^[^@\s]+@[^@\s]+\.[a-zA-Z]{2,}$", email):
        raise HTTPException(status_code=422, detail="Email theek nahi lag raha.")
    notes = clean_text(payload.notes, "Note", 0, 400) if payload.notes else ""

    try:
        booking = create_booking(
            session, tenant, service, day, payload.time, name, phone, email, notes,
            booked_as=brand_param(payload.brand, 60),
        )
        session.commit()
    except HTTPException:
        session.rollback()
        raise
    except Exception:
        session.rollback()
        raise HTTPException(status_code=409, detail="Yeh slot abhi book ho gaya. Dusra slot chuniye.")

    background.add_task(send_booking_mail, booking.id)
    return booking_payload(booking, tenant, service)


@app.post("/api/{slug}/enquiries", status_code=201)
def api_enquiry(slug: str, payload: EnquiryIn, request: Request, session: Session = Depends(get_session)):
    rate_limit(request, f"enq:{slug}", 10, 3600)
    tenant = get_tenant(session, slug)
    name = clean_text(payload.name, "Naam", 2, 80)
    phone = norm_phone(payload.phone)
    message = clean_text(payload.message, "Message", 0, 600) if payload.message else ""
    enquiry = Enquiry(tenant_id=tenant.id, name=name, phone=phone, message=message)
    session.add(enquiry)
    session.commit()

    owner_text = f"Enquiry: {name}\nPhone: +{phone}\n{message}\n(from {tenant.name} booking page)"
    if settings.email_ready and tenant.email:
        ok, _ = send_email(tenant.email, f"Nayi enquiry: {name}", owner_text)
        enquiry.email_status = "sent" if ok else "failed"
        session.commit()
    else:
        enquiry.email_status = "skipped"
        session.commit()

    return {
        "ok": True,
        "whatsapp": wa_link(tenant.phone, owner_text) if tenant.phone else "",
        "email_sent": enquiry.email_status == "sent",
    }


# ---------------------------------------------------------------- admin page

@app.get("/admin/{slug}", response_class=HTMLResponse)
def admin_page(slug: str, request: Request, session: Session = Depends(get_session)):
    tenant = get_tenant(session, slug)
    authed = token_ok(admin_token_from_request(request, slug), tenant.admin_hash)
    return templates.TemplateResponse(
        request,
        "admin.html",
        {"tenant": tenant, "authed": authed},
    )


@app.post("/admin/{slug}/session")
def admin_login(slug: str, request: Request, token: str = Form(...), session: Session = Depends(get_session)):
    tenant = get_tenant(session, slug)
    rate_limit(request, f"admlogin:{slug}", 20, 3600)
    if not token_ok(token, tenant.admin_hash):
        return RedirectResponse(url=f"/admin/{slug}?e=1", status_code=303)
    response = RedirectResponse(url=f"/admin/{slug}", status_code=303)
    set_admin_cookie(response, slug, token.strip())
    return response


@app.post("/admin/{slug}/logout")
def admin_logout(slug: str):
    response = RedirectResponse(url=f"/admin/{slug}", status_code=303)
    response.delete_cookie(f"adm_{slug}", path="/")
    return response


# ---------------------------------------------------------------- admin API

@app.get("/admin/{slug}/api/summary")
def admin_summary(slug: str, request: Request, session: Session = Depends(get_session)):
    tenant = require_admin(request, slug, session)
    now = datetime.now(timezone.utc)
    day_start = datetime.combine(now.astimezone(IST).date(), datetime.min.time(), tzinfo=IST)
    day_end = day_start + timedelta(days=1)
    today = session.scalar(select(func.count()).select_from(Booking).where(
        Booking.tenant_id == tenant.id, Booking.status == "booked",
        Booking.starts_at >= day_start, Booking.starts_at < day_end))
    upcoming = session.scalar(select(func.count()).select_from(Booking).where(
        Booking.tenant_id == tenant.id, Booking.status == "booked", Booking.starts_at >= day_end))
    new_enq = session.scalar(select(func.count()).select_from(Enquiry).where(
        Enquiry.tenant_id == tenant.id, Enquiry.status == "new"))
    return {"today": today, "upcoming": upcoming, "new_enquiries": new_enq,
            "email_ready": settings.email_ready, "tenant": tenant.name}


@app.get("/admin/{slug}/api/bookings")
def admin_bookings(slug: str, request: Request, scope: str = "today", session: Session = Depends(get_session)):
    tenant = require_admin(request, slug, session)
    now = datetime.now(timezone.utc)
    day_start = datetime.combine(now.astimezone(IST).date(), datetime.min.time(), tzinfo=IST)
    day_end = day_start + timedelta(days=1)
    q = select(Booking).where(Booking.tenant_id == tenant.id)
    if scope == "today":
        q = q.where(Booking.starts_at >= day_start, Booking.starts_at < day_end, Booking.status != "cancelled").order_by(Booking.starts_at)
    elif scope == "upcoming":
        q = q.where(Booking.starts_at >= day_end, Booking.status == "booked").order_by(Booking.starts_at)
    elif scope == "past":
        q = q.where(Booking.starts_at < day_start, Booking.status != "cancelled").order_by(Booking.starts_at.desc())
    else:
        q = q.where(Booking.status != "cancelled").order_by(Booking.starts_at.desc())
    rows = session.scalars(q.limit(200)).all()
    out = []
    for b in rows:
        service = session.get(Service, b.service_id) if b.service_id else None
        resource = session.get(Resource, b.resource_id) if b.resource_id else None
        out.append({
            "id": b.id, "ref": b.ref, "name": b.name, "phone": b.phone, "email": b.email,
            "notes": b.notes, "status": b.status, "source": b.source,
            "when": fmt_when(b.starts_at), "starts_at": as_utc(b.starts_at).isoformat(),
            "service": service.name if service else "", "staff": resource.name if resource else "",
            "booked_as": b.booked_as if b.booked_as and b.booked_as != tenant.name else "",
            "wa": wa_link(b.phone, f"Namaste {b.name.split()[0]}, {tenant.name} se - aapki appointment {fmt_when(b.starts_at)} par hai. Ref {b.ref}."),
        })
    return {"bookings": out, "scope": scope}


@app.post("/admin/{slug}/api/bookings", status_code=201)
def admin_create_booking(slug: str, payload: BookingIn, request: Request, session: Session = Depends(get_session)):
    tenant = require_admin(request, slug, session)
    service = session.scalar(select(Service).where(Service.id == payload.service_id, Service.tenant_id == tenant.id))
    if not service:
        raise HTTPException(status_code=404, detail="Service nahi mila.")
    day = datetime.strptime(payload.date, "%Y-%m-%d").date()
    name = clean_text(payload.name, "Naam", 2, 80)
    phone = norm_phone(payload.phone)
    try:
        booking = create_booking(session, tenant, service, day, payload.time, name, phone,
                                 (payload.email or "").strip(), clean_text(payload.notes, "Note", 0, 400) if payload.notes else "",
                                 source="admin")
        session.commit()
    except HTTPException:
        session.rollback()
        raise
    return {"ok": True, "ref": booking.ref, "when": fmt_when(booking.starts_at)}


def _set_status(session: Session, tenant: Tenant, booking_id: int, status: str) -> Booking:
    booking = session.scalar(select(Booking).where(Booking.id == booking_id, Booking.tenant_id == tenant.id))
    if not booking:
        raise HTTPException(status_code=404, detail="Booking nahi mila.")
    booking.status = status
    booking.updated_at = now_utc()
    session.commit()
    return booking


@app.post("/admin/{slug}/api/bookings/{booking_id}/cancel")
def admin_cancel(slug: str, booking_id: int, request: Request, session: Session = Depends(get_session)):
    tenant = require_admin(request, slug, session)
    b = _set_status(session, tenant, booking_id, "cancelled")
    return {"ok": True, "id": b.id, "status": b.status}


@app.post("/admin/{slug}/api/bookings/{booking_id}/done")
def admin_done(slug: str, booking_id: int, request: Request, session: Session = Depends(get_session)):
    tenant = require_admin(request, slug, session)
    b = _set_status(session, tenant, booking_id, "done")
    return {"ok": True, "id": b.id, "status": b.status}


@app.get("/admin/{slug}/api/services")
def admin_services(slug: str, request: Request, session: Session = Depends(get_session)):
    tenant = require_admin(request, slug, session)
    rows = session.scalars(select(Service).where(Service.tenant_id == tenant.id).order_by(Service.sort, Service.id)).all()
    return {"services": [{"id": s.id, "name": s.name, "note": s.note, "duration_min": s.duration_min,
                          "price_inr": s.price_inr, "active": s.active} for s in rows]}


@app.put("/admin/{slug}/api/services")
def admin_services_put(slug: str, items: list[ServiceIn], request: Request, session: Session = Depends(get_session)):
    tenant = require_admin(request, slug, session)
    existing = {s.id: s for s in session.scalars(select(Service).where(Service.tenant_id == tenant.id)).all()}
    seen = set()
    for sort, item in enumerate(items):
        name = clean_text(item.name, "Service ka naam", 2, 120)
        duration = max(5, min(600, item.duration_min))
        if item.id and item.id in existing:
            s = existing[item.id]
            s.name, s.note, s.duration_min, s.price_inr, s.active, s.sort = name, item.note[:200], duration, item.price_inr, item.active, sort
            seen.add(s.id)
        else:
            s = Service(tenant_id=tenant.id, name=name, note=item.note[:200], duration_min=duration,
                        price_inr=item.price_inr, active=item.active, sort=sort)
            session.add(s)
    for sid, s in existing.items():
        if sid not in seen:
            s.active = False
    session.commit()
    return {"ok": True, "count": len(items)}


@app.get("/admin/{slug}/api/hours")
def admin_hours(slug: str, request: Request, session: Session = Depends(get_session)):
    tenant = require_admin(request, slug, session)
    hm = hours_for(session, tenant.id)
    out = []
    for wd in range(7):
        h = hm.get(wd)
        out.append({"weekday": wd, "label": WEEKDAYS[wd],
                    "open": _hm24(h.open_min) if h else "10:00",
                    "close": _hm24(h.close_min) if h else "20:00",
                    "closed": bool(h.closed) if h else True})
    return {"hours": out}


def _hm24(minutes: int) -> str:
    h, m = divmod(int(minutes), 60)
    return f"{h:02d}:{m:02d}"


@app.put("/admin/{slug}/api/hours")
def admin_hours_put(slug: str, items: list[HourIn], request: Request, session: Session = Depends(get_session)):
    tenant = require_admin(request, slug, session)
    hm = hours_for(session, tenant.id)
    for item in items:
        if not 0 <= item.weekday <= 6:
            continue
        try:
            oh, om = [int(x) for x in item.open.split(":")]
            ch, cm = [int(x) for x in item.close.split(":")]
        except Exception:
            raise HTTPException(status_code=422, detail="Time HH:MM me bhejiye.")
        open_min, close_min = oh * 60 + om, ch * 60 + cm
        if not item.closed and close_min <= open_min:
            raise HTTPException(status_code=422, detail=f"{WEEKDAYS[item.weekday]} ka closing time opening ke baad hona chahiye.")
        row = hm.get(item.weekday)
        if not row:
            row = Hours(tenant_id=tenant.id, weekday=item.weekday)
            session.add(row)
        row.open_min, row.close_min, row.closed = open_min, close_min, item.closed
    session.commit()
    return {"ok": True}


@app.get("/admin/{slug}/api/enquiries")
def admin_enquiries(slug: str, request: Request, session: Session = Depends(get_session)):
    tenant = require_admin(request, slug, session)
    rows = session.scalars(select(Enquiry).where(Enquiry.tenant_id == tenant.id).order_by(Enquiry.created_at.desc()).limit(100)).all()
    return {"enquiries": [{"id": e.id, "name": e.name, "phone": e.phone, "message": e.message,
                           "status": e.status, "created": as_utc(e.created_at).astimezone(IST).strftime("%d %b %H:%M"),
                           "wa": wa_link(e.phone, f"Namaste {e.name.split()[0]}, {tenant.name} se - aapki enquiry mili hai.")} for e in rows]}


@app.post("/admin/{slug}/api/enquiries/{enquiry_id}/close")
def admin_enquiry_close(slug: str, enquiry_id: int, request: Request, session: Session = Depends(get_session)):
    tenant = require_admin(request, slug, session)
    e = session.scalar(select(Enquiry).where(Enquiry.id == enquiry_id, Enquiry.tenant_id == tenant.id))
    if not e:
        raise HTTPException(status_code=404, detail="Enquiry nahi mila.")
    e.status = "closed"
    session.commit()
    return {"ok": True}


@app.get("/admin/{slug}/api/settings")
def admin_settings(slug: str, request: Request, session: Session = Depends(get_session)):
    tenant = require_admin(request, slug, session)
    return {"settings": {"name": tenant.name, "tagline": tenant.tagline, "address": tenant.address,
                         "phone": tenant.phone, "email": tenant.email, "brand": tenant.brand,
                         "accent": tenant.accent, "lead_minutes": tenant.lead_minutes,
                         "window_days": tenant.window_days, "slot_step": tenant.slot_step}}


@app.put("/admin/{slug}/api/settings")
def admin_settings_put(slug: str, payload: SettingsIn, request: Request, session: Session = Depends(get_session)):
    tenant = require_admin(request, slug, session)
    if payload.name is not None:
        tenant.name = clean_text(payload.name, "Naam", 2, 120)
    if payload.tagline is not None:
        tenant.tagline = payload.tagline.strip()[:200]
    if payload.address is not None:
        tenant.address = payload.address.strip()[:200]
    if payload.phone is not None:
        tenant.phone = norm_phone(payload.phone) if payload.phone.strip() else ""
    if payload.email is not None:
        tenant.email = payload.email.strip()[:160]
    if payload.brand and re.match(r"^#[0-9a-fA-F]{6}$", payload.brand):
        tenant.brand = payload.brand
    if payload.accent and re.match(r"^#[0-9a-fA-F]{6}$", payload.accent):
        tenant.accent = payload.accent
    if payload.lead_minutes is not None:
        tenant.lead_minutes = max(0, min(10080, payload.lead_minutes))
    if payload.window_days is not None:
        tenant.window_days = max(1, min(120, payload.window_days))
    if payload.slot_step is not None:
        tenant.slot_step = max(5, min(120, payload.slot_step))
    session.commit()
    return {"ok": True}
