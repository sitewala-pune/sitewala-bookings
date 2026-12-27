"""End-to-end smoke test against a running instance.

    BASE_URL=http://127.0.0.1:8000 ADMIN_TOKEN=... python scripts/smoke.py

Checks: availability, a real booking, capacity, the double-book guard, the admin
page, cancel, and the enquiry form.
"""
from __future__ import annotations

import json
import os
import sys
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import httpx

BASE = os.getenv("BASE_URL", "http://127.0.0.1:8000").rstrip("/")
SLUG = os.getenv("SLUG", "smilecraft")
IST = ZoneInfo("Asia/Kolkata")
fails: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    print(("PASS  " if ok else "FAIL  ") + name + (f"  [{detail}]" if detail else ""))
    if not ok:
        fails.append(name)


def token() -> str:
    if os.getenv("ADMIN_TOKEN"):
        return os.environ["ADMIN_TOKEN"]
    with open(".secrets.json") as fh:
        return json.load(fh)["admin_tokens"][SLUG]


def main() -> int:
    c = httpx.Client(base_url=BASE, timeout=30)

    r = c.get("/healthz")
    check("healthz", r.status_code == 200 and r.json().get("ok"), r.text[:80])

    r = c.get(f"/api/{SLUG}")
    check("tenant api", r.status_code == 200, r.text[:100])
    services = r.json()["services"]
    svc = services[2] if len(services) > 2 else services[0]

    r = c.get(f"/b/{SLUG}")
    check("booking page renders", r.status_code == 200 and "Kya chahiye" in r.text, str(r.status_code))

    # find a day with slots inside the booking window
    slot = None
    day = None
    for i in range(1, 8):
        d = (datetime.now(IST) + timedelta(days=i)).date().isoformat()
        r = c.get(f"/api/{SLUG}/availability", params={"service_id": svc["id"], "date": d})
        if r.status_code != 200:
            check("availability", False, r.text[:120])
            break
        groups = r.json()["groups"]
        flat = [s for g in groups.values() for s in g]
        if flat:
            slot, day = flat[len(flat) // 2], d
            break
    check("availability has slots", slot is not None, f"{day} {slot and slot['t']}")

    if slot:
        body = {"service_id": svc["id"], "date": day, "time": slot["t"],
                "name": "Rahul Sharma", "phone": "98765 43210", "email": "rahul@example.com",
                "notes": "Dard hai, evening chahiye"}
        r = c.post(f"/api/{SLUG}/bookings", json=body)
        check("booking created", r.status_code == 201, r.text[:200])
        first = r.json() if r.status_code == 201 else {}
        check("booking has ref", bool(first.get("ref")), first.get("ref", ""))

        # capacity: dental has 3 resources, so the 4th booking on the same slot must fail
        codes = []
        for _ in range(3):
            r2 = c.post(f"/api/{SLUG}/bookings", json={**body, "name": "Test Capacity"})
            codes.append(r2.status_code)
        check("capacity rule (3 more ok, 4th blocked)", codes == [201, 201, 409], str(codes))

        # bad slot
        r3 = c.post(f"/api/{SLUG}/bookings", json={**body, "time": "03:17"})
        check("invalid slot rejected", r3.status_code == 409, str(r3.status_code))

        # bad phone
        r4 = c.post(f"/api/{SLUG}/bookings", json={**body, "phone": "12"})
        check("bad phone rejected", r4.status_code == 422, str(r4.status_code))

        # admin
        r = c.post(f"/admin/{SLUG}/session", data={"token": token()}, follow_redirects=False)
        check("admin login", r.status_code == 303, str(r.status_code))
        r = c.get(f"/admin/{SLUG}/api/summary")
        check("admin summary", r.status_code == 200 and "today" in r.text, r.text[:120])
        r = c.get(f"/admin/{SLUG}/api/bookings", params={"scope": "upcoming"})
        found = r.status_code == 200 and any(b["ref"] == first.get("ref") for b in r.json()["bookings"])
        check("admin sees the booking", found, str(r.status_code))
        if found:
            bid = next(b["id"] for b in r.json()["bookings"] if b["ref"] == first["ref"])
            r = c.post(f"/admin/{SLUG}/api/bookings/{bid}/cancel")
            check("admin cancel", r.status_code == 200 and r.json()["status"] == "cancelled", r.text[:120])
        r = c.get(f"/admin/{SLUG}/api/services")
        check("admin services", r.status_code == 200 and len(r.json()["services"]) > 0)
        r = c.get(f"/admin/{SLUG}/api/hours")
        check("admin hours", r.status_code == 200 and len(r.json()["hours"]) == 7)
        r = c.get(f"/admin/{SLUG}/api/bookings")
        check("admin api without login blocked", httpx.get(f"{BASE}/admin/{SLUG}/api/bookings").status_code == 401)

    # enquiry
    r = c.post(f"/api/{SLUG}/enquiries", json={"name": "Priya", "phone": "9876500000", "message": "Root canal ka kitna time?"})
    check("enquiry accepted", r.status_code == 201, r.text[:120])

    print()
    print("FAILED: " + ", ".join(fails) if fails else "ALL CHECKS PASSED")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
