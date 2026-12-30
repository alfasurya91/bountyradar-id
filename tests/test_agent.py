import os, sys, tempfile
from datetime import date
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "bountyradar"))
os.environ["BOUNTYRADAR_STATE"] = tempfile.mktemp(suffix=".json")
os.environ["BOUNTYRADAR_DIGEST"] = tempfile.mktemp(suffix=".md")
os.environ["BOUNTYRADAR_HISTORY"] = tempfile.mktemp(suffix=".json")
os.environ["BOUNTYRADAR_STATS"] = tempfile.mktemp(suffix=".json")
os.environ["BOUNTYRADAR_BOX_STATE"] = tempfile.mktemp(suffix=".json")
os.environ["BOUNTYRADAR_BOX_ARCHIVE"] = "0"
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
    # age + bounty are tier/score factors, not hard filters
    ok, why = agent.qualify(P(max_bounty=5000), today=TODAY)
    assert ok and why.startswith("watchlist")
    ok, why = agent.qualify(P(launch="2026-11-01"), today=TODAY)
    assert ok and why.startswith("watchlist")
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
    agent._GATEWAYS["openrouter"] = ""
    text, how = agent.connector_summary(2, {"pay-to-submit": 1}, [])
    assert text is None and "template" in how
    a = agent.ask("berapa yang pay-to-submit?")
    assert "pay-to-submit" in a["answer"]

def test_history_and_stats():
    agent.run(programs=[P(slug="h1"), P(slug="h2", pay_to_submit=True)], today=TODAY)
    hist = agent.load_json(agent.HISTORY, [])
    assert len(hist) >= 1 and hist[-1]["checked"] == 2
    stats = agent.load_json(agent.STATS, {})
    assert stats["pay_to_submit"] == 1 and stats["digest_sha256"]

def test_box_archive_upsert_and_readback():
    os.environ.pop("BOUNTYRADAR_BOX_ARCHIVE", None)
    store = {"folders": {}, "files": {}}
    def fake_api(method, path, payload=None, file_name=None, file_bytes=None, attributes=None):
        if path.startswith("/2.0/folders/0/items"):
            return 200, {"entries": list(store["folders"].values())}
        if path == "/2.0/folders":
            f = {"type": "folder", "id": "F1", "name": payload["name"]}
            store["folders"]["F1"] = f; return 201, f
        if path.startswith("/2.0/folders/F1/items"):
            return 200, {"entries": list(store["files"].values())}
        if path == "/upload/files/content":
            fid = f"file{len(store['files'])+1}"
            e = {"type": "file", "id": fid, "name": attributes["name"], "size": len(file_bytes)}
            store["files"][fid] = dict(e, content=file_bytes.decode())
            return 201, {"entries": [e]}
        if path.startswith("/upload/files/") and path.endswith("/content"):
            fid = path.split("/")[3]
            store["files"][fid]["content"] = file_bytes.decode()
            store["files"][fid]["size"] = len(file_bytes)
            return 201, {"entries": [{k: v for k, v in store["files"][fid].items() if k != "content"}]}
        if path.startswith("/2.0/files/") and path.endswith("/content"):
            return 200, store["files"][path.split("/")[3]]["content"]
        return 404, {"error": path}
    real_api, real_gw = agent._box_api, agent.box_gateway_url
    agent._box_api, agent.box_gateway_url = fake_api, lambda: "http://box.test"
    try:
        from datetime import datetime
        now = datetime(2026, 12, 30, 10, 30, tzinfo=agent.WIB)
        info = agent.archive_to_box("# Digest uji\nisi\n", now=now)
        assert info["ok"] and info["file_name"] == "digest-2026-12-30.md", info
        assert info["readback_matches_digest"] and info["readback_first_line"] == "# Digest uji"
        assert {f["name"] for f in store["files"].values()} == {"digest-2026-12-30.md", "digest-latest.md", "watchlist-latest.md"}
        info2 = agent.archive_to_box("# Digest uji v2\n", now=now)  # same day -> new version, no dupes
        assert info2["ok"] and len(store["files"]) == 3 and info2["readback_first_line"] == "# Digest uji v2"
        back, _ = agent.box_readback()
        assert back == "# Digest uji v2\n"
    finally:
        agent._box_api, agent.box_gateway_url = real_api, real_gw
        os.environ["BOUNTYRADAR_BOX_ARCHIVE"] = "0"


def test_check_and_match():
    os.environ["BOUNTYRADAR_PROGRAMS"] = agent.PROGRAMS = tempfile.mktemp(suffix=".json")
    agent.run(programs=[P(slug="alpha", name="Alpha Perp"), P(slug="fee2", name="Fee Trap", pay_to_submit=True)], today=TODAY)
    c = agent.check_program("fee trap")
    assert c["found"] and c["results"][0]["stamp"] == "DITOLAK: BAYAR DULU"
    assert not agent.check_program("tidak-ada-xyz")["found"]
    m = agent.match_skills("free")
    assert len(m["results"]) == 1 and m["results"][0]["name"] == "Alpha Perp"

def test_voice_honest_when_not_connected():
    agent._GATEWAYS.pop("deepgram", None)
    os.environ.pop("DEEPGRAM_GATEWAY_URL", None)
    audio, info = agent.voice_brief()
    assert audio is None and info["connected"] is False and "BountyRadar" in info["text"]
    assert "deepgram" not in agent._GATEWAYS  # empty result must not be cached

def test_gateway_connected_after_start_is_discovered():
    # Regression: server probed Deepgram before it was connected and cached
    # "" forever, so /voice stayed 503 after the user connected it.
    agent._GATEWAYS.pop("deepgram", None)
    os.environ["DEEPGRAM_GATEWAY_URL"] = "http://sprite.internal/v1/gateway/deepgram/test"
    try:
        assert agent.deepgram_gateway_url().endswith("/deepgram/test")
    finally:
        os.environ.pop("DEEPGRAM_GATEWAY_URL", None)
        agent._GATEWAYS.pop("deepgram", None)

def test_voice_audio_cached_per_brief():
    calls = []
    class R:
        def read(self): return b"ID3-fake-mp3"
        def __enter__(self): return self
        def __exit__(self, *a): return False
    orig = agent.urllib.request.urlopen
    agent.urllib.request.urlopen = lambda req, timeout=0: (calls.append(req.full_url), R())[1]
    agent._GATEWAYS["deepgram"] = "http://sprite.internal/v1/gateway/deepgram/test"
    agent._VOICE_CACHE.clear()
    try:
        a1, i1 = agent.voice_brief()
        a2, i2 = agent.voice_brief()
        assert a1 == a2 == b"ID3-fake-mp3" and len(calls) == 1 and i2.get("cached")
        assert "encoding=mp3" in calls[0]
    finally:
        agent.urllib.request.urlopen = orig
        agent._GATEWAYS.pop("deepgram", None)
        agent._VOICE_CACHE.clear()

def test_fee_math_exact():
    progs = [P(slug="a", pay_to_submit=True), P(slug="b", pay_to_submit=True), P(slug="c")]
    d = agent.fee_math(15, programs=progs)
    assert d["pay_to_submit_programs"] == 2 and d["cost_to_submit_everywhere_usd"] == 30.0
    assert agent.fee_math("bukan-angka", programs=progs)["fee_per_report_usd"] == 15.0
    assert agent.fee_math(999999, programs=progs)["fee_per_report_usd"] == 10000.0

def test_pinecone_honest_when_not_connected():
    agent._GATEWAYS.pop("pinecone", None)
    os.environ.pop("PINECONE_GATEWAY_URL", None)
    # locally sprite-env is absent, so discovery must fail honestly
    if not agent.pinecone_gateway_url():
        d = agent.pinecone_status()
        assert d["connected"] is False and "not connected" in d["note"]

def test_watchlist_cards_and_tiers():
    progs = [P(slug="fresh", name="Fresh"), P(slug="old", name="Old Free", launch="2021-05-22", max_bounty=2000000),
             P(slug="fee3", name="Fee", pay_to_submit=True), P(slug="paused1", name="Paused", paused=True)]
    r = agent.run(programs=progs, today=TODAY)
    assert r["qualified"] == 1 and r["watchlist"] == 1 and r["new"] == 1
    assert "Watchlist gratis-aktif (1)" in r["digest"] and "Old Free" in r["digest"]
    cards = agent.watchlist(programs=progs, today=TODAY)
    assert len(cards) == 1 and cards[0]["name"] == "Old Free" and cards[0]["fee"].startswith("$0")
    assert any("picked clean" in x for x in cards[0]["risk"])
    assert agent.check_program("old free")["results"][0]["stamp"] == "WATCHLIST"

def test_transcribe_honest_and_mock():
    agent._GATEWAYS.pop("deepgram", None)
    os.environ.pop("DEEPGRAM_GATEWAY_URL", None)
    text, info = agent.transcribe(b"fake")
    if not agent.deepgram_gateway_url():
        assert text is None and info["connected"] is False
    class R:
        def read(self): return b'{"results":{"channels":[{"alternatives":[{"transcript":"how many charge a fee","confidence":0.99}]}]}}'
        def __enter__(self): return self
        def __exit__(self, *a): return False
    orig = agent.urllib.request.urlopen
    agent.urllib.request.urlopen = lambda req, timeout=0: R()
    agent._GATEWAYS["deepgram"] = "http://sprite.internal/v1/gateway/deepgram/test"
    try:
        text, info = agent.transcribe(b"fake-audio", "audio/webm")
        assert text == "how many charge a fee" and info["connected"]
        assert agent.transcribe(b"x" * 2_000_001)[0] is None
    finally:
        agent.urllib.request.urlopen = orig
        agent._GATEWAYS.pop("deepgram", None)

def test_script_entrypoint_loads_all_defs():
    # Regression: __main__ sits mid-file; run() as a script must not hit
    # NameError from defs below it (watchlist -> load_programs broke Box).
    import subprocess, tempfile
    env = dict(os.environ)
    for k in ("BOUNTYRADAR_STATE","BOUNTYRADAR_DIGEST","BOUNTYRADAR_HISTORY","BOUNTYRADAR_STATS","BOUNTYRADAR_BOX_STATE","BOUNTYRADAR_PROGRAMS"):
        env[k] = tempfile.mktemp()
    env["BOUNTYRADAR_BOX_ARCHIVE"] = "0"
    agent_path = os.path.join(os.path.dirname(__file__), "..", "bountyradar", "agent.py")
    r = subprocess.run([sys.executable, agent_path, "--demo"], capture_output=True, text=True, env=env, timeout=120)
    assert r.returncode == 0, r.stderr[-500:]
    assert "Demo Perp" in r.stdout

def test_scoring_plan_monitoring_readiness():
    old = P(slug="old", name="Old Free", launch="2021-05-22", max_bounty=2000000)
    bd = agent.scoring_breakdown(old, today=TODAY)
    assert bd["components"]["bounty_size"] == 40 and bd["grade"] in "ABCD"
    assert abs(bd["total"] - sum(bd["components"].values())) < 0.2
    plan = agent.hunting_plan(old, today=TODAY)
    assert plan["bug_classes"] and plan["tools"] and "human approval" in plan["steps"][-1]
    assert not agent.plan_for("tidak-ada-xyz", programs=[old])["found"]
    changes = agent.monitor_diff([old], [dict(old, max_bounty=1000000, pay_to_submit=True),
                                         P(slug="baru2", name="Baru2")])
    types = {c["type"] for c in changes}
    assert types == {"reward_change", "fee_flip", "new_program"}, changes
    r = agent.readiness()
    assert 0 <= r["score"] <= 100 and sum(r["components"].values()) == r["score"]

if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_"):
            fn(); print("PASS", name)
    print("ALL PASS")
