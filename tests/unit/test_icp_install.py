"""Exercise Cloud Shell sequencing without credentials or subprocesses."""
import pytest
from subprocess import CompletedProcess
from ops import click_icp as ops


@pytest.mark.parametrize("error,absent", [
    ("ERROR: (gcloud.run.jobs.describe) Cannot find job [click-icp-lcr].", True),
    ("ERROR: (gcloud.run.jobs.describe) Cannot find job [outro-job].", False),
    ("NOT_FOUND: Job not found", True),
    ("PERMISSION_DENIED: run.jobs.get denied (or it may not exist)", False),
    ("403: Permission denied or resource not found", False),
    ("Connection timed out", False),
])
def test_optional_first_install_probe(monkeypatch, error, absent):
    def run(argv, **kwargs):
        return CompletedProcess(argv, 1, stdout="", stderr=error)

    monkeypatch.setattr(ops.subprocess, "run", run)
    args = ("run", "jobs", "describe", ops.JOB, ops.REG)
    if absent:
        assert ops.gc(*args, optional=True) is None
    else:
        with pytest.raises(SystemExit):
            ops.gc(*args, optional=True)
    with pytest.raises(SystemExit):
        ops.gc(*args)


def fake_cloud(monkeypatch, *, fail=False, existing=False):
    calls = []
    schedule = {"description": ops.TAG, "state": "ENABLED", "httpTarget": {"uri": ops.URI}}
    ready = "click-nfe-api-00059-test"
    digest = "sha256:" + "a" * 64
    repo = f"{ops.REGION}-docker.pkg.dev/{ops.PROJECT}/click-nfe/{ops.SERVICE}"
    labels = {"managed-by": ops.TAG}

    def gc(*args, optional=False):
        calls.append(args)
        if args[:3] == ("run", "services", "describe"):
            return {"status": {"latestReadyRevisionName": ready, "latestCreatedRevisionName": ready,
                               "traffic": [{"revisionName": ready, "percent": 100}]}}
        if args[:3] == ("run", "revisions", "describe"):
            return {"spec": {"serviceAccountName": ops.READER, "containers": [{"image": repo+":tag"}]},
                    "status": {"imageDigest": repo+"@"+digest}}
        if args[:3] == ("scheduler", "jobs", "describe"):
            return schedule if existing or any(a[:3] == ("scheduler", "jobs", "create") for a in calls) else None
        if args[:3] == ("storage", "buckets", "describe"):
            if optional and not existing:
                return None
            return {"labels": labels, "projectNumber": ops.NUMBER, "location": ops.REGION}
        if args[:3] == ("storage", "objects", "describe"):
            return {"generation": "123", "size": "3210"}
        if args[:3] == ("run", "jobs", "execute") and fail:
            raise SystemExit("Falha simulada")
        if optional:
            return {"metadata": {"labels": labels}, "displayName": ops.TAG} if existing else None
        return {}

    monkeypatch.setattr(ops, "gc", gc)
    return calls


@pytest.mark.parametrize("existing", [False, True])
def test_isolated_job_before_schedule(monkeypatch, existing):
    calls = fake_cloud(monkeypatch, existing=existing)
    ops.install()
    assert all(c[2] == "describe" for c in calls if c[:2] == ("run", "services"))
    deploy = next(c for c in calls if c[:3] == ("run", "jobs", "deploy"))
    assert "--service-account="+ops.WRITER in deploy
    assert "--clear-secrets" in deploy and "--args=-m,app.icp_lcr,refresh" in deploy
    assert not any("DATABASE_URL" in arg or "A1_PASSWORD" in arg or "TRANSMIT" in arg for arg in deploy)
    assert any("@sha256:" in s for s in deploy)
    execute = next(c for c in calls if c[:3] == ("run", "jobs", "execute"))
    assert "--wait" in execute
    verb = "update" if existing else "create"
    schedule = next(c for c in calls if c[:3] == ("scheduler", "jobs", verb))
    assert calls.index(schedule) > calls.index(execute)
    assert "--oauth-service-account-email="+ops.INVOKER in schedule


def test_failed_first_run_cannot_start_schedule(monkeypatch):
    calls = fake_cloud(monkeypatch, fail=True)
    with pytest.raises(SystemExit, match="simulada"):
        ops.install()
    assert not any(c[:2] == ("scheduler", "jobs") and c[2] != "describe" for c in calls)


@pytest.mark.parametrize("failure", ["none", "create", "execute", "agenda", "flags", "generation"])
def test_reader_probes_only_the_published_bundle(monkeypatch, failure):
    calls = fake_cloud(monkeypatch, existing=True)
    fallback = ops.gc
    name = "click-icp-leitura-test"
    monkeypatch.setattr(ops.secrets, "token_hex", lambda n: "test")
    now = ops.datetime.now(ops.timezone.utc)

    def gc(*args, **kwargs):
        if args[:2] == ("logging", "read"):
            return [{"timestamp": now.isoformat(), "jsonPayload": {
                "resultado": "ICP_VALIDADA", "geracao": 122 if failure == "generation" else 123.0,
                "validade_utc": (now + ops.timedelta(hours=2)).isoformat(),
            }}]
        result = fallback(*args, **kwargs)
        if args[:3] == ("scheduler", "jobs", "describe"):
            result["schedule"] = ops.CRON
            result["httpTarget"]["oauthToken"] = {"serviceAccountEmail": ops.INVOKER}
            if failure == "agenda":
                result["state"] = "PAUSED"
        if args[:3] == ("run", "revisions", "describe") and failure == "flags":
            result["spec"]["containers"][0]["env"] = [{"name": "NFE_SIGN_LINK_TRANSMIT", "value": "true"}]
        if args[:4] == ("run", "jobs", failure, name):
            raise SystemExit("Falha simulada")
        return result

    monkeypatch.setattr(ops, "gc", gc)
    if failure == "none":
        ops.check_reader()
    else:
        with pytest.raises(SystemExit):
            ops.check_reader()
    jobs = [a for a in calls if a[:2] == ("run", "jobs")]
    assert all(a[3] == name for a in jobs)
    if failure in ("flags", "agenda", "generation"):
        assert not jobs
        return
    assert [a[2] for a in jobs] == (["create"] if failure == "create" else ["create", "execute", "delete"])
    assert "--service-account="+ops.READER in jobs[0]
    assert "--args=-m,app.icp_lcr,status" in jobs[0]
    assert "--max-retries=0" in jobs[0]
    assert not any("A1" in arg or "secret" in arg or "DATABASE_URL" in arg for arg in jobs[0])
    if failure != "create":
        assert "--wait" in jobs[1]
