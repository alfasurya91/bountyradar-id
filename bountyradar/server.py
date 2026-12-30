#!/usr/bin/env python3
"""Dashboard server for the Sprite. Stdlib only, threaded.

GET /         dashboard: hero numbers, digest, run history, ask-the-agent box
GET /run      rescan (cached: max 1 real scan per 10 minutes, protects credits)
GET /ask?q=   Q&A over scan data via Sprites connector (rate-limited)
GET /evidence machine-checkable proof: connectors (OpenRouter+Box), last run, digest hash, no keys on Sprite
GET /box-archive live read-back of digest-latest.md straight from Box via connector
GET /healthz  ok
"""
import html, json, os, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs
import agent
from agent import run, ask, load_json, DIGEST, STATS, HISTORY, BOX_STATE

_lock = threading.Lock()
_last_scan = 0.0
_ask_hits = []  # timestamps, global cap protects connector credits
_box_cache = [0.0, None]
SCAN_CACHE_S = 600
ASK_PER_HOUR = 30

CSS = """
*{box-sizing:border-box}body{margin:0;font-family:Georgia,'Times New Roman',serif;background:#17100d;color:#f3e9d2}
.knit{background:repeating-linear-gradient(45deg,#7a1f1f 0 14px,#8f2a1d 14px 28px,#14532d 28px 42px,#7a1f1f 42px 56px);
 border-bottom:6px dashed #f3e9d2;padding:1.6rem 1rem 1.2rem;text-align:center}
.knit h1{margin:0;font-size:2.2rem;letter-spacing:.02em;text-shadow:2px 2px 0 #000}
.knit p{margin:.4rem auto 0;max-width:640px;font-style:italic}
.lights{font-size:1.1rem;letter-spacing:.6rem}
main{max-width:820px;margin:0 auto;padding:1.2rem 1rem 3rem}
.hero{display:flex;gap:1rem;flex-wrap:wrap;margin:1rem 0}
.stat{flex:1;min-width:150px;background:#241812;border:2px dashed #b45309;border-radius:10px;padding:1rem;text-align:center;position:relative}
.stat b{display:block;font-size:2.4rem;line-height:1}
.stat span{font-size:.85rem;text-transform:uppercase;letter-spacing:.08em}
.stamp{position:absolute;top:.4rem;right:.4rem;transform:rotate(12deg);border:3px solid #dc2626;color:#f87171;
 font-family:monospace;font-weight:bold;padding:.1rem .4rem;border-radius:4px;font-size:.8rem}
pre{white-space:pre-wrap;background:#0f0a08;border:1px solid #44403c;padding:1rem;border-radius:8px;font-size:.9rem}
table{width:100%;border-collapse:collapse;font-size:.9rem}td,th{border-bottom:1px solid #44403c;padding:.35rem .5rem;text-align:left}
.ask{background:#241812;border:2px dashed #14532d;border-radius:10px;padding:1rem;margin:1rem 0}
.ask input{width:72%;padding:.6rem;border-radius:6px;border:1px solid #78716c;background:#0f0a08;color:#f3e9d2;font-size:1rem}
.ask button,.btn{padding:.6rem 1rem;border-radius:6px;border:0;background:#b45309;color:#fff;font-weight:bold;cursor:pointer;text-decoration:none;display:inline-block}
#ans{margin-top:.8rem;white-space:pre-wrap}
small{color:#d6c9a8}a{color:#fbbf24}
"""

def page():
    stats = load_json(STATS, {})
    hist = load_json(HISTORY, [])[-10:][::-1]
    try:
        with open(DIGEST) as f: digest = f.read()
    except Exception:
        digest = "Belum ada digest. Klik Scan sekarang."
    checked = stats.get("checked", "?"); pay = stats.get("pay_to_submit", "?")
    new = stats.get("new", "?"); ts = stats.get("ts", "belum pernah")
    pct = f"{100*pay/checked:.1f}%" if isinstance(pay, int) and isinstance(checked, int) and checked else ""
    box = load_json(BOX_STATE, {})
    if box.get("ok"):
        box_panel = f"""<div class=ask><h2>📦 Arsip Box (via Sprites connector)</h2>
<p><small>Setiap digest diarsipkan ke folder Box <b>{html.escape(str(box.get('folder','')))}</b> sebagai
<b>{html.escape(str(box.get('file_name','')))}</b> + <b>digest-latest.md</b>, lalu dibaca balik dari Box dan
hash-nya dicocokkan. Token Box tidak masuk Sprite — gateway yang memasang kredensial OAuth.</small></p>
<p>Arsip terakhir: {html.escape(str(box.get('archived_at','-')))} · ukuran {box.get('size','?')} byte ·
read-back cocok dengan digest: <b>{'ya' if box.get('readback_matches_digest') else 'tidak'}</b>
(sha256 {html.escape(str(box.get('readback_sha256','-')))})<br>
<small>Read-back dari Box: "{html.escape(str(box.get('readback_first_line','')))}"</small></p>
<p><a class=btn href=/box-archive>Baca digest-latest.md langsung dari Box</a></p></div>"""
    else:
        box_panel = f"""<div class=ask><h2>📦 Arsip Box</h2>
<p><small>Belum terarsip: {html.escape(str(box.get('error','menunggu run pertama sesudah Box connected')))}</small></p></div>"""
    rows = "".join(f"<tr><td>{html.escape(str(h.get('ts','')))}</td><td>{h.get('checked','?')}</td>"
                   f"<td>{h.get('pay_to_submit','?')}</td><td>{h.get('qualified','?')}</td>"
                   f"<td>{h.get('new','?')}</td><td>{'connector' if h.get('connector') else 'template'}</td></tr>"
                   for h in hist) or "<tr><td colspan=6>belum ada riwayat</td></tr>"
    return f"""<!doctype html><html lang=id><meta charset=utf-8>
<meta name=viewport content="width=device-width,initial-scale=1"><title>BountyRadar ID</title><style>{CSS}</style>
<div class=knit><div class=lights>🔴🟡🟢🔴🟡🟢🔴🟡🟢</div>
<h1>🧶 BountyRadar ID</h1>
<p><b>EN:</b> A personal agent on a Fly Sprite for one Indonesian bug-bounty hunter with no capital. It scans every 3 hours, rejects every pay-to-submit program, archives each digest to Box, and answers questions below — in English or Indonesian.</p><p>Personal agent di Fly Sprite buat satu bug bounty hunter Indonesia tanpa modal.
Scan Immunefi + Sherlock tiap 3 jam, tolak semua yang pay-to-submit, ringkasan Bahasa Indonesia via Sprites connector OpenRouter, arsip digest harian ke Box via Sprites connector Box.</p></div>
<main>
<div class=hero>
<div class=stat><b>{checked}</b><span>program dicek</span></div>
<div class=stat><div class=stamp>DITOLAK: BAYAR DULU</div><b>{pay}</b><span>pay-to-submit ({pct})</span></div>
<div class=stat><b>{new}</b><span>target baru lolos</span></div>
</div>
<p><small>Run terakhir: {html.escape(str(ts))} · scan otomatis tiap 3 jam · ringkasan: {html.escape(str(stats.get('connector_how','-')))}</small></p>
<div class=ask><h2>🎅 Tanya agent-nya</h2>
<p><small>Contoh: "Berapa program yang harus bayar untuk submit?" — dijawab dari data scan via Sprites connector OpenRouter, kunci API tidak masuk Sprite.</small></p>
<input id=q placeholder="Tanya soal hasil scan..."> <button onclick=ask()>Tanya</button>
<div id=ans></div></div>
<div class=ask><h2>🔎 Check a program / Cek program</h2>
<p><small>Type a name from the last scan — the agent shows its verdict and why. It only judges what it actually scanned.</small></p>
<input id=cq placeholder="e.g. a program name..."> <button onclick=check()>Check</button>
<div id=cans></div></div>
<div class=ask><h2>🎯 Match my constraints</h2>
<p><small>Try <b>free</b>, <b>no-kyc</b>, <b>fresh</b>, <b>big</b> — or a program name. Rejected ones stay visible with the reason: that is the point.</small></p>
<input id=mq placeholder="free no-kyc" value="free no-kyc"> <button onclick=match()>Match</button>
<div id=mans></div></div>
{box_panel}
<h2>Digest terakhir</h2><pre>{html.escape(digest)}</pre>
<p><a class=btn href=/run>Scan sekarang</a> <small>(hasil di-cache 10 menit, melindungi kredit connector)</small></p>
<h2>Riwayat run (living evidence)</h2>
<table><tr><th>Waktu</th><th>Dicek</th><th>Pay-to-submit</th><th>Lolos</th><th>Baru</th><th>Ringkasan</th></tr>{rows}</table>
<p><small>Bukti yang bisa dicek sendiri: <a href=/evidence>/evidence</a> · <a href=/healthz>/healthz</a> ·
repo <a href=https://github.com/alfasurya91/bountyradar-id>github.com/alfasurya91/bountyradar-id</a>.
Entry/bounty bukan uang.</small></p>
</main>
<script>
async function ask(){{const q=document.getElementById('q').value.trim();if(!q)return;
const a=document.getElementById('ans');a.textContent='Agent mikir...';
try{{const r=await fetch('/ask?q='+encodeURIComponent(q));const d=await r.json();
a.textContent=d.answer+'\\n\\n— via '+d.via;}}catch(e){{a.textContent='Gagal: '+e;}}}}
document.getElementById('q').addEventListener('keydown',e=>{{if(e.key==='Enter')ask();}});
async function check(){{const q=document.getElementById('cq').value.trim();if(!q)return;
const a=document.getElementById('cans');a.textContent='Checking last scan...';
try{{const r=await fetch('/check?q='+encodeURIComponent(q));const d=await r.json();
a.textContent=d.found?d.results.map(x=>x.stamp+' — '+x.name+' ('+x.venue+') max $'+x.max_bounty+' launch '+(x.launch||'?')+' verdict: '+x.verdict).join('\n'):d.answer;}}catch(e){{a.textContent='Gagal: '+e;}}}}
async function match(){{const q=document.getElementById('mq').value.trim();if(!q)return;
const a=document.getElementById('mans');a.textContent='Matching...';
try{{const r=await fetch('/match?skills='+encodeURIComponent(q));const d=await r.json();
a.textContent=d.results.length?d.results.map(x=>x.name+' ('+x.venue+') max $'+x.max_bounty+' matched '+x.matched.join(',')+' — '+x.verdict).join('\n'):'No scanned program mentions those skills.';}}catch(e){{a.textContent='Gagal: '+e;}}}}
</script></html>"""

def evidence():
    stats = load_json(STATS, {})
    env_names = sorted(k for k in os.environ if any(s in k.upper() for s in ("KEY", "TOKEN", "SECRET", "PASSWORD")))
    return {
        "agent": "BountyRadar ID",
        "sprite": os.environ.get("SPRITE_NAME", "bountyradar"),
        "connector": {"provider": "openrouter", "via": "Sprites connector gateway",
                      "gateway_configured": bool(agent.gateway_url()),
                      "api_key_on_sprite": False,
                      "note": "gateway attaches the credential; no Authorization header from this code"},
        "box_connector": {"provider": "box", "via": "Sprites connector gateway",
                          "gateway_configured": bool(agent.box_gateway_url()),
                          "oauth_token_on_sprite": False,
                          "archive": load_json(BOX_STATE, {}),
                          "note": "daily digest archived to Box folder, read back and hash-verified"},
        "deepgram_connector": {"provider": "deepgram", "via": "Sprites connector gateway",
                          "gateway_configured": bool(agent.deepgram_gateway_url()),
                          "api_key_on_sprite": False,
                          "note": "voice brief at /voice: Deepgram TTS (aura-2-thalia-en) via gateway, cached per scan so repeat clicks do not re-bill"},
        "secret_env_vars_on_sprite": env_names,
        "last_run": stats,
        "runs_recorded": len(load_json(HISTORY, [])),
        "scan_schedule": "every 3 hours (Sprite automation) + cached manual /run",
        "verify": ["curl /healthz", "curl /evidence", "curl /box-archive", "curl '/check?q=<program>'", "curl '/match?skills=solidity'", "open / and ask the agent a question in English or Indonesian"],
    }

class H(BaseHTTPRequestHandler):
    def _send(self, body, code=200, ctype="text/html; charset=utf-8"):
        if isinstance(body, str): body = body.encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        global _last_scan
        u = urlparse(self.path)
        if u.path == "/healthz":
            self._send(b"ok", ctype="text/plain")
        elif u.path == "/box-archive":
            now = time.time()
            with _lock:
                fresh = _box_cache[1] is not None and now - _box_cache[0] < 60
                cached = _box_cache[1]
            if fresh:
                self._send(cached, ctype="text/plain; charset=utf-8")
            else:
                back, state = agent.box_readback()
                if back is None:
                    self._send(f"Arsip Box belum tersedia: {state}", 503, "text/plain; charset=utf-8")
                else:
                    body = (f"(read-back langsung dari Box via Sprites connector, file digest-latest.md, "
                            f"arsip {state.get('archived_at','?')})\n\n{back}")
                    with _lock:
                        _box_cache[0], _box_cache[1] = now, body
                    self._send(body, ctype="text/plain; charset=utf-8")
        elif u.path == "/evidence":
            self._send(json.dumps(evidence(), indent=1, ensure_ascii=False), ctype="application/json")
        elif u.path == "/check":
            q = (parse_qs(u.query).get("q") or [""])[0]
            self._send(json.dumps(agent.check_program(q), ensure_ascii=False), ctype="application/json")
        elif u.path == "/match":
            q = (parse_qs(u.query).get("skills") or [""])[0]
            self._send(json.dumps(agent.match_skills(q), ensure_ascii=False), ctype="application/json")
        elif u.path == "/voice":
            audio, info = agent.voice_brief()
            if audio:
                self._send(audio, ctype="audio/mpeg")
            else:
                self._send(json.dumps(info, ensure_ascii=False), 503, "application/json")
        elif u.path == "/ask":
            q = (parse_qs(u.query).get("q") or [""])[0].strip()
            now = time.time()
            with _lock:
                _ask_hits[:] = [t for t in _ask_hits if now - t < 3600]
                limited = len(_ask_hits) >= ASK_PER_HOUR
                if not limited and q: _ask_hits.append(now)
            if not q:
                self._send(json.dumps({"answer": "Tulis pertanyaannya dulu.", "via": "-"}), 400, "application/json")
            elif limited:
                self._send(json.dumps({"answer": "Batas tanya per jam tercapai, coba lagi nanti. Ini melindungi kredit connector.",
                                       "via": "rate-limit"}), 429, "application/json")
            else:
                self._send(json.dumps(ask(q), ensure_ascii=False), ctype="application/json")
        elif u.path == "/run":
            now = time.time()
            with _lock:
                cached = now - _last_scan < SCAN_CACHE_S
                if not cached: _last_scan = now
            if cached:
                try:
                    with open(DIGEST) as f: text = f.read()
                except Exception:
                    text = "Belum ada digest."
                self._send(f"(cache, scan terakhir <10 menit lalu — kredit connector dilindungi)\n\n{text}",
                           ctype="text/plain; charset=utf-8")
            else:
                r = run()
                self._send(r["digest"], ctype="text/plain; charset=utf-8")
        else:
            self._send(page())
    def log_message(self, *a): pass

if __name__ == "__main__":
    port = int(os.environ.get("PORT", "8080"))
    print(f"BountyRadar ID di :{port}")
    ThreadingHTTPServer(("0.0.0.0", port), H).serve_forever()
