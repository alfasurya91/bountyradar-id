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
        assert {f["name"] for f in store["files"].values()} == {"digest-2026-12-30.md", "digest-latest.md"}
        info2 = agent.archive_to_box("# Digest uji v2\n", now=now)  # same day -> new version, no dupes
        assert info2["ok"] and len(store["files"]) == 2 and info2["readback_first_line"] == "# Digest uji v2"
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

if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_"):
            fn(); print("PASS", name)
    print("ALL PASS")
