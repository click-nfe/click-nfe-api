import os
from pathlib import Path

from dotenv import load_dotenv
from sqlalchemy.engine import URL

load_dotenv()

DEFAULT_NFE_XSD_PATH = (
    Path(__file__).resolve().parent
    / "resources"
    / "nfe_schemas"
    / "PL_010i_v1.02"
    / "nfe_v4.00.xsd"
)


def _database_uri():
    database_url = os.getenv("DATABASE_URL")
    if database_url:
        return database_url

    return URL.create(
        drivername="postgresql+psycopg2",
        username=os.getenv("DB_USER", "click_nfe"),
        password=os.getenv("DB_PASSWORD", "click_nfe"),
        host=os.getenv("DB_HOST", "localhost"),
        port=int(os.getenv("DB_PORT", "5432")),
        database=os.getenv("DB_NAME", "click_nfe"),
    )


def _csv_env(name: str, default: str) -> list[str]:
    raw_value = os.getenv(name, default)
    return [
        value.strip()
        for value in raw_value.split(",")
        if value.strip()
    ]


class Config:
    APP_ENV = os.getenv("APP_ENV", "development")
    GCP_PROJECT_ID = os.getenv("GCP_PROJECT_ID") or os.getenv("GOOGLE_CLOUD_PROJECT")
    SECRET_KEY = os.getenv("SECRET_KEY")

    SQLALCHEMY_DATABASE_URI = _database_uri()
    SQLALCHEMY_TRACK_MODIFICATIONS = False
    SQLALCHEMY_ENGINE_OPTIONS = {
        "pool_pre_ping": True,
        "pool_size": int(os.getenv("DB_POOL_SIZE", "2")),
        "max_overflow": int(os.getenv("DB_MAX_OVERFLOW", "1")),
        "pool_recycle": int(os.getenv("DB_POOL_RECYCLE_SECONDS", "300")),
    }

    CORS_ORIGINS = _csv_env(
        "CORS_ORIGINS",
        "http://localhost:3000",
    )
    CORS_SUPPORTS_CREDENTIALS = True

    JWT_ACCESS_EXPIRES_SECONDS = int(
        os.getenv("JWT_ACCESS_EXPIRES_SECONDS", "3600")
    )
    JWT_REFRESH_EXPIRES_SECONDS = int(
        os.getenv("JWT_REFRESH_EXPIRES_SECONDS", "604800")
    )
    BRASIL_API_BASE_URL = os.getenv(
        "BRASIL_API_BASE_URL",
        "https://brasilapi.com.br/api",
    )
    BRASIL_API_TIMEOUT_SECONDS = float(
        os.getenv("BRASIL_API_TIMEOUT_SECONDS", "8")
    )
    VIA_CEP_BASE_URL = os.getenv("VIA_CEP_BASE_URL", "https://viacep.com.br")
    CEP_LOOKUP_TIMEOUT_SECONDS = float(
        os.getenv("CEP_LOOKUP_TIMEOUT_SECONDS", "4")
    )
    CEP_CACHE_TTL_SECONDS = int(
        os.getenv("CEP_CACHE_TTL_SECONDS", "2592000")
    )
    PORTAL_UNICO_CREDENTIAL_STORAGE_PROVIDER = os.getenv(
        "PORTAL_UNICO_CREDENTIAL_STORAGE_PROVIDER",
        "local_encrypted_file",
    )
    PORTAL_UNICO_LOCAL_SECRET_DIR = os.getenv(
        "PORTAL_UNICO_LOCAL_SECRET_DIR",
        "/app/data/portal-unico",
    )
    PORTAL_UNICO_LOCAL_SECRET_KEY = os.getenv(
        "PORTAL_UNICO_LOCAL_SECRET_KEY"
    )
    PORTAL_UNICO_TIMEOUT_SECONDS = float(
        os.getenv("PORTAL_UNICO_TIMEOUT_SECONDS", "30")
    )
    NFE_CERTIFICATE_STORAGE_PROVIDER = os.getenv(
        "NFE_CERTIFICATE_STORAGE_PROVIDER",
        "local_encrypted_file",
    )
    NFE_CERTIFICATE_BUCKET = os.getenv("NFE_CERTIFICATE_BUCKET")
    NFE_CERTIFICATE_PASSWORD_SECRET_NAME = os.getenv(
        "NFE_CERTIFICATE_PASSWORD_SECRET_NAME", "click-nfe-a1-passwords"
    )
    PORTAL_UNICO_MANAGED_SECRET_NAME = os.getenv(
        "PORTAL_UNICO_MANAGED_SECRET_NAME", "click-nfe-portal-unico-credentials"
    )
    NFE_LOCAL_CERTIFICATE_DIR = os.getenv(
        "NFE_LOCAL_CERTIFICATE_DIR",
        "/app/data/certificates",
    )
    NFE_LOCAL_CERTIFICATE_KEY = os.getenv("NFE_LOCAL_CERTIFICATE_KEY")
    NFE_CERTIFICATE_MAX_BYTES = int(
        os.getenv("NFE_CERTIFICATE_MAX_BYTES", str(2 * 1024 * 1024))
    )
    NFE_XSD_PATH = os.getenv(
        "NFE_XSD_PATH",
        str(DEFAULT_NFE_XSD_PATH),
    )
    NFE_SIGN_LINK_ENABLED = os.getenv("NFE_SIGN_LINK_ENABLED", "false").lower() == "true"
    NFE_SIGN_LINK_TEST_ORG = os.getenv("NFE_SIGN_LINK_TEST_ORG", "").strip()
    NFE_SIGN_LINK_TRUST_DIR = os.getenv("NFE_SIGN_LINK_TRUST_DIR", "")
    NFE_SIGN_LINK_TRUST_BUCKET = os.getenv("NFE_SIGN_LINK_TRUST_BUCKET", "")
    NFE_SIGN_LINK_SENDER_CNPJ = os.getenv("NFE_SIGN_LINK_SENDER_CNPJ", "")
    NFE_SIGN_LINK_SENDER_PFX = os.getenv("NFE_SIGN_LINK_SENDER_PFX", "")
    NFE_SIGN_LINK_SENDER_PASSWORD = os.getenv("NFE_SIGN_LINK_SENDER_PASSWORD", "")
    NFE_SIGN_LINK_TRANSMIT = os.getenv("NFE_SIGN_LINK_TRANSMIT", "false").lower() == "true"
    NFE_RESP_TEC_JSON = os.getenv("NFE_RESP_TEC_JSON", "")
    NFE_SEFAZ_TRANSMISSION_ENABLED = os.getenv("NFE_SEFAZ_TRANSMISSION_ENABLED", "false").lower() == "true"
    NFE_SEFAZ_PILOT_IMPORTER_IDS = os.getenv("NFE_SEFAZ_PILOT_IMPORTER_IDS", "")
    NFE_SEFAZ_PILOT_DRAFT_ID = os.getenv("NFE_SEFAZ_PILOT_DRAFT_ID", "")
    NFE_SEFAZ_PRODUCTION_UFS = os.getenv("NFE_SEFAZ_PRODUCTION_UFS", "")
    NFE_SEFAZ_HOMOLOGATION_ENABLED = os.getenv("NFE_SEFAZ_HOMOLOGATION_ENABLED", "false").lower() == "true"
    NFE_SEFAZ_PRODUCTION_ENDPOINTS_JSON = os.getenv("NFE_SEFAZ_PRODUCTION_ENDPOINTS_JSON", "{}")
    NFE_SEFAZ_TIMEOUT_SECONDS = float(os.getenv("NFE_SEFAZ_TIMEOUT_SECONDS", "20"))
