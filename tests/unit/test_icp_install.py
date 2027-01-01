"""Exercise Cloud Shell sequencing without credentials or subprocesses."""
import pytest
from ops import click_icp as ops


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
