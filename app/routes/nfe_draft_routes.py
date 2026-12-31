from time import monotonic
from uuid import uuid4

from flask import Blueprint, Response, current_app, g, jsonify
from marshmallow import ValidationError

from ..auth import admin_required, auth_required, has_admin_tag
from ..models.nfe_issuance import NfeCorrection
from ..services import nfe_cce
from ..services.nfe_cce_pdf import render_correction
from ..services.nfe_renumber import replace_number
from ..extensions import db
from ..models.import_process import NfeDraftItem, NfeXmlVersion
from ..schemas.import_process import (
    GenerateXmlSchema,
    DeleteNfeDraftSchema,
    NfeDraftTaxAdjustmentSchema,
    NfeDraftItemSchema,
    NfeDraftSchema,
    NfeXmlVersionSchema,
    UpdateNfeDraftSchema,
    UpdateNfeDraftItemSchema,
)
from ..schemas.fiscal_certificate import SignNfeXmlSchema
from ..services.fiscal_certificate import (
    FiscalCertificateError,
    certificate_vault_from_config,
)
from ..services.import_process import ImportNfeService
from ..services.nfe_xml_signer import NfeXmlSignatureError, NfeXmlSigner
from ..services.nfe_danfe_preview import (
    DanfePreviewError, render_danfe_preview, render_unnumbered_danfe_preview,
)
from ..services.nfe_danfe import DanfeError, render_authorized_danfe
from ..services.nfe_sefaz import SefazClient, SefazConfigurationError, SefazTransportError, transport_detail
from ..services.nfe_sefaz_issuance import SefazIssuanceService
from ..services.nfe_xsd_validator import (
    NfeXsdConfigurationError,
    NfeXsdValidator,
)
from .route_helpers import (
    bad_request_response,
    json_payload,
    uuid_or_404,
    validation_error_response,
)


nfe_draft_bp = Blueprint("nfe_drafts", __name__, url_prefix="/nfe-drafts")

nfe_draft_schema = NfeDraftSchema()
nfe_draft_item_schema = NfeDraftItemSchema()
nfe_xml_version_schema = NfeXmlVersionSchema()


def _service() -> ImportNfeService:
    return ImportNfeService(
        current_user=g.current_user,
        xsd_validator=NfeXsdValidator(
            schema_path=current_app.config.get("NFE_XSD_PATH")
        ),
        certificate_vault=certificate_vault_from_config(current_app.config),
        xml_signer=(
            current_app.config.get("NFE_XML_SIGNER")
            or NfeXmlSigner()
        ),
    )


def _draft_and_xml_version(draft_id: str, xml_version_id: str):
    draft_uuid = uuid_or_404(draft_id)
    xml_version_uuid = uuid_or_404(xml_version_id)
    service = _service()
    draft = (
        service.nfe_draft_query_for_current_user()
        .filter_by(id=draft_uuid)
        .first_or_404()
    )
    xml_version = NfeXmlVersion.query.filter_by(
        id=xml_version_uuid,
        nfe_draft_id=draft.id,
    ).first_or_404()
    return service, draft, xml_version


def _sefaz_service():
    config = current_app.config
    return SefazIssuanceService(
        _service(), config.get("NFE_SEFAZ_CLIENT") or SefazClient.from_config(config),
        enabled=config.get("NFE_SEFAZ_TRANSMISSION_ENABLED", False),
        production_ufs=config.get("NFE_SEFAZ_PRODUCTION_UFS", ""),
        pilot_importers=config.get("NFE_SEFAZ_PILOT_IMPORTER_IDS", ""),
        pilot_draft_id=config.get("NFE_SEFAZ_PILOT_DRAFT_ID", ""),
    )


@nfe_draft_bp.get("/<draft_id>/sefaz")
@auth_required
def get_sefaz_status(draft_id: str):
    service = _sefaz_service()
    draft = service.drafts.nfe_draft_query_for_current_user().filter_by(id=uuid_or_404(draft_id)).first_or_404()
    return jsonify(service.status(draft))


@nfe_draft_bp.post("/<draft_id>/sefaz/connection/<environment>")
@admin_required
def check_sefaz_connection(draft_id: str, environment: str):
    started = monotonic()
    try:
        service = _sefaz_service()
        draft = service.drafts.nfe_draft_query_for_current_user().filter_by(id=uuid_or_404(draft_id)).first_or_404()
        return jsonify(service.check_connection(draft, environment, current_app.config))
    except SefazTransportError as exc:
        reference = uuid4().hex[:16]
        current_app.logger.error(
            "SEFAZ status failed reference=%s environment=%s cuf=%s reason=%s "
            "upstream_http=%s cause=%s detail=%s elapsed_ms=%d",
            reference, environment, (draft.access_key or "")[:2], exc.reason,
            exc.http_status, type(exc.__cause__).__name__ if exc.__cause__ else "-",
            transport_detail(exc), (monotonic() - started) * 1000,
        )
        return jsonify({
            "error": "sefaz_status_unavailable",
            "reference": reference,
            "reason": exc.reason,
            "upstream_http": exc.http_status,
            "message": f"{exc.status_message()} Nenhuma NF-e foi enviada neste teste.",
        }), 503
    except (NfeXsdConfigurationError, ValueError) as exc:
        return bad_request_response(exc)


@nfe_draft_bp.post("/<draft_id>/sefaz/transmit")
@admin_required
def transmit_sefaz(draft_id: str):
    service = _sefaz_service()
    draft = service.drafts.nfe_draft_query_for_current_user().filter_by(id=uuid_or_404(draft_id)).first_or_404()
    try:
        return jsonify(service.transmit(draft))
    except SefazTransportError as exc:
        return jsonify({"error": "sefaz_outcome_unknown", "message": str(exc), "status": service.status(draft)}), 503
    except (SefazConfigurationError, FiscalCertificateError, NfeXmlSignatureError, ValueError) as exc:
        db.session.rollback()
        return bad_request_response(exc)


@nfe_draft_bp.post("/<draft_id>/sefaz/reconcile")
@admin_required
def reconcile_sefaz(draft_id: str):
    service = _sefaz_service()
    draft = service.drafts.nfe_draft_query_for_current_user().filter_by(id=uuid_or_404(draft_id)).first_or_404()
    try:
        return jsonify(service.reconcile(draft))
    except SefazTransportError as exc:
        return jsonify({"error": "sefaz_query_failed", "message": str(exc), "status": service.status(draft)}), 503
    except (SefazConfigurationError, FiscalCertificateError, ValueError) as exc:
        db.session.rollback()
        return bad_request_response(exc)


@nfe_draft_bp.get("/<draft_id>/sefaz/authorized-xml")
@auth_required
def download_authorized_nfe(draft_id: str):
    service = _sefaz_service()
    draft = service.drafts.nfe_draft_query_for_current_user().filter_by(id=uuid_or_404(draft_id)).first_or_404()
    status = service.status(draft)
    if status["status"] != "authorized" or not status["authorized_xml_version_id"]:
        return bad_request_response(ValueError("NF-e ainda não autorizada."))
    xml = NfeXmlVersion.query.filter_by(id=uuid_or_404(status["authorized_xml_version_id"]), nfe_draft_id=draft.id).first_or_404()
    return Response(xml.xml_content, content_type="application/xml; charset=utf-8", headers={
        "Content-Disposition": f'attachment; filename="NFe-{xml.access_key}-autorizada.xml"',
        "Cache-Control": "no-store",
    })


@nfe_draft_bp.get("/<draft_id>/sefaz/danfe")
@auth_required
def download_authorized_danfe(draft_id: str):
    service = _sefaz_service()
    draft = service.drafts.nfe_draft_query_for_current_user().filter_by(id=uuid_or_404(draft_id)).first_or_404()
    status = service.status(draft)
    if status["status"] != "authorized" or not status["authorized_xml_version_id"]:
        return bad_request_response(ValueError("O DANFE exige NF-e autorizada pela SEFAZ."))
    xml = NfeXmlVersion.query.filter_by(
        id=uuid_or_404(status["authorized_xml_version_id"]), nfe_draft_id=draft.id,
    ).first_or_404()
    try:
        pdf = render_authorized_danfe(
            xml.xml_content, expected_key=status["access_key"],
            expected_protocol=status["protocol_number"],
        )
    except DanfeError as exc:
        return bad_request_response(exc)
    return Response(pdf, content_type="application/pdf", headers={
        "Content-Disposition": f'attachment; filename="DANFE-{xml.access_key}.pdf"',
        "Cache-Control": "no-store",
        "X-Content-Type-Options": "nosniff",
    })


@nfe_draft_bp.get("/<draft_id>")
@auth_required
def get_nfe_draft(draft_id: str):
    draft_uuid = uuid_or_404(draft_id)
    service = _service()
    draft = (
        service.nfe_draft_query_for_current_user()
        .filter_by(id=draft_uuid)
        .first_or_404()
    )
    detail = service.get_nfe_draft_detail(draft)
    return jsonify(
        {
            "draft": nfe_draft_schema.dump(detail["draft"]),
            "items": nfe_draft_item_schema.dump(detail["items"], many=True),
            "xmlVersions": nfe_xml_version_schema.dump(
                detail["xml_versions"], many=True
            ),
            "auditTrail": detail["audit_trail"],
            "reviewedRecipient": detail["reviewed_recipient"],
        }
    )


@nfe_draft_bp.patch("/<draft_id>")
@auth_required
def update_nfe_draft(draft_id: str):
    draft_uuid = uuid_or_404(draft_id)
    service = _service()
    draft = (
        service.nfe_draft_query_for_current_user()
        .filter_by(id=draft_uuid)
        .with_for_update()
        .first_or_404()
    )

    try:
        payload = UpdateNfeDraftSchema().load(json_payload())
        detail = service.update_draft_metadata(draft, payload)
        preview = payload.get("pr_reconciliation", {}).get("action") == "preview"
        if preview:
            db.session.refresh(draft)
        else:
            db.session.commit()
        response = jsonify(
            {
                "draft": nfe_draft_schema.dump(detail["draft"]),
                "items": nfe_draft_item_schema.dump(
                    detail["items"], many=True
                ),
                "validation": detail["validation"],
                "requires_new_xml": detail["requires_new_xml"],
            }
        )
        if preview:
            db.session.rollback()
        return response
    except ValidationError as exc:
        db.session.rollback()
        return validation_error_response(exc)
    except ValueError as exc:
        db.session.rollback()
        return bad_request_response(exc)


@nfe_draft_bp.post("/<draft_id>/validate")
@auth_required
def validate_nfe_draft(draft_id: str):
    draft_uuid = uuid_or_404(draft_id)
    service = _service()
    draft = (
        service.nfe_draft_query_for_current_user()
        .filter_by(id=draft_uuid)
        .first_or_404()
    )

    try:
        validation = service.validate_draft(draft)
        db.session.commit()
        return jsonify(validation.to_dict())
    except ValueError as exc:
        db.session.rollback()
        return bad_request_response(exc)


@nfe_draft_bp.patch("/<draft_id>/items/<item_id>")
@auth_required
def update_nfe_draft_item(draft_id: str, item_id: str):
    draft_uuid = uuid_or_404(draft_id)
    item_uuid = uuid_or_404(item_id)
    service = _service()
    draft = (
        service.nfe_draft_query_for_current_user()
        .filter_by(id=draft_uuid)
        .first_or_404()
    )
    item = NfeDraftItem.query.filter_by(
        id=item_uuid, nfe_draft_id=draft.id
    ).first_or_404()

    try:
        payload = UpdateNfeDraftItemSchema().load(json_payload())
        item = service.update_draft_item(draft, item, payload)
        db.session.commit()
        return jsonify(nfe_draft_item_schema.dump(item))
    except ValidationError as exc:
        db.session.rollback()
        return validation_error_response(exc)
    except ValueError as exc:
        db.session.rollback()
        return bad_request_response(exc)


@nfe_draft_bp.patch("/<draft_id>/items/<item_id>/tax-adjustment")
@auth_required
def adjust_nfe_draft_item_tax(draft_id: str, item_id: str):
    draft_uuid = uuid_or_404(draft_id)
    item_uuid = uuid_or_404(item_id)
    service = _service()
    draft = (
        service.nfe_draft_query_for_current_user()
        .filter_by(id=draft_uuid)
        .first_or_404()
    )
    item = NfeDraftItem.query.filter_by(
        id=item_uuid, nfe_draft_id=draft.id
    ).first_or_404()

    try:
        payload = NfeDraftTaxAdjustmentSchema().load(json_payload())
        detail = service.adjust_draft_item_tax(draft, item, payload)
        db.session.commit()
        return jsonify(
            {
                "draft": nfe_draft_schema.dump(detail["draft"]),
                "item": nfe_draft_item_schema.dump(detail["item"]),
                "validation": detail["validation"],
                "audit": detail["audit"],
                "requires_new_xml": detail["requires_new_xml"],
            }
        )
    except ValidationError as exc:
        db.session.rollback()
        return validation_error_response(exc)
    except ValueError as exc:
        db.session.rollback()
        return bad_request_response(exc)


@nfe_draft_bp.delete("/<draft_id>")
@nfe_draft_bp.post("/<draft_id>/remove")
@auth_required
def delete_nfe_draft(draft_id: str):
    draft_uuid = uuid_or_404(draft_id)
    service = _service()
    draft = (
        service.nfe_draft_query_for_current_user()
        .filter_by(id=draft_uuid)
        .first_or_404()
    )
    try:
        payload = DeleteNfeDraftSchema().load(json_payload())
        result = service.soft_delete_draft(draft, reason=payload["reason"])
        db.session.commit()
        return jsonify(result)
    except ValidationError as exc:
        db.session.rollback()
        return validation_error_response(exc)
    except ValueError as exc:
        db.session.rollback()
        return bad_request_response(exc)


@nfe_draft_bp.put("/<draft_id>/number")
@auth_required
def assign_draft_number(draft_id: str):
    data = json_payload()
    try:
        if "replace" in data:
            if not has_admin_tag(g.current_user):
                return jsonify({"message": "Apenas Admin pode substituir uma reserva."}), 403
            draft = replace_number(_service(), uuid_or_404(draft_id), data)
        else:
            draft = _service().assign_draft_number(uuid_or_404(draft_id), data.get("series"), data.get("number"))
        db.session.commit()
        return jsonify({"draft_id": str(draft.id), "series": draft.series, "number": draft.number})
    except ValueError as exc:
        db.session.rollback()
        return bad_request_response(exc)


@nfe_draft_bp.post("/<draft_id>/generate-access-key")
@auth_required
def generate_nfe_draft_access_key(draft_id: str):
    draft_uuid = uuid_or_404(draft_id)

    try:
        result = _service().generate_access_key_for_draft(draft_uuid)
        db.session.commit()
    except ValueError as exc:
        db.session.rollback()
        return bad_request_response(exc)

    return jsonify(
        {
            "draft_id": str(result["draft"].id),
            "number": result["draft"].number,
            "access_key": result["access_key"]["access_key"],
            "cUF": result["access_key"]["cUF"],
            "AAMM": result["access_key"]["AAMM"],
            "CNPJ": result["access_key"]["CNPJ"],
            "model": result["access_key"]["model"],
            "series": result["access_key"]["series"],
            "tpEmis": result["access_key"]["tpEmis"],
            "cNF": result["access_key"]["cNF"],
            "cDV": result["access_key"]["cDV"],
            "validation": result["validation"],
        }
    )


@nfe_draft_bp.post("/<draft_id>/generate-xml")
@auth_required
def generate_nfe_unsigned_xml(draft_id: str):
    draft_uuid = uuid_or_404(draft_id)
    service = _service()
    draft = (
        service.nfe_draft_query_for_current_user()
        .filter_by(id=draft_uuid)
        .first_or_404()
    )

    try:
        GenerateXmlSchema().load(json_payload())
        row = service.generate_unsigned_xml(draft)
        db.session.commit()
        return jsonify(nfe_xml_version_schema.dump(row)), 201
    except ValidationError as exc:
        db.session.rollback()
        return validation_error_response(exc)
    except ValueError as exc:
        db.session.rollback()
        return bad_request_response(exc)


@nfe_draft_bp.get("/<draft_id>/xml-versions")
@auth_required
def list_nfe_xml_versions(draft_id: str):
    draft_uuid = uuid_or_404(draft_id)
    service = _service()
    draft = (
        service.nfe_draft_query_for_current_user()
        .filter_by(id=draft_uuid)
        .first_or_404()
    )
    rows = (
        NfeXmlVersion.query.filter(NfeXmlVersion.nfe_draft_id == draft.id)
        .order_by(NfeXmlVersion.version_number.desc())
        .all()
    )
    return jsonify(nfe_xml_version_schema.dump(rows, many=True))


@nfe_draft_bp.get(
    "/<draft_id>/xml-versions/<xml_version_id>/download"
)
@auth_required
def download_nfe_xml_version(draft_id: str, xml_version_id: str):
    _, _, xml_version = _draft_and_xml_version(draft_id, xml_version_id)
    xml_type = getattr(xml_version.xml_type, "value", xml_version.xml_type)
    xml_type = str(xml_type).lower()
    identifier = xml_version.access_key or str(xml_version.id)
    filename = (
        f"NFe-{identifier}-{xml_type}-v{xml_version.version_number}.xml"
    )
    return Response(
        xml_version.xml_content,
        status=200,
        content_type="application/xml; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "X-NFe-Xml-Version": str(xml_version.version_number),
        },
    )


@nfe_draft_bp.get("/<draft_id>/unnumbered-xml/download")
@auth_required
def download_unnumbered_diagnostic_xml(draft_id: str):
    service = _service()
    draft = service.get_nfe_draft_or_404(uuid_or_404(draft_id))
    try:
        xml = service.build_unnumbered_diagnostic_xml(draft)
    except ValueError as exc:
        return bad_request_response(exc)
    return Response(
        xml,
        content_type="application/xml; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="RASCUNHO-SEM-NUMERO-{draft.id}.xml"',
            "Cache-Control": "no-store",
        },
    )


@nfe_draft_bp.get("/<draft_id>/unnumbered-xml/danfe-preview")
@auth_required
def download_unnumbered_danfe_preview(draft_id: str):
    service = _service()
    draft = service.get_nfe_draft_or_404(uuid_or_404(draft_id))
    try:
        xml = service.build_unnumbered_diagnostic_xml(draft)
        pdf = render_unnumbered_danfe_preview(xml)
    except (ValueError, DanfePreviewError) as exc:
        return bad_request_response(exc)
    return Response(
        pdf,
        content_type="application/pdf",
        headers={
            "Content-Disposition": f'attachment; filename="Previa-DANFE-SEM-NUMERO-{draft.id}.pdf"',
            "Cache-Control": "no-store",
        },
    )


@nfe_draft_bp.get("/<draft_id>/xml-versions/<xml_version_id>/danfe-preview")
@auth_required
def download_danfe_preview(draft_id: str, xml_version_id: str):
    _, _, xml_version = _draft_and_xml_version(draft_id, xml_version_id)
    xml_type = getattr(xml_version.xml_type, "value", xml_version.xml_type)
    if str(xml_type).lower() not in {"signed", "unsigned"} or xml_version.xsd_valid is not True:
        return bad_request_response(
            ValueError("A prévia em PDF exige um XML válido no XSD.")
        )
    try:
        pdf = render_danfe_preview(xml_version.xml_content)
    except DanfePreviewError as exc:
        return bad_request_response(exc)
    identifier = xml_version.access_key or str(xml_version.id)
    return Response(
        pdf,
        content_type="application/pdf",
        headers={
            "Content-Disposition": (
                f'attachment; filename="Previa-DANFE-{identifier}.pdf"'
            ),
            "Cache-Control": "no-store",
        },
    )


@nfe_draft_bp.post(
    "/<draft_id>/xml-versions/<xml_version_id>/validate-xsd"
)
@auth_required
def validate_nfe_xml_version_xsd(draft_id: str, xml_version_id: str):
    service, draft, xml_version = _draft_and_xml_version(
        draft_id,
        xml_version_id,
    )
    try:
        result = service.validate_xml_version(draft, xml_version)
        db.session.commit()
    except NfeXsdConfigurationError as exc:
        db.session.rollback()
        return (
            jsonify(
                {
                    "error": "xsd_schema_unavailable",
                    "message": str(exc),
                }
            ),
            503,
        )
    except ValueError as exc:
        db.session.rollback()
        return bad_request_response(exc)

    return jsonify(
        {
            "xml_version_id": str(xml_version.id),
            "nfe_draft_id": str(draft.id),
            "version_number": xml_version.version_number,
            "xml_type": getattr(
                xml_version.xml_type,
                "value",
                xml_version.xml_type,
            ),
            "xsd_valid": xml_version.xsd_valid,
            "xsd_errors": xml_version.xsd_errors,
            **result.to_dict(),
        }
    )


@nfe_draft_bp.post(
    "/<draft_id>/xml-versions/<xml_version_id>/sign"
)
@admin_required
def sign_nfe_xml_version(draft_id: str, xml_version_id: str):
    service, draft, xml_version = _draft_and_xml_version(
        draft_id,
        xml_version_id,
    )
    try:
        payload = SignNfeXmlSchema().load(json_payload())
        result = service.sign_xml_version(
            draft,
            xml_version,
            certificate_id=payload.get("certificate_id"),
        )
        db.session.commit()
    except ValidationError as exc:
        db.session.rollback()
        return validation_error_response(exc)
    except NfeXsdConfigurationError as exc:
        db.session.commit()
        return (
            jsonify(
                {
                    "error": "xsd_schema_unavailable",
                    "message": str(exc),
                }
            ),
            503,
        )
    except (
        FiscalCertificateError,
        NfeXmlSignatureError,
    ) as exc:
        db.session.commit()
        return (
            jsonify(
                {
                    "error": "nfe_signature_error",
                    "message": str(exc),
                }
            ),
            422,
        )
    except ValueError as exc:
        db.session.rollback()
        return bad_request_response(exc)

    signed_version = result["xml_version"]
    issuance = result["issuance"]
    certificate = result["certificate"]
    status_code = 200 if result["replayed"] else 201
    return (
        jsonify(
            {
                "xml_version": nfe_xml_version_schema.dump(signed_version),
                "issuance": {
                    "id": str(issuance.id),
                    "status": issuance.status,
                    "certificate_id": str(certificate.id),
                    "access_key": issuance.access_key,
                },
                "certificate": {
                    "id": str(certificate.id),
                    "issuer_cnpj": certificate.issuer_cnpj,
                    "certificate_cnpj": certificate.certificate_cnpj,
                    "fingerprint_sha256": (
                        certificate.certificate_fingerprint_sha256
                    ),
                    "valid_until": (
                        certificate.valid_until.isoformat()
                        if certificate.valid_until
                        else None
                    ),
                },
                "replayed": result["replayed"],
            }
        ),
        status_code,
    )


def _correction_context(draft_id):
    service = _sefaz_service()
    draft = service.drafts.nfe_draft_query_for_current_user().filter_by(id=uuid_or_404(draft_id)).first_or_404()
    return service, draft


@nfe_draft_bp.get("/<draft_id>/sefaz/corrections")
@auth_required
def list_corrections(draft_id):
    service, draft = _correction_context(draft_id)
    try:
        return jsonify(nfe_cce.summary(service, draft)), 200, {"Cache-Control": "no-store"}
    except ValueError as exc:
        return bad_request_response(exc)


@nfe_draft_bp.post("/<draft_id>/sefaz/corrections")
@admin_required
def register_correction(draft_id):
    service, draft = _correction_context(draft_id)
    payload = json_payload()
    action = payload.get("action")
    if action not in ("send", "reconcile"):
        return bad_request_response(ValueError("Ação de CC-e inválida."))
    try:
        return jsonify(nfe_cce.submit(service, draft, payload, reconcile=action == "reconcile"))
    except (ValueError, FiscalCertificateError) as exc:
        db.session.rollback()
        return bad_request_response(exc)


@nfe_draft_bp.get("/<draft_id>/sefaz/corrections/<event_id>/<any(xml,pdf):kind>")
@auth_required
def download_correction(draft_id, event_id, kind):
    _, draft = _correction_context(draft_id)
    try:
        issue = nfe_cce.invoice(draft)
    except ValueError as exc:
        return bad_request_response(exc)
    row = NfeCorrection.query.filter_by(
        id=uuid_or_404(event_id), nfe_issuance_id=issue.id, status="registered",
    ).filter(NfeCorrection.processed_xml.isnot(None)).first_or_404()
    content = row.processed_xml.encode("utf-8") if kind == "xml" else render_correction(issue, row)
    return Response(content, mimetype=f"application/{kind}", headers={
        "Content-Disposition": f'attachment; filename="CCe-{issue.access_key}-{row.sequence:02d}.{kind}"',
        "Cache-Control": "no-store",
    })
