# 원장과 스냅샷

엔진(`paper/engine.py`)은 설정과 `data/` 캐시만 읽어 시작일부터 다시 계산한다. 이어 쓰는 상태 파일은 없다. 아래 파일은 모두 출력이고, 실행할 때마다 지우고 새로 쓴다. 같은 입력이면 바이트까지 같다.

| 실행 | 명령 | 출력 폴더 |
|---|---|---|
| 라이브 | `uv run python -m paper simulate [--through YYYY-MM-DD]` | `out/live/` |
| 백테스트 | `uv run python -m paper backtest --from YYYY-MM-DD [--through ...]` | `out/backtest-<시작일>/` |
| 리서치 | `uv run python -m paper research --month YYYY-MM [--verify]` | `inputs/monthly/YYYY-MM.yaml` |
| 월간 리포트 | `uv run python -m paper report --month YYYY-MM` | `reports/<연도>/age-portfolio-monthly-YYYY-MM.md`, `.facts.json`, `-heatmap.svg/.png`, `-paths.svg/.png` |
| 분기 리포트 | 위와 같음(분기 점검월에만) | `reports/<연도>/age-portfolio-quarterly-<연령>-YYYY-MM.md`, `.facts.json`, `-value.svg/.png`, `-value-1y.svg/.png`, `-composition.svg/.png`, `-composition-1y.svg/.png`(시작 후 13개 월말 이하면 `-1y` 없음) |
| 백테스트 총정리 | `uv run python -m paper report --recap` | `reports/backtest/age-portfolio-recap-<첫 달>-<끝 달>.md`, `.facts.json`, `-paths.svg/.png` |

`inputs/monthly/`는 출력이 아니라 커밋하는 입력이다. 리서치를 다시 돌리면 검색 결과가 달라질 수 있어서다.

## 계산 범위

- 계산은 모든 시리즈가 확정된 마지막 날(`cutoff`)까지만 한다. 시리즈별 확정 규칙은 `docs/data-sources.md`에 있다.
- 거래일은 캐시에 실제 바가 있는 날의 합집합이다. 바가 없는 시장은 직전 종가로 평가한다.
- 불입일은 매월 1일 이후 VOO(XNYS)와 069500(XKRX)에 모두 실제 바가 있는 첫 날이다. 2026-07-17처럼 캘린더가 틀린 날을 피한다.

## 하루 처리 순서

1. 발생 처리 행에 이자를 붙인다. 잔액 × (1 + 연이율)^(경과 일수 / 365). CMA는 연이율에서 이자소득세 15.4%를 뺀다.
2. 종가로 평가한다. 달러 행은 그날 네이버 원/달러 종가(`USDKRW`)로 원화 환산한다. 한국 휴일의 미국 거래일은 연휴 뒤 첫 영업일 값이다.
3. 분배 기준일(ex-date)이면 원천징수 후 금액을 현금 자리(`cash_usd`, `cash_krw`)에 넣는다. 미국 15%, 국내 15.4%.
4. 새해 첫 거래일이면 지난해 해외 ETF 양도세를 현금에서 낸다.
5. 불입일이면 불입금과 현금 자리 전부를 목표 대비 부족분에 비례해 매수한다. 부족분을 다 채우고 남으면 목표 비중대로 나눈다. 체결은 그날 종가와 환율이다.
6. 전날까지 리밸런싱이 판정돼 있고 오늘이 미국·한국 공통 거래일이면 목표 비중으로 되돌린다.
7. 정책에 따라 오늘 종가로 밴드 이탈이나 분기 점검을 판정한다. 실행은 다음 공통 거래일이다.
8. 그날 수익(`contrib`)을 기록한다. 비용과 세금은 `fees_taxes` 행이다. 합은 (기말 평가액 − 불입) − 전날 평가액과 정확히 같다.

## ledger.jsonl

포트폴리오별 이벤트 한 줄씩. 공통 필드는 `portfolio`, `kind`, `date`다.

| kind | 필드 |
|---|---|
| `contribution` | `krw`. 첫 불입은 시작금액 + 그달 불입액 |
| `buy` | `holding`, `units`, `price_local`, `fx`(원화 행은 1), `krw`. 발생 처리 행은 `units` = `krw` |
| `dividend` | `holding`, `per_unit_local`, `gross_local`, `tax_local`, `net_krw`(기준일 환율) |
| `accrual` | `holding`, `krw`. 한 달 발생 이자를 그달 마지막 거래일에 한 줄로 |
| `sell` | `holding`, `units`, `price_local`, `fx`, `krw`(비용 차감 전), `fee_krw`, `gain_krw`(평균단가 기준), `reason` |
| `tax` | `krw`, `basis`. `foreign_etf_gain:<연도>`는 새해 첫 거래일, `kr_bond_etf_gain:<holding>`은 매도일 |
| `band_breach` | `holding`, `target_pct`, `actual_pct`, `rule`(`core`/`satellite`/`flat`). 판정일 종가 기준 |
| `rebalance` | `decided`(판정일), `reason`(`band`/`quarterly`/`monthly_band`). `date`가 실행일 |

`buy`에는 `fee_krw`와 `reason`(`contribution` 또는 리밸런싱 사유)이 붙는다.

## snapshots/YYYY-MM.json

```
month, start, scenario, policy, cost_scenario, complete, live   live는 live_from 이후 달   complete는 cutoff가 그달 말일 이후일 때 true
benchmarks.{bench-sp500-krw, bench-kr-baseline}.{month, ytd, cumulative}
portfolios.<age>-<profile>:
  as_of, fx_krw_per_usd, value_krw, value_usd, contributed_krw, gain_krw
  returns.{month, ytd, cumulative}.{krw, usd}, returns.xirr_cumulative
  attribution_month.by_holding          행별 기여(비율), 합 = returns.month.krw
  attribution_month.by_holding_krw      행별 기여(원)
  attribution_month.{fx, cross, local}  fx + cross + local = returns.month.krw
  weights.<holding>.{target_pct, actual_pct, drift_pp, value_krw}
  cash_krw.{cash_krw, cash_usd}         다음 불입일까지 머무는 분배금
  classes.{equity, bond, cash, usd_exposure}.{target_pct, actual_pct}
  month_events.{contributions_krw, dividends_net_krw, accrual_krw, fees_krw, taxes_krw}
  month_events.{buys[], sells[], band_breaches[], rebalances[]}
  fees_cumulative_krw                   시작부터 낸 수수료·환전 비용 합
  financial_income_ytd_krw              올해 이자·배당 세전 합(개인투자용 국채 제외). 종합과세 기준 점검용
  sensitivity.<case>.{value_krw, gain_krw, contributed_krw, twr_cumulative, fees_krw}
                                        case는 contribution_low/high, costs_low/high. 나머지 조건은 기본값
  risk.{sample_days, sample_weeks, volatility, max_drawdown, sharpe, beta, tracking_error}
                                        시작일부터 그달 말까지. 표본 부족이면 null. benchmarks.<id>.risk도 같다
  pending_rebalances[]                  월말까지 판정됐지만 월말 뒤에 실행되는 리밸런싱. {decided, reason, executes_on}
                                        실행 여부는 월말 뒤 사실이라 담지 않는다(P8에서 executed 삭제)
  foreign_gain_ytd_krw                  올해 해외 ETF 실현 손익. 세금은 새해 첫 거래일에 낸다
markets.<holding>.{ticker, close, prev_close, change}   그달 현지 종가 변화(분배 제외). markets.fx는 USDKRW(네이버)
markets.indices.<^GSPC|^IXIC|^KS11|^TNX>.{close, prev_close, change, change_pp, as_of}   시장 리뷰용
policy_comparison                       분기 점검월에만. <portfolio>.<정책>의 compare 지표(시작일부터 그달 말까지)
```

수익률은 모두 비율이다(0.0123 = 1.23%).

## 수익률 정의

- **TWR.** 하루 수익률 r(t) = 불입 전 평가액(t) / 평가액(t−1) − 1을 곱으로 연결한다. 불입은 종가 뒤라 그날 수익률에 들어가지 않는다. 첫 불입일은 전날 평가액이 없으므로 불입액을 기초로 둔다. 그날 매수 비용이 수익률에 들어간다(P5에서 고침. 그 전에는 첫날 비용이 빠져 수익률이 약 0.1~0.2%p 높았다).
- **달러 TWR.** 같은 계산을 평가액 ÷ 환율로 한다. (1 + 원화 TWR) = (1 + 달러 TWR) × (기말 환율 / 기초 환율)이 정확히 성립한다.
- **기여도 연결.** 행별 기여는 G(t−1) × contrib(t) / 평가액(t−1)을 더한다. G(t−1)은 전날까지의 누적 성장률이다. 망원합이라 행별 기여의 합이 기간 TWR과 잔차 없이 같다.
- **환율 몫.** 달러 행의 하루 원화 변화를 셋으로 나눈다. 현지 가격 몫은 u × Δp × f(t−1), 순수 환율 몫(`fx`)은 u × p(t−1) × Δf, 교차항(`cross`)은 u × Δp × Δf다. 달러 현금의 환율 변화는 전부 `fx`다. 여러 날을 연결하면 각 날의 가격 변화가 그 전날 환율로 평가되므로, 기간 전체의 "달러 수익률 × 기초 환율"과는 다르다.
- **원금 대비 손익.** 평가액 − 누적 불입액.
- **XIRR.** 불입을 음수, 평가액을 양수로 둔 연율 내부수익률. 1년 미만 구간은 과장돼 보이므로 부록에만 쓴다.

## 벤치마크

S&P 500 원화 환산(`bench-sp500-krw`, VOO 100%, 분배 원천징수 후 재투자)과 원화 기준선(`bench-kr-baseline`, 개인투자용 국채 100%)을 같은 엔진으로 돌린다. 시작금액 1억원, 월 불입 없음이다. TWR은 불입 크기와 무관하므로 포트폴리오와 같은 기간이면 바로 비교할 수 있다.

## inputs/monthly/YYYY-MM.yaml

리서치 단계가 쓰고 `research --verify`가 항목마다 `verified`, `reason`을 단다. 리포트는 `verified: true`만 읽는다.

```
month, reviewed(false, 사람 검토는 /draft 승인에서), checked_at
events[]    id(s1..), date, market(us|kr|fx), summary, title, url, publisher, published, excerpt, verified, reason
calendar[]  id(c1..), date(다음 달), what, title, url, publisher, published, excerpt, verified, reason
views[]     분기 점검월에만. id(v1..), side(risk_on|risk_off), summary, title, url, publisher, published, excerpt, verified, reason
```

숫자는 담지 않는다. 사건 옆 지수 변화는 리포트가 가격 캐시에서 계산한다. `us`는 S&P 500과 나스닥 종합, `kr`은 KOSPI, `fx`(원화나 달러가 주어인 사건)는 네이버 원/달러의 그날과 다음 거래일 변화를 붙인다.

## data/rates/<코드>.csv

`KR3YT=RR`(한국 국채 3년, 일별), `KROCRT=ECIX`(한국은행 기준금리), `USFOMC=ECIX`(연준 정책금리). 정책금리는 이력이 없어 받을 때마다 결정일 값과, 변동폭으로 거꾸로 계산한 직전 값(결정일 전날)을 남긴다. 리포트는 기준일 이하의 마지막 관측값만 쓴다(`market.rate_on`).
