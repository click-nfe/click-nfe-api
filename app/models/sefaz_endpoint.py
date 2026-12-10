"""Production NF-e authorizers by issuing state (cUF)."""

from sqlalchemy import Boolean, Column, DateTime, String

from ..extensions import Base


class SefazEndpoint(Base):
    __tablename__ = "sefaz_endpoints"

    cuf = Column(String(2), primary_key=True)
    uf = Column(String(2), nullable=False, unique=True)
    authorizer = Column(String(8), nullable=False)
    authorization_url = Column(String(500), nullable=False)
    receipt_url = Column(String(500), nullable=False)
    protocol_url = Column(String(500), nullable=False)
    active = Column(Boolean, nullable=False, default=True)
    updated_at = Column(DateTime, nullable=False)


class SefazAuthorizerServices(Base):
    """Official test routes and read-only status service, shared by issuer UFs."""
    __tablename__ = "sefaz_authorizer_services"

    authorizer = Column(String(8), primary_key=True)
    hom_authorization_url = Column(String(500), nullable=False)
    hom_receipt_url = Column(String(500), nullable=False)
    hom_protocol_url = Column(String(500), nullable=False)
    hom_status_url = Column(String(500), nullable=False)
    production_status_url = Column(String(500), nullable=False)
