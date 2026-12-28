#!/usr/bin/env python3
"""BountyRadar ID — personal agent for an Indonesian bug-bounty hunter.

Runs on a Fly.io Sprite. Scans public bounty listings (Immunefi, Sherlock),
hard-filters pay-to-submit / deposit / invite-only / paused programs, diffs
against what it has already seen, scores what is left for the hunter's two
lanes (Solidity/EVM, Go/Rust node), and writes a daily digest in Bahasa
Indonesia. The digest summary is written through a Sprites connector
(OpenRouter managed connector via the Sprites gateway — the API key never
enters the Sprite); without a connector it falls back to a local template
so the agent still works offline.
"""
import json, os, re, sys, urllib.request, urllib.error
from datetime import datetime, timezone, timedelta

WIB = timezone(timedelta(hours=7))
STATE = os.environ.get("BOUNTYRADAR_STATE", "data/seen.json")
DIGEST = os.environ.get("BOUNTYRADAR_DIGEST", "data/digest.md")
LANES = ("solidity", "evm", "ethereum", "smart contract", "go ", "golang", "rust", "node", "client")
OUT_LANES = ("solana", "move", "cairo", "clarity", "sui", "near")

def fetch_json(url, timeout=30):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 BountyRadarID"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode(errors="replace"))

def fetch_text(url, timeout=30):
    import http.client, subprocess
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

def connector_summary(candidates):
    """Summarize via the Sprites connector gateway (key stays off-Sprite).
    Set CONNECTOR_GATEWAY_URL to the connector's gateway_base_url
    (e.g. http://sprite.internal/v1/gateway/openrouter/<connection_id>).
    No Authorization header: the gateway adds the credential."""
    base = os.environ.get("CONNECTOR_GATEWAY_URL", "").rstrip("/")
    if not base or not candidates:
        return None
    prompt = ("Kamu asisten bug bounty hunter Indonesia. Ringkas kandidat bounty baru ini "
              "dalam Bahasa Indonesia, maksimal 5 baris, sebut max bounty dan kenapa layak/tidak. "
              "Jangan janjikan uang.\n" + json.dumps(candidates, ensure_ascii=False))
    body = json.dumps({"model": os.environ.get("CONNECTOR_MODEL", "openai/gpt-4o-mini"),
                       "max_tokens": 400,
                       "messages": [{"role": "user", "content": prompt}]}).encode()
    req = urllib.request.Request(base + "/chat/completions", data=body,
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            d = json.loads(r.read().decode(errors="replace"))
        return d["choices"][0]["message"]["content"].strip()
    except Exception as e:
        return f"(connector gagal: {e})"

def load_seen(path=STATE):
    try:
        with open(path) as f: return set(json.load(f))
    except Exception:
        return set()

def save_seen(seen, path=STATE):
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "w") as f: json.dump(sorted(seen), f, indent=1)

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
    now = datetime.now(WIB).strftime("%Y-%m-%d %H:%M WIB")
    lines = [f"# BountyRadar ID — {now}", "",
             f"Dicek {len(programs)} program, lolos filter {len(fresh)}, BARU {len(new)}.",
             f"Ditolak: " + (", ".join(f"{k} x{v}" for k, v in sorted(rejected.items())) or "-"), ""]
    summary = connector_summary(new[:5])
    if summary:
        lines += ["## Ringkasan agent (via Sprites connector)", summary, ""]
    if new:
        lines.append("## Target baru")
        for p in new:
            lines.append(f"- **{p['name']}** ({p['venue']}) max ${p['max_bounty']:,} launch {p['launch'] or '?'} "
                         f"skor {p['score']} KYC={'ya' if p['kyc'] else 'tidak'} — {p['url']}")
    else:
        lines.append("Tidak ada target baru yang lolos filter. Diam lebih baik daripada laporan kosong.")
    lines += ["", "_Entry/bounty bukan uang. Verifikasi scope dan fee di halaman resmi sebelum kerja._"]
    text = "\n".join(lines) + "\n"
    os.makedirs(os.path.dirname(DIGEST) or ".", exist_ok=True)
    with open(DIGEST, "w") as f: f.write(text)
    save_seen(seen | {p["slug"] for p in fresh})
    return {"checked": len(programs), "qualified": len(fresh), "new": len(new), "digest": text}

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
    print(f"[checked={r['checked']} qualified={r['qualified']} new={r['new']}]", file=sys.stderr)
