#!/usr/bin/env python3
"""BountyRadar ID — personal agent for an Indonesian bug-bounty hunter.

Runs on a Fly.io Sprite. Scans public bounty listings (Immunefi, Sherlock)
every 3 hours (Sprite automation), hard-filters pay-to-submit / deposit /
invite-only / paused programs, diffs against what it has already seen,
scores what is left for the hunter's two lanes (Solidity/EVM, Go/Rust
node), and writes a digest in Bahasa Indonesia. The digest summary and the
dashboard Q&A are generated through a Sprites connector (OpenRouter via
the Sprites gateway — the API key never enters the Sprite; the gateway
attaches the credential). Every digest is also archived to Box through a
second Sprites connector (Box OAuth, token off-Sprite): one file per day
(digest-YYYY-MM-DD.md, new version each run) plus digest-latest.md in the
"BountyRadar ID" folder, read back from Box and hash-verified. A fourth
connector (Pinecone) holds semantic memory: every scanned program and the
digest are embedded (multilingual-e5-large) into the `bountyradar` index
through the gateway, so judges can search by meaning ("free solidity
bounty, no KYC") in English or Indonesian. Without a connector it falls
back to a local template so the agent still works offline, and says so
honestly.
"""
import hashlib, json, os, subprocess, sys, urllib.request, urllib.error, uuid
from datetime import datetime, timezone, timedelta

WIB = timezone(timedelta(hours=7))
STATE = os.environ.get("BOUNTYRADAR_STATE", "data/seen.json")
DIGEST = os.environ.get("BOUNTYRADAR_DIGEST", "data/digest.md")
HISTORY = os.environ.get("BOUNTYRADAR_HISTORY", "data/history.json")
STATS = os.environ.get("BOUNTYRADAR_STATS", "data/stats.json")
BOX_STATE = os.environ.get("BOUNTYRADAR_BOX_STATE", "data/box.json")
BOX_FOLDER = os.environ.get("BOUNTYRADAR_BOX_FOLDER", "BountyRadar ID")
# Canonical like PROGRAMS below: automation cwd is repo root, server cwd is
# bountyradar/ — a cwd-relative default would split writer and reader.
PINECONE_STATE = os.environ.get("BOUNTYRADAR_PINECONE_STATE") or os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "pinecone.json")
PINECONE_INDEX = os.environ.get("BOUNTYRADAR_PINECONE_INDEX", "bountyradar")
PINECONE_MODEL = "multilingual-e5-large"  # 1024-dim, EN+ID semantic memory
PINECONE_DIM = 1024
# Canonical snapshot path: repo-root data/, regardless of cwd. The Sprite
# automation runs from the repo root while the server runs from bountyradar/;
# a cwd-relative default silently split writer and reader (stale snapshot).
PROGRAMS = os.environ.get("BOUNTYRADAR_PROGRAMS") or os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "programs.json")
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
    """Tiered verdict. Hard rejects only: pay-to-submit, paused, invite-only.
    Age and bounty size are score/tier factors, NOT hard filters — an old
    free program is a watchlist opportunity with picked-clean risk, not
    trash. Returns (ok, reason): ok=True means free+active (fresh target
    or watchlist); reason says which tier and why."""
    if p["pay_to_submit"]: return False, "pay-to-submit"
    if p["paused"]: return False, "paused"
    if p["invite_only"]: return False, "invite-only"
    hint = p.get("scope_hint", "")
    if hint and any(x in hint for x in OUT_LANES) and not any(x in hint for x in LANES):
        return False, "di luar lane (Solana/Move/Cairo)"
    notes = []
    if (p["max_bounty"] or 0) < min_bounty:
        notes.append(f"max ${p['max_bounty']} < ${min_bounty}")
    if p.get("launch"):
        try:
            d = datetime.fromisoformat(p["launch"]).date()
            today = today or datetime.now(WIB).date()
            age = (today - d).days
            if age > max_age_days:
                notes.append(f"launch {p['launch']} ({age} hari, risiko sudah dipanen/duplikat)")
        except ValueError:
            pass
    if notes:
        return True, "watchlist: " + "; ".join(notes)
    return True, "lolos"

def opportunity_card(p, today=None):
    """Opportunity Intelligence card: exact listing facts + why it fits the
    hunter + the honest risk. Scope is labelled unknown when the listing
    payload carries none — never invented."""
    today = today or datetime.now(WIB).date()
    age = None
    if p.get("launch"):
        try: age = (today - datetime.fromisoformat(p["launch"]).date()).days
        except ValueError: pass
    why = []
    if not p["pay_to_submit"]: why.append("free to submit ($0 fee)")
    if not p["kyc"]: why.append("no KYC")
    if (p["max_bounty"] or 0) >= 100000: why.append("big max bounty")
    if age is not None and age <= 14: why.append(f"fresh launch ({age}d)")
    risk = []
    if age is not None and age > 14: risk.append(f"old program ({age}d): likely picked clean, duplicate-report risk — verify scope still pays")
    if p["kyc"]: risk.append("KYC required for payout")
    if not (p.get("scope_hint") or "").strip(): risk.append("scope not in listing payload — verify on official page")
    return {"name": p["name"], "venue": p["venue"], "max_bounty": p["max_bounty"],
            "launch": p["launch"], "age_days": age, "kyc": p["kyc"],
            "fee": "pay-to-submit" if p["pay_to_submit"] else "$0 (free)",
            "scope": (p.get("scope_hint") or "").strip() or "unknown — verify on official page",
            "why_fits": why, "risk": risk, "url": p["url"],
            "score": score(p, today=today), "verdict": qualify(p, today=today)[1],
            "scoring": scoring_breakdown(p, today=today)}

def scoring_breakdown(p, today=None):
    """AI Opportunity Scoring, transparent: every point explained.
    Deterministic over listing facts (no black box, no invented scope)."""
    today = today or datetime.now(WIB).date()
    bounty_pts = round(min(40, (p["max_bounty"] or 0) / 2500), 1)
    fresh_pts = 0.0
    if p.get("launch"):
        try:
            age = (today - datetime.fromisoformat(p["launch"]).date()).days
            fresh_pts = round(40 / (1 + age / 7), 1)
        except ValueError:
            pass
    kyc_pts = 0 if p["kyc"] else 10
    venue_pts = 10 if p["venue"] == "Sherlock" else 0
    total = round(bounty_pts + fresh_pts + kyc_pts + venue_pts, 1)
    grade = "A" if total >= 70 else ("B" if total >= 50 else ("C" if total >= 30 else "D"))
    return {"total": total, "grade": grade,
            "components": {"bounty_size": bounty_pts, "freshness": fresh_pts,
                           "no_kyc": kyc_pts, "venue": venue_pts},
            "max_possible": 100}

def hunting_plan(p, today=None):
    """Hunting Plan Generator: a concrete, honest plan from listing facts.
    Scope-specific steps start with verification because the listing
    payload carries no scope — the plan never invents contracts."""
    c = opportunity_card(p, today=today)
    return {"program": c["name"], "venue": c["venue"], "grade": c["scoring"]["grade"],
            "score": c["score"], "url": c["url"],
            "scope": ["Open the official listing and copy the exact in-scope contracts/repos",
                      "Confirm $0 submission fee and payout asset on the official page",
                      "Check duplicate-report policy and known-issues list before hunting"],
            "bug_classes": ["access control / missing authorization",
                            "accounting & rounding (shares, fees, rewards)",
                            "oracle / price manipulation assumptions",
                            "reentrancy & callback ordering",
                            "upgrade / initializer / proxy admin paths",
                            "signature replay & nonce handling"],
            "tools": ["Foundry (forge test, fork tests)", "Slither static analysis",
                      "manual code reading of in-scope contracts"],
            "steps": ["1. Verify scope, fee, KYC, duplicates (human)",
                      "2. Map invariants: what must never break",
                      "3. Form attack hypotheses per bug class",
                      "4. Write a failing PoC test locally / on a fork",
                      "5. Validate real impact + exact numbers",
                      "6. Fresh duplicate re-check, then human approval to submit — agent never submits"],
            "risk": c["risk"], "why_fits": c["why_fits"]}

def plan_for(query, programs=None):
    progs = programs if programs is not None else load_programs()
    q = (query or "").strip().lower()
    hits = [p for p in progs if q and q in (p.get("name","") + " " + p.get("slug","")).lower()]
    if not hits:
        return {"found": False, "answer": f"'{query}' is not in the last scan — no plan invented for unscanned programs."}
    return {"found": True, "plan": hunting_plan(hits[0])}

def monitor_diff(old, new):
    """Smart Monitoring: what changed between two scan snapshots —
    new/removed programs, reward changes, fee/paused flips."""
    old_by = {p["slug"]: p for p in old}; new_by = {p["slug"]: p for p in new}
    changes = []
    for slug in sorted(new_by.keys() - old_by.keys()):
        changes.append({"type": "new_program", "name": new_by[slug]["name"]})
    for slug in sorted(old_by.keys() - new_by.keys()):
        changes.append({"type": "removed_program", "name": old_by[slug]["name"]})
    for slug in sorted(old_by.keys() & new_by.keys()):
        o, n = old_by[slug], new_by[slug]
        if (o.get("max_bounty") or 0) != (n.get("max_bounty") or 0):
            changes.append({"type": "reward_change", "name": n["name"],
                            "from": o.get("max_bounty"), "to": n.get("max_bounty")})
        if bool(o.get("pay_to_submit")) != bool(n.get("pay_to_submit")):
            changes.append({"type": "fee_flip", "name": n["name"],
                            "pay_to_submit": bool(n.get("pay_to_submit"))})
        if bool(o.get("paused")) != bool(n.get("paused")):
            changes.append({"type": "paused_flip", "name": n["name"], "paused": bool(n.get("paused"))})
    return changes

def readiness():
    """Hunter Readiness Score: is the hunter+agent system ready to hunt?
    Transparent components over live state, /100."""
    stats = load_json(STATS, {}); box = load_json(BOX_STATE, {})
    hist = load_json(HISTORY, [])
    connectors = sum(1 for fn in (gateway_url, box_gateway_url, deepgram_gateway_url, pinecone_gateway_url) if fn())
    parts = {
        "scan_freshness": 25 if stats.get("checked") else 0,
        "connectors_live": round(25 * connectors / 4),  # OpenRouter+Box+Deepgram+Pinecone
        "evidence_archived": 20 if box.get("ok") and box.get("readback_matches_digest") else 0,
        "watchlist_ranked": 15 if stats.get("watchlist") else 0,
        "run_history": min(15, round(1.5 * len(hist))),
    }
    return {"score": sum(parts.values()), "max": 100, "components": parts,
            "note": "readiness of the hunting system, not a promise of findings or money"}

def watchlist(programs=None, today=None):
    """Free+active programs that are not fresh targets, ranked by score."""
    progs = programs if programs is not None else load_programs()
    cards = [opportunity_card(p, today=today) for p in progs
             if qualify(p, today=today)[0] and qualify(p, today=today)[1] != "lolos"]
    return sorted(cards, key=lambda c: -c["score"])

def score(p, today=None):
    s = 0
    s += min(40, (p["max_bounty"] or 0) / 2500)
    if p.get("launch"):
        try:
            age = ((today or datetime.now(WIB).date()) - datetime.fromisoformat(p["launch"]).date()).days
            s += 40 / (1 + age / 7)  # freshness decays, never fully zero: 33d beats 2048d
        except ValueError:
            pass
    if not p["kyc"]: s += 10
    if p["venue"] == "Sherlock": s += 10
    return round(s, 1)

_GATEWAYS = {}
def _discover_gateway(provider, env_name=None):
    # Only cache hits: a connector connected after this long-running server
    # started must be discovered on the next call, not stuck at "" forever.
    if _GATEWAYS.get(provider):
        return _GATEWAYS[provider]
    base = os.environ.get(env_name, "").rstrip("/") if env_name else ""
    if not base:
        try:
            out = subprocess.run(["sprite-env", "connectors", "find", provider],
                                 capture_output=True, timeout=15)
            d = json.loads(out.stdout.decode(errors="replace"))
            if d.get("match") == "connected":
                base = (d.get("connector") or {}).get("gateway_base_url", "").rstrip("/")
        except Exception:
            base = ""
    if base:
        _GATEWAYS[provider] = base
    return base

def gateway_url():
    """OpenRouter Sprites connector gateway. Env wins; otherwise discover
    via sprite-env inside the Sprite. The API key never enters the Sprite."""
    return _discover_gateway("openrouter", "CONNECTOR_GATEWAY_URL")

def box_gateway_url():
    """Box Sprites connector gateway (OAuth credential stays off-Sprite)."""
    return _discover_gateway("box", "BOX_GATEWAY_URL")

# --- Box archive -----------------------------------------------------------
def _box_api(method, path, payload=None, file_name=None, file_bytes=None, attributes=None):
    """One Box API call through the Sprites gateway. No Authorization header:
    the gateway attaches the OAuth credential. Returns (status, parsed)
    where parsed is dict for JSON, str for file content."""
    base = box_gateway_url()
    if not base:
        return 0, {"error": "box gateway tidak ditemukan"}
    url = base + path
    headers = {}
    data = None
    if file_bytes is not None:
        boundary = "----bountyradar" + uuid.uuid4().hex
        parts = []
        if attributes is not None:  # attributes must precede file (Box rule)
            parts.append(f"--{boundary}\r\nContent-Disposition: form-data; name=\"attributes\"\r\n\r\n"
                         f"{json.dumps(attributes)}\r\n".encode())
        parts.append(f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; "
                     f"filename=\"{file_name}\"\r\nContent-Type: text/markdown\r\n\r\n".encode()
                     + file_bytes + b"\r\n")
        parts.append(f"--{boundary}--\r\n".encode())
        data = b"".join(parts)
        headers["Content-Type"] = f"multipart/form-data; boundary={boundary}"
    elif payload is not None:
        data = json.dumps(payload).encode()
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            raw = r.read()
            status = r.status
    except urllib.error.HTTPError as e:
        raw, status = e.read(), e.code
    except Exception as e:
        return 0, {"error": str(e)}
    text = raw.decode(errors="replace")
    try:
        return status, json.loads(text)
    except Exception:
        return status, text

def _box_items(folder_id):
    status, d = _box_api("GET", f"/2.0/folders/{folder_id}/items?limit=1000&fields=id,name,type,modified_at,size")
    return d.get("entries", []) if status == 200 and isinstance(d, dict) else []

def _box_folder_id():
    for e in _box_items("0"):
        if e.get("type") == "folder" and e.get("name") == BOX_FOLDER:
            return e["id"]
    status, d = _box_api("POST", "/2.0/folders", payload={"name": BOX_FOLDER, "parent": {"id": "0"}})
    if status in (200, 201) and isinstance(d, dict) and d.get("id"):
        return d["id"]
    # 409: folder already exists (race) — id rides in context_info.conflicts
    conflicts = ((d or {}).get("context_info") or {}).get("conflicts") or []
    if conflicts and conflicts[0].get("id"):
        return conflicts[0]["id"]
    raise RuntimeError(f"buat folder Box gagal: HTTP {status} {str(d)[:200]}")

def _box_upsert(folder_id, name, content_bytes):
    """Create file or upload a new version if the name already exists."""
    for e in _box_items(folder_id):
        if e.get("type") == "file" and e.get("name") == name:
            status, d = _box_api("POST", f"/upload/files/{e['id']}/content",
                                 file_name=name, file_bytes=content_bytes)
            if status in (200, 201):
                return (d.get("entries") or [e])[0]
            raise RuntimeError(f"upload versi Box {name} gagal: HTTP {status} {str(d)[:200]}")
    status, d = _box_api("POST", "/upload/files/content", file_name=name,
                         file_bytes=content_bytes,
                         attributes={"name": name, "parent": {"id": folder_id}})
    if status in (200, 201) and isinstance(d, dict) and d.get("entries"):
        return d["entries"][0]
    conflicts = ((d or {}).get("context_info") or {}).get("conflicts") or []
    if status == 409 and conflicts and conflicts[0].get("id"):
        fid = conflicts[0]["id"]
        status, d = _box_api("POST", f"/upload/files/{fid}/content",
                             file_name=name, file_bytes=content_bytes)
        if status in (200, 201):
            return (d.get("entries") or [{"id": fid, "name": name}])[0]
    raise RuntimeError(f"upload Box {name} gagal: HTTP {status} {str(d)[:200]}")

def archive_to_box(digest_text, now=None):
    """Archive today's digest to Box via the Sprites connector, then read it
    back from Box and verify the hash. Never raises: returns a status dict
    that is stored in data/box.json and shown on the dashboard//evidence."""
    now = now or datetime.now(WIB)
    info = {"ok": False, "folder": BOX_FOLDER, "archived_at": now.strftime("%Y-%m-%d %H:%M WIB"),
            "via": "Sprites connector Box (OAuth, token tidak masuk Sprite)"}
    if os.environ.get("BOUNTYRADAR_BOX_ARCHIVE") == "0":
        info["error"] = "arsip Box dimatikan (BOUNTYRADAR_BOX_ARCHIVE=0)"
        return info
    if not box_gateway_url():
        info["error"] = "Box connector belum connected"
        _write(BOX_STATE, json.dumps(info, indent=1, ensure_ascii=False))
        return info
    try:
        folder_id = _box_folder_id()
        day = now.strftime("%Y-%m-%d")
        content = digest_text.encode()
        daily = _box_upsert(folder_id, f"digest-{day}.md", content)
        latest = _box_upsert(folder_id, "digest-latest.md", content)
        watch_cards = watchlist()
        watch_md = "# Watchlist gratis-aktif — evidence per opportunity\n\n" + "\n".join(
            f"## {c['name']} ({c['venue']})\n- max ${c['max_bounty']:,} launch {c['launch']} ({c['age_days']} hari) KYC={'ya' if c['kyc'] else 'tidak'} fee {c['fee']}\n"
            f"- scope: {c['scope']}\n- why fits: {'; '.join(c['why_fits']) or '-'}\n- risk: {'; '.join(c['risk']) or '-'}\n- {c['url']}"
            for c in watch_cards) + "\n"
        watch_file = _box_upsert(folder_id, "watchlist-latest.md", watch_md.encode())
        status, back = _box_api("GET", f"/2.0/files/{daily['id']}/content")
        if status != 200 or not isinstance(back, str):
            raise RuntimeError(f"read-back Box gagal: HTTP {status}")
        info.update({
            "ok": True, "folder_id": folder_id,
            "file_id": daily["id"], "file_name": daily.get("name", f"digest-{day}.md"),
            "latest_file_id": latest["id"], "latest_file_name": "digest-latest.md",
            "watchlist_file_id": watch_file["id"], "watchlist_file_name": "watchlist-latest.md", "watchlist_count": len(watch_cards),
            "size": daily.get("size", len(content)),
            "modified_at": daily.get("modified_at", ""),
            "readback_sha256": hashlib.sha256(back.encode()).hexdigest(),
            "readback_matches_digest": back == digest_text,
            "readback_first_line": back.splitlines()[0] if back.splitlines() else "",
        })
        info.pop("error", None)
    except Exception as e:
        info["error"] = str(e)[:300]
    _write(BOX_STATE, json.dumps(info, indent=1, ensure_ascii=False))
    return info

def box_readback():
    """Live read-back of digest-latest.md from Box (for the dashboard link)."""
    state = load_json(BOX_STATE, {})
    fid = state.get("latest_file_id") or state.get("file_id")
    if not fid or not box_gateway_url():
        return None, "belum ada arsip Box"
    status, back = _box_api("GET", f"/2.0/files/{fid}/content")
    if status == 200 and isinstance(back, str):
        return back, state
    return None, f"read-back Box gagal: HTTP {status}"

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

def load_programs():
    return load_json(PROGRAMS, [])

def load_json(path, default):
    try:
        with open(path) as f: return json.load(f)
    except Exception:
        return default

def run(programs=None, today=None):
    live_scan = programs is None
    if live_scan:
        programs = []
        for fn in (scan_immunefi, scan_sherlock):
            try: programs += fn()
            except Exception as e: print(f"scan {fn.__name__} gagal: {e}", file=sys.stderr)
        # Guard: a failed/empty parse must never overwrite the last good
        # snapshot, digest, Box archive, or Pinecone index (judging safety).
        # A healthy live scan sees ~149 Immunefi programs; <50 = parse broke.
        if len(programs) < 50 and load_programs():
            msg = (f"scan live hanya {len(programs)} program (<50) — parser "
                   "kemungkinan gagal; snapshot lama dipertahankan, tidak ditimpa")
            print(msg, file=sys.stderr)
            stats = load_json(STATS, {})
            try:
                with open(DIGEST) as f: old_digest = f.read()
            except Exception:
                old_digest = ""
            return dict(stats, digest=old_digest, error=msg,
                        checked=stats.get("checked", len(programs)),
                        qualified=stats.get("qualified", 0),
                        new=stats.get("new", 0),
                        connector=stats.get("connector", False))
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
    targets = [p for p in fresh if qualify(p, today=today)[1] == "lolos"]
    watch = [p for p in fresh if qualify(p, today=today)[1] != "lolos"]
    new = [p for p in targets if p["is_new"]]
    now = datetime.now(WIB)
    now_s = now.strftime("%Y-%m-%d %H:%M WIB")
    pay = rejected.get("pay-to-submit", 0)
    lines = [f"# BountyRadar ID — {now_s}", "",
             f"Dicek {len(programs)} program, target segar lolos {len(targets)}, watchlist gratis-aktif {len(watch)}, BARU {len(new)}.",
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
        lines.append("Tidak ada target segar baru. Diam lebih baik daripada laporan kosong.")
    if watch:
        lines += ["", f"## Watchlist gratis-aktif ({len(watch)}) — bukan target segar, risiko dipanen/duplikat"]
        for p in watch:
            c = opportunity_card(p, today=today)
            lines.append(f"- **{c['name']}** max ${c['max_bounty']:,} launch {c['launch']} ({c['age_days']} hari) "
                         f"KYC={'ya' if c['kyc'] else 'tidak'} fee {c['fee']} skor {c['score']} — {'; '.join(c['risk'])} — {c['url']}")
    lines += ["", "_Entry/bounty bukan uang. Verifikasi scope dan fee di halaman resmi sebelum kerja._"]
    text = "\n".join(lines) + "\n"
    _write(DIGEST, text)
    prev_snapshot = load_programs()
    changes = monitor_diff(prev_snapshot, programs) if prev_snapshot else []
    if changes:
        lines += ["", f"## Smart Monitoring: {len(changes)} perubahan sejak scan lalu"]
        for ch in changes[:15]:
            lines.append(f"- {ch['type']}: {ch['name']}" + (f" ${ch.get('from')} -> ${ch.get('to')}" if ch['type']=='reward_change' else ""))
        text = "\n".join(lines) + "\n"
        _write(DIGEST, text)
    _write(PROGRAMS, json.dumps([{**{k: p.get(k) for k in ("venue","slug","name","max_bounty","launch","pay_to_submit","paused","invite_only","kyc","url","scope_hint")},
                                  "verdict": qualify(p, today=today)[1]} for p in programs], indent=1, ensure_ascii=False))
    save_seen(seen | {p["slug"] for p in targets})
    box = archive_to_box(text, now=now)
    pine = pinecone_index_scan(programs, text, now=now, today=today)
    stats = {"ts": now_s, "checked": len(programs), "pay_to_submit": pay,
             "qualified": len(targets), "watchlist": len(watch), "new": len(new), "rejected": rejected,
             "connector": bool(summary), "connector_how": how,
             "box_archive": box, "pinecone_indexing": pine, "monitoring_changes": changes,
             "digest_sha256": hashlib.sha256(text.encode()).hexdigest()}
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
    english = not any(w in question.lower() for w in ("berapa","apa","yang","tidak","kenapa","siapa","kapan","bagaimana","tolong"))
    lang = "in English" if english else "dalam Bahasa Indonesia"
    prompt = ("Kamu BountyRadar ID, agent bug bounty hunter Indonesia. Jawab pertanyaan juri/pengunjung "
              f"{lang} singkat (maksimal 5 baris), hanya dari data scan berikut, jujur, "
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

# --- Interactive checks for judges -----------------------------------------

def check_program(query):
    """Look a program up in the last scan snapshot and show the verdict.
    Honest: only knows what the last scan saw."""
    q = (query or "").strip().lower()
    if not q:
        return {"found": False, "answer": "Type a program name from the last scan."}
    progs = load_programs()
    hits = [p for p in progs if q in (p.get("name","") + " " + p.get("slug","")).lower()]
    if not hits:
        return {"found": False, "scanned": len(progs),
                "answer": f"'{query}' is not in the last scan of {len(progs)} programs (Immunefi + Sherlock). "
                          "The agent only judges what it actually scanned — no guessing."}
    out = []
    for p in hits[:5]:
        v = p.get("verdict", "?")
        out.append({"name": p["name"], "venue": p["venue"], "max_bounty": p["max_bounty"],
                    "launch": p["launch"], "pay_to_submit": p["pay_to_submit"], "kyc": p["kyc"],
                    "verdict": v, "stamp": "DITOLAK: BAYAR DULU" if v == "pay-to-submit" else ("LOLOS" if v == "lolos" else ("WATCHLIST" if v.startswith("watchlist") else "DITOLAK")),
                    "url": p["url"]})
    return {"found": True, "results": out}

def match_skills(skills):
    """Rank scanned programs against the hunter's constraints/skills.
    Constraints understood: free (not pay-to-submit), no-kyc, fresh
    (launch <=14 days), big (max >= $100k); other words match program
    names. Rejected programs stay visible with their reason — the point
    is showing how few survive. Local match over the scan snapshot,
    labelled honestly (no vector-DB claim)."""
    wanted = [w.strip().lower() for w in (skills or "").replace(",", " ").split() if w.strip()]
    if not wanted:
        return {"results": [], "answer": "Type constraints, e.g. free no-kyc"}
    today = datetime.now(WIB).date()
    def ok(p, w):
        if w in ("free", "gratis"): return not p["pay_to_submit"]
        if w in ("no-kyc", "nokyc"): return not p["kyc"]
        if w in ("big", "besar"): return (p["max_bounty"] or 0) >= 100000
        if w in ("fresh", "baru"):
            try: return (today - datetime.fromisoformat(p["launch"]).date()).days <= 14
            except Exception: return False
        return w in (p.get("name","") + " " + p.get("slug","")).lower()
    scored = []
    for p in load_programs():
        hits = [w for w in wanted if ok(p, w)]
        if hits:
            scored.append((len(hits), p.get("max_bounty") or 0, p, hits))
    scored.sort(key=lambda x: (-x[0], -x[1]))
    return {"skills": wanted, "scanned": len(load_programs()), "results": [
        {"name": p["name"], "venue": p["venue"], "max_bounty": p["max_bounty"],
         "matched": hits, "verdict": p.get("verdict","?"), "url": p["url"]}
        for _, _, p, hits in scored[:8]]}

def deepgram_gateway_url():
    return _discover_gateway("deepgram", "DEEPGRAM_GATEWAY_URL")

_VOICE_CACHE = {}

def voice_brief():
    """Spoken 20-second brief via the Deepgram Sprites connector (TTS).
    Activates only when the user connects Deepgram; until then it reports
    honestly instead of faking audio. Key never enters the Sprite."""
    stats = load_json(STATS, {})
    text = (f"BountyRadar ID. Last scan {stats.get('ts','unknown')}. "
            f"{stats.get('checked','?')} programs checked, {stats.get('pay_to_submit','?')} charge a fee to submit "
            f"and were rejected, {stats.get('new','?')} new targets passed. "
            "The agent stays silent when nothing qualifies.")
    base = deepgram_gateway_url()
    if not base:
        return None, {"connected": False, "text": text,
                      "note": "Deepgram connector not connected yet — connect it in the Fly dashboard to enable the voice brief."}
    # Cache per brief text: repeat clicks must not re-bill Deepgram.
    if _VOICE_CACHE.get("text") == text and _VOICE_CACHE.get("audio"):
        return _VOICE_CACHE["audio"], {"connected": True, "text": text, "cached": True}
    url = base + "/v1/speak?model=aura-2-thalia-en&encoding=mp3"
    req = urllib.request.Request(url, data=json.dumps({"text": text}).encode(),
                                 headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            audio = r.read()
        if not audio:
            return None, {"connected": True, "text": text, "error": "empty audio from Deepgram"}
        _VOICE_CACHE.update(text=text, audio=audio)
        return audio, {"connected": True, "text": text}
    except Exception as e:
        return None, {"connected": True, "text": text, "error": str(e)[:200]}

# --- Fee math + Pinecone partner memory ------------------------------------
def fee_math(fee_usd, programs=None):
    """What pay-to-submit would cost the hunter, with exact scan numbers.
    Pure math over the last snapshot — no invented fee: the judge picks
    the per-report fee, we multiply by the real rejected count."""
    progs = programs if programs is not None else load_programs()
    pay = sum(1 for p in progs if p.get("pay_to_submit"))
    try:
        fee = max(0.0, min(float(fee_usd), 10000.0))
    except (TypeError, ValueError):
        fee = 15.0
    return {"fee_per_report_usd": fee, "pay_to_submit_programs": pay,
            "scanned": len(progs), "cost_to_submit_everywhere_usd": round(fee * pay, 2),
            "note": "fee is judge-chosen; program count is from the last real scan"}

def pinecone_gateway_url():
    return _discover_gateway("pinecone", "PINECONE_GATEWAY_URL")

def _pinecone_api(method, path, payload=None):
    """One Pinecone API call through the Sprites gateway. No Authorization
    header: the gateway attaches the API key. Control plane and the index
    data plane are both reached under the gateway base
    (<gateway>/indexes, <gateway>/embed,
    <gateway>/indexes/<name>/vectors/upsert, <gateway>/indexes/<name>/query).
    Returns (status, parsed)."""
    base = pinecone_gateway_url()
    if not base:
        return 0, {"error": "pinecone gateway tidak ditemukan"}
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(base + path, data=data, method=method,
        headers={"Content-Type": "application/json", "Accept": "application/json",
                 "x-pinecone-api-version": "2025-04"})
    try:
        with urllib.request.urlopen(req, timeout=90) as r:
            raw, status = r.read(), r.status
    except urllib.error.HTTPError as e:
        raw, status = e.read(), e.code
    except Exception as e:
        return 0, {"error": str(e)[:300]}
    try:
        return status, json.loads(raw.decode(errors="replace") or "{}")
    except Exception:
        return status, {"raw": raw.decode(errors="replace")[:300]}

def _pinecone_embed(texts, input_type="passage"):
    """Embed texts via Pinecone inference through the gateway (batched).
    Returns list of vectors, or raises with the gateway's own error."""
    vectors = []
    for i in range(0, len(texts), 32):
        batch = texts[i:i + 32]
        status, d = _pinecone_api("POST", "/embed",
            {"model": PINECONE_MODEL,
             "inputs": [{"text": t[:2000]} for t in batch],
             "parameters": {"input_type": input_type, "truncate": "END"}})
        if status != 200 or not isinstance(d, dict) or len(d.get("data") or []) != len(batch):
            raise RuntimeError(f"embed Pinecone gagal: HTTP {status} {str(d)[:200]}")
        vectors += [row["values"] for row in d["data"]]
    return vectors

def pinecone_ensure_index():
    """Create the bountyradar index if missing, wait until Ready.
    Returns describe dict. Serverless Starter, no card, deletion
    protection off so the hunter stays in control."""
    import time
    status, d = _pinecone_api("GET", f"/indexes/{PINECONE_INDEX}")
    if status == 404:
        status, d = _pinecone_api("POST", "/indexes",
            {"name": PINECONE_INDEX, "dimension": PINECONE_DIM, "metric": "cosine",
             "spec": {"serverless": {"cloud": "aws", "region": "us-east-1"}},
             "deletion_protection": "disabled"})
        if status not in (200, 201):
            raise RuntimeError(f"buat index Pinecone gagal: HTTP {status} {str(d)[:200]}")
    elif status != 200:
        raise RuntimeError(f"describe index Pinecone gagal: HTTP {status} {str(d)[:200]}")
    for _ in range(60):
        if (d.get("status") or {}).get("ready"):
            return d
        time.sleep(3)
        status, d = _pinecone_api("GET", f"/indexes/{PINECONE_INDEX}")
        if status != 200:
            raise RuntimeError(f"describe index Pinecone gagal: HTTP {status} {str(d)[:200]}")
    raise RuntimeError("index Pinecone belum Ready sesudah 180 detik")

def _program_text(p, today=None):
    """The searchable meaning of one program: listing facts + verdict in
    plain words, EN+ID, so semantic search finds it by intent."""
    ok, why = qualify(p, today=today)
    fee = ("pay-to-submit, charges a fee to submit, harus bayar untuk submit"
           if p.get("pay_to_submit") else "free to submit, $0 fee, gratis submit")
    return (f"{p.get('name','')} ({p.get('venue','')}) bug bounty program. "
            f"Max bounty ${p.get('max_bounty') or 0:,}. Launch {p.get('launch') or 'unknown'}. "
            f"{fee}. KYC {'required for payout' if p.get('kyc') else 'not required, tanpa KYC'}. "
            f"{'Paused.' if p.get('paused') else 'Active.'} "
            f"Verdict: {why}. Scope hint: {(p.get('scope_hint') or 'unknown').strip()}. "
            f"Official listing: {p.get('url','')}")

def _digest_chunks(digest_text, now):
    """Digest split into searchable chunks (one per section/line group)."""
    chunks, buf = [], []
    for line in digest_text.splitlines():
        if line.startswith("## ") and buf:
            chunks.append("\n".join(buf)); buf = [line]
        elif line.strip():
            buf.append(line)
    if buf: chunks.append("\n".join(buf))
    day = now.strftime("%Y-%m-%d")
    return [(f"digest-{day}-{i}", f"BountyRadar digest {day}: {c[:1500]}")
            for i, c in enumerate(chunks) if len(c.strip()) > 30]

def pinecone_index_scan(programs, digest_text, now=None, today=None):
    """Index every scanned program + the digest into Pinecone semantic
    memory through the gateway. Never raises: returns a status dict
    stored in data/pinecone.json and shown on dashboard//evidence.
    Failure is reported honestly and never fails the scan."""
    now = now or datetime.now(WIB)
    info = {"ok": False, "index": PINECONE_INDEX, "model": PINECONE_MODEL,
            "indexed_at": now.strftime("%Y-%m-%d %H:%M WIB"),
            "via": "Sprites connector Pinecone (API key tidak masuk Sprite)"}
    if os.environ.get("BOUNTYRADAR_PINECONE_INDEXING") == "0":
        info["error"] = "indexing Pinecone dimatikan (BOUNTYRADAR_PINECONE_INDEXING=0)"
        return info
    if not pinecone_gateway_url():
        info["error"] = "Pinecone connector belum connected"
        _write(PINECONE_STATE, json.dumps(info, indent=1, ensure_ascii=False))
        return info
    try:
        desc = pinecone_ensure_index()
        prog_items = [(f"program-{p.get('slug') or p.get('name','')}", _program_text(p, today=today), p)
                      for p in programs]
        dig_items = _digest_chunks(digest_text, now)
        counts = {}
        if prog_items:
            vecs = _pinecone_embed([t for _, t, _ in prog_items], "passage")
            vectors = [{"id": vid, "values": v,
                        "metadata": {"kind": "program", "name": str(p.get("name", "")),
                                     "venue": str(p.get("venue", "")),
                                     "max_bounty": int(p.get("max_bounty") or 0),
                                     "pay_to_submit": bool(p.get("pay_to_submit")),
                                     "kyc": bool(p.get("kyc")),
                                     "verdict": qualify(p, today=today)[1],
                                     "url": str(p.get("url", "")), "text": t[:500]}}
                       for (vid, t, p), v in zip(prog_items, vecs)]
            upserted = 0
            for i in range(0, len(vectors), 100):
                status, d = _pinecone_api("POST", f"/indexes/{PINECONE_INDEX}/vectors/upsert",
                    {"vectors": vectors[i:i + 100], "namespace": "programs"})
                if status != 200:
                    raise RuntimeError(f"upsert programs gagal: HTTP {status} {str(d)[:200]}")
                upserted += int(d.get("upsertedCount") or 0)
            counts["programs"] = upserted
        if dig_items:
            vecs = _pinecone_embed([t for _, t in dig_items], "passage")
            vectors = [{"id": vid, "values": v,
                        "metadata": {"kind": "digest", "name": vid, "text": t[:800]}}
                       for (vid, t), v in zip(dig_items, vecs)]
            status, d = _pinecone_api("POST", f"/indexes/{PINECONE_INDEX}/vectors/upsert",
                {"vectors": vectors, "namespace": "digests"})
            if status != 200:
                raise RuntimeError(f"upsert digests gagal: HTTP {status} {str(d)[:200]}")
            counts["digests"] = int(d.get("upsertedCount") or 0)
        # Drop the one-off smoke-test probe vector if it is still around.
        _pinecone_api("POST", f"/indexes/{PINECONE_INDEX}/vectors/delete",
                      {"ids": ["probe-1"], "namespace": "probe"})
        status, stats = _pinecone_api("POST", f"/indexes/{PINECONE_INDEX}/describe_index_stats", {})
        info.update({"ok": True, "dimension": desc.get("dimension", PINECONE_DIM),
                     "metric": desc.get("metric", "cosine"),
                     "index_ready": bool((desc.get("status") or {}).get("ready")),
                     "upserted": counts,
                     "total_vectors": stats.get("totalVectorCount") if status == 200 else None,
                     "namespaces": {k: v.get("vectorCount") for k, v in
                                    (stats.get("namespaces") or {}).items()} if status == 200 else {}})
        info.pop("error", None)
    except Exception as e:
        info["error"] = str(e)[:300]
    _write(PINECONE_STATE, json.dumps(info, indent=1, ensure_ascii=False))
    return info

def pinecone_search(query, top_k=5):
    """Semantic search over indexed programs + digests, by meaning, EN/ID.
    Honest when the connector/index is not there — never faked."""
    q = (query or "").strip()
    if not q:
        return {"found": False, "answer": "Type what you are looking for, e.g. 'free solidity bounty, no KYC'."}
    if not pinecone_gateway_url():
        return {"found": False, "connected": False,
                "answer": "Pinecone connector not connected yet — semantic memory is off, nothing faked."}
    try:
        vec = _pinecone_embed([q[:500]], "query")[0]
        results = []
        for ns in ("programs", "digests"):
            status, d = _pinecone_api("POST", f"/indexes/{PINECONE_INDEX}/query",
                {"vector": vec, "topK": max(1, min(int(top_k), 10)),
                 "includeMetadata": True, "namespace": ns})
            if status != 200:
                raise RuntimeError(f"query {ns} gagal: HTTP {status} {str(d)[:200]}")
            for m in d.get("matches") or []:
                md = m.get("metadata") or {}
                results.append({"score": round(float(m.get("score") or 0), 4),
                                "namespace": ns, "kind": md.get("kind", ns),
                                "name": md.get("name", m.get("id", "")),
                                "venue": md.get("venue", ""), "max_bounty": md.get("max_bounty"),
                                "pay_to_submit": md.get("pay_to_submit"), "kyc": md.get("kyc"),
                                "verdict": md.get("verdict", ""), "url": md.get("url", ""),
                                "text": md.get("text", "")})
        results.sort(key=lambda r: -r["score"])
        return {"found": bool(results), "connected": True, "query": q,
                "index": PINECONE_INDEX, "model": PINECONE_MODEL,
                "via": "Sprites connector Pinecone (embed + vector query via gateway, key off-Sprite)",
                "results": results[:max(1, min(int(top_k), 10))]}
    except Exception as e:
        return {"found": False, "connected": True, "error": str(e)[:300],
                "answer": "Semantic search failed honestly — see error, nothing faked."}

def pinecone_status():
    """Pinecone partner connector status, proven live through the gateway:
    index list + describe + vector stats. Semantic search is claimed only
    when the bountyradar index exists, is Ready, and holds vectors."""
    base = pinecone_gateway_url()
    if not base:
        return {"connected": False, "provider": "pinecone",
                "note": "Pinecone connector not connected yet — connect it in the Fly dashboard to enable semantic memory over programs and digests."}
    status, d = _pinecone_api("GET", "/indexes")
    if status != 200:
        return {"connected": True, "provider": "pinecone", "error": str(d)[:200],
                "note": "connector present but index list failed — reported honestly, not faked"}
    indexes = [i.get("name") for i in d.get("indexes", [])] if isinstance(d, dict) else []
    out = {"connected": True, "provider": "pinecone", "indexes": indexes,
           "index": PINECONE_INDEX, "model": PINECONE_MODEL,
           "api_key_on_sprite": False,
           "last_indexing": load_json(PINECONE_STATE, {})}
    if PINECONE_INDEX in indexes:
        s2, desc = _pinecone_api("GET", f"/indexes/{PINECONE_INDEX}")
        if s2 == 200:
            out["index_ready"] = bool((desc.get("status") or {}).get("ready"))
            out["dimension"] = desc.get("dimension")
            out["metric"] = desc.get("metric")
        s3, stats = _pinecone_api("POST", f"/indexes/{PINECONE_INDEX}/describe_index_stats", {})
        if s3 == 200:
            out["total_vectors"] = stats.get("totalVectorCount")
            out["namespaces"] = {k: v.get("vectorCount") for k, v in
                                 (stats.get("namespaces") or {}).items()}
        out["semantic_search"] = bool(out.get("index_ready") and out.get("total_vectors"))
        out["note"] = ("semantic memory live: programs + digests embedded via gateway; "
                       "try /semantic?q=free%20solidity%20bounty%20no%20kyc"
                       if out["semantic_search"] else
                       "index exists; semantic search activates once vectors are indexed")
    else:
        out["semantic_search"] = False
        out["note"] = "gateway live; bountyradar index is created on the next scan"
    return out


def transcribe(audio_bytes, content_type="audio/webm"):
    """Speech-to-text via the Deepgram Sprites connector (two-way voice:
    judge speaks, agent answers from scan data). Honest when not connected.
    Returns (text, info)."""
    base = deepgram_gateway_url()
    if not base:
        return None, {"connected": False, "note": "Deepgram connector not connected yet."}
    if not audio_bytes or len(audio_bytes) > 2_000_000:
        return None, {"connected": True, "error": "audio empty or over 2MB cap"}
    url = base + "/v1/listen?model=nova-3&smart_format=true"
    req = urllib.request.Request(url, data=audio_bytes,
                                 headers={"Content-Type": content_type or "audio/webm"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            d = json.loads(r.read().decode(errors="replace"))
        alt = d["results"]["channels"][0]["alternatives"][0]
        return (alt.get("transcript") or "").strip(), {"connected": True, "confidence": alt.get("confidence")}
    except Exception as e:
        return None, {"connected": True, "error": str(e)[:200]}

if __name__ == "__main__":
    # At the END of the file on purpose: run() uses defs below the old
    # mid-file position (watchlist, Pinecone indexing) — as a script those
    # must already be loaded or the automation hits NameError.
    if "--demo" in sys.argv:
        os.environ["BOUNTYRADAR_BOX_ARCHIVE"] = "0"
        os.environ["BOUNTYRADAR_PINECONE_INDEXING"] = "0"
        r = run(programs=DEMO)
    else:
        r = run()
    print(r["digest"])
    print(f"[checked={r['checked']} qualified={r['qualified']} new={r['new']} connector={r['connector']}]", file=sys.stderr)
