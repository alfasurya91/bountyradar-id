# BountyRadar ID 🧶 — 149 programs scanned, 141 pay-to-submit (94.6%), 0 passed

**A personal agent that lives on a Fly.io Sprite and refuses to let one Indonesian hunter pay to submit.**

Live demo: https://http--bountyradar--default--bima-125.sprites.app/ — ask the agent a question on the page, or verify it yourself: `curl …/evidence`, `curl …/healthz`.

Built for Fly.io Hack-mas 2026 (Dec 26, 2026 – Jan 1, 2027). Runs on a Sprite, uses a Sprites connector.

## The problem, with exact numbers

Live scan 2026-12-30 10:11 WIB: **149 programs checked, 141 pay-to-submit (94.6%), 1 paused, 7 stale launches, 0 new programs passed the filters.** That is the daily reality of a solo hunter with no capital: most "opportunities" now charge a submission fee, and the free ones get picked clean in their first days. Checking venues by hand every few hours is the job. So the agent does it — every 3 hours, on its Sprite, and stays silent when nothing qualifies.

## What it does

1. **Scans** Immunefi (149 programs, parsed from the public listing payload) and Sherlock contests (public API) — no accounts, no keys for scanning. A Sprite automation runs it every 3 hours (`17 */3 * * *` Asia/Jakarta); every run is recorded in `data/history.json` and shown on the dashboard.
2. **Hard-filters** pay-to-submit, paused, invite-only, max bounty < $10,000, launch older than 14 days, and out-of-lane stacks (Solana/Move/Cairo). KYC is allowed — it is fine for a real payout.
3. **Diffs** against `data/seen.json` on the Sprite's persistent disk, so it only alerts on genuinely new targets.
4. **Scores** survivors (bounty size, freshness, KYC, venue) and writes a digest in Bahasa Indonesia.
5. **Summarizes + answers via a Sprites connector**: the digest summary and the dashboard Q&A ("Tanya agent-nya") are generated through the OpenRouter connector over the Sprites gateway. The API key never enters the Sprite — the gateway attaches the credential, this code sends no Authorization header. Without a connector it falls back to a local template and says so in the digest.
6. **Serves** a dashboard from the Sprite (stdlib only, threaded): hero numbers with a "DITOLAK: BAYAR DULU" stamp, ask-the-agent box, digest, run history. `GET /run` rescans but is cached 10 minutes and `/ask` is rate-limited, so visitors cannot burn the connector credits.

## Verify it yourself

```bash
curl https://http--bountyradar--default--bima-125.sprites.app/healthz    # ok
curl https://http--bountyradar--default--bima-125.sprites.app/evidence   # connector, last run, digest hash, secret env vars on Sprite: []
curl "https://http--bountyradar--default--bima-125.sprites.app/ask?q=Berapa%20yang%20pay-to-submit%3F"
```

## Run it

```bash
python3 bountyradar/agent.py          # live scan -> data/digest.md
python3 bountyradar/agent.py --demo   # sample data, shows the alert path
python3 tests/test_agent.py           # 5 tests
cd bountyradar && PORT=8080 python3 server.py
```

Verified 2026-12-30: tests 5/5 pass; live scan in the Sprite checked 149 programs (141 pay-to-submit rejected, 0 qualified) with a real connector-generated Indonesian summary; `/ask` answered from scan data via the connector; `/evidence` shows `gateway_configured: true`, `api_key_on_sprite: false`, no secret env vars.

## Connector setup (on the Sprite)

1. Fly dashboard → your organization → **Connectors** → **Add connection** → **OpenRouter**, allow this Sprite (deny-by-default).
2. Inside the Sprite the agent discovers the gateway itself: `sprite-env connectors find openrouter` → `gateway_base_url`. No env var, no key on disk.
3. Calls go to `<gateway_base_url>/v1/chat/completions` with no Authorization header — the gateway adds the credential.

## Honest limits

- Immunefi + Sherlock only today; HackenProof/HackerOne block automated fetches (Cloudflare), Cantina/Bugcrowd are next.
- A bounty listing is not money. The agent never submits reports, never signs, never pays fees — the human decides.
- Scope hints are coarse; always verify scope and fees on the official page.
