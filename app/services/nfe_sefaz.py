"""SOAP 1.2 NF-e 4.00 transport. One signed NF-e is sent per synchronous lot."""

from __future__ import annotations

import hashlib
import json
import os
import re
import socket
import ssl
import tempfile
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

import requests
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.serialization import pkcs12
from lxml import etree

from .nfe_access_key_service import NfeAccessKeyService
from .nfe_icms import validate_regime
from .nfe_payment import payment_errors
from .nfe_technical_contact import REQUIRED, TechnicalContactError, validate_group
from .fiscal_certificate import CertificateMaterial, FiscalCertificateError

NS = "http://www.portalfiscal.inf.br/nfe"
SOAP = "http://www.w3.org/2003/05/soap-envelope"
_ICP_BRASIL_HOSTS = {
    "33": {"nfe.svrs.rs.gov.br", "nfe-homologacao.svrs.rs.gov.br"},
    "35": {"nfe.fazenda.sp.gov.br", "homologacao.nfe.fazenda.sp.gov.br"},
    "41": {"nfe.sefa.pr.gov.br", "homologacao.nfe.sefa.pr.gov.br"},
}
# Public ICP-Brasil v10 root and AC SOLUTI SSL EV G4 intermediate. Scope by cUF + host.
_ICP_BRASIL_CA = Path(__file__).resolve().parents[1] / "resources" / "sefaz" / "sp-icp-brasil.pem"


class SefazConfigurationError(ValueError):
    pass


class SefazTransportError(Exception):
    """The request may have reached SEFAZ. Reconcile before any retransmission."""

    def __init__(self, message: str, *, reason="transport", http_status=None):
        super().__init__(message)
        self.reason = reason
        self.http_status = http_status

    def status_message(self) -> str:
        """Only for consStatServ. Never expose response bodies or exception text."""
        if self.reason == "http":
            return f"O serviço de status da SEFAZ respondeu com HTTP {self.http_status}."
        return {
            "tls_server": "A Click não conseguiu validar o certificado HTTPS do serviço da SEFAZ.",
            "tls_ca": "A Click não conseguiu preparar a cadeia de confiança HTTPS da SEFAZ.",
            "tls": "Falha na conexão segura com a SEFAZ. Verifique a negociação TLS e a cadeia do A1.",
            "timeout": "O tempo de espera pela consulta de status da SEFAZ foi excedido.",
            "dns": "A Click não conseguiu resolver o endereço do serviço da SEFAZ.",
            "connection": "Não foi possível conectar ao serviço de status da SEFAZ.",
            "local_a1": "Não foi possível preparar o certificado A1 para a conexão com a SEFAZ.",
            "soap_fault": "O serviço de status da SEFAZ retornou uma falha SOAP.",
            "xml": "O serviço de status da SEFAZ retornou uma resposta ilegível.",
            "missing_result": "A resposta não contém o resultado da consulta de status da SEFAZ.",
            "environment": "O ambiente da resposta da SEFAZ difere do ambiente consultado.",
            "missing_code": "A resposta de status da SEFAZ não contém cStat.",
        }.get(self.reason, "Não foi possível confirmar a disponibilidade da SEFAZ.")


def _causes(exc):
    # requests e urllib3 encapsulam a causa do handshake e da resolução de nomes.
    cause = exc
    for _ in range(8):
        yield cause
        cause = cause.__cause__ or cause.__context__
        if cause is None:
            break


def _connection_reason(exc):
    if isinstance(exc, (requests.Timeout, TimeoutError)):
        return "timeout"
    for cause in _causes(exc):
        if isinstance(cause, ssl.SSLCertVerificationError):
            return "tls_server"
        if isinstance(cause, socket.gaierror):
            return "dns"
    if isinstance(exc, (requests.exceptions.SSLError, ssl.SSLError)):
        return "tls"
    if isinstance(exc, requests.ConnectionError):
        return "connection"
    return "transport"


def transport_detail(exc):
    """Códigos do sistema, sem URLs, dados do certificado ou mensagem bruta."""
    for cause in _causes(exc):
        if isinstance(cause, ssl.SSLCertVerificationError):
            return f"verify_code:{getattr(cause, 'verify_code', None)}"
        if isinstance(cause, ssl.SSLError):
            return getattr(cause, "reason", None) or "SSL"
        if isinstance(cause, OSError) and cause.errno is not None:
            return f"errno:{cause.errno}"
    return "-"


@dataclass(frozen=True)
class SefazReply:
    code: str
    message: str
    receipt: str | None = None
    protocol: str | None = None
    access_key: str | None = None
    environment: str | None = None
    protocol_xml: str | None = None
    checksum: str = ""


def allowed_production_states(setting: str) -> set[str]:
    """Require explicit UF opt-in. Unknown entries fail closed, including wildcards."""
    ufs = {value.strip().upper() for value in (setting or "").split(",") if value.strip()}
    codes = NfeAccessKeyService.UF_CODE_MAP
    if not ufs <= codes.keys():
        raise SefazConfigurationError("UF inválida em NFE_SEFAZ_PRODUCTION_UFS.")
    return {codes[uf] for uf in ufs}


def require_supported_state(state):
    if state not in NfeAccessKeyService.UF_CODE_MAP.values():
        raise SefazConfigurationError("UF do emitente desconhecida.")


def _xml(data: bytes | str):
    parser = etree.XMLParser(resolve_entities=False, load_dtd=False, no_network=True)
    return etree.fromstring(data.encode() if isinstance(data, str) else data, parser)


def signed_identity(signed_xml: str, *, expected_environment: str = "1") -> tuple[str, str, str]:
    root = _xml(signed_xml)
    inf = root.find(f"{{{NS}}}infNFe")
    key = (inf.get("Id") or "").removeprefix("NFe") if inf is not None else ""
    state = root.findtext(f".//{{{NS}}}ide/{{{NS}}}cUF") or ""
    environment = root.findtext(f".//{{{NS}}}ide/{{{NS}}}tpAmb") or ""
    if not re.fullmatch(r"\d{44}", key) or not re.fullmatch(r"\d{2}", state):
        raise SefazConfigurationError("Chave ou UF ausente do XML assinado.")
    if expected_environment not in {"1", "2"} or environment != expected_environment:
        raise SefazConfigurationError(f"Ambiente do XML incompatível com o serviço (tpAmb={expected_environment}).")
    issuer_uf = root.findtext(f".//{{{NS}}}emit/{{{NS}}}enderEmit/{{{NS}}}UF")
    if NfeAccessKeyService.UF_CODE_MAP.get(issuer_uf) != state or not key.startswith(state):
        raise SefazConfigurationError("A UF da chave difere da UF do emitente.")
    return key, state, environment


def check_technical_contact(xml, state, key):
    if state not in REQUIRED:
        return
    try:
        validate_group(_xml(xml).find(f"{{{NS}}}infNFe"), state, key)
    except TechnicalContactError as exc:
        raise SefazConfigurationError(str(exc)) from exc


def check_signed_icms(signed_xml: str) -> None:
    root = _xml(signed_xml)
    ns = {"n": NS}
    crt = root.findtext(".//n:emit/n:CRT", namespaces=ns)
    for index, item in enumerate(root.findall(".//n:det", ns), 1):
        group = item.find("n:imposto/n:ICMS/*", ns)
        if group is None:
            continue  # Item sem ICMS, por exemplo ISSQN.
        csosn = group.findtext("n:CSOSN", namespaces=ns)
        try:
            validate_regime(crt, group.findtext("n:CST", namespaces=ns), csosn)
        except ValueError as exc:
            raise SefazConfigurationError(f"Item {index}: {exc}") from exc
        if csosn:
            expected = "ICMSSN900" if csosn == "900" else "ICMSSN102"
            if group.tag != f"{{{NS}}}{expected}":
                raise SefazConfigurationError(f"Item {index}: grupo de ICMS incompatível com o CSOSN.")


def check_signed_payments(signed_xml: str) -> None:
    # Verifique o conteúdo que de fato seria enviado, sem reescrever a assinatura.
    for index, detail in enumerate(_xml(signed_xml).iterfind(f".//{{{NS}}}detPag"), 1):
        errors = payment_errors(
            detail.findtext(f"{{{NS}}}tPag"), detail.findtext(f"{{{NS}}}xPag"),
            detail.findtext(f"{{{NS}}}vPag"),
        )
        if errors:
            raise SefazConfigurationError(f"Pagamento {index}: {errors[0]['message']}")


def parse_reply(payload: bytes, expected_key: str, *, kind: str, expected_environment: str = "1") -> SefazReply:
    try:
        root = _xml(payload)
        if root.find(f".//{{{SOAP}}}Fault") is not None:
            raise SefazTransportError("A SEFAZ retornou uma falha SOAP; consulte a chave.", reason="soap_fault")
        tag = {"authorization": "retEnviNFe", "receipt": "retConsReciNFe", "protocol": "retConsSitNFe", "status": "retConsStatServ"}[kind]
        result = root.find(f".//{{{NS}}}{tag}")
        if result is None and root.tag == f"{{{NS}}}{tag}":
            result = root
        if result is None:
            raise SefazTransportError("Resposta SEFAZ sem o retorno esperado; consulte a chave.", reason="missing_result")
        code = result.findtext(f"{{{NS}}}cStat") or ""
        message = result.findtext(f"{{{NS}}}xMotivo") or ""
        environment = result.findtext(f"{{{NS}}}tpAmb")
        if environment != expected_environment or not code:
            raise SefazTransportError(
                "Ambiente ou código SEFAZ inválido; consulte a chave.",
                reason="environment" if environment != expected_environment else "missing_code",
            )
        if kind == "status":
            return SefazReply(code=code, message=message, environment=environment)
        receipt = result.findtext(f".//{{{NS}}}nRec")
        protocol = result.find(f".//{{{NS}}}protNFe")
        info = protocol.find(f"{{{NS}}}infProt") if protocol is not None else None
        if info is not None:
            if kind in {"authorization", "receipt"} and code != "104":
                raise SefazTransportError("Resultado do lote incompatível com o protocolo; consulte a chave.")
            detail_code = info.findtext(f"{{{NS}}}cStat")
            if kind == "protocol" and detail_code in {"100", "150"} and code not in {"100", "150"}:
                raise SefazTransportError("Situação atual da chave não confirma a autorização; confira na SEFAZ.")
            code = detail_code
            if not code:
                raise SefazTransportError("Protocolo sem resultado; consulte a chave.")
            message = info.findtext(f"{{{NS}}}xMotivo") or message
            key = info.findtext(f"{{{NS}}}chNFe")
            if key != expected_key:
                raise SefazTransportError("Chave do protocolo não corresponde ao XML enviado.")
            environment = info.findtext(f"{{{NS}}}tpAmb")
            if environment != expected_environment:
                raise SefazTransportError("Protocolo retornado em ambiente diferente.")
        else:
            key = None
        number = info.findtext(f"{{{NS}}}nProt") if info is not None else None
        if code in {"100", "150"} and (not number or protocol is None):
            raise SefazTransportError("Autorização sem protocolo verificável; consulte a chave.")
        return SefazReply(
            code=code, message=message, receipt=receipt, protocol=number,
            access_key=key, environment=environment,
            protocol_xml=etree.tostring(protocol, encoding="unicode") if protocol is not None else None,
            checksum=hashlib.sha256(payload).hexdigest(),
        )
    except (etree.XMLSyntaxError, ValueError, KeyError) as exc:
        raise SefazTransportError("Resposta SEFAZ ilegível; consulte a chave.", reason="xml") from exc


def authorized_xml(signed_xml: str, reply: SefazReply) -> str:
    if reply.code not in {"100", "150"} or not reply.protocol_xml:
        raise ValueError("Autorização sem protocolo.")
    root = etree.Element(f"{{{NS}}}nfeProc", nsmap={None: NS}, versao="4.00")
    root.append(_xml(signed_xml))
    root.append(_xml(reply.protocol_xml))
    return etree.tostring(root, encoding="UTF-8", xml_declaration=True).decode()


class SefazClient:
    environment = "1"

    def __init__(self, endpoints: dict, *, timeout: float = 20, session=None):
        self.endpoints = endpoints
        self.timeout = timeout
        self.session = session or requests.Session()

    @classmethod
    def from_config(cls, config):
        from app.models.sefaz_endpoint import SefazEndpoint

        endpoints = {
            row.cuf: {
                "authorization": row.authorization_url,
                "receipt": row.receipt_url,
                "protocol": row.protocol_url,
            }
            for row in SefazEndpoint.query.filter_by(active=True).all()
        }
        raw = config.get("NFE_SEFAZ_PRODUCTION_ENDPOINTS_JSON") or "{}"
        try:
            overrides = json.loads(raw) if isinstance(raw, str) else raw
        except (TypeError, ValueError) as exc:
            raise SefazConfigurationError("Configuração de endpoints SEFAZ inválida.") from exc
        if not isinstance(overrides, dict) or any(
            not isinstance(state, str) or not isinstance(values, dict)
            for state, values in overrides.items()
        ):
            raise SefazConfigurationError("Configuração de endpoints SEFAZ inválida.")
        # Explicit overrides are useful when an authorizer changes an endpoint.
        # Do not enable a state deliberately disabled in the catalog.
        for state, values in overrides.items():
            if state not in endpoints:
                raise SefazConfigurationError(f"cUF {state} não está ativo no catálogo SEFAZ.")
            endpoints[state].update(values)
        return cls(endpoints, timeout=float(config.get("NFE_SEFAZ_TIMEOUT_SECONDS", 20)))

    def endpoint(self, state: str, operation: str) -> str:
        url = (self.endpoints.get(state) or {}).get(operation)
        parsed = urlsplit(url or "")
        if parsed.scheme != "https" or not parsed.netloc or parsed.username or parsed.password or parsed.fragment:
            raise SefazConfigurationError(f"Endpoint HTTPS de {operation} não configurado para cUF {state}.")
        return url

    def _server_tls_options(self, state, endpoint, directory):
        """Extend server trust only for an official UF/host pair on HTTPS port 443."""
        url = urlsplit(endpoint)
        if (url.scheme != "https" or url.hostname not in _ICP_BRASIL_HOSTS.get(state, ())
                or url.port not in (None, 443)):
            return {}
        # Explicit trust stores are managed by the operator, including CA directories.
        if getattr(self.session, "trust_env", True) and (
            os.getenv("REQUESTS_CA_BUNDLE") or os.getenv("CURL_CA_BUNDLE")
        ):
            return {}
        if isinstance(getattr(self.session, "verify", None), (str, os.PathLike)):
            return {}
        bundle = Path(directory) / "server-ca.pem"
        try:
            bundle.write_bytes(Path(requests.certs.where()).read_bytes() + b"\n" + _ICP_BRASIL_CA.read_bytes())
        except OSError as exc:
            raise SefazTransportError("Cadeia HTTPS da SEFAZ indisponível.", reason="tls_ca") from exc
        return {"verify": str(bundle)}

    def authorize(self, signed_xml: str, material: CertificateMaterial) -> SefazReply:
        key, state, _ = signed_identity(signed_xml, expected_environment=self.environment)
        require_supported_state(state)
        check_technical_contact(signed_xml, state, key)
        check_signed_icms(signed_xml)
        payload = etree.Element(f"{{{NS}}}enviNFe", nsmap={None: NS}, versao="4.00")
        etree.SubElement(payload, f"{{{NS}}}idLote").text = str(int.from_bytes(os.urandom(6), "big"))
        etree.SubElement(payload, f"{{{NS}}}indSinc").text = "1"
        payload.append(_xml(signed_xml))
        return self._request("authorization", "NFeAutorizacao4", "nfeAutorizacaoLote", payload, state, key, material)

    def query_receipt(self, key: str, state: str, receipt: str, material: CertificateMaterial) -> SefazReply:
        payload = etree.Element(f"{{{NS}}}consReciNFe", nsmap={None: NS}, versao="4.00")
        etree.SubElement(payload, f"{{{NS}}}tpAmb").text = self.environment
        etree.SubElement(payload, f"{{{NS}}}nRec").text = receipt
        return self._request("receipt", "NFeRetAutorizacao4", "nfeRetAutorizacaoLote", payload, state, key, material)

    def query_protocol(self, key: str, state: str, material: CertificateMaterial, *, raw=False) -> SefazReply | bytes:
        payload = etree.Element(f"{{{NS}}}consSitNFe", nsmap={None: NS}, versao="4.00")
        etree.SubElement(payload, f"{{{NS}}}tpAmb").text = self.environment
        etree.SubElement(payload, f"{{{NS}}}xServ").text = "CONSULTAR"
        etree.SubElement(payload, f"{{{NS}}}chNFe").text = key
        return self._request("protocol", "NFeConsultaProtocolo4", "nfeConsultaNF", payload, state, key, material, raw=raw)

    def service_status(self, state, material):
        payload = etree.Element(f"{{{NS}}}consStatServ", nsmap={None: NS}, versao="4.00")
        for tag, value in (("tpAmb", self.environment), ("cUF", state), ("xServ", "STATUS")):
            etree.SubElement(payload, f"{{{NS}}}{tag}").text = value
        return self._request("status", "NFeStatusServico4", "nfeStatusServicoNF", payload, state, "", material)

    def _request(self, operation, service, method, payload, state, key, material, *, raw=False):
        endpoint = self.endpoint(state, operation)
        namespace = f"{NS}/wsdl/{service}"
        # Inclusive C14N includes any ancestor prefix in infNFe and SignedInfo.
        # Scope the SOAP and WSDL namespaces as defaults, shadowed by enviNFe.
        envelope = etree.Element(f"{{{SOAP}}}Envelope", nsmap={None: SOAP})
        body = etree.SubElement(envelope, f"{{{SOAP}}}Body")
        call = etree.SubElement(body, f"{{{namespace}}}nfeDadosMsg", nsmap={None: namespace})
        call.append(payload)
        preparing_a1 = True
        try:
            private_key, certificate, chain = pkcs12.load_key_and_certificates(material.pkcs12_bytes, material.password)
            if not private_key or not certificate:
                raise FiscalCertificateError("A1 sem chave e certificado para TLS.")
            with tempfile.TemporaryDirectory(prefix="nfe-sefaz-") as directory:
                cert_path, key_path = Path(directory) / "cert.pem", Path(directory) / "key.pem"
                cert_path.write_bytes(certificate.public_bytes(serialization.Encoding.PEM) + b"".join(c.public_bytes(serialization.Encoding.PEM) for c in chain or []))
                key_path.write_bytes(private_key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
                os.chmod(key_path, 0o600)
                preparing_a1 = False
                response = self.session.post(
                    endpoint, data=etree.tostring(envelope, encoding="UTF-8", xml_declaration=True),
                    headers={"Content-Type": f'application/soap+xml; charset=utf-8; action="{namespace}/{method}"'},
                    cert=(str(cert_path), str(key_path)), timeout=self.timeout,
                    allow_redirects=False,
                    **self._server_tls_options(state, endpoint, directory),
                )
            if response.status_code != 200:
                reason = "http"
                if operation == "status" and response.status_code == 500:
                    try:
                        if _xml(response.content).find(f".//{{{SOAP}}}Fault") is not None:
                            reason = "soap_fault"
                    except etree.XMLSyntaxError:
                        pass
                raise SefazTransportError(
                    f"SEFAZ retornou HTTP {response.status_code}; consulte a chave.",
                    reason=reason, http_status=response.status_code,
                )
            if raw:
                return response.content
            try:
                return parse_reply(response.content, key, kind=operation, expected_environment=self.environment)
            except SefazTransportError as exc:
                exc.http_status = response.status_code
                raise
        except (requests.RequestException, OSError, ValueError) as exc:
            if isinstance(exc, SefazConfigurationError):
                raise
            raise SefazTransportError(
                "Falha de comunicação com a SEFAZ; consulte a chave.",
                reason="local_a1" if preparing_a1 else _connection_reason(exc),
            ) from exc


class HomologationClient(SefazClient):
    environment = "2"

    @classmethod
    def from_config(cls, config):
        from app.models.sefaz_endpoint import SefazAuthorizerServices, SefazEndpoint

        pairs = SefazEndpoint.query.join(
            SefazAuthorizerServices, SefazEndpoint.authorizer == SefazAuthorizerServices.authorizer,
        ).add_entity(SefazAuthorizerServices).filter(SefazEndpoint.active.is_(True))
        endpoints = {
            uf.cuf: {operation: getattr(authorizer, f"hom_{operation}_url")
                     for operation in ("authorization", "receipt", "protocol", "status")}
            for uf, authorizer in pairs
        }
        return cls(endpoints, timeout=float(config.get("NFE_SEFAZ_TIMEOUT_SECONDS", 20)))


def status_client(config, state, environment):
    """A consulta de disponibilidade não precisa de URL de autorização."""
    from app.models.sefaz_endpoint import SefazAuthorizerServices, SefazEndpoint

    require_supported_state(state)
    if environment not in {"homologacao", "producao"}:
        raise SefazConfigurationError("Ambiente de consulta inválido.")
    authorizer = SefazAuthorizerServices.query.join(
        SefazEndpoint, SefazEndpoint.authorizer == SefazAuthorizerServices.authorizer,
    ).filter(SefazEndpoint.cuf == state, SefazEndpoint.active.is_(True)).first()
    if not authorizer:
        raise SefazConfigurationError("Autorizador não configurado para esta UF.")
    if environment == "homologacao":
        cls, url = HomologationClient, authorizer.hom_status_url
    else:
        cls, url = SefazClient, authorizer.production_status_url
    client = cls({state: {"status": url}}, timeout=float(config.get("NFE_SEFAZ_TIMEOUT_SECONDS", 20)))
    client.endpoint(state, "status")
    return client
