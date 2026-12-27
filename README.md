# Sitewala Bookings

Multi-tenant appointment booking for small businesses. One service, many tenants:
each business gets a public booking page at `/b/<slug>`, its own services, staff
(or tables, chairs, trainers), opening hours and branding, and a protected admin
page at `/admin/<slug>`.

Built for the websites Sitewala sells to Pune clinics, gyms, salons, restaurants
and coaching classes: the site is the shopfront, this is the reason to keep paying
every month.

Stack: FastAPI, SQLAlchemy 2, Postgres (Neon), served on Render. No paid services.

## What works in v1

- Public booking flow on a phone: service -> real slot -> name + phone -> reference.
  No account, no login, no app.
- Slot engine: opening hours per weekday, slot grid, service duration, lead time,
  booking window, capacity = one booking per resource per slot. All times
  Asia/Kolkata, stored UTC.
- Double-booking is blocked server-side three ways: the slot is re-validated
  against live availability, an overlap check runs under a Postgres advisory lock
  per resource, and a partial unique index on `(tenant_id, resource_id, starts_at)`
  is the backstop.
- Admin page per tenant: today / upcoming / past, cancel, mark done, add a
  walk-in booking from the phone, edit services and hours, settings (owner
  WhatsApp, notification email, lead time, window, slot step), enquiries list.
- Notifications with no paid provider: every booking returns a WhatsApp
  click-to-send link for the owner and for the customer, plus a prefilled
  confirmation message. If SMTP is configured, the customer and the owner also
  get email. A failed email never affects the booking - it is sent after the
  booking is committed and its status is recorded on the row.
- Enquiry form per tenant: stored, listed in admin, emailed to the owner when
  SMTP is set, with a WhatsApp fallback link.

## Env vars

| Key | Needed | What |
| --- | --- | --- |
| `DATABASE_URL` | yes | Postgres URL (Neon: append `?sslmode=require`) |
| `APP_SECRET` | yes | random string |
| `PUBLIC_BASE_URL` | no | public origin, for links |
| `COOKIE_SECURE` | no | `1` on https (default), `0` locally |
| `SMTP_HOST` `SMTP_PORT` `SMTP_USER` `SMTP_PASS` `SMTP_FROM` | no | any free SMTP account; without it the app uses WhatsApp links |

Secrets live only in env. Nothing secret is committed.

## Run locally

```bash
python -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
export DATABASE_URL=sqlite:///./dev.db COOKIE_SECURE=0
python -m app.seed                  # prints the demo tenants and their admin tokens
uvicorn app.main:app --reload
python scripts/smoke.py             # end to end: booking, capacity, double-book guard, admin, cancel
```

## Seed data

`python -m app.seed` creates five sample tenants (dental, gym, salon, restaurant,
coaching). They are demos - no real business names, no real client data. Admin
tokens come from `ADMIN_TOKEN_<SLUG>` env vars, otherwise they are generated and
written to `.secrets.json` (gitignored). Re-running leaves existing tenants alone.

## API

Public, CORS-open, rate limited per IP:

- `GET /api/{slug}` - business and services
- `GET /api/{slug}/availability?service_id=&date=YYYY-MM-DD` - real slots, grouped morning/afternoon/evening
- `POST /api/{slug}/bookings` - `{service_id,date,time,name,phone,email,notes}` -> reference + WhatsApp links
- `POST /api/{slug}/enquiries` - `{name,phone,message}`

Admin, token in a HttpOnly cookie (set by `POST /admin/{slug}/session`) or an
`X-Admin-Token` header: summary, bookings, cancel, done, services, hours,
enquiries, settings.

## Known limits (v1)

- One opening range per weekday; no lunch-break split, no per-staff hours.
- Slots are assigned to the first free resource; the customer does not pick a
  doctor or stylist.
- One shared admin token per tenant, no per-user logins or audit trail.
- No payments, no deposits, no SMS. Cancellation links for customers are not
  issued yet - the customer calls or WhatsApps the business.
- Render free tier sleeps after 15 minutes idle; the first request after that
  takes 30-60 seconds.
