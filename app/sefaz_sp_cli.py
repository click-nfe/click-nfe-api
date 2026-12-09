"""Ensaio técnico isolado da etapa 9: não grava emissões nem reserva numeração."""
from datetime import datetime
from pathlib import Path
import os
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import click
from flask import current_app
from flask.cli import AppGroup
from lxml import etree

from app.services.fiscal_certificate import certificate_vault_from_config
from app.services.fiscal_certificate_registry import FiscalCertificateRegistry
from app.services.nfe_access_key_service import NfeAccessKeyService
from app.services.nfe_sefaz import NS, SpHomologationClient, SefazTransportError, signed_identity
from app.services.nfe_xml_signer import NfeXmlSigner
from app.services.nfe_xsd_validator import NfeXsdValidator

cli = AppGroup("sefaz-sp-teste", help="Homologação técnica paulista; não emite em produção.")
HOM_NAME = "NF-E EMITIDA EM AMBIENTE DE HOMOLOGACAO - SEM VALOR FISCAL"
N = "{%s}" % NS


def _root(xml):
    return etree.fromstring(xml.encode(), etree.XMLParser(resolve_entities=False, load_dtd=False, no_network=True))


def test_copy(source, series, number):
    root = _root(source)
    if root.tag != N + "NFe" or root.find("{http://www.w3.org/2000/09/xmldsig#}Signature") is not None:
        raise ValueError("Use o XML individual não assinado da etapa 7.")
    _, uf, _ = signed_identity(source)
    inf = root.find(N + "infNFe")
    ide = inf.find(N + "ide")
    emit = inf.find(N + "emit")
    if (uf != "35" or ide.findtext(N + "mod") != "55" or ide.findtext(N + "tpEmis") != "1"
            or emit.findtext(f"{N}enderEmit/{N}UF") != "SP"):
        raise ValueError("O ensaio exige emitente paulista, modelo 55 e emissão normal.")
    if (int(ide.findtext(N + "serie")), int(ide.findtext(N + "nNF"))) == (series, number):
        raise ValueError("Use série ou número de teste distinto do XML de origem.")
    now = datetime.now(ZoneInfo("America/Sao_Paulo")).replace(microsecond=0)
    cnpj = emit.findtext(N + "CNPJ")
    service = NfeAccessKeyService()
    cnf = service.generate_cnf()
    base = f"35{now:%y%m}{cnpj}55{series:03d}{number:09d}1{cnf}"
    dv = service.calculate_check_digit(base)
    for tag, value in {"tpAmb": "2", "serie": str(series), "nNF": str(number), "cNF": cnf,
                       "cDV": dv, "dhEmi": now.isoformat()}.items():
        ide.find(N + tag).text = value
    if ide.find(N + "dhSaiEnt") is not None:
        ide.find(N + "dhSaiEnt").text = now.isoformat()
    inf.set("Id", "NFe" + base + dv)
    inf.find(f"{N}dest/{N}xNome").text = HOM_NAME
    return etree.tostring(root, encoding="unicode")


def _credential(org, client):
    vault = certificate_vault_from_config(current_app.config)
    cert = FiscalCertificateRegistry(current_user=SimpleNamespace(organization_id=org), vault=vault).active_for(
        client_id=client, environment="production")
    return cert.issuer_cnpj, vault.resolve(provider=getattr(cert.provider, "value", cert.provider),
                                          certificate_ref=cert.certificate_ref, password_ref=cert.password_ref)


def _validate(xml, unsigned=False):
    result = NfeXsdValidator(schema_path=current_app.config.get("NFE_XSD_PATH")).validate(xml, allow_unsigned=unsigned)
    if not result.is_valid:
        raise click.ClickException(f"XML inválido no XSD: {result.errors[:2]}")


def _exclusive(path, content):
    try:
        with os.fdopen(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "w", encoding="utf-8") as out:
            out.write(content)
    except FileExistsError:
        raise click.ClickException(f"{path.name} já existe. Não foi sobrescrito ou reenviado.")


def scoped(fn):
    return click.option("--cliente", required=True, type=click.UUID)(
        click.option("--org", required=True, type=click.UUID)(fn))


@cli.command("preparar")
@scoped
@click.argument("origem", type=click.Path(exists=True, dir_okay=False, path_type=Path))
@click.argument("saida", type=click.Path(dir_okay=False, path_type=Path))
@click.option("--serie", required=True, type=click.IntRange(0, 999))
@click.option("--numero", required=True, type=click.IntRange(1, 999999999))
def preparar(org, cliente, origem, saida, serie, numero):
    """Cria uma cópia assinada de homologação; não envia nada."""
    source = origem.read_text(encoding="utf-8")
    _validate(source, unsigned=True)
    try:
        xml = test_copy(source, serie, numero)
        owner, material = _credential(org, cliente)
        signed = NfeXmlSigner().sign(xml, material=material, expected_cnpj=owner).signed_xml
    except ValueError as exc:
        raise click.ClickException(str(exc)) from exc
    _validate(signed)
    _exclusive(saida, signed)
    click.echo("Cópia de homologação assinada e validada; nenhum envio realizado.")


def _call(org, client, path, *, send):
    if not current_app.config.get("NFE_SEFAZ_SP_HOMOLOGATION_ENABLED"):
        raise click.ClickException("Habilite NFE_SEFAZ_SP_HOMOLOGATION_ENABLED somente no ambiente de ensaio.")
    signed = path.read_text(encoding="utf-8")
    try:
        key, uf, _ = signed_identity(signed, expected_environment="2")
        if uf != "35":
            raise ValueError("O ensaio aceita somente a UF 35.")
        owner, material = _credential(org, client)
        NfeXmlSigner().verify(signed, expected_cnpj=owner)
        _validate(signed)
        service = SpHomologationClient(timeout=float(current_app.config["NFE_SEFAZ_TIMEOUT_SECONDS"]))
        if send:
            _exclusive(path.with_name(f"{key}.envio"), "Homologação SP: envio iniciado; consulte pela chave.\n")
            result = service.authorize(signed, material)
        else:
            result = service.query_protocol(key, uf, material)
    except (ValueError, SefazTransportError) as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo(f"HOMOLOGAÇÃO SP · chave {key} · cStat {result.code} · {result.message} · protocolo {result.protocol or 'ausente'}")
    if result.code not in {"100", "150"}:
        raise click.ClickException("Autorização de teste não confirmada.")


@cli.command("enviar")
@scoped
@click.argument("xml", type=click.Path(exists=True, dir_okay=False, path_type=Path))
def enviar(org, cliente, xml):
    """Envia a cópia somente à SEFAZ-SP de homologação."""
    _call(org, cliente, xml, send=True)


@cli.command("consultar")
@scoped
@click.argument("xml", type=click.Path(exists=True, dir_okay=False, path_type=Path))
def consultar(org, cliente, xml):
    """Consulta a chave de teste, sem reenviar o XML."""
    _call(org, cliente, xml, send=False)
