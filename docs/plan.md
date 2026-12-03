# 개발 계획

`docs/design.md`의 설계를 PR 6개로 나눠 쌓는다. 순서는 P1 → P2 → P3 → P4 → P5 → P6이고, 각 PR은 앞 PR 위에 쌓는다. 라이브 시작일을 2026-11-01로 당겨(운영자 결정 2026-12-02) 첫 실데이터 리포트는 2026년 11월분이고 지금 만들 수 있다.

## 이 문서 읽는 법

체크박스 하나가 작업 하나다. 각 박스는 그것을 확인하는 증거(테스트 실행, 파일, 로그 줄)를 적는다.

테스트만으로는 검증이 아니다. 각 PR은 단위 테스트와 실데이터 실행(live) 박스가 모두 체크돼야 끝난다. live 검증은 실제 데이터로 CLI를 돌려 산출물을 대조한다. 머지는 운영자가 한다.

## 공통

- [ ] 이 계획을 운영자에게 보이고 멈춘다. 운영자의 진행 지시 후에만 P1을 시작한다.
- [ ] `docs/design.md`의 미정 항목은 기본값으로 진행한다. 운영자가 바꾸면 설정값만 고친다.
- [ ] PR마다 `uv run pytest`가 통과하고, live 박스의 명령 출력과 산출물 경로를 PR 본문에 붙인다.

## 설정과 배분 추출 도구를 만든다 (P1)

**의존.** 없음.

**파일.**

- [x] `pyproject.toml`(uv, Python 3.12+, `yfinance==1.7.0`, `finance-datareader`(교차 확인용), `pandas-market-calendars`, `pyyaml`, `pytest`).
- [x] `paper/model.py`(Holding, Allocation 타입). Event 타입은 원장과 함께 P3에서 만든다.
- [x] `config/holdings.yaml`의 국고채 3년 행은 티커 114820, `series_ticker: 114260`, 대체 사유 메모를 가진다.
- [x] `tools/extract_allocations.py`(ETF 부록 §0 표 파서).
- [x] `config/holdings.yaml`, `config/allocations.yaml`(추출 결과, 행마다 출처 문서와 줄 번호), `config/assumptions.yaml`(원 스펙 §1 금액, 세금·비용, 정책, 시작일).

**만든다.**

- [x] 파서는 5개 ETF 부록의 §0 세 표를 읽어 15개 배분을 낸다. 수기 입력하지 않는다. 문서에 없는 값은 `null`과 메모로 남긴다.

**보인다.**

- [x] `uv run python tools/extract_allocations.py --check`가 "15 allocations, all sum to 100" 한 줄을 출력한다.

**검증, 단위.**

- [x] `tests/test_allocations.py`. 15개 합 100. 40대 보수 QQQI 3%, 원화 무위험 합 25%, 미국 35%(VOO 28 + SCHD 4 + QQQI 3), 한국·글로벌 20%. QQQI 틸트 50대 5/3/2, 60대 8/5/3, 20·30대 없음.
- [x] 같은 테스트에서 40대 보수 가중 분배율 약 2.9%, 가중 보수 약 0.06%가 표의 행 값에서 재현된다.
- [x] 추출 결과와 커밋된 YAML이 다르면 실패한다. 기준 문서가 바뀌면 바로 드러난다.

**검증, live.**

- [x] `~/project/briefing`의 실제 문서로 추출을 돌려 커밋된 YAML과 diff 0.

## 시세·환율·분배금 캐시를 만든다 (P2)

**의존.** P1.

**파일.**

- [x] `paper/market.py`(ystudio `sessions`, `yahoo.Gate` import 어댑터, 소스별 다운로드, 캐시).
- [x] `data/prices/*.csv`(심볼별 원시 종가), `data/dividends/*.csv`, `data/dividend_overrides.yaml`.
- [x] `docs/data-sources.md`에 `KRW=X`와 매매기준율 비교 결과를 추가한다.

**만든다.**

- [x] 9개 심볼 모두 Yahoo 원시 종가와 분배금을 한 번의 다운로드로 받는다. 국내 2종은 네이버(FDR)로 당일 종가와 역산 분배금을 교차 확인한다.
- [x] 종가 확정 판정은 `docs/data-sources.md`의 규칙을 따른다. 시장별 마감 시각 + 30분 이후의 바만 저장한다.
- [x] 캐시는 확정 바만 추가하고, 기존 값과 다른 값이 오면 덮지 않고 경고를 남긴다.
- [x] 분배금 우선순위는 오버라이드, Yahoo 순이다. 국내 종목은 네이버 역산값과 다르면 경고를 남긴다.
- [x] 캘린더상 거래일인데 유예 시간 후에도 두 소스 모두 바가 없으면 휴장으로 보고 "캘린더 불일치"를 로그에 남긴다.

**보인다.**

- [x] `uv run python -m paper fetch` 로그가 심볼별 마지막 확정일과 소스를 출력한다.

**검증, 단위.**

- [x] `tests/test_market.py`. 시각을 2026-12-02 12:00 PT로 고정하면 미국 당일 바가 확정에서 빠지고, 14:00 PT로 고정하면 들어간다. 2026-11-26은 XNYS 세션이 없고 XKRX 세션은 있다. 2026-12-31은 XKRX 휴장이다.
- [x] 네이버와 Yahoo 당일 종가가 다른 픽스처에서 원장 값은 Yahoo이고 불일치 플래그가 선다.
- [x] 114820 픽스처(11-26 원시 106,980, 수정 104,060)에서 역산 분배금이 2,920원이고, Yahoo 2,921원과 허용오차(분배금의 1%) 안이라 경고가 없다.
- [x] `tests/test_ystudio_contract.py`. `sessions.closes`, `sessions.last_closed`, `yahoo.Gate.call`, `yahoo.yfinance`가 import되고 시그니처가 맞다.

**검증, live.** 2026-12-02 20:27 UTC 실행. 환율 12-01 값은 그 시각 기준 미확정이라 11-27 값으로 대조했다.

- [x] 실제 fetch 후 2026-11-27, 2026-12-01 종가가 프로브 값과 같다. VOO 669.79 / 679.33, 069500 76,705 / 83,095, 114820 103,875 / 103,885, KRW=X 1,343.53 / 1,323.98.
- [x] fetch를 두 번 돌리면 두 번째는 새 행 0개.
- [x] 실호출로 114820의 2026-11-27 분배 2,921원과 069500의 2026-10-29 분배 136원이 분배 캐시에 들어간다.

## 원장 재생 엔진을 만든다 (P3)

**의존.** P2.

**파일.**

- [x] `paper/engine.py`(Event 타입, replay), `paper/returns.py`(TWR, 원금 대비, XIRR, 환율 분해), `paper/snapshot.py`.
- [x] `docs/state.md`(원장·스냅샷 스키마 1쪽).

**만든다.**

- [x] 2026-12-01부터 시장별 첫 거래일에 시작금액과 월 불입을 투입한다. 미국 종목 매수는 그날 미국 종가와 그날 확정 환율로 환전한다.
- [x] 현금흐름 리밸런싱(부족분 채우기), 분배금 원천징수 후 재투자, 발생 이자 일할 계산.
- [x] 정책은 아직 "매도 없음"만 넣는다. 매도 정책은 P4에서 넣는다.
- [x] 시작일과 출력 폴더를 인자로 받는다. `paper backtest --from 2025-01-01`은 같은 엔진으로 `out/backtest/`에 쓴다.

**보인다.**

- [x] `uv run python -m paper simulate`가 15줄(포트폴리오별 평가액, TWR)을 출력하고 `out/live/snapshots/2026-11.json`을 쓴다.

**검증, 단위.**

- [x] `tests/test_engine.py`. 고정 가격 픽스처로 12월을 손계산과 대조한다. 평가액이 원 단위까지 일치한다.
- [x] 불입 0, 분배 0일 때 TWR이 가격 변동만으로 설명된다.
- [x] 행별 기여의 합이 기간 TWR과 1e-12 안에서 같고, 하루 구간의 환율 몫·교차항이 정의식과 같다. (1 + 원화 TWR) = (1 + 달러 TWR) × 환율비가 성립한다.
- [x] 같은 입력으로 두 번 돌린 원장이 바이트 단위로 같다.

**검증, live.**

- [x] `paper backtest --from 2025-01-01`이 2025-01 ~ 2026-11 스냅샷 23개를 쓴다. 40대 보수안 2025-01 월말 평가액을 엔진 코드 없이 CSV에서 따로 계산해 대조했다. 67,395,725원으로 원 단위까지 같다.
- [x] 실데이터로 2026-11-01부터 돌리고, 40대 보수안 11월 말 평가액을 엔진 코드 없이 CSV에서 따로 계산해 대조했다. 65,943,154원으로 원 단위까지 같다(P4의 CMA 세후 이자 반영 후).
- [x] 전체 재계산 시간을 측정해 `docs/design.md`의 "1초 안팎" 추정을 실측값(0.98초)으로 바꾼다.

## 리밸런싱 정책과 비교를 만든다 (P4)

**의존.** P3.

**파일.**

- [x] `paper/rebalance.py`(밴드 판정, 세 정책), `paper/costs.py`(수수료, 환전, 세금), `paper/compare.py`(라이브·백테스트 비교 표).

**만든다.**

- [x] 매 거래일 종가로 10개 행 드리프트를 계산한다. 핵심(목표 ≥ 20%)은 ±5%p, 위성(< 20%)은 상대 ±25%로 판정한다.
- [x] T일 발동이면 T+1 거래일 종가로 목표 비중 복귀 매매를 낸다. 개인투자용 국채는 매도하지 않는다.
- [x] 분기 점검월(2·5·8·11월) 말 평가 후 다음 달 첫 거래일에 점검 매매를 낸다.
- [x] 세 정책을 같은 엔진으로 돌려 순수익률(비용·세금 후), 회전율, 최대 이탈을 낸다. 백테스트는 2025-01-01 시작 구간이다.

**보인다.**

- [x] `uv run python -m paper compare --from 2025-01-01`이 15 × 3 표를 출력하고 `out/compare-2025-01-01.json`을 쓴다.

**검증, 단위.**

- [x] `tests/test_rebalance.py` 경계값. 목표 55%에서 59.9% 미발동, 60.1% 발동. 목표 3%에서 3.7% 미발동, 3.8% 발동. 목표 20%는 ±5%p 규칙.
- [x] 드리프트가 밴드 안인 달에는 매도 주문 0. 분기 점검월에는 밴드와 무관하게 점검 이벤트가 생긴다.
- [x] 해외 양도세가 연 250만원 공제 후 22%로, 연도별로 따로 계산된다.

**검증, live.**

- [x] 라이브 구간과 백테스트를 실데이터로 돌려 연간 발동 횟수를 출력한다. 원 스펙의 "연 1~4회" 예상과 다르면 그 수치를 그대로 리포트에 싣는다. 실측은 기본 정책 연 5.8~6.8회(분기 점검 3.7회 + 밴드 2~3회)이고 `docs/design.md`에 적었다.

## 연령별 리포트 5개를 만든다 (P5)

**의존.** P4.

**파일.**

- [x] `templates/age-monthly-report-template.md`(포맷 전부, 숫자·표·서술은 `{{플레이스홀더}}`).
- [x] `paper/report.py`, `paper/guards.py`(남은 플레이스홀더, 금지어, 다른 연령 숫자 혼입 검사).
- [x] `reports/age-portfolio-monthly-{20s..60s}-YYYY-MM.md`, 같은 이름의 `.facts.json`.

**만든다.**

- [x] 스냅샷만 읽어 템플릿을 채운다. 섹션 순서, 제목, 라벨은 템플릿에만 있다.
- [x] 각 파일 끝에 `## 검증 대조표`, 부록(가정·한계), 고정 라벨을 넣는다. 국내 분배금 "미확인"과 종가 교차 확인 불일치도 대조표에 표시한다. 부록에 114260 → 114820 대체 사실을 적는다.
- [x] 분기 점검월에는 `inputs/quarterly/YYYY-MM.yaml`과 규칙 비교 표를 넣는다. 입력 파일이 없으면 실패한다. 라이브 첫 점검월은 2027-02다(형식은 `inputs/quarterly/example.yaml`).
- [x] 백테스트 리포트 템플릿(`templates/age-backtest-report-template.md`)으로 연령별 5개 파일을 만든다. 기간 수익률, 월별 경로, 리밸런싱 발동 내역, 세 가지 한계를 싣는다.

**보인다.**

- [x] `uv run python -m paper report --month 2026-11`이 5개 경로를 출력한다. 시작일 변경으로 첫 월이 11월이다.

**검증, 단위.**

- [x] `tests/test_report.py`. 남은 `{{...}}` 0. 템플릿의 섹션 제목 하나를 바꾸면 코드 수정 없이 출력이 바뀐다. 40대 파일에 다른 연령 포트폴리오 id가 없다. 금지어(`Andy`, `GitHub`, 권유 표현) 0건.
- [x] 파일당 숫자 3개를 스냅샷 JSON에서 다시 계산해 대조한다.

**검증, live.**

- [x] 2026-11월분을 실데이터로 생성했다(`reports/age-portfolio-monthly-*-2026-11.md`).
- [ ] 40대 파일로 ystudio `/draft`를 돌려 `draft.py check`가 통과하는지 본다. `check`는 `/draft`가 쓴 대본 파일을 검사하고, 대본은 사람 승인 단계를 거친다. 그래서 P5에서는 돌리지 않았다. 대신 `guards.py`가 `draft.py`의 비공개 용어 목록을 그대로 import해 리포트 단계에서 같은 검사를 한다.

## 배치와 게시를 연결한다 (P6)

**의존.** P5. 월 1회 배치로 줄였다(운영자 결정 2026-12-02, 월중 속보 에피소드 없음).

**파일.**

- [x] `paper/batch.py`(`paper run`), `paper/publish.py`, `tools/launchd.sh`. CLI는 `paper/__main__.py` 하나다(`fetch`, `simulate`, `backtest`, `compare`, `report`, `run`).
- [x] `README.md`, `CHANGELOG.md`.

**만든다.**

- [x] `paper run`은 fetch, 재생, 전월 리포트, publish 순서로 돈다. 로그는 `out/logs/YYYY-MM-DD.log`다.
- [x] publish는 `~/project/briefing/research/age-planning/monthly/`에 쓰고 그 파일만 커밋한다. `publish.push`가 true일 때만 푸시한다.
- [x] launchd는 매월 2일과 3일 14:30(로컬)에 실행한다.
- [x] 교차 확인을 실행 사이 전 구간으로 넓혔다(네이버 환율 페이지 넘김, 국내 종가 전 구간 대조).

**보인다.**

- [x] `tools/launchd.sh status`에 잡이 보인다(2026-12-02 설치, `state = not running`, 다음 실행 2027-01-02).

**검증, 단위.**

- [x] `tests/test_cli.py`. `run`을 연속 두 번 돌리면 두 번째는 변경 0, briefing 커밋 0. 다른 파일이 스테이징돼 있어도 리포트 파일만 커밋한다. 월말 미확정이면 리포트를 건너뛴다.

**검증, live.**

- [x] `tools/launchd.sh print | plutil -lint -` 통과.
- [x] 수동 실행 로그에 fetch, replay, report, publish 성공 줄이 있다(`out/logs/2026-12-02.log`).
- [x] 첫 실행에서 2026-11월분 5개 리포트와 facts.json 5개가 briefing에 로컬 커밋됐다(`4ea5f58`, 푸시 안 함). 두 번째 실행은 `publish no change`. 운영자가 확인한 뒤 push를 켠다.
- [ ] 2027-01-02 launchd 첫 자동 실행 로그 확인.

## 마무리

- [x] 위 박스가 증거와 함께 체크됐다. 남은 것은 40대 `/draft check`(P5)와 첫 자동 실행 확인이다.

## 리포트 v2와 연도별 시리즈 (P7)

**의존.** P6. 운영자 결정 2026-12-02. briefing 샘플 템플릿과 합치고, 2025-01부터 한 시리즈로 낸다.

- [x] `start_date` 2025-01-01, `live_from` 2026-12-01. 라이브 분기 점검 시작 설정(`live_reviews_from`)은 없앴다.
- [x] 리포트를 `reports/<연도>/`, briefing `monthly/<연도>/`에 쓴다.
- [x] 템플릿 v2(11개 슬라이드). 시장 리뷰(Yahoo 지수 4개 + 선택 입력), 기여도 표, 리스크 지표.
- [x] 리뷰 지적 반영. 시작 연도 연초 대비 열 합침, 기준선 연초 대비 열, 백테스트 달의 트리거 문장 제거, 같은 규칙 비교 표 생략, 1년 미만 XIRR 생략.
- [x] publish가 푸시 전에 원격을 따라잡는다.
- [x] 2025-01, 2025-02 리포트 생성. 운영자 리뷰 대기.
- [x] 2025-01 ~ 2026-11 생성(`reports/2025/`, `reports/2026/`, 차트 포함). 다시 생성해도 바이트가 같다.
- [x] briefing의 예전 위치 2026-11 파일을 지우고 연도 폴더로 로컬 커밋했다(푸시 안 함).
- [ ] Yahoo와 네이버 환율이 1.5% 넘게 다른 22일의 원인 확인.


## 리포트 재편과 리서치 단계 (P8)

**의존.** P7. 운영자 결정 2026-12-02. 연령별 월간 5편을 통합 월간 1편과 분기 연령별 5편으로 바꾸고, 시장 사건을 출처와 함께 자동으로 채운다.

- [x] P8a. 이야기 후보 모델(`paper/story.py`), 통합 월간 템플릿과 빌더(`paper/monthly.py`), 히트맵·경로 차트.
- [x] P8b. 리서치 단계(`paper/research.py`). 헤드리스 수집, 결정적 검증 게이트, 배치 연결. 리서치가 실패해도 리포트가 나온다(`tests/test_cli.py`).
- [x] P8c. 분기 연령별 리포트(`paper/quarterly.py`). 옛 연령별 월간 빌더와 템플릿, `inputs/quarterly/` 손 입력을 지웠다. 전제는 `data/rates/` 캐시에서 온다.
- [x] 기준일 이후 데이터 금지. 게시일·수정일 게이트, 사후 표현 검사, 잘라내기 불변 테스트(`tests/test_lookahead.py`). 스냅샷 `pending_rebalances[].executed` 누출을 고쳤다.
- [x] P8d. 23개월 리서치 백필(`inputs/monthly/2025-01.yaml` ~ `2026-11.yaml`). 사건 64/69, 일정 33/53, 견해 15/16 통과. 통과한 사건 요약 64건을 사람이 읽어 사후 표현이 없음을 확인했다.
- [x] P8d. 보관용 월간 23편, 분기 40편, 총정리 1편 생성(`reports/2025/`, `reports/2026/`, `reports/backtest/`). 2026-11 월간을 다시 만들어도 바이트가 같다.
- [x] `uv run pytest` 147개 통과.
- [x] briefing `monthly/2025`, `monthly/2026`의 옛 연령별 파일을 새 파일로 교체했다(`70870c5`, 로컬 커밋, 푸시 안 함). 복사본이 `reports/`와 바이트까지 같다.
- [x] 총정리 리포트를 briefing `monthly/backtest/`에 게시했다(같은 커밋).
- [x] briefing 스펙(`age-portfolio-monthly-report-script-prompts.md`)에 구성 변경 블록을 넣고 파일 경로 줄을 고쳤다(`daf56bc`, 로컬 커밋).
- [ ] 2026-11 통합 월간으로 ystudio `/draft new`를 로컬에서 돌려 초안과 `draft.py check` 경고(`visuals:`, `thin:`, `repeat:`)를 본다. import는 하지 않는다.
