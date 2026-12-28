import os, sys, tempfile
from datetime import date
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "bountyradar"))
os.environ["BOUNTYRADAR_STATE"] = tempfile.mktemp(suffix=".json")
os.environ["BOUNTYRADAR_DIGEST"] = tempfile.mktemp(suffix=".md")
import agent

TODAY = date(2026, 12, 28)
def P(**kw):
    base = dict(venue="Immunefi", slug="x", name="X", max_bounty=50000, launch="2026-12-25",
                pay_to_submit=False, paused=False, invite_only=False, kyc=False,
                url="https://example.com", scope_hint="ethereum solidity")
    base.update(kw); return base

def test_filters():
    assert agent.qualify(P(), today=TODAY)[0]
    assert not agent.qualify(P(pay_to_submit=True), today=TODAY)[0]
    assert not agent.qualify(P(paused=True), today=TODAY)[0]
    assert not agent.qualify(P(invite_only=True), today=TODAY)[0]
    assert not agent.qualify(P(max_bounty=5000), today=TODAY)[0]
    assert not agent.qualify(P(launch="2026-11-01"), today=TODAY)[0]
    assert not agent.qualify(P(scope_hint="solana"), today=TODAY)[0]
    assert agent.qualify(P(kyc=True), today=TODAY)[0]  # KYC ok untuk payout nyata

def test_score_fresh_beats_old():
    assert agent.score(P(launch="2026-12-28"), today=TODAY) > agent.score(P(launch="2026-12-15"), today=TODAY)

def test_run_diff_and_digest():
    progs = [P(slug="baru", name="Baru"), P(slug="fee", name="Fee", pay_to_submit=True)]
    r1 = agent.run(programs=progs, today=TODAY)
    assert r1["checked"] == 2 and r1["qualified"] == 1 and r1["new"] == 1
    assert "Baru" in r1["digest"] and "pay-to-submit x1" in r1["digest"]
    r2 = agent.run(programs=progs, today=TODAY)
    assert r2["new"] == 0  # diff: sudah pernah dilihat

def test_connector_offline_fallback():
    os.environ.pop("CONNECTOR_GATEWAY_URL", None)
    assert agent.connector_summary([P()]) is None

if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_"):
            fn(); print("PASS", name)
    print("ALL PASS")
