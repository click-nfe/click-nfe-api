from app.services.duimp_normalizer import DuimpNormalizer
from app.services.nfe_xml_text import product_text


def test_builds_nfe_product_description_at_word_boundary():
    result = DuimpNormalizer._nfe_product_description(
        "PRODUTO SINTETICO COM DENOMINACAO COMPLETA",
        (
            "DETALHAMENTO SINTETICO COM CARACTERISTICAS ADICIONAIS PARA "
            "VALIDAR O LIMITE DO CAMPO SEM DADOS OPERACIONAIS"
        ),
    )

    assert len(result) <= 120
    assert result == (
        "PRODUTO SINTETICO COM DENOMINACAO COMPLETA DETALHAMENTO SINTETICO "
        "COM CARACTERISTICAS ADICIONAIS PARA VALIDAR O LIMITE"
    )


def test_catalogue_continues_in_the_item_complement_without_repeating_the_name():
    text = "Medidor de impedância " + "modelo de precisão " * 6 + "180 μA e 950 Ω."
    name, extra = DuimpNormalizer._nfe_product_text(text)
    assert len(name) <= 120
    assert f"{name} {extra}" == text.replace("μA", "µA").replace("Ω", "OHMS")
    assert not extra.startswith(name)
    _, long_extra = DuimpNormalizer._nfe_product_text("Nome " * 160)
    assert len(long_extra) <= 500 and long_extra.endswith("Nome")


def test_manual_text_and_similar_but_distinct_prefixes_are_not_removed():
    name = "X" * 115
    extra = name + " Série adicional"
    assert product_text(name, extra, legacy=False) == (name, extra)
    assert product_text("X" * 90, extra, legacy=True)[1] == extra
