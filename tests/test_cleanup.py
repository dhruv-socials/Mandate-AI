"""Roadmap #21: expired replay-protection nonces are deleted, without reopening replays."""
import time
import uuid
from datetime import timedelta

import pytest

import app.gateway
import app.ledger
from app.cleanup_job import CleanupJob
from app.gateway import MAX_FUTURE_SKEW, NONCE_RETENTION, REQUEST_MAX_AGE
from app.models import PurchaseRequest, utcnow


@pytest.fixture
def clock(monkeypatch):
    """Lets a test move the gateway's and ledger's notion of 'now'."""
    state = {"now": utcnow()}
    monkeypatch.setattr(app.gateway, "utcnow", lambda: state["now"])
    monkeypatch.setattr(app.ledger, "utcnow", lambda: state["now"])
    return state


def _request(gw, mandate, issued_at) -> str:
    req = PurchaseRequest(mandate_id=mandate, product_id="gro-rice-5kg", quantity=1,
                          nonce=uuid.uuid4().hex, issued_at=issued_at)
    return gw.agent.sign(req.model_dump(mode="json"))


def test_nonces_are_kept_while_a_replay_could_still_pass(gw, mandate, clock):
    jws = _request(gw, mandate, clock["now"])
    assert gw.purchase(jws)["status"] == "awaiting_approval"

    clock["now"] += REQUEST_MAX_AGE - timedelta(seconds=1)  # request still fresh
    assert gw.cleanup()["nonces_pruned"] == 0
    assert gw.purchase(jws)["rules"] == ["request.replay"]


def test_expired_nonces_are_pruned(gw, mandate, clock):
    gw.purchase(_request(gw, mandate, clock["now"]))
    gw.purchase(_request(gw, mandate, clock["now"]))
    assert gw.ledger.count_nonces() == 2

    clock["now"] += NONCE_RETENTION + timedelta(seconds=1)
    gw.purchase(_request(gw, mandate, clock["now"]))  # a new, still-live nonce
    assert gw.cleanup()["nonces_pruned"] == 2
    assert gw.ledger.count_nonces() == 1


def test_replay_after_pruning_is_still_rejected_as_stale(gw, mandate, clock):
    """Worst case: the agent's clock is as far ahead as we accept, and the nonce is
    pruned at the earliest possible moment. The replay must still be refused."""
    jws = _request(gw, mandate, clock["now"] + MAX_FUTURE_SKEW)
    assert gw.purchase(jws)["status"] == "awaiting_approval"

    clock["now"] += NONCE_RETENTION + timedelta(microseconds=1)
    assert gw.cleanup()["nonces_pruned"] == 1
    again = gw.purchase(jws)
    assert again["status"] == "denied" and again["rules"] == ["request.stale"]
    assert len(gw.ledger.list_orders(mandate)) == 1  # no second order


def test_retention_outlasts_the_replay_window():
    assert NONCE_RETENTION > REQUEST_MAX_AGE + MAX_FUTURE_SKEW


def test_cleanup_job_survives_errors_and_runs_in_background(gw):
    calls = []

    def flaky():
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("database is locked")
        return gw

    job = CleanupJob(flaky, interval_seconds=0.01)
    assert job.run_once() is None  # error logged, not raised
    job.start()
    try:
        for _ in range(200):
            if len(calls) >= 3:
                break
            time.sleep(0.01)
    finally:
        job.stop()
    assert len(calls) >= 3  # kept running after the failure


def test_cleanup_job_off_when_interval_is_zero(gw):
    job = CleanupJob(lambda: gw, interval_seconds=0)
    job.start()
    assert job._thread is None
