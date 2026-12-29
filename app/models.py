"""Database tables. Money is stored as whole cents, so totals never pick up rounding errors."""

import uuid
from datetime import UTC, date, datetime

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    Date,
    DateTime,
    ForeignKey,
    Integer,
    LargeBinary,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship
from sqlalchemy.types import TypeDecorator


def new_id() -> str:
    return uuid.uuid4().hex


def now() -> datetime:
    return datetime.now(UTC)


class UtcDateTime(TypeDecorator):
    """SQLite drops time zones, so put UTC back when reading."""

    impl = DateTime(timezone=True)
    cache_ok = True

    def process_result_value(self, value, dialect):
        if value is not None and value.tzinfo is None:
            return value.replace(tzinfo=UTC)
        return value


class Base(DeclarativeBase):
    pass


class Business(Base):
    __tablename__ = "businesses"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    name: Mapped[str] = mapped_column(String(200))
    kra_pin: Mapped[str | None] = mapped_column(String(11))
    # When on, nobody can approve a document they uploaded themselves.
    separate_approver: Mapped[bool] = mapped_column(Boolean, default=False)
    categories: Mapped[list] = mapped_column(JSON, default=list)
    created_at: Mapped[datetime] = mapped_column(UtcDateTime, default=now)


class User(Base):
    __tablename__ = "users"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    email: Mapped[str] = mapped_column(String(254), unique=True)
    name: Mapped[str] = mapped_column(String(120))
    password_hash: Mapped[str] = mapped_column(String(300))
    created_at: Mapped[datetime] = mapped_column(UtcDateTime, default=now)


class Membership(Base):
    __tablename__ = "memberships"
    __table_args__ = (UniqueConstraint("business_id", "user_id"),)

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    business_id: Mapped[str] = mapped_column(ForeignKey("businesses.id"), index=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), index=True)
    role: Mapped[str] = mapped_column(String(20))
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    user: Mapped[User] = relationship()
    business: Mapped[Business] = relationship()


class Document(Base):
    __tablename__ = "documents"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    business_id: Mapped[str] = mapped_column(ForeignKey("businesses.id"), index=True)
    uploaded_by: Mapped[str] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(UtcDateTime, default=now)

    filename: Mapped[str] = mapped_column(String(255))
    extension: Mapped[str] = mapped_column(String(5))
    sha256: Mapped[str] = mapped_column(String(64), index=True)
    pages: Mapped[int] = mapped_column(Integer, default=1)

    # queued, processing, needs_review, approved, exported or failed
    status: Mapped[str] = mapped_column(String(20), default="queued", index=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    error: Mapped[str | None] = mapped_column(Text)
    text: Mapped[str | None] = mapped_column(Text)
    extractor: Mapped[str | None] = mapped_column(String(60))
    cost_micro_usd: Mapped[int] = mapped_column(BigInteger, default=0)
    # What the software read, kept unchanged so corrections can be compared with it.
    extracted: Mapped[dict | None] = mapped_column(JSON)

    doc_type: Mapped[str | None] = mapped_column(String(20))
    supplier_name: Mapped[str | None] = mapped_column(String(200))
    supplier_pin: Mapped[str | None] = mapped_column(String(20))
    buyer_pin: Mapped[str | None] = mapped_column(String(20))
    number: Mapped[str | None] = mapped_column(String(80))
    issue_date: Mapped[date | None] = mapped_column(Date)
    issue_month: Mapped[str | None] = mapped_column(String(7), index=True)
    due_date: Mapped[date | None] = mapped_column(Date)
    currency: Mapped[str | None] = mapped_column(String(3))
    subtotal: Mapped[int | None] = mapped_column(BigInteger)
    discount: Mapped[int | None] = mapped_column(BigInteger)
    vat: Mapped[int | None] = mapped_column(BigInteger)
    total: Mapped[int | None] = mapped_column(BigInteger)
    etims_number: Mapped[str | None] = mapped_column(String(80))
    etims_time: Mapped[str | None] = mapped_column(String(40))
    qr_url: Mapped[str | None] = mapped_column(Text)
    payment_method: Mapped[str | None] = mapped_column(String(40))
    mpesa_code: Mapped[str | None] = mapped_column(String(20))
    category: Mapped[str | None] = mapped_column(String(80))

    original_number: Mapped[str | None] = mapped_column(String(80))
    credit_reason: Mapped[str | None] = mapped_column(String(300))
    original_id: Mapped[str | None] = mapped_column(ForeignKey("documents.id"))
    original_not_held: Mapped[bool] = mapped_column(Boolean, default=False)

    # complete, missing, excluded or not_checked
    evidence: Mapped[str] = mapped_column(String(20), default="not_checked")
    exclusion_reason: Mapped[str | None] = mapped_column(String(80))
    kra_result: Mapped[str | None] = mapped_column(String(20))
    kra_checked_by: Mapped[str | None] = mapped_column(String(120))
    kra_checked_at: Mapped[datetime | None] = mapped_column(UtcDateTime)

    approved_by: Mapped[str | None] = mapped_column(ForeignKey("users.id"))
    approved_at: Mapped[datetime | None] = mapped_column(UtcDateTime)
    review_seconds: Mapped[int | None] = mapped_column(Integer)
    exported_at: Mapped[datetime | None] = mapped_column(UtcDateTime)

    lines: Mapped[list["LineItem"]] = relationship(
        order_by="LineItem.position", cascade="all, delete-orphan"
    )
    uploader: Mapped[User] = relationship(foreign_keys=[uploaded_by])


class StoredFile(Base):
    """An original or a page image, when files are kept in the database."""

    __tablename__ = "stored_files"
    __table_args__ = (UniqueConstraint("document_id", "name"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    document_id: Mapped[str] = mapped_column(ForeignKey("documents.id", ondelete="CASCADE"))
    name: Mapped[str] = mapped_column(String(20))
    content: Mapped[bytes] = mapped_column(LargeBinary)


class LineItem(Base):
    __tablename__ = "line_items"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    document_id: Mapped[str] = mapped_column(ForeignKey("documents.id"), index=True)
    position: Mapped[int] = mapped_column(Integer)
    description: Mapped[str | None] = mapped_column(String(300))
    quantity: Mapped[int | None] = mapped_column(BigInteger)  # thousandths
    unit_price: Mapped[int | None] = mapped_column(BigInteger)
    amount: Mapped[int | None] = mapped_column(BigInteger)
    vat_kind: Mapped[str | None] = mapped_column(String(10))


class HistoryEntry(Base):
    """Who did what, and when. The name is copied so it survives the user being removed."""

    __tablename__ = "history"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    business_id: Mapped[str] = mapped_column(ForeignKey("businesses.id"), index=True)
    document_id: Mapped[str | None] = mapped_column(String(32), index=True)
    user_name: Mapped[str] = mapped_column(String(120))
    at: Mapped[datetime] = mapped_column(UtcDateTime, default=now)
    action: Mapped[str] = mapped_column(String(60))
    field: Mapped[str | None] = mapped_column(String(80))
    old: Mapped[str | None] = mapped_column(Text)
    new: Mapped[str | None] = mapped_column(Text)


class ReportSchedule(Base):
    """How often a business wants one kind of report. No row means the usual frequency."""

    __tablename__ = "report_schedules"

    business_id: Mapped[str] = mapped_column(ForeignKey("businesses.id"), primary_key=True)
    report: Mapped[str] = mapped_column(String(20), primary_key=True)
    every: Mapped[str] = mapped_column(String(20))
    email: Mapped[bool] = mapped_column(Boolean, default=False)


class ReportSeen(Base):
    """The last day covered by the newest report of a kind that a person has opened."""

    __tablename__ = "reports_seen"

    business_id: Mapped[str] = mapped_column(ForeignKey("businesses.id"), primary_key=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), primary_key=True)
    report: Mapped[str] = mapped_column(String(20), primary_key=True)
    last: Mapped[date] = mapped_column(Date)


class ReportSent(Base):
    """The last day covered by the newest report of a kind that was emailed to an owner."""

    __tablename__ = "reports_sent"

    business_id: Mapped[str] = mapped_column(ForeignKey("businesses.id"), primary_key=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), primary_key=True)
    report: Mapped[str] = mapped_column(String(20), primary_key=True)
    last: Mapped[date] = mapped_column(Date)


class ManualTiming(Base):
    """How long one document takes to type in by hand, measured by the business itself."""

    __tablename__ = "manual_timings"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    business_id: Mapped[str] = mapped_column(ForeignKey("businesses.id"), index=True)
    seconds: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(UtcDateTime, default=now)


class DemoRequest(Base):
    """Someone who asked for a demo on the landing page. It belongs to no business."""

    __tablename__ = "demo_requests"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    created_at: Mapped[datetime] = mapped_column(UtcDateTime, default=now, index=True)
    name: Mapped[str] = mapped_column(String(120))
    company: Mapped[str] = mapped_column(String(200))
    email: Mapped[str] = mapped_column(String(254), index=True)
    phone: Mapped[str | None] = mapped_column(String(40))
    invoices: Mapped[str | None] = mapped_column(String(20))


class Admin(Base):
    """Someone who runs Nexus HK itself. They manage workspaces, not the documents inside."""

    __tablename__ = "admins"

    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), primary_key=True)


class PausedBusiness(Base):
    """A workspace nobody can open for now. Its documents and people are kept."""

    __tablename__ = "paused_businesses"

    business_id: Mapped[str] = mapped_column(ForeignKey("businesses.id"), primary_key=True)
    at: Mapped[datetime] = mapped_column(UtcDateTime, default=now)


class AccountLink(Base):
    """A link for choosing a password, once. Only a hash is kept, so a copied table opens nothing."""

    __tablename__ = "account_links"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), index=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    created_at: Mapped[datetime] = mapped_column(UtcDateTime, default=now)
    expires_at: Mapped[datetime] = mapped_column(UtcDateTime)
