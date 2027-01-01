"""Standalone Cloud Run job. Does not initialize Flask, the database, A1 or SEFAZ."""
import argparse
import json
import os
import sys
from datetime import timedelta
from time import monotonic

from cryptography import x509
import requests

from app.services.icp_storage import bucket_for, publish, read_current
from app.services.icp_trust import Bundle, InvalidTrust, MAX_CA, MAX_CRL, PROFILE, now


def download(url, limit):
    if not url.startswith("https://"):
        raise InvalidTrust("A fonte deve usar HTTPS")
    deadline = monotonic() + 60
    with requests.get(url, allow_redirects=False, stream=True, timeout=(6, 15),
                      headers={"Accept-Encoding": "identity"}) as response:
        if response.status_code != 200 or response.headers.get("Content-Encoding", "identity") != "identity":
            raise InvalidTrust("Resposta da AC não permitida")
        if int(response.headers.get("Content-Length", 0)) > limit:
            raise InvalidTrust("Resposta acima do limite")
        content = bytearray()
        for part in response.iter_content(65536):
            if monotonic() > deadline or len(content) + len(part) > limit:
                raise InvalidTrust("Limite de tempo ou tamanho excedido")
            content.extend(part)
        return bytes(content)


def collect():
    certs, crls = [], []
    for source in PROFILE:
        try:
            data = download(source.certificate_url, MAX_CA)
            certs.append((x509.load_pem_x509_certificate if data.startswith(b"-")
                          else x509.load_der_x509_certificate)(data))
            data = download(source.crl_url, MAX_CRL)
            crls.append((x509.load_pem_x509_crl if data.startswith(b"-")
                         else x509.load_der_x509_crl)(data))
        except Exception as exc:
            raise InvalidTrust(f"Falha em {source.name}: {type(exc).__name__}") from exc
    return Bundle(tuple(certs), tuple(crls)).check()


def run(action):
    if action == "check":
        bundle = collect()
        generation, changed = None, False
    else:
        bucket = bucket_for(os.environ)
        if action == "refresh":
            bundle = collect()
            generation, changed = publish(bucket, bundle)
        else:
            generation, bundle = read_current(bucket)
            if not bundle:
                raise InvalidTrust("Conjunto ICP ausente")
            changed = False
    bundle.verifier()
    near = bundle.expires - now() < timedelta(minutes=90)
    return {"severity": "WARNING" if near else "INFO", "acao": action,
            "resultado": "ICP_VENCIMENTO_PROXIMO" if near else "ICP_VALIDADA",
            "geracao": generation, "alterado": changed, "validade_utc": bundle.expires.isoformat(),
            "listas": [{"ac": source.name, "emitida_utc": crl.last_update_utc.isoformat(),
                        "proxima_utc": crl.next_update_utc.isoformat(), "registros": len(crl)}
                       for source, crl in zip(PROFILE, bundle.crls)]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("check", "status", "refresh"))
    action = parser.parse_args().action
    try:
        print(json.dumps(run(action)))
        return 0
    except Exception as exc:
        print(json.dumps({"severity": "ERROR", "resultado": "ICP_INDISPONIVEL", "acao": action,
                          "erro": str(exc) if isinstance(exc, InvalidTrust) else type(exc).__name__}))
        return 1


if __name__ == "__main__":
    sys.exit(main())
