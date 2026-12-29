"""Tests for the Revit cancel calls: /revit/cancel-route, /revit/cancel and /revit/jobs/{job_id}/launcher.

The gateway is loaded with Redis replaced by fakeredis and called from outside the allowed IP ranges,
so the API key is needed. Skipped unless fakeredis and the gateway's requirements are installed.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote

import pytest

fakeredis = pytest.importorskip("fakeredis")

ROOT = Path(__file__).resolve().parents[1]
KEY = "test-key"
H = {"X-API-Key": KEY}
TTL = 7 * 24 * 3600
UNKNOWN = "00000000-0000-4000-8000-000000000000"


def commit(pipe, job_id):
    """A job script's commit just before it publishes: RPUSH, EXPIRE and LINDEX 0 in one MULTI."""
    key = f"revit:lc:decision:{job_id}"
    return pipe.rpush(key, '{"op":"commit"}').expire(key, TTL).lindex(key, 0).execute()[-1]


@pytest.fixture(scope="module")
def gateway():
    import redis

    sys.path.insert(0, str(ROOT))
    server = fakeredis.FakeServer()
    with pytest.MonkeyPatch.context() as mp:
        mp.setenv("IFC_PIPELINE_API_KEY", KEY)
        mp.setenv("IFC_PIPELINE_ALLOWED_IP_RANGES", "127.0.0.0/8")
        mp.delenv("DOCKER_GATEWAY_IP", raising=False)
        mp.setattr(redis.Redis, "from_url", classmethod(lambda cls, *a, **k: fakeredis.FakeRedis(server=server)))
        spec = importlib.util.spec_from_file_location("api_gateway_under_test", ROOT / "api-gateway" / "api-gateway.py")
        module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = module
        try:
            spec.loader.exec_module(module)
        except ImportError as e:
            pytest.skip(f"the gateway's requirements are not installed: {e}")
    module.fake_server = server
    return module


@pytest.fixture
def gw(gateway):
    from fastapi.testclient import TestClient

    gateway.redis_conn.flushall()
    gateway.fake_server.connected = True
    gateway.client = TestClient(gateway.app, client=("203.0.113.9", 50000), raise_server_exceptions=False)
    yield gateway
    gateway.fake_server.connected = True


def queue(gw, run_id="555", mark=True):
    """Queue a Revit job as an n8n run would, after marking the run as cancellable."""
    if mark and run_id is not None:
        assert gw.client.post("/revit/cancel-route", json={"run_id": run_id}, headers=H).status_code == 200
    meta = {"source": "n8n"} if run_id is None else {"source": "n8n", "n8n_execution": run_id}
    r = gw.client.post("/revit/execute", headers=H, json={
        "command_type": "powershell", "script_path": "C:\\scripts\\export.ps1", "meta": meta})
    assert r.status_code == 200, r.text
    return r.json()["job_id"]


def cancel(gw, job_id, **body):
    return gw.client.post("/revit/cancel", json={"job_id": job_id, **body}, headers=H)


def entries(gw, job_id):
    return [json.loads(e) for e in gw.redis_conn.lrange(f"revit:lc:decision:{job_id}", 0, -1)]


def rq_keys(gw):
    r = gw.redis_conn
    return {k: (r.type(k), r.dump(k)) for k in r.keys("rq:*")}


def test_cancel_appends_one_entry_and_leaves_rq_alone(gw):
    job_id = queue(gw)
    before = rq_keys(gw)
    r = cancel(gw, job_id, by="User A", reason="Wrong model")
    assert r.status_code == 200
    assert r.json() == {"job_id": job_id, "outcome": "cancel_requested", "first": "cancel"}
    [entry] = entries(gw, job_id)
    assert entry["op"] == "cancel" and entry["by"] == "User A" and entry["reason"] == "Wrong model"
    assert entry["at"].endswith("Z")
    assert rq_keys(gw) == before


def test_the_push_is_one_multi(gw, monkeypatch):
    job_id = queue(gw)
    real_pipeline, seen = gw.redis_conn.pipeline, []

    def watched(*args, **kwargs):
        pipe = real_pipeline(*args, **kwargs)
        seen.append(pipe.transaction)
        return pipe

    monkeypatch.setattr(gw.redis_conn, "pipeline", watched)
    assert cancel(gw, job_id).json()["outcome"] == "cancel_requested"
    assert seen == [True]


def test_second_cancel_is_already_requested(gw):
    job_id = queue(gw)
    cancel(gw, job_id)
    assert cancel(gw, job_id).json()["outcome"] == "already_requested"
    assert len(entries(gw, job_id)) == 1


def test_commit_first_makes_the_cancel_too_late(gw):
    job_id = queue(gw)
    commit(gw.redis_conn.pipeline(), job_id)
    assert cancel(gw, job_id).json() == {"job_id": job_id, "outcome": "too_late", "first": "commit"}
    assert len(entries(gw, job_id)) == 1


def test_commit_between_the_read_and_the_push_still_wins(gw, monkeypatch):
    job_id = queue(gw)
    real_pipeline = gw.redis_conn.pipeline

    def commit_first(*args, **kwargs):
        commit(real_pipeline(), job_id)
        return real_pipeline(*args, **kwargs)

    monkeypatch.setattr(gw.redis_conn, "pipeline", commit_first)
    assert cancel(gw, job_id).json()["outcome"] == "too_late"
    assert [e["op"] for e in entries(gw, job_id)] == ["commit", "cancel"]


def test_cancel_first_wins_over_the_commit(gw):
    job_id = queue(gw)
    cancel(gw, job_id)
    first = commit(gw.redis_conn.pipeline(), job_id)
    assert json.loads(first)["op"] == "cancel"
    assert gw.client.get(f"/revit/jobs/{job_id}/launcher", headers=H).json()["first"] == "cancel"


def test_two_identical_cancels_at_the_same_instant(gw, monkeypatch):
    job_id = queue(gw)
    key = f"revit:lc:decision:{job_id}"

    class Frozen(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 1, 1, tzinfo=timezone.utc)

    real_pipeline = gw.redis_conn.pipeline

    def other_cancel_first(*args, **kwargs):
        same = json.dumps({"op": "cancel", "by": None, "reason": None, "at": "2026-01-01T00:00:00.000Z"})
        real_pipeline().rpush(key, same).execute()
        return real_pipeline(*args, **kwargs)

    monkeypatch.setattr(gw, "datetime", Frozen)
    monkeypatch.setattr(gw.redis_conn, "pipeline", other_cancel_first)
    assert cancel(gw, job_id).json()["outcome"] == "already_requested"
    first, second = gw.redis_conn.lrange(key, 0, -1)
    assert first == second


@pytest.mark.parametrize("raw,record", [("not json", None), ("null", None), ("[1, 2]", None), ('"commit"', None),
                                        ('{"op": "pause"}', {"op": "pause"})])
def test_unreadable_or_unknown_entries_count_as_a_cancel(gw, raw, record):
    """Any first entry but a commit counts as a cancel; a record that is not a JSON object reads as null."""
    job_id = queue(gw)
    for kind in ("state", "beat"):
        gw.redis_conn.set(f"revit:lc:{kind}:{job_id}", raw)
    gw.redis_conn.rpush(f"revit:lc:decision:{job_id}", raw)
    assert gw.client.get(f"/revit/jobs/{job_id}/launcher", headers=H).json() == {
        "job_id": job_id, "state": record, "beat": record, "first": "cancel"}
    assert cancel(gw, job_id).json()["outcome"] == "already_requested"


@pytest.mark.parametrize("status", ["finished", "failed", "canceled", "stopped", "done"])
def test_ended_job_is_already_ended(gw, status):
    job_id = queue(gw)
    if status == "done":
        gw.redis_conn.set(f"revit:lc:state:{job_id}", '{"state":"done"}')
    else:
        gw.Job.fetch(job_id, connection=gw.redis_conn).set_status(gw.JobStatus(status))
    assert cancel(gw, job_id).json()["outcome"] == "already_ended"
    assert entries(gw, job_id) == []


def test_only_jobs_of_a_marked_run_are_accepted(gw):
    gw.redis_conn.set("revit:lc:route:777", "Redis")
    for job_id in (queue(gw, run_id=None), queue(gw, run_id="999", mark=False), queue(gw, run_id="777", mark=False)):
        r = cancel(gw, job_id)
        assert r.status_code == 400 and r.json() == {"detail": f"Job {job_id} has no cancel route"}
        assert entries(gw, job_id) == []


def test_jobs_on_other_queues_are_refused(gw):
    gw.client.post("/revit/cancel-route", json={"run_id": "555"}, headers=H)
    other = gw.ifcconvert_queue.enqueue("tasks.run_ifcconvert", {}, meta={"n8n_execution": "555"})
    assert cancel(gw, other.id).status_code == 400
    assert gw.client.get(f"/revit/jobs/{other.id}/launcher", headers=H).status_code == 400
    assert entries(gw, other.id) == []


def test_unknown_job_is_404(gw):
    assert cancel(gw, UNKNOWN).status_code == 404
    assert gw.client.get(f"/revit/jobs/{UNKNOWN}/launcher", headers=H).status_code == 404


def test_bad_ids_are_400_without_asking_redis(gw):
    gw.fake_server.connected = False
    for bad in ("0", "x", UNKNOWN + "\n", UNKNOWN.upper() + "0"):
        assert cancel(gw, bad).status_code == 400
        assert gw.client.get(f"/revit/jobs/{quote(bad)}/launcher", headers=H).status_code == 400
    for bad in ("abc", "1" * 21, "-1", "1 ", ""):
        assert gw.client.post("/revit/cancel-route", json={"run_id": bad}, headers=H).status_code == 400
    assert cancel(gw, UNKNOWN, by="x" * 201).status_code == 422


def test_redis_down_is_500_never_404(gw):
    job_id = queue(gw)
    gw.fake_server.connected = False
    assert cancel(gw, job_id).status_code == 500
    assert gw.client.get(f"/revit/jobs/{job_id}/launcher", headers=H).status_code == 500
    assert gw.client.post("/revit/cancel-route", json={"run_id": "1"}, headers=H).status_code == 500


def test_api_key_is_required(gw):
    job_id = queue(gw)
    for headers in ({}, {"X-API-Key": "wrong"}):
        assert gw.client.post("/revit/cancel", json={"job_id": job_id}, headers=headers).status_code == 403
        assert gw.client.post("/revit/cancel-route", json={"run_id": "1"}, headers=headers).status_code == 403
        assert gw.client.get(f"/revit/jobs/{job_id}/launcher", headers=headers).status_code == 403
    assert entries(gw, job_id) == []


def test_launcher_state_is_read_as_written_and_nothing_is_written(gw):
    job_id = queue(gw)
    r = gw.redis_conn
    r.set(f"revit:lc:state:{job_id}", '{"state":"running"}', ex=TTL)
    r.set(f"revit:lc:beat:{job_id}", "not json", ex=60)
    cancel(gw, job_id)
    before = {k: (r.dump(k), r.ttl(k)) for k in r.keys("*")}
    assert gw.client.get(f"/revit/jobs/{job_id}/launcher", headers=H).json() == {
        "job_id": job_id, "state": {"state": "running"}, "beat": None, "first": "cancel"}
    assert {k: (r.dump(k), r.ttl(k)) for k in r.keys("*")} == before


def test_every_key_written_expires(gw):
    job_id = queue(gw)
    cancel(gw, job_id)
    keys = gw.redis_conn.keys("revit:lc:*")
    assert sorted(keys) == sorted([b"revit:lc:route:555", f"revit:lc:decision:{job_id}".encode()])
    for k in keys:
        assert TTL - 5 <= gw.redis_conn.ttl(k) <= TTL
