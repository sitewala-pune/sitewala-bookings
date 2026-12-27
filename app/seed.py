"""Seed the sample tenants. Idempotent: existing slugs are left alone.

    python -m app.seed

Admin tokens come from ADMIN_TOKEN_<SLUG> env vars when set, otherwise they are
generated and written to .secrets.json (gitignored) so they can be handed over.
"""
from __future__ import annotations

import json
import os

from sqlalchemy import select

from .db import Base, SessionLocal, engine
from .models import Hours, Resource, Service, Tenant
from .security import hash_token, new_token

TENANTS = [
    {
        "slug": "smilecraft",
        "name": "Smilecraft Dental",
        "tagline": "Implants, aligners and painless root canals in Kothrud",
        "category": "dental",
        "address": "Kothrud, Pune",
        "phone": "918878430001",
        "brand": "#1d4ed8",
        "accent": "#0ea5e9",
        "ref_prefix": "SD",
        "slot_step": 15,
        "lead_minutes": 120,
        "window_days": 30,
        "resources": ["Dr. Anjali Deshpande", "Dr. Rohan Kulkarni", "Dr. Sneha Patil"],
        "services": [
            ("Consultation + X-ray", "20 minute check-up, X-ray included", 20, 300),
            ("Scaling & polishing", "Ultrasonic cleaning, 30 minutes", 30, 1200),
            ("Root canal (single sitting)", "Rotary, single sitting", 60, 3500),
            ("Zirconia crown", "Digital scan, fitted crown", 45, 6500),
            ("Teeth whitening", "In-clinic, 45 minutes", 45, 4500),
            ("Kids' dentistry", "Fluoride, sealants, habit correction", 30, 800),
            ("Emergency same-day", "Pain or swelling, same day slot", 20, 500),
        ],
        "hours": {0: (600, 1200), 1: (600, 1200), 2: (600, 1200), 3: (600, 1200),
                  4: (600, 1200), 5: (600, 1200), 6: (600, 780)},
    },
    {
        "slug": "ironoak",
        "name": "Iron & Oak Fitness",
        "tagline": "Strength floor, group classes and personal training in Baner",
        "category": "gym",
        "address": "Baner, Pune",
        "phone": "918878430001",
        "brand": "#c2410c",
        "accent": "#f59e0b",
        "ref_prefix": "IO",
        "slot_step": 30,
        "lead_minutes": 60,
        "window_days": 21,
        "resources": ["Trainer - Rahul", "Trainer - Sneha"],
        "services": [
            ("Gym trial session", "Floor tour plus one workout", 45, 0),
            ("Personal training 1:1", "One hour with a trainer", 60, 800),
            ("Body composition test", "InBody scan and plan", 20, 200),
            ("Group strength class", "Small batch, max 8", 45, 300),
        ],
        "hours": {0: (360, 1260), 1: (360, 1260), 2: (360, 1260), 3: (360, 1260),
                  4: (360, 1260), 5: (360, 1260), 6: (420, 720)},
    },
    {
        "slug": "glowroom",
        "name": "Glow Room Salon",
        "tagline": "Hair, skin and bridal in Viman Nagar",
        "category": "salon",
        "address": "Viman Nagar, Pune",
        "phone": "918878430001",
        "brand": "#be185d",
        "accent": "#f472b6",
        "ref_prefix": "GR",
        "slot_step": 15,
        "lead_minutes": 120,
        "window_days": 30,
        "resources": ["Stylist - Meera", "Stylist - Farhan"],
        "services": [
            ("Haircut & styling", "Cut, wash, blow dry", 45, 500),
            ("Hair colour", "Global colour, ammonia free", 90, 2500),
            ("Facial", "Clean-up and hydration", 60, 1200),
            ("Bridal trial", "Makeup and hair trial", 90, 3000),
        ],
        "hours": {0: None, 1: (600, 1200), 2: (600, 1200), 3: (600, 1200),
                  4: (600, 1200), 5: (600, 1200), 6: (600, 1200)},
    },
    {
        "slug": "spice-table",
        "name": "Spice Table",
        "tagline": "Thali, tandoor and family dining on FC Road",
        "category": "restaurant",
        "address": "FC Road, Pune",
        "phone": "918878430001",
        "brand": "#b45309",
        "accent": "#f59e0b",
        "ref_prefix": "SP",
        "slot_step": 30,
        "lead_minutes": 60,
        "window_days": 14,
        "resources": ["Table 1", "Table 2", "Table 3", "Table 4", "Table 5", "Table 6"],
        "services": [
            ("Table for 2", "90 minutes at the table", 90, 0),
            ("Table for 4", "90 minutes at the table", 90, 0),
            ("Table for 6", "Two hours, family table", 120, 0),
            ("Birthday table", "Cake cutting and decoration", 120, 0),
        ],
        "hours": {d: (720, 1380) for d in range(7)},
    },
    {
        "slug": "aarambh",
        "name": "Aarambh Classes",
        "tagline": "Class 10-12 science, small batches in Kothrud",
        "category": "coaching",
        "address": "Kothrud, Pune",
        "phone": "918878430001",
        "brand": "#0f766e",
        "accent": "#22d3ee",
        "ref_prefix": "AA",
        "slot_step": 30,
        "lead_minutes": 180,
        "window_days": 30,
        "resources": ["Batch A", "Batch B"],
        "services": [
            ("Free demo class", "Sit in a live batch", 45, 0),
            ("Admission counselling", "Fees, batch and syllabus", 20, 0),
            ("Test series slot", "Full length mock test", 120, 200),
        ],
        "hours": {0: (900, 1260), 1: (900, 1260), 2: (900, 1260), 3: (900, 1260),
                  4: (900, 1260), 5: (900, 1260), 6: (600, 840)},
    },
    {
        "slug": "movewell",
        "name": "MoveWell Physio",
        "tagline": "Back pain, knee rehab and sports recovery in Kothrud",
        "category": "physio",
        "address": "Kothrud, Pune",
        "phone": "918878430001",
        "brand": "#7c5cff",
        "accent": "#22d3ee",
        "ref_prefix": "MW",
        "slot_step": 15,
        "lead_minutes": 120,
        "window_days": 30,
        "resources": ["Dr. Nikhil Jadhav", "Dr. Prajakta More", "Dr. Imran Shaikh"],
        "services": [
            ("Assessment + treatment plan", "45 minute first visit, written home programme", 45, 500),
            ("Back & neck pain session", "Manual therapy, IFT, exercises", 45, 700),
            ("Knee & joint rehab", "Post-injury and post-surgery protocols", 45, 700),
            ("Sports injury rehab", "Return-to-play testing and taping", 60, 900),
            ("Posture & desk pain", "For people sitting nine hours a day", 45, 700),
            ("Home physiotherapy visit", "Therapist comes to you, same therapist every visit", 60, 1200),
        ],
        "hours": {0: (480, 1200), 1: (480, 1200), 2: (480, 1200), 3: (480, 1200),
                  4: (480, 1200), 5: (480, 1200), 6: (540, 780)},
    },
]


def main() -> None:
    Base.metadata.create_all(engine)
    session = SessionLocal()
    out: dict[str, str] = {}
    try:
        for spec in TENANTS:
            existing = session.scalar(select(Tenant).where(Tenant.slug == spec["slug"]))
            if existing:
                out[spec["slug"]] = "(exists - token unchanged)"
                continue
            env_key = "ADMIN_TOKEN_" + spec["slug"].upper().replace("-", "_")
            token = os.getenv(env_key) or new_token(spec["ref_prefix"].lower())
            tenant = Tenant(
                slug=spec["slug"], name=spec["name"], tagline=spec["tagline"],
                category=spec["category"], address=spec["address"], phone=spec["phone"],
                email=os.getenv("TENANT_EMAIL_" + spec["slug"].upper().replace("-", "_"), ""),
                brand=spec["brand"], accent=spec["accent"], ref_prefix=spec["ref_prefix"],
                slot_step=spec["slot_step"], lead_minutes=spec["lead_minutes"],
                window_days=spec["window_days"], admin_hash=hash_token(token), is_demo=True,
            )
            session.add(tenant)
            session.flush()
            for i, name in enumerate(spec["resources"]):
                session.add(Resource(tenant_id=tenant.id, name=name, sort=i))
            for i, (name, note, duration, price) in enumerate(spec["services"]):
                session.add(Service(tenant_id=tenant.id, name=name, note=note, duration_min=duration,
                                    price_inr=price or None, sort=i))
            for wd in range(7):
                window = spec["hours"].get(wd)
                if window is None:
                    session.add(Hours(tenant_id=tenant.id, weekday=wd, open_min=600, close_min=1200, closed=True))
                else:
                    session.add(Hours(tenant_id=tenant.id, weekday=wd, open_min=window[0], close_min=window[1], closed=False))
            out[spec["slug"]] = token
        session.commit()
    finally:
        session.close()

    if any(v and not v.startswith("(") for v in out.values()):
        with open(".secrets.json", "w") as fh:
            json.dump({"admin_tokens": {k: v for k, v in out.items() if not v.startswith("(")}}, fh, indent=2)
    print(json.dumps(out, indent=2))


if __name__ == "__main__":
    main()
