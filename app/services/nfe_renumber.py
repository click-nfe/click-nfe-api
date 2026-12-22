"""Replace a reservation atomically. Old artifacts stay attached to the archived draft."""
from copy import deepcopy
from datetime import datetime
from uuid import uuid4

from app.extensions import db
from app.models.import_process import NfeDraft, NfeDraftItem, NfeXmlVersion
from app.models.nfe_issuance import NfeIssuance, NfeIssuanceEvent
from app.services.nfe_number_service import NfeNumberSequenceService


def _check_issuance(draft):
    # The transmitter must change 'signed' to 'submission_pending' before sending.
    # Taking this lock and retiring an unused signature prevents a concurrent send.
    rows = NfeIssuance.query.filter_by(nfe_draft_id=draft.id).populate_existing().with_for_update().all()
    versions = NfeXmlVersion.query.filter_by(nfe_draft_id=draft.id).all()
    if len(rows) > 1 or any(v.protocol_number or v.xml_type not in ("unsigned", "signed") for v in versions):
        raise ValueError("Há protocolo ou histórico incompatível com troca de numeração.")
    signed = [v for v in versions if v.xml_type == "signed"]
    if not rows:
        if signed or draft.status not in ("draft", "validation_failed", "ready_for_xml", "xml_generated"):
            raise ValueError("Confira a assinatura e a situação da nota antes de alterar a numeração.")
        return None
    row = rows[0]
    if (row.status not in ("signed", "rejected") or not signed or not draft.access_key
            or row.access_key != draft.access_key or row.number != draft.number
            or row.organization_id != draft.organization_id or row.importer_id != draft.importer_id
            or row.series not in NfeNumberSequenceService.series_aliases(draft.series)
            or row.environment != draft.environment or row.model != draft.model
            or row.protocol_number or row.authorized_at or row.cancelled_at or row.protocols
            or any(a.protocol_number or a.status in ("started", "unknown", "timed_out") for a in row.attempts)):
        raise ValueError("Emissão pendente, concluída ou inconsistente. Consulte a situação na etapa 9.")
    sends = [a for a in row.attempts if a.operation in ("authorization", "receipt_query", "protocol_query", "cancellation")]
    if row.status == "signed":
        if sends or row.receipt_number or row.submitted_at or draft.status != "signed":
            raise ValueError("Há indícios de envio anterior. Consulte a situação na etapa 9.")
    elif not (row.rejection_code == "539" and len(sends) == 1 and sends[0].operation == "authorization"
              and sends[0].status == "succeeded" and sends[0].response_code == "539" and sends[0].finished_at):
        raise ValueError("Após o envio, a troca exige rejeição 539 confirmada e sem pendências.")
    return row


def replace_number(service, draft_id, data):
    draft = service._lock_numbered_draft(draft_id)
    previous = {"series": draft.series, "number": draft.number, "updated_at": service._iso(draft.updated_at)}
    if not draft.number or data.get("replace") != previous or data.get("confirmed") is not True:
        raise ValueError("Reserva alterada ou não confirmada. Atualize a página e confira a nota.")
    series, number = data.get("series"), data.get("number")
    sequence = NfeNumberSequenceService(service.current_user)
    aliases = sequence.series_aliases(series)
    if type(number) is not int or not 1 <= number <= 999999999:
        raise ValueError("Número inválido.")
    if number == draft.number and draft.series in aliases:
        raise ValueError("Escolha uma série ou um número diferente.")
    doc = draft.planned_document
    if (not doc or doc.document_plan.status != "planned" or doc.organization_id != draft.organization_id
            or doc.document_plan.import_process_id != draft.import_process_id
            or service._latest_active_document_draft(doc) != draft or draft.environment != "production"
            or draft.model != "55" or draft.status in ("authorized", "transmitted", "cancelled")):
        raise ValueError("Apenas a NF-e ativa do plano pode ser renumerada.")
    issuance = _check_issuance(draft)
    sequence.reserve_next_number(client_id=draft.importer_id, environment=draft.environment,
                                 model=draft.model, series=series, requested=number)
    now, new_id = datetime.utcnow(), uuid4()
    current = {"series": str(int(series)), "number": number}
    reason = f"Substituição da reserva por série {current['series']}, nº {number}."
    event = service._draft_audit_event(
        section="numbering", reason=reason, changed_at=now,
        previous={**previous, "draft_id": str(draft.id), "access_key": draft.access_key},
        current={**current, "draft_id": str(new_id)},
    )
    payload = deepcopy(draft.fiscal_payload)
    payload.setdefault("audit_trail", []).append(event)
    archived = deepcopy(payload)
    archived["numbering_disposition"] = {
        "status": "duplicate_539" if issuance and issuance.status == "rejected" else "pending_inutilization_review",
        "number": draft.number, "series": draft.series, "access_key": draft.access_key,
    }
    draft.fiscal_payload = archived
    draft.deleted_at = draft.updated_at = now
    draft.deletion_mode, draft.deletion_reason, draft.deleted_by_user_id = "archived", reason, service.user_id
    if issuance and issuance.status == "signed":
        issuance.status = "failed"
        issuance.last_error_code = "REPLACED_BEFORE_SUBMISSION"
        issuance.updated_at = now
        issuance.lock_version += 1
        db.session.add(NfeIssuanceEvent(nfe_issuance_id=issuance.id, previous_status="signed",
                       current_status="failed", reason=reason, actor_user_id=service.user_id, created_at=now))
    identification = payload.setdefault("document", {})
    for field in ("access_key", "aamm", "cnf", "check_digit", "issue_datetime"):
        identification.pop(field, None)
    identification.update(current)
    replacement = NfeDraft(
        id=new_id, organization_id=draft.organization_id, import_process_id=draft.import_process_id,
        importer_id=draft.importer_id, duimp_snapshot_id=draft.duimp_snapshot_id, planned_document=doc,
        model=draft.model, purpose=draft.purpose, operation_type=draft.operation_type,
        environment=draft.environment, fiscal_payload=payload, created_at=now, updated_at=now, **current,
    )
    # Copy persisted line-level overrides, including classification, precision and tax snapshots.
    for item in draft.items:
        values = {col.name: deepcopy(getattr(item, col.name)) for col in NfeDraftItem.__table__.columns
                  if col.name not in {"id", "nfe_draft_id", "created_at", "updated_at"}}
        replacement.items.append(NfeDraftItem(**values, created_at=now, updated_at=now))
    db.session.add(replacement)
    validation = service.validate_nfe_payload(payload)
    replacement.validation_errors = validation.errors or None
    replacement.validation_warnings = validation.warnings or None
    replacement.status = "ready_for_xml" if validation.is_valid else "validation_failed"
    doc.status = "draft_ready" if validation.is_valid else "correction_required"
    doc.updated_at = now
    process = draft.import_process
    process.updated_at = now
    if process.status not in ("transmission_pending", "transmitted"):
        process.status = "draft_ready" if validation.is_valid else "draft_validation_failed"
    db.session.flush()
    return replacement
