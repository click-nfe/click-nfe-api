"""Pinned, public CA certificates and complete CRLs shared by the job and verifier."""
from __future__ import annotations

import base64
from dataclasses import dataclass
from datetime import datetime, timezone
import json

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from OpenSSL import crypto


@dataclass(frozen=True)
class Authority:
    name: str
    sha256: str
    certificate_url: str
    crl_url: str


# Ordered from root to issuing CA. No network address is taken from an A1 or GCS.
PROFILE = (
    Authority("raiz-v5", "caa53fc6091c6951887c976e378f6ef89aa6377c55d97b6475422b71ed7e9b17",
              "https://acraiz.icpbrasil.gov.br/credenciadas/RAIZ/ICP-Brasilv5.crt",
              "https://acraiz.icpbrasil.gov.br/LCRacraizv5.crl"),
    Authority("rfb-v4", "2c7a8ad75458f7e2fe8d7f7884a585127e4f242bd5c3ebea499dacb630315e21",
              "https://repositorio.serpro.gov.br/docs/acrfbv4.crt",
              "https://repositorio.serpro.gov.br/lcr/acrfbv4.crl"),
    Authority("serpro-rfb-v5", "b1e93a025411fed62316e99953d61446f1bc3c205f7d8a746c4d8149c24959ab",
              "https://repositorio.serpro.gov.br/docs/acserprorfbv5.crt",
              "https://repositorio.serpro.gov.br/lcr/acserprorfbv5.crl"),
)
OBJECT = "icp/serpro-rfb-v5/v1.json"
MAX_CA = 32 * 1024
MAX_CRL = 16 * 1024 * 1024
MAX_OBJECT = 32 * 1024 * 1024


class InvalidTrust(ValueError):
    pass


def now():
    return datetime.now(timezone.utc)


def number(crl):
    return crl.extensions.get_extension_for_class(x509.CRLNumber).value.crl_number


def _der(obj):
    return obj.public_bytes(serialization.Encoding.DER)


def _check_ca(ca, parent, source, instant):
    if ca.fingerprint(hashes.SHA256()).hex() != source.sha256:
        raise InvalidTrust("Certificado de AC diferente do aprovado")
    if not ca.not_valid_before_utc <= instant < ca.not_valid_after_utc:
        raise InvalidTrust("AC fora da vigência")
    ca.verify_directly_issued_by(parent)
    usage = ca.extensions.get_extension_for_class(x509.KeyUsage).value
    if not (ca.extensions.get_extension_for_class(x509.BasicConstraints).value.ca
            and usage.key_cert_sign and usage.crl_sign):
        raise InvalidTrust("AC sem autorização para certificados e LCR")


def _check_crl(crl, ca, instant):
    if crl.issuer != ca.subject or not crl.is_signature_valid(ca.public_key()):
        raise InvalidTrust("Emissor ou assinatura da LCR inválidos")
    for ext in crl.extensions:
        if ext.critical or isinstance(ext.value, (x509.IssuingDistributionPoint, x509.DeltaCRLIndicator)):
            raise InvalidTrust("Exige LCR direta, integral e sem extensão crítica desconhecida")
    if number(crl) < 0 or not crl.next_update_utc or crl.last_update_utc >= crl.next_update_utc:
        raise InvalidTrust("Metadados da LCR inválidos")
    if crl.last_update_utc > instant:
        raise InvalidTrust("LCR futura")


@dataclass(frozen=True)
class Bundle:
    authorities: tuple
    crls: tuple

    @property
    def expires(self):
        return min(*(c.next_update_utc for c in self.crls),
                   *(c.not_valid_after_utc for c in self.authorities))

    def check(self, *, historical=False):
        # An expired previous generation still supplies a signed anti-rollback floor.
        instant = now()
        if len(self.authorities) != len(PROFILE) or len(self.crls) != len(PROFILE):
            raise InvalidTrust("Cadeia incompleta")
        for i, source in enumerate(PROFILE):
            ca = self.authorities[i]
            _check_ca(ca, self.authorities[max(0, i-1)], source, instant)
            _check_crl(self.crls[i], ca, instant)
        if not historical and self.expires <= instant:
            raise InvalidTrust("LCR vencida")
        return self

    def check_successor(self, previous):
        for old, new in zip(previous.crls, self.crls, strict=True):
            if (number(new) < number(old) or new.last_update_utc < old.last_update_utc
                    or (number(new) == number(old) and _der(new) != _der(old))):
                raise InvalidTrust("Regressão ou conflito de versão da LCR")

    @property
    def revoked_ca(self):
        return any(crl.get_revoked_certificate_by_serial_number(child.serial_number) is not None
                   for crl, child in zip(self.crls, self.authorities[1:]))

    def verifier(self):
        if self.revoked_ca or self.expires <= now():
            raise InvalidTrust("Cadeia revogada ou vencida")
        store = crypto.X509Store()
        store.add_cert(crypto.X509.from_cryptography(self.authorities[0]))
        for crl in self.crls:
            store.add_crl(crl)
        store.set_flags(crypto.X509StoreFlags.CRL_CHECK | crypto.X509StoreFlags.CRL_CHECK_ALL)
        path = [crypto.X509.from_cryptography(c) for c in self.authorities[1:]]
        crypto.X509StoreContext(store, path[-1], path[:-1]).verify_certificate()
        return Verifier(store, path, self.authorities[-1], self.expires)

    def encode(self):
        def encode_der(values):
            return [base64.b64encode(_der(value)).decode("ascii") for value in values]
        data = json.dumps([encode_der(self.authorities), encode_der(self.crls)],
                          separators=(",", ":")).encode("ascii")
        if len(data) > MAX_OBJECT:
            raise InvalidTrust("Conjunto acima do limite")
        return data

    @classmethod
    def decode(cls, data, *, historical=False):
        if len(data) > MAX_OBJECT:
            raise InvalidTrust("Conjunto acima do limite")
        docs = json.loads(data)
        if not isinstance(docs, list) or len(docs) != 2:
            raise InvalidTrust("Formato inesperado")

        def parse(values, limit, loader):
            if not isinstance(values, list) or len(values) != len(PROFILE):
                raise InvalidTrust("Conjunto incompleto")
            for value in values:
                raw = base64.b64decode(value, validate=True)
                if len(raw) > limit:
                    raise InvalidTrust("Arquivo acima do limite")
                yield loader(raw)

        return cls(tuple(parse(docs[0], MAX_CA, x509.load_der_x509_certificate)),
                   tuple(parse(docs[1], MAX_CRL, x509.load_der_x509_crl))).check(historical=historical)


@dataclass(frozen=True)
class Verifier:
    store: crypto.X509Store
    path: list
    issuer: x509.Certificate
    expires: datetime

    def verify(self, cert):
        if self.expires <= now():
            raise InvalidTrust("Validade esgotada")
        cert.verify_directly_issued_by(self.issuer)
        crypto.X509StoreContext(self.store, crypto.X509.from_cryptography(cert),
                                self.path).verify_certificate()
