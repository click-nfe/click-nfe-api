from datetime import datetime, timedelta

import jwt
import pytest

from app import create_app
from app.extensions import db
from app.models import Client, Organization, User


class TestConfig:
    TESTING = True
    SECRET_KEY = "tax-rule-resolution-test-secret"
    SQLALCHEMY_DATABASE_URI = "sqlite://"
    SQLALCHEMY_TRACK_MODIFICATIONS = False
    JWT_ACCESS_EXPIRES_SECONDS = 3600
    JWT_REFRESH_EXPIRES_SECONDS = 604800


def _access_token(app, user: User) -> str:
    now = datetime.utcnow()
    return jwt.encode(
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


@pytest.fixture
def tax_rule_api():
    app = create_app(TestConfig)
    with app.app_context():
        db.create_all()
        organization_a = Organization(nome="Empresa Teste A", slug="teste-a")
        organization_b = Organization(nome="Empresa Teste B", slug="teste-b")
        db.session.add_all([organization_a, organization_b])
        db.session.flush()

        admin_a = User(
            organization_id=organization_a.id,
            nome="Administrador Teste A",
            email="admin-a@example.invalid",
            role="admin",
            access_tags=["admin"],
            ativo=True,
        )
        admin_a.set_password("test-password")
        client_a = Client(
            organization_id=organization_a.id,
            cnpj="00000000000191",
            razao_social="Cliente Teste A",
            ativo=True,
        )
        client_b = Client(
            organization_id=organization_b.id,
            cnpj="00000000000272",
            razao_social="Cliente Teste B",
            ativo=True,
        )
        db.session.add_all([admin_a, client_a, client_b])
        db.session.commit()

        yield {
            "http": app.test_client(),
            "headers": {
                "Authorization": f"Bearer {_access_token(app, admin_a)}"
            },
            "client_id": str(client_a.id),
            "other_client_id": str(client_b.id),
        }

        db.session.remove()
        db.drop_all()


def _rule_payload(**overrides):
    payload = {
        "name": "Regra sintética",
        "issuer_state": "PR",
        "import_purpose": "resale",
        "import_modality": "direct",
        "tax_regime": "3",
        "priority": 100,
        "ncm_scope_type": "all",
        "ncm_patterns": [],
        "configuration_json": {
            "cfop": "3102",
            "icms_origin": "1",
            "icms_cst": "90",
            "icms_rate": "12",
        },
    }
    payload.update(overrides)
    return payload


def _create_rule(api, **overrides):
    response = api["http"].post(
        f'/clients/{api["client_id"]}/import-tax-rules',
        headers=api["headers"],
        json=_rule_payload(**overrides),
    )
    assert response.status_code == 201, response.get_json()
    return response.get_json()


def test_simulator_prefers_exact_then_prefix_then_default(tax_rule_api):
    default_rule = _create_rule(
        tax_rule_api,
        name="Regra geral sintética",
        priority=1000,
    )
    prefix_rule = _create_rule(
        tax_rule_api,
        name="Regra de capítulo sintética",
        ncm_scope_type="prefix",
        ncm_patterns=["84"],
        priority=100,
    )
    exact_rule = _create_rule(
        tax_rule_api,
        name="Regra exata sintética",
        ncm_scope_type="exact",
        ncm_patterns=["84212300", "84713012"],
        priority=1,
    )

    expected = (
        ("84212300", exact_rule["id"], "84212300"),
        ("84718000", prefix_rule["id"], "84"),
        ("87087090", default_rule["id"], ""),
    )
    for ncm, expected_rule_id, expected_pattern in expected:
        response = tax_rule_api["http"].post(
            f'/clients/{tax_rule_api["client_id"]}/import-tax-rules/simulate',
            headers=tax_rule_api["headers"],
            json={
                "issuer_state": "PR",
                "tax_regime": "3",
                "import_purpose": "resale",
                "import_modality": "direct",
                "ncm": ncm,
                "reference_date": "2026-09-19",
            },
        )

        assert response.status_code == 200, response.get_json()
        body = response.get_json()
        assert body["status"] == "matched"
        assert body["selected_rule"]["id"] == expected_rule_id
        assert body["selection"]["matched_ncm_pattern"] == expected_pattern


def _create_profile(tax_rule_api):
    profile = tax_rule_api["http"].put(
        f'/clients/{tax_rule_api["client_id"]}/fiscal-profile',
        headers=tax_rule_api["headers"],
        json={
            "legal_name": "Cliente Fiscal Sintético",
            "cnpj": "00000000000191",
            "state_registration": "1234567890",
            "tax_regime": "3",
            "street": "Rua de Teste",
            "number": "100",
            "district": "Bairro de Teste",
            "city_code": "4106902",
            "city_name": "Cidade de Teste",
            "state": "PR",
            "zip_code": "80000000",
        },
    )
    assert profile.status_code == 200, profile.get_json()


def test_items_resolve_independently_and_detect_stale_snapshot(tax_rule_api):
    _create_profile(tax_rule_api)

    default_rule = _create_rule(
        tax_rule_api,
        name="Regra geral sintética",
        priority=1000,
    )
    exact_rule = _create_rule(
        tax_rule_api,
        name="Regra exata sintética",
        ncm_scope_type="exact",
        ncm_patterns=["84212300"],
        priority=1,
    )

    process = tax_rule_api["http"].post(
        "/import-processes",
        headers=tax_rule_api["headers"],
        json={"importer_id": tax_rule_api["client_id"], "source": "manual"},
    )
    assert process.status_code == 201, process.get_json()
    process_id = process.get_json()["id"]

    snapshot = tax_rule_api["http"].post(
        f"/import-processes/{process_id}/duimp-snapshots",
        headers=tax_rule_api["headers"],
        json={
            "duimp_number": "26BR0000999999-1",
            "raw_payload": {
                "numero": "26BR0000999999-1",
                "dataRegistro": "2026-09-19",
                "modalidadeImportacao": "direct",
                "itens": [
                    {
                        "numeroItem": "1",
                        "codigoProduto": "TESTE-001",
                        "descricao": "Item sintético um",
                        "ncm": "84212300",
                        "quantidade": "1",
                        "unidade": "UN",
                        "valorProduto": "100.00",
                    },
                    {
                        "numeroItem": "2",
                        "codigoProduto": "TESTE-002",
                        "descricao": "Item sintético dois",
                        "ncm": "87087090",
                        "quantidade": "1",
                        "unidade": "UN",
                        "valorProduto": "100.00",
                    },
                ],
            },
        },
    )
    assert snapshot.status_code == 201, snapshot.get_json()
    snapshot_id = snapshot.get_json()["id"]

    classified = tax_rule_api["http"].put(
        f"/import-processes/{process_id}/item-classifications",
        headers=tax_rule_api["headers"],
        json={
            "duimp_snapshot_id": snapshot_id,
            "items": [
                {"duimp_item_number": "1", "import_purpose": "resale"},
                {"duimp_item_number": "2", "import_purpose": "resale"},
            ],
        },
    )
    assert classified.status_code == 200, classified.get_json()
    items = {
        item["duimp_item_number"]: item
        for item in classified.get_json()["items"]
    }
    assert items["1"]["tax_rule"]["id"] == exact_rule["id"]
    assert items["2"]["tax_rule"]["id"] == default_rule["id"]
    assert items["1"]["tax_rule"]["applied_revision"] == 1

    updated = tax_rule_api["http"].put(
        (
            f'/clients/{tax_rule_api["client_id"]}/import-tax-rules/'
            f'{exact_rule["id"]}'
        ),
        headers=tax_rule_api["headers"],
        json={
            "configuration_json": {
                "cfop": "3102",
                "icms_origin": "1",
                "icms_cst": "90",
                "icms_rate": "18",
            }
        },
    )
    assert updated.status_code == 200, updated.get_json()
    assert updated.get_json()["revision"] == 2

    state = tax_rule_api["http"].get(
        f"/import-processes/{process_id}/item-classifications",
        headers=tax_rule_api["headers"],
        query_string={"duimp_snapshot_id": snapshot_id},
    )
    assert state.status_code == 200, state.get_json()
    items = {
        item["duimp_item_number"]: item
        for item in state.get_json()["items"]
    }
    assert items["1"]["status"] == "stale_tax_rule"
    assert items["1"]["tax_rule"]["revision"] == 2
    assert items["1"]["tax_rule"]["applied_revision"] == 1
    assert items["2"]["status"] == "classified"


def test_simulator_cannot_access_another_organization(tax_rule_api):
    response = tax_rule_api["http"].post(
        (
            f'/clients/{tax_rule_api["other_client_id"]}'
            "/import-tax-rules/simulate"
        ),
        headers=tax_rule_api["headers"],
        json={
            "issuer_state": "PR",
            "tax_regime": "3",
            "import_purpose": "resale",
            "import_modality": "direct",
            "ncm": "84212300",
            "reference_date": "2026-09-19",
        },
    )

    assert response.status_code == 400
    assert response.get_json() == {
        "error": "bad_request",
        "message": "Cliente não encontrado para a organização atual.",
    }


@pytest.fixture
def shared_ncm(tax_rule_api):
    api = tax_rule_api
    _create_profile(api)
    http, headers = api["http"], api["headers"]
    scope = dict(import_purpose="fixed_asset", ncm_scope_type="exact", ncm_patterns=["84249090"])
    config = dict(cfop="3551", icms_origin="1", icms_cst="90", icms_rate="19.5",
                  icms_tax_treatment_confirmed=True)
    auto = _create_rule(api, **scope, name="Peças", configuration_json=config)
    manual = _create_rule(api, **scope, name="Máquina", configuration_json={
        **config, "icms_rate": "0", "icms_gross_up_rate": "19.5", "item_selection_only": True,
    })
    process = http.post("/import-processes", headers=headers,
                        json={"importer_id": api["client_id"], "source": "manual"}).get_json()
    path = f'/import-processes/{process["id"]}'
    snapshot = http.post(f"{path}/duimp-snapshots", headers=headers, json={
        "duimp_number": "26BR0000999999-1",
        "raw_payload": {
            "numero": "26BR0000999999-1", "dataRegistro": "2026-09-19",
            "modalidadeImportacao": "direct",
            "foreignSupplier": {"code": "EXP-A", "name": "Exporter Alpha Ltd",
                                "foreign_tax_id": "ALPHA-001", "country_code": "1600",
                                "country_name": "CHINA", "address": {"street": "Rua Alpha"}},
            "itens": [
                {"numeroItem": str(n), "codigoProduto": f"TESTE-{n}", "descricao": f"Item {n}",
                 "ncm": "84249090", "quantidade": "1", "unidade": "UN", "valorProduto": "80.50"}
                for n in range(1, 13)
            ],
        },
    }).get_json()
    url = f"{path}/item-classifications"
    query = {"duimp_snapshot_id": snapshot["id"]}

    def read():
        return http.get(url, headers=headers, query_string=query).get_json()

    def save(**choice):
        items = [{"duimp_item_number": str(n), "import_purpose": "fixed_asset"} for n in range(1, 13)]
        items[0].update(choice)
        return http.put(url, headers=headers, json={**query, "items": items})

    return auto, manual, read, save


def test_explicit_rule_survives_reclassification_without_affecting_siblings(shared_ncm, tax_rule_api):
    auto, manual, read, save = shared_ncm
    state = read()
    options = state["rule_options_by_ncm"]["84249090"]
    assert {r["id"]: r["item_selection_only"] for r in options} == {auto["id"]: False, manual["id"]: True}
    saved = save(tax_rule_id=manual["id"], tax_rule_revision=1)
    assert saved.status_code == 200, saved.get_json()
    assert saved.get_json()["ready_for_draft"]
    assert save().status_code == 200  # Older clients omit tax_rule_id.
    first, *others = (item["tax_rule"] for item in read()["items"])
    assert first["id"] == manual["id"] and first["explicit_rule"]
    assert len(others) == 11
    assert all(r["id"] == auto["id"] and not r["explicit_rule"] for r in others)

    draft = tax_rule_api["http"].post(
        f'/import-processes/{state["process_id"]}/nfe-draft/from-duimp',
        headers=tax_rule_api["headers"],
        json={"environment": "production", "series": "1", "import_purpose": "fixed_asset",
              "duimp_snapshot_id": state["snapshot_id"]},
    )
    assert draft.status_code == 201, draft.get_json()
    taxes = [i["tax_payload"]["icms"] for i in draft.get_json()["draft"]["fiscal_payload"]["items"]]
    assert [t["value"] for t in taxes] == ["0.00"] + ["19.50"] * 11
    assert all(t["base"] == "100.00" for t in taxes)
    reset = save(tax_rule_id=None).get_json()["items"][0]["tax_rule"]
    assert reset["id"] == auto["id"] and not reset["explicit_rule"]


def test_unavailable_item_rule_never_silently_falls_back(shared_ncm, tax_rule_api):
    auto, manual, read, save = shared_ncm
    api = tax_rule_api
    assert save(tax_rule_id=manual["id"]).status_code == 200
    wrong_ncm = _create_rule(api, import_purpose="fixed_asset", ncm_scope_type="exact",
                             ncm_patterns=["84242000"])
    assert save(tax_rule_id=wrong_ncm["id"]).status_code == 400
    path = f'/clients/{api["client_id"]}/import-tax-rules/{manual["id"]}'
    assert api["http"].put(path, headers=api["headers"], json={"priority": 120}).status_code == 200
    assert save(tax_rule_id=manual["id"], tax_rule_revision=1).status_code == 400
    assert save().status_code == 400
    assert read()["items"][0]["status"] == "stale_tax_rule"
    assert save(tax_rule_id=manual["id"], tax_rule_revision=2).status_code == 200
    assert api["http"].delete(path, headers=api["headers"]).status_code == 204
    assert save(tax_rule_id=manual["id"]).status_code == 400
    state = read()
    assert state["items"][0]["status"] == "inactive_tax_rule"
    assert [r["id"] for r in state["rule_options_by_ncm"]["84249090"]] == [auto["id"]]


def test_pr_documents_preview_apply_and_undo(shared_ncm, tax_rule_api):
    _, manual, read, save = shared_ncm
    assert save(tax_rule_id=manual["id"]).status_code == 200
    state = read()
    http, headers = tax_rule_api["http"], tax_rule_api["headers"]
    url = f'/import-processes/{state["process_id"]}/nfe-document-plan'
    query = {"duimp_snapshot_id": state["snapshot_id"]}
    plan = http.post(url, headers=headers, json={**query, "additional_costs": {"thc": "0.12"}})
    assert plan.status_code == 201, plan.get_json()
    generate = http.post(url + "/generate-drafts", headers=headers,
                         json={**query, "series": "1", "environment": "production"})
    assert generate.status_code == 201, generate.get_json()
    draft_url = "/nfe-drafts/" + generate.get_json()["created_draft_ids"][0]

    def get():
        return http.get(draft_url, headers=headers).get_json()["draft"]

    def patch(**data):
        return http.patch(draft_url, headers=headers, json=data)

    draft = get()
    original = draft["fiscal_payload"]["totals"]
    # Centavo de THC da máquina suspensa para a última peça tributada.
    reference = dict(duimp="26BR00009999991", cif="966.00", base="1200.12", icms="214.50",
                     invoice="1180.62", items=[
                         dict(number=str(n), ncm="84249090", cif="80.50",
                              base="100.00" if n == 1 else "100.02" if n == 12 else "100.01",
                              icms="0.00" if n == 1 else "19.50")
                         for n in reversed(range(1, 13))
                     ])
    command = dict(reference=reference, updated_at=draft["updated_at"], reason="Resumo do estado e guia.")
    for wrong in ({"duimp": "26BR00009999992"}, {"invoice": "1180.61"}, {"icms": "214.49"},
                  {"items": reference["items"][1:]}, {"items": reference["items"] * 2}):
        invalid = {**command, "reference": {**reference, **wrong}, "action": "apply"}
        assert patch(pr_reconciliation=invalid).status_code == 400
    preview = patch(pr_reconciliation=dict(command, action="preview"))
    assert preview.status_code == 200, preview.get_json()
    assert preview.get_json()["draft"]["fiscal_payload"]["pr_reconciliation"]["thc_moved"] == "0.01"
    assert get() == draft
    apply = patch(pr_reconciliation=dict(command, action="apply"))
    assert apply.status_code == 200, apply.get_json()
    result = get()["fiscal_payload"]
    assert result["items"][0]["other_value"] == "0.00"
    assert result["items"][-1]["other_value"] == "0.02"
    assert result["totals"]["icms_value"] == "214.50"
    assert result["audit_trail"][-1]["reason"] == command["reason"]
    assert patch(pr_reconciliation=dict(command, action="apply")).status_code == 400
    assert patch(additional_costs={"thc": "0.13"}).status_code == 400
    assert patch(additional_costs={"thc": "0.12"}, document={"print_type": "2"}).status_code == 200
    assert get()["fiscal_payload"]["totals"] == result["totals"]
    undo = patch(pr_reconciliation=dict(action="undo", updated_at=get()["updated_at"],
                                        reason="Retomar o rateio original."))
    assert undo.status_code == 200, undo.get_json()
    restored = get()["fiscal_payload"]
    assert restored["totals"] == original
    assert "pr_reconciliation" not in restored
    assert restored["document"]["print_type"] == "2"
