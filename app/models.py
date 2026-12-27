from datetime import datetime, timezone

from sqlalchemy import (
    Boolean, Column, DateTime, ForeignKey, Index, Integer, String, Text, UniqueConstraint, text,
)
from sqlalchemy.orm import relationship

from .db import Base


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


class Tenant(Base):
    __tablename__ = "tenants"

    id = Column(Integer, primary_key=True)
    slug = Column(String(48), unique=True, nullable=False, index=True)
    name = Column(String(120), nullable=False)
    tagline = Column(String(200), default="")
    category = Column(String(24), default="")
    address = Column(String(200), default="")
    phone = Column(String(20), default="")          # owner WhatsApp, digits with country code
    email = Column(String(160), default="")         # owner inbox for notifications
    brand = Column(String(9), default="#1d4ed8")
    brand_ink = Column(String(9), default="#0f172a")
    accent = Column(String(9), default="#0ea5e9")
    ref_prefix = Column(String(4), default="SW")
    slot_step = Column(Integer, default=15)         # slot grid in minutes
    lead_minutes = Column(Integer, default=120)     # minimum notice
    window_days = Column(Integer, default=30)       # how far ahead
    admin_hash = Column(String(64), nullable=False)  # sha256 hex of the admin token
    is_demo = Column(Boolean, default=True)
    active = Column(Boolean, default=True)
    created_at = Column(DateTime(timezone=True), default=now_utc)

    services = relationship("Service", back_populates="tenant", cascade="all, delete-orphan")
    resources = relationship("Resource", back_populates="tenant", cascade="all, delete-orphan")
    hours = relationship("Hours", back_populates="tenant", cascade="all, delete-orphan")


class Service(Base):
    __tablename__ = "services"

    id = Column(Integer, primary_key=True)
    tenant_id = Column(Integer, ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False, index=True)
    name = Column(String(120), nullable=False)
    note = Column(String(200), default="")
    duration_min = Column(Integer, nullable=False, default=30)
    price_inr = Column(Integer, nullable=True)      # display only; nothing is charged here
    active = Column(Boolean, default=True)
    sort = Column(Integer, default=0)

    tenant = relationship("Tenant", back_populates="services")


class Resource(Base):
    """A staff member, chair, table or trainer. One booking per resource per slot."""
    __tablename__ = "resources"

    id = Column(Integer, primary_key=True)
    tenant_id = Column(Integer, ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False, index=True)
    name = Column(String(120), nullable=False)
    active = Column(Boolean, default=True)
    sort = Column(Integer, default=0)

    tenant = relationship("Tenant", back_populates="resources")


class Hours(Base):
    """One opening range per weekday. weekday: 0=Mon .. 6=Sun. Minutes from midnight, Asia/Kolkata."""
    __tablename__ = "hours"
    __table_args__ = (UniqueConstraint("tenant_id", "weekday", name="uq_hours_tenant_weekday"),)

    id = Column(Integer, primary_key=True)
    tenant_id = Column(Integer, ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False, index=True)
    weekday = Column(Integer, nullable=False)
    open_min = Column(Integer, default=600)
    close_min = Column(Integer, default=1200)
    closed = Column(Boolean, default=False)

    tenant = relationship("Tenant", back_populates="hours")


class Booking(Base):
    __tablename__ = "bookings"
    __table_args__ = (
        # The hard guard against double-booking: one live booking per resource per start time.
        Index(
            "uq_booking_slot", "tenant_id", "resource_id", "starts_at", unique=True,
            postgresql_where=text("status = 'booked'"), sqlite_where=text("status = 'booked'"),
        ),
        Index("ix_booking_tenant_start", "tenant_id", "starts_at"),
        Index("ix_booking_phone", "tenant_id", "phone"),
    )

    id = Column(Integer, primary_key=True)
    tenant_id = Column(Integer, ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False)
    service_id = Column(Integer, ForeignKey("services.id", ondelete="SET NULL"), nullable=True)
    resource_id = Column(Integer, ForeignKey("resources.id", ondelete="SET NULL"), nullable=True)
    starts_at = Column(DateTime(timezone=True), nullable=False)
    ends_at = Column(DateTime(timezone=True), nullable=False)
    name = Column(String(80), nullable=False)
    phone = Column(String(20), nullable=False)
    email = Column(String(160), default="")
    notes = Column(String(400), default="")
    ref = Column(String(12), nullable=False, index=True)
    booked_as = Column(String(80), default="")   # demo brand shown on the page it was booked from
    status = Column(String(12), nullable=False, default="booked")  # booked | cancelled | done
    source = Column(String(10), default="web")                     # web | admin
    email_status = Column(String(12), default="")                  # sent | failed | skipped
    created_at = Column(DateTime(timezone=True), default=now_utc)
    updated_at = Column(DateTime(timezone=True), default=now_utc, onupdate=now_utc)

    service = relationship("Service")
    resource = relationship("Resource")


class Enquiry(Base):
    __tablename__ = "enquiries"

    id = Column(Integer, primary_key=True)
    tenant_id = Column(Integer, ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False, index=True)
    name = Column(String(80), nullable=False)
    phone = Column(String(20), nullable=False)
    message = Column(String(600), default="")
    status = Column(String(12), default="new")   # new | closed
    email_status = Column(String(12), default="")
    created_at = Column(DateTime(timezone=True), default=now_utc)
