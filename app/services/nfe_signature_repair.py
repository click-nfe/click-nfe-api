"""Maintenance operation for signed XMLs affected by legacy C14N, before any submission."""
from datetime import datetime
from hashlib import sha256

from sqlalchemy import func

from app.extensions import db
from app.models.import_process import NfeXmlVersion
from app.models.nfe_issuance import NfeIssuance, NfeIssuanceAttempt, NfeIssuanceEvent, NfeProtocol
from app.services.nfe_sefaz import signed_identity, check_signed_payments
from app.services.nfe_xml_signer import NfeXmlDigestError


def _checksum(row):
    return sha256(row.xml_content.encode()).hexdigest()


def repair_signature(service, *, client_id, draft_id, key, version, source_sha256, apply, execution):
    """Caller owns the transaction. Never submit or update the original XML rows."""
    def require(ok, reason):
        if not ok:
            raise ValueError(reason)

    draft = service.nfe_draft_query_for_current_user().filter_by(
        id=draft_id, importer_id=client_id, access_key=key, status="signed", environment="production",
    ).with_for_update().one_or_none()
    require(draft, "Rascunho de produção assinado não encontrado para esta organização, chave e cliente.")
    issuance = NfeIssuance.query.filter_by(
        organization_id=draft.organization_id, importer_id=client_id, nfe_draft_id=draft.id,
        import_process_id=draft.import_process_id, access_key=key, status="signed", environment="production",
    ).with_for_update().one_or_none()
    require(issuance and issuance.certificate_id and issuance.number == draft.number == int(key[25:34])
            and int(issuance.series) == int(draft.series) == int(key[22:25]) and key[20:22] == "55",
            "Emissão, série ou número divergente.")
    require(not any((issuance.submitted_at, issuance.authorized_at, issuance.cancelled_at,
                     issuance.receipt_number, issuance.protocol_number, issuance.rejection_code))
            and not NfeProtocol.query.filter_by(nfe_issuance_id=issuance.id).first()
            and not NfeIssuanceAttempt.query.filter_by(nfe_issuance_id=issuance.id).filter(
                NfeIssuanceAttempt.operation.notin_(("signature", "service_status", "xsd_validation"))
            ).first(), "Há tentativa, recibo ou protocolo. Não altere a assinatura; consulte a emissão.")

    rows = NfeXmlVersion.query.filter_by(nfe_draft_id=draft.id)
    require(rows.with_entities(func.max(NfeXmlVersion.version_number)).scalar() == version
            and not rows.filter(NfeXmlVersion.xml_type.notin_(("unsigned", "signed"))).first(),
            "Versão desatualizada ou existência de XML fiscal posterior.")
    pair = rows.filter_by(version_number=version, access_key=key, xsd_valid=True)
    source = pair.filter_by(xml_type="unsigned").one_or_none()
    old = pair.filter_by(xml_type="signed").one_or_none()
    require(source and old and _checksum(source) == source_sha256, "Par de XMLs ou hash de origem divergente.")
    certificate = service.certificate_registry.active_for(
        client_id=client_id, environment="production", certificate_id=issuance.certificate_id,
    )
    fingerprint = certificate.certificate_fingerprint_sha256
    audit = dict(unsigned_xml_version_id=str(source.id), signed_xml_version_id=str(old.id),
                 unsigned_checksum_sha256=source_sha256, signed_checksum_sha256=_checksum(old),
                 certificate_fingerprint_sha256=fingerprint)
    events = NfeIssuanceEvent.query.filter_by(nfe_issuance_id=issuance.id, current_status="signed")
    require(fingerprint and any(audit.items() <= (e.event_metadata or {}).items() for e in events),
            "A versão, o certificado ou os hashes não correspondem ao histórico da assinatura.")
    require(key[6:20] == certificate.issuer_cnpj and signed_identity(source.xml_content)[0] == key
            and signed_identity(old.xml_content)[0] == key, "Chave, ambiente ou emitente divergente.")
    check_signed_payments(source.xml_content)
    require(service.xsd_validator.validate(source.xml_content, allow_unsigned=True).is_valid,
            "O XML original não passou no XSD.")
    signer = service.xml_signer
    def content(xml):
        return signer._canonicalize(signer._inf_nfe(signer._parse(xml)))
    require(content(source.xml_content) == content(old.xml_content), "Conteúdo fiscal divergente.")
    try:
        signer.verify(old.xml_content, expected_cnpj=certificate.issuer_cnpj)
    except NfeXmlDigestError:
        invalid = True
    else:
        invalid = False
    report = dict(chave=key, versao=version, sha256_origem=source_sha256, assinatura_valida=not invalid,
                  corrigida=False, transmissao_iniciada=False)
    if not apply:
        return report
    require(invalid, "Assinatura já válida. Nenhuma nova versão necessária.")
    require(service._issuance_for_signature(draft=draft, xml_version=source, certificate=certificate).id
            == issuance.id, "A emissão não corresponde ao XML original.")
    # The fiscal guard normally refreshes the draft. Keep its stored payload untouched here.
    with db.session.no_autoflush:
        service.ensure_authorization_ready(draft)
        db.session.expire(draft, ["fiscal_payload"])

    new = NfeXmlVersion(
        nfe_draft_id=draft.id, version_number=version + 1, xml_type="unsigned",
        xml_content=source.xml_content, xsd_valid=True, xsd_errors=[], access_key=key,
        generated_by_user_id=service.user_id, generated_at=datetime.utcnow(),
    )
    db.session.add(new)
    db.session.flush()
    result = service._sign_and_record(draft, new, certificate, issuance, repair={
        **audit, "execution": execution, "previous_version": version, "reason": "legacy_c14n",
    })
    signed = result["xml_version"]
    require(certificate.certificate_fingerprint_sha256 == fingerprint
            and signed_identity(signed.xml_content)[0] == key
            and content(signed.xml_content) == content(source.xml_content),
            "O certificado ou os dados fiscais mudaram. Correção cancelada.")
    signer.verify(signed.xml_content, expected_cnpj=certificate.issuer_cnpj)
    issuance.lock_version += 1
    report.update(versao=signed.version_number, assinatura_valida=True, corrigida=True)
    return report
