#!/usr/bin/env python3
"""BountyRadar ID — personal agent for an Indonesian bug-bounty hunter.

Runs on a Fly.io Sprite. Scans public bounty listings (Immunefi, Sherlock)
every 3 hours (Sprite automation), hard-filters pay-to-submit / deposit /
invite-only / paused programs, diffs against what it has already seen,
scores what is left for the hunter's two lanes (Solidity/EVM, Go/Rust
node), and writes a digest in Bahasa Indonesia. The digest summary and the
dashboard Q&A are generated through a Sprites connector (OpenRouter via
the Sprites gateway — the API key never enters the Sprite; the gateway
attaches the credential). Without a connector it falls back to a local
template so the agent still works offline, and says so honestly.
"""
import hashlib, json, os, subprocess, sys, urllib.request, urllib.error
from datetime import datetime, timezone, timedelta

WIB = timezone(timedelta(hours=7))
STATE = os.environ.get("BOUNTYRADAR_STATE", "data/seen.json")
DIGEST = os.environ.get("BOUNTYRADAR_DIGEST", "data/digest.md")
HISTORY = os.environ.get("BOUNTYRADAR_HISTORY", "data/history.json")
STATS = os.environ.get("BOUNTYRADAR_STATS", "data/stats.json")
LANES = ("solidity", "evm", "ethereum", "smart contract", "go ", "golang", "rust", "node", "client")
OUT_LANES = ("solana", "move", "cairo", "clarity", "sui", "near")

def fetch_json(url, timeout=30):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 BountyRadarID"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode(errors="replace"))

def fetch_text(url, timeout=30):
    import http.client
    try:
        out = subprocess.run(["curl", "-s", "-A", "Mozilla/5.0", "--max-time", str(timeout), url],
                             capture_output=True, timeout=timeout + 10)
        if out.stdout:
            return out.stdout.decode(errors="replace")
    except Exception:
        pass
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.read().decode(errors="replace")
    except http.client.IncompleteRead as e:
        return e.partial.decode(errors="replace")

def scan_immunefi():
    """Parse the __next_f flight payload on immunefi.com/bug-bounty/."""
    html = fetch_text("https://immunefi.com/bug-bounty/")
    un = html.replace('\\"', '"').replace("\\\\", "\\")
    i = un.find('"bounties":[')
    if i < 0:
        return []
    j, depth = i + len('"bounties":'), 0
    start = j
    while j < len(un):
        if un[j] == "[": depth += 1
        elif un[j] == "]":
            depth -= 1
            if depth == 0: break
        j += 1
    try:
        rows = json.loads(un[start:j + 1])
    except Exception:
        return []
    out = []
    for b in rows:
        out.append({
            "venue": "Immunefi", "slug": b.get("slug", ""),
            "name": b.get("project", b.get("slug", "")),
            "max_bounty": b.get("maxBounty") or 0,
            "launch": (b.get("launchDate") or "")[:10],
            "pay_to_submit": bool(b.get("isPayToSubmit")),
            "paused": bool(b.get("pausedAt")), "invite_only": bool(b.get("inviteOnly")),
            "kyc": bool(b.get("kyc")),
            "url": f"https://immunefi.com/bug-bounty/{b.get('slug','')}/",
            "scope_hint": " ".join(str(b.get(k, "")) for k in ("ecosystem", "productType", "technology")).lower(),
        })
    return out

def scan_sherlock():
    rows = fetch_json("https://audits.sherlock.xyz/api/contests")
    if isinstance(rows, dict):
        rows = rows.get("data") or rows.get("contests") or []
    out = []
    for c in rows:
        if c.get("status") == "FINISHED" or c.get("private"):
            continue
        out.append({
            "venue": "Sherlock", "slug": f"sherlock-{c.get('id')}",
            "name": c.get("title") or c.get("name") or f"contest {c.get('id')}",
            "max_bounty": c.get("prize_pool") or c.get("prizePool") or 0,
            "launch": str(c.get("start_date") or "")[:10],
            "pay_to_submit": False, "paused": False, "invite_only": False, "kyc": False,
            "url": "https://audits.sherlock.xyz/contests", "scope_hint": "solidity evm",
        })
    return out

def qualify(p, today=None, max_age_days=14, min_bounty=10000):
    """Hard filters. Returns (ok, reason)."""
    if p["pay_to_submit"]: return False, "pay-to-submit"
    if p["paused"]: return False, "paused"
    if p["invite_only"]: return False, "invite-only"
    if (p["max_bounty"] or 0) < min_bounty: return False, f"max ${p['max_bounty']} < ${min_bounty}"
    hint = p.get("scope_hint", "")
    if hint and any(x in hint for x in OUT_LANES) and not any(x in hint for x in LANES):
        return False, "di luar lane (Solana/Move/Cairo)"
    if p.get("launch"):
        try:
            d = datetime.fromisoformat(p["launch"]).date()
            today = today or datetime.now(WIB).date()
            if (today - d).days > max_age_days: return False, f"launch {p['launch']} > {max_age_days} hari"
        except ValueError:
            pass
    return True, "lolos"

def score(p, today=None):
    s = 0
    s += min(40, (p["max_bounty"] or 0) / 2500)
    if p.get("launch"):
        try:
            age = ((today or datetime.now(WIB).date()) - datetime.fromisoformat(p["launch"]).date()).days
            s += max(0, 40 - age * 3)
        except ValueError:
            pass
    if not p["kyc"]: s += 10
    if p["venue"] == "Sherlock": s += 10
    return round(s, 1)

_GATEWAY = None
def gateway_url():
    """Sprites connector gateway base URL. Env wins; otherwise discover via
    sprite-env inside the Sprite. The API key never enters the Sprite."""
    global _GATEWAY
    if _GATEWAY is not None:
        return _GATEWAY
    base = os.environ.get("CONNECTOR_GATEWAY_URL", "").rstrip("/")
    if not base:
        try:
            out = subprocess.run(["sprite-env", "connectors", "find", "openrouter"],
                                 capture_output=True, timeout=15)
            d = json.loads(out.stdout.decode(errors="replace"))
            base = (d.get("connector") or {}).get("gateway_base_url", "").rstrip("/")
        except Exception:
            base = ""
    _GATEWAY = base
    return base

def connector_chat(prompt, max_tokens=400):
    """One chat completion through the Sprites connector gateway.
    No Authorization header: the gateway attaches the credential.
    Returns (text, model) or (None, error)."""
    base = gateway_url()
    if not base:
        return None, "gateway tidak ditemukan"
    url = base + ("/chat/completions" if base.endswith("/v1") else "/v1/chat/completions")
    body = json.dumps({"model": os.environ.get("CONNECTOR_MODEL", "openai/gpt-4o-mini"),
                       "max_tokens": max_tokens,
                       "messages": [{"role": "user", "content": prompt}]}).encode()
    req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            d = json.loads(r.read().decode(errors="replace"))
        return d["choices"][0]["message"]["content"].strip(), d.get("model", "?")
    except Exception as e:
        return None, str(e)

def connector_summary(checked, rejected, new):
    """Digest summary via connector — runs even when nothing qualifies, so
    the connector's work is visible in every digest. Honest fallback."""
    prompt = ("Kamu asisten bug bounty hunter Indonesia tanpa modal. Tulis ringkasan scan bounty "
              "hari ini dalam Bahasa Indonesia, maksimal 4 baris, jujur, jangan janjikan uang. "
              f"Data: dicek {checked} program; ditolak: {json.dumps(rejected, ensure_ascii=False)}; "
              f"target baru lolos filter: {json.dumps(new[:5], ensure_ascii=False)}. "
              "Tekankan berapa yang pay-to-submit (harus bayar untuk submit) dan apa artinya buat hunter tanpa modal.")
    text, model = connector_chat(prompt)
    if text:
        return text, f"via Sprites connector OpenRouter ({model}), kunci API tidak masuk Sprite"
    return None, f"connector tidak tersedia ({model}), ringkasan template lokal"

def load_seen(path=STATE):
    try:
        with open(path) as f: return set(json.load(f))
    except Exception:
        return set()

def _write(path, text):
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "w") as f: f.write(text)

def save_seen(seen, path=STATE):
    _write(path, json.dumps(sorted(seen), indent=1))

def load_json(path, default):
    try:
        with open(path) as f: return json.load(f)
    except Exception:
        return default

def run(programs=None, today=None):
    if programs is None:
        programs = []
        for fn in (scan_immunefi, scan_sherlock):
            try: programs += fn()
            except Exception as e: print(f"scan {fn.__name__} gagal: {e}", file=sys.stderr)
    seen = load_seen()
    fresh, rejected = [], {}
    for p in programs:
        ok, why = qualify(p, today=today)
        if not ok:
            rejected[why] = rejected.get(why, 0) + 1
            continue
        p = dict(p, score=score(p, today=today), is_new=p["slug"] not in seen)
        fresh.append(p)
    fresh.sort(key=lambda x: -x["score"])
    new = [p for p in fresh if p["is_new"]]
    now = datetime.now(WIB)
    now_s = now.strftime("%Y-%m-%d %H:%M WIB")
    pay = rejected.get("pay-to-submit", 0)
    lines = [f"# BountyRadar ID — {now_s}", "",
             f"Dicek {len(programs)} program, lolos filter {len(fresh)}, BARU {len(new)}.",
             f"Ditolak: " + (", ".join(f"{k} x{v}" for k, v in sorted(rejected.items())) or "-"), ""]
    summary, how = connector_summary(len(programs), rejected, new)
    lines += [f"## Ringkasan agent ({how})",
              summary or (f"{pay} dari {len(programs)} program pay-to-submit — ditolak semua. "
                          f"{'Ada ' + str(len(new)) + ' target baru.' if new else 'Tidak ada target baru; diam lebih baik daripada laporan kosong.'}"), ""]
    if new:
        lines.append("## Target baru")
        for p in new:
            lines.append(f"- **{p['name']}** ({p['venue']}) max ${p['max_bounty']:,} launch {p['launch'] or '?'} "
                         f"skor {p['score']} KYC={'ya' if p['kyc'] else 'tidak'} — {p['url']}")
    else:
        lines.append("Tidak ada target baru yang lolos filter. Diam lebih baik daripada laporan kosong.")
    lines += ["", "_Entry/bounty bukan uang. Verifikasi scope dan fee di halaman resmi sebelum kerja._"]
    text = "\n".join(lines) + "\n"
    _write(DIGEST, text)
    save_seen(seen | {p["slug"] for p in fresh})
    stats = {"ts": now_s, "checked": len(programs), "pay_to_submit": pay,
             "qualified": len(fresh), "new": len(new), "rejected": rejected,
             "connector": bool(summary), "connector_how": how,
             "digest_sha256": hashlib.sha256(text.encode()).hexdigest()[:16]}
    _write(STATS, json.dumps(stats, indent=1, ensure_ascii=False))
    hist = load_json(HISTORY, [])
    hist.append(stats)
    _write(HISTORY, json.dumps(hist[-50:], indent=1, ensure_ascii=False))
    return dict(stats, digest=text)

def ask(question):
    """Q&A over the agent's own scan data, answered via the connector."""
    stats = load_json(STATS, {})
    hist = load_json(HISTORY, [])[-8:]
    try:
        with open(DIGEST) as f: digest = f.read()[:3000]
    except Exception:
        digest = "(belum ada digest)"
    prompt = ("Kamu BountyRadar ID, agent bug bounty hunter Indonesia. Jawab pertanyaan juri/pengunjung "
              "dalam Bahasa Indonesia singkat (maksimal 5 baris), hanya dari data scan berikut, jujur, "
              "jangan janjikan uang, jangan mengarang program yang tidak ada di data.\n"
              f"Statistik terakhir: {json.dumps(stats, ensure_ascii=False)}\n"
              f"Riwayat run: {json.dumps(hist, ensure_ascii=False)}\nDigest:\n{digest}\n\nPertanyaan: {question[:500]}")
    text, model = connector_chat(prompt, max_tokens=350)
    if text:
        return {"answer": text, "via": f"Sprites connector OpenRouter ({model})"}
    return {"answer": (f"Connector lagi tidak tersedia, ini data mentahnya: dicek {stats.get('checked','?')} program, "
                       f"{stats.get('pay_to_submit','?')} pay-to-submit ditolak, {stats.get('new','?')} target baru, "
                       f"run terakhir {stats.get('ts','?')}."),
            "via": "template lokal (connector tidak tersedia)"}

DEMO = [
    {"venue": "Immunefi", "slug": "demo-perp", "name": "Demo Perp (contoh)", "max_bounty": 250000,
     "launch": datetime.now(WIB).date().isoformat(), "pay_to_submit": False, "paused": False,
     "invite_only": False, "kyc": True, "url": "https://immunefi.com/bug-bounty/",
     "scope_hint": "ethereum solidity"},
    {"venue": "Immunefi", "slug": "demo-fee", "name": "Demo Fee Trap (contoh)", "max_bounty": 100000,
     "launch": datetime.now(WIB).date().isoformat(), "pay_to_submit": True, "paused": False,
     "invite_only": False, "kyc": False, "url": "https://immunefi.com/bug-bounty/",
     "scope_hint": "ethereum solidity"},
]

if __name__ == "__main__":
    r = run(programs=DEMO) if "--demo" in sys.argv else run()
    print(r["digest"])
    print(f"[checked={r['checked']} qualified={r['qualified']} new={r['new']} connector={r['connector']}]", file=sys.stderr)
