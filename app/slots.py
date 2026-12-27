"""Availability and slot rules. All business time is Asia/Kolkata; storage is UTC."""
from collections import defaultdict
from datetime import date, datetime, time as dtime, timedelta, timezone
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from .models import Booking, Hours, Resource, Service, Tenant

IST = ZoneInfo("Asia/Kolkata")


def as_utc(dt: datetime) -> datetime:
    """SQLite hands back naive datetimes; Postgres aware ones. Normalise to UTC."""
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def ist_day_start(day: date) -> datetime:
    return datetime.combine(day, dtime(0, 0), tzinfo=IST)


def hours_for(session: Session, tenant_id: int) -> dict[int, Hours]:
    rows = session.scalars(select(Hours).where(Hours.tenant_id == tenant_id)).all()
    return {h.weekday: h for h in rows}


def active_resources(session: Session, tenant_id: int) -> list[Resource]:
    return list(
        session.scalars(
            select(Resource).where(Resource.tenant_id == tenant_id, Resource.active.is_(True)).order_by(Resource.sort, Resource.id)
        ).all()
    )


def compute_slots(
    session: Session,
    tenant: Tenant,
    service: Service,
    day: date,
    now: datetime | None = None,
) -> list[dict]:
    """Every bookable start on `day` for `service`, with the free resource ids behind it."""
    now = as_utc(now or datetime.now(timezone.utc))
    hours = hours_for(session, tenant.id).get(day.weekday())
    if hours is None or hours.closed or hours.close_min <= hours.open_min:
        return []

    resources = active_resources(session, tenant.id)
    if not resources:
        return []

    day_start = ist_day_start(day)
    day_end = day_start + timedelta(days=1)

    rows = session.scalars(
        select(Booking).where(
            Booking.tenant_id == tenant.id,
            Booking.status == "booked",
            Booking.starts_at < day_end,
            Booking.ends_at > day_start,
        )
    ).all()
    busy: dict[int, list[tuple[datetime, datetime]]] = defaultdict(list)
    for b in rows:
        busy[b.resource_id].append((as_utc(b.starts_at), as_utc(b.ends_at)))

    earliest = now + timedelta(minutes=max(0, tenant.lead_minutes or 0))
    latest = now + timedelta(days=max(1, tenant.window_days or 1))
    step = max(5, tenant.slot_step or 15)
    duration = max(5, service.duration_min or 30)

    out: list[dict] = []
    minute = hours.open_min
    while minute + duration <= hours.close_min:
        start = day_start + timedelta(minutes=minute)
        end = start + timedelta(minutes=duration)
        if earliest <= start <= latest:
            free = [
                r.id
                for r in resources
                if not any(bs < end and be > start for bs, be in busy.get(r.id, []))
            ]
            if free:
                out.append(
                    {
                        "iso": start.astimezone(timezone.utc).isoformat(),
                        "t": start.strftime("%H:%M"),
                        "label": _label(start),
                        "left": len(free),
                        "_free": free,
                    }
                )
        minute += step
    return out


def _label(dt: datetime) -> str:
    h = dt.hour % 12 or 12
    return f"{h}:{dt.minute:02d} {'am' if dt.hour < 12 else 'pm'}"


def public_slots(slots: list[dict]) -> list[dict]:
    return [{k: v for k, v in s.items() if not k.startswith("_")} for s in slots]


def group_slots(slots: list[dict]) -> dict[str, list[dict]]:
    """Morning / afternoon / evening, which is how people actually pick a slot."""
    groups: dict[str, list[dict]] = {"morning": [], "afternoon": [], "evening": []}
    for s in slots:
        hour = int(s["t"].split(":")[0])
        key = "morning" if hour < 12 else ("afternoon" if hour < 17 else "evening")
        groups[key].append(s)
    return {k: v for k, v in groups.items() if v}
