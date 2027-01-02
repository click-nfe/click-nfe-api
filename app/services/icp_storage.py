"""One generation per release. The API only reads; the scheduled job is the writer."""
import base64
from threading import Lock
from time import monotonic

from cryptography.hazmat.primitives.serialization import Encoding
from cryptography.x509.oid import NameOID
from google.cloud import storage
from google.cloud.storage.retry import DEFAULT_RETRY

from .icp_trust import Bundle, InvalidTrust, MAX_OBJECT, OBJECT, now

_RETRY = DEFAULT_RETRY.with_timeout(8)
_lock = Lock()


def bucket_for(config):
    name = config.get("NFE_SIGN_LINK_TRUST_BUCKET")
    if not name or name == config.get("NFE_CERTIFICATE_BUCKET") or config.get("NFE_SIGN_LINK_TRUST_DIR"):
        raise InvalidTrust("Configure um bucket ICP exclusivo, sem diretório alternativo")
    return storage.Client(project=config.get("GCP_PROJECT_ID")).bucket(name)


def read_current(bucket, *, historical=False):
    blob = bucket.get_blob(OBJECT, timeout=6, retry=_RETRY)
    if blob is None:
        return 0, None
    if not blob.size or blob.size > MAX_OBJECT or not blob.generation:
        raise InvalidTrust("Objeto ICP inválido")
    raw = blob.download_as_bytes(raw_download=True, if_generation_match=blob.generation,
                                 timeout=10, retry=_RETRY)
    return int(blob.generation), Bundle.decode(raw, historical=historical)


def publish(bucket, candidate):
    candidate.check()
    # A newly authenticated revocation of an intermediate MUST reach consumers:
    # do not leave the formerly good CA in service until the previous LCR expires.
    if not candidate.revoked_ca:
        candidate.verifier()
    generation, previous = read_current(bucket, historical=True)
    if previous is not None:
        candidate.check_successor(previous)
        if candidate.crls == previous.crls:
            return generation, False
    payload = candidate.encode()
    blob = bucket.blob(OBJECT)
    blob.cache_control = "private, no-store"
    if candidate.expires <= now():
        raise InvalidTrust("Conjunto expirou antes de publicar")
    blob.upload_from_string(payload, content_type="application/json",
                            if_generation_match=generation, timeout=30, retry=_RETRY)
    return int(blob.generation), True


def _authority_name(ca):
    names = ca.subject.get_attributes_for_oid(NameOID.COMMON_NAME)
    return names[0].value if names else ca.subject.rfc4514_string()


def _current(app):
    cached = app.extensions.get("click_icp")
    if cached:
        source, deadline, verifier, details = cached
        if (source == app.config.get("NFE_SIGN_LINK_TRUST_BUCKET") and
                monotonic() < deadline and now() < verifier.expires):
            return verifier, details
    return None


def public_summary(app):
    """After trust_ready(), only expose the issuing CA and public list dates, never serials."""
    with _lock:
        snapshot = _current(app)
        return snapshot[1] if snapshot else None


def managed_verifier(app):
    # Public files only. Cache the parsed OpenSSL store per Flask worker, never an A1.
    with _lock:
        name = app.config.get("NFE_SIGN_LINK_TRUST_BUCKET")
        if app.config.get("NFE_SIGN_LINK_TRUST_DIR") or name == app.config.get("NFE_CERTIFICATE_BUCKET"):
            raise InvalidTrust("Origens de confiança conflitantes")
        cached = _current(app)
        if cached:
            return cached[0]
        generation, bundle = read_current(bucket_for(app.config))
        if bundle is None:
            raise InvalidTrust("Conjunto ICP ainda não publicado")
        verifier = bundle.verifier()
        details = {
            "generation": str(generation),
            "expires_at": verifier.expires.isoformat(),
            "issuer_der": base64.b64encode(verifier.issuer.public_bytes(Encoding.DER)).decode("ascii"),
            "lists": [
                {"name": _authority_name(ca), "issued_at": crl.last_update_utc.isoformat(),
                 "next_update": crl.next_update_utc.isoformat(), "records": len(crl)}
                for ca, crl in zip(bundle.authorities, bundle.crls, strict=True)
            ],
        }
        app.extensions["click_icp"] = (name, monotonic() + 60, verifier, details)
        return verifier
