# ystudio-paper-trading

연령별 포트폴리오 시리즈의 예시 배분 15개(5연령 × 보수·중립·공격)를 가상 운용한다. 매월 15개 계좌를 한 편으로 묶은 통합 월간 리포트를 만들고, 분기 점검월(2·5·8·11월)에는 연령별 분기 리포트 5편을 더 만든다. 모두 ystudio 에피소드의 소스다. 설계는 `docs/`에 있다.

## 실행

```
uv sync
uv run playwright install chromium             # 차트 PNG를 굽는 브라우저(한 번)
uv run python -m paper run                     # 월 배치: fetch, 재생, 리서치, 전월 리포트, briefing 게시
uv run python -m paper fetch                   # 확정 종가·분배금·금리를 data/에 추가
uv run python -m paper simulate                # 라이브(start_date부터) 재생 → out/live/
uv run python -m paper research --month 2026-11           # 사건·일정·견해 수집과 출처 검증 → inputs/monthly/
uv run python -m paper research --month 2026-11 --verify  # 수집 없이 검증만 다시
uv run python -m paper report --month 2026-11  # 통합 월간(+분기 점검월이면 연령별 분기 5편), 차트 SVG·PNG → reports/
uv run python -m paper report --recap          # 백테스트 총정리 1편 → reports/backtest/
uv run python -m paper backtest --from 2025-01-01
uv run python -m paper fxchart BRHY --from 2024-12-03 [--after-tax] [--large]   # 달러·원화 누적 총수익률 비교, 분배·가격·환율 몫 분해 차트 → out/fxcharts/
uv run python -m paper compare --from 2025-01-01
uv run pytest
```

## 월간 절차

`tools/launchd.sh install`이 매월 2일과 3일 14:30(로컬)에 `paper run`을 건다. 한 번 실행은 다음 순서로 돈다.

1. 확정 종가·분배금과 금리(한국 국채 3년, 한국은행·연준 정책금리)를 받고 네이버로 교차 확인한다. 경고는 `data/checks.csv`에 남는다.
2. 시작일부터 전부 다시 계산한다. 매일 종가로 5/25 밴드를 판정한다.
3. 전월 말이 확정됐으면 리서치 단계가 그달 사건, 다음 달 일정, (분기 점검월이면) 기관 견해를 모아 `inputs/monthly/YYYY-MM.yaml`에 쓰고 출처를 검증한다. 실패해도 리포트는 막지 않는다. 그때 장면 3은 "사건 정리 없음"으로 나간다.
4. `reports/<연도>/`에 통합 월간 리포트와 `.facts.json`, 차트 2장(`-heatmap`, `-paths`)을 SVG와 PNG로 쓴다. 분기 점검월에는 연령별 분기 리포트 5편과 연령마다 차트 4장(전체 기간 `-value`, `-composition`, 최근 1년 `-value-1y`, `-composition-1y`)을 더 쓴다. 시작 후 1년 이내라 최근 1년이 전체 기간과 같으면 `-1y`는 쓰지 않는다. SVG는 960×540, PNG는 1920×1080이다. PNG는 ystudio `engine/assets/illustrate.py`의 `render_png`로 굽는다.
5. briefing의 `research/age-planning/monthly/`에 같은 폴더로 복사하고 그 파일만 커밋한다. 리포트는 차트를 파일 이름만으로 링크한다. 푸시는 `publish.push: true`일 때만 한다.

차트 PNG는 ystudio 에피소드 슬라이드에 그대로 넣는다. ystudio에서 `python engine/assets/research_image.py add out/draft/<slug> <name> --image-file <briefing>/research/age-planning/monthly/<연도>/age-portfolio-monthly-YYYY-MM-paths.png --publisher "..."`로 추가한다. `/draft`는 PNG·JPEG만 받으므로 SVG는 넣지 않는다.

백테스트 총정리(`paper report --recap`)는 배치가 게시하지 않는다. 한 번 만든 것을 briefing `monthly/backtest/`에 두었다.

같은 달을 다시 돌려도 결과가 같고, briefing 커밋도 생기지 않는다. 로그는 `out/logs/YYYY-MM-DD.log`다. 상태 확인은 `tools/launchd.sh status`, 제거는 `tools/launchd.sh uninstall`이다.

분기 리포트의 전망 장면은 손으로 쓰는 입력 없이 만든다. 금리 전제는 `data/rates/` 캐시, 환율 범위는 원/달러 캐시, 기관 견해는 리서치 단계가 검증한 기사에서 온다. 기록이 없는 값은 "기록 없음"으로 쓰고 판단하지 않는다.

리서치는 헤드리스 Claude(`claude -p`, 설정 `.claude/settings.research.json`)가 WebSearch로 찾고, `paper/research.py`가 결정적으로 검증한다. 허용 호스트, 게시일과 수정일이 기준일(월말) 이하인지, 원문에 발췌가 그대로 있는지, 요약에 사후 표현이 없는지 본다. 통과한 항목만 리포트에 ⚠️ 보도 표기와 출처 id로 실린다. 사건 옆 지수 숫자는 리서치 문장이 아니라 가격 캐시에서 계산한다.

## 설정 바꾸기

모두 `config/assumptions.yaml`이다.

- 시작금액·월 불입: `ages.<연령>.start_krw`, `contribution_krw`, 기본 시나리오 `contribution_scenario`.
- 리밸런싱: `rebalance.policy`(`daily_5_25_plus_quarterly`, `monthly_flat_5`, `quarterly_fixed`), 밴드 폭, `review_months`.
- 시작일과 라이브 전환: `start_date`(2025-01-01), `live_from`(2026-12-01). 그 전 달 리포트는 백테스트로 표기한다.
- 리서치 결과: `inputs/monthly/YYYY-MM.yaml`(리서치 단계가 쓴다). 고친 뒤에는 `paper research --month YYYY-MM --verify`로 다시 검증한다.
- 비용: `costs.scenario`(`low`, `base`, `high`)와 각 요율.
- 게시: `publish.briefing_dir`, `publish.push`.

배분 표는 시리즈 문서에서 `tools/extract_allocations.py`로 만든다. 손으로 고치지 않는다.

## 한계

- 시작금액·월 불입·비용·세율은 추정치다. 가상투자이며 실제 매매가 아니다.
- 국고채 3년 행은 114260 대신 114820을 쓴다(`docs/data-sources.md`).
- 개인투자용 국채와 CMA는 약정 이자로 쌓는다. 백테스트 구간에도 현재 금리를 쓴다.
- 백테스트 달의 리서치도 기준일(월말) 이후에 게시·수정된 기사는 쓰지 않는다. 다만 찾는 사람(에이전트)은 오늘 검색하므로, 사건 선택 자체가 이후 결과를 알고 고른 것일 수 있다(추정).
- 정책금리는 네이버가 이력을 주지 않아 받은 날부터만 쌓인다. 백테스트 분기 리포트의 정책금리 전제는 대부분 "기록 없음"이다.
- 해외 ETF 양도세는 다음 해 첫 거래일에 낸 것으로 계산한다. 실제 납부는 5월이다.
