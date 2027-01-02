import base64
from dataclasses import replace
from datetime import timedelta
from types import SimpleNamespace

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from flask import Flask
from google.api_core.exceptions import PreconditionFailed

from app import icp_lcr as job
from app.services import icp_storage as storage, icp_trust as trust
from app.services.nfe_link_certificates import trust_ready, verify_chain, FiscalCertificateError


class Bucket:
    def __init__(self):
        self.content = b""
        self.generation = 0
        self.conflict = False

    def get_blob(self, name, **kwargs):
        assert name == trust.OBJECT
        return self if self.content else None

    def blob(self, name):
        assert name == trust.OBJECT
        return self

    @property
    def size(self):
        return len(self.content)

    def download_as_bytes(self, *, if_generation_match, **kwargs):
        assert if_generation_match == self.generation and kwargs["raw_download"]
        return self.content

    def upload_from_string(self, content, *, if_generation_match, **kwargs):
        if self.conflict or if_generation_match != self.generation:
            raise PreconditionFailed("Geração alterada")
        self.generation += 1
        self.content = content


@pytest.fixture(scope="module")
def pki():
    instant = trust.now()
    keys = [rsa.generate_private_key(public_exponent=65537, key_size=2048) for _ in range(4)]
    names = [x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, label)])
             for label in ("Raiz", "Intermediaria", "Emissora", "Empresa")]
    certs = []
    for i, (key, name) in enumerate(zip(keys, names)):
        parent = max(i-1, 0)
        ca = i < 3
        certs.append((x509.CertificateBuilder().subject_name(name).issuer_name(names[parent])
                      .serial_number(i+1).public_key(key.public_key())
                      .not_valid_before(instant-timedelta(days=3)).not_valid_after(instant+timedelta(days=3))
                      .add_extension(x509.BasicConstraints(ca=ca, path_length=None), True)
                      .add_extension(x509.KeyUsage(True, False, False, False, False, ca, ca, None, None), True)
                      .sign(keys[parent], hashes.SHA256())))

    def crl(index, number=10, revoked=None, start=-60, end=3600, signer=None, delta=False):
        builder = (x509.CertificateRevocationListBuilder().issuer_name(names[index])
                   .last_update(instant+timedelta(seconds=start)).next_update(instant+timedelta(seconds=end))
                   .add_extension(x509.CRLNumber(number), False))
        if delta:
            builder = builder.add_extension(x509.DeltaCRLIndicator(1), True)
        if revoked:
            builder = builder.add_revoked_certificate(x509.RevokedCertificateBuilder()
                .serial_number(revoked.serial_number).revocation_date(instant-timedelta(hours=1)).build())
        return builder.sign(keys[index if signer is None else signer], hashes.SHA256())

    bundle = trust.Bundle(tuple(certs[:3]), tuple(crl(i) for i in range(3)))
    profile = tuple(trust.Authority(str(i), c.fingerprint(hashes.SHA256()).hex(),
                                    f"https://test.invalid/cert/{i}", f"https://test.invalid/crl/{i}")
                    for i, c in enumerate(bundle.authorities))
    return SimpleNamespace(crl=crl, cert=certs[-1], bundle=bundle, profile=profile, instant=instant,
                           issuer_key=keys[2])


@pytest.fixture
def chain(pki, monkeypatch):
    monkeypatch.setattr(trust, "PROFILE", pki.profile)
    monkeypatch.setattr(job, "PROFILE", pki.profile)
    bucket = Bucket()
    monkeypatch.setattr(job, "bucket_for", lambda _: bucket)
    monkeypatch.setattr(storage, "bucket_for", lambda _: bucket)
    return bucket


def test_refresh_and_reader_reject_revoked_and_expired(pki, chain, monkeypatch):
    files = {}
    for source, cert, crl in zip(pki.profile, pki.bundle.authorities, pki.bundle.crls):
        files[source.certificate_url] = cert.public_bytes(serialization.Encoding.PEM)
        files[source.crl_url] = crl.public_bytes(serialization.Encoding.DER)
    monkeypatch.setattr(job, "download", lambda url, _: files[url])
    assert job.run("check")["geracao"] is None and not chain.content
    assert job.run("refresh")["geracao"] == 1
    assert not job.run("refresh")["alterado"]
    # The fixture is valid for one hour, inside the 90-minute warning window.
    assert job.run("status")["resultado"] == "ICP_VENCIMENTO_PROXIMO"
    app = Flask(__name__)
    app.config.update(NFE_SIGN_LINK_TRUST_BUCKET="trust-bucket")
    with app.app_context():
        assert trust_ready()
        verify_chain(pki.cert)
        files[pki.profile[-1].crl_url] = pki.crl(2, 11, revoked=pki.cert).public_bytes(serialization.Encoding.DER)
        assert job.run("refresh")["geracao"] == 2
        monkeypatch.setattr(storage, "monotonic", lambda: 1e12)
        with pytest.raises(FiscalCertificateError):
            verify_chain(pki.cert)
        later = lambda: pki.instant + timedelta(hours=2)
        monkeypatch.setattr(storage, "now", later)
        monkeypatch.setattr(trust, "now", later)
        assert not trust_ready()
        with pytest.raises(FiscalCertificateError):
            verify_chain(pki.cert)
        assert chain.generation == 2


def test_admin_summary_matches_verified_generation_and_never_outlives_it(pki, chain, monkeypatch):
    app = Flask(__name__)
    app.config.update(NFE_SIGN_LINK_TRUST_BUCKET="test")
    storage.publish(chain, pki.bundle)
    assert storage.public_summary(app) is None
    storage.managed_verifier(app)
    summary = storage.public_summary(app)
    assert summary["generation"] == "1" and len(summary["lists"]) == 3
    assert base64.b64decode(summary["issuer_der"]) == pki.bundle.authorities[-1].public_bytes(serialization.Encoding.DER)
    assert summary["lists"][-1]["name"] == "Emissora"
    assert summary["lists"][-1]["records"] == 0
    assert set(summary["lists"][-1]) == {"name", "issued_at", "next_update", "records"}
    new = replace(pki.bundle, crls=(*pki.bundle.crls[:2], pki.crl(2, 11, revoked=pki.cert)))
    storage.publish(chain, new)
    monkeypatch.setattr(storage, "monotonic", lambda: 1e12)
    assert storage.public_summary(app) is None
    storage.managed_verifier(app)
    assert storage.public_summary(app)["generation"] == "2"
    assert storage.public_summary(app)["lists"][-1]["records"] == 1
    monkeypatch.setattr(storage, "now", lambda: pki.bundle.expires)
    assert storage.public_summary(app) is None


@pytest.mark.parametrize("options", [
    {"number": 9}, {"number": 10, "end": 7200}, {"number": 11, "start": -300},
    {"number": 11, "end": -10}, {"start": 600}, {"signer": 1}, {"delta": True},
])
def test_unsafe_update_cannot_replace_good_generation(pki, chain, options):
    storage.publish(chain, pki.bundle)
    candidate = replace(pki.bundle, crls=(*pki.bundle.crls[:2], pki.crl(2, **options)))
    with pytest.raises(trust.InvalidTrust):
        storage.publish(chain, candidate)
    assert chain.generation == 1
    storage.read_current(chain)[1].verifier().verify(pki.cert)


def test_cas_conflict_and_revoked_intermediate(pki, chain):
    storage.publish(chain, pki.bundle)
    revoked = pki.crl(1, 11, revoked=pki.bundle.authorities[-1])
    candidate = replace(pki.bundle, crls=(pki.bundle.crls[0], revoked, pki.bundle.crls[2]))
    chain.conflict = True
    with pytest.raises(PreconditionFailed):
        storage.publish(chain, candidate)
    chain.conflict = False
    assert storage.publish(chain, candidate) == (2, True)
    with pytest.raises(trust.InvalidTrust):
        job.run("status")


def test_incomplete_untrusted_and_unavailable_sources(pki, chain, monkeypatch):
    storage.publish(chain, pki.bundle)
    bad = replace(pki.bundle, authorities=pki.bundle.authorities[::-1])
    with pytest.raises(trust.InvalidTrust):
        storage.publish(chain, bad)
    with pytest.raises(trust.InvalidTrust):
        storage.publish(chain, replace(pki.bundle, crls=pki.bundle.crls[1:]))
    monkeypatch.setattr(job, "download", lambda *_: b"not a certificate")
    with pytest.raises(trust.InvalidTrust):
        job.run("refresh")
    assert chain.generation == 1
    chain.content = bad.encode()
    with pytest.raises(trust.InvalidTrust):
        job.run("status")


def test_redirect_or_oversized_file_is_not_accepted(monkeypatch):
    class Response:
        status_code = 302
        headers = {}

        def __enter__(self):
            return self

        def __exit__(self, *_):
            pass

        def iter_content(self, size):
            yield b"012"
            yield b"345"

    def request(url, **options):
        assert options["allow_redirects"] is False and options["stream"]
        return Response()
    monkeypatch.setattr(job.requests, "get", request)
    with pytest.raises(trust.InvalidTrust):
        job.download("https://test.invalid", 5)
    Response.status_code = 200
    with pytest.raises(trust.InvalidTrust):
        job.download("https://test.invalid", 5)
