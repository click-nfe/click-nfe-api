"""Cloud Shell • provisiona apenas a atualização de LCR. Não altera o serviço HTTP."""
import argparse
from datetime import datetime, timedelta, timezone
import json
import re
import secrets
import subprocess
import tempfile

PROJECT = "click-nfe-project"
NUMBER = "881716800915"
REGION = "southamerica-east1"
SERVICE = "click-nfe-api"
BUCKET = f"gs://click-nfe-icp-{NUMBER}"
JOB = "click-icp-lcr"
SCHEDULE = "click-icp-30min"
CRON = "*/30 * * * *"
TAG = "click-icp-v1"
REG = "--region=" + REGION
LOC = "--location=" + REGION
URI = f"https://run.googleapis.com/v2/projects/{PROJECT}/locations/{REGION}/jobs/{JOB}:run"
IAM = "@"+PROJECT+".iam.gserviceaccount.com"
WRITER = "click-icp-writer" + IAM
INVOKER = "click-icp-scheduler" + IAM
READER = "click-nfe-runtime" + IAM
OBJECT = BUCKET + "/icp/serpro-rfb-v5/v1.json"


def permission_error(detail):
    return "permission" in detail or "forbidden" in detail or bool(re.search(r"\b403\b", detail))


def missing_resource(args, detail):
    # gcloud run does not always expose NOT_FOUND. Only accept its special
    # message for the exact job being described, never for a failed deploy.
    if permission_error(detail):
        return False
    if "cannot find job" in detail:
        return (args[:4] == ("run", "jobs", "describe", JOB)
                and f"cannot find job [{JOB}]" in detail)
    return bool(re.search(r"\b(?:not_found|not found|does not exist|404)\b", detail))


def gc(*args, optional=False):
    proc = subprocess.run(["gcloud", *args, "--project="+PROJECT, "--format=json", "--quiet"],
                          text=True, capture_output=True, timeout=650)
    if proc.returncode:
        detail = proc.stderr.lower()
        if optional and missing_resource(args, detail):
            return None
        # No dump of service definitions, variables or credentials.
        kind = next((v for v in ("PERMISSION_DENIED", "NOT_FOUND", "ALREADY_EXISTS", "INVALID_ARGUMENT",
                                 "SERVICE_DISABLED", "FAILED_PRECONDITION") if v.lower() in detail), "FALHA")
        if permission_error(detail):
            kind = "PERMISSION_DENIED"
        command = ' '.join(args[:3])
        if args[:3] == ("run", "jobs", "execute"):
            raise SystemExit(f"{kind}: {command} {args[3]}. Confira os logs desse job no Cloud Run.")
        raise SystemExit(f"{kind}: gcloud {command}. Confira o recurso no Console.")
    return json.loads(proc.stdout) if proc.stdout.strip() else {}


def require(ok, message):
    if not ok:
        raise SystemExit(message)


def release(*, check_links=False):
    service = gc("run", "services", "describe", SERVICE, REG)
    status = service["status"]
    ready = status["latestReadyRevisionName"]
    traffic = [row for row in status["traffic"] if row.get("percent")]
    require(ready == status["latestCreatedRevisionName"] and len(traffic) == 1
            and traffic[0].get("revisionName") == ready and int(traffic[0]["percent"]) == 100,
            "Espere a conclusão do deploy da API com 100% do tráfego.")
    revision = gc("run", "revisions", "describe", ready, REG)
    require(revision["spec"].get("serviceAccountName") == READER, "Conta de execução inesperada.")
    container = revision["spec"]["containers"][0]
    if check_links:
        for env in container.get("env", []):
            if env["name"] in ("NFE_SIGN_LINK_ENABLED", "NFE_SIGN_LINK_TRANSMIT"):
                require(env.get("value", "").lower() == "false",
                        "Confira " + env["name"] + " na revisão ativa antes do ensaio.")
    image = container["image"]
    repo = f"{REGION}-docker.pkg.dev/{PROJECT}/click-nfe/{SERVICE}"
    digest = revision["status"]["imageDigest"].split("@")[-1]
    require(image.split("@")[0].split(":")[0] == repo and re.fullmatch("sha256:[a-f0-9]{64}", digest),
            "Imagem da API não reconhecida.")
    require(ready != "click-nfe-api-00058-jdk", "Esta revisão é anterior ao módulo ICP. Publique o PR primeiro.")
    print("Origem da imagem:", ready, digest[:19])
    return repo + "@" + digest


def account(email):
    existing = gc("iam", "service-accounts", "describe", email, optional=True)
    if existing is None:
        gc("iam", "service-accounts", "create", email.split("@")[0], "--display-name="+TAG)
    else:
        require(existing.get("displayName") == TAG and not existing.get("disabled"),
                "Conta já existente fora desta implantação: " + email)


def configure_bucket():
    bucket = gc("storage", "buckets", "describe", BUCKET, "--raw", optional=True)
    if bucket is None:
        gc("storage", "buckets", "create", BUCKET, LOC, "--uniform-bucket-level-access",
           "--public-access-prevention", "--labels=managed-by="+TAG)
        bucket = gc("storage", "buckets", "describe", BUCKET, "--raw")
    require(str(bucket.get("projectNumber")) == NUMBER and bucket.get("labels", {}).get("managed-by") == TAG
            and bucket["location"].lower() == REGION, "Bucket fora da implantação ICP. Interrompido.")
    with tempfile.NamedTemporaryFile("w") as policy:
        json.dump({"rule": [{"action": {"type": "Delete"},
                            "condition": {"isLive": False, "daysSinceNoncurrentTime": 7}}]}, policy)
        policy.flush()
        gc("storage", "buckets", "update", BUCKET, "--versioning", "--public-access-prevention",
           "--uniform-bucket-level-access", "--lifecycle-file="+policy.name)
    for email, role in [(WRITER, "objectUser"), (READER, "objectViewer")]:
        gc("storage", "buckets", "add-iam-policy-binding", BUCKET, "--member=serviceAccount:"+email,
           "--role=roles/storage."+role)


def scheduler():
    job = gc("scheduler", "jobs", "describe", SCHEDULE, LOC, optional=True)
    if job is not None:
        require(job.get("description") == TAG and job.get("httpTarget", {}).get("uri") == URI,
                "Existe outro agendamento com esse nome.")
    return job


def install():
    image = release()
    print("Ativando Cloud Scheduler e preparando as identidades dedicadas.")
    gc("services", "enable", "cloudscheduler.googleapis.com")
    schedule = scheduler()
    existing = gc("run", "jobs", "describe", JOB, REG, optional=True)
    if existing is not None:
        require(existing["metadata"].get("labels", {}).get("managed-by") == TAG,
                "O job existente não pertence à implantação ICP.")
    else:
        print("Primeira instalação: o job click-icp-lcr será criado.")
    account(WRITER)
    account(INVOKER)
    configure_bucket()
    print("Preparando a execução sem segredos da API, banco ou A1.")
    gc("run", "jobs", "deploy", JOB, REG, "--image="+image, "--command=python",
       "--args=-m,app.icp_lcr,refresh", "--service-account="+WRITER, "--labels=managed-by="+TAG,
       "--set-env-vars=GCP_PROJECT_ID="+PROJECT+",NFE_SIGN_LINK_TRUST_BUCKET="+BUCKET[5:],
       "--clear-secrets", "--tasks=1", "--parallelism=1", "--max-retries=1",
       "--task-timeout=300s", "--memory=1Gi", "--cpu=1")
    gc("run", "jobs", "add-iam-policy-binding", JOB, REG, "--member=serviceAccount:"+INVOKER,
       "--role=roles/run.invoker")
    print("Baixando e verificando as LCRs no Cloud Run. Aguarde a primeira execução.")
    gc("run", "jobs", "execute", JOB, REG, "--wait")
    obj = gc("storage", "objects", "describe", OBJECT, "--raw")
    require(obj.get("generation") and int(obj.get("size", 0)) > 0, "Conjunto ausente após execução.")
    print("Geração ICP:", obj["generation"])
    verb = "create" if schedule is None else "update"
    gc("scheduler", "jobs", verb, "http", SCHEDULE, LOC, "--description="+TAG, "--schedule="+CRON,
       "--time-zone=Etc/UTC", "--uri="+URI, "--http-method=POST", "--message-body={}",
       "--oauth-service-account-email="+INVOKER, "--max-retry-attempts=1")
    print("Agendamento:", scheduler()["state"], "• API e SEFAZ sem alterações.")


def status():
    job = scheduler()
    require(job is not None, "Agendamento ainda não criado.")
    obj = gc("storage", "objects", "describe", OBJECT, "--raw")
    entries = gc("logging", "read",
                 'resource.type="cloud_run_job" AND resource.labels.job_name="'+JOB+
                 '" AND resource.labels.location="'+REGION+'" AND jsonPayload.acao="refresh"',
                 "--limit=1", "--order=desc", "--freshness=24h")
    event = entries[0]["jsonPayload"] if entries else {}
    print(json.dumps({"agenda": job.get("state"), "frequencia": job.get("schedule"),
                      "ultima_execucao_utc": entries[0]["timestamp"] if entries else None,
                      "geracao": obj["generation"], "resultado": event.get("resultado"),
                      "validade_utc": event.get("validade_utc"), "listas": event.get("listas"),
                      "erro": event.get("erro")}, indent=2))
    require(job.get("state") == "ENABLED" and job.get("schedule") == CRON
            and job.get("httpTarget", {}).get("oauthToken", {}).get("serviceAccountEmail") == INVOKER
            and event.get("resultado") in {"ICP_VALIDADA", "ICP_VENCIMENTO_PROXIMO"}
            and event.get("geracao") in (int(obj["generation"]), str(obj["generation"])),
            "Confira o job, agendamento e logs. Após instalar, aguarde a chegada dos primeiros logs.")
    now = datetime.now(timezone.utc)
    require(datetime.fromisoformat(entries[0]["timestamp"].replace("Z", "+00:00")) > now-timedelta(minutes=75)
            and datetime.fromisoformat(event["validade_utc"]) > now, "Execução atrasada ou conjunto vencido.")


def check_reader():
    """Exercise the deployed image and API identity against real LCRs, without changing the API."""
    image = release(check_links=True)
    status()
    name = "click-icp-leitura-" + secrets.token_hex(8)
    print("Teste do leitor:", name, "• Job temporário, sem banco, A1 ou SEFAZ. Pode gerar custo.")
    # Create, not deploy: a name collision must never change or delete another job.
    gc("run", "jobs", "create", name, REG, "--image="+image, "--command=python",
       "--args=-m,app.icp_lcr,status", "--service-account="+READER, "--labels=managed-by="+TAG,
       "--set-env-vars=GCP_PROJECT_ID="+PROJECT+",NFE_SIGN_LINK_TRUST_BUCKET="+BUCKET[5:],
       "--tasks=1", "--parallelism=1", "--max-retries=0",
       "--task-timeout=120s", "--memory=1Gi", "--cpu=1")
    try:
        gc("run", "jobs", "execute", name, REG, "--wait")
    finally:
        print("Removendo job temporário:", name)
        gc("run", "jobs", "delete", name, REG)
    print("LEITURA_ICP_OK • A identidade da API leu e validou o conjunto. Sem assinatura ou transmissão.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("acao", choices=["plano", "instalar", "status", "testar", "pausar", "retomar"])
    action = parser.parse_args().acao
    require(str(gc("projects", "describe", PROJECT)["projectNumber"]) == NUMBER, "Projeto incorreto.")
    print(PROJECT, REGION, BUCKET, JOB, "a cada 30 minutos")
    if action == "plano":
        release()
        print("Somente leitura. A instalação cria duas contas, IAM do bucket/job e agenda. Pode gerar custos.")
    elif action == "instalar":
        install()
    elif action == "status":
        status()
    elif action == "testar":
        check_reader()
    else:
        require(scheduler(), "Agendamento ausente.")
        gc("scheduler", "jobs", "pause" if action == "pausar" else "resume", SCHEDULE, LOC)
        print(scheduler()["state"])
