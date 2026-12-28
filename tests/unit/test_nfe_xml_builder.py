from xml.etree import ElementTree as ET

import pytest

from app.services.nfe_xml_builder import NfeXmlBuilder, NfeXmlBuildError
from app.services.nfe_xsd_validator import NfeXsdValidator


NS = {"nfe": "http://www.portalfiscal.inf.br/nfe"}


def payload():
    return {
        "document": {
            "state_code": "41",
            "cnf": "76336237",
            "operation_nature": "Importação",
            "series": "1",
            "number": 14422,
            "issue_datetime": "2026-07-16T11:18:38-03:00",
            "tp_emis": "1",
            "check_digit": "5",
            "environment": "production",
        },
        "issuer": {
            "cnpj": "00000000000191",
            "legal_name": "IMPORTADORA TESTE LTDA",
            "state_registration": "1234567890",
            "tax_regime": "3",
            "address": {
                "street": "Rua de Teste",
                "number": "100",
                "district": "Centro",
                "city_code": "4106902",
                "city_name": "Curitiba",
                "state": "PR",
                "zip_code": "80000000",
                "country_code": "1058",
                "country_name": "Brasil",
            },
        },
        "recipient": {
            "party_type": "foreign",
            "foreign_id": "",
            "legal_name": "FOREIGN SUPPLIER LTD",
            "address": {
                "street": "EXTERIOR",
                "number": "0",
                "district": "EXTERIOR",
                "city_code": "9999999",
                "city_name": "EXTERIOR",
                "state": "EX",
                "country_code": "1600",
                "country_name": "CHINA",
            },
        },
        "duimp": {
            "number": "26BR0000000000-1",
            "api_number": "26BR00000000001",
            "registration_date": "2026-07-14",
            "clearance_location": "0917800 - PORTO DE PARANAGUA",
            "clearance_state": "PR",
            "clearance_date": "2026-07-15",
            "transport_mode_code": "1",
            "intermediation_type": "1",
        },
        "items": [
            {
                "item_number": 1,
                "product_code": "PROD-001",
                "description": "Produto sanitizado para teste",
                "ncm": "87087090",
                "cfop": "3102",
                "commercial_unit": "PECAS",
                "commercial_quantity": "12",
                "commercial_unit_value": "504.5325",
                "taxable_unit": "PECAS",
                "taxable_quantity": "12",
                "taxable_unit_value": "504.5325",
                "product_value": "6054.39",
                "freight_value": "0",
                "insurance_value": "0",
                "discount_value": "0",
                "other_value": "88.82",
                "import_payload": {
                    "afrmm_value": "53.46",
                    "sequence_number": "1",
                    "manufacturer_code": "0000",
                    "exporter_code": "EXP-TESTE-001",
                },
                "tax_payload": {
                    "icms": {
                        "origin": "1", "cst": "90", "base_method": "3",
                        "base": "9686.49", "rate": "12", "value": "1162.38",
                    },
                    "ipi": {"cst": "49", "base": "7144.18", "rate": "3.25", "value": "232.19"},
                    "ii": {"base": "6054.39", "customs_expenses": "0", "value": "1089.79", "iof": "0"},
                    "pis": {"cst": "98", "base": "6054.39", "rate": "3.12", "value": "188.90"},
                    "cofins": {"cst": "98", "base": "6054.39", "rate": "14.37", "value": "870.02"},
                    "ibs_cbs": {
                        "cst": "000", "classification": "000001", "base": "5011.70",
                        "ibs_uf_rate": "0.1", "ibs_uf_value": "5.01",
                        "ibs_mun_rate": "0", "ibs_mun_value": "0", "ibs_value": "5.01",
                        "cbs_rate": "0.9", "cbs_value": "45.11",
                    },
                },
            }
        ],
        "totals": {
            "icms_base": "9686.49", "icms_value": "1162.38", "products_value": "6054.39",
            "freight_value": "0", "insurance_value": "0", "discount_value": "0",
            "ii_value": "1089.79", "ipi_value": "232.19", "pis_value": "188.90",
            "cofins_value": "870.02", "other_value": "88.82", "invoice_value": "9686.49",
            "ibs_cbs_base": "5011.70", "ibs_uf_value": "5.01", "ibs_mun_value": "0",
            "ibs_value": "5.01", "cbs_value": "45.11", "rtc_invoice_value": "7465.19",
        },
        "transport": {"freight_mode": "9"},
        "payment": {"method": "90", "value": "0"},
        "additional_info": {"complementary": "DUIMP de teste sanitizada."},
    }


def test_builds_unsigned_import_nfe_with_foreign_recipient_and_duimp():
    xml = NfeXmlBuilder().build(
        payload(), access_key="41260700000000000191550010000144221763362375"
    )
    root = ET.fromstring(xml)

    assert root.tag == "{http://www.portalfiscal.inf.br/nfe}NFe"
    inf_nfe = root.find("nfe:infNFe", NS)
    assert inf_nfe.attrib["Id"].startswith("NFe41")
    assert root.findtext(".//nfe:dest/nfe:enderDest/nfe:UF", namespaces=NS) == "EX"
    assert root.findtext(".//nfe:DI/nfe:nDI", namespaces=NS) == "26BR00000000001"
    assert root.findtext(".//nfe:ICMS90/nfe:vICMS", namespaces=NS) == "1162.38"
    assert root.findtext(".//nfe:IBSCBS/nfe:cClassTrib", namespaces=NS) == "000001"
    assert root.findtext(".//nfe:det/nfe:vItem", namespaces=NS) == "9686.49"
    assert root.findtext(".//nfe:total/nfe:vNFTot", namespaces=NS) == "9686.49"
    assert root.find(".//{http://www.w3.org/2000/09/xmldsig#}Signature") is None


def test_unnumbered_working_xml_preserves_items_but_cannot_pass_nfe_xsd():
    data = payload()
    for field in ("number", "cnf", "check_digit"):
        del data["document"][field]
    xml = NfeXmlBuilder().build_unnumbered(data)
    root = ET.fromstring(xml)
    inf_nfe = root.find("nfe:infNFe", NS)
    assert "Id" not in inf_nfe.attrib
    assert root.find(".//nfe:ide/nfe:nNF", NS) is None
    assert root.find(".//nfe:ide/nfe:cNF", NS) is None
    assert root.find(".//nfe:ide/nfe:cDV", NS) is None
    assert root.findtext(".//nfe:prod/nfe:cProd", namespaces=NS) == "PROD-001"
    assert root.findtext(".//nfe:DI/nfe:nDI", namespaces=NS) == "26BR00000000001"
    assert "SEM VALOR FISCAL" in xml
    assert NfeXsdValidator().validate(xml, allow_unsigned=True).is_valid is False



def test_builds_xsd_valid_icms00_group():
    data = payload()
    data["items"][0]["tax_payload"]["icms"] = {
        "origin": "1",
        "cst": "00",
        "base_method": "3",
        "base": "9686.49",
        "rate": "12",
        "value": "1162.38",
    }

    xml = NfeXmlBuilder().build(
        data,
        access_key="41260700000000000191550010000144221763362375",
    )
    root = ET.fromstring(xml)
    icms00 = root.find(".//nfe:ICMS00", NS)

    assert icms00 is not None
    assert icms00.findtext("nfe:orig", namespaces=NS) == "1"
    assert icms00.findtext("nfe:CST", namespaces=NS) == "00"
    assert icms00.findtext("nfe:modBC", namespaces=NS) == "3"
    assert icms00.findtext("nfe:vBC", namespaces=NS) == "9686.49"
    assert icms00.findtext("nfe:pICMS", namespaces=NS) == "12.0000"
    assert icms00.findtext("nfe:vICMS", namespaces=NS) == "1162.38"
    assert root.find(".//nfe:ICMS90", NS) is None
    assert NfeXsdValidator().validate(xml, allow_unsigned=True).is_valid is True


@pytest.mark.parametrize(
    ("cst", "icms_data", "expected"),
    [
        (
            "10",
            {
                "base_method": "3",
                "base": "9585.56",
                "rate": "12",
                "value": "1150.27",
                "st_base_method": "4",
                "st_mva_rate": "40",
                "st_base": "13419.78",
                "st_rate": "18",
                "st_value": "1265.29",
            },
            {"vBC": "9585.56", "pMVAST": "40.0000", "vICMSST": "1265.29"},
        ),
        (
            "20",
            {
                "base_method": "3",
                "base_reduction_rate": "25",
                "base": "6952.16",
                "rate": "12",
                "value": "834.26",
            },
            {"pRedBC": "25.0000", "vBC": "6952.16", "vICMS": "834.26"},
        ),
        (
            "30",
            {
                "st_base_method": "6",
                "st_base": "8435.29",
                "st_rate": "18",
                "st_value": "1518.35",
            },
            {"modBCST": "6", "vBCST": "8435.29", "vICMSST": "1518.35"},
        ),
        (
            "60",
            {
                "retained_st_base": "1000",
                "retained_st_rate": "18",
                "retained_st_value": "180",
            },
            {"vBCSTRet": "1000.00", "pST": "18.0000", "vICMSSTRet": "180.00"},
        ),
        (
            "70",
            {
                "base_method": "3",
                "base_reduction_rate": "25",
                "base": "6952.16",
                "rate": "12",
                "value": "834.26",
                "st_base_method": "4",
                "st_mva_rate": "40",
                "st_base": "12977.37",
                "st_rate": "18",
                "st_value": "1501.67",
            },
            {"pRedBC": "25.0000", "vBCST": "12977.37", "vICMSST": "1501.67"},
        ),
    ],
)
def test_builds_xsd_valid_additional_icms_groups(cst, icms_data, expected):
    data = payload()
    data["items"][0]["tax_payload"]["icms"] = {
        "origin": "1",
        "cst": cst,
        **icms_data,
    }
    data["totals"]["icms_base"] = icms_data.get("base", "0")
    data["totals"]["icms_value"] = icms_data.get("value", "0")
    data["totals"]["icms_st_base"] = icms_data.get("st_base", "0")
    data["totals"]["icms_st_value"] = icms_data.get("st_value", "0")

    xml = NfeXmlBuilder().build(
        data,
        access_key="41260700000000000191550010000144221763362375",
    )
    root = ET.fromstring(xml)
    group = root.find(f".//nfe:ICMS{cst}", NS)

    assert group is not None
    for tag, value in expected.items():
        assert group.findtext(f"nfe:{tag}", namespaces=NS) == value
    assert NfeXsdValidator().validate(xml, allow_unsigned=True).is_valid is True

def test_normalizes_nfe_datetime_to_seconds():
    data = payload()
    data["document"]["issue_datetime"] = "2026-07-16T11:18:38.123456-03:00"

    xml = NfeXmlBuilder().build(
        data,
        access_key="41260700000000000191550010000144221763362375",
    )
    root = ET.fromstring(xml)

    assert (
        root.findtext(".//nfe:ide/nfe:dhEmi", namespaces=NS)
        == "2026-07-16T11:18:38-03:00"
    )


def test_builds_operation_indicators_carrier_and_volume():
    data = payload()
    data["document"].update(
        {
            "presence_indicator": "9",
            "intermediary_indicator": "0",
        }
    )
    data["transport"] = {
        "freight_mode": "1",
        "carrier": {
            "tax_id": "06.255.344/0001-28",
            "name": "S2 LOG",
            "state_registration": "9086113225",
            "address": "RUA VEREADOR ANGELO BURBELLO 800",
            "city_name": "CURITIBA",
            "state": "PR",
        },
        "volume": {
            "quantity": 8,
            "species": "DIVERSOS",
            "net_weight": "46.88800",
            "gross_weight": "51.50000",
        },
    }

    xml = NfeXmlBuilder().build(
        data,
        access_key="41260700000000000191550010000144221763362375",
    )
    root = ET.fromstring(xml)

    assert root.findtext(".//nfe:ide/nfe:indPres", namespaces=NS) == "9"
    assert root.findtext(".//nfe:ide/nfe:indIntermed", namespaces=NS) == "0"
    assert root.findtext(".//nfe:transporta/nfe:CNPJ", namespaces=NS) == (
        "06255344000128"
    )
    assert root.findtext(".//nfe:transporta/nfe:xNome", namespaces=NS) == (
        "S2 LOG"
    )
    assert root.findtext(".//nfe:vol/nfe:pesoL", namespaces=NS) == "46.888"
    assert root.findtext(".//nfe:vol/nfe:pesoB", namespaces=NS) == "51.500"
    assert NfeXsdValidator().validate(xml, allow_unsigned=True).is_valid is True


def test_normalizes_typography_only_in_descriptive_fields_before_validation():
    data = payload()
    data["issuer"]["trade_name"] = "  Logística – Filial SP  "
    data["items"][0]["description"] = "Peça “A” — ac\u0327o & cobre"
    data["additional_info"]["complementary"] = "Teste\r\nde\u202fimportação"
    builder = NfeXmlBuilder()
    xml = builder.build(data, access_key="41260700000000000191550010000144221763362375")
    for content in (xml, builder.build_unnumbered(data)):
        root = ET.fromstring(content)
        assert root.findtext(".//nfe:xFant", namespaces=NS) == "Logística - Filial SP"
        assert root.findtext(".//nfe:xProd", namespaces=NS) == 'Peça "A" - aço & cobre'
        assert root.findtext(".//nfe:infCpl", namespaces=NS) == "Teste de importação"
    assert data["issuer"]["trade_name"] == "  Logística – Filial SP  "
    assert NfeXsdValidator().validate(xml, allow_unsigned=True).is_valid


def test_unknown_character_is_reported_and_product_code_is_not_rewritten():
    data = payload()
    data["issuer"]["trade_name"] = "Empresa ★"
    data["items"][0]["product_code"] = "ABC–123"
    xml = NfeXmlBuilder().build(data, access_key="41260700000000000191550010000144221763362375")
    assert "<cProd>ABC–123</cProd>" in xml
    result = NfeXsdValidator().validate(xml, allow_unsigned=True)
    assert not result.is_valid
    assert any("Nome fantasia do emitente (xFant)" in e["message"] and "U+2605" in e["message"]
               for e in result.errors)


def test_unsigned_xml_passes_official_xsd_with_validation_signature():
    xml = NfeXmlBuilder().build(
        payload(),
        access_key="41260700000000000191550010000144221763362375",
    )

    result = NfeXsdValidator().validate(xml, allow_unsigned=True)

    assert result.is_valid is True
    assert result.errors == []
    assert result.schema_package == "PL_010i_v1.02"
    assert "<Signature" not in xml


def test_xsd_validator_reports_invalid_issue_datetime():
    xml = NfeXmlBuilder().build(
        payload(),
        access_key="41260700000000000191550010000144221763362375",
    )
    xml = xml.replace(
        "2026-07-16T11:18:38-03:00",
        "2026-07-16T11:18:38.123456-03:00",
    )

    result = NfeXsdValidator().validate(xml, allow_unsigned=True)

    assert result.is_valid is False
    assert any("dhEmi" in error["message"] for error in result.errors)


def test_builds_xsd_valid_diagnostic_icms51_without_nominal_values():
    data = payload()
    data["items"][0]["import_payload"]["addition_number"] = "2"
    data["items"][0]["tax_payload"]["icms"] = {
        "origin": "1",
        "cst": "51",
        "base_method": "3",
        "base": "9686.49",
        "rate": None,
        "operation_value": None,
        "deferment_rate": "100",
        "deferred_value": None,
        "value": "0",
        "diagnostic_only": True,
    }
    data["totals"]["icms_value"] = "0"

    xml = NfeXmlBuilder().build(
        data,
        access_key="41260700000000000191550010000144221763362375",
    )
    root = ET.fromstring(xml)
    icms51 = root.find(".//nfe:ICMS51", NS)

    assert icms51 is not None
    assert icms51.findtext("nfe:vBC", namespaces=NS) == "9686.49"
    assert icms51.findtext("nfe:pDif", namespaces=NS) == "100.0000"
    assert icms51.findtext("nfe:vICMS", namespaces=NS) == "0.00"
    assert icms51.find("nfe:pICMS", NS) is None
    assert icms51.find("nfe:vICMSOp", NS) is None
    assert icms51.find("nfe:vICMSDif", NS) is None
    assert root.find(".//nfe:adi/nfe:nAdicao", NS) is None
    assert root.findtext(".//nfe:adi/nfe:nSeqAdic", namespaces=NS) == "1"
    assert NfeXsdValidator().validate(xml, allow_unsigned=True).is_valid is True


def test_builds_xsd_valid_icms51_base_reduction_benefit_and_ipint():
    data = payload()
    data["items"][0]["benefit_code"] = "PR839999"
    data["items"][0]["tax_payload"]["icms"] = {
        "origin": "1",
        "cst": "51",
        "base_method": "3",
        "base_reduction_rate": "100",
        "base": "9686.49",
        "rate": None,
        "value": None,
        "diagnostic_only": True,
    }
    data["items"][0]["tax_payload"]["ipi"] = {
        "cst": "01",
        "enquiry_code": "999",
        "base": "7144.18",
        "rate": "0",
        "value": "0",
    }
    data["totals"]["icms_value"] = "0"
    data["totals"]["ipi_value"] = "0"

    xml = NfeXmlBuilder().build(
        data,
        access_key="41260700000000000191550010000144221763362375",
    )
    root = ET.fromstring(xml)
    icms51 = root.find(".//nfe:ICMS51", NS)

    assert root.findtext(".//nfe:prod/nfe:cBenef", namespaces=NS) == "PR839999"
    assert icms51.findtext("nfe:pRedBC", namespaces=NS) == "100.0000"
    assert icms51.find("nfe:pICMS", NS) is None
    assert icms51.find("nfe:vICMS", NS) is None
    assert root.findtext(".//nfe:IPI/nfe:IPINT/nfe:CST", namespaces=NS) == "01"
    assert root.find(".//nfe:IPI/nfe:IPITrib", NS) is None
    assert NfeXsdValidator().validate(xml, allow_unsigned=True).is_valid is True


def test_builds_xsd_valid_diagnostic_icms40_without_nominal_values():
    data = payload()
    data["items"][0]["tax_payload"]["icms"] = {
        "origin": "1",
        "cst": "40",
        "base": "0",
        "rate": None,
        "value": "0",
        "tax_treatment_confirmed": False,
        "diagnostic_only": True,
    }
    data["totals"]["icms_base"] = "0"
    data["totals"]["icms_value"] = "0"

    xml = NfeXmlBuilder().build(
        data,
        access_key="41260700000000000191550010000144221763362375",
    )
    root = ET.fromstring(xml)
    icms40 = root.find(".//nfe:ICMS40", NS)

    assert icms40 is not None
    assert icms40.findtext("nfe:orig", namespaces=NS) == "1"
    assert icms40.findtext("nfe:CST", namespaces=NS) == "40"
    assert icms40.find("nfe:vICMSDeson", NS) is None
    assert icms40.find("nfe:motDesICMS", NS) is None
    assert NfeXsdValidator().validate(xml, allow_unsigned=True).is_valid is True

def test_duimp_item_number_is_not_inferred_from_invoice_position():
    data = payload()
    data["items"][0]["import_payload"]["sequence_number"] = "00005"
    data["items"][0]["import_payload"]["addition_number"] = "2"

    xml = NfeXmlBuilder().build(
        data,
        access_key="41260700000000000191550010000144221763362375",
    )
    root = ET.fromstring(xml)
    assert root.findtext(".//nfe:det[@nItem='1']/nfe:prod/nfe:cProd", namespaces=NS) == "PROD-001"
    assert root.findtext(".//nfe:adi/nfe:nSeqAdic", namespaces=NS) == "5"
    assert root.find(".//nfe:adi/nfe:nAdicao", NS) is None
    assert NfeXsdValidator().validate(xml, allow_unsigned=True).is_valid is True


def test_duimp_item_number_missing_does_not_fall_back_to_one():
    data = payload()
    data["items"][0]["import_payload"].pop("sequence_number")
    with pytest.raises(ValueError, match="nSeqAdic"):
        NfeXmlBuilder().build(
            data,
            access_key="41260700000000000191550010000144221763362375",
        )


def test_maritime_afrmm_tag_is_present_even_when_zero_and_excludes_tum():
    data = payload()
    data["items"][0]["import_payload"]["afrmm_value"] = "0.00"
    data["items"][0]["cost_allocation"] = {"afrmm": "0.00", "tum": "20.00"}
    xml = NfeXmlBuilder().build(
        data,
        access_key="41260700000000000191550010000144221763362375",
    )
    root = ET.fromstring(xml)
    assert root.findtext(".//nfe:DI/nfe:vAFRMM", namespaces=NS) == "0.00"
    assert NfeXsdValidator().validate(xml, allow_unsigned=True).is_valid is True


@pytest.mark.parametrize(("extra", "expected"), [
    (None, "Hong Kong"),
    ("Torre B", "Torre B - Hong Kong"),
    ("Torre B, HONG KONG", "Torre B, HONG KONG"),
])
def test_foreign_city_on_legacy_drafts_and_numbered_xml(extra, expected):
    data = payload()
    address = data["recipient"]["address"]
    address.update(city_name="Hong Kong", complement=extra)
    builder = NfeXmlBuilder()
    for xml in (builder.build_unnumbered(data),
                builder.build(data, access_key="41260700000000000191550010000144221763362375")):
        root = ET.fromstring(xml)
        assert root.findtext(".//nfe:enderEmit/nfe:xMun", namespaces=NS) == "Curitiba"
        dest = root.find(".//nfe:enderDest", NS)
        assert [dest.findtext(f"nfe:{tag}", namespaces=NS) for tag in ("xMun", "xCpl", "UF", "cMun")] == [
            "EXTERIOR", expected, "EX", "9999999"]
    assert address["city_name"] == "Hong Kong" and address["complement"] == extra


def test_foreign_address_overflow_requires_review():
    data = payload()
    data["recipient"]["address"].update(city_name="Hong Kong", complement="A" * 49)
    with pytest.raises(NfeXmlBuildError, match="Complemento.*61.*60"):
        NfeXmlBuilder().build_unnumbered(data)


def test_icms51_pr_partial_deferral_and_product_code_validate_against_xsd():
    from app.services.import_tax_calculator import ImportTaxCalculator

    data = payload()
    items, totals = ImportTaxCalculator().calculate(
        data["items"], configuration={
            "icms_pr_art459": True, "icms_benefit_code": "PR830131", "icms_cst": "51",
            "icms_rate": "19.50", "icms_origin": "1", "cfop": "3102",
        },
    )
    data["items"] = items
    data["totals"].update(totals)
    xml = NfeXmlBuilder().build(data, access_key="41260700000000000191550010000144221763362375")
    root = ET.fromstring(xml)
    assert root.findtext(".//nfe:prod/nfe:cBenef", namespaces=NS) == "PR830131"
    group = root.find(".//nfe:ICMS51", NS)
    for tag, field in (("vBC", "base"), ("pICMS", "rate"), ("vICMSOp", "operation_value"),
                       ("pDif", "deferment_rate"), ("vICMSDif", "deferred_value"), ("vICMS", "value")):
        assert group.findtext("nfe:" + tag, namespaces=NS) == items[0]["tax_payload"]["icms"][field]
    assert group.find("nfe:cBenefRBC", NS) is None
    assert NfeXsdValidator().validate(xml, allow_unsigned=True).is_valid


def _pr_resale_draft():
    from copy import deepcopy
    from app.services.import_tax_calculator import ImportTaxCalculator

    data = payload()
    data["document"].pop("number")
    data["issuer"]["address"]["state"] = "PR"
    data["duimp"]["import_modality"] = "direct"
    source = []
    for i in range(15):
        row = deepcopy(data["items"][0])
        row.update(item_number=i + 1, product_value="94.00", other_value="0", import_purpose="resale")
        row["tax_payload"] = {"ibs_cbs": row["tax_payload"]["ibs_cbs"]}
        source.append(row)
    data["items"], data["totals"] = ImportTaxCalculator().calculate(
        source, configuration={
            "icms_cst": "51", "icms_pr_art459": True, "icms_benefit_code": "PR830131",
            "icms_rate": "19.5", "icms_origin": "1", "cfop": "3102",
        },
    )
    data["additional_info"] = {"pr_art459_text": "Art. 459", "complementary": "Teste. Art. 459"}
    return data


def test_pr_preview_is_isolated_reconciles_cents_and_cannot_be_numbered():
    from copy import deepcopy
    from decimal import Decimal
    from app.services.pr_cst90_preview import simulate_pr_cst90

    original = _pr_resale_draft()
    saved = deepcopy(original)
    for target in ("1499.97", "1500.00", "1500.03"):
        diagnostic = simulate_pr_cst90(original, target)
        assert not diagnostic["authorization"]["ready"]
        with pytest.raises(NfeXmlBuildError):
            NfeXmlBuilder().build(diagnostic, access_key="41260700000000000191550010000144221763362375")
        root = ET.fromstring(NfeXmlBuilder().build_unnumbered(diagnostic))
        for tag in ("nNF", "ICMS51", "cBenef", "vICMSDif", "Signature"):
            assert root.find(".//nfe:" + tag, NS) is None
        assert "Art. 459" not in root.findtext(".//nfe:infCpl", namespaces=NS)
        groups = root.findall(".//nfe:ICMS90", NS)
        assert len(groups) == 15
        for group in groups:
            assert group.findtext("nfe:pICMS", namespaces=NS) == "6.0000"
            assert group.findtext("nfe:vICMS", namespaces=NS) == "6.00"
        assert sum(Decimal(g.findtext("nfe:vBC", namespaces=NS)) for g in groups) == Decimal(target)
        assert sum(Decimal(g.text) for g in root.findall(".//nfe:vItem", NS)) == Decimal(target)
        for path in ("ICMSTot/nfe:vBC", "ICMSTot/nfe:vNF", "vNFTot"):
            assert root.findtext(".//nfe:total/nfe:" + path, namespaces=NS) == target
        assert original == saved


def test_pr_preview_rejects_incompatible_reference_and_classification():
    from app.services.pr_cst90_preview import simulate_pr_cst90

    data = _pr_resale_draft()
    for invalid in ("1499.84", "1499.90", "1500.001", "-1", "NaN", None):
        with pytest.raises(ValueError):
            simulate_pr_cst90(data, invalid)
    for field, incorrect in (("clearance_state", "SC"), ("import_modality", "by_order")):
        with pytest.raises(ValueError):
            simulate_pr_cst90({**data, "duimp": {**data["duimp"], field: incorrect}}, "1500")
    data["items"][0]["tax_payload"]["icms"]["st_value"] = "10.00"
    with pytest.raises(ValueError):
        simulate_pr_cst90(data, "1500")


def test_cst90_preview_preserves_an_existing_six_percent_classification():
    from app.services.pr_cst90_preview import simulate_pr_cst90

    data = _pr_resale_draft()
    for item in data["items"]:
        item.pop("benefit_code", None)
        item["tax_payload"]["icms"] = {
            "cst": "90", "origin": "1", "base_method": "3", "base": "100.00",
            "rate": "6.0000", "value": "6.00",
        }
    data["totals"]["icms_base"] = "1500.00"
    result = simulate_pr_cst90(data, "1499.97")
    assert result["totals"]["icms_base"] == "1499.97"
    assert result["totals"]["icms_value"] == "90.00"
    assert all(item["tax_payload"]["icms"]["cst"] == "90" for item in result["items"])
    data["items"][0]["tax_payload"]["icms"]["gross_up_rate"] = "19.5"
    with pytest.raises(ValueError):
        simulate_pr_cst90(data, "1499.97")
