"""리포트 공용 라벨, 가정 문구, 데이터 점검, 다음 분기 점검일.

월간은 paper/monthly.py, 분기 연령별은 paper/quarterly.py, 백테스트 총정리는 paper/recap.py가 만든다.
형식은 templates/에만 있다.
"""
from __future__ import annotations

import csv
import datetime as dt
from pathlib import Path


from paper import market
from paper.facts import AGE_LABEL, Fact, Facts, ReportError, _iso, _j, _md, _table, _won, render  # noqa: F401
from paper.engine import month_end
from paper.model import Market, Profile
from paper.rebalance import Bands
from paper.snapshot import ROOT

TEMPLATES = ROOT / "templates"
REPORTS = ROOT / "reports"
INDEX_LABEL = {"^GSPC": "S&P 500", "^IXIC": "나스닥 종합", "^KS11": "KOSPI", "^TNX": "미국 10년물 금리"}
CHECKS = ROOT / "data" / "checks.csv"

PROFILES = (Profile.CONSERVATIVE, Profile.MODERATE, Profile.AGGRESSIVE)
BENCH_LABEL = {"bench-sp500-krw": "S&P 500 원화 환산", "bench-kr-baseline": "원화 기준선(개인투자용 국채)"}
REASON_LABEL = {"band": "5/25 밴드 이탈", "quarterly": "분기 점검", "monthly_band": "월간 ±5%p 이탈",
                "contribution": "월 불입"}
POLICY_LABEL = {"daily_5_25_plus_quarterly": "매일 5/25 + 분기 점검(기본)", "monthly_flat_5": "월간 일괄 ±5%p",
                "quarterly_fixed": "분기 고정"}
CLASS_LABEL = {"equity": "주식", "bond": "채권", "cash": "현금", "usd_exposure": "달러 노출"}
CHECK_LABEL = {"dividend_unconfirmed": "국내 분배금 미확인", "dividend_mismatch": "국내 분배금 출처 간 불일치",
               "close_mismatch": "국내 종가 교차 확인 불일치", "fx_gap": "환율 교차 확인 차이",
               "missing_bar": "거래일 종가 없음", "calendar_mismatch": "거래소 캘린더와 데이터 불일치",
               "crosscheck_unavailable": "교차 확인 불가", "prices_changed": "확정 종가 재수신 값 상이"}


def _data_checks(y: int, m: int, path: Path = CHECKS) -> list[dict]:
    if not path.exists():
        return []
    with path.open(encoding="utf-8") as f:
        return [r for r in csv.DictReader(f) if r["date"][:7] == f"{y:04d}-{m:02d}"]


def _next_review(y: int, m: int, assumptions: dict) -> dt.date:
    """다음 분기 점검 평가일. 그달 미국·한국 중 마지막 거래일이다."""
    bands = Bands.from_config(assumptions["rebalance"])
    yy, mm = y, m
    while True:
        yy, mm = (yy + 1, 1) if mm == 12 else (yy, mm + 1)
        if bands.is_review(month_end(yy, mm)):
            return max(d for c in (Market.XNYS, Market.XKRX)
                       for d in market.sessions_between(dt.date(yy, mm, 1), month_end(yy, mm), c.value))


def _start_note(start: dt.date, y: int, m: int, first_buy: str | None, live: bool = True) -> str:
    lines = []
    if not live:
        lines.append(f"> 백테스트다. 2026년 11월 26일에 공개된 시리즈 배분안을 {start.year}년 {_md(start)}부터 같은 규칙으로 "
                     "과거에 적용한 가상 결과다. 당시 이 배분을 알고 운용할 수는 없었다.")
    if (start.year, start.month) == (y, m) and first_buy is not None:
        lines.append(f"> 이번 달이 가상투자 첫 달이다. 시작일은 {_md(start)}이고, 첫 미국·한국 공통 거래일인 "
                     f"{_md(_iso(first_buy))}에 시작금액과 첫 월 불입을 함께 넣었다.")
        if live:
            lines.append(f"> 시리즈 배분안은 2026년 11월 26일에 공개됐으므로, {m}월 성과의 대부분은 배분안 공개 전 기간이다. "
                         "같은 배분을 같은 규칙으로 앞당겨 적용한 결과로 읽는다.")
    return "\n>\n".join(lines)


def _assumptions(F, age, age_cfg, scenario, assumptions, snap, ports, label, holdings, y) -> str:
    cost = assumptions["costs"]["scenarios"][snap["cost_scenario"]]
    tax = assumptions["tax"]
    start_krw = F.won("start_krw", f"{AGE_LABEL[age]} 시작금액", age_cfg["start_krw"], "가정표 §1, 2024년 증권계좌 평균 × 1.2", verdict="⚠️")
    monthly = F.won("monthly_krw", f"{AGE_LABEL[age]} 월 불입(기본)", age_cfg["contribution_krw"][scenario], "가정표 §1 중 시나리오", verdict="⚠️")
    threshold = assumptions["financial_income_threshold_krw"]
    fin = max(ports[p]["financial_income_ytd_krw"] for p in PROFILES)
    fin_d = F.won("financial_income_ytd_max", f"{y}년 이자·배당 누계(세전, 3안 중 최대)", fin, "분배금 세전 + CMA 이자 세전, 개인투자용 국채 제외")
    fin_line = (f"- 금융소득 종합과세: {y}년 이자·배당 누계(세전)는 3안 중 최대 {_j(fin_d, '이다/다')}. 기준 2,000만원 "
                + ("아래다." if fin < threshold else "을 넘었다. 종합과세 계산은 이 모형에 없다.") + " 개인투자용 국채 이자는 분리과세라 뺐다.")
    long_enough = (_iso(ports[Profile.MODERATE]["as_of"]) - _iso(snap["start"])).days >= 365
    xirr = ", ".join(f"{label[p]} {F.pct(f'{p.value}.xirr', f'{label[p]} 누적 XIRR(연율)', ports[p]['returns']['xirr_cumulative'], '불입 음수, 평가액 양수의 연율 내부수익률')}"
                     for p in PROFILES if long_enough and ports[p]["returns"]["xirr_cumulative"] is not None)
    rb = assumptions["rates"]["kr_retail_bond_rate"][-1]["annual_pct"]
    cma = assumptions["rates"]["kr_cash_rate"][-1]["annual_pct"]
    return "\n".join([
        f"- 시작금액 {start_krw}, 월 불입 {monthly}은 공식 통계가 아닌 추정치다. 실제 개인의 금액이 아니다. 증권계좌 안의 투자 자산만 다룬다.",
        "- 가상투자이며 실제 매매가 아니다. 매수·매도·평가는 모두 확정 종가와 그날 원/달러 종가로 한다. 소수 단위 매수를 허용한다.",
        "- 원/달러는 네이버 원/달러 종가(서울 날짜별)다. 미국 D일 종가에는 같은 날짜 값을 쓴다. 한국 휴일이라 그 값이 없는 미국 거래일은 연휴 뒤 첫 영업일 값으로 정산한 것으로 본다. 국내 증권사가 휴일 해외 매매를 임시 환율로 결제한 뒤 첫 영업일 환율로 차액을 정산하는 방식을 따른 것이다.",
        f"- 월 불입은 매월 1일 이후 미국·한국이 모두 열리는 첫 거래일에 넣는다. 분배금은 원천징수(미국 {tax['us_dividend_withholding_rate']:.0%}, 국내 {tax['kr_dividend_rate']:.1%}) 후 다음 불입일에 재투자한다.",
        f"- 비용은 '{cost['label']}' 시나리오다. 국내 수수료 {cost['kr_commission_rate']:.4%}, 해외 수수료 {cost['us_commission_rate']:.2%}, 환전 스프레드 {cost['fx_spread_rate']:.1%}. 국내 ETF는 증권거래세가 없다. 증권사마다 다르므로 추정치다.",
        f"- 세금은 일반 규정 기준 추정치다. 해외 ETF 매매차익은 연 250만원 공제 후 {tax['foreign_etf_gain_rate']:.0%}를 다음 해 첫 거래일에 낸 것으로 계산한다. 실제 신고·납부는 다음 해 5월이다. 국내 주식형 ETF 매매차익은 비과세, 국내 채권형 ETF 매매차익은 {tax['kr_bond_etf_gain_rate']:.1%}다.",
        fin_line,
        f"- 개인투자용 국채 10년은 연 {rb}%(2026년 10~11월 발행 조건) 약정 이자로 쌓고 중도 매도하지 않는다. 원화 CMA·MMF는 연 {cma}%(가정)에서 이자소득세를 뺀다.",
        "- 국고채 3년 행은 시리즈 문서의 KODEX 국고채3년(114260) 대신 TIGER 국채3년(114820)으로 운용한다. 같은 국고채 3년물 ETF이고 분배금 이력을 확인할 수 있어서다. 비중과 역할은 같다.",
        "- QQQI 분배율 14.7%는 세전 추정치이며 원금 반환이 포함된다. 분배금은 매달 달라진다.",
        ("- 수익률은 시간가중수익률(TWR)이다. 불입 시점이 반영된 연율 내부수익률(XIRR)은 참고로 여기에만 싣는다: " + xirr + "."
         if xirr else "- 수익률은 시간가중수익률(TWR)이다. 연율 내부수익률(XIRR)은 시작 후 1년이 지나야 싣는다. 1년 미만 구간의 연율은 과장돼 보인다."),
        "- 과거 가상 성과는 미래 수익을 보장하지 않는다.",
    ])


def snapshot_path(month: str, source: str = "live") -> Path:
    return ROOT / "out" / source / "snapshots" / f"{month}.json"
