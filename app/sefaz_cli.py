"""Homologação e manutenção explícita da assinatura, sem transmissão real."""
from datetime import datetime
import json
from pathlib import Path
import os
from types import SimpleNamespace

import click
from flask import current_app
from flask.cli import AppGroup
from lxml import etree

from app.services.fiscal_certificate import certificate_vault_from_config
from app.services.fiscal_certificate_registry import FiscalCertificateRegistry
from app.services.nfe_access_key_service import NfeAccessKeyService
from app.services.nfe_technical_contact import fields as technical_fields, TechnicalContactError
from app.models.sefaz_endpoint import SefazEndpoint
from app.services.nfe_sefaz import (NS, HomologationClient, SefazClient, SefazTransportError,
                                    require_supported_state, signed_identity, allowed_production_states,
                                    status_client, check_signed_payments, check_technical_contact)
from app.services.nfe_xml_signer import NfeXmlSigner
from app.services.nfe_xsd_validator import NfeXsdValidator

cli = AppGroup("sefaz", help="Consulta o catálogo e testa a NF-e modelo 55 em homologação.")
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
    require_supported_state(uf)
    if ide.findtext(N + "mod") != "55" or ide.findtext(N + "tpEmis") != "1":
        raise ValueError("O ensaio exige NF-e modelo 55 e emissão normal.")
    if (int(ide.findtext(N + "serie")), int(ide.findtext(N + "nNF"))) == (series, number):
        raise ValueError("Use série ou número de teste distinto do XML de origem.")
    zone = datetime.fromisoformat(ide.findtext(N + "dhEmi")).tzinfo
    if zone is None:
        raise ValueError("dhEmi sem fuso horário.")
    now = datetime.now(zone).replace(microsecond=0)
    cnpj = emit.findtext(N + "CNPJ")
    service = NfeAccessKeyService()
    cnf = service.generate_cnf()
    base = f"{uf}{now:%y%m}{cnpj}55{series:03d}{number:09d}1{cnf}"
    dv = service.calculate_check_digit(base)
    for tag, value in {"tpAmb": "2", "serie": str(series), "nNF": str(number), "cNF": cnf,
                       "cDV": dv, "dhEmi": now.isoformat()}.items():
        ide.find(N + tag).text = value
    if ide.find(N + "dhSaiEnt") is not None:
        ide.find(N + "dhSaiEnt").text = now.isoformat()
    inf.set("Id", "NFe" + base + dv)
    inf.find(f"{N}dest/{N}xNome").text = HOM_NAME
    # A cópia tem chave própria: o hash da origem não é reutilizável.
    contact = technical_fields(uf, base + dv)
    if contact:
        group = inf.find(N + "infRespTec")
        if group is None:
            group = etree.SubElement(inf, N + "infRespTec")
        else:
            group.clear()
        for name, value in contact.items():
            etree.SubElement(group, N + name).text = value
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


@cli.command("reparar-assinatura")
@scoped
@click.option("--rascunho", required=True, type=click.UUID)
@click.option("--chave", required=True)
@click.option("--versao", required=True, type=click.IntRange(1))
@click.option("--sha256-origem", required=True)
@click.option("--aplicar", is_flag=True, help="Grava uma nova versão assinada; não transmite.")
def reparar_assinatura(org, cliente, rascunho, chave, versao, sha256_origem, aplicar):
    """Confere assinatura de produção. Por padrão não grava alterações."""
    from app.extensions import db
    from app.services.import_process import ImportNfeService
    from app.services.nfe_signature_repair import repair_signature

    config = current_app.config
    if config.get("NFE_SEFAZ_TRANSMISSION_ENABLED"):
        raise click.ClickException("Execute a manutenção com transmissão desabilitada.")
    service = ImportNfeService(
        current_user=SimpleNamespace(organization_id=org),
        certificate_vault=certificate_vault_from_config(config),
        xsd_validator=NfeXsdValidator(schema_path=config.get("NFE_XSD_PATH")),
    )
    try:
        report = repair_signature(
            service, client_id=cliente, draft_id=rascunho, key=chave, version=versao,
            source_sha256=sha256_origem, apply=aplicar, execution=os.getenv("CLOUD_RUN_EXECUTION", "cli"),
        )
        if aplicar:
            db.session.commit()
        else:
            db.session.rollback()
    except Exception as exc:
        db.session.rollback()
        if isinstance(exc, ValueError):
            raise click.ClickException(str(exc)) from None
        raise
    click.echo(json.dumps(report))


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


def _call(org, client, path, *, send, use_sender=False):
    if send and not current_app.config.get("NFE_SEFAZ_HOMOLOGATION_ENABLED"):
        raise click.ClickException("Habilite NFE_SEFAZ_HOMOLOGATION_ENABLED somente no ambiente de ensaio.")
    signed = path.read_text(encoding="utf-8")
    try:
        key, uf, _ = signed_identity(signed, expected_environment="2")
        require_supported_state(uf)
        owner, material = _credential(org, client)
        NfeXmlSigner().verify(signed, expected_cnpj=owner)
        _validate(signed)
        if use_sender:
            from app.services.nfe_link_certificates import sender_material
            material = sender_material()
        service = HomologationClient.from_config(current_app.config)
        service.endpoint(uf, "authorization" if send else "protocol")
        if send:
            check_signed_payments(signed)
            check_technical_contact(signed, uf, key)
            _exclusive(path.with_name(f"{key}.envio"), "Homologação: envio iniciado; consulte pela chave.\n")
            result = service.authorize(signed, material)
        else:
            result = service.query_protocol(key, uf, material)
    except (ValueError, SefazTransportError) as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo(f"HOMOLOGAÇÃO cUF {uf} · chave {key} · cStat {result.code} · {result.message} · protocolo {result.protocol or 'ausente'}")
    if result.code not in {"100", "150"}:
        raise click.ClickException("Autorização de teste não confirmada.")


@cli.command("enviar")
@scoped
@click.argument("xml", type=click.Path(exists=True, dir_okay=False, path_type=Path))
@click.option("--transmissor-click", is_flag=True, help="Testar o e-CNPJ do transmissor em homologação.")
def enviar(org, cliente, xml, transmissor_click=False):
    """Envia a cópia somente ao autorizador de homologação da UF."""
    _call(org, cliente, xml, send=True, use_sender=transmissor_click)


@cli.command("consultar")
@scoped
@click.argument("xml", type=click.Path(exists=True, dir_okay=False, path_type=Path))
@click.option("--transmissor-click", is_flag=True, help="Consultar com o e-CNPJ do transmissor.")
def consultar(org, cliente, xml, transmissor_click=False):
    """Consulta a chave de teste, sem reenviar o XML."""
    _call(org, cliente, xml, send=False, use_sender=transmissor_click)


@cli.command("catalogo")
@click.option("--uf", type=click.Choice(sorted(NfeAccessKeyService.UF_CODE_MAP), case_sensitive=False))
def catalogo(uf):
    """Mostra as rotas configuradas e os bloqueios de novos envios, sem acessar a SEFAZ."""
    config = current_app.config
    production = SefazClient.from_config(config)
    hom = HomologationClient.from_config(config)
    allowed = allowed_production_states(config.get("NFE_SEFAZ_PRODUCTION_UFS", ""))
    query = SefazEndpoint.query
    if uf:
        query = query.filter_by(uf=uf.upper())
    rows = query.order_by(SefazEndpoint.uf).all()
    expected = {uf.upper()} if uf else set(NfeAccessKeyService.UF_CODE_MAP)
    issues = [f"{state}: cadastro ausente." for state in sorted(expected - {row.uf for row in rows})]
    for row in rows:
        state = row.cuf
        released = config.get("NFE_SEFAZ_TRANSMISSION_ENABLED") and state in allowed
        try:
            technical_fields(state, None)
        except TechnicalContactError as exc:
            click.echo(f"{row.uf}: {exc}")
            released = False
        click.echo(f"{row.uf} ({state}) · {row.authorizer} · produção: "
                   f"{'habilitada por UF' if released and row.active else 'bloqueada'}")
        if not row.active:
            click.echo("  rota inativa")
            continue
        for label, client in (("homologação", hom), ("produção", production)):
            try:
                urls = [client.endpoint(state, op) for op in ("authorization", "receipt", "protocol")]
                click.echo(f"  {label}: " + " | ".join(urls))
            except ValueError as exc:
                issues.append(f"{row.uf} ({label}): {exc}")
    if issues:
        raise click.ClickException("Confira o catálogo: " + "; ".join(issues))


@cli.command("status-transmissor")
@click.option("--uf", required=True, type=click.Choice(sorted(NfeAccessKeyService.UF_CODE_MAP), case_sensitive=False))
def status_transmissor(uf):
    """Testa exclusivamente o status de homologação, sem precisar do A1 do emitente."""
    from app.services.nfe_link_certificates import sender_material
    state = NfeAccessKeyService.UF_CODE_MAP[uf.upper()]
    try:
        client = status_client(current_app.config, state, "homologacao")
        reply = client.service_status(state, sender_material())
    except SefazTransportError as exc:
        raise click.ClickException(exc.status_message()) from exc
    except ValueError as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo(f"{uf.upper()} · homologação · cStat {reply.code} · {reply.message}")
    if reply.code != "107":
        raise click.ClickException("Serviço não confirmado em homologação.")


@cli.command("status")
@scoped
@click.option("--uf", required=True, type=click.Choice(sorted(NfeAccessKeyService.UF_CODE_MAP), case_sensitive=False))
@click.option("--ambiente", type=click.Choice(["homologacao", "producao"]), default="homologacao", show_default=True)
def status(org, cliente, uf, ambiente):
    """Consulta NFeStatusServico4 usando A1. Não cria nem envia notas."""
    state = NfeAccessKeyService.UF_CODE_MAP[uf.upper()]
    try:
        client = status_client(current_app.config, state, ambiente)
        _, material = _credential(org, cliente)
        result = client.service_status(state, material)
    except SefazTransportError as exc:
        raise click.ClickException(exc.status_message()) from exc
    except ValueError as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo(f"{uf.upper()} · {ambiente} · cStat {result.code} · {result.message}")
    if result.code != "107":
        raise click.ClickException("Autorizador não confirmou serviço em operação.")
