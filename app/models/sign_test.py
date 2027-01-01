"""One disposable practice invitation per administrator; no fiscal foreign keys."""
from sqlalchemy import Column, DateTime, ForeignKey, Integer, String, Text
from sqlalchemy.dialects.postgresql import UUID

from app.extensions import Base


class SignTest(Base):
    __tablename__ = "sign_tests"

    created_by = Column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    organization_id = Column(UUID(as_uuid=True), ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False)
    invite_id = Column(UUID(as_uuid=True), nullable=False)
    token_hash = Column(String(64), nullable=False, unique=True)
    code_mac = Column(String(64), nullable=False)
    xml_hash = Column(String(64), nullable=False)
    expires_at = Column(DateTime, nullable=False)
    failures = Column(Integer, nullable=False)
    signed_at = Column(DateTime)
    signed_xml = Column(Text)
