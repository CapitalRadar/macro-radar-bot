# SmallCap2 stage 7 technical evidence (research only)

No VPS deployment, sends, trades, credentials or network calls. Pure deterministic Python standard-library scoring. Cannot infer CVD, buyer/seller imbalance, whales, accumulation by specific holders, or future returns from OHLCV.

## Source and interface

Stage2 pinned `a5ee9833ade2cf925f6a437d175b14844a12b7c4`, `ops/smallcap2-history-stage.sh` payload `smallcap2/history.py`: snapshot `observed_at` seconds UTC, asset row `assets[*].history_raw`, benchmark `btc_bars_raw`, Binance 1D klines (32 requested, usually 31 closed). `score_snapshot_asset(snap,row,config=None)` requires exact row within the supplied snapshot, permits only Stage2 identity `PROVISIONAL_SYMBOL_PRICE`; preserves provisional identity, not proof of contract mapping. Unknown mapping earns zero. Reads captured raw arrays and snapshot timestamp, not outcome rows or latest current market state. Optional `read_snapshot(db_path,scan_id)` opens SQLite mode=ro/query_only, verifies Stage2 canonical SHA256 scan ID, no state writes. Do not join with today's history or checkpoints.

Generic `technical_score(daily_rows, btc_daily_rows, asof_ms, config=None)`: accepts Binance arrays or dicts with `open_time` UTC integer ms day start, `close_time` inclusive integer ms exactly `open_time+86400000-1`, `open,high,low,close,quote_volume`. USDT-equivalent comparable quote turnover required; venue adapter must verify actual instrument identity/timestamps first. No close_time-exclusive inference, no fabricated volume. Exclude all unclosed/future bars before using OHLCV; invalid/duplicate closed timestamps reject; trailing history must end at latest closed UTC daily candle. Older gaps truncate to contiguous suffix; no interpolation. 512 max supplied bars. Missing quote volume only affects volume evidence, not valid OHLC features. Asset and BTC closes synchronize for relative strength.

Output: `score` fixed-denominator 0..15, `max_score=15`, `covered_points` 0..15, `coverage` 0..1, `status` OK/PARTIAL/UNKNOWN, component `features` with value/points/max/status/reason, `label`, `phase_flags` including observed impulse/overheat even when insufficient, timestamp, identity/source provenance and `predictive_validity=NOT_ESTABLISHED`. All missing evidence earns 0, not renormalized. **Potential accumulation label impossible unless every 15 points of evidence is covered.**

## Fixed technical rubric (configurable explicitly; NO fitting)
Weights sum exactly 15; default:
- Consolidation 4: maximum high / minimum low minus one, last 10 completed days. <=15% full, <=22% half, else 0.
- Volatility contraction 3: median normalized true range (TR / prior close), recent 7 vs disjoint preceding 14 closed days. Ratio <=0.75 full, <=0.95 half, else 0. Zero denominator unknown.
- Quote volume 3: median USDT quote turnover last 5 vs preceding disjoint 20 days. Ratio 1.2–3 full, 1–<1.2 half, <1 or >3 zero. Volume is aggregate activity, not money inflow or CVD.
- Higher lows 2: min low last 5 vs previous 5. Increase >=1% full, positive smaller increase half, else 0.
- Relative BTC 3: aligned 14-day relative return [(asset end/start)/(BTC end/start)-1]. >=5% full, nonnegative half, else 0.

Label requires full coverage. Overheat: 3-day return >=25%, 7-day >=40%, or price >=20% above 20-day median. Impulse: 3-day >=12% or 7-day >=20%, not overheat. Potential accumulation: score >=10, full consolidation, contraction <=0.95, volume ratio 1.2–3, higher lows and positive relative BTC, 7-day return −5%..+12%, not impulse/overheat. Else neutral. Partial data always insufficient; observed overheat/impulse flags warn rather than adding points. This is a geometric heuristic, not validated predictive probability. No double-counting implied: feature overlap must be tested before integrating into final capital ranking; do not enable trading.

## Reproducible validation
`python3 -B -m unittest smallcap7.test_stage7_technical` from repository root (or `python3 -B -m unittest test_stage7_technical` inside directory). 15/15 deterministic tests: closed/point-in-time, future high/volume injection invariance, malformed/gap/stale, missing no renorm incl high partial score, phases, normalized dict, configurable weights, row provenance/digest and read-only DB.

Exploratory independent December time slice `oos_technical.py`, previous verified data under `../event_alert_research_2026-12-28`. 9 preselected non-BTC core coins (NOT historical SmallCap cap cohort; do not generalize), 180 observations, overlapping 7d outcomes: Dec1–20 at 18 UTC, prior 31 closed daily candles only, next full UTC day anchor open and terminal close after seven days; BTC same dates; no fees or trades modeled. No parameter tuning.
- potential_accumulation 0/180 (not validated); impulse 10 mean 7d −3.15%, neutral 170 −1.43%; all −1.52%, mean relative BTC −0.33%.
- score 0–<5: 55 observations +1.03%; 5–<10: 123 observations −2.64%; >=10: 2 observations −3.10%; no positive monotonic ranking result; overlapping windows and tiny high-score n prohibit inference.
- No proof early accumulation detects winners. Use as auditable shadow evidence only; validation requires actual point-in-time Stage2 SmallCap cohorts, uncensored coverage, independent periods, forward outcomes/cost assumptions as appropriate. Do not select or refit thresholds from these descriptive results.
