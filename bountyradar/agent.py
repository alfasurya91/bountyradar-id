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
"BountyRadar ID" folder, read back from Box and hash-verified. Without a connector it falls back to a local
template so the agent still works offline, and says so honestly.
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
PROGRAMS = os.environ.get("BOUNTYRADAR_PROGRAMS", "data/programs.json")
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
        status, back = _box_api("GET", f"/2.0/files/{daily['id']}/content")
        if status != 200 or not isinstance(back, str):
            raise RuntimeError(f"read-back Box gagal: HTTP {status}")
        info.update({
            "ok": True, "folder_id": folder_id,
            "file_id": daily["id"], "file_name": daily.get("name", f"digest-{day}.md"),
            "latest_file_id": latest["id"], "latest_file_name": "digest-latest.md",
            "size": daily.get("size", len(content)),
            "modified_at": daily.get("modified_at", ""),
            "readback_sha256": hashlib.sha256(back.encode()).hexdigest()[:16],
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
    _write(PROGRAMS, json.dumps([{**{k: p.get(k) for k in ("venue","slug","name","max_bounty","launch","pay_to_submit","paused","invite_only","kyc","url","scope_hint")},
                                  "verdict": qualify(p, today=today)[1]} for p in programs], indent=1, ensure_ascii=False))
    save_seen(seen | {p["slug"] for p in fresh})
    box = archive_to_box(text, now=now)
    stats = {"ts": now_s, "checked": len(programs), "pay_to_submit": pay,
             "qualified": len(fresh), "new": len(new), "rejected": rejected,
             "connector": bool(summary), "connector_how": how,
             "box_archive": box,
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

if __name__ == "__main__":
    if "--demo" in sys.argv:
        os.environ["BOUNTYRADAR_BOX_ARCHIVE"] = "0"
        r = run(programs=DEMO)
    else:
        r = run()
    print(r["digest"])
    print(f"[checked={r['checked']} qualified={r['qualified']} new={r['new']} connector={r['connector']}]", file=sys.stderr)


# --- Interactive checks for judges -----------------------------------------
def load_programs():
    return load_json(PROGRAMS, [])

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
                    "verdict": v, "stamp": "DITOLAK: BAYAR DULU" if v == "pay-to-submit" else ("LOLOS" if v == "lolos" else "DITOLAK"),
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
