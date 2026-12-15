import base64
import hashlib
from datetime import datetime, timedelta, timezone
from xml.etree import ElementTree as ET

import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding
from lxml import etree
from app.services.fiscal_certificate import (
    FiscalCertificateError,
)
from app.services.nfe_xml_builder import NfeXmlBuilder
from app.services.nfe_xml_signer import NfeXmlSignatureError, NfeXmlSigner
from app.services.nfe_xsd_validator import NfeXsdValidator

from tests.helpers import certificate_material
from tests.unit.test_nfe_xml_builder import payload


def unsigned_xml() -> str:
    return NfeXmlBuilder().build(
        payload(),
        access_key="41260700000000000191550010000144221763362375",
    )


def test_digest_and_signature_match_external_canonical_bytes():
    # For this prefix-free NF-e (no xml:* attributes or comments), the stdlib
    # canonicalizer produces the same octets as inclusive C14N 1.0. Do not use
    # the application canonicalizer to calculate the expected digest/signature.
    result = NfeXmlSigner().sign(
        unsigned_xml(), material=certificate_material("00000000000191"),
        expected_cnpj="00000000000191",
    )
    doc = etree.fromstring(result.signed_xml.encode())

    def canonical(tag):
        return ET.canonicalize(etree.tostring(doc.find(f".//{{*}}{tag}"))).encode()

    digest = base64.b64decode(doc.findtext(".//{*}DigestValue"))
    assert hashlib.sha1(canonical("infNFe")).digest() == digest
    result.certificate.certificate.public_key().verify(
        base64.b64decode(doc.findtext(".//{*}SignatureValue")),
        canonical("SignedInfo"), padding.PKCS1v15(), hashes.SHA1(),
    )


def test_signs_verifies_and_validates_nfe_with_a1_certificate():
    cnpj = "00000000000191"
    signer = NfeXmlSigner()

    result = signer.sign(
        unsigned_xml(),
        material=certificate_material(cnpj),
        expected_cnpj=cnpj,
    )

    assert "<Signature" in result.signed_xml
    assert "<X509Certificate>" in result.signed_xml
    assert result.unsigned_checksum_sha256 != result.signed_checksum_sha256
    signer.verify(result.signed_xml, expected_cnpj=cnpj)
    xsd = NfeXsdValidator().validate(result.signed_xml)
    assert xsd.is_valid is True
    assert xsd.errors == []


@pytest.mark.parametrize("holder", ["00000000000191", "00000000000272"])
def test_branch_keeps_its_cnpj_and_key_with_another_establishments_certificate(holder):
    branch = "00000000000868"
    data = payload()
    data["issuer"]["cnpj"] = branch
    data["document"]["check_digit"] = "3"
    key = "41260700000000000868550010000144221763362373"
    xml = NfeXmlBuilder().build(data, access_key=key)
    signer = NfeXmlSigner()
    result = signer.sign(
        xml, material=certificate_material(holder), expected_cnpj="00.000.000/0008-68"
    )
    assert result.certificate.certificate_cnpj == holder
    assert f'Id="NFe{key}"' in result.signed_xml
    assert f"<CNPJ>{branch}</CNPJ>" in result.signed_xml
    assert NfeXsdValidator().validate(result.signed_xml).is_valid
    signer.verify(result.signed_xml, expected_cnpj=branch)
    with pytest.raises(NfeXmlSignatureError, match="CNPJ do XML"):
        signer.verify(result.signed_xml, expected_cnpj=holder)


def test_rejects_key_of_another_establishment_of_same_company():
    xml = unsigned_xml().replace("NFe41260700000000000191", "NFe41260700000000000868")
    with pytest.raises(NfeXmlSignatureError, match="CNPJ da chave"):
        NfeXmlSigner().sign(
            xml,
            material=certificate_material("00000000000868"),
            expected_cnpj="00000000000191",
        )


def test_rejects_certificate_from_another_cnpj():
    with pytest.raises(
        FiscalCertificateError,
        match="não corresponde ao emitente",
    ):
        NfeXmlSigner().sign(
            unsigned_xml(),
            material=certificate_material("11222333000181"),
            expected_cnpj="00000000000191",
        )


def test_detects_xml_changed_after_signature():
    cnpj = "00000000000191"
    signer = NfeXmlSigner()
    signed = signer.sign(
        unsigned_xml(),
        material=certificate_material(cnpj),
        expected_cnpj=cnpj,
    ).signed_xml
    tampered = signed.replace(
        "<vProd>6054.39</vProd>",
        "<vProd>6054.40</vProd>",
        1,
    )
    assert tampered != signed

    with pytest.raises(NfeXmlSignatureError, match="DigestValue"):
        signer.verify(tampered, expected_cnpj=cnpj)


def test_rejects_expired_a1_certificate():
    now = datetime.now(timezone.utc)
    with pytest.raises(FiscalCertificateError, match="vencido"):
        NfeXmlSigner().sign(
            unsigned_xml(),
            material=certificate_material(
                "00000000000191",
                valid_from=now - timedelta(days=30),
                valid_until=now - timedelta(days=1),
            ),
            expected_cnpj="00000000000191",
        )
