"""Only operator-provisioned trust. Never resolve URLs from an uploaded certificate."""
import re
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import ExtendedKeyUsageOID
from flask import current_app
from OpenSSL import crypto

from app.cnpj import is_valid_cnpj
from app.services.fiscal_certificate import A1CertificateInspector, CertificateMaterial, FiscalCertificateError


def trust_directory():
    directory = current_app.config.get("NFE_SIGN_LINK_TRUST_DIR")
    if directory and all((Path(directory) / f).is_file() for f in ("roots.pem", "intermediates.pem", "crls.pem")):
        return Path(directory)
    return None


def trust_ready():
    if not current_app.config.get("NFE_SIGN_LINK_TRUST_BUCKET"):
        return bool(trust_directory())
    try:
        from app.services.icp_storage import managed_verifier
        managed_verifier(current_app)
        return True
    except Exception as exc:
        current_app.logger.warning("ICP indisponível: %s", type(exc).__name__)
        return False


def verify_chain(cert):
    if current_app.config.get("NFE_SIGN_LINK_TRUST_BUCKET"):
        try:
            from app.services.icp_storage import managed_verifier
            managed_verifier(current_app).verify(cert)
        except Exception as exc:
            raise FiscalCertificateError(
                "Não foi possível validar a cadeia, a vigência ou a revogação do A1."
            ) from exc
        return
    directory = trust_directory()
    if not directory:
        raise FiscalCertificateError("Cadeia ICP-Brasil e listas de revogação indisponíveis.")
    try:
        store = crypto.X509Store()
        store.load_locations(str(directory / "roots.pem"))
        issuers = x509.load_pem_x509_certificates((directory / "intermediates.pem").read_bytes())
        for block in re.findall(rb"-----BEGIN X509 CRL-----.*?-----END X509 CRL-----",
                                (directory / "crls.pem").read_bytes(), re.S):
            store.add_crl(x509.load_pem_x509_crl(block))
        store.set_flags(crypto.X509StoreFlags.CRL_CHECK | crypto.X509StoreFlags.CRL_CHECK_ALL)
        context = crypto.X509StoreContext(store, crypto.X509.from_cryptography(cert),
                                           [crypto.X509.from_cryptography(c) for c in issuers])
        context.verify_certificate()
    except (OSError, ValueError, crypto.Error, crypto.X509StoreContextError) as exc:
        raise FiscalCertificateError("Não foi possível validar a cadeia, a vigência ou a revogação do A1.") from exc


def validate_leaf(cert, expected, *, sender=False):
    inspector = A1CertificateInspector()
    try:
        names = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
        identifiers = [n.value for n in names.get_values_for_type(x509.OtherName)
                       if n.type_id == inspector.CNPJ_OID]
        # ICP-Brasil CNPJ OtherName: 14 numeric characters in a short DER string.
        if len(identifiers) != 1 or not re.fullmatch(rb"[\x04\x0c\x12\x13\x16]\x0e[0-9]{14}", identifiers[0]):
            raise ValueError()
        holder = identifiers[0][-14:].decode()
        if (not inspector.matches_issuer(holder, expected) or inspector.extract_cnpj(cert) != holder
                or (sender and holder != expected)):
            raise FiscalCertificateError("O e-CNPJ não corresponde à empresa esperada.")
        public_key = cert.public_key()
        usage = cert.extensions.get_extension_for_class(x509.KeyUsage).value
        if (not isinstance(public_key, rsa.RSAPublicKey) or public_key.key_size < 2048
                or not usage.digital_signature or usage.key_cert_sign):
            raise ValueError()
        if sender:
            eku = cert.extensions.get_extension_for_class(x509.ExtendedKeyUsage).value
            if ExtendedKeyUsageOID.CLIENT_AUTH not in eku:
                raise FiscalCertificateError("O e-CNPJ do transmissor não permite autenticação de cliente.")
    except FiscalCertificateError:
        raise
    except (x509.ExtensionNotFound, ValueError) as exc:
        raise FiscalCertificateError("Use um e-CNPJ A1 válido para esta operação.") from exc
    verify_chain(cert)
    return cert.fingerprint(hashes.SHA256()).hex()


def sender_ready():
    cfg = current_app.config
    cnpj = cfg.get("NFE_SIGN_LINK_SENDER_CNPJ", "")
    return bool(re.fullmatch(r"[0-9]{14}", cnpj) and is_valid_cnpj(cnpj) and
                all(cfg.get(k) and Path(cfg[k]).is_file()
                    for k in ("NFE_SIGN_LINK_SENDER_PFX", "NFE_SIGN_LINK_SENDER_PASSWORD")))


def sender_material(expected=None):
    cfg = current_app.config
    if not sender_ready():
        raise FiscalCertificateError("Configure o e-CNPJ do transmissor para consultar ou transmitir esta nota.")
    cnpj = cfg["NFE_SIGN_LINK_SENDER_CNPJ"]
    if expected and expected != cnpj:
        raise FiscalCertificateError("A consulta exige o mesmo CNPJ usado na transmissão.")
    try:
        material = CertificateMaterial(
            pkcs12_bytes=Path(cfg["NFE_SIGN_LINK_SENDER_PFX"]).read_bytes(),
            password=Path(cfg["NFE_SIGN_LINK_SENDER_PASSWORD"]).read_bytes(),
        )
    except OSError as exc:
        raise FiscalCertificateError("Credencial do transmissor indisponível.") from exc
    loaded = A1CertificateInspector().load(material, expected_cnpj=cnpj)
    validate_leaf(loaded.certificate, cnpj, sender=True)
    return material
