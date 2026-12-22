from datetime import datetime, timedelta
from uuid import UUID
from xml.etree import ElementTree as ET

import jwt
import pytest

from app import create_app
from app.extensions import db
from app.models import Client, ImportProcess, NfeDraft, NfeDraftItem, Organization, User
from app.services.nfe_xml_builder import NfeXmlBuilder


class TestConfig:
    TESTING = True
    SECRET_KEY = "draft-editor-test-secret"
    SQLALCHEMY_DATABASE_URI = "sqlite://"
    SQLALCHEMY_TRACK_MODIFICATIONS = False


@pytest.fixture
def api():
    app = create_app(TestConfig)
    with app.app_context():
        db.create_all()
        organization = Organization(nome="Organização Teste", slug="org-editor")
        db.session.add(organization)
        db.session.flush()
        user = User(
            organization_id=organization.id,
            nome="Fiscal Teste",
            email="fiscal-editor@example.invalid",
            role="admin",
            access_tags=["admin"],
            ativo=True,
        )
        user.set_password("test-password")
        importer = Client(
            organization_id=organization.id,
            cnpj="00000000000191",
            razao_social="Importadora Teste Ltda",
            ativo=True,
        )
        db.session.add_all([user, importer])
        db.session.flush()
        process = ImportProcess(
            organization_id=organization.id,
            importer_id=importer.id,
            reference_code="EDITOR-001",
            status="draft_ready",
            source="manual",
            created_by_user_id=user.id,
            created_at=datetime.utcnow(),
            updated_at=datetime.utcnow(),
        )
        db.session.add(process)
        db.session.flush()

        def make_draft(*, number=None, status="ready_for_xml"):
            item_payload = {
                "item_number": 1,
                "duimp_item_number": "1",
                "product_code": "ITEM-1",
                "description": "Mercadoria para teste do editor",
                "ncm": "85044010",
                "cfop": "3102",
                "commercial_unit": "UN",
                "commercial_quantity": "1.0000",
                "commercial_unit_value": "100.0000000000",
                "taxable_unit": "UN",
                "taxable_quantity": "1.0000",
                "taxable_unit_value": "100.0000000000",
                "product_value": "100.00",
                "customs_value": "100.00",
                "net_weight": "10.00",
                "freight_value": "0.00",
                "insurance_value": "0.00",
                "discount_value": "0.00",
                "other_value": "0.00",
                "cost_allocation": {},
                "import_payload": {"addition_number": "1"},
                "tax_payload": {
                    "icms": {
                        "origin": "1",
                        "cst": "90",
                        "base_method": "3",
                        "base": "113.64",
                        "rate": "12.0000",
                        "value": "13.64",
                        "duimp_value": "13.64",
                        "calculation_source": "tax_rule",
                    },
                    "ii": {"base": "100.00", "value": "0.00", "customs_expenses": "0.00", "iof": "0.00"},
                    "ipi": {"base": "100.00", "rate": "0.00", "value": "0.00", "cst": "01"},
                    "pis": {"base": "100.00", "rate": "0.00", "value": "0.00", "cst": "98"},
                    "cofins": {"base": "100.00", "rate": "0.00", "value": "0.00", "cst": "98"},
                },
            }
            draft = NfeDraft(
                organization_id=organization.id,
                import_process_id=process.id,
                importer_id=importer.id,
                model="55",
                purpose="normal",
                operation_type="entry",
                environment="production",
                series="1",
                number=number,
                status=status,
                fiscal_payload={
                    "document": {"model": "55", "operation_type": "entry", "environment": "production", "series": "1"},
                    "duimp": {"number": "26BR0000000000-1"},
                    "items": [item_payload],
                    "additional_costs": {"afrmm": "0.00", "siscomex_fee": "0.00", "thc": "0.00", "other": "0.00"},
                    "reconciliation": {"status": "balanced", "checks": []},
                },
                created_at=datetime.utcnow(),
                updated_at=datetime.utcnow(),
            )
            db.session.add(draft)
            db.session.flush()
            item = NfeDraftItem(
                nfe_draft_id=draft.id,
                item_number=1,
                duimp_item_number="1",
                product_code="ITEM-1",
                description="Mercadoria para teste do editor",
                ncm="85044010",
                cfop="3102",
                commercial_unit="UN",
                commercial_quantity="1",
                commercial_unit_value="100",
                taxable_unit="UN",
                taxable_quantity="1",
                taxable_unit_value="100",
                product_value="100",
                freight_value="0",
                insurance_value="0",
                discount_value="0",
                other_value="0",
                import_payload={"addition_number": "1", "cost_allocation": {}},
                tax_payload=item_payload["tax_payload"],
                created_at=datetime.utcnow(),
                updated_at=datetime.utcnow(),
            )
            db.session.add(item)
            db.session.flush()
            return draft, item

        editable, item = make_draft()
        reserved, _ = make_draft(number=77)
        signed, _ = make_draft(number=78, status="signed")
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
        yield (
            app.test_client(),
            {"Authorization": f"Bearer {token}"},
            str(process.id),
            str(editable.id),
            str(item.id),
            str(reserved.id),
            str(signed.id),
        )
        db.session.remove()
        db.drop_all()


def test_manual_tax_adjustment_is_recalculated_and_audited(api):
    client, headers, _, draft_id, item_id, _, _ = api
    response = client.patch(
        f"/nfe-drafts/{draft_id}/items/{item_id}/tax-adjustment",
        headers=headers,
        json={
            "source": "manual_adjustment",
            "reason": "Correção conferida pela equipe fiscal no processo.",
            "cfop": "3101",
            "icms": {
                "cst": "90",
                "base": "120.00",
                "rate": "12.00",
                "reduction_rate": "0",
            },
        },
    )
    assert response.status_code == 200, response.get_json()
    body = response.get_json()
    icms = body["item"]["tax_payload"]["icms"]
    assert body["item"]["cfop"] == "3101"
    assert icms["value"] == "14.40"
    assert icms["difference"] == "0.76"
    assert icms["calculation_source"] == "manual_adjustment"
    assert body["audit"]["changed_by_name"] == "Fiscal Teste"

    detail = client.get(f"/nfe-drafts/{draft_id}", headers=headers)
    assert detail.status_code == 200
    assert detail.get_json()["auditTrail"][0]["reason"].startswith("Correção")


def test_additional_costs_reallocate_and_refresh_reconciliation(api):
    client, headers, _, draft_id, _, _, _ = api
    response = client.patch(
        f"/nfe-drafts/{draft_id}",
        headers=headers,
        json={
            "additional_costs": {
                "afrmm": "10.00",
                "siscomex_fee": "5.00",
                "thc": "20.00",
                "other": "2.23",
            }
        },
    )
    assert response.status_code == 200, response.get_json()
    payload = response.get_json()["draft"]["fiscal_payload"]
    assert payload["totals"]["afrmm_value"] == "10.00"
    assert payload["totals"]["thc_value"] == "20.00"
    assert payload["reconciliation"]["status"] == "balanced"
    assert payload["audit_trail"][-1]["section"] == "additional_costs"


def test_summary_survives_repeated_editor_saves_and_cost_changes(api):
    client, headers, _, draft_id, item_id, _, _ = api
    item = db.session.get(NfeDraftItem, UUID(item_id))
    item.import_payload = {**item.import_payload, "international_costs_in_product": {
        "original_product_value": "87.00", "freight_value": "10.50", "insurance_value": "2.50",
    }}
    db.session.commit()
    url = f"/nfe-drafts/{draft_id}"
    note = "Fatura 123. Manter esta observação."
    legal = "Texto legal do cliente."
    text = note
    for fee in ("5.00", "7.00", "7.00"):
        # O editor anterior devolve ao PATCH todo o infCpl, não só a observação.
        response = client.patch(url, headers=headers, json={
            "additional_costs": {"siscomex_fee": fee},
            "additional_info": {"automatic_summary": True, "fiscal": "Fisco",
                                "complementary": text, "legal_text": legal},
        })
        assert response.status_code == 200, response.get_json()
        payload = response.get_json()["draft"]["fiscal_payload"]
        text = payload["additional_info"]["complementary"]
    assert text.count("Conforme DUIMP:") == 1
    assert "TAXA SISCOMEX: R$ 7,00" in text
    assert "FRETE INTERNACIONAL: R$ 10,50" in text
    assert "SEGURO INTERNACIONAL: R$ 2,50" in text
    assert text.count(note) == text.count(legal) == 1
    assert payload["additional_info"]["manual_complementary"] == note
    assert payload["additional_info"]["legal_text"] == legal
    assert payload["totals"]["freight_value"] == payload["totals"]["insurance_value"] == "0.00"
    root = ET.Element("infNFe")
    NfeXmlBuilder()._build_additional_info(root, payload["additional_info"])
    assert root.findtext(".//{*}infCpl") == text
    assert root.findtext(".//{*}infAdFisco") == "Fisco"


def test_legacy_repeated_prefixes_are_removed_only_for_this_duimp(api):
    client, headers, _, draft_id, _, _, _ = api
    url = f"/nfe-drafts/{draft_id}"
    old = (
        "Conforme DUIMP: 26BR0000000000-1. Registrada em: não informada. "
        "II: R$ 0,00; TAXA SISCOMEX: R$ 154,23; FRETE INTERNACIONAL: R$ 0,00; "
        "THC: R$ 0,00; AFRMM: R$ 0,00; TUM: R$ 0,00; SEGURO INTERNACIONAL: R$ 0,00; "
        "COFINS: R$ 2.476,22; PIS: R$ 538,86."
    )
    other = old.replace("26BR0000000000-1", "26BR0000000001-0")
    note = f"{other} Texto complementar livre."
    combined = " ".join([old] * 5 + [old.replace("FRETE INTERNACIONAL: R$ 0,00",
                                                  "FRETE INTERNACIONAL: R$ 6.756,10"), note])
    response = client.patch(url, headers=headers, json={"additional_info": {
        "automatic_summary": True, "complementary": combined,
    }})
    assert response.status_code == 200, response.get_json()
    info = response.get_json()["draft"]["fiscal_payload"]["additional_info"]
    assert info["complementary"].count("26BR0000000000-1") == 1
    assert info["manual_complementary"] == note
    assert info["complementary"].endswith(note)


def test_manual_and_legal_text_survive_partial_updates_and_mode_switch(api):
    client, headers, _, draft_id, _, _, _ = api
    url = f"/nfe-drafts/{draft_id}"

    def save(**changes):
        response = client.patch(url, headers=headers, json={"additional_info": changes})
        assert response.status_code == 200, response.get_json()
        return response.get_json()["draft"]["fiscal_payload"]["additional_info"]

    note = "Fatura A. Conforme DUIMP: referência livre. Fatura A."
    manual = save(automatic_summary=False, complementary=note, legal_text="Base legal A.")
    assert manual["complementary"] == note + " Base legal A."
    assert save(fiscal="Texto fiscal")["complementary"] == manual["complementary"]
    auto = save(automatic_summary=True, legal_text="Base legal B.")
    assert auto["complementary"] == f'{auto["generated_summary"]} {note} Base legal B.'
    assert auto["fiscal"] == "Texto fiscal"
    assert save(automatic_summary=False, legal_text=None)["complementary"] == note
    assert save(complementary=None)["complementary"] is None


def test_item_metadata_update_cannot_restore_stale_cost_allocation(api):
    client, headers, _, draft_id, item_id, _, _ = api
    costs = client.patch(
        f"/nfe-drafts/{draft_id}",
        headers=headers,
        json={"additional_costs": {
            "afrmm": "10.00", "tum": "2.00", "siscomex_fee": "5.00",
        }},
    )
    assert costs.status_code == 200, costs.get_json()
    item = client.patch(
        f"/nfe-drafts/{draft_id}/items/{item_id}",
        headers=headers,
        json={"import_payload": {
            "addition_number": "1",
            "manufacturer_code": "FAB-1",
            "cost_allocation": {},
            "afrmm_value": "0.00",
        }},
    )
    assert item.status_code == 200, item.get_json()
    validated = client.post(f"/nfe-drafts/{draft_id}/validate", headers=headers)
    assert validated.status_code == 200, validated.get_json()
    assert not any(
        error["field"] == "reconciliation"
        for error in validated.get_json()["errors"]
    ), validated.get_json()
    detail = client.get(f"/nfe-drafts/{draft_id}", headers=headers).get_json()
    assert detail["draft"]["fiscal_payload"]["totals"]["afrmm_value"] == "10.00"
    assert detail["draft"]["fiscal_payload"]["totals"]["tum_value"] == "2.00"
    assert detail["draft"]["fiscal_payload"]["totals"]["siscomex_fee"] == "5.00"
    assert detail["items"][0]["import_payload"]["manufacturer_code"] == "FAB-1"


def test_edit_legacy_product_and_clear_complement_without_changing_import_data(api):
    client, headers, _, draft_id, item_id, _, _ = api
    url = f"/nfe-drafts/{draft_id}"
    row = db.session.get(NfeDraftItem, UUID(item_id))
    name = "Medidor " + "A" * 108
    row.description = name
    row.import_payload = {**row.import_payload, "additional_info": name + " Faixa de 950 Ω."}
    db.session.commit()

    def detail():
        return client.get(url, headers=headers).get_json()

    def change(**changes):
        response = client.patch(f"{url}/items/{item_id}", headers=headers, json=changes)
        assert response.status_code == 200, response.get_json()
        return response.get_json()

    original = detail()["items"][0]
    assert original["product_text"]["additional_info"] == "Faixa de 950 OHMS."
    assert original["import_payload"]["additional_info"].startswith(name)
    renamed = change(description="Medidor de precisão")
    assert renamed["import_payload"]["additional_info"] == "Faixa de 950 OHMS."
    change(import_payload={"additional_info": "  Faixa 10 a 950 Ω. ", "sequence_number": "1"})
    edited = detail()
    assert edited["draft"]["fiscal_payload"]["items"][0]["additional_info"] == "Faixa 10 a 950 OHMS."
    assert edited["items"][0]["description"] == "Medidor de precisão"
    assert edited["items"][0]["tax_payload"] == original["tax_payload"]
    change(import_payload={"additional_info": None})
    cleared = detail()
    assert cleared["draft"]["fiscal_payload"]["items"][0]["additional_info"] is None
    assert cleared["items"][0]["import_payload"]["sequence_number"] == "1"
    assert cleared["items"][0]["import_payload"]["addition_number"] == "1"
    assert cleared["draft"]["fiscal_payload"]["totals"] == edited["draft"]["fiscal_payload"]["totals"]


@pytest.mark.parametrize("changes", [
    {"description": "  "}, {"description": "A" * 121},
    {"import_payload": {"additional_info": "A" * 495 + "5 Ω"}},
    {"import_payload": {"additional_info": "Modelo ★"}},
    {"import_payload": {"additional_info": ["valor inválido"]}},
])
def test_item_text_rejected_before_writing(api, changes):
    client, headers, _, draft_id, item_id, _, _ = api
    response = client.patch(f"/nfe-drafts/{draft_id}/items/{item_id}", headers=headers, json=changes)
    assert response.status_code == 400
    row = db.session.get(NfeDraftItem, UUID(item_id))
    assert row.description == "Mercadoria para teste do editor"
    assert not row.import_payload.get("additional_info")


def test_draft_editor_rejects_zero_bacen_country_code(api):
    client, headers, _, draft_id, _, _, _ = api
    response = client.patch(
        f"/nfe-drafts/{draft_id}",
        headers=headers,
        json={
            "foreign_supplier": {
                "country_code": "0000",
                "country_name": "China, República Popular",
            }
        },
    )

    assert response.status_code == 400
    assert response.get_json()["error"] == "validation_error"
    assert "country_code" in response.get_json()["messages"]["foreign_supplier"]


def test_draft_removal_is_logical_and_reserved_number_is_archived(api):
    client, headers, process_id, draft_id, _, reserved_id, _ = api
    deleted = client.delete(
        f"/nfe-drafts/{draft_id}",
        headers=headers,
        json={"reason": "Rascunho duplicado criado durante a conferência."},
    )
    assert deleted.status_code == 200
    assert deleted.get_json()["deletion_mode"] == "deleted"
    assert deleted.get_json()["requires_inutilization_review"] is False
    assert client.get(f"/nfe-drafts/{draft_id}", headers=headers).status_code == 404

    archived = client.post(
        f"/nfe-drafts/{reserved_id}/remove",
        headers=headers,
        json={"reason": "Numeração reservada incorretamente e deve ser revisada."},
    )
    assert archived.status_code == 200
    assert archived.get_json()["deletion_mode"] == "archived"
    assert archived.get_json()["requires_inutilization_review"] is True

    listed = client.get(f"/import-processes/{process_id}/nfe-drafts", headers=headers)
    removed = {row["id"]: row for row in listed.get_json()["items"]}
    assert removed[draft_id]["deletion_mode"] == "deleted"
    assert removed[reserved_id]["deletion_mode"] == "archived"


def test_signed_draft_cannot_be_removed(api):
    client, headers, _, _, _, _, signed_id = api
    response = client.delete(
        f"/nfe-drafts/{signed_id}",
        headers=headers,
        json={"reason": "Tentativa de remover documento já assinado fiscalmente."},
    )
    assert response.status_code == 400
    assert "assinados" in response.get_json()["message"]
