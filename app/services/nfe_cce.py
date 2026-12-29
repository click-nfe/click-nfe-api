"""CC-e (110110), isolated from the original NF-e and its number sequence."""

import re
import secrets
from copy import deepcopy
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path
from zoneinfo import ZoneInfo

from lxml import etree
from sqlalchemy.exc import IntegrityError

from app.extensions import db
from app.models.import_process import FiscalEnvironment, NfeXmlType, NfeXmlVersion
from app.models.nfe_issuance import NfeCorrection, NfeIssuance
from app.services.fiscal_certificate import A1CertificateInspector
from app.services.nfe_sefaz import NS, SefazClient, SefazTransportError, _xml
from app.services.nfe_xml_signer import NfeXmlSigner

N = f"{{{NS}}}"
TYPE = "110110"
SCHEMAS = Path(__file__).resolve().parents[1] / "resources" / "cce"
EVENT_URLS = {
    "31": "https://nfe.fazenda.mg.gov.br/nfe2/services/NFeRecepcaoEvento4",
    "33": "https://nfe.svrs.rs.gov.br/ws/recepcaoevento/recepcaoevento4.asmx",
    "35": "https://nfe.fazenda.sp.gov.br/ws/nferecepcaoevento4.asmx",
    "41": "https://nfe.sefa.pr.gov.br/nfe/NFeRecepcaoEvento4",
}


@lru_cache
def layout():
    parser = etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False)
    doc = etree.parse(str(SCHEMAS / "leiauteCCe_v1.00.xsd"), parser)
    conditions = doc.xpath(
        '//xs:element[@name="xCondUso"]//xs:enumeration/@value',
        namespaces={"xs": "http://www.w3.org/2001/XMLSchema"},
    )[0]
    schema = etree.XMLSchema(etree.parse(str(SCHEMAS / "envCCe_v1.00.xsd"), parser))
    return schema, str(conditions)


def normalize(value):
    if not isinstance(value, str):
        raise ValueError("Informe a mensagem da carta.")
    text = " ".join(value.split())
    if not 15 <= len(text) <= 1000:
        raise ValueError("A correção precisa ter de 15 a 1.000 caracteres.")
    if not re.fullmatch(r"[ -~À-ÿ¡-¿]+", text):
        raise ValueError("Revise os caracteres especiais da correção.")
    return text


def signed_batch(key, sequence, text, loaded):
    schema, conditions = layout()
    root = etree.Element(N + "envEvento", nsmap={None: NS}, versao="1.00")
    etree.SubElement(root, N + "idLote").text = str(secrets.randbelow(10**15 - 1) + 1)
    event = etree.SubElement(root, N + "evento", versao="1.00")
    identifier = f"ID{TYPE}{key}{sequence:02d}"
    info = etree.SubElement(event, N + "infEvento", Id=identifier)
    timestamp = datetime.now(ZoneInfo("America/Sao_Paulo")).isoformat(timespec="seconds")
    for tag, value in (
        ("cOrgao", key[:2]), ("tpAmb", "1"), ("CNPJ", key[6:20]), ("chNFe", key),
        ("dhEvento", timestamp), ("tpEvento", TYPE), ("nSeqEvento", str(sequence)),
        ("verEvento", "1.00"),
    ):
        etree.SubElement(info, N + tag).text = value
    details = etree.SubElement(info, N + "detEvento", versao="1.00")
    etree.SubElement(details, N + "descEvento").text = "Carta de Correcao"
    etree.SubElement(details, N + "xCorrecao").text = normalize(text)
    etree.SubElement(details, N + "xCondUso").text = conditions
    NfeXmlSigner().sign_element(event, info, identifier, loaded)
    if not schema.validate(root):
        raise ValueError("A CC-e não passou na validação do XML. Confira os dados e a mensagem.")
    return root


class CorrectionClient(SefazClient):
    def __init__(self, base, state):
        super().__init__({state: {"event": EVENT_URLS[state], "protocol": base.endpoint(state, "protocol")}},
                         timeout=base.timeout, session=base.session)

    def send_event(self, batch, key, material):
        return self._request("event", "NFeRecepcaoEvento4", "nfeRecepcaoEvento", batch,
                             key[:2], key, material, raw=True)


def result_node(body, name, key):
    root = _xml(body)
    if root.getroottree().docinfo.doctype:
        raise ValueError("Retorno XML inválido.")
    nodes = list(root.iter(N + name))
    if len(nodes) != 1:
        raise ValueError("Resposta inválida da SEFAZ.")
    node = nodes[0]
    if node.findtext(N + "tpAmb") != "1" or node.findtext(N + "cOrgao", key[:2]) != key[:2]:
        raise ValueError("Ambiente ou UF divergente.")
    return node


def check_invoice(body, key):
    node = result_node(body, "retConsSitNFe", key)
    if node.findtext(N + "chNFe") != key or node.findtext(N + "cStat") not in {"100", "150"}:
        raise ValueError("A consulta não confirmou a autorização desta chave.")
    return node.findall(N + "procEventoNFe")


def find_receipt(row, key, body, *, query):
    batch = _xml(row.signed_xml)
    if query:
        for proc in check_invoice(body, key):
            event = proc.find(N + "evento")
            if event is None:
                continue
            info = event.find(N + "infEvento")
            if (info is not None and info.get("Id") == f"ID{TYPE}{key}{row.sequence:02d}"
                    and info.findtext(f"{N}detEvento/{N}xCorrecao") == row.correction
                    and event.findtext(".//{http://www.w3.org/2000/09/xmldsig#}SignatureValue")
                    == batch.findtext(".//{http://www.w3.org/2000/09/xmldsig#}SignatureValue")):
                return proc.find(N + "retEvento")
        return None
    result = result_node(body, "retEnvEvento", key)
    if result.findtext(N + "idLote") != batch.findtext(N + "idLote"):
        return None
    code = result.findtext(N + "cStat")
    if code in {"215", "225", "239", "242", "243", "252", "404", "493"} and not result.findall(N + "retEvento"):
        row.status, row.code = "rejected", code
        row.message = result.findtext(N + "xMotivo", "")[:500]
        row.response_xml = etree.tostring(result, encoding="unicode")
        return None
    if code != "128" or len(result.findall(N + "retEvento")) != 1:
        return None
    return result.find(N + "retEvento")


def apply_receipt(row, key, body, *, query=False):
    """Only an unambiguous, linked event can produce downloadable documents."""
    receipt = find_receipt(row, key, body, query=query)
    if receipt is None:
        return
    info = receipt.find(N + "infEvento")
    expected = {"tpAmb": "1", "chNFe": key, "tpEvento": TYPE,
                "nSeqEvento": str(row.sequence), "cOrgao": key[:2]}
    if info is None or any(info.findtext(N + tag) != value for tag, value in expected.items()):
        return
    code = info.findtext(N + "cStat", "")
    protocol = info.findtext(N + "nProt", "")
    date = info.findtext(N + "dhRegEvento", "")
    if code == "135":
        if not re.fullmatch(r"\d{15}(\d{2})?", protocol) or datetime.fromisoformat(date).tzinfo is None:
            return
        proc = etree.Element(N + "procEventoNFe", nsmap={None: NS}, versao="1.00")
        proc.append(_xml(row.signed_xml).find(N + "evento"))
        proc.append(deepcopy(receipt))
        row.processed_xml = etree.tostring(proc, encoding="unicode")
        row.status, row.protocol, row.registered_at = "registered", protocol, date
    elif not query and code not in {"136", "573", "999"} and re.fullmatch(r"[2-9]\d{2}|1\d{3}", code):
        row.status = "rejected"
    row.code, row.message = code[:8], info.findtext(N + "xMotivo", "")[:500]
    row.response_xml = etree.tostring(receipt, encoding="unicode")


def invoice(draft, lock=False):
    q = NfeIssuance.query.filter_by(
        nfe_draft_id=draft.id, organization_id=draft.organization_id, importer_id=draft.importer_id,
        status="authorized", environment=FiscalEnvironment.PRODUCTION.value, model="55", cancelled_at=None,
    )
    issue = (q.populate_existing().with_for_update() if lock else q).one_or_none()
    if (not issue or not issue.protocol_number or not re.fullmatch(r"[0-9]{44}", issue.access_key or "")
            or issue.access_key[20:22] != "55"
            or not NfeXmlVersion.query.filter_by(nfe_draft_id=draft.id, xml_type=NfeXmlType.AUTHORIZED.value,
                                                access_key=issue.access_key, protocol_number=issue.protocol_number).first()):
        raise ValueError("É necessário ter uma NF-e autorizada com XML e protocolo.")
    return issue


def history(issue):
    return (NfeCorrection.query.filter_by(nfe_issuance_id=issue.id)
            .order_by(NfeCorrection.sequence.desc(), NfeCorrection.created_at.desc()).all())


def next_sequence(rows):
    if any(row.status == "pending" for row in rows):
        return None
    last = max((row.sequence for row in rows if row.status == "registered"), default=0)
    return last + 1 if last < 20 else None


def summary(service, draft):
    issue = invoice(draft)
    rows = history(issue)
    state = issue.access_key[:2]
    reason = service._blocked_reason(draft, state) if state in EVENT_URLS else "CC-e indisponível nesta UF."
    return {
        "access_key": issue.access_key, "number": issue.number, "series": issue.series,
        "next_sequence": next_sequence(rows), "blocked_reason": reason,
        "events": [{
            "id": str(row.id), "sequence": row.sequence, "correction": row.correction,
            "status": row.status, "code": row.code, "message": row.message, "protocol": row.protocol,
            "registered_at": row.registered_at, "created_at": row.created_at.isoformat() + "Z",
        } for row in rows],
    }


def _credentials(service, issue):
    cert = service.drafts.certificate_registry.active_for(
        client_id=issue.importer_id, environment=FiscalEnvironment.PRODUCTION.value,
    )
    if cert.organization_id != issue.organization_id or cert.client_id != issue.importer_id:
        raise ValueError("Certificado incompatível com o emitente.")
    material = service.drafts.certificate_vault.resolve(
        provider=getattr(cert.provider, "value", cert.provider),
        certificate_ref=cert.certificate_ref, password_ref=cert.password_ref,
    )
    loaded = A1CertificateInspector().load(material, expected_cnpj=issue.access_key[6:20])
    return cert.id, material, loaded


def submit(service, draft, payload, *, reconcile=False):
    issue = invoice(draft, lock=True)
    key = issue.access_key
    state = key[:2]
    if state not in EVENT_URLS or service.client.environment != "1":
        raise ValueError("Autorizador da CC-e indisponível.")
    blocked = service._blocked_reason(draft, state)
    if blocked:
        raise ValueError(blocked)
    rows = history(issue)
    if payload.get("access_key") != key:
        raise ValueError("A chave mudou. Reabra a carta.")
    if reconcile:
        pending = next((r for r in rows if r.status == "pending" and str(r.id) == payload.get("id")), None)
        if not pending:
            raise ValueError("Não há envio pendente para esta carta.")
        row_id = pending.id
    else:
        sequence = next_sequence(rows)
        if (payload.get("confirmed") is not True or sequence is None
                or type(payload.get("sequence")) is not int or sequence != payload["sequence"]):
            raise ValueError("Reabra a carta, confira a sequência e confirme o envio.")
        correction = normalize(payload.get("correction"))
        last = next((r for r in rows if r.status == "registered"), None)
        if last and last.correction == correction:
            raise ValueError("Este texto já consta na última carta registrada.")

    client = CorrectionClient(service.client, state)
    cert_id, material, loaded = _credentials(service, issue)
    batch = None
    if not reconcile:
        # A different issuer application may have registered a correction or cancellation.
        try:
            remote = check_invoice(client.query_protocol(key, state, material, raw=True), key)
        except (etree.XMLSyntaxError, ValueError, SefazTransportError) as exc:
            raise ValueError("Não foi possível confirmar a autorização na SEFAZ. Nenhuma carta enviada.") from exc
        known = {r.protocol for r in rows if r.status == "registered"}
        for proc in remote:
            info = proc.find(f"{N}retEvento/{N}infEvento")
            if (info is not None and info.findtext(N + "tpEvento") == TYPE
                    and info.findtext(N + "nProt") not in known):
                raise ValueError("Existe outra CC-e fora da Click. Confira o histórico antes de prosseguir.")
        batch = signed_batch(key, sequence, correction, loaded)
        row = NfeCorrection(
            nfe_issuance_id=issue.id, sequence=sequence, status="pending", correction=correction,
            actor_user_id=service.drafts.user_id, certificate_id=cert_id,
            created_at=datetime.now(timezone.utc).replace(tzinfo=None),
            signed_xml=etree.tostring(batch, encoding="unicode"),
        )
        db.session.add(row)
        try:
            db.session.flush()
            row_id = row.id
            db.session.commit()
        except IntegrityError as exc:
            db.session.rollback()
            raise ValueError("Sequência já utilizada. Consulte o histórico.") from exc
    else:
        db.session.rollback()  # release the invoice lock before I/O

    try:
        body = (client.query_protocol(key, state, material, raw=True) if reconcile
                else client.send_event(batch, key, material))
        row = NfeCorrection.query.filter_by(id=row_id).populate_existing().with_for_update().one()
        if row.status == "pending":
            apply_receipt(row, key, body, query=reconcile)
        db.session.commit()
    except (ValueError, SefazTransportError, etree.XMLSyntaxError):
        # Never retry a POST or infer rejection from an inconclusive lookup.
        db.session.rollback()
    return summary(service, draft)
