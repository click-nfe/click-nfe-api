from datetime import datetime, timedelta
from io import BytesIO
from types import SimpleNamespace
from uuid import UUID
from xml.etree import ElementTree as ET
from zipfile import ZipFile

import jwt
import pytest
from pypdf import PdfReader

from app import create_app
from app.extensions import db
from app.models import Client, DuimpSnapshot, NfeDraft, Organization, User
from app.integrations.portal_unico import PortalUnicoApiError, PortalUnicoImporterRepresentationError, PortalUnicoServiceUnavailableError
from app.models.import_process import ExternalApiRequestLog, ImportProcess, ImportProcessStatus
from app.services.import_process import ImportNfeService
from app.models.nfe_issuance import (
    NfeAttemptStatus,
    NfeIssuance,
    NfeIssuanceAttempt,
    NfeIssuanceEvent,
)
from app.models.sefaz_endpoint import SefazAuthorizerServices, SefazEndpoint
from tests.helpers import StaticCertificateVault, certificate_material


class TestConfig:
    TESTING = True
    SECRET_KEY = "integration-test-secret"
    SQLALCHEMY_DATABASE_URI = "sqlite://"
    SQLALCHEMY_TRACK_MODIFICATIONS = False
    JWT_ACCESS_EXPIRES_SECONDS = 3600
    JWT_REFRESH_EXPIRES_SECONDS = 604800


@pytest.fixture
def api():
    app = create_app(TestConfig)
    app.config["NFE_CERTIFICATE_VAULT"] = StaticCertificateVault(
        certificate_material("00000000000191")
    )
    with app.app_context():
        db.create_all()
        organization = Organization(nome="Organização Teste", slug="org-teste")
        db.session.add(organization)
        db.session.flush()
        user = User(
            organization_id=organization.id,
            nome="Operador Teste",
            email="operador@example.invalid",
            role="admin",
            access_tags=["admin"],
            ativo=True,
        )
        user.set_password("test-password")
        client = Client(
            organization_id=organization.id,
            cnpj="00000000000191",
            razao_social="Importadora Teste Ltda",
            ativo=True,
        )
        db.session.add_all([user, client])
        db.session.commit()

        now = datetime.utcnow()
        token = jwt.encode(
            {
                "sub": str(user.id),
                "email": user.email,
                "role": user.role,
                "principal_type": "user",
                "type": "access",
                "iat": now,
                "exp": now + timedelta(hours=1),
            },
            app.config["SECRET_KEY"],
            algorithm="HS256",
        )
        yield app.test_client(), {"Authorization": f"Bearer {token}"}, str(client.id)
        db.session.remove()
        db.drop_all()


def test_sefaz_production_catalog_resolves_all_states_without_env_configuration(api):
    from migrations.versions.e62a7b9c104d_seed_sefaz_endpoints import _load_catalog
    from app.services.nfe_sefaz import SefazClient, SefazConfigurationError

    rows = _load_catalog()
    assert len(rows) == 27
    assert next(row for row in rows if row["uf"] == "SP")["authorizer"] == "SP"
    assert next(row for row in rows if row["uf"] == "CE")["authorizer"] == "SVRS"
    assert next(row for row in rows if row["uf"] == "MA")["authorizer"] == "SVAN"
    with api[0].application.app_context():
        db.session.add_all([SefazEndpoint(
            cuf=row["cuf"], uf=row["uf"], authorizer=row["authorizer"],
            authorization_url=row["authorization_url"], receipt_url=row["receipt_url"],
            protocol_url=row["protocol_url"], active=True, updated_at=datetime.utcnow(),
        ) for row in rows])
        db.session.commit()
        client = SefazClient.from_config({})
        assert len(client.endpoints) == 27
        assert client.endpoint("35", "authorization").endswith("nfeautorizacao4.asmx")
        assert client.endpoint("23", "receipt") == client.endpoint("12", "receipt")
        assert client.endpoint("21", "protocol").startswith("https://www.sefazvirtual.fazenda.gov.br/")

        db.session.query(SefazEndpoint).filter_by(cuf="35").update({"active": False})
        db.session.commit()
        with pytest.raises(SefazConfigurationError):
            SefazClient.from_config({"NFE_SEFAZ_PRODUCTION_ENDPOINTS_JSON": '{"35":{"authorization":"https://example.invalid"}}'})


@pytest.mark.parametrize(
    ("failure", "status", "error_code"),
    [
        (PortalUnicoApiError("Versão indisponível", status_code=422, error_code="DUIMP_VERSION"), 502, "DUIMP_VERSION"),
        (PortalUnicoServiceUnavailableError("Portal em manutenção"), 503, "PortalUnicoServiceUnavailableError"),
        (RuntimeError("normalização falhou"), 500, "RuntimeError"),
        (PortalUnicoImporterRepresentationError("O usuário não representa o importador informado", status_code=403, error_code="DIMP-ER0002"), 422, "DIMP-ER0002"),
    ],
)
def test_duimp_fetch_failure_retains_diagnostic_after_rollback(
    api, monkeypatch, failure, status, error_code
):
    client, headers, importer_id = api
    created = client.post(
        "/import-processes",
        headers=headers,
        json={
            "importer_id": importer_id,
            "reference_code": "RETIFICADA-DIAGNOSTICO",
            "duimp_number": "26BR0002263407-0",
            "source": "manual",
        },
    )
    assert created.status_code == 201
    process_id = created.get_json()["id"]

    class FailingGateway:
        def fetch_duimp(self, **_kwargs):
            raise failure

    monkeypatch.setattr(
        ImportNfeService, "_duimp_gateway_for", lambda *_args, **_kwargs: FailingGateway()
    )
    result = client.post(
        f"/import-processes/{process_id}/duimp/fetch", headers=headers,
        json={"enrich_catalog": True},
    )
    assert result.status_code == status
    reference = result.get_json()["reference"]
    assert len(reference) == 16
    assert str(failure) not in result.get_json()["message"]
    if error_code == "DIMP-ER0002":
        assert result.get_json()["error"] == "portal_unico_importer_access_denied"
        assert "credencial" in result.get_json()["message"]
    with client.application.app_context():
        process = db.session.get(ImportProcess, UUID(process_id))
        assert process.status == ImportProcessStatus.DUIMP_FETCH_FAILED.value
        log = ExternalApiRequestLog.query.filter_by(
            import_process_id=process.id, correlation_id=reference
        ).one()
        assert log.success is False
        assert log.error_code == error_code
        assert log.request_payload["duimp_number"] == "26BR0002263407-0"
        assert log.response_payload is None


@pytest.mark.parametrize("holder", ["00000000000191", "00000000000272"])
@pytest.mark.parametrize(
    "uf, cuf, direct_reply, crt",
    [
        ("SP", "35", False, "3"), ("SP", "35", True, "3"),
        ("SC", "42", True, "3"), ("PR", "41", True, "3"),
        ("PR", "41", True, "1"),
    ],
    ids=["sp-timeout-consulta", "sp-autorizacao-sincrona", "sc-autorizacao-sincrona",
         "pr-autorizacao-sincrona", "pr-simples"],
)
def test_api_flow_from_manual_duimp_snapshot_to_unsigned_xml(api, holder, uf, cuf, direct_reply, crt, monkeypatch, caplog):
    client, headers, importer_id = api
    client.application.config["NFE_RESP_TEC_JSON"] = (
        '{"cnpj":"11222333000181","contato":"Teste","email":"dev@example.org","fone":"4130000000",'
        '"id_csrt":"01","csrt":"G8063VRTNDMO886SFNK5LDUDEI24XJ22YIPO"}'
    )

    profile = client.put(
        f"/clients/{importer_id}/fiscal-profile",
        headers=headers,
        json={
            "legal_name": "Importadora Teste Ltda",
            "cnpj": "00000000000191",
            "state_registration": "1234567890",
            "tax_regime": crt,
            "street": "Rua de Teste",
            "number": "100",
            "district": "Centro",
            "city_code": {"PR": "4106902", "SC": "4208203", "SP": "3550308"}[uf],
            "city_name": {"PR": "Curitiba", "SC": "Itajaí", "SP": "São Paulo"}[uf],
            "state": uf,
            "zip_code": "80000000",
            "country_code": "1058",
            "country_name": "Brasil",
        },
    )
    assert profile.status_code == 200

    process_response = client.post(
        "/import-processes",
        headers=headers,
        json={
            "importer_id": importer_id,
            "reference_code": "TESTE-DUIMP-001",
            "duimp_number": "26BR0000000000-1",
            "source": "manual",
        },
    )
    assert process_response.status_code == 201
    process_id = process_response.get_json()["id"]

    draft_response = client.post(
        f"/import-processes/{process_id}/nfe-draft/from-duimp",
        headers=headers,
        json={
            "environment": "production",
            "series": "1",
            "import_purpose": "resale",
            "duimp_payload": {
                "numero": "26BR0000000000-1",
                "versao": "1",
                "dataRegistro": "2026-07-14",
                "localDesembaraco": "0917800 - PORTO DE PARANAGUA",
                "ufDesembaraco": "PR",
                "dataDesembaraco": "2026-07-15",
                "viaTransporteCodigo": "1",
                "tipoIntermedio": "1",
                "modalidadeImportacao": "direct",
                "itens": [
                    {
                        "numeroItem": "1",
                        "codigoProduto": "PROD-001",
                        "descricao": "Produto sanitizado para teste",
                        "ncm": "87087090",
                        "quantidade": "12",
                        "unidade": "PECAS",
                        "valorProduto": "6054.39",
                        "valorUnitario": "504.5325",
                        "sequenciaAdicao": "1",
                        "codigoFabricante": "0000",
                        "codigoExportador": "EXP-TESTE-001",
                        "tributos": {
                            "ii": {"base": "6054.39", "rate": "18", "value": "1089.79"},
                            "ipi": {"base": "7144.18", "rate": "3.25", "value": "232.19"},
                            "pis": {"base": "6054.39", "rate": "3.12", "value": "188.90"},
                            "cofins": {"base": "6054.39", "rate": "14.37", "value": "870.02"},
                        },
                    }
                ],
            },
            "foreign_supplier": {
                "name": "Foreign Supplier Ltd",
                "foreign_id": "",
                "country_code": "1600",
                "country_name": "CHINA",
                "address": {
                    "street": "EXTERIOR",
                    "number": "0",
                    "district": "EXTERIOR",
                    "city_name": "EXTERIOR",
                },
            },
            "tax_configuration": {
                "icms_rate": "12",
                "icms_origin": "1",
                **({"icms_csosn": "900", "icms_tax_treatment_confirmed": True}
                   if crt == "1" else {"icms_cst": "90"}),
                "ipi_cst": "49",
                "pis_cst": "98",
                "cofins_cst": "98",
            },
            "additional_costs": {"afrmm": "53.46", "other": "35.36"},
        },
    )
    assert draft_response.status_code == 201, draft_response.get_json()
    draft_body = draft_response.get_json()
    assert draft_body["validation"]["valid"] is True
    draft_id = draft_body["draft"]["id"]

    # The client already has a padded series and the next fiscal number is 9.
    configured = client.put(f"/clients/{importer_id}/nfe-number-sequences", headers=headers, json={
        "environment": "production", "model": "55", "series": "001", "initial_number": 9,
    })
    assert configured.get_json()["current_number"] == 8
    assert draft_body["draft"]["number"] is None
    url = f"/nfe-drafts/{draft_id}/number"
    for number in [0, 8, 1000000000]:
        assert client.put(url, headers=headers, json={"number": number, "series": "1"}).status_code == 400
    saved = client.put(url, headers=headers, json={"number": 9, "series": "1"})
    assert saved.status_code == 200 and saved.get_json()["number"] == 9
    assert client.put(url, headers=headers, json={"number": 9, "series": "001"}).status_code == 200
    assert client.put(url, headers=headers, json={"number": 10, "series": "1"}).status_code == 400
    seqs = client.get(f"/clients/{importer_id}/nfe-number-sequences", headers=headers).get_json()
    assert len(seqs) == 1 and seqs[0]["last_reserved_number"] == 9

    key_response = client.post(
        f"/nfe-drafts/{draft_id}/generate-access-key",
        headers=headers,
        json={},
    )
    assert key_response.status_code == 200, key_response.get_json()
    assert key_response.get_json()["access_key"][22:34] == "001000000009"
    assert len(key_response.get_json()["access_key"]) == 44

    xml_response = client.post(
        f"/nfe-drafts/{draft_id}/generate-xml",
        headers=headers,
        json={},
    )
    assert xml_response.status_code == 201, xml_response.get_json()
    xml_body = xml_response.get_json()
    xml_version_id = xml_body["id"]
    xml = xml_body["xml_content"]
    assert "<serie>1</serie>" in xml and "<nNF>9</nNF>" in xml
    assert "<nDI>26BR00000000001</nDI>" in xml
    if crt == "1":
        assert "<CRT>1</CRT>" in xml
        assert "<ICMSSN900><orig>1</orig><CSOSN>900</CSOSN>" in xml
        assert "<ICMS90>" not in xml
    assert "<UF>EX</UF>" in xml
    assert "<Signature" not in xml
    assert ".000000-03:00" not in xml

    download_response = client.get(
        f"/nfe-drafts/{draft_id}/xml-versions/{xml_version_id}/download",
        headers=headers,
    )
    assert download_response.status_code == 200
    assert download_response.content_type == "application/xml; charset=utf-8"
    assert download_response.data.startswith(b"<?xml")
    assert b'"xml_content"' not in download_response.data
    assert (
        f"NFe-{xml_body['access_key']}-unsigned-v1.xml"
        in download_response.headers["Content-Disposition"]
    )
    unsigned_preview = client.get(
        f"/nfe-drafts/{draft_id}/xml-versions/{xml_version_id}/danfe-preview",
        headers=headers,
    )
    assert unsigned_preview.status_code == 400

    xsd_response = client.post(
        f"/nfe-drafts/{draft_id}/xml-versions/{xml_version_id}/validate-xsd",
        headers=headers,
        json={},
    )
    assert xsd_response.status_code == 200, xsd_response.get_json()
    xsd_body = xsd_response.get_json()
    assert xsd_body["xsd_valid"] is True
    assert xsd_body["xsd_errors"] == []
    unsigned_preview = client.get(
        f"/nfe-drafts/{draft_id}/xml-versions/{xml_version_id}/danfe-preview",
        headers=headers,
    )
    assert unsigned_preview.status_code == 200
    assert unsigned_preview.data.startswith(b"%PDF-")
    assert xsd_body["schema"] == {
        "package": "PL_010i_v1.02",
        "file": "nfe_v4.00.xsd",
    }

    versions_response = client.get(
        f"/nfe-drafts/{draft_id}/xml-versions",
        headers=headers,
    )
    assert versions_response.status_code == 200
    assert versions_response.get_json()[0]["xsd_valid"] is True
    assert versions_response.get_json()[0]["xsd_errors"] == []

    history_response = client.get(
        f"/import-processes/{process_id}/nfe-drafts",
        headers=headers,
    )
    assert history_response.status_code == 200
    history = history_response.get_json()["items"]
    assert len(history) == 1
    assert history[0]["id"] == draft_id
    assert history[0]["items_count"] == 1
    assert history[0]["access_key"] == xml_body["access_key"]
    assert history[0]["xml_versions"][0]["id"] == xml_version_id
    assert history[0]["xml_versions"][0]["xsd_valid"] is True
    assert "xml_content" not in history[0]["xml_versions"][0]
    assert "fiscal_payload" not in history[0]

    assert "<tpImp>1</tpImp>" in xml
    original_xml_version_id = xml_version_id
    edit_after_xml = client.patch(
        f"/nfe-drafts/{draft_id}",
        headers=headers,
        json={
            "document": {"print_type": "2"},
            "issuer": {"state_registration": "123.456.789-0"},
            "foreign_supplier": {"foreign_id": None},
        },
    )
    assert edit_after_xml.status_code == 200, edit_after_xml.get_json()
    assert edit_after_xml.get_json()["requires_new_xml"] is True
    assert (
        edit_after_xml.get_json()["draft"]["fiscal_payload"]["issuer"][
            "state_registration"
        ]
        == "1234567890"
    )
    assert (
        edit_after_xml.get_json()["draft"]["fiscal_payload"]["recipient"][
            "foreign_id"
        ]
        is None
    )

    workflow_after_edit = client.get(
        f"/import-processes/{process_id}/nfe-workflow-state",
        headers=headers,
        query_string={
            "environment": "production",
            "series": "1",
        },
    )
    assert workflow_after_edit.status_code == 200
    # A ausência de regra persistida não volta a bloquear o processo. Este
    # cenário legado ainda possui dados de contexto não normalizados e, por
    # isso, a próxima ação válida passa a ser a complementação do contexto.
    assert workflow_after_edit.get_json()["next_action"] == "resolve_context"

    replacement_xml_response = client.post(
        f"/nfe-drafts/{draft_id}/generate-xml",
        headers=headers,
        json={},
    )
    assert replacement_xml_response.status_code == 201
    xml_body = replacement_xml_response.get_json()
    xml_version_id = xml_body["id"]
    assert xml_body["version_number"] == 2
    assert "<tpImp>2</tpImp>" in xml_body["xml_content"]
    original = client.get(f"/nfe-drafts/{draft_id}/xml-versions/{original_xml_version_id}/download", headers=headers)
    assert original.data == download_response.data

    replacement_xsd_response = client.post(
        (
            f"/nfe-drafts/{draft_id}/xml-versions/"
            f"{xml_version_id}/validate-xsd"
        ),
        headers=headers,
        json={},
    )
    assert replacement_xsd_response.status_code == 200
    assert replacement_xsd_response.get_json()["xsd_valid"] is True

    client.application.config["NFE_CERTIFICATE_VAULT"] = StaticCertificateVault(
        certificate_material(holder)
    )
    certificate_response = client.post(
        f"/clients/{importer_id}/fiscal-certificates",
        headers=headers,
        json={
            "environment": "production",
            "provider": "gcp_secret_manager",
            "certificate_ref": "gcp:nfe-hom-client-test-pfx@1",
            "password_ref": "gcp:nfe-hom-client-test-password@1",
        },
    )
    assert certificate_response.status_code == 201
    certificate_body = certificate_response.get_json()
    certificate_id = certificate_body["id"]
    assert certificate_body["status"] == "pending_validation"
    assert certificate_body["is_active"] is False
    assert "certificate_ref" not in certificate_body
    assert "password_ref" not in certificate_body

    validation_response = client.post(
        (
            f"/clients/{importer_id}/fiscal-certificates/"
            f"{certificate_id}/validate"
        ),
        headers=headers,
        json={},
    )
    assert validation_response.status_code == 200
    assert validation_response.get_json()["valid"] is True
    assert validation_response.get_json()["certificate_cnpj"] == holder
    assert (
        validation_response.get_json()["issuer_cnpj"]
        == "00000000000191"
    )
    assert len(
        validation_response.get_json()["certificate_fingerprint_sha256"]
    ) == 64

    activation_response = client.post(
        (
            f"/clients/{importer_id}/fiscal-certificates/"
            f"{certificate_id}/activate"
        ),
        headers=headers,
        json={},
    )
    assert activation_response.status_code == 200
    assert activation_response.get_json()["status"] == "active"
    assert activation_response.get_json()["is_active"] is True

    stale_signature_response = client.post(
        (
            f"/nfe-drafts/{draft_id}/xml-versions/"
            f"{original_xml_version_id}/sign"
        ),
        headers=headers,
        json={"certificate_id": certificate_id},
    )
    assert stale_signature_response.status_code == 400
    assert "mais recente" in stale_signature_response.get_json()["message"]

    legacy = holder == "00000000000272" and uf == "SP" and direct_reply
    if legacy:
        from app.services.nfe_xml_signer import NfeXmlSigner

        class LegacySigner(NfeXmlSigner):
            @staticmethod
            def _canonicalize(element):
                # Inconsistent canonical bytes during both signing and internal checks.
                return NfeXmlSigner._canonicalize(element).replace(b">", b' xmlns="">', 1)

        client.application.config["NFE_XML_SIGNER"] = LegacySigner()
    signature_response = client.post(
        f"/nfe-drafts/{draft_id}/xml-versions/{xml_version_id}/sign",
        headers=headers,
        json={"certificate_id": certificate_id},
    )
    assert signature_response.status_code == 201, (
        signature_response.get_json()
    )
    signature_body = signature_response.get_json()
    client.application.config.pop("NFE_XML_SIGNER", None)
    signed_version = signature_body["xml_version"]
    signed_version_id = signed_version["id"]
    assert signature_body["replayed"] is False
    assert signature_body["issuance"]["status"] == "signed"
    assert signed_version["xml_type"] == "SIGNED"
    assert signed_version["version_number"] == 2
    assert signed_version["xsd_valid"] is True
    assert signed_version["xsd_errors"] == []
    assert "<Signature" in signed_version["xml_content"]
    assert "<X509Certificate>" in signed_version["xml_content"]

    blocked = client.post(f"/nfe-drafts/{draft_id}/generate-xml", headers=headers, json={})
    assert blocked.status_code == 400
    assert "não pode mais ser alterado" in blocked.get_json()["message"]

    replay_response = client.post(
        f"/nfe-drafts/{draft_id}/xml-versions/{xml_version_id}/sign",
        headers=headers,
        json={"certificate_id": certificate_id},
    )
    assert replay_response.status_code == 200
    assert replay_response.get_json()["replayed"] is True
    assert (
        replay_response.get_json()["xml_version"]["id"]
        == signed_version_id
    )

    signed_download = client.get(
        (
            f"/nfe-drafts/{draft_id}/xml-versions/"
            f"{signed_version_id}/download"
        ),
        headers=headers,
    )
    assert signed_download.status_code == 200
    assert b"<Signature" in signed_download.data
    assert (
        f"NFe-{xml_body['access_key']}-signed-v2.xml"
        in signed_download.headers["Content-Disposition"]
    )
    preview = client.get(
        f"/nfe-drafts/{draft_id}/xml-versions/{signed_version_id}/danfe-preview",
        headers=headers,
    )
    assert preview.status_code == 200
    assert preview.content_type == "application/pdf"
    assert preview.data.startswith(b"%PDF-")
    assert len(preview.data) > 2000
    assert f"Previa-DANFE-{xml_body['access_key']}.pdf" in preview.headers["Content-Disposition"]
    assert preview.headers["Cache-Control"] == "no-store"

    process_after_signature = client.get(
        f"/import-processes/{process_id}",
        headers=headers,
    )
    assert process_after_signature.status_code == 200
    assert process_after_signature.get_json()["status"] == "XML_SIGNED"

    with client.application.app_context():
        issuance = NfeIssuance.query.filter_by(
            nfe_draft_id=UUID(draft_id)
        ).one()
        assert issuance.status == "signed"
        assert str(issuance.certificate_id) == certificate_id

        attempts = NfeIssuanceAttempt.query.filter_by(
            nfe_issuance_id=issuance.id
        ).all()
        assert len(attempts) == 1
        assert attempts[0].status == NfeAttemptStatus.SUCCEEDED
        assert len(attempts[0].request_checksum) == 64
        assert len(attempts[0].response_checksum) == 64

        events = NfeIssuanceEvent.query.filter_by(
            nfe_issuance_id=issuance.id
        ).all()
        assert len(events) == 1
        assert events[0].previous_status == "xsd_validated"
        assert events[0].current_status == "signed"
        assert "certificate_ref" not in events[0].event_metadata
        assert "password_ref" not in events[0].event_metadata

    if legacy:
        _exercise_signature_repair(client, draft_id, importer_id, xml_body["access_key"], monkeypatch)

    # Com a transmissão bloqueada, só a consulta explícita de status usa a rede.
    with client.application.app_context():
        url = "https://sefaz.example.invalid/"
        db.session.add(SefazEndpoint(
            cuf=cuf, uf=uf, authorizer=uf, active=True, updated_at=datetime.utcnow(),
            authorization_url=url+"authorize", receipt_url=url+"receipt", protocol_url=url+"protocol",
        ))
        db.session.add(SefazAuthorizerServices(
            authorizer=uf, hom_authorization_url=url+"hom", hom_receipt_url=url+"receipt",
            hom_protocol_url=url+"protocol", hom_status_url=url+"2", production_status_url=url+"1",
        ))
        db.session.commit()

    calls = []

    def probe(session, endpoint, *, data, **kwargs):
        ns = "{http://www.portalfiscal.inf.br/nfe}"
        payload = ET.fromstring(data).find(".//" + ns + "consStatServ")
        environment = payload.findtext(ns + "tpAmb")
        assert endpoint == url + environment
        assert [node.text for node in payload] == [environment, cuf, "STATUS"]
        assert b"enviNFe" not in data and xml_body["access_key"].encode() not in data
        calls.append(environment)
        if len(calls) > 2:
            return SimpleNamespace(status_code=403, content=b"private upstream response")
        return SimpleNamespace(status_code=200, content=(
            f'<retConsStatServ xmlns="{ns[1:-1]}"><tpAmb>{environment}</tpAmb>'
            '<cStat>107</cStat><xMotivo>Em operacao</xMotivo></retConsStatServ>'
        ).encode())

    path = f"/nfe-drafts/{draft_id}/sefaz/connection/"
    with monkeypatch.context() as patch:
        patch.setattr("requests.sessions.Session.post", probe)
        assert client.post(path+"outro", headers=headers).status_code == 400
        for target in ("homologacao", "producao"):
            check = client.post(path+target, headers=headers)
            assert check.status_code == 200, check.get_json()
            assert check.get_json() == {
                "environment": target, "cuf": cuf, "code": "107", "message": "Em operacao",
            }
        failure = client.post(path+"producao", headers=headers)
        assert failure.status_code == 503
        body = failure.get_json()
        assert body["error"] == "sefaz_status_unavailable"
        assert body["reason"] == "http" and body["upstream_http"] == 403
        assert "HTTP 403" in body["message"] and "Nenhuma NF-e foi enviada" in body["message"]
        assert len(body["reference"]) == 16
        assert f"reference={body['reference']} environment=producao cuf={cuf} reason=http upstream_http=403" in caplog.text
        assert "private upstream response" not in caplog.text + failure.get_data(as_text=True)
        assert calls == ["2", "1", "1"]
    after = client.get(f"/nfe-drafts/{draft_id}/sefaz", headers=headers).get_json()
    assert after["status"] == "signed" and not after["enabled"]
    assert after["last_response_code"] is None and after["last_response_message"] is None
    assert len(after["attempts"]) == (2 if legacy else 1) and not after["protocol_number"]

    # A autorização permanece bloqueada.
    disabled = client.post(f"/nfe-drafts/{draft_id}/sefaz/transmit", headers=headers)
    assert disabled.status_code == 400
    assert client.get(f"/nfe-drafts/{draft_id}/sefaz/danfe", headers=headers).status_code == 400

    from app.services.nfe_sefaz import NS, SefazReply, SefazTransportError

    key = xml_body["access_key"]
    protocol_xml = (
        f'<protNFe xmlns="{NS}" versao="4.00"><infProt>'
        f'<tpAmb>1</tpAmb><verAplic>TEST</verAplic><chNFe>{key}</chNFe>'
        '<dhRecbto>2026-09-30T12:00:00-03:00</dhRecbto><nProt>141260000000001</nProt>'
        '<digVal>TEST</digVal><cStat>100</cStat><xMotivo>Autorizado o uso da NF-e</xMotivo>'
        '</infProt></protNFe>'
    )

    class FakeSefaz:
        posts = 0
        queries = 0

        def endpoint(self, state, operation):
            assert state == cuf
            return f"https://sefaz.example.invalid/{operation}"

        def authorize(self, signed_xml, material):
            self.posts += 1
            assert key in signed_xml and material.pkcs12_bytes
            if direct_reply:
                from app.services.nfe_sefaz import parse_reply
                body = f'<retEnviNFe xmlns="{NS}"><tpAmb>1</tpAmb><cStat>104</cStat>{protocol_xml}</retEnviNFe>'
                return parse_reply(body.encode(), key, kind="authorization")
            raise SefazTransportError("Resultado incerto")

        def query_protocol(self, queried_key, state, material):
            self.queries += 1
            assert queried_key == key and state == cuf
            return SefazReply(code="100", message="Autorizado", protocol="141260000000001",
                              access_key=key, environment="1", protocol_xml=protocol_xml)

    fake = FakeSefaz()
    client.application.config.update(NFE_SEFAZ_TRANSMISSION_ENABLED=True, NFE_SEFAZ_CLIENT=fake)
    client.application.config["NFE_SEFAZ_PILOT_IMPORTER_IDS"] = "ffffffff-ffff-ffff-ffff-ffffffffffff"
    assert not client.get(f"/nfe-drafts/{draft_id}/sefaz", headers=headers).get_json()["enabled"]
    assert client.post(f"/nfe-drafts/{draft_id}/sefaz/transmit", headers=headers).status_code == 400
    assert fake.posts == 0
    client.application.config["NFE_SEFAZ_PRODUCTION_UFS"] = "SC,SP,PR"
    assert client.post(f"/nfe-drafts/{draft_id}/sefaz/transmit", headers=headers).status_code == 400
    assert fake.posts == 0
    client.application.config["NFE_SEFAZ_PILOT_IMPORTER_IDS"] = str(importer_id)
    client.application.config["NFE_SEFAZ_PILOT_DRAFT_ID"] = "ffffffff-ffff-ffff-ffff-ffffffffffff"
    assert not client.get(f"/nfe-drafts/{draft_id}/sefaz", headers=headers).get_json()["enabled"]
    assert client.post(f"/nfe-drafts/{draft_id}/sefaz/transmit", headers=headers).status_code == 400
    assert fake.posts == 0
    client.application.config["NFE_SEFAZ_PILOT_DRAFT_ID"] = draft_id
    if uf == "PR":
        config = client.application.config
        original_contact = config["NFE_RESP_TEC_JSON"]
        config["NFE_RESP_TEC_JSON"] = original_contact.replace("G8063", "A8063")
        stopped = client.post(f"/nfe-drafts/{draft_id}/sefaz/transmit", headers=headers)
        assert stopped.status_code == 400 and "CSRT" in stopped.get_data(as_text=True)
        assert fake.posts == 0
        unchanged = client.get(f"/nfe-drafts/{draft_id}/sefaz", headers=headers).get_json()
        assert unchanged["status"] == "signed" and unchanged["attempts"] == after["attempts"]
        config["NFE_RESP_TEC_JSON"] = original_contact
    # A balance check must roll back the transmission intent, including on a retry.
    client.application.config.update(ASAAS_ENVIRONMENT="production", BILLING_ENFORCE_CREDITS=True)
    blocked = client.post(f"/nfe-drafts/{draft_id}/sefaz/transmit", headers=headers)
    assert blocked.status_code == 400 and "Saldo insuficiente" in blocked.get_json()["message"]
    assert fake.posts == 0
    assert client.get(f"/nfe-drafts/{draft_id}/sefaz", headers=headers).get_json()["status"] == "signed"
    client.application.config["BILLING_ENFORCE_CREDITS"] = False
    outcome = client.post(f"/nfe-drafts/{draft_id}/sefaz/transmit", headers=headers)
    if direct_reply:
        assert outcome.status_code == 200 and outcome.get_json()["status"] == "authorized"
        assert fake.queries == 0
    else:
        assert outcome.status_code == 503, outcome.get_json()
        assert outcome.get_json()["status"]["status"] == "processing"
        assert "não retransmita" in outcome.get_json()["status"]["next_action"]
        assert client.post(f"/nfe-drafts/{draft_id}/sefaz/transmit", headers=headers).status_code == 400
        assert fake.posts == 1
        # Removing the UF and importer cannot strand an earlier attempt.
        client.application.config["NFE_SEFAZ_PRODUCTION_UFS"] = ""
        client.application.config["NFE_SEFAZ_PILOT_IMPORTER_IDS"] = "ffffffff-ffff-ffff-ffff-ffffffffffff"
        assert client.get(f"/nfe-drafts/{draft_id}/sefaz", headers=headers).get_json()["enabled"]
        outcome = client.post(f"/nfe-drafts/{draft_id}/sefaz/reconcile", headers=headers)
        assert outcome.status_code == 200 and fake.queries == 1
    assert outcome.get_json()["status"] == "authorized"
    assert outcome.get_json()["protocol_number"] == "141260000000001"
    assert outcome.get_json()["last_response_code"] == "100"
    assert "XML autorizado" in outcome.get_json()["next_action"]
    duplicate = client.post(f"/nfe-drafts/{draft_id}/sefaz/transmit", headers=headers)
    assert duplicate.status_code == 400 and fake.posts == 1
    authorized = client.get(f"/nfe-drafts/{draft_id}/sefaz/authorized-xml", headers=headers)
    assert authorized.status_code == 200
    assert b"nfeProc" in authorized.data and b"protNFe" in authorized.data
    danfe = client.get(f"/nfe-drafts/{draft_id}/sefaz/danfe", headers=headers)
    assert danfe.status_code == 200, danfe.get_json() if danfe.is_json else ""
    assert danfe.content_type == "application/pdf"
    page_box = PdfReader(BytesIO(danfe.data)).pages[0].mediabox
    assert page_box.width > page_box.height
    if crt == "1":
        text = PdfReader(BytesIO(danfe.data)).pages[0].extract_text()
        assert "CSOSN" in text and "1900" in text
    assert f"DANFE-{key}.pdf" in danfe.headers["Content-Disposition"]
    assert danfe.headers["Cache-Control"] == "no-store"


def _exercise_signature_repair(client, draft_id, importer_id, key, monkeypatch):
    import json
    from hashlib import sha256
    from app.models.import_process import NfeXmlVersion
    from app.services.nfe_xml_signer import NfeXmlSigner

    draft_uuid = UUID(draft_id)
    rows = NfeXmlVersion.query.filter_by(nfe_draft_id=draft_uuid)
    issuance = NfeIssuance.query.filter_by(nfe_draft_id=draft_uuid).one()
    source = rows.filter_by(version_number=2, xml_type="unsigned").one().xml_content
    old = rows.filter_by(version_number=2, xml_type="signed").one().xml_content
    origin = sha256(source.encode()).hexdigest()
    args = ["sefaz", "reparar-assinatura", "--org", str(issuance.organization_id),
            "--cliente", importer_id, "--rascunho", draft_id, "--chave", key, "--versao", "2",
            "--sha256-origem", origin]
    runner = client.application.test_cli_runner()
    check = runner.invoke(args=args)
    assert check.exit_code == 0, (check.output, check.exception)
    assert json.loads(check.output)["assinatura_valida"] is False
    assert runner.invoke(args=[*args[:-1], "0"*64, "--aplicar"]).exit_code != 0
    issuance.receipt_number = "123456"
    db.session.commit()
    assert "recibo" in runner.invoke(args=[*args, "--aplicar"]).output
    issuance.receipt_number = None
    db.session.commit()
    attempt = issuance.attempts[0]
    attempt.operation = "authorization"
    db.session.commit()
    assert "tentativa" in runner.invoke(args=[*args, "--aplicar"]).output
    attempt.operation = "signature"
    db.session.commit()

    def unavailable(*args, **kwargs):
        from app.services.nfe_xml_signer import NfeXmlSignatureError
        raise NfeXmlSignatureError("A1 indisponível")

    with monkeypatch.context() as patch:
        patch.setattr(NfeXmlSigner, "sign", unavailable)
        assert "A1" in runner.invoke(args=[*args, "--aplicar"]).output
    assert rows.filter_by(version_number=3).count() == 0
    assert len(issuance.attempts) == 1 and not issuance.last_error_code
    result = runner.invoke(args=[*args, "--aplicar"])
    assert result.exit_code == 0, (result.output, result.exception)
    assert json.loads(result.output)["versao"] == 3
    assert rows.filter_by(version_number=2, xml_type="signed").one().xml_content == old
    assert rows.filter_by(version_number=3, xml_type="unsigned").one().xml_content == source
    signed = rows.filter_by(version_number=3, xml_type="signed").one()
    assert signed.access_key == key and signed.xml_content != old
    NfeXmlSigner().verify(signed.xml_content, expected_cnpj=key[6:20])
    assert runner.invoke(args=[*args, "--aplicar"]).exit_code != 0
    args[-3] = "3"
    assert "já válida" in runner.invoke(args=[*args, "--aplicar"]).output
    assert rows.filter_by(version_number=4).count() == 0
    assert issuance.status == "signed" and len(issuance.events) == 2
    assert any(e.event_metadata.get("signature_repair", {}).get("previous_version") == 2
               for e in issuance.events)


def test_tax_rule_conflict_is_rejected_and_diagnosed(api):
    client, headers, importer_id = api
    payload = {
        "name": "PR revenda padrão A",
        "issuer_state": "PR",
        "import_purpose": "resale",
        "import_modality": "direct",
        "tax_regime": "3",
        "priority": 100,
        "configuration_json": {
            "cfop": "3102",
            "icms_origin": "1",
            "icms_rate": "12",
            "icms_cst": "90",
        },
    }

    first = client.post(
        f"/clients/{importer_id}/import-tax-rules",
        headers=headers,
        json=payload,
    )
    assert first.status_code == 201, first.get_json()

    conflicting = client.post(
        f"/clients/{importer_id}/import-tax-rules",
        headers=headers,
        json={**payload, "name": "PR revenda padrão B"},
    )
    assert conflicting.status_code == 409
    conflict_body = conflicting.get_json()
    assert conflict_body["error"] == "tax_rule_conflict"
    assert conflict_body["conflicts"] == [
        {
            "id": first.get_json()["id"],
            "name": "PR revenda padrão A",
            "issuer_state": "PR",
            "import_purpose": "resale",
            "import_modality": "direct",
            "tax_regime": "3",
            "ncm_pattern": None,
            "priority": 100,
            "effective_from": None,
            "effective_until": None,
        }
    ]

    diagnostics = client.get(
        f"/clients/{importer_id}/import-tax-rules/diagnostics",
        headers=headers,
    )
    assert diagnostics.status_code == 200
    assert diagnostics.get_json()["summary"] == {
        "total": 1,
        "active": 1,
        "inactive": 0,
        "conflict_count": 0,
    }


def test_missing_tax_rule_does_not_block_duimp_preparation(api):
    client, headers, importer_id = api
    profile = client.put(
        f"/clients/{importer_id}/fiscal-profile",
        headers=headers,
        json={
            "legal_name": "Importadora Teste Ltda",
            "cnpj": "00000000000191",
            "state_registration": "1234567890",
            "tax_regime": "3",
            "street": "Rua de Teste",
            "number": "100",
            "district": "Centro",
            "city_code": "4106902",
            "city_name": "Curitiba",
            "state": "PR",
            "zip_code": "80000000",
        },
    )
    assert profile.status_code == 200
    process = client.post(
        "/import-processes",
        headers=headers,
        json={"importer_id": importer_id, "source": "portal_unico"},
    )
    assert process.status_code == 201

    workflow = client.get(
        f"/import-processes/{process.get_json()['id']}/nfe-workflow-state",
        headers=headers,
    )
    assert workflow.status_code == 200
    body = workflow.get_json()
    assert body["prerequisites"]["has_active_tax_rule"] is False
    assert body["next_action"] == "configure_provider_connection"


def test_context_refresh_creates_versioned_snapshot_and_reuses_official_cache(
    api,
    monkeypatch,
):
    client, headers, importer_id = api
    process_response = client.post(
        "/import-processes",
        headers=headers,
        json={
            "importer_id": importer_id,
            "reference_code": "TESTE-RECAPTURA-001",
            "duimp_number": "26BR0000000000-1",
            "source": "manual",
        },
    )
    assert process_response.status_code == 201
    process_id = process_response.get_json()["id"]

    snapshot_response = client.post(
        f"/import-processes/{process_id}/duimp-snapshots",
        headers=headers,
        json={
            "duimp_number": "26BR0000000000-1",
            "duimp_version": "1",
            "raw_payload": {
                "numero": "26BR0000000000-1",
                "versao": "1",
                "dataRegistro": "2026-09-20",
                "itens": [],
            },
        },
    )
    assert snapshot_response.status_code == 201
    original_snapshot_id = snapshot_response.get_json()["id"]

    manual = client.post(
        f"/import-processes/{process_id}/nfe-context/resolve",
        headers=headers,
        json={
            "duimp_snapshot_id": original_snapshot_id,
            "refresh_external": False,
            "overrides": {"clearance_location": "AJUSTE DO OPERADOR"},
        },
    )
    assert manual.status_code == 200

    refreshed_payload = {
        "provider": "portal_unico",
        "numero": "26BR0000000000-1",
        "versao": "2",
        "dadosGerais": {
            "identificacao": {
                "numero": "26BR0000000000-1",
                "versao": "2",
                "dataRegistro": "2026-09-20T12:00:00",
                "importador": {"ni": "00000000000191"},
            },
            "carga": {
                "unidadeDeclarada": {"codigo": "0917900"},
                "paisProcedencia": {"codigo": "CN", "descricao": "CHINA"},
                "viaTransporteCodigo": "1",
            },
            "dataDesembaraco": "2026-09-23",
        },
        "itens": [],
    }

    class Gateway:
        def fetch_duimp(self, **_kwargs):
            return refreshed_payload

        def fetch_icms_declaration(self, **_kwargs):
            return {}

        def fetch_comex_table(self, *, table_name, **_kwargs):
            if table_name == "UNIDADE_ADUANEIRA":
                return {
                    "dados": [{"CODIGO": "0917900", "NOME": "PORTO DE PARANAGUA", "UF": "PR"}]
                }
            return {
                "dados": [{"CODIGO": "1600", "NOME": "CHINA", "SIGLA_ISO2": "CN"}]
            }

    monkeypatch.setattr(
        ImportNfeService,
        "_find_provider_connection",
        lambda *_args, **_kwargs: SimpleNamespace(config_json={"tabx_customs_unit_table": "UNIDADE_ADUANEIRA"}),
    )
    monkeypatch.setattr(
        ImportNfeService,
        "_duimp_gateway_for",
        lambda *_args, **_kwargs: Gateway(),
    )

    refreshed = client.post(
        f"/import-processes/{process_id}/nfe-context/resolve",
        headers=headers,
        json={
            "duimp_snapshot_id": original_snapshot_id,
            "refresh_external": True,
            "overrides": {},
        },
    )
    assert refreshed.status_code == 200, refreshed.get_json()
    body = refreshed.get_json()
    assert body["refresh"]["snapshot_changed"] is True
    assert body["snapshot_id"] != original_snapshot_id
    assert body["normalized"]["clearance_location"] == "AJUSTE DO OPERADOR"
    assert body["normalized"]["clearance_state"] == "PR"
    assert body["normalized"]["clearance_date"] == "2026-09-23"
    assert body["normalized"]["foreign_supplier"]["country_code"] == "1600"
    assert body["fields"]["clearance_location"]["source"] == "operator_override"

    with client.application.app_context():
        snapshots = DuimpSnapshot.query.filter_by(import_process_id=UUID(process_id)).all()
        assert len(snapshots) == 2


@pytest.mark.parametrize("crt", ["1", "3"], ids=["regra-simples", "regra-normal"])
def test_api_uses_client_tax_rule_and_persisted_nfe_context(api, crt):
    client, headers, importer_id = api

    profile_response = client.put(
        f"/clients/{importer_id}/fiscal-profile",
        headers=headers,
        json={
            "legal_name": "Importadora Teste Ltda",
            "cnpj": "00000000000191",
            "state_registration": "1234567890",
            "tax_regime": crt,
            "street": "Rua de Teste",
            "number": "100",
            "district": "Centro",
            "city_code": "4106902",
            "city_name": "Curitiba",
            "state": "PR",
            "zip_code": "80000000",
        },
    )
    assert profile_response.status_code == 200

    rule_response = client.post(
        f"/clients/{importer_id}/import-tax-rules",
        headers=headers,
        json={
            "name": "PR revenda direta padrão",
            "issuer_state": "PR",
            "import_purpose": "resale",
            "import_modality": "direct",
            "tax_regime": crt,
            "priority": 100,
            "configuration_json": {
                "cfop": "3102",
                "icms_rate": "12",
                "icms_origin": "1",
                **({"icms_csosn": "900", "icms_tax_treatment_confirmed": True}
                   if crt == "1" else {"icms_cst": "90"}),
                "ipi_cst": "49",
                "pis_cst": "98",
                "cofins_cst": "98",
                "document_defaults": {
                    "operation_nature": "Compra para comercialização",
                    "presence_indicator": "9",
                    "intermediary_indicator": "0",
                },
                "item_defaults": {
                    "commercial_unit": "PCE",
                    "taxable_unit": "UN",
                },
                "additional_info_defaults": {
                    "automatic_summary": True,
                    "legal_text": "Benefício fiscal de teste.",
                },
            },
            "transport_defaults": {
                "freight_mode": "1",
                "carrier": {
                    "tax_id": "06255344000128",
                    "name": "Transportadora Teste",
                    "state_registration": "9086113225",
                    "address": "Rua da Transportadora, 800",
                    "city_name": "Curitiba",
                    "state": "PR",
                },
                "volume": {
                    "quantity": 1,
                    "species": "CAIXA",
                    "gross_weight": "3.000",
                },
            },
            "payment_defaults": {"method": "90", "value": "0.00"},
        },
    )
    assert rule_response.status_code == 201, rule_response.get_json()
    rule_id = rule_response.get_json()["id"]

    consumption_rule_response = client.post(
        f"/clients/{importer_id}/import-tax-rules",
        headers=headers,
        json={
            "name": "PR uso e consumo direta",
            "issuer_state": "PR",
            "import_purpose": "use_consumption",
            "import_modality": "direct",
            "tax_regime": crt,
            "priority": 100,
            "effective_from": "2026-08-18",
            "configuration_json": {
                "cfop": "3556",
                "icms_rate": "12",
                "icms_origin": "1",
                **({"icms_csosn": "900", "icms_tax_treatment_confirmed": True}
                   if crt == "1" else {"icms_cst": "90"}),
                "ipi_cst": "49",
                "pis_cst": "98",
                "cofins_cst": "98",
                "document_defaults": {
                    "operation_nature": "Importação para uso ou consumo",
                },
            },
        },
    )
    assert consumption_rule_response.status_code == 201
    consumption_rule_id = consumption_rule_response.get_json()["id"]

    process_response = client.post(
        "/import-processes",
        headers=headers,
        json={
            "importer_id": importer_id,
            "reference_code": "TESTE-AUTOMACAO-001",
            "duimp_number": "26BR0000000000-1",
            "source": "manual",
        },
    )
    assert process_response.status_code == 201
    process_id = process_response.get_json()["id"]

    snapshot_response = client.post(
        f"/import-processes/{process_id}/duimp-snapshots",
        headers=headers,
        json={
            "duimp_number": "26BR0000000000-1",
            "duimp_version": "1",
            "raw_payload": {
                "numero": "26BR0000000000-1",
                "versao": "1",
                "dataRegistro": "2026-07-14",
                "modalidadeImportacao": "direct",
                "itens": [
                    {
                        "numeroItem": "1",
                        "sequenciaAdicao": "1",
                        "codigoProduto": "PROD-001",
                        "descricao": "Produto automatizado para revenda",
                        "ncm": "87087090",
                        "quantidade": "2",
                        "unidade": "UN",
                        "pesoLiquido": "2.500",
                        "valorProduto": "100.00",
                        "valorUnitario": "50.00",
                        "tributos": {
                            "ii": {"base": "100", "rate": "18", "value": "18"},
                            "ipi": {"base": "118", "rate": "3.25", "value": "3.84"},
                            "pis": {"base": "100", "rate": "3.12", "value": "3.12"},
                            "cofins": {"base": "100", "rate": "14.37", "value": "14.37"},
                        },
                    },
                    {
                        "numeroItem": "2",
                        "sequenciaAdicao": "2",
                        "codigoProduto": "PROD-002",
                        "descricao": "Produto automatizado para uso e consumo",
                        "ncm": "84212300",
                        "quantidade": "1",
                        "unidade": "UN",
                        "pesoLiquido": "1.000",
                        "valorProduto": "50.00",
                        "valorUnitario": "50.00",
                        "tributos": {
                            "ii": {"base": "50", "rate": "16", "value": "8"},
                            "ipi": {"base": "58", "rate": "3.25", "value": "1.89"},
                            "pis": {"base": "50", "rate": "3.12", "value": "1.56"},
                            "cofins": {"base": "50", "rate": "14.37", "value": "7.19"},
                        },
                    },
                ],
            },
        },
    )
    assert snapshot_response.status_code == 201, snapshot_response.get_json()
    snapshot_id = snapshot_response.get_json()["id"]

    before = client.get(
        f"/import-processes/{process_id}/nfe-context",
        headers=headers,
        query_string={
            "duimp_snapshot_id": snapshot_id,
            "import_purpose": "resale",
        },
    )
    assert before.status_code == 200, before.get_json()
    assert before.get_json()["ready_for_draft"] is False
    assert "clearance_date" in before.get_json()["missing_fields"]
    assert before.get_json()["tax_rule"]["id"] == rule_id

    resolved = client.post(
        f"/import-processes/{process_id}/nfe-context/resolve",
        headers=headers,
        json={
            "duimp_snapshot_id": snapshot_id,
            "import_purpose": "resale",
            "refresh_external": False,
            "overrides": {
                "clearance_location": "PORTO DE PARANAGUA",
                "clearance_state": "PR",
                "clearance_date": "2026-07-15",
                "transport_mode_code": "1",
                "foreign_supplier": {
                    "name": "Foreign Supplier Ltd",
                    "country_code": "1600",
                    "country_name": "CHINA",
                },
            },
        },
    )
    assert resolved.status_code == 200, resolved.get_json()
    assert resolved.get_json()["ready_for_draft"] is True
    assert (
        resolved.get_json()["fields"]["clearance_date"]["source"]
        == "operator_override"
    )

    draft_response = client.post(
        f"/import-processes/{process_id}/nfe-draft/from-duimp",
        headers=headers,
        json={
            "environment": "production",
            "series": "1",
            "import_purpose": "resale",
            "duimp_snapshot_id": snapshot_id,
            "document": {},
            "item_defaults": {},
            "transport": {},
            "payment": {},
            "additional_info": {},
        },
    )
    assert draft_response.status_code == 201, draft_response.get_json()
    body = draft_response.get_json()
    assert body["validation"]["valid"] is True, body["validation"]
    assert body["tax_rule"]["id"] == rule_id
    fiscal_payload = body["draft"]["fiscal_payload"]
    assert fiscal_payload["document"]["operation_nature"] == (
        "Compra para comercialização"
    )
    assert fiscal_payload["document"]["presence_indicator"] == "9"
    assert fiscal_payload["document"]["intermediary_indicator"] == "0"
    assert fiscal_payload["items"][0]["commercial_unit"] == "PCE"
    assert fiscal_payload["items"][0]["taxable_unit"] == "UN"
    assert fiscal_payload["transport"]["carrier"]["name"] == (
        "Transportadora Teste"
    )
    assert fiscal_payload["transport"]["volume"]["net_weight"] == "3.500"
    assert "II: R$ 26,00" in fiscal_payload["additional_info"][
        "complementary"
    ]

    process_list = client.get(
        "/import-processes",
        headers=headers,
        query_string={"created_by_me": "true"},
    )
    assert process_list.status_code == 200, process_list.get_json()
    listed = process_list.get_json()
    assert listed["total"] == 1
    assert listed["items"][0]["id"] == process_id
    assert listed["items"][0]["created_by_me"] is True

    workflow = client.get(
        f"/import-processes/{process_id}/nfe-workflow-state",
        headers=headers,
        query_string={
            "import_purpose": "resale",
            "environment": "production",
            "series": "1",
        },
    )
    assert workflow.status_code == 200, workflow.get_json()
    workflow_body = workflow.get_json()
    assert workflow_body["process"]["id"] == process_id
    assert workflow_body["latest_snapshot"]["id"] == snapshot_id
    assert workflow_body["latest_draft"]["draft"]["id"] == body["draft"]["id"]
    assert workflow_body["prerequisites"] == {
        "has_fiscal_profile": True,
        "has_active_tax_rule": True,
        "active_tax_rule_count": 2,
        "tax_rule_conflict_count": 0,
        "has_number_sequence": False,
        "has_provider_connection": False,
        "has_item_classification": False,
        "item_classification_ready": False,
        "has_document_plan": False,
        "planned_documents_count": 0,
        "import_purpose": "resale",
        "environment": "production",
        "series": "1",
    }
    assert workflow_body["next_action"] == "configure_number_sequence"
    assert "Benefício fiscal de teste." in fiscal_payload[
        "additional_info"
    ]["complementary"]
    assert body["draft"]["fiscal_payload"]["source"] == {
        "duimp_source": "DUIMP",
        "fiscal_profile_id": profile_response.get_json()["id"],
        "import_process_id": process_id,
        "tax_configuration_source": "client_import_tax_rule",
        "tax_rule_id": rule_id,
        "tax_rule_ids": [rule_id],
    }

    classification_before = client.get(
        f"/import-processes/{process_id}/item-classifications",
        headers=headers,
        query_string={"duimp_snapshot_id": snapshot_id},
    )
    assert classification_before.status_code == 200
    assert classification_before.get_json()["pending_count"] == 2
    assert all(
        item["status"] == "unclassified"
        for item in classification_before.get_json()["items"]
    )

    classification_saved = client.put(
        f"/import-processes/{process_id}/item-classifications",
        headers=headers,
        json={
            "duimp_snapshot_id": snapshot_id,
            "items": [
                {
                    "duimp_item_number": "1",
                    "import_purpose": "resale",
                },
                {
                    "duimp_item_number": "2",
                    "import_purpose": "use_consumption",
                },
            ],
        },
    )
    assert classification_saved.status_code == 200, classification_saved.get_json()
    classification_body = classification_saved.get_json()
    assert classification_body["ready_for_draft"] is False
    assert classification_body["registration_date"] == "2026-07-14"
    classified_items = {
        item["duimp_item_number"]: item
        for item in classification_body["items"]
    }
    assert classified_items["1"]["cfop"] == "3102"
    assert classified_items["1"]["tax_rule"]["id"] == rule_id
    assert classified_items["2"]["status"] == "missing_tax_rule"
    candidate = classified_items["2"]["rule_candidates"][0]
    assert candidate["id"] == consumption_rule_id
    assert candidate["mismatch_reasons"] == ["effective_from"]
    assert candidate["effective_from"] == "2026-08-18"

    rule_update = client.put(
        (
            f"/clients/{importer_id}/import-tax-rules/"
            f"{consumption_rule_id}"
        ),
        headers=headers,
        json={"effective_from": "2026-07-14"},
    )
    assert rule_update.status_code == 200, rule_update.get_json()

    classification_reapplied = client.put(
        f"/import-processes/{process_id}/item-classifications",
        headers=headers,
        json={
            "duimp_snapshot_id": snapshot_id,
            "items": [
                {
                    "duimp_item_number": "1",
                    "import_purpose": "resale",
                },
                {
                    "duimp_item_number": "2",
                    "import_purpose": "use_consumption",
                },
            ],
        },
    )
    assert classification_reapplied.status_code == 200
    classification_body = classification_reapplied.get_json()
    assert classification_body["ready_for_draft"] is True
    classified_items = {
        item["duimp_item_number"]: item
        for item in classification_body["items"]
    }
    assert classified_items["2"]["cfop"] == "3556"
    assert (
        classified_items["2"]["tax_rule"]["id"]
        == consumption_rule_id
    )

    mixed_draft_response = client.post(
        f"/import-processes/{process_id}/nfe-draft/from-duimp",
        headers=headers,
        json={
            "environment": "production",
            "series": "1",
            "import_purpose": "resale",
            "duimp_snapshot_id": snapshot_id,
        },
    )
    assert mixed_draft_response.status_code == 201, mixed_draft_response.get_json()
    mixed_payload = mixed_draft_response.get_json()["draft"]["fiscal_payload"]
    if crt == "1":
        assert all(
            item["tax_payload"]["icms"]["csosn"] == "900"
            and "cst" not in item["tax_payload"]["icms"]
            for item in mixed_payload["items"]
        )
        assert mixed_payload["authorization"]["ready"]
    assert mixed_payload["document"]["mixed_import_purposes"] is True
    assert (
        mixed_payload["document"]["operation_nature"]
        == "Importação de mercadorias"
    )
    mixed_items = {
        item["duimp_item_number"]: item
        for item in mixed_payload["items"]
    }
    assert mixed_items["1"]["import_purpose"] == "resale"
    assert mixed_items["1"]["cfop"] == "3102"
    assert mixed_items["2"]["import_purpose"] == "use_consumption"
    assert mixed_items["2"]["cfop"] == "3556"

    draft_id = body["draft"]["id"]
    update_response = client.patch(
        f"/nfe-drafts/{draft_id}",
        headers=headers,
        json={
            "document": {
                "operation_nature": "Importação para revenda"
            },
            "issuer": {
                "state_registration": "123.456.789-0",
            },
            "foreign_supplier": {
                "legal_name": "Foreign Supplier Corrected Ltd",
                "foreign_id": None,
                "country_code": "1600",
                "country_name": "CHINA",
                "address": {
                    "city_name": "SHANGHAI",
                },
            },
            "item_defaults": {
                "commercial_unit": "CX",
                "taxable_unit": "KG",
            },
            "transport": {
                "volume": {
                    "quantity": 2,
                    "net_weight": "4.000",
                    "gross_weight": "4.500",
                }
            },
            "payment": {"method": "90", "value": "0.00"},
            "additional_info": {
                "automatic_summary": True,
                "legal_text": "Complemento informado pelo operador."
            },
        },
    )
    assert update_response.status_code == 200, update_response.get_json()
    updated = update_response.get_json()
    assert updated["validation"]["valid"] is True
    assert updated["requires_new_xml"] is False
    updated_document = updated["draft"]["fiscal_payload"]["document"]
    assert updated_document["operation_nature"] == "Importação para revenda"
    assert updated_document["presence_indicator"] == "9"
    assert updated_document["intermediary_indicator"] == "0"
    assert updated_document["environment"] == "production"
    assert updated_document["series"] == "1"
    updated_issuer = updated["draft"]["fiscal_payload"]["issuer"]
    assert updated_issuer["state_registration"] == "1234567890"
    updated_recipient = updated["draft"]["fiscal_payload"]["recipient"]
    assert updated_recipient["foreign_id"] is None
    assert updated_recipient["legal_name"] == (
        "Foreign Supplier Corrected Ltd"
    )
    assert updated_recipient["address"]["country_code"] == "1600"
    assert updated_recipient["address"]["country_name"] == "CHINA"
    assert updated_recipient["address"]["city_name"] == "EXTERIOR"
    assert updated_recipient["address"]["complement"].endswith("SHANGHAI")
    updated_transport = updated["draft"]["fiscal_payload"]["transport"]
    assert updated_transport["carrier"]["name"] == "Transportadora Teste"
    assert updated_transport["volume"] == {
        "gross_weight": "4.500",
        "net_weight": "4.000",
        "net_weight_source": "operator_override",
        "quantity": 2,
        "species": "CAIXA",
    }
    assert updated["draft"]["fiscal_payload"]["payment"]["value"] == "0.00"
    assert updated["items"][0]["commercial_unit"] == "CX"
    assert updated["items"][0]["taxable_unit"] == "KG"
    updated_complementary = updated["draft"]["fiscal_payload"][
        "additional_info"
    ]["complementary"]
    assert "Benefício fiscal de teste." not in updated_complementary
    assert updated_complementary.count("Conforme DUIMP:") == 1
    assert "Complemento informado pelo operador." in updated["draft"][
        "fiscal_payload"
    ]["additional_info"]["complementary"]

    # Um processo totalmente classificado e ainda sem rascunho deve montar
    # primeiro o plano documental auditável.
    for existing_draft in NfeDraft.query.filter_by(
        import_process_id=UUID(process_id)
    ).all():
        db.session.delete(existing_draft)
    db.session.commit()

    classified_workflow = client.get(
        f"/import-processes/{process_id}/nfe-workflow-state",
        headers=headers,
        query_string={
            "import_purpose": "resale",
            "environment": "production",
            "series": "1",
        },
    )
    assert classified_workflow.status_code == 200
    classified_workflow_body = classified_workflow.get_json()
    assert (
        classified_workflow_body["prerequisites"][
            "item_classification_ready"
        ]
        is True
    )
    assert classified_workflow_body["latest_draft"] is None
    assert classified_workflow_body["next_action"] == "create_document_plan"
    assert classified_workflow_body["current_step"] == "planning"
    assert classified_workflow_body["furthest_available_step"] == "planning"
    assert [
        (step["key"], step["status"], step["can_view"])
        for step in classified_workflow_body["steps"]
        ] == [
            ("client", "completed", True),
            ("duimp", "completed", True),
        ("context", "completed", True),
        ("purposes", "completed", True),
        ("planning", "current", True),
        ("drafts", "blocked", False),
        ("xml", "blocked", False),
        ("review", "blocked", False),
    ]

    plan_response = client.post(
        f"/import-processes/{process_id}/nfe-document-plan",
        headers=headers,
        json={"duimp_snapshot_id": snapshot_id},
    )
    assert plan_response.status_code == 201, plan_response.get_json()
    plan = plan_response.get_json()
    assert plan["master"] == {
        "type": "managerial",
        "is_fiscal_document": False,
        "has_number": False,
        "has_access_key": False,
        "has_xml": False,
    }
    assert plan["totals"]["documents_count"] == 1
    assert plan["documents"][0]["mixed_import_purposes"] is True
    assert plan["documents"][0]["operation_nature"] == (
        "Importação de mercadorias"
    )

    planned_workflow = client.get(
        f"/import-processes/{process_id}/nfe-workflow-state",
        headers=headers,
        query_string={
            "import_purpose": "resale",
            "environment": "production",
            "series": "1",
        },
    )
    assert planned_workflow.status_code == 200
    planned_workflow_body = planned_workflow.get_json()
    assert planned_workflow_body["next_action"] == "create_draft"
    assert planned_workflow_body["current_step"] == "drafts"
    assert planned_workflow_body["prerequisites"]["has_document_plan"] is True
    assert planned_workflow_body["prerequisites"]["planned_documents_count"] == 1
    assert [
        (step["key"], step["status"], step["can_view"])
        for step in planned_workflow_body["steps"]
    ] == [
        ("client", "completed", True),
        ("duimp", "completed", True),
        ("context", "completed", True),
        ("purposes", "completed", True),
        ("planning", "completed", True),
        ("drafts", "current", True),
        ("xml", "blocked", False),
        ("review", "blocked", False),
    ]


def test_document_plan_groups_exporters_and_reconciles_shared_costs(api, monkeypatch):
    client, headers, importer_id = api

    profile = client.put(
        f"/clients/{importer_id}/fiscal-profile",
        headers=headers,
        json={
            "legal_name": "Importadora Teste Ltda",
            "trade_name": "Importadora – Filial",
            "cnpj": "00000000000191",
            "state_registration": "1234567890",
            "tax_regime": "3",
            "street": "Rua de Teste",
            "number": "100",
            "district": "Centro",
            "city_code": "4106902",
            "city_name": "Curitiba",
            "state": "PR",
            "zip_code": "80000000",
        },
    )
    assert profile.status_code == 200

    rule_ids = {}
    for purpose, cfop in (("resale", "3102"), ("use_consumption", "3556")):
        response = client.post(
            f"/clients/{importer_id}/import-tax-rules",
            headers=headers,
            json={
                "name": f"PR {purpose}",
                "issuer_state": "PR",
                "import_purpose": purpose,
                "import_modality": "direct",
                "tax_regime": "3",
                "priority": 100,
                "configuration_json": {
                    "cfop": cfop,
                    "icms_rate": "12",
                    "icms_origin": "1",
                    "icms_cst": "90",
                    "ipi_cst": "49",
                    "pis_cst": "98",
                    "cofins_cst": "98",
                },
            },
        )
        assert response.status_code == 201, response.get_json()
        rule_ids[purpose] = response.get_json()["id"]

    process_response = client.post(
        "/import-processes",
        headers=headers,
        json={
            "importer_id": importer_id,
            "reference_code": "PLANO-MULTI-EXPORTADOR",
            "duimp_number": "26BR0000777777-1",
            "source": "manual",
        },
    )
    assert process_response.status_code == 201
    process_id = process_response.get_json()["id"]

    exporter_a = {
        "code": "EXP-A",
        "name": "Exporter Alpha Ltd",
        "foreign_tax_id": "ALPHA-001",
        "country_code": "1600",
        "country_name": "CHINA",
    }
    exporter_b = {
        "code": "EXP-B",
        "name": "Exporter Beta GmbH",
        "foreign_tax_id": "BETA-002",
        "country_code": "0230",
        "country_name": "ALEMANHA",
    }
    raw_items = [
        {
            "numeroItem": "1",
            "sequenciaAdicao": "1",
            "codigoProduto": "A-REV",
            "descricao": "Produto Alpha para revenda",
            "ncm": "87087090",
            "quantidade": "1",
            "unidade": "UN",
            "valorProduto": "300.00",
            "valorAduaneiro": "300.00",
            "valorFrete": "30.00",
            "valorSeguro": "5.00",
            "codigoExportador": "EXP-A",
            "exporter": exporter_a,
        },
        {
            "numeroItem": "2",
            "sequenciaAdicao": "2",
            "codigoProduto": "A-USO",
            "descricao": "Produto Alpha para uso",
            "ncm": "84212300",
            "quantidade": "1",
            "unidade": "UN",
            "valorProduto": "100.00",
            "valorAduaneiro": "100.00",
            "codigoExportador": "EXP-A",
            "exporter": exporter_a,
        },
        {
            "numeroItem": "3",
            "sequenciaAdicao": "3",
            "codigoProduto": "B-REV",
            "descricao": "Produto Beta para revenda",
            "ncm": "87087090",
            "quantidade": "1",
            "unidade": "UN",
            "valorProduto": "100.00",
            "valorAduaneiro": "100.00",
            "codigoExportador": "EXP-B",
            "exporter": exporter_b,
        },
    ]
    snapshot_response = client.post(
        f"/import-processes/{process_id}/duimp-snapshots",
        headers=headers,
        json={
            "duimp_number": "26BR0000777777-1",
            "duimp_version": "1",
            "raw_payload": {
                "numero": "26BR0000777777-1",
                "versao": "1",
                "dataRegistro": "2026-08-18",
                "localDesembaraco": "PORTO DE PARANAGUA",
                "ufDesembaraco": "PR",
                "dataDesembaraco": "2026-08-18",
                "viaTransporteCodigo": "1",
                "modalidadeImportacao": "direct",
                "foreignSupplier": exporter_a,
                "itens": raw_items,
            },
        },
    )
    assert snapshot_response.status_code == 201, snapshot_response.get_json()
    snapshot_id = snapshot_response.get_json()["id"]

    context_url = f"/import-processes/{process_id}/nfe-context/resolve"
    def review(changes):
        return client.post(context_url, headers=headers, json={
            "duimp_snapshot_id": snapshot_id, "refresh_external": False,
            "overrides": {"exporters": changes},
        })

    invalid = review({"code:EXP-B": {"address.street": "á" * 61}})
    assert invalid.status_code == 400
    assert "exporters.code:EXP-B.address.street" in invalid.get_json()["messages"]
    assert review({"code:missing": {"country_name": "CHINA"}}).status_code == 400
    reviewed = review({"code:EXP-B": {"address.street": "Á" * 60}, "code:EXP-A": {"address.street": "Rua Alpha"}})
    assert reviewed.status_code == 200, reviewed.get_json()
    assert reviewed.get_json()["exporters"]["code:EXP-B"]["item_count"] == 1
    assert reviewed.get_json()["exporters"]["code:EXP-A"]["item_count"] == 2

    classification = client.put(
        f"/import-processes/{process_id}/item-classifications",
        headers=headers,
        json={
            "duimp_snapshot_id": snapshot_id,
            "items": [
                {
                    "duimp_item_number": "1",
                    "import_purpose": "resale",
                    "tax_rule_id": rule_ids["resale"],
                },
                {
                    "duimp_item_number": "2",
                    "import_purpose": "use_consumption",
                    "tax_rule_id": rule_ids["use_consumption"],
                },
                {
                    "duimp_item_number": "3",
                    "import_purpose": "resale",
                    "tax_rule_id": rule_ids["resale"],
                },
            ],
        },
    )
    assert classification.status_code == 200, classification.get_json()
    assert classification.get_json()["ready_for_draft"] is True

    excessive = client.post(
        f"/import-processes/{process_id}/nfe-document-plan",
        headers=headers,
        json={"duimp_snapshot_id": snapshot_id, "international_totals": {"freight": "29.90"}},
    )
    assert excessive.status_code == 400
    assert "centavo" in excessive.get_json()["message"]

    created = client.post(
        f"/import-processes/{process_id}/nfe-document-plan",
        headers=headers,
        json={
            "duimp_snapshot_id": snapshot_id,
            "additional_costs": {
                "afrmm": "0",
                "siscomex_fee": "0",
                "thc": "0",
                "other": "0.07",
            },
        },
    )
    assert created.status_code == 201, created.get_json()
    plan = created.get_json()
    assert plan["allocation_basis"] == "customs_value"
    assert plan["include_international_costs_in_product"] is True
    assert plan["totals"] == {
        "cif_value": "535.00",
        "international_allocated": {"freight": "30.00", "insurance": "5.00"},
        "international_totals": {},
        "manual_shared_costs": {"afrmm": "0", "siscomex_fee": "0", "thc": "0", "other": "0.07"},
        "documents_count": 2,
        "items_count": 3,
        "customs_value": "500.00",
        "shared_costs": "0.07",
        "planned_value": "500.07",
    }
    assert plan["reconciliation"]["balanced"] is True

    documents = {document["exporter_code"]: document for document in plan["documents"]}
    assert set(documents) == {"EXP-A", "EXP-B"}
    assert documents["EXP-A"]["items_count"] == 2
    assert documents["EXP-A"]["mixed_import_purposes"] is True
    assert documents["EXP-A"]["operation_nature"] == "Importação de mercadorias"
    assert documents["EXP-A"]["item_purposes"] == ["resale", "use_consumption"]
    alpha_items = {
        item["duimp_item_number"]: item
        for item in documents["EXP-A"]["items"]
    }
    assert alpha_items["1"]["allocated_shared_costs"]["other"] == "0.04"
    assert alpha_items["2"]["allocated_shared_costs"]["other"] == "0.02"
    assert documents["EXP-B"]["items"][0]["allocated_shared_costs"]["other"] == "0.01"

    fetched = client.get(
        f"/import-processes/{process_id}/nfe-document-plan",
        headers=headers,
        query_string={"duimp_snapshot_id": snapshot_id},
    )
    assert fetched.status_code == 200
    assert fetched.get_json()["plan"]["id"] == plan["id"]
    assert fetched.get_json()["plan"]["include_international_costs_in_product"] is True

    workflow = client.get(
        f"/import-processes/{process_id}/nfe-workflow-state",
        headers=headers,
        query_string={
            "import_purpose": "resale",
            "environment": "production",
            "series": "1",
        },
    )
    assert workflow.status_code == 200, workflow.get_json()
    workflow_body = workflow.get_json()
    assert workflow_body["next_action"] == "create_child_drafts"
    assert workflow_body["current_step"] == "drafts"
    assert workflow_body["prerequisites"]["planned_documents_count"] == 2

    generated = client.post(
        f"/import-processes/{process_id}/nfe-document-plan/generate-drafts",
        headers=headers,
        json={
            "duimp_snapshot_id": snapshot_id,
            "environment": "production",
            "series": "1",
        },
    )
    assert generated.status_code == 201, generated.get_json()
    generated_body = generated.get_json()
    assert len(generated_body["created_draft_ids"]) == 2
    assert generated_body["plan"]["progress"]["all_drafts_created"] is True
    child_documents = generated_body["plan"]["documents"]
    assert all(document["draft"] for document in child_documents)
    assert len({document["draft"]["id"] for document in child_documents}) == 2

    replayed = client.post(
        f"/import-processes/{process_id}/nfe-document-plan/generate-drafts",
        headers=headers,
        json={
            "duimp_snapshot_id": snapshot_id,
            "environment": "production",
            "series": "1",
        },
    )
    assert replayed.status_code == 200, replayed.get_json()
    assert replayed.get_json()["created_draft_ids"] == []
    assert len(replayed.get_json()["reused_draft_ids"]) == 2

    drafts = client.get(
        f"/import-processes/{process_id}/nfe-drafts",
        headers=headers,
    ).get_json()["items"]
    assert len(drafts) == 2
    assert {draft["items_count"] for draft in drafts} == {1, 2}

    invalid_orientation = client.patch(f"/nfe-drafts/{drafts[0]['id']}", headers=headers,
                                       json={"document": {"print_type": "3"}})
    assert invalid_orientation.status_code == 400
    landscape = client.patch(f"/nfe-drafts/{drafts[0]['id']}", headers=headers,
                             json={"document": {"print_type": "2"}})
    assert landscape.status_code == 200, landscape.get_json()
    working_bundle = client.get(
        f"/import-processes/{process_id}/nfe-document-plan/xmls/unnumbered-download",
        headers=headers,
        query_string={"duimp_snapshot_id": snapshot_id},
    )
    assert working_bundle.status_code == 200, working_bundle.get_json()
    with ZipFile(BytesIO(working_bundle.data)) as archive:
        assert len(archive.namelist()) == 2
        orientations = []
        for filename in archive.namelist():
            xml = archive.read(filename).decode("utf-8")
            root = ET.fromstring(xml)
            orientations.append(root.findtext(".//{http://www.portalfiscal.inf.br/nfe}tpImp"))
            assert "RASCUNHO-SEM-NUMERO" in filename
            assert "Id" not in root.find("{http://www.portalfiscal.inf.br/nfe}infNFe").attrib
            assert root.find(".//{http://www.portalfiscal.inf.br/nfe}nNF") is None
            assert root.find(".//{http://www.portalfiscal.inf.br/nfe}cProd") is not None
            ns = {"nfe": "http://www.portalfiscal.inf.br/nfe"}
            dest = root.find(".//nfe:dest", ns)
            alpha = dest.findtext("nfe:xNome", namespaces=ns) == exporter_a["name"]
            assert dest.findtext("nfe:enderDest/nfe:xLgr", namespaces=ns) == ("Rua Alpha" if alpha else "Á" * 60)
            assert dest.findtext("nfe:enderDest/nfe:cPais", namespaces=ns) == ("1600" if alpha else "0230")
            if root.findtext(".//{http://www.portalfiscal.inf.br/nfe}cProd") == "A-REV":
                ns = {"nfe": "http://www.portalfiscal.inf.br/nfe"}
                item = next(
                    row for row in root.findall(".//nfe:det/nfe:prod", ns)
                    if row.findtext("nfe:cProd", namespaces=ns) == "A-REV"
                )
                assert item.findtext("nfe:vProd", namespaces=ns) == "335.00"
                assert item.find("nfe:vFrete", ns) is None
                assert item.find("nfe:vSeg", ns) is None
                assert root.findtext(".//nfe:ICMSTot/nfe:vFrete", namespaces=ns) == "0.00"
        assert sorted(orientations) == ["1", "2"]
    single_working = client.get(f"/nfe-drafts/{drafts[0]['id']}/unnumbered-xml/download", headers=headers)
    assert single_working.status_code == 200
    assert b"SEM VALOR FISCAL" in single_working.data
    working_preview = client.get(f"/nfe-drafts/{drafts[0]['id']}/unnumbered-xml/danfe-preview", headers=headers)
    assert working_preview.status_code == 200, working_preview.get_json() if working_preview.is_json else None
    page_box = PdfReader(BytesIO(working_preview.data)).pages[0].mediabox
    assert page_box.width > page_box.height
    assert "SEM-NUMERO" in working_preview.headers["Content-Disposition"]
    with client.application.app_context():
        from app.models import NfeXmlVersion, NfeNumberSequence
        assert NfeXmlVersion.query.count() == 0
        assert NfeNumberSequence.query.count() == 0
        assert all(db.session.get(NfeDraft, UUID(row["id"])).number is None for row in drafts)

    # A revisão posterior oferece a correção sem modificar o rascunho nem o XML já gerado.
    assert review({"code:EXP-B": {"address.street": "Nova rua Beta"}}).status_code == 200
    beta = next(row for row in child_documents if row["exporter_code"] == "EXP-B")
    detail = client.get(f"/nfe-drafts/{beta['draft']['id']}", headers=headers).get_json()
    assert detail["reviewedRecipient"]["address"]["street"] == "Nova rua Beta"
    assert detail["draft"]["fiscal_payload"]["recipient"]["address"]["street"] == "Á" * 60
    sequence = client.put(
        f"/clients/{importer_id}/nfe-number-sequences",
        headers=headers,
        json={
            "environment": "production",
            "model": "55",
            "series": "1",
            "current_number": 100,
        },
    )
    assert sequence.status_code == 200, sequence.get_json()

    def generate_batch():
        return client.post(
            f"/import-processes/{process_id}/nfe-document-plan/generate-xmls",
            headers=headers,
            json={"duimp_snapshot_id": snapshot_id},
        )

    # Simula XMLs v1 persistidos antes da correção, sem editar os rascunhos.
    with monkeypatch.context() as legacy:
        legacy.setattr("app.services.nfe_xml_builder.xml_text", lambda tag, value: value)
        failed = generate_batch().get_json()
        assert not failed["all_valid"]
        assert all("xFant" in item["xsd_errors"][0]["message"] for item in failed["results"])
        assert generate_batch().get_json()["results"] == failed["results"]

    xml_batch = generate_batch()
    assert xml_batch.status_code == 200, xml_batch.get_json()
    xml_body = xml_batch.get_json()
    assert len(xml_body["results"]) == 2
    assert xml_body["all_valid"] is True
    assert all(result.get("xml_version_id") for result in xml_body["results"]), xml_body
    xml_documents = xml_body["plan"]["documents"]
    previous = {doc["id"]: doc["draft"] for doc in failed["plan"]["documents"]}
    for doc in xml_documents:
        old, new = previous[doc["id"]], doc["draft"]
        assert old["latest_xml"]["version_number"] == 1
        assert new["latest_xml"]["version_number"] == 2
        assert all(old[k] == new[k] for k in ("id", "number", "series", "access_key"))
        original = client.get(
            f"/nfe-drafts/{old['id']}/xml-versions/{old['latest_xml']['id']}/download",
            headers=headers,
        )
        assert "Importadora – Filial" in original.data.decode()
    assert generate_batch().get_json()["results"] == xml_body["results"]
    assert len({document["draft"]["number"] for document in xml_documents}) == 2
    assert len({document["draft"]["access_key"] for document in xml_documents}) == 2

    bundle = client.get(
        f"/import-processes/{process_id}/nfe-document-plan/xmls/download",
        headers=headers,
        query_string={"duimp_snapshot_id": snapshot_id},
    )
    assert bundle.status_code == 200
    assert bundle.content_type == "application/zip"

    completed_workflow = client.get(
        f"/import-processes/{process_id}/nfe-workflow-state",
        headers=headers,
        query_string={
            "import_purpose": "resale",
            "environment": "production",
            "series": "1",
        },
    )
    assert completed_workflow.status_code == 200
    assert completed_workflow.get_json()["next_action"] == "completed"

    _check_renumbering(client, headers, xml_documents, generate_batch)

    legacy_draft = client.post(
        f"/import-processes/{process_id}/nfe-draft/from-duimp",
        headers=headers,
        json={
            "environment": "production",
            "series": "1",
            "import_purpose": "resale",
            "duimp_snapshot_id": snapshot_id,
        },
    )
    assert legacy_draft.status_code == 400
    assert "múltiplos exportadores" in legacy_draft.get_json()["message"]

    separate = client.post(
        f"/import-processes/{process_id}/nfe-document-plan",
        headers=headers,
        json={
            "duimp_snapshot_id": snapshot_id,
            "include_international_costs_in_product": False,
            "international_totals": {"freight": "29.99"},
            "additional_costs": {"other": "0.07"},
        },
    )
    assert separate.status_code == 201, separate.get_json()
    assert separate.get_json()["include_international_costs_in_product"] is False
    regenerated = client.post(
        f"/import-processes/{process_id}/nfe-document-plan/generate-drafts",
        headers=headers,
        json={"duimp_snapshot_id": snapshot_id, "environment": "production", "series": "1"},
    )
    assert regenerated.status_code == 201, regenerated.get_json()
    assert len(regenerated.get_json()["created_draft_ids"]) == 2
    separate_bundle = client.get(
        f"/import-processes/{process_id}/nfe-document-plan/xmls/unnumbered-download",
        headers=headers,
        query_string={"duimp_snapshot_id": snapshot_id},
    )
    assert separate_bundle.status_code == 200
    ns = {"nfe": "http://www.portalfiscal.inf.br/nfe"}
    with ZipFile(BytesIO(separate_bundle.data)) as archive:
        products = [
            item for name in archive.namelist()
            for item in ET.fromstring(archive.read(name)).findall(".//nfe:det/nfe:prod", ns)
        ]
        separated_product = next(
            row for row in products if row.findtext("nfe:cProd", namespaces=ns) == "A-REV"
        )
        assert separated_product.findtext("nfe:vProd", namespaces=ns) == "300.00"
        assert separated_product.findtext("nfe:vFrete", namespaces=ns) == "29.99"
        assert sum(row.find("nfe:vFrete", ns) is not None for row in products) == 1
        assert separated_product.findtext("nfe:vSeg", namespaces=ns) == "5.00"


def test_provider_connection_post_reactivates_existing_scope(api):
    client, headers, _ = api
    payload = {
        "provider": "portal_unico",
        "environment": "production",
        "auth_type": "api_key",
        "status": "inactive",
        "credentials_ref": "gcp:PORTAL_UNICO_OLD",
        "config_json": {"role_type": "IMPEXP"},
    }

    created = client.post(
        "/external-provider-connections",
        headers=headers,
        json=payload,
    )
    assert created.status_code == 201
    connection_id = created.get_json()["id"]

    payload.update(
        {
            "status": "active",
            "credentials_ref": "gcp:PORTAL_UNICO",
        }
    )
    updated = client.post(
        "/external-provider-connections",
        headers=headers,
        json=payload,
    )
    assert updated.status_code == 201
    assert updated.get_json()["id"] == connection_id
    assert updated.get_json()["status"] == "ACTIVE"
    assert updated.get_json()["credentials_ref"] == "gcp:PORTAL_UNICO"

    listed = client.get(
        (
            "/external-provider-connections"
            "?provider=portal_unico&environment=production&status=active"
        ),
        headers=headers,
    )
    assert listed.status_code == 200
    assert listed.get_json()["total"] == 1

def test_process_dashboard_groups_by_client_and_exposes_next_action(
    api,
    monkeypatch,
):
    client, headers, importer_id = api

    existing_client = db.session.get(Client, UUID(importer_id))
    second_client = Client(
        organization_id=existing_client.organization_id,
        cnpj="11222333000181",
        razao_social="Cliente Painel Aduaneiro Ltda",
        nome_resumido="Cliente Painel",
        ativo=True,
    )
    db.session.add(second_client)
    db.session.commit()

    created = client.post(
        "/import-processes",
        headers=headers,
        json={
            "importer_id": str(second_client.id),
            "source": "portal_unico",
        },
    )
    assert created.status_code == 201

    with monkeypatch.context() as patch:
        patch.setattr(
            ImportNfeService,
            "build_import_process_list_summary",
            lambda *_args, **_kwargs: pytest.fail(
                "O agrupamento não deve recalcular o workflow por processo."
            ),
        )
        grouped = client.get(
            (
                "/import-processes/client-groups"
                "?q=11222333000181&created_by_me=true"
            ),
            headers=headers,
        )
    assert grouped.status_code == 200
    grouped_body = grouped.get_json()
    assert grouped_body["total"] == 1
    assert grouped_body["items"] == [
        {
            "client_id": str(second_client.id),
            "name": "Cliente Painel",
            "legal_name": "Cliente Painel Aduaneiro Ltda",
            "cnpj": "11222333000181",
            "process_count": 1,
            "pending_count": 1,
            "last_updated_at": grouped_body["items"][0]["last_updated_at"],
        }
    ]

    processes = client.get(
        f"/import-processes?importer_id={second_client.id}",
        headers=headers,
    )
    assert processes.status_code == 200
    process = processes.get_json()["items"][0]
    assert process["importer"]["name"] == "Cliente Painel"
    assert process["reference_code"].startswith("NFE-")
    assert process["duimp_number"] is None
    assert process["next_action"] == "configure_fiscal_profile"
    assert process["pending"] is True
    assert process["planned_documents_count"] == 0
    assert process["last_responsible"]["name"] == "Operador Teste"
    assert process["last_responsible"]["is_current_user"] is True


def test_compact_process_list_preserves_filters_without_loading_workflow(api, monkeypatch):
    client, headers, importer_id = api
    created = client.post(
        "/import-processes",
        headers=headers,
        json={"importer_id": importer_id, "source": "portal_unico"},
    )
    assert created.status_code == 201

    with monkeypatch.context() as patch:
        patch.setattr(
            ImportNfeService,
            "build_import_process_list_summary",
            lambda *_args, **_kwargs: pytest.fail("A lista compacta não deve calcular o workflow."),
        )
        listed = client.get(
            f"/import-processes?compact=true&importer_id={importer_id}&limit=10",
            headers=headers,
        )

    assert listed.status_code == 200
    body = listed.get_json()
    assert body["total"] == 1
    assert body["compact"] is True
    assert body["items"] == [{
        "id": created.get_json()["id"],
        "reference_code": created.get_json()["reference_code"],
        "duimp_number": None,
        "status": "created",
        "source": "portal_unico",
        "updated_at": body["items"][0]["updated_at"],
        "importer": {
            "id": importer_id,
            "name": "Importadora Teste Ltda",
            "cnpj": "00000000000191",
        },
    }]


def test_number_sequence_preserves_progress_and_rejects_regression(api):
    client, headers, importer_id = api
    created = client.put(
        f"/clients/{importer_id}/nfe-number-sequences",
        headers=headers,
        json={
            "environment": "production",
            "model": "55",
            "series": "1",
            "current_number": 100,
            "initial_number": 1,
            "status": "active",
        },
    )
    assert created.status_code == 200, created.get_json()
    assert created.get_json()["environment"] == "production"
    assert created.get_json()["status"] == "active"

    listed = client.get(
        f"/clients/{importer_id}/nfe-number-sequences",
        headers=headers,
    )
    assert listed.status_code == 200, listed.get_json()
    assert listed.get_json()[0]["environment"] == "production"
    assert listed.get_json()[0]["status"] == "active"

    preserved = client.put(
        f"/clients/{importer_id}/nfe-number-sequences",
        headers=headers,
        json={
            "environment": "production",
            "model": "55",
            "series": "1",
            "initial_number": 1,
            "status": "active",
        },
    )
    assert preserved.status_code == 200, preserved.get_json()
    assert preserved.get_json()["current_number"] == 100

    rejected = client.put(
        f"/clients/{importer_id}/nfe-number-sequences",
        headers=headers,
        json={
            "environment": "production",
            "model": "55",
            "series": "1",
            "current_number": 99,
            "initial_number": 1,
            "status": "active",
        },
    )
    assert rejected.status_code == 409
    assert rejected.get_json()["error"] == "nfe_sequence_regression"
    assert rejected.get_json()["minimum_safe_number"] == 100


def test_exact_number_is_bound_to_one_draft_and_fiscal_series(api):
    client, headers, importer_id = api
    process = client.post("/import-processes", headers=headers, json={
        "importer_id": str(importer_id), "reference_code": "NUM-DUAS-FILHAS", "source": "manual",
    })
    assert process.status_code == 201, process.get_json()
    with client.application.app_context():
        owner = db.session.get(Client, UUID(str(importer_id))).organization_id
        process_id = UUID(process.get_json()["id"])
        drafts = [NfeDraft(organization_id=owner, import_process_id=process_id, importer_id=UUID(str(importer_id)),
                    series="3", environment="production", fiscal_payload={"document":{"series":"3"}},
                    created_at=datetime.utcnow(), updated_at=datetime.utcnow()) for _ in range(2)]
        db.session.add_all(drafts)
        db.session.commit()
        first, second = [f"/nfe-drafts/{draft.id}/number" for draft in drafts]
    def reserve(url, number, series):
        return client.put(url, headers=headers, json={"number": number, "series": series})
    assert reserve(first, 9, "001").get_json()["series"] == "1"
    assert reserve(second, 9, "01").status_code == 400
    assert reserve(first, 9, "3").status_code == 400
    assert reserve(second, 10, "1").get_json()["number"] == 10
    rows = client.get(f"/clients/{importer_id}/nfe-number-sequences", headers=headers).get_json()
    assert [(s["series"],s["last_reserved_number"]) for s in rows] == [("1",10)]


def _check_renumbering(client, headers, xml_documents, generate_batch):
    from app.models import NfeXmlVersion
    # Substituir uma filha não pode apagar o histórico nem renumerar a irmã.
    original, sibling = [doc["draft"] for doc in xml_documents]
    url = f"/nfe-drafts/{original['id']}/number"
    change = {"series": "3", "number": 1, "confirmed": True,
              "replace": {key: original[key] for key in ("number", "series", "updated_at")}}
    assert client.put(url, headers=headers, json={**change, "confirmed": False}).status_code == 400
    assert client.put(url, headers=headers, json={**change, "series": "001"}).status_code == 400
    changed = client.put(url, headers=headers, json=change)
    assert changed.status_code == 200, changed.get_json()
    new_id = changed.get_json()["draft_id"]
    assert client.put(url, headers=headers, json=change).status_code == 400
    with client.application.app_context():
        archived = db.session.get(NfeDraft, UUID(original["id"]))
        new = db.session.get(NfeDraft, UUID(new_id))
        assert archived.deletion_mode == "archived" and archived.access_key and archived.xml_versions
        assert not new.xml_versions and not new.access_key and new.number == 1 and new.series == "3"
        assert new.fiscal_payload["items"] == archived.fiscal_payload["items"]
        assert new.fiscal_payload["totals"] == archived.fiscal_payload["totals"]
        assert new.fiscal_payload["audit_trail"][-1]["previous"]["draft_id"] == original["id"]
    batch = generate_batch().get_json()
    assert batch["all_valid"], batch["results"]
    reloaded = {doc["draft"]["id"]: doc["draft"] for doc in batch["plan"]["documents"]}
    assert reloaded[new_id]["access_key"][22:34] == "003000000001"
    assert reloaded[sibling["id"]]["latest_xml"]["id"] == sibling["latest_xml"]["id"]

    # Reproduz uma assinatura sem A1 nem acesso à SEFAZ.
    def simulate_signature(summary):
        draft = db.session.get(NfeDraft, UUID(summary["id"]))
        now = datetime.utcnow()
        row = NfeIssuance(
            organization_id=draft.organization_id, importer_id=draft.importer_id,
            nfe_draft_id=draft.id, import_process_id=draft.import_process_id,
            model="55", environment="production", status="signed",
            number=draft.number, series=draft.series, access_key=draft.access_key,
            created_at=now, updated_at=now, idempotency_key=str(draft.id), request_hash="test",
        )
        draft.status = "signed"
        db.session.add_all([row, NfeXmlVersion(
            nfe_draft_id=draft.id, version_number=summary["latest_xml"]["version_number"],
            xml_type="signed", access_key=draft.access_key, xsd_valid=True,
            generated_at=now, xml_content="<test/>")])
        db.session.commit()
        return row

    def replace(summary, number):
        return client.put(f"/nfe-drafts/{summary['id']}/number", headers=headers, json={
            "series": "4", "number": number, "confirmed": True,
            "replace": {key: summary[key] for key in ("number", "series", "updated_at")},
        })

    first = reloaded[new_id]
    second = reloaded[sibling["id"]]
    signed = simulate_signature(first)
    other = simulate_signature(second)
    assert generate_batch().status_code == 400
    for status in ("processing", "submission_pending", "authorized", "denied", "cancelled", "rejected"):
        other.status = status
        db.session.commit()
        assert replace(second, 1).status_code == 400
    other.status = "signed"
    db.session.commit()
    assert replace(first, 1).status_code == 200
    db.session.refresh(signed)
    assert signed.status == "failed" and signed.last_error_code == "REPLACED_BEFORE_SUBMISSION"
    assert generate_batch().get_json()["all_valid"]
    other.status = "rejected"
    other.rejection_code = "539"
    other.nfe_draft.status = "rejected"
    now = datetime.utcnow()
    db.session.add(NfeIssuanceAttempt(nfe_issuance_id=other.id, operation="authorization",
                   attempt_number=1, status="succeeded", started_at=now, finished_at=now, response_code="539"))
    db.session.commit()
    assert replace(second, 2).status_code == 200
    db.session.refresh(other)
    assert other.status == "rejected" and other.rejection_code == "539"
