# BountyRadar ID 🛰️

**A personal agent that lives on a Fly.io Sprite and hunts bug bounties for one Indonesian hunter — so he never pays to submit, and never misses a fresh program.**

Built for Fly.io Hack-mas 2026 (Dec 26, 2026 – Jan 1, 2027). Runs on a Sprite, uses a Sprites connector.

## The problem, with exact numbers

On 2026-12-28 this agent scanned Immunefi live: **149 programs checked, 141 pay-to-submit, 1 paused, 0 new programs passed the filters.** That is the daily reality of a solo hunter with no capital: most "opportunities" now charge a submission fee, and the free ones get picked clean in their first days. Checking six venues by hand every few hours is the job. So the agent does it.

## What it does

1. **Scans** Immunefi (149 programs, parsed from the public listing payload) and Sherlock contests (public API) — no accounts, no keys for scanning.
2. **Hard-filters** pay-to-submit, paused, invite-only, max bounty < $10,000, launch older than 14 days, and out-of-lane stacks (Solana/Move/Cairo). KYC is allowed — it is fine for a real payout.
3. **Diffs** against `data/seen.json` on the Sprite's persistent disk, so it only alerts on genuinely new targets. Silence when nothing qualifies.
4. **Scores** survivors (bounty size, freshness, KYC, venue) and writes a daily digest in Bahasa Indonesia.
5. **Summarizes via a Sprites connector**: the digest summary is generated through the OpenRouter managed connector over the Sprites gateway (`CONNECTOR_GATEWAY_URL`). The API key never enters the Sprite, so code the agent runs cannot leak it. Without a connector it falls back to a local template.
6. **Serves** a tiny dashboard from the Sprite (`GET /`, `GET /run`, `GET /healthz`), stdlib only.

## Run it

```bash
python3 bountyradar/agent.py          # live scan -> data/digest.md
python3 bountyradar/agent.py --demo   # sample data, shows the alert path
python3 tests/test_agent.py           # 4 tests
cd bountyradar && PORT=8080 python3 server.py
```

Verified 2026-12-28: tests 4/4 pass; live scan checked 149 Immunefi programs (141 pay-to-submit rejected, 0 new qualified — honest empty digest); demo mode flags 1 new $250,000 target and rejects 1 pay-to-submit trap; dashboard `/healthz` returns ok.

## Connector setup (on the Sprite)

1. Fly dashboard → your organization → **Connectors** → **Add connection** → **OpenRouter** (managed, one click) or bring your own key.
2. Open the connector, set **Access Configuration** so this Sprite may use it (deny-by-default), Save.
3. Inside the Sprite: `sprite-env connectors find openrouter` → copy `gateway_base_url`.
4. `export CONNECTOR_GATEWAY_URL=<gateway_base_url>` and run the agent. No Authorization header — the gateway adds the credential.

## Honest limits

- Immunefi + Sherlock only today; HackenProof/HackerOne block automated fetches (Cloudflare), Cantina/Bugcrowd are next.
- A bounty listing is not money. The agent never submits reports, never signs, never pays fees — the human decides.
- Scope hints are coarse; always verify scope and fees on the official page.
