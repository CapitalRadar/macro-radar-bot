# Small Cap Radar 2.0 — Stage7a: integrated shadow rating, venue evidence, historical validation

**Research only.** Не меняет основной CapitalRadar, исходный Small Cap v1 Sunday weekly, Stage2 SQLite/исторический cohort и его outcomes, Stage3/4/5/6, действующие таймеры, Telegram или реальные сделки. Stage7a не содержит Telegram transport/credentials. Отдельный Stage7b sender будет явно gated и default disabled, с собственным durable claim, после независимой проверки.

## Интеграция и score

Из текущего immutable Stage2 snapshot берутся **все** ID (кандидаты и reject/control/UNKNOWN), source digest проверяется. Stage3 same Stage2 digest/time, Stage4 same Stage2+Stage3 registry digest, Stage5 prior context same Stage2, Stage6 context same Stage2/3/4/5 digests. Несопоставимый/устаревший источник явно UNKNOWN, никогда не подставляется новый источник в старый cohort. Score time строго до следующего полного UTC anchor Stage2. Stage7 own immutable snapshots + score records contain original Stage2 decision/reason, same scan ID, coverage, holds and evidence. Старые контрольные выборки не переписываются.

Веса строго 100:
- whale accumulation 20 (Stage5 known-label balances only; independent whales/flows unknown => 0 **известных** баллов/покрытия, не плохая оценка);
- fundamentals 15 (только 5/15 provisional proxy у LPT/GEOD при двух полных verified paid-service fee/revenue adapter rolling trends: 5 × clamp((min(t_fee,t_revenue)−.75)/.5); остальные 10 unknown: audited cash flow, actual token value capture not verified; Helium buyback-only adapter excluded);
- tokenomics 15 (Stage3 circulation/FDV/unlock component lower bounds; RLC attestation не full schedule);
- technical structure 15 (пять признаков 4/3/3/2/3: consolidation, volatility contraction, quote volume, higher lows, BTC relative; пин технического модуля; early accumulation/impulse/overheat separation, no fake CVD);
- product usage 10 (actual unique/paid users and usage growth unknown; documented product/pilot/nodes not equivalent => unknown);
- sector trend 10 (можно считать 5+5 лишь при verified exact category membership, complete 7/30 BTC-relative non-flow cap proxy, single category; текущая тематическая membership непроверена => unknown);
- liquidity 5 (Stage3 observed Binance book only, no fill assurance);
- developer activity 5 (3 provisional observed public repo technical consistency only complete 30/90 + file-level coverage: weighted min(tech30/5, tech90/15, linked actors/2), 2 recent official non-prerelease release if verified; absence only if complete returned release list; not whole project, no roadmap claim);
- information 5 (partial official headlines/social unknown; no validated score rule => unknown).

Неполные признаки **не нормализуются** и не считаются плохой оценкой. `earned_verified_lower_bound` сумма начисленных известных пунктов, `covered_weight_of_100` полнота, `full_score=null` пока покрытие <100. Отдельно evidence confidence index = covered weight×fixed quality factor (0.5–0.65 for unvalidated observed proxies, not statistical probability), явно не вероятность роста. Никаких обещаний доходности.

Research ranking only if coverage≥85, evidence index≥60, verified same-market identity, no critical/ethics/migration/nontradability/overheat/insufficient technical gate; lower-bound classification 85+/75+/65+/50+/below50 условна. Current Stage2 Binance identity provisional, no ranked buys; risk flags remain separate. RLC dual-use review pending, no automatic hard exclusion; DIA Stage3 ethics HOLD. Ни один score не является сигналом или реальной сделкой. 

## Independent alternate exchange evidence

Отдельный collector `venue_runner` executes exact source-audited Gate/OKX adapter for 7 watchlist IDs, up to 51 public GET/day, persistent quota/day host backoff, no auth, only allowlisted read-only routes, 10s socket timeout/3MiB. Independent snapshot with real observation times and closed 1D bars; no current candle/future/backdating/venue splicing. Gate exact chain/contract or native provisional, market status and transfer/migration hold; OKX symbol/network unverified. Per-venue liquidity gate only if fresh complete ±2% depth≥5k each, spread≤0.5%, quote turnover≥200k, exact tradability/identity for same-exchange research. Gate and OKX histories never merge into Binance. Alternate technical evidence uses asset's own venue candles and explicitly synchronized Binance UTC closed BTC benchmark only; not promoted into main score. Current alternative evidence is **research-only; not integrated main rank**. Future promotion can use verified Gate spot independently when market eligibility, complete fresh candles/benchmark/volume/book, same-venue immutable candidate/control history/outcomes including delisted/missing as censored, exact criteria coverage and independent out-of-sample validation all verified. Not permanently Binance-only.

## Validation and report plans

Pinned technical module: commit dc65d64c4a516a1de220023a9ae03f7d4654508c, SHA256 c5e4894ea08580411bbeae229d3055090b3f5c00118b7225df08c7318c47783c. [OOS evidence](https://github.com/CapitalRadar/macro-radar-bot/blob/dc65d64c4a516a1de220023a9ae03f7d4654508c/smallcap7/oos_technical_results.json): 180 overlapping observations, 9 core non-SmallCap assets, no potential accumulation instances, high-score≥10 n=2 mean 7d about −3.1%, not monotonic; predictive validity NOT_ESTABLISHED. Exchange adapter pinned 6174cf5c02ed85830f00a90249b65541f2344b8f SHA256 59d471f5e19d35680b3b30c81584b4c8a1bef6112ddfaa0ba683d29f7900d157. No fabricated backtest or changed weights without independent validation.
Stage7 bounded incremental validation (up to 3 matured own snapshots per run) read-only links exact Stage2 outcomes by scan_id/project/horizon, retains controls/censored/delisted, original partial comparisons separate, no outcomes => UNKNOWN. Append-only validation summaries, no data leakage or reweighting.

Weekly once Sunday local, Russian short research supplement even if evidence incomplete/no eligible; original v1 report untouched. Daily internal report and `notification_plans` table persistent immutable deterministic plan IDs; first valid material-risk baseline suppressed, source exact official verified new/changed migration or material release only when previous valid catalog exists. Facts fingerprint excludes market-derived material threshold; proxy threshold cross alone not new alert. Missing Stage3 does not reset baseline. No score-only/sentiment/weak alerts. Stage7a only writes PENDING plans, **does not claim/send**. Stage7b independent sender must validate digest, current plan membership, source and prior baseline, once Sunday, exact risk text and facts, cutover and freshness, separate persistent claim before one Telegram POST, no retry ambiguous, verified metadata and credentials only in exact sender systemd invocation. Default disabled/no secret read/no sends in installer.

## Operation

Python 3.10+ standard library. Two isolated services with same unprivileged Stage2 user only to read protected prior state, own state `/var/lib/capitalradar-smallcap7`, shared nonblocking lock `shadow.lock`. Alternate venue daily **23:09** Asia/Yekaterinburg (420s request-start cutoff, hard480s before :19 event), CPU20%, 192M, limited 51 GET/day. Composite **23:24** (after :22 scanner before :29 outcome), read-only prior paths, PrivateNetwork=yes, 90s hard timeout, CPU15%, 192M; no guarantee external job can't overlap, cgroup and Nice15 caps. Existing services/timers untouched.

```bash
python3 -B -m unittest smallcap7.test_stage7_technical smallcap7.test_exchanges smallcap7.test_composite
python3 -B -m smallcap7.venue_runner --out /var/lib/capitalradar-smallcap7 --stage2 /var/lib/capitalradar-smallcap2/history.sqlite
python3 -B -m smallcap7.compose --out /var/lib/capitalradar-smallcap7 --stage2 /var/lib/capitalradar-smallcap2/history.sqlite --stage3 /var/lib/capitalradar-smallcap3 --stage4 /var/lib/capitalradar-smallcap4 --stage5 /var/lib/capitalradar-smallcap5/history.sqlite --stage6 /var/lib/capitalradar-smallcap6/history.sqlite --venues /var/lib/capitalradar-smallcap7/exchanges.sqlite
python3 -B -m smallcap7.venue_runner --status --out /var/lib/capitalradar-smallcap7
python3 -B -m smallcap7.compose --status --out /var/lib/capitalradar-smallcap7
```
`ops/smallcap7-shadow-stage.sh --self-test` temporary tests only, `--stage` install new isolated units no start, `--dry-run` actual public venue read then current composite, `--status` health, `--enable` only after successful current dryrun, `--disable` stops new timers only without deleting state. No delivery activation.
