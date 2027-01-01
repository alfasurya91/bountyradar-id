# BountyRadar ID 🧶 — 149 scanned, 141 pay-to-submit (94.6%), 0 fresh passed, 7 free watchlist

**Don't pay to hunt. Find the right target. Hunt smarter.** A personal agent on a Fly.io Sprite for one Indonesian hunter with no capital.

Live demo: https://http--bountyradar--default--bima-125.sprites.app/ — ask the agent, check a program, search its Pinecone semantic memory, drag the fee slider, play the voice brief. Verify it yourself: `curl …/evidence`, `curl …/box-archive`, `curl '…/semantic?q=free%20solidity%20bounty%20no%20kyc'`, `curl '…/fee?fee=15'`, `curl …/healthz`. Demo thread on X: https://x.com/deviivanaswqb/status/2138133227097542805 (cover) + https://x.com/deviivanaswqb/status/2138136072437588223 (video).

Built for Fly.io Hack-mas 2026 (Dec 26, 2026 – Jan 1, 2027). Runs on a Sprite, uses a Sprites connector.

## The problem, with exact numbers

Verified live 2026-12-30 (rescans every 3 hours): **149 programs checked, 141 pay-to-submit (94.6%), 1 paused, 0 fresh targets passed, 7 free active programs ranked on the watchlist.** That is the daily reality of a solo hunter with no capital: most "opportunities" now charge a submission fee, and the free ones get picked clean in their first days. Checking venues by hand every few hours is the job. So the agent does it — every 3 hours, on its Sprite, and stays silent when nothing qualifies.

## What it does

1. **Scans** Immunefi (149 programs, parsed from the public listing payload) and Sherlock contests (public API) — no accounts, no keys for scanning. A Sprite automation runs it every 3 hours (`17 */3 * * *` Asia/Jakarta); every run is recorded in `data/history.json` and shown on the dashboard.
2. **Hard-rejects only** pay-to-submit, paused, invite-only, and out-of-lane stacks. Age and bounty size are **score/tier factors, not hard filters**: 7 free active programs (Lido Lend, Lido, Raydium, Sei, Polygon, Immunefi, edgeX) sit on a ranked **watchlist** with picked-clean risk stated, instead of being thrown away by a 14-day rule. KYC is allowed — it is fine for a real payout. Workflow: Discover → Filter → Verify → Rank → Brief → Human approval; the agent never submits, pays, or signs.
3. **Diffs** against `data/seen.json` on the Sprite's persistent disk, so it only alerts on genuinely new targets.
4. **Scores** survivors (bounty size, freshness, KYC, venue) and writes a digest in Bahasa Indonesia.
5. **Summarizes + answers via a Sprites connector**: the digest summary and the dashboard Q&A ("Tanya agent-nya") are generated through the OpenRouter connector over the Sprites gateway. The API key never enters the Sprite — the gateway attaches the credential, this code sends no Authorization header. Without a connector it falls back to a local template and says so in the digest.
6. **Archives every digest to Box** through a second Sprites connector (Box OAuth; the token never enters the Sprite): folder `BountyRadar ID`, one file per day (`digest-YYYY-MM-DD.md`, a new Box version on every 3-hour run) plus `digest-latest.md`. After uploading, the agent **reads the file back from Box** and hash-verifies it against the digest; the dashboard shows the archive status and `GET /box-archive` serves the live read-back straight from Box.
7. **Serves** a dashboard from the Sprite (stdlib only, threaded): hero numbers with a "DITOLAK: BAYAR DULU" stamp, ask-the-agent box, digest, run history. `GET /run` rescans but is cached 10 minutes and `/ask` is rate-limited, so visitors cannot burn the connector credits.

## Verify it yourself

```bash
curl https://http--bountyradar--default--bima-125.sprites.app/healthz    # ok
curl https://http--bountyradar--default--bima-125.sprites.app/evidence   # connector, last run, digest hash, secret env vars on Sprite: []
curl "https://http--bountyradar--default--bima-125.sprites.app/ask?q=Berapa%20yang%20pay-to-submit%3F"
curl https://http--bountyradar--default--bima-125.sprites.app/box-archive   # digest-latest.md read back live from Box
curl https://http--bountyradar--default--bima-125.sprites.app/watchlist     # 7 free Best Opportunities, scored
curl "https://http--bountyradar--default--bima-125.sprites.app/semantic?q=free%20solidity%20bounty%20no%20kyc"  # Pinecone memory
curl https://http--bountyradar--default--bima-125.sprites.app/pinecone      # index ready, 155 vectors and growing every scan (149 programs + digests)
curl https://http--bountyradar--default--bima-125.sprites.app/voice -o brief.mp3  # Deepgram TTS brief
curl "https://http--bountyradar--default--bima-125.sprites.app/fee?fee=15"  # 141 x $15 = $2,115 vs a $0 budget
```

## Run it

```bash
python3 bountyradar/agent.py          # live scan -> data/digest.md
python3 bountyradar/agent.py --demo   # sample data, shows the alert path
python3 tests/test_agent.py           # 17 tests
cd bountyradar && PORT=8080 python3 server.py
```

Verified 2026-12-30: tests 17/17 pass; live scan in the Sprite checked 149 programs (141 pay-to-submit rejected, 1 paused, 0 fresh targets, 7 free watchlist) with a real connector-generated Indonesian summary; all four connectors live (OpenRouter, Box, Deepgram, Pinecone); `/ask`, `/check`, `/match`, `/semantic`, `/voice`, `/box-archive` all answered live; `/evidence` shows every `gateway_configured: true`, every `api_key_on_sprite: false`, no secret env vars.

## Connector setup (on the Sprite)

Four connectors live (OpenRouter, Box, Deepgram, Pinecone), all deny-by-default, all discovered the same way. Pinecone semantic memory is connected and live at `GET /pinecone` / `GET /semantic?q=…`:

1. Fly dashboard → your organization → **Connectors** → **Add connection** → **OpenRouter**, allow this Sprite. Repeat with **Box** (free account, OAuth "Continue with Box"), **Deepgram** (free API key pasted into the Fly form), and **Pinecone** (free Starter API key pasted into the Fly form, name prefix `bountyradar`).
2. Inside the Sprite the agent discovers each gateway itself: `sprite-env connectors find openrouter` / `box` / `deepgram` / `pinecone` → `gateway_base_url`. No env var, no key or token on disk.
3. OpenRouter calls go to `<gateway>/v1/chat/completions`; Box calls go to `<gateway>/2.0/folders/0/items`, `<gateway>/upload/files/content` (multipart, attributes before file), `<gateway>/2.0/files/FILE_ID/content` for read-back — all with no Authorization header, the gateway attaches the credential.

## Honest limits

- Immunefi + Sherlock only today; HackenProof/HackerOne block automated fetches (Cloudflare), Cantina/Bugcrowd are next.
- A bounty listing is not money. The agent never submits reports, never signs, never pays fees — the human decides.
- Scope hints are coarse; always verify scope and fees on the official page.

## Update 2026-12-30 (judge-facing)
- **Bilingual**: dashboard leads in English; ask-the-agent answers in the language of the question (EN/ID), via the OpenRouter connector.
- **Check a program** (`GET /check?q=aave`): verdict + stamp from the last scan snapshot — the agent only judges what it actually scanned.
- **Match my constraints** (`GET /match?skills=free%20no-kyc`): free / no-kyc / fresh / big over the scan snapshot; rejected programs stay visible with reasons.
- **Voice brief** (`GET /voice`): Deepgram TTS (aura-2-thalia-en, MP3) through a Sprites connector — connected and live. Audio is cached per scan so repeat clicks do not re-bill. Key never enters the Sprite.
- **Fee slider** (`GET /fee?fee=15`): what submitting to every pay-to-submit program would cost — fee is yours to pick, program count is from the last real scan (141 × $15 = $2,115 against a $0 budget).
- **Wall of rejections**: every pay-to-submit name from the last scan, stamped on the dashboard. **Voice button** on the page plays the Deepgram brief. **Countdown** to the next automatic scan. Ugly-sweater maximalism: blinking lights, marquee, snow, clashing knit — deliberately tacky.
- **Opportunity Intelligence cards** (`GET /watchlist`): per-program name, bounty, age, KYC, fee, scope (honestly unknown when the listing has none), why it fits, risk — with Save / Watch / Dismiss / Checklist in the dashboard. Every digest archive to Box now includes `watchlist-latest.md` evidence per opportunity.
- **Two-way voice**: Deepgram TTS brief out (`GET /voice`) and Deepgram STT in (`POST /stt`, mic button in dashboard, rate-limited, 2MB cap) — speak a question, the agent answers from scan data.
- **Pinecone semantic memory** (`GET /semantic?q=…`, status at `GET /pinecone`): every scan embeds all 149 programs + the digest with multilingual-e5-large (1024-dim) into the Pinecone `bountyradar` serverless index through the Sprites gateway — namespaces `programs` and `digests`, upserted every 3 hours, no duplicates. Search by meaning in English or Indonesian ("free solidity bounty, no KYC" / "program gratis tanpa bayar untuk submit"); results carry score, verdict, and official URL. API key never enters the Sprite.
- Tests 17/17. Video demo on X (link above).
