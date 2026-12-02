# ystudio-paper-trading

연령별 포트폴리오 시리즈의 예시 배분 15개(5연령 × 보수·중립·공격)를 가상 운용한다. 매월 연령별 리포트 5개를 만들어 ystudio 에피소드의 소스로 쓴다. 설계는 `docs/`에 있다.

## 실행

```
uv sync
uv run playwright install chromium             # 차트 PNG를 굽는 브라우저(한 번)
uv run python -m paper run                     # 월 배치: fetch, 재생, 전월 리포트, briefing 게시
uv run python -m paper fetch                   # 확정 종가·분배금을 data/에 추가
uv run python -m paper simulate                # 라이브(start_date부터) 재생 → out/live/
uv run python -m paper report --month 2026-11  # 연령별 리포트 5개와 차트 SVG·PNG → reports/
uv run python -m paper backtest --from 2025-01-01
uv run python -m paper report --backtest backtest-2025-01-01
uv run python -m paper compare --from 2025-01-01
uv run pytest
```

## 월간 절차

`tools/launchd.sh install`이 매월 2일과 3일 14:30(로컬)에 `paper run`을 건다. 한 번 실행은 다음 순서로 돈다.

1. 확정 종가·분배금을 받고 네이버로 교차 확인한다. 경고는 `data/checks.csv`에 남는다.
2. 시작일부터 전부 다시 계산한다. 매일 종가로 5/25 밴드를 판정한다.
3. 전월 말이 확정됐으면 `reports/`에 리포트 5개와 `.facts.json`, 연령마다 차트 2장(`-value`, `-composition`)을 SVG와 PNG로 쓴다. PNG는 ystudio `engine/assets/illustrate.py`의 `render_png`로 굽는다.
4. briefing의 `research/age-planning/monthly/`에 같은 폴더로 복사하고 그 파일만 커밋한다. 리포트는 차트를 파일 이름만으로 링크한다. 푸시는 `publish.push: true`일 때만 한다.

차트 PNG는 ystudio 에피소드 슬라이드에 그대로 넣는다. ystudio에서 `python engine/assets/research_image.py add out/draft/<slug> <name> --image-file <briefing>/research/age-planning/monthly/<연도>/age-portfolio-monthly-<연령>-YYYY-MM-value.png --publisher "..."`로 추가한다. `/draft`는 PNG·JPEG만 받으므로 SVG는 넣지 않는다.

같은 달을 다시 돌려도 결과가 같고, briefing 커밋도 생기지 않는다. 로그는 `out/logs/YYYY-MM-DD.log`다. 상태 확인은 `tools/launchd.sh status`, 제거는 `tools/launchd.sh uninstall`이다.

분기 점검월(라이브는 2027-02부터 2·5·8·11월)에는 `inputs/quarterly/YYYY-MM.yaml`이 있어야 리포트가 만들어진다. 형식은 `inputs/quarterly/example.yaml`이다.

## 설정 바꾸기

모두 `config/assumptions.yaml`이다.

- 시작금액·월 불입: `ages.<연령>.start_krw`, `contribution_krw`, 기본 시나리오 `contribution_scenario`.
- 리밸런싱: `rebalance.policy`(`daily_5_25_plus_quarterly`, `monthly_flat_5`, `quarterly_fixed`), 밴드 폭, `review_months`.
- 시작일과 라이브 전환: `start_date`(2025-01-01), `live_from`(2026-12-01). 그 전 달 리포트는 백테스트로 표기한다.
- 월별 시장 메모(선택): `inputs/monthly/YYYY-MM.yaml`의 `notes`, `views`. 항목마다 `source`가 있어야 한다.
- 비용: `costs.scenario`(`low`, `base`, `high`)와 각 요율.
- 게시: `publish.briefing_dir`, `publish.push`.

배분 표는 시리즈 문서에서 `tools/extract_allocations.py`로 만든다. 손으로 고치지 않는다.

## 한계

- 시작금액·월 불입·비용·세율은 추정치다. 가상투자이며 실제 매매가 아니다.
- 국고채 3년 행은 114260 대신 114820을 쓴다(`docs/data-sources.md`).
- 개인투자용 국채와 CMA는 약정 이자로 쌓는다. 백테스트 구간에도 현재 금리를 쓴다.
- 해외 ETF 양도세는 다음 해 첫 거래일에 낸 것으로 계산한다. 실제 납부는 5월이다.
