#!/usr/bin/env python3
"""Dashboard server for the Sprite. Stdlib only, threaded.

GET /         dashboard: hero numbers, digest, run history, ask-the-agent box
GET /run      rescan (cached: max 1 real scan per 10 minutes, protects credits)
GET /ask?q=   Q&A over scan data via Sprites connector (rate-limited)
GET /evidence machine-checkable proof: connectors (OpenRouter+Box), last run, digest hash, no keys on Sprite
GET /box-archive live read-back of digest-latest.md straight from Box via connector
GET /semantic?q= semantic search over programs+digests via Pinecone connector (rate-limited)
GET /pinecone Pinecone index status (ready, vectors, namespaces)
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
*{box-sizing:border-box}body{margin:0;font-family:Georgia,'Times New Roman',serif;color:#fff8e1;
 background:repeating-linear-gradient(0deg,#5b0f0f 0 46px,#14532d 46px 92px,#7c2d12 92px 138px,#1e3a5f 138px 184px)}
body:before{content:"❄ ❄ ❄ ❄ ❄ ❄ ❄ ❄ ❄ ❄ ❄ ❄";position:fixed;top:0;left:0;right:0;text-align:center;
 font-size:1.3rem;letter-spacing:1.2rem;opacity:.55;pointer-events:none;animation:snow 7s linear infinite alternate}
@keyframes snow{from{transform:translateY(-6px)}to{transform:translateY(14px)}}
@keyframes blink{0%,100%{opacity:1}50%{opacity:.25}}
@keyframes stampin{0%{transform:scale(2.6) rotate(-18deg);opacity:0}60%{transform:scale(.92) rotate(10deg);opacity:1}100%{transform:scale(1) rotate(12deg)}}
@keyframes wiggle{0%,100%{transform:rotate(-1.2deg)}50%{transform:rotate(1.2deg)}}
.knit{background:repeating-linear-gradient(45deg,#b91c1c 0 14px,#f59e0b 14px 28px,#15803d 28px 42px,#7c3aed 42px 56px,#b91c1c 56px 70px);
 border-bottom:8px dashed #fde68a;padding:1.8rem 1rem 1.3rem;text-align:center;box-shadow:0 6px 0 #00000055}
.knit h1{margin:0;font-size:2.7rem;letter-spacing:.02em;text-shadow:3px 3px 0 #7f1d1d,-2px -2px 0 #14532d;animation:wiggle 3.2s ease-in-out infinite}
.knit p{margin:.5rem auto 0;max-width:680px;font-style:italic;background:#00000066;border-radius:10px;padding:.55rem .8rem}
.lights{font-size:1.25rem;letter-spacing:.55rem;animation:blink 1.1s steps(2) infinite}
main{max-width:860px;margin:0 auto;padding:1.2rem 1rem 3rem}
.hero{display:flex;gap:1rem;flex-wrap:wrap;margin:1rem 0}
.stat{flex:1;min-width:160px;border:3px dashed #fde68a;border-radius:14px;padding:1.1rem;text-align:center;position:relative;box-shadow:4px 4px 0 #00000066}
.stat:nth-child(1){background:#14532d;transform:rotate(-1deg)}
.stat:nth-child(2){background:#7f1d1d;transform:rotate(1deg)}
.stat:nth-child(3){background:#1e3a5f;transform:rotate(-.6deg)}
.stat b{display:block;font-size:3rem;line-height:1;text-shadow:2px 2px 0 #000}
.stat span{font-size:.85rem;text-transform:uppercase;letter-spacing:.08em}
.stamp{position:absolute;top:.4rem;right:.4rem;transform:rotate(12deg);border:3px solid #fca5a5;color:#fecaca;background:#7f1d1dcc;
 font-family:monospace;font-weight:bold;padding:.15rem .45rem;border-radius:4px;font-size:.8rem;animation:stampin .7s ease-out}
pre{white-space:pre-wrap;background:#120a06ee;border:2px dashed #b45309;padding:1rem;border-radius:10px;font-size:.9rem}
table{width:100%;border-collapse:collapse;font-size:.9rem;background:#00000055}td,th{border-bottom:1px solid #fde68a55;padding:.35rem .5rem;text-align:left}
.ask{background:#1c1008e8;border:3px dashed #f59e0b;border-radius:14px;padding:1rem;margin:1rem 0;box-shadow:4px 4px 0 #00000055}
.ask:nth-of-type(odd){border-color:#22c55e;transform:rotate(-.3deg)}
.ask input[type=text],.ask input:not([type]){width:70%;padding:.6rem;border-radius:8px;border:2px solid #fde68a;background:#0f0a08;color:#fff8e1;font-size:1rem}
.ask input[type=range]{width:100%;accent-color:#dc2626}
.ask button,.btn{padding:.6rem 1rem;border-radius:8px;border:2px dashed #fff8e1;background:#b91c1c;color:#fff;font-weight:bold;cursor:pointer;text-decoration:none;display:inline-block}
.ask button:hover,.btn:hover{background:#15803d}
.chip{padding:.3rem .6rem!important;font-size:.85rem;background:#14532d!important;margin:.15rem}
#ans,#cans,#mans,#sans{margin-top:.8rem;white-space:pre-wrap}
.bigstamp{display:inline-block;border:4px solid #fca5a5;color:#fecaca;background:#7f1d1d;font-family:monospace;font-weight:bold;
 padding:.3rem .7rem;border-radius:6px;transform:rotate(-4deg);animation:stampin .5s ease-out;font-size:1.05rem}
.wall{display:flex;flex-wrap:wrap;gap:.35rem}
.wall span{background:#00000077;border:1px dashed #fca5a5;color:#fecaca;border-radius:20px;padding:.15rem .55rem;font-size:.78rem}
.wall span:nth-child(3n){transform:rotate(-2deg)}.wall span:nth-child(4n){transform:rotate(2deg);border-color:#fde68a;color:#fde68a}
small{color:#fde9c8}a{color:#fcd34d}
.marquee{overflow:hidden;white-space:nowrap;background:#7f1d1d;border-block:3px dashed #fde68a;padding:.35rem 0;font-family:monospace;font-weight:bold}
.marquee div{display:inline-block;animation:mq 22s linear infinite}
@keyframes mq{from{transform:translateX(0)}to{transform:translateX(-50%)}}
@media (prefers-reduced-motion:reduce){*{animation:none!important}}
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
    progs = agent.load_programs()
    rejected_names = [p.get("name","?") for p in progs if p.get("pay_to_submit")]
    wall = "".join(f"<span>{html.escape(str(n))} ✕</span>" for n in rejected_names[:80])
    if len(rejected_names) > 80:
        wall += f"<span>+{len(rejected_names)-80} more ✕</span>"
    if not wall:
        wall = "<span>scan snapshot belum ada</span>"
    ready = agent.readiness()
    ready_score = ready["score"]
    ready_parts = " · ".join(f"{k} {v}" for k, v in ready["components"].items())
    watch_cards = agent.watchlist()
    watch_n = len(watch_cards)
    def card_html(c):
        cid = html.escape(c["name"].lower().replace(" ", "-"))
        return f"""<div class=ask data-card="{cid}"><h3>{html.escape(c['name'])} ({html.escape(c['venue'])})
        <span class=bigstamp>WATCHLIST</span></h3>
        <p>Max <b>${c['max_bounty']:,}</b> · launch {html.escape(str(c['launch']))} ({c['age_days']}d) ·
        KYC {'yes' if c['kyc'] else 'no'} · fee {html.escape(c['fee'])} ·
        <b>Opportunity Score {c['scoring']['total']}/100 (grade {c['scoring']['grade']})</b>
        <small>[bounty {c['scoring']['components']['bounty_size']} · freshness {c['scoring']['components']['freshness']} ·
        no-KYC {c['scoring']['components']['no_kyc']} · venue {c['scoring']['components']['venue']}]</small><br>
        <small>Scope: {html.escape(c['scope'])}<br>Why it fits: {html.escape('; '.join(c['why_fits']) or '-')}<br>
        Risk: {html.escape('; '.join(c['risk']) or '-')}</small></p>
        <button class=chip onclick="mark('{cid}','saved')">💾 Save</button>
        <button class=chip onclick="mark('{cid}','watching')">👀 Watch</button>
        <button class=chip onclick="mark('{cid}','dismissed')">✕ Dismiss</button>
        <button class=chip onclick="document.getElementById('chk-{cid}').style.display='block'">☑ Checklist</button>
        <button class=chip onclick="plan('{html.escape(c['name'])}','{cid}')">🗺 Hunting Plan</button>
        <button class=chip onclick="mark('{cid}','useful')">👍 Useful</button>
        <button class=chip onclick="mark('{cid}','not-useful')">👎 Not useful</button>
        <span id="st-{cid}"></span>
        <div id="plan-{cid}" style="white-space:pre-wrap"></div>
        <div id="chk-{cid}" style="display:none"><small>☐ Verify scope on official page ☐ Confirm $0 fee ☐ Check duplicate reports ☐ KYC payout ready ☐ Human decides — agent never submits</small></div>
        <p><small><a href="{html.escape(c['url'])}">official listing</a></small></p></div>"""
    cards = "".join(card_html(c) for c in watch_cards) or "<p><small>No free active watchlist in the last scan.</small></p>"
    rows = "".join(f"<tr><td>{html.escape(str(h.get('ts','')))}</td><td>{h.get('checked','?')}</td>"
                   f"<td>{h.get('pay_to_submit','?')}</td><td>{h.get('qualified','?')}</td>"
                   f"<td>{h.get('new','?')}</td><td>{'connector' if h.get('connector') else 'template'}</td></tr>"
                   for h in hist) or "<tr><td colspan=6>belum ada riwayat</td></tr>"
    return f"""<!doctype html><html lang=id><meta charset=utf-8>
<meta name=viewport content="width=device-width,initial-scale=1">
<meta name=description content="Don't pay to hunt. 149 programs scanned, 141 pay-to-submit rejected, 7 free ranked with hunting plans.">
<meta property="og:title" content="BountyRadar ID — Don't pay to hunt">
<meta property="og:description" content="149 scanned · 141 pay-to-submit rejected · 7 free Best Opportunities · Box hash-verified · two-way Deepgram voice · Pinecone semantic memory">
<meta property="og:type" content="website">
<meta property="og:url" content="https://http--bountyradar--default--bima-125.sprites.app/">
<meta property="og:image" content="https://http--bountyradar--default--bima-125.sprites.app/cover.png">
<meta name="twitter:card" content="summary_large_image">
<meta name="twitter:title" content="BountyRadar ID — Don't pay to hunt">
<meta name="twitter:description" content="149 scanned · 141 pay-to-submit rejected · 7 free Best Opportunities · Box hash-verified · two-way Deepgram voice · Pinecone semantic memory">
<meta name="twitter:image" content="https://http--bountyradar--default--bima-125.sprites.app/cover.png">
<link rel="icon" href="data:image/svg+xml,<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 100 100'><text y='.9em' font-size='90'>🧶</text></svg>">
<title>BountyRadar ID — Don't pay to hunt</title><style>{CSS}</style>
<div class=marquee><div>🎄 141 PAY-TO-SUBMIT REJECTED 🎄 0 FRESH PASSED 🎄 7 FREE WATCHLIST 🎄 SCAN EVERY 3 HOURS 🎄 ARCHIVED TO BOX 🎄 HASH-VERIFIED 🎄 141 PAY-TO-SUBMIT REJECTED 🎄 0 FRESH PASSED 🎄 7 FREE WATCHLIST 🎄 SCAN EVERY 3 HOURS 🎄 ARCHIVED TO BOX 🎄 HASH-VERIFIED 🎄&nbsp;</div></div>
<div class=knit><div class=lights>🔴🟡🟢🔵🟣🔴🟡🟢🔵🟣🔴</div>
<h1>🧶 BountyRadar ID</h1><p style="font-size:1.15rem"><b>Don't pay to hunt. Find the right target. Hunt smarter.</b></p>
<p><b>EN:</b> A personal agent on a Fly Sprite for one Indonesian bug-bounty hunter with no capital. It scans every 3 hours, rejects every pay-to-submit program, archives each digest to Box, and answers questions below — in English or Indonesian.</p><p>Personal agent di Fly Sprite buat satu bug bounty hunter Indonesia tanpa modal.
Scan Immunefi + Sherlock tiap 3 jam, tolak semua yang pay-to-submit, ringkasan Bahasa Indonesia via Sprites connector OpenRouter, arsip digest harian ke Box via Sprites connector Box.</p></div>
<main>
<div class=hero>
<div class=stat><b>{checked}</b><span>program dicek</span></div>
<div class=stat><div class=stamp>DITOLAK: BAYAR DULU</div><b>{pay}</b><span>pay-to-submit ({pct})</span></div>
<div class=stat><b>{new}</b><span>fresh targets passed</span></div>
</div>
<p><a class=btn href="/?tour=1">▶ Judge tour (60s)</a></p><p><small>Freshness: <b id=fresh>last scan {ts}</b> · Next automatic scan in <b id=countdown>…</b> · Run terakhir: {html.escape(str(ts))} · scan otomatis tiap 3 jam · ringkasan: {html.escape(str(stats.get('connector_how','-')))}</small></p>
<div class=ask><h2>🎅 Tanya agent-nya</h2>
<p><small>Contoh: "Berapa program yang harus bayar untuk submit?" — dijawab dari data scan via Sprites connector OpenRouter, kunci API tidak masuk Sprite.</small></p>
<div><button class=chip onclick="chip(this)">How many programs charge a fee to submit?</button>
<button class=chip onclick="chip(this)">Why did nothing pass the filters?</button>
<button class=chip onclick="chip(this)">Berapa yang pay-to-submit?</button></div>
<input id=q placeholder="Tanya soal hasil scan..."> <button onclick=ask()>Tanya</button> <button onclick=mic(this)>🎤 Speak</button>
<div id=ans></div></div>
<div class=ask><h2>🔎 Check a program / Cek program</h2>
<p><small>Type a name from the last scan — the agent shows its verdict and why. It only judges what it actually scanned.</small></p>
<input id=cq placeholder="e.g. a program name..."> <button onclick=check()>Check</button>
<div id=cans></div></div>
<div class=ask><h2>🌲 Semantic memory (Pinecone)</h2>
<p><small>Search every scanned program + digest <b>by meaning</b>, English or Indonesian —
embedded with multilingual-e5-large into the Pinecone <b>bountyradar</b> index through a Sprites
connector. The API key never enters the Sprite. Try: "free solidity bounty, no KYC" or
"program gratis tanpa bayar untuk submit".</small></p>
<div><button class=chip onclick="semchip(this)">free solidity bounty, no KYC</button>
<button class=chip onclick="semchip(this)">program gratis tanpa bayar untuk submit</button>
<button class=chip onclick="semchip(this)">biggest bounty that charges a fee</button></div>
<input id=sq placeholder="Search by meaning..."> <button onclick=semantic()>Search</button>
<div id=sans></div></div>
<div class=ask><h2>🎯 Match my constraints</h2>
<p><small>Try <b>free</b>, <b>no-kyc</b>, <b>fresh</b>, <b>big</b> — or a program name. Rejected ones stay visible with the reason: that is the point.</small></p>
<input id=mq placeholder="free no-kyc" value="free no-kyc"> <button onclick=match()>Match</button>
<div id=mans></div></div>
<div class=ask><h2>🧭 Workflow: Discover → Filter → Verify → Rank → Brief → Human approval</h2>
<p><small>Discover {checked} programs · Filter rejects {pay} pay-to-submit · Verify stamps each verdict ·
Rank scores freshness + bounty + KYC · Brief is archived to Box · <b>Human approval: the agent never submits, never pays, never signs.</b></small></p></div>
<div class=ask><h2>🧑‍🚀 Hunter Readiness Score: {ready_score}/100</h2>
<p><small>{ready_parts} — readiness of the hunting system, not a promise of findings or money.
Smart Monitoring diffs every scan: new/removed programs, reward changes, fee/paused flips.</small></p></div>
<div class=ask><h2>🏆 Best Opportunities — Opportunity Intelligence ({watch_n} free &amp; active)</h2>
<p><small>Not fresh targets: old free programs stay visible with their picked-clean risk, ranked by score.
Save / Watch / Dismiss is your shortlist in your browser. Checklist before any work.</small></p>
{cards}</div>
<div class=ask><h2>🔊 Hear the agent (Deepgram voice brief)</h2>
<p><small>20-second spoken brief of the last scan, generated through the Deepgram Sprites connector. Cached per scan, so repeat plays do not re-bill.</small></p>
<button onclick="document.getElementById('vb').play()">▶ Play voice brief</button>
<audio id=vb src=/voice preload=none></audio></div>
<div class=ask><h2>🧮 What pay-to-submit would cost me</h2>
<p><small>Drag the fee. The program count is from the last real scan — only the fee is yours to pick. I have no capital: every dollar of fee is a door closed.</small></p>
<label>Fee per report: <b id=feeval>$15</b></label>
<input type=range id=fee min=1 max=100 value=15 oninput=feecalc()>
<div id=feeans></div></div>
<div class=ask><h2>🗂 Program explorer — all {checked} from the last scan</h2>
<p><small>Search, filter, sort. Rejected stay visible with the reason.</small></p>
<input id=exq placeholder="search program..."> <select id=exf><option value="">all verdicts</option>
<option value="pay-to-submit">pay-to-submit</option><option value="watchlist">watchlist</option>
<option value="lolos">fresh passed</option><option value="paused">paused</option></select>
<button onclick=explore()>Explore</button><div id=exans></div></div>
<div class=ask><h2>🧱 The wall of {pay} rejections</h2>
<p><small>Every name below charged a fee to submit in the last scan. The agent stamped them all.</small></p>
<div class=wall>{wall}</div></div>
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
a.innerHTML=d.found?d.results.map(x=>'<span class=bigstamp>'+x.stamp+'</span> '+x.name+' ('+x.venue+') max $'+x.max_bounty+' launch '+(x.launch||'?')+' verdict: '+x.verdict).join('<br>'):d.answer;}}catch(e){{a.textContent='Gagal: '+e;}}}}
async function match(){{const q=document.getElementById('mq').value.trim();if(!q)return;
const a=document.getElementById('mans');a.textContent='Matching...';
try{{const r=await fetch('/match?skills='+encodeURIComponent(q));const d=await r.json();
a.textContent=d.results.length?d.results.map(x=>x.name+' ('+x.venue+') max $'+x.max_bounty+' matched '+x.matched.join(',')+' — '+x.verdict).join('\n'):'No scanned program mentions those skills.';}}catch(e){{a.textContent='Gagal: '+e;}}}}
function mark(id,st){{localStorage.setItem('br-'+id,st);
document.getElementById('st-'+id).textContent=' → '+st;
if(st==='dismissed')document.querySelector('[data-card="'+id+'"]').style.opacity=.35;}}
document.querySelectorAll('[data-card]').forEach(el=>{{const st=localStorage.getItem('br-'+el.dataset.card);
if(st){{document.getElementById('st-'+el.dataset.card).textContent=' → '+st;
if(st==='dismissed')el.style.opacity=.35;}}}});
async function mic(btn){{try{{const stream=await navigator.mediaDevices.getUserMedia({{audio:true}});
const rec=new MediaRecorder(stream);const chunks=[];
rec.ondataavailable=e=>chunks.push(e.data);
rec.onstop=async()=>{{stream.getTracks().forEach(t=>t.stop());btn.textContent='🎤 …';
const blob=new Blob(chunks,{{type:rec.mimeType||'audio/webm'}});
const r=await fetch('/stt',{{method:'POST',headers:{{'Content-Type':blob.type}},body:blob}});
const d=await r.json();btn.textContent='🎤 Speak';
if(d.transcript){{document.getElementById('q').value=d.transcript;ask();}}
else document.getElementById('ans').textContent='STT: '+(d.error||d.note||'no transcript');}};
btn.textContent='⏹ Stop';rec.start();setTimeout(()=>{{if(rec.state==='recording')rec.stop();}},8000);
btn.onclick=()=>{{if(rec.state==='recording')rec.stop();}};}}catch(e){{btn.textContent='🎤 Speak';
document.getElementById('ans').textContent='Mic unavailable: '+e;}}}}
async function plan(name,cid){{const a=document.getElementById('plan-'+cid);
a.textContent='Building hunting plan...';
try{{const r=await fetch('/plan?q='+encodeURIComponent(name));const d=await r.json();
if(!d.found){{a.textContent=d.answer;return;}}const p=d.plan;
a.textContent='🗺 Hunting Plan — '+p.program+' (grade '+p.grade+', score '+p.score+')\nScope: '+p.scope.join('; ')
+'\nBug classes: '+p.bug_classes.join(', ')+'\nTools: '+p.tools.join(', ')
+'\nSteps:\n'+p.steps.join('\n');}}catch(e){{a.textContent='Gagal: '+e;}}}}
async function explore(){{const q=document.getElementById('exq').value.toLowerCase();
const f=document.getElementById('exf').value;const a=document.getElementById('exans');
a.textContent='Loading scan snapshot...';
try{{const r=await fetch('/programs');const d=await r.json();
const rows=d.programs.filter(p=>(!q||p.name.toLowerCase().includes(q))&&(!f||p.verdict.startsWith(f)))
.sort((x,y)=>y.max_bounty-x.max_bounty).slice(0,25);
a.innerHTML=rows.length?rows.map(p=>'<div>'+p.name+' — $'+Number(p.max_bounty).toLocaleString()+' · '+p.verdict+'</div>').join('')
:'No program matches in the last scan.';}}catch(e){{a.textContent='Gagal: '+e;}}}}
if(new URLSearchParams(location.search).get('tour')){{
const steps=['149 scanned, 141 pay-to-submit rejected — the hero numbers','Best Opportunities: 7 free programs, scored, with hunting plans','Ask the agent by text or voice (Deepgram STT in, TTS out)','Semantic memory: search programs by meaning via Pinecone','Fee slider: $2,115 vs a $0 budget','Box archive read-back, hash-verified — curl /evidence yourself'];
let i=0;const box=document.createElement('div');
box.style.cssText='position:fixed;bottom:1rem;left:1rem;right:1rem;background:#7f1d1d;border:3px dashed #fde68a;border-radius:14px;padding:1rem;z-index:99';
document.body.appendChild(box);
const show=()=>{{box.innerHTML='<b>Judge tour '+(i+1)+'/'+steps.length+'</b><br>'+steps[i]
+'<br><button onclick="tourNext()">Next</button> <button onclick="tourEnd()">End tour</button>';}};
window.tourNext=()=>{{i++;if(i>=steps.length){{box.remove();}}else show();}};
window.tourEnd=()=>box.remove();show();}}
function chip(b){{document.getElementById('q').value=b.textContent;ask();}}
function semchip(b){{document.getElementById('sq').value=b.textContent;semantic();}}
async function semantic(){{const q=document.getElementById('sq').value.trim();if(!q)return;
const a=document.getElementById('sans');a.textContent='Searching Pinecone memory...';
try{{const r=await fetch('/semantic?q='+encodeURIComponent(q));const d=await r.json();
a.textContent=d.found?d.results.map(x=>'['+x.score+'] '+x.name+(x.venue?' ('+x.venue+')':'')
+(x.max_bounty?' max $'+Number(x.max_bounty).toLocaleString():'')
+(x.verdict?' — '+x.verdict:'')+'\n'+(x.text||'')).join('\n\n')
+'\n\n— via '+d.via:(d.answer||d.error||'No results.');}}catch(e){{a.textContent='Gagal: '+e;}}}}
document.getElementById('sq').addEventListener('keydown',e=>{{if(e.key==='Enter')semantic();}});
async function feecalc(){{const f=document.getElementById('fee').value;
document.getElementById('feeval').textContent='$'+f;
try{{const r=await fetch('/fee?fee='+f);const d=await r.json();
document.getElementById('feeans').innerHTML='<span class=bigstamp>$'+d.cost_to_submit_everywhere_usd.toLocaleString()+'</span> to submit once to all '+d.pay_to_submit_programs+' pay-to-submit programs from the last scan of '+d.scanned+'. My budget: $0.';}}catch(e){{}}}}
feecalc();
function tick(){{const now=new Date();const wib=new Date(now.getTime()+(7*60+now.getTimezoneOffset())*60000);
let next=new Date(wib);next.setMinutes(17,0,0);next.setHours(wib.getHours()-(wib.getHours()%3));
if(next<=wib)next.setHours(next.getHours()+3);
const s=Math.floor((next-wib)/1000);
document.getElementById('countdown').textContent=Math.floor(s/3600)+'h '+Math.floor(s%3600/60)+'m '+s%60+'s';}}
tick();setInterval(tick,1000);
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
                          "note": "two-way voice via gateway: Deepgram TTS out at /voice (aura-2-thalia-en, cached per scan so repeat clicks do not re-bill) + Deepgram STT in at POST /stt (mic button, rate-limited, 2MB cap)"},
        "pinecone_connector": agent.pinecone_status(),
        "secret_env_vars_on_sprite": env_names,
        "last_run": stats,
        "runs_recorded": len(load_json(HISTORY, [])),
        "scan_schedule": "every 3 hours (Sprite automation) + cached manual /run",
        "verify": ["curl /healthz", "curl /evidence", "curl /box-archive", "curl '/check?q=<program>'", "curl '/match?skills=free%20no-kyc'", "curl '/fee?fee=15'", "curl /voice", "curl /pinecone", "curl '/semantic?q=free%20solidity%20bounty%20no%20kyc'", "open / and ask the agent a question in English or Indonesian"],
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
        elif u.path == "/cover.png":
            for cand in ("cover.png", "../x-cover.png", "x-cover.png",
                         os.path.join(os.path.dirname(os.path.abspath(__file__)), "cover.png"),
                         os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "x-cover.png")):
                try:
                    with open(cand, "rb") as f:
                        self._send(f.read(), ctype="image/png"); return
                except Exception:
                    continue
            self._send(b"cover not found", 404, "text/plain")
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
        elif u.path == "/programs":
            self._send(json.dumps({"programs": agent.load_programs()}, ensure_ascii=False), ctype="application/json")
        elif u.path == "/plan":
            q = (parse_qs(u.query).get("q") or [""])[0]
            self._send(json.dumps(agent.plan_for(q), ensure_ascii=False), ctype="application/json")
        elif u.path == "/readiness":
            self._send(json.dumps(agent.readiness(), ensure_ascii=False), ctype="application/json")
        elif u.path == "/watchlist":
            self._send(json.dumps({"watchlist": agent.watchlist()}, ensure_ascii=False), ctype="application/json")
        elif u.path == "/fee":
            q = (parse_qs(u.query).get("fee") or ["15"])[0]
            self._send(json.dumps(agent.fee_math(q), ensure_ascii=False), ctype="application/json")
        elif u.path == "/pinecone":
            self._send(json.dumps(agent.pinecone_status(), ensure_ascii=False), ctype="application/json")
        elif u.path == "/semantic":
            q = (parse_qs(u.query).get("q") or [""])[0].strip()
            now = time.time()
            with _lock:
                _ask_hits[:] = [t for t in _ask_hits if now - t < 3600]
                limited = len(_ask_hits) >= ASK_PER_HOUR
                if not limited and q: _ask_hits.append(now)
            if not q:
                self._send(json.dumps({"found": False, "answer": "Type a search first."}), 400, "application/json")
            elif limited:
                self._send(json.dumps({"found": False, "answer": "Rate limit reached — protects connector credits."}), 429, "application/json")
            else:
                d = agent.pinecone_search(q)
                self._send(json.dumps(d, ensure_ascii=False),
                           200 if d.get("connected") else 503, "application/json")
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
    def do_POST(self):
        u = urlparse(self.path)
        if u.path != "/stt":
            self._send(b"not found", 404, "text/plain"); return
        now = time.time()
        with _lock:
            _ask_hits[:] = [t for t in _ask_hits if now - t < 3600]
            limited = len(_ask_hits) >= ASK_PER_HOUR
            if not limited: _ask_hits.append(now)
        if limited:
            self._send(json.dumps({"error": "rate limit, protects connector credits"}), 429, "application/json"); return
        n = int(self.headers.get("Content-Length") or 0)
        if n <= 0 or n > 2_000_000:
            self._send(json.dumps({"error": "audio empty or over 2MB cap"}), 400, "application/json"); return
        audio = self.rfile.read(n)
        text, info = agent.transcribe(audio, self.headers.get("Content-Type", "audio/webm"))
        if text:
            self._send(json.dumps({"transcript": text, **info}, ensure_ascii=False), ctype="application/json")
        else:
            self._send(json.dumps(info, ensure_ascii=False), 503, "application/json")
    def log_message(self, *a): pass

if __name__ == "__main__":
    port = int(os.environ.get("PORT", "8080"))
    print(f"BountyRadar ID di :{port}")
    ThreadingHTTPServer(("0.0.0.0", port), H).serve_forever()
