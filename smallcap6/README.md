# Small Cap Radar 2.0 — Stage6 News / Social / Narrative (shadow)

Отдельный модуль официальных источников, без отправки Telegram, коммерческих подписок, торговых операций и изменения существующих CapitalRadar hooks/timers/Stage2 historical cohort. История Stage6 только в собственном SQLite. Stage2/3/4/5 — read-only context; источник среза и digests указаны, mismatches UNKNOWN.

## News / social evidence

- Реестр 28.12.2026: official RSS/Atom Livepeer, DIA blog, DIA DAO, Federal Reserve press, SEC press (5); официальные HTML RLC/NOS/GEOD/POKT/HNT (5). HTML only when robots.txt permits; direct public page, JSON-LD/dated article/time/heading-link conservative parser. No browser JS, no sign-in wall bypass, no alternate host after 403. Unknown/undated/malformed HTML isn't proof of no news. No CFTC disabled feed/GEOD Substack 403 retry.
- Headlines, canonical source URL, publication and update separately; RFC/ISO timezone-aware timestamps, date-only precision day (not exact 48h). Future/undated do not count as recent. Dedupe normalized URL + source-scoped GUID + normalized title/date; keep original source links, first-seen and revision hashes; DAO revised content noted without pretending new publication. No full article copies or generated claims.
- Partnership/integration keywords are just review flags. A claim marked two-sided only if explicit curated registry has independently verified matching official links from two distinct domains; none currently, so don't invent confirmation. No coordination/pump/wash/social volume inferred from headlines, advertisements or a single official post.
- X paid/limited and Telegram authorized bulk feed not used: mentions/coordination/promotion/social score UNKNOWN/null. Primary official feed coverage partial, not all cryptomedia or social analysis.
- RLC official dual-use review pending (confidential third-party lending/vault infrastructure versus underlying compute/task collateral). Source dates/links in registry, **not hard exclusion or fatwa**. Potential interest exposure in tokenized treasuries/credit/private-credit/bank-deposit categories tagged for review, not endorsement.

## Narrative / relative strength research

- Public CoinGecko /coins/categories: exact independently verified IDs for AI, AI agents, DePIN, RWA, robotics, privacy infrastructure, oracle, storage, cybersecurity, cross-chain communication, tokenized products/treasuries/stocks/credit/private-credit/bank-deposit. Exact physical AI / confidential computing / decentralized computing category IDs unverified → UNKNOWN; proxies explicitly labeled. Categories overlap and their definitions/membership change; never sum category cap or volume.
- Each verified category: USD market cap, observed 24h turnover, cap change 24h provider field, turnover/cap, source timestamp fresh ≤30m. Extreme cap±100% or turnover>200% flagged heuristic outlier and not ranked. Missing or stale data not zero. Historical 7/30 exact UTC capture day cap-change/turnover shifts, relative cap proxy vs BTC Stage2 anchor; no interpolation/missing days, no net money inflow or sector trade signal. Initial captures have no baseline. BTC anchor prior Stage2 observed USD quote/time, not same-minute sector observation.
- Stage2 prior current+7/30 exact immutable version CG price snapshots for BTC/watchlist/current Stage3 picks only, fresh timestamp required. Relative project return to BTC with same snapshots and curated thematic peer median only ≥3 peers and ≥80% coverage. Tags based verified docs, not confirmed CoinGecko membership; peer basket not actual sector return. Unmapped projects UNKNOWN. No historical cohort rewritten.
- Stage6 score full/social null, partial evidence/coverage separate, no growth probability, no automatic buy signals. Source API and content checked date explicit.

## Operation

Python 3.10+ standard library. Daily 22:55 Asia/Yekaterinburg (UTC+5), after :52 spot, before next :04 event; request start deadline180s, hard240s, CPU15%, memory128M, Nice15 and IOWeight10. Max16 public GET/day (5 RSS+5 robots+5 HTML+1 categories), robots cached 7d, response cap3MiB, 8s HTTP timeout, ETag/304, persistent request ledger, no retry 403/418/429/503 per host, no bypass. Actual overlap not guaranteed absent, bounded resources. Separate user reused solely for read permission; Stage2/3/4/5 state kernel ReadOnlyPaths, Stage6 only writable state and lock. No secrets passed.

```bash
python3 -B -m unittest smallcap6.test_news
python3 -B -m smallcap6.news --out /var/lib/capitalradar-smallcap6 --stage2 /var/lib/capitalradar-smallcap2/history.sqlite --stage3 /var/lib/capitalradar-smallcap3 --stage4 /var/lib/capitalradar-smallcap4 --stage5 /var/lib/capitalradar-smallcap5
python3 -B -m smallcap6.news --status --out /var/lib/capitalradar-smallcap6
```
`ops/smallcap6-narrative-stage.sh --self-test` temporary selftest, `--stage` isolated unit install no start, `--dry-run` actual public sources bounded sample, `--status` health, `--enable` only after successful current capture with at least some category and primary source evidence, `--disable` stops new timer only. Immutable UTC daily snapshot keyed by own digest; missing day no fabricated backfill, UTC boundary no snapshot. No deployment by branch creation.
