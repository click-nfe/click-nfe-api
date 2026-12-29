from __future__ import annotations

import base64
import hashlib
import re
from dataclasses import dataclass

from cryptography import x509
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding
from lxml import etree

from app.cnpj import normalize_cnpj
from app.services.nfe_technical_contact import TechnicalContactError, production_service, validate_group
from app.services.fiscal_certificate import (
    A1CertificateInspector,
    CertificateMaterial,
    FiscalCertificateError,
    LoadedA1Certificate,
)


class NfeXmlSignatureError(ValueError):
    """Falha de contrato, certificado ou verificação da XMLDSig."""


class NfeXmlDigestError(NfeXmlSignatureError):
    """A referência existe, mas o resumo da NF-e não confere."""


@dataclass(frozen=True)
class NfeXmlSignatureResult:
    signed_xml: str
    certificate: LoadedA1Certificate
    unsigned_checksum_sha256: str
    signed_checksum_sha256: str


class NfeXmlSigner:
    NFE_NS = "http://www.portalfiscal.inf.br/nfe"
    DS_NS = "http://www.w3.org/2000/09/xmldsig#"
    CANONICALIZATION_ALGORITHM = (
        "http://www.w3.org/TR/2001/REC-xml-c14n-20010315"
    )
    SIGNATURE_ALGORITHM = "http://www.w3.org/2000/09/xmldsig#rsa-sha1"
    DIGEST_ALGORITHM = "http://www.w3.org/2000/09/xmldsig#sha1"
    ENVELOPED_SIGNATURE_ALGORITHM = (
        "http://www.w3.org/2000/09/xmldsig#enveloped-signature"
    )

    def __init__(
        self,
        *,
        certificate_inspector: A1CertificateInspector | None = None,
    ) -> None:
        self.certificate_inspector = (
            certificate_inspector or A1CertificateInspector()
        )

    def sign(
        self,
        xml_content: str,
        *,
        material: CertificateMaterial,
        expected_cnpj: str,
    ) -> NfeXmlSignatureResult:
        root = self._parse(xml_content)
        inf_nfe = self._inf_nfe(root)
        identifier = self._validate_issuer(inf_nfe, expected_cnpj)
        if production_service():
            key = identifier.removeprefix("NFe")
            try:
                validate_group(inf_nfe, key[:2], key)
            except TechnicalContactError as exc:
                raise NfeXmlSignatureError(str(exc)) from exc
        if root.find(f"{{{self.DS_NS}}}Signature") is not None:
            raise NfeXmlSignatureError(
                "A versão XML informada já contém uma assinatura."
            )
        loaded = self.certificate_inspector.load(
            material,
            expected_cnpj=expected_cnpj,
        )

        self.sign_element(root, inf_nfe, identifier, loaded)
        signed_xml = etree.tostring(
            root,
            encoding="UTF-8",
            xml_declaration=True,
            pretty_print=False,
        ).decode("utf-8")
        self.verify(signed_xml, expected_cnpj=expected_cnpj)
        return NfeXmlSignatureResult(
            signed_xml=signed_xml,
            certificate=loaded,
            unsigned_checksum_sha256=self._sha256(xml_content),
            signed_checksum_sha256=self._sha256(signed_xml),
        )

    def sign_element(self, root, target, identifier, loaded):
        """Apply the NF-e signature profile to infNFe or infEvento."""
        digest_value = base64.b64encode(
            hashlib.sha1(self._canonicalize(target)).digest()
        ).decode("ascii")
        signature = self._signature_element(
            root,
            identifier=identifier,
            digest_value=digest_value,
            certificate=loaded.certificate,
        )
        signed_info = signature.find(f"{{{self.DS_NS}}}SignedInfo")
        signature_bytes = loaded.private_key.sign(
            self._canonicalize(signed_info),
            padding.PKCS1v15(),
            hashes.SHA1(),
        )
        signature.find(
            f"{{{self.DS_NS}}}SignatureValue"
        ).text = base64.b64encode(signature_bytes).decode("ascii")

    def verify(
        self,
        signed_xml: str,
        *,
        expected_cnpj: str,
    ) -> None:
        root = self._parse(signed_xml)
        inf_nfe = self._inf_nfe(root)
        self._validate_issuer(inf_nfe, expected_cnpj)
        signature = root.find(f"{{{self.DS_NS}}}Signature")
        if signature is None:
            raise NfeXmlSignatureError(
                "O XML não contém o grupo Signature."
            )
        reference = signature.find(
            f"./{{{self.DS_NS}}}SignedInfo/{{{self.DS_NS}}}Reference"
        )
        if reference is None or reference.get("URI") != f"#{inf_nfe.get('Id')}":
            raise NfeXmlSignatureError(
                "A assinatura não referencia o infNFe informado."
            )

        digest_node = reference.find(f"{{{self.DS_NS}}}DigestValue")
        expected_digest = base64.b64encode(
            hashlib.sha1(self._canonicalize(inf_nfe)).digest()
        ).decode("ascii")
        if digest_node is None or digest_node.text != expected_digest:
            raise NfeXmlDigestError(
                "O DigestValue da assinatura não corresponde ao infNFe."
            )

        certificate_node = signature.find(
            f".//{{{self.DS_NS}}}X509Certificate"
        )
        signature_value_node = signature.find(
            f"{{{self.DS_NS}}}SignatureValue"
        )
        signed_info = signature.find(f"{{{self.DS_NS}}}SignedInfo")
        if (
            certificate_node is None
            or not certificate_node.text
            or signature_value_node is None
            or not signature_value_node.text
            or signed_info is None
        ):
            raise NfeXmlSignatureError(
                "A assinatura XML está incompleta."
            )
        try:
            certificate = x509.load_der_x509_certificate(
                base64.b64decode(certificate_node.text, validate=True)
            )
            certificate_cnpj = self.certificate_inspector.extract_cnpj(
                certificate
            )
            if not self.certificate_inspector.matches_issuer(certificate_cnpj, expected_cnpj):
                raise NfeXmlSignatureError(
                    "O certificado embutido não pertence ao emitente."
                )
            certificate.public_key().verify(
                base64.b64decode(signature_value_node.text, validate=True),
                self._canonicalize(signed_info),
                padding.PKCS1v15(),
                hashes.SHA1(),
            )
        except NfeXmlSignatureError:
            raise
        except (
            InvalidSignature,
            ValueError,
            TypeError,
            FiscalCertificateError,
        ) as exc:
            raise NfeXmlSignatureError(
                "A verificação criptográfica da assinatura XML falhou."
            ) from exc

    def _signature_element(
        self,
        root: etree._Element,
        *,
        identifier: str,
        digest_value: str,
        certificate: x509.Certificate,
    ) -> etree._Element:
        def element(
            parent: etree._Element,
            name: str,
            text: str | None = None,
            **attributes: str,
        ) -> etree._Element:
            node = etree.SubElement(
                parent,
                f"{{{self.DS_NS}}}{name}",
                **attributes,
            )
            node.text = text
            return node

        signature = etree.SubElement(
            root,
            f"{{{self.DS_NS}}}Signature",
            nsmap={None: self.DS_NS},
        )
        signed_info = element(signature, "SignedInfo")
        element(
            signed_info,
            "CanonicalizationMethod",
            Algorithm=self.CANONICALIZATION_ALGORITHM,
        )
        element(
            signed_info,
            "SignatureMethod",
            Algorithm=self.SIGNATURE_ALGORITHM,
        )
        reference = element(
            signed_info,
            "Reference",
            URI=f"#{identifier}",
        )
        transforms = element(reference, "Transforms")
        element(
            transforms,
            "Transform",
            Algorithm=self.ENVELOPED_SIGNATURE_ALGORITHM,
        )
        element(
            transforms,
            "Transform",
            Algorithm=self.CANONICALIZATION_ALGORITHM,
        )
        element(
            reference,
            "DigestMethod",
            Algorithm=self.DIGEST_ALGORITHM,
        )
        element(reference, "DigestValue", digest_value)
        element(signature, "SignatureValue")
        key_info = element(signature, "KeyInfo")
        x509_data = element(key_info, "X509Data")
        certificate_der = certificate.public_bytes(serialization.Encoding.DER)
        element(
            x509_data,
            "X509Certificate",
            base64.b64encode(certificate_der).decode("ascii"),
        )
        return signature

    def _parse(self, xml_content: str) -> etree._Element:
        parser = etree.XMLParser(
            resolve_entities=False,
            load_dtd=False,
            no_network=True,
            remove_blank_text=False,
        )
        try:
            root = etree.fromstring(
                str(xml_content or "").encode("utf-8"),
                parser=parser,
            )
        except etree.XMLSyntaxError as exc:
            raise NfeXmlSignatureError(
                "O XML informado não está bem formado."
            ) from exc
        if (
            etree.QName(root).namespace != self.NFE_NS
            or etree.QName(root).localname != "NFe"
        ):
            raise NfeXmlSignatureError(
                "A raiz do documento deve ser NFe no namespace oficial."
            )
        return root

    def _inf_nfe(self, root: etree._Element) -> etree._Element:
        inf_nfe = root.find(f"{{{self.NFE_NS}}}infNFe")
        if inf_nfe is None:
            raise NfeXmlSignatureError(
                "O XML não contém o elemento infNFe."
            )
        return inf_nfe

    @staticmethod
    def _canonicalize(element: etree._Element) -> bytes:
        # Materialize the in-scope namespaces on the subtree root. libxml2's
        # subtree C14N can otherwise inject xmlns="" on descendants that inherit
        # the default namespace. A full document pass also keeps C14N inclusive.
        fragment = etree.fromstring(
            etree.tostring(element, encoding="UTF-8", with_tail=False),
            parser=etree.XMLParser(resolve_entities=False, load_dtd=False, no_network=True),
        )
        return etree.tostring(
            fragment,
            method="c14n",
            exclusive=False,
            with_comments=False,
        )

    @staticmethod
    def _sha256(value: str) -> str:
        return hashlib.sha256(value.encode("utf-8")).hexdigest()

    def _validate_issuer(self, inf_nfe: etree._Element, expected_cnpj: str) -> str:
        identifier = str(inf_nfe.get("Id") or "")
        if not re.fullmatch(r"NFe[0-9]{44}", identifier):
            raise NfeXmlSignatureError(
                "O atributo Id de infNFe deve conter NFe seguido da chave de 44 dígitos."
            )
        expected = normalize_cnpj(expected_cnpj)
        issuer = inf_nfe.findtext(f"{{{self.NFE_NS}}}emit/{{{self.NFE_NS}}}CNPJ")
        if issuer != expected:
            raise NfeXmlSignatureError(
                "O CNPJ do XML não corresponde ao emitente esperado."
            )
        # Chave: cUF (2), AAMM (4), CNPJ do estabelecimento (14), ...
        if identifier.removeprefix("NFe")[6:20] != expected:
            raise NfeXmlSignatureError(
                "O CNPJ da chave de acesso não corresponde ao emitente esperado."
            )
        return identifier
