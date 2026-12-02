"""월간 스냅샷에서 연령별 리포트 5개를 만든다.

형식(섹션 순서, 제목, 고정 문구)은 templates/에만 있다. 이 모듈은 {{플레이스홀더}}에 들어갈 표와 문장만 만든다.
본문의 숫자는 모두 Facts를 거친다. 그래서 같은 숫자가 파일 끝 검증 대조표와 .facts.json에 한 행씩 남는다.
"""
from __future__ import annotations

import csv
import datetime as dt
import json
import re
from dataclasses import asdict, dataclass
from pathlib import Path

import yaml

from paper import charts, guards, market
from paper.engine import month_end, water_fill
from paper.model import AGES, Market, Profile, load_holdings
from paper.rebalance import Bands
from paper.snapshot import ROOT, load_assumptions

TEMPLATES = ROOT / "templates"
REPORTS = ROOT / "reports"
INPUTS = ROOT / "inputs" / "quarterly"
MONTHLY_INPUTS = ROOT / "inputs" / "monthly"
INDEX_LABEL = {"^GSPC": "S&P 500", "^IXIC": "나스닥 종합", "^KS11": "KOSPI", "^TNX": "미국 10년물 금리"}
CHECKS = ROOT / "data" / "checks.csv"

AGE_LABEL = {"20s": "20대", "30s": "30대", "40s": "40대", "50s": "50대", "60s": "60대 이상"}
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
QUARTERLY_KEYS = ("as_of", "fx_outlook_range", "bok_rate", "fed_rate", "kr_treasury_3y_yield", "views",
                  "outlook_changed", "sources")


class ReportError(RuntimeError):
    pass


@dataclass(frozen=True)
class Fact:
    id: str
    label: str
    value: float | str
    unit: str
    display: str
    as_of: str
    basis: str
    verdict: str = "✅"


def _won(x: float) -> str:
    if abs(x) >= 1_000_000:
        return f"{x / 10_000:,.0f}만원"
    return f"{x:,.0f}원"


class Facts:
    """본문 숫자의 유일한 출처. 같은 id를 다른 값으로 두 번 넣으면 실패한다."""

    def __init__(self, age: str, as_of: str):
        self.prefix, self.as_of, self.rows = f"art.age{age[:2]}", as_of, {}

    def _add(self, name, label, value, unit, display, basis, verdict="✅", as_of=None) -> str:
        fid = f"{self.prefix}.{name}"
        fact = Fact(fid, label, value, unit, display, as_of or self.as_of, basis, verdict)
        if fid in self.rows and self.rows[fid] != fact:
            raise ReportError(f"fact {fid} redefined")
        self.rows[fid] = fact
        return display

    def pct(self, name, label, ratio, basis, signed=True, digits=2) -> str:
        v = round(ratio * 100, digits) + 0.0  # -0.0 방지
        return self._add(name, label, v, "%", f"{v:+.{digits}f}%" if signed and v else f"{v:.{digits}f}%", basis)

    def pp(self, name, label, value, basis, signed=True) -> str:
        digits = 3 if 0 < abs(value) < 0.005 else 2  # 0.00%p로 보이는 작은 값도 부호와 크기가 보이게
        v = round(value, digits)
        return self._add(name, label, v, "%p", f"{v:+.{digits}f}%p" if signed and v else f"{abs(v) if not v else v:.{digits}f}%p", basis)

    def won(self, name, label, krw, basis, signed=False, verdict="✅") -> str:
        v = round(krw)
        d = _won(v)
        if signed and v > 0:
            d = "+" + d
        return self._add(name, label, v, "원", d, basis, verdict)

    def rate(self, name, label, krw_per_usd, basis, as_of=None) -> str:
        v = round(krw_per_usd, 2)
        return self._add(name, label, v, "원", f"{v:,.1f}원", basis, as_of=as_of)

    def count(self, name, label, n, basis, word="건") -> str:
        return self._add(name, label, n, "count", f"{n}{word}", basis)

    def date(self, name, label, d: str, basis) -> str:
        y, m, dd = (int(x) for x in d.split("-"))
        return self._add(name, label, d, "date", f"{y}년 {m}월 {dd}일", basis)

    def table(self) -> str:
        lines = ["| id | 항목 | 값 | 단위 | 표시 | 기준일 | 산출 근거 | 판정 |", "|---|---|---|---|---|---|---|---|"]
        for f in self.rows.values():
            lines.append(f"| `{f.id}` | {f.label} | {f.value} | {f.unit} | {f.display} | {f.as_of} | {f.basis} | {f.verdict} |")
        return "\n".join(lines)


_DIGIT_BATCHIM = {"0": "ㅇ", "1": "ㄹ", "3": "ㅁ", "6": "ㄱ", "7": "ㄹ", "8": "ㄹ"}
_LETTER_BATCHIM = {"L": "ㄹ", "M": "ㅁ", "N": "ㄴ", "R": "ㄹ"}


def _final(word: str) -> str | None:
    """읽었을 때 마지막 음절의 받침. 없으면 None."""
    w = word.rstrip(") ")
    c = w[-1]
    if "가" <= c <= "힣":
        jong = (ord(c) - 0xAC00) % 28
        return None if jong == 0 else ("ㄹ" if jong == 8 else "x")
    if c.isdigit():
        return _DIGIT_BATCHIM.get(c)
    return _LETTER_BATCHIM.get(c.upper())  # %(퍼센트), %p(포인트)는 받침 없음


def _j(word: str, pair: str) -> str:
    """조사를 붙인다. pair는 '받침 있음/없음' 꼴(은/는, 이/가, 을/를, 이다/다, 으로/로)."""
    with_, without = pair.split("/")
    fin = _final(word)
    if pair == "으로/로" and fin == "ㄹ":
        return word + without
    return word + (with_ if fin else without)


def _table(header: list[str], rows: list[list[str]]) -> str:
    return "\n".join(["| " + " | ".join(header) + " |", "|" + "---|" * len(header)]
                     + ["| " + " | ".join(r) + " |" for r in rows])


def _md(d: dt.date) -> str:
    return f"{d.month}월 {d.day}일"


def _iso(s: str) -> dt.date:
    return dt.date.fromisoformat(s)


def render(template: str, values: dict[str, str]) -> str:
    template = re.sub(r"<!--.*?-->\n?", "", template, flags=re.S)
    out = re.sub(r"\{\{([A-Z_]+)\}\}", lambda m: values.get(m.group(1), m.group(0)), template)
    return re.sub(r"\n{3,}", "\n\n", out)


def _data_checks(y: int, m: int, path: Path = CHECKS) -> list[dict]:
    if not path.exists():
        return []
    with path.open(encoding="utf-8") as f:
        return [r for r in csv.DictReader(f) if r["date"][:7] == f"{y:04d}-{m:02d}"]


def _monthly_inputs(key: str) -> dict | None:
    """선택 입력. 그달 매크로·실적 메모(notes)와 엇갈리는 견해(views). 항목마다 출처가 있어야 한다."""
    path = MONTHLY_INPUTS / f"{key}.yaml"
    if not path.exists():
        return None
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    for item in data.get("notes", []) + data.get("views", []):
        if not item.get("source"):
            raise ReportError(f"{path.name}의 항목에 source가 없다: {item}")
    return data


def _quarterly_inputs(key: str) -> dict:
    path = INPUTS / f"{key}.yaml"
    if not path.exists():
        raise ReportError(f"분기 점검월 리포트에는 inputs/quarterly/{path.name}가 필요하다")
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    missing = [k for k in QUARTERLY_KEYS if k not in data]
    if missing:
        raise ReportError(f"{path.name}에 {', '.join(missing)} 항목이 없다")
    return data


def build(snap: dict, age: str, assumptions: dict | None = None, holdings=None,
          checks: list[dict] | None = None, quarterly: dict | None = None) -> tuple[str, list[Fact]]:
    """스냅샷 하나와 연령 하나로 리포트 본문과 사실 목록을 만든다."""
    assumptions = assumptions or load_assumptions()
    holdings = holdings or load_holdings()
    if not snap["complete"]:
        raise ReportError(f"{snap['month']} 스냅샷이 아직 완결되지 않았다(월말 종가 미확정)")
    y, m = (int(x) for x in snap["month"].split("-"))
    ports = {p: snap["portfolios"][f"{age}-{p.value}"] for p in PROFILES}
    first = ports[Profile.MODERATE]
    held = [h for h in holdings if any(h in ports[p]["weights"] for p in PROFILES)]
    as_of = first["as_of"]
    F = Facts(age, as_of)
    label = {p: p.label + "안" for p in PROFILES}
    names = {hid: h.name for hid, h in holdings.items()}
    start = _iso(snap["start"])
    age_cfg = assumptions["ages"][age]
    scenario = snap["scenario"]
    v: dict[str, str] = {"AGE_LABEL": AGE_LABEL[age], "YEAR": str(y), "MONTH": str(m)}
    live = snap.get("live", True)
    issued = dt.date(y + (m == 12), m % 12 + 1, 2)
    v["ISSUED"] = f"{issued.year}년 {_md(issued)}" if live else "백테스트 소급 작성"
    v["AS_OF"] = F.date("as_of", "평가 기준일(확정 종가)", as_of, "월말 마지막 거래일")
    v["PERIOD"] = f"{start.year}년 {_md(start)} ~ {y}년 {_md(_iso(as_of))}" + ("" if live else " (백테스트)")
    monthly_in = _monthly_inputs(snap["month"])

    fx = snap["markets"]["fx"]
    v["FX_CLOSE"] = F.rate("fx_close", "월말 원/달러", fx["close"], "Yahoo KRW=X 월말 종가")

    # 수익률
    first_year = start.year == y
    ret_rows = []
    for p in PROFILES:
        s, n = ports[p], p.value
        r = s["returns"]
        ret_rows.append([
            label[p],
            F.won(f"{n}.value", f"{label[p]} 평가액", s["value_krw"], "월말 종가 평가액"),
            F.won(f"{n}.contributed", f"{label[p]} 누적 불입", s["contributed_krw"], "시작금액 + 월 불입 합"),
            F.won(f"{n}.gain", f"{label[p]} 원금 대비 손익", s["gain_krw"], "평가액 − 누적 불입", signed=True),
            F.pct(f"{n}.return_month_krw", f"{label[p]} 이번 달 수익률(원화)", r["month"]["krw"], "일별 TWR 연결"),
            F.pct(f"{n}.return_month_usd", f"{label[p]} 이번 달 수익률(달러)", r["month"]["usd"], "평가액 ÷ 환율의 일별 TWR"),
            *([] if first_year else [F.pct(f"{n}.return_ytd_krw", f"{label[p]} 연초 대비 수익률(원화)", r["ytd"]["krw"], "일별 TWR 연결")]),
            F.pct(f"{n}.return_cum_krw", f"{label[p]} 누적 수익률(원화)", r["cumulative"]["krw"], "시작일부터 일별 TWR 연결"),
            F.pct(f"{n}.return_cum_usd", f"{label[p]} 누적 수익률(달러)", r["cumulative"]["usd"], "시작일부터 달러 TWR"),
        ])
    cum_head = ["누적=연초 대비(원화)", "누적(달러)"] if first_year else ["연초 대비(원화)", "누적(원화)", "누적(달러)"]
    v["RETURNS_TABLE"] = _table(["성향", "평가액", "누적 불입", "원금 대비 손익", "이번 달(원화)", "이번 달(달러)", *cum_head],
                                ret_rows)
    if first_year:
        v["RETURNS_TABLE"] += f"\n\n- 시작 연도라 연초 대비가 누적과 같다(시작일 {y}년 {_md(start)})."
    month_ret = {p: ports[p]["returns"]["month"]["krw"] for p in PROFILES}
    best, worst = max(PROFILES, key=month_ret.get), min(PROFILES, key=month_ret.get)
    disp = {p: F.rows[f"{F.prefix}.{p.value}.return_month_krw"].display for p in PROFILES}
    if all(x < 0 for x in month_ret.values()):
        v["RETURNS_HEADLINE"] = f"3안 모두 내렸고 {label[best]}이 가장 덜 내렸다({disp[best]})"
    elif all(x > 0 for x in month_ret.values()):
        v["RETURNS_HEADLINE"] = f"3안 모두 올랐고 {label[best]}이 가장 많이 올랐다({disp[best]})"
    else:
        v["RETURNS_HEADLINE"] = f"{label[best]} {disp[best]}, {label[worst]} {disp[worst]}로 갈렸다"

    # 기준선
    bench = snap["benchmarks"]
    bdisp = {}
    for bid, b in bench.items():
        key = bid.removeprefix("bench-").replace("-", "_")
        bdisp[bid] = (F.pct(f"bench.{key}.month", f"{BENCH_LABEL[bid]} 이번 달", b["month"], "같은 엔진, 1억원 일시 투자"),
                      *([] if first_year else [F.pct(f"bench.{key}.ytd", f"{BENCH_LABEL[bid]} 연초 대비", b["ytd"], "같은 엔진, 전년말부터")]),
                      F.pct(f"bench.{key}.cum", f"{BENCH_LABEL[bid]} 누적", b["cumulative"], "같은 엔진, 시작일부터"))
    rows = [[label[p], disp[p],
             *([] if first_year else [F.rows[f"{F.prefix}.{p.value}.return_ytd_krw"].display]),
             F.rows[f"{F.prefix}.{p.value}.return_cum_krw"].display] for p in PROFILES]
    rows += [[BENCH_LABEL[bid], *bdisp[bid]] for bid in bench]
    v["BENCHMARK"] = _table(["구분", "이번 달(원화)", *(["누적=연초 대비(원화)"] if first_year else ["연초 대비(원화)", "누적(원화)"])],
                            rows)
    sp, kr = bench["bench-sp500-krw"]["month"], bench["bench-kr-baseline"]["month"]
    above_sp = sum(month_ret[p] > sp for p in PROFILES)
    above_kr = sum(month_ret[p] > kr for p in PROFILES)
    v["BENCHMARK_HEADLINE"] = (f"S&P 500 원화 환산({bdisp['bench-sp500-krw'][0]})보다 나은 안 {above_sp}개, "
                               f"원화 기준선({bdisp['bench-kr-baseline'][0]})보다 나은 안 {above_kr}개")

    # 환율
    prev_fx = F.rate("fx_prev_close", "전월말 원/달러", fx["prev_close"], "Yahoo KRW=X 전월말 종가")
    fx_chg = F.pct("fx_change", "원/달러 월간 변화율", fx["change"], "월말 ÷ 전월말 − 1")
    fx_rows, fx_effects = [], []
    for p in PROFILES:
        s, n = ports[p], p.value
        a = s["attribution_month"]
        fx_effects.append(100 * (a["fx"] + a["cross"]))
        fx_rows.append([label[p], disp[p],
                        F.pp(f"{n}.attr_local", f"{label[p]} 현지 가격 몫", 100 * a["local"], "일별 기여 연결, 환율 고정"),
                        F.pp(f"{n}.attr_fx", f"{label[p]} 환율 몫", 100 * a["fx"], "보유 단위 × 전일 가격 × 환율 변화"),
                        F.pp(f"{n}.attr_cross", f"{label[p]} 교차항", 100 * a["cross"], "가격 변화 × 환율 변화"),
                        F.pct(f"{n}.usd_exposure", f"{label[p]} 달러 노출 비중", s["classes"]["usd_exposure"]["actual_pct"] / 100,
                              "월말 평가액 기준", signed=False, digits=1)])
    v["FX_EFFECT"] = (f"원/달러는 전월말 {prev_fx}에서 월말 {_j(v['FX_CLOSE'], '으로/로')} {fx_chg} 움직였다. "
                      "원화 수익률은 현지 가격 몫, 환율 몫, 교차항의 합이다.\n\n"
                      + _table(["성향", "원화 수익률", "현지 가격 몫", "환율 몫", "교차항", "달러 노출"], fx_rows))
    lo, hi = min(fx_effects), max(fx_effects)
    v["FX_HEADLINE"] = (f"원/달러 {fx_chg}, 환율이 원화 수익률을 {lo:+.2f}~{hi:+.2f}%p 바꿨다"
                        if abs(hi - lo) >= 0.005 else f"원/달러 {fx_chg}, 환율이 원화 수익률을 {lo:+.2f}%p 바꿨다")
    F.pp("fx_effect_min", "환율 몫+교차항 최소(3안)", lo, "attr_fx + attr_cross")
    F.pp("fx_effect_max", "환율 몫+교차항 최대(3안)", hi, "attr_fx + attr_cross")

    # 원인
    mk = {hid: x for hid, x in snap["markets"].items() if hid in held}
    mk_rows = []
    for hid, x in sorted(mk.items(), key=lambda kv: kv[1]["change"]):
        mk_rows.append([names[hid], f"{x['prev_close']:,.2f}", f"{x['close']:,.2f}",
                        F.pct(f"move.{hid}", f"{names[hid]} 월간 현지 종가 변화", x["change"],
                              f"{x['ticker']} 월말 ÷ 전월말 종가 − 1(분배 제외)")])
    lines = [_table(["종목", "전월말 종가", "월말 종가", "현지 변화"], mk_rows), ""]
    big = max(mk, key=lambda h: abs(mk[h]["change"]))
    for p in PROFILES:
        won = ports[p]["attribution_month"]["by_holding_krw"]
        rows_ = {h: w for h, w in won.items() if h in names}
        top, low = max(rows_, key=rows_.get), min(rows_, key=rows_.get)
        t = F.won(f"{p.value}.top_contrib", f"{label[p]} 이번 달 기여 1위 금액({names[top]})", rows_[top],
                  "행별 일별 손익 합", signed=True)
        b = F.won(f"{p.value}.bottom_contrib", f"{label[p]} 이번 달 기여 최하위 금액({names[low]})", rows_[low],
                  "행별 일별 손익 합", signed=True)
        lines.append(f"- **{label[p]}.** 가장 크게 더한 행은 {names[top]}({t}), 가장 크게 뺀 행은 {_j(f"{names[low]}({b})", '이다/다')}.")
    lines.append("- 개인투자용 국채와 원화 CMA·MMF는 가격이 없고 약정 이자로만 쌓인다(CMA는 이자소득세 15.4% 차감 후).")
    v["RETURN_DRIVERS"] = "\n".join(lines)
    v["DRIVERS_HEADLINE"] = f"{_j(names[big], '이/가')} 한 달 {F.rows[f'{F.prefix}.move.{big}'].display}로 가장 크게 움직였다"

    # 시장
    idx = snap["markets"].get("indices", {})
    mrows = []
    for sym, x in idx.items():
        key = sym.lstrip("^").lower()
        if sym == "^TNX":
            mrows.append([INDEX_LABEL[sym], F.pct(f"mkt.{key}.close", f"{INDEX_LABEL[sym]} 월말", x["close"] / 100, f"Yahoo {sym}", signed=False),
                          F.pp(f"mkt.{key}.change", f"{INDEX_LABEL[sym]} 월간 변화", x["change_pp"], f"Yahoo {sym} 월말 − 전월말")])
        else:
            mrows.append([INDEX_LABEL[sym], f"{x['close']:,.2f}",
                          F.pct(f"mkt.{key}.change", f"{INDEX_LABEL[sym]} 월간 변화", x["change"], f"Yahoo {sym} 월말 ÷ 전월말 − 1")])
    mrows.append(["원/달러", v["FX_CLOSE"], F.pct("fx_change", "원/달러 월간 변화율", fx["change"], "월말 ÷ 전월말 − 1")])
    notes = [f"- {n['text']} (출처: {n['source']})" for n in (monthly_in or {}).get("notes", [])]
    v["MARKET_REVIEW"] = _table(["지표", "월말", "월간 변화"], mrows) + "\n\n" + ("\n".join(notes) if notes else
        "- 지수와 금리는 Yahoo 월말 확정 종가다. 그달 매크로 사건과 실적 흐름은 이 리포트에서 따로 정리하지 않았다.")
    heads = [f"{INDEX_LABEL[s_]} {F.rows[f'{F.prefix}.mkt.{s_.lstrip(chr(94)).lower()}.change'].display}"
             for s_ in ("^GSPC", "^KS11") if s_ in idx]
    v["MARKET_HEADLINE"] = ", ".join(heads + [f"원/달러 {F.rows[f'{F.prefix}.fx_change'].display}"])

    # 기여도
    keys = [h for h in held] + [k for k in ("cash_krw", "cash_usd", "fees_taxes")
                                if any(k in ports[p]["attribution_month"]["by_holding"] for p in PROFILES)]
    extra = {"cash_krw": "대기 분배금(원화)", "cash_usd": "대기 분배금(달러, 환율 변화)", "fees_taxes": "비용·세금"}
    arows = []
    for k in keys:
        cells = [names.get(k, extra.get(k, k))]
        for p in PROFILES:
            c = ports[p]["attribution_month"]["by_holding"].get(k)
            cells.append("-" if c is None else F.pp(f"{p.value}.attr.{k}", f"{label[p]} {cells[0]} 기여", 100 * c,
                                                     "일별 기여를 누적 성장률로 연결"))
        arows.append(cells)
    arows.append(["**합계 = 이번 달 수익률**", *(f"**{disp[p]}**" for p in PROFILES)])
    v["ATTRIBUTION"] = _table(["행", *(f"{label[p]}(%p)" for p in PROFILES)], arows)
    mod = {k: c for k, c in first["attribution_month"]["by_holding"].items() if k in names}
    top, low = max(mod, key=mod.get), min(mod, key=mod.get)
    v["ATTRIBUTION_HEADLINE"] = (f"중립안은 {names[top]} {F.rows[f'{F.prefix}.moderate.attr.{top}'].display}가 가장 크게 더했고 "
                                 f"{names[low]} {F.rows[f'{F.prefix}.moderate.attr.{low}'].display}가 가장 크게 뺐다")

    # 리스크
    rk = {p: ports[p]["risk"] for p in PROFILES}
    sample = rk[Profile.MODERATE]

    def cell(name, lbl, x, basis, kind="pct"):
        if x is None:
            return "표본 부족"
        if kind == "num":
            return F._add(name, lbl, round(x, 2), "배", f"{x:.2f}", basis)
        return F.pct(name, lbl, x, basis, signed=kind == "signed")

    rrows = []
    for who, risk_, n in [*((label[p], rk[p], p.value) for p in PROFILES),
                          ("S&P 500 원화 환산", bench["bench-sp500-krw"].get("risk"), "bench.sp500_krw"),
                          ("원화 기준선", bench["bench-kr-baseline"].get("risk"), "bench.kr_baseline")]:
        if not risk_:
            continue
        rrows.append([who,
                      cell(f"{n}.vol", f"{who} 변동성(연율)", risk_["volatility"], "일별 수익률 표준편차 × √252"),
                      cell(f"{n}.mdd", f"{who} 최대낙폭", risk_["max_drawdown"], "수익률 지수 고점 대비", "signed"),
                      cell(f"{n}.sharpe", f"{who} 샤프지수", risk_["sharpe"], "원화 기준선 대비 초과수익 ÷ 변동성", "num"),
                      cell(f"{n}.beta", f"{who} 베타", risk_["beta"], "주간 수익률, S&P 500 원화 환산 대비", "num"),
                      cell(f"{n}.te", f"{who} 추적오차(연율)", risk_["tracking_error"], "주간 초과수익률 표준편차 × √52")])
    v["RISK_METRICS"] = (f"시작일부터 이번 달 말까지 {sample['sample_days']}거래일, 주간 표본 {sample['sample_weeks']}주다.\n\n"
                         + _table(["구분", "변동성(연율)", "최대낙폭", "샤프지수", "베타", "추적오차"], rrows))
    lo_vol = min(PROFILES, key=lambda p: rk[p]["volatility"] or 9)
    v["RISK_HEADLINE"] = (f"변동성은 {label[lo_vol]}이 가장 낮고({F.rows[f'{F.prefix}.{lo_vol.value}.vol'].display}), "
                          f"공격안 최대낙폭은 {F.rows[f'{F.prefix}.aggressive.mdd'].display}") if rk[lo_vol]["volatility"] else "표본 부족"

    # 이탈과 리밸런싱
    drift_rows = []
    for hid in held:
        cells = [names[hid]]
        for p in PROFILES:
            w = ports[p]["weights"].get(hid)
            if w is None:
                cells.append("없음")
                continue
            tgt = F.pct(f"{p.value}.target.{hid}", f"{label[p]} {names[hid]} 목표 비중", w["target_pct"] / 100,
                        f"{AGE_LABEL[age]}편 ETF 부록 §0 배분표", signed=False, digits=1)
            act = F.pct(f"{p.value}.actual.{hid}", f"{label[p]} {names[hid]} 월말 비중", w["actual_pct"] / 100,
                        "월말 평가액 ÷ 총 평가액", signed=False, digits=1)
            cells.append(f"{tgt} → {act}")
        drift_rows.append(cells)
    v["DRIFT_TABLE"] = _table(["종목", *(f"{label[p]} 목표 → 월말" for p in PROFILES)], drift_rows)
    class_rows = []
    for c in ("equity", "bond", "cash", "usd_exposure"):
        cells = [CLASS_LABEL[c]]
        for p in PROFILES:
            x = ports[p]["classes"][c]
            tgt = F.pct(f"{p.value}.class_target.{c}", f"{label[p]} {CLASS_LABEL[c]} 목표", x["target_pct"] / 100,
                        "배분표 집계", signed=False, digits=1)
            act = F.pct(f"{p.value}.class_actual.{c}", f"{label[p]} {CLASS_LABEL[c]} 월말", x["actual_pct"] / 100,
                        "월말 평가액 집계", signed=False, digits=1)
            cells.append(f"{tgt} → {act}")
        class_rows.append(cells)
    v["CLASSES_TABLE"] = "자산군 집계(달러 노출은 미국 상장 ETF 중 환노출 행의 합):\n\n" + _table(
        ["자산군", *(f"{label[p]} 목표 → 월말" for p in PROFILES)], class_rows)

    reb_lines, breaches_total, executed_total, pending_all = [], 0, 0, []
    for p in PROFILES:
        s, n = ports[p], p.value
        ev = s["month_events"]
        contrib = F.won(f"{n}.contributions_month", f"{label[p]} 이번 달 불입", ev["contributions_krw"], "불입일 불입액")
        bought = {}
        for b in ev["buys"]:
            if b["reason"] == "contribution":
                bought[b["holding"]] = bought.get(b["holding"], 0.0) + b["krw"]
        top2 = sorted(bought, key=bought.get, reverse=True)[:2]
        tops = ", ".join(f"{names[h]}({F.won(f'{n}.contrib_buy.{h}', f'{label[p]} 불입 매수 {names[h]}', bought[h], '불입일 매수 금액')})"
                         for h in top2)
        line = f"- **{label[p]}.** 불입 {_j(contrib, '을/를')} 목표 대비 부족분에 비례해 샀다. 가장 많이 산 행은 {_j(tops, '이다/다')}."
        breaches = ev["band_breaches"]
        breaches_total += len(breaches)
        if breaches:
            rows_b = sorted({names[b["holding"]] for b in breaches})
            line += f" 밴드 이탈 {F.count(f'{n}.breaches', f'{label[p]} 밴드 이탈 판정', len(breaches), '일별 종가 판정 행 수')}({', '.join(rows_b)})."
        for r in ev["rebalances"]:
            executed_total += 1
            line += f" {_md(_iso(r['decided']))} {REASON_LABEL[r['reason']]} 판정으로 {_md(_iso(r['date']))}에 목표 비중으로 되돌렸다."
        if ev["sells"]:
            line += (f" 매도 {F.won(f'{n}.sells', f'{label[p]} 이번 달 매도', sum(x['krw'] for x in ev['sells']), '실행일 종가 매도 금액')},"
                     f" 비용 {F.won(f'{n}.fees_month', f'{label[p]} 이번 달 비용', ev['fees_krw'], '수수료 + 환전 스프레드')}.")
        else:
            line += f" 매도는 없었고 비용은 {_j(F.won(f'{n}.fees_month', f'{label[p]} 이번 달 비용', ev['fees_krw'], '불입 매수 수수료 + 환전 스프레드'), '이다/다')}."
        for pr in s["pending_rebalances"]:
            pending_all.append(pr)
            line += f" {_md(_iso(pr['decided']))} {REASON_LABEL[pr['reason']]} 판정이 있어 {_md(_iso(pr['executes_on']))}에 실행 예정이다."
        reb_lines.append(line)
    v["REBALANCE"] = "\n".join(reb_lines)
    if executed_total:
        v["DRIFT_HEADLINE"] = f"이번 달 매도·매수 리밸런싱 {executed_total}회 실행"
    elif pending_all:
        v["DRIFT_HEADLINE"] = f"{_md(_iso(pending_all[0]['executes_on']))} 리밸런싱 예정, 이번 달은 불입금으로만 맞췄다"
    elif breaches_total:
        v["DRIFT_HEADLINE"] = "밴드 이탈이 있었다"
    else:
        v["DRIFT_HEADLINE"] = "밴드 이탈 0건, 매도 없이 불입금으로만 비중을 맞췄다"

    # 분기 점검
    if snap.get("policy_comparison"):
        q = quarterly if quarterly is not None else (_quarterly_inputs(snap["month"]) if live else None)
        v["QUARTERLY_REVIEW"] = _quarterly_section(F, q, snap["policy_comparison"], age, label, assumptions)
    else:
        nxt = _next_review(y, m, assumptions)
        if m in assumptions["rebalance"]["review_months"]:
            v["QUARTERLY_REVIEW"] = (f"- 시리즈의 분기 점검은 {nxt.year}년 {nxt.month}월 말부터다. 이번 달 말은 점검하지 않았다. "
                                     f"첫 점검은 {nxt.year}년 {_md(nxt)} 평가다.")
        else:
            v["QUARTERLY_REVIEW"] = f"- 이번 달은 분기 점검월이 아니다. 다음 분기 점검은 {nxt.year}년 {_md(nxt)} 평가다."

    # 민감도
    sens_rows = []
    lbl_c = {"low": "저", "mid": "중", "high": "고"}
    for k in ("low", "mid", "high"):
        monthly = age_cfg["contribution_krw"][k]
        cells = [f"월 불입 {lbl_c[k]}({F.won(f'sens.contribution_{k}.monthly', f'월 불입 {lbl_c[k]} 시나리오', monthly, '가정표 §1 추정치', verdict='⚠️')})"]
        for p in PROFILES:
            s = ports[p]
            if k == scenario:
                val, gain = s["value_krw"], s["gain_krw"]
            else:
                x = s["sensitivity"][f"contribution_{k}"]
                val, gain = x["value_krw"], x["gain_krw"]
            cells.append(F.won(f"{p.value}.sens.contribution_{k}.value", f"{label[p]} 월 불입 {lbl_c[k]} 평가액", val, "같은 엔진, 불입만 변경")
                         + " / " + F.won(f"{p.value}.sens.contribution_{k}.gain", f"{label[p]} 월 불입 {lbl_c[k]} 원금 대비 손익", gain,
                                         "같은 엔진, 불입만 변경", signed=True))
        sens_rows.append(cells)
    cost_cfg = assumptions["costs"]
    for k in ("low", "base", "high"):
        sc = cost_cfg["scenarios"][k]
        cells = [f"비용 {sc['label']}"]
        for p in PROFILES:
            s = ports[p]
            if k == snap["cost_scenario"]:
                twr, fees = s["returns"]["cumulative"]["krw"], s["fees_cumulative_krw"]
            else:
                x = s["sensitivity"][f"costs_{k}"]
                twr, fees = x["twr_cumulative"], x["fees_krw"]
            cells.append(F.pct(f"{p.value}.sens.costs_{k}.twr", f"{label[p]} 비용 {sc['label']} 누적 수익률", twr, "같은 엔진, 비용률만 변경")
                         + " / 비용 " + F.won(f"{p.value}.sens.costs_{k}.fees", f"{label[p]} 비용 {sc['label']} 누적 비용", fees,
                                             "수수료 + 환전 스프레드 합"))
        sens_rows.append(cells)
    v["SENSITIVITY_TABLE"] = (
        f"기본값은 월 불입 {lbl_c[scenario]}, 비용 {_j(cost_cfg['scenarios'][snap['cost_scenario']]['label'], '이다/다')}. "
        "한 가지만 바꾸고 나머지는 그대로 같은 엔진으로 다시 계산했다. 불입 행은 평가액 / 원금 대비 손익, 비용 행은 누적 수익률 / 누적 비용이다.\n\n"
        + _table(["가정", *(label[p] for p in PROFILES)], sens_rows))
    hi_cost = [ports[p]["sensitivity"]["costs_high"]["twr_cumulative"] - ports[p]["returns"]["cumulative"]["krw"]
               for p in PROFILES]
    worst_cost = min(hi_cost)
    v["SENSITIVITY_HEADLINE"] = (f"월 불입은 금액을, 비용은 수익률을 바꾼다. 우대 없는 비용이면 누적 수익률이 최대 "
                                 f"{F.pp('sens.costs_high.max_drag', '우대 없음 비용일 때 누적 수익률이 낮아지는 폭(3안 중 최대)', -100 * worst_cost, '기본 − 비용 우대 없음', signed=False)} 낮다")

    # 전망
    fxc = assumptions["fx"]
    fx_now = fx["close"]
    base_gap = F.pct("fx_vs_base", "원/달러 시리즈 기준(1,343원) 대비", fx_now / fxc["base_krw_per_usd"] - 1, "월말 ÷ 1,343 − 1")
    inside = fxc["trigger_low"] <= fx_now <= fxc["trigger_high"]
    trig = (f"원/달러 트리거({fxc['trigger_low']:,}원 하회 또는 {fxc['trigger_high']:,}원 상회)는 "
            + ("발동하지 않았다." if inside else "발동했다. 분기 점검 전이라도 배분 전제를 다시 본다."))
    views = [f"- **{x['side']}.** {x['summary']} (출처: {x['source']})" for x in (monthly_in or {}).get("views", [])]
    if not live:
        v["OUTLOOK"] = "\n".join([
            "- 백테스트 구간이라 당시의 전망은 싣지 않는다. 시리즈 전망과 트리거(원/달러 1,280원·1,410원)는 2026년 11월 기준이라 이 시점에 적용하지 않는다.",
            f"- 참고로 월말 원/달러 {_j(v['FX_CLOSE'], '은/는')} 시리즈 기준 1,343원 대비 {_j(base_gap, '이다/다')}.",
        ])
        v["OUTLOOK_HEADLINE"] = "백테스트 구간, 당시 전망 없음"
    else:
        v["OUTLOOK"] = "\n".join(views + [
        "- **단기.** 이번 달 움직임은 슬라이드 1~8의 확정 수치가 전부다. 이 리포트는 시장 방향을 새로 전망하지 않고, 다음 달 수익률을 예상하지 않는다.",
        f"- **장기.** 배분의 전제는 시리즈 문서(2026-11-26 기준)의 범위·규칙·재검토 조건이다. 월말 원/달러 {_j(v['FX_CLOSE'], '은/는')} 시리즈 기준 1,343원 대비 {_j(base_gap, '이다/다')}. {trig}",
        "- 전망 수치(환율 범위, 한미 금리, 국고채 금리)와 엇갈리는 견해는 분기 점검월 리포트에서 갱신한다.",
        ])
        v["OUTLOOK_HEADLINE"] = "새 전망 없음, 원/달러 트리거 " + ("미발동" if inside else "발동")

    # 조정 제안
    adj = []
    moderate_next = None
    for p in PROFILES:
        s, n = ports[p], p.value
        values = {h: w["value_krw"] for h, w in s["weights"].items()}
        monthly = age_cfg["contribution_krw"][scenario]
        cash = sum(s["cash_krw"].values())
        fill = water_fill(values, {h: w["target_pct"] for h, w in s["weights"].items()}, monthly + cash)
        top = sorted((h for h in fill if fill[h] > 0), key=fill.get, reverse=True)[:2]
        parts = ", ".join(f"{names[h]} {F.won(f'{n}.next_fill.{h}', f'{label[p]} 다음 불입 배분 추정 {names[h]}', fill[h], '월말 평가액 기준 부족분 비례 배분(가격 변동 전 추정)', verdict='⚠️')}"
                          for h in top)
        cash_txt = (f"(대기 분배금 {F.won(f'{n}.cash_waiting', f'{label[p]} 재투자 대기 분배금', cash, '원천징수 후 현금 자리')} 포함)"
                    if cash >= 1 else "")
        adj.append(f"- **{label[p]}.** 다음 불입{cash_txt}은 월말 기준으로 {parts} 순으로 들어갈 예정이다(추정).")
        if p is Profile.MODERATE:
            moderate_next = names[top[0]] if top else None
    pend = {pr["executes_on"] for p in PROFILES for pr in ports[p]["pending_rebalances"]}
    if pend:
        adj.append(f"- 판정된 리밸런싱은 {', '.join(_md(_iso(d)) for d in sorted(pend))} 종가로 실행한다.")
    else:
        adj.append("- 매도·매수 리밸런싱 계획은 없다. 다음 불입이 부족한 행부터 채운다.")
    v["ADJUSTMENT"] = "\n".join(adj)
    v["ADJUSTMENT_HEADLINE"] = (f"매도 없이 다음 불입으로 {moderate_next} 등 부족한 행을 채운다" if not pend
                                else "판정된 리밸런싱을 다음 공통 거래일에 실행한다")

    nxt = _next_review(y, m, assumptions)
    eq = {p: ports[p]["classes"]["equity"] for p in PROFILES}
    eq_gap = max(abs(x["actual_pct"] - x["target_pct"]) for x in eq.values())
    v["NEXT_HEADLINE"] = f"다음 분기 점검은 {nxt.year}년 {_md(nxt)} 평가"
    v["NEXT_DECISION"] = "\n".join([
        f"- 다음 분기 점검: {F.date('next_review', '다음 분기 점검 평가일(월말)', nxt.isoformat(), '분기 점검월 2·5·8·11월 말')} 평가, 다음 공통 거래일 실행.",
        "- 매일 종가: 10개 행 5/25 밴드." + (f" 원/달러 {fxc['trigger_low']:,}원 하회 또는 {fxc['trigger_high']:,}원 상회." if live else ""),
        f"- 주식 비중 ±5%p: 이번 달 3안 중 가장 큰 이탈 {F.pp('equity_gap_max', '주식 비중 목표 대비 최대 이탈(3안)', eq_gap, '자산군 집계 월말 − 목표', signed=False)}.",
        *(["- 주요 기관 전망이 분기 사이에 크게 바뀌면 다음 분기 점검을 기다리지 않고 다시 본다."] if live else []),
    ])

    # 부록
    first_buy = min((b["date"] for b in first["month_events"]["buys"] if b["reason"] == "contribution"), default=None)
    v["START_NOTE"] = _start_note(start, y, m, first_buy, live)
    v["ASSUMPTIONS"] = _assumptions(F, age, age_cfg, scenario, assumptions, snap, ports, label, holdings, y)
    rows_chk = [c for c in (checks if checks is not None else _data_checks(y, m))]
    if rows_chk:
        v["DATA_CHECKS"] = "이번 달 데이터 점검 경고:\n\n" + _table(
            ["날짜", "심볼", "내용", "세부"], [[c["date"], c["symbol"], CHECK_LABEL.get(c["kind"], c["kind"]), c["detail"]]
                                          for c in rows_chk])
    else:
        v["DATA_CHECKS"] = "이번 달 데이터 점검 경고는 없다(종가 교차 확인 일치, 국내 분배금 미확인 없음)."
    v["EXEC_SUMMARY"] = "\n".join([
        f"- **{v['RETURNS_HEADLINE']}.** 보수 {disp[Profile.CONSERVATIVE]}, 중립 {disp[Profile.MODERATE]}, 공격 {disp[Profile.AGGRESSIVE]}(원화, 비용·세금 차감 후).",
        f"- **시장은 {v['MARKET_HEADLINE']}.** {v['DRIVERS_HEADLINE']}.",
        f"- **{v['BENCHMARK_HEADLINE']}.**",
        f"- **{v['FX_HEADLINE']}.**",
        f"- **판단: {v['ADJUSTMENT_HEADLINE']}.** {v['DRIFT_HEADLINE']}.",
    ])
    for kind in charts.KINDS:
        v[f"{kind.upper()}_CHART"] = (f"![{charts.alt(kind, AGE_LABEL[age], snap['start'][:7], snap['month'])}]"
                                      f"({_stem(age, snap['month'])}-{kind}.svg)")
    v["FACTS_TABLE"] = F.table()
    template = (TEMPLATES / "age-monthly-report-template.md").read_text(encoding="utf-8")
    text = render(template, v)
    guards.check(text, age)
    return text, list(F.rows.values())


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


def _quarterly_section(F, q: dict | None, comparison: dict, age: str, label: dict, assumptions: dict) -> str:
    rows = []
    for p in PROFILES:
        for pol, m in comparison[f"{age}-{p.value}"].items():
            if m is None:
                continue
            key = f"{p.value}.policy.{pol}"
            rows.append([label[p], POLICY_LABEL[pol],
                         F.pct(f"{key}.twr", f"{label[p]} {POLICY_LABEL[pol]} 순수익률", m["net_twr"], "같은 구간·같은 엔진, 비용·세금 차감 후"),
                         F.pct(f"{key}.turnover", f"{label[p]} {POLICY_LABEL[pol]} 매도 회전율", m["turnover"], "매도 금액 ÷ 평균 평가액", signed=False),
                         F.pp(f"{key}.max_drift", f"{label[p]} {POLICY_LABEL[pol]} 최대 이탈", m["max_abs_drift_pp"], "일별 행 비중 − 목표 최대", signed=False),
                         F.count(f"{key}.rebalances", f"{label[p]} {POLICY_LABEL[pol]} 리밸런싱 횟수", m["rebalances"], "실행 횟수", "회")])
    same = all(len({round(m["net_twr"], 10) for m in comparison[f"{age}-{p.value}"].values() if m}) == 1
               for p in PROFILES)
    if q is None:
        head = ["### 분기 점검", "", "- 백테스트 구간이라 당시의 전망 입력(환율 범위, 금리, 견해)은 싣지 않는다. 규칙 비교만 싣는다.", ""]
    else:
        views = "\n".join(f"- **{x['side']}.** {x['summary']} (출처: {x['source']})" for x in q["views"])
        head = ["### 분기 점검", "",
                f"- 원/달러 전망 범위: {q['fx_outlook_range']} (기준 {q['as_of']})",
                f"- 한국은행 기준금리 {q['bok_rate']}, 미국 연방기금금리 {q['fed_rate']}, 국고채 3년 {q['kr_treasury_3y_yield']}",
                f"- 전망 변경: {'있음' if q['outlook_changed'] else '없음'}", "", views, ""]
    if same:
        return "\n".join(head + ["- 세 가지 리밸런싱 규칙을 시작일부터 비교했지만 아직 매도 리밸런싱이 없어 결과가 같다."]
                         + ([] if q is None else ["", "출처: " + "; ".join(q["sources"])]))
    return "\n".join(head + [
        "세 가지 리밸런싱 규칙을 시작일부터 같은 구간으로 비교했다. 순수익률 차이는 이 구간의 경로에 따른 것이므로 일반적인 우위로 읽지 않는다.",
        "",
        _table(["성향", "규칙", "순수익률", "매도 회전율", "최대 이탈", "횟수"], rows),
        "",
    ] + ([] if q is None else ["", "출처: " + "; ".join(q["sources"])]))


def snapshot_path(month: str, source: str = "live") -> Path:
    return ROOT / "out" / source / "snapshots" / f"{month}.json"


def _stem(age: str, month: str) -> str:
    return f"age-portfolio-monthly-{age}-{month}"


def outputs(path: Path) -> list[Path]:
    """월간 리포트 하나가 게시하는 파일: 본문, 사실 목록, 차트 SVG와 PNG."""
    return [path, path.with_suffix(".facts.json"),
            *(path.with_name(f"{path.stem}-{k}{ext}") for k in charts.KINDS for ext in (".svg", ".png"))]


def write(month: str, source: str = "live", out_dir: Path = REPORTS, snap_path: Path | None = None) -> list[Path]:
    snap_path = snap_path or snapshot_path(month, source)
    snap = json.loads(snap_path.read_text(encoding="utf-8"))
    assumptions, holdings = load_assumptions(), load_holdings()
    built = {age: build(snap, age, assumptions, holdings) for age in AGES}
    try:
        ages = charts.series(charts.load(snap_path.parent, snap["start"][:7], month))
    except charts.ChartError as e:
        raise ReportError(str(e)) from e
    svgs = {age: charts.render(ages[age], AGE_LABEL[age]) for age in AGES}
    for age, docs in svgs.items():
        for svg in docs.values():
            guards.check(svg, age)
    out_dir.mkdir(parents=True, exist_ok=True)
    out_dir = out_dir / month[:4]
    out_dir.mkdir(parents=True, exist_ok=True)
    paths = []
    for age, (text, facts) in built.items():
        path = out_dir / f"{_stem(age, month)}.md"
        path.write_text(text, encoding="utf-8")
        path.with_suffix(".facts.json").write_text(
            json.dumps([asdict(f) for f in facts], ensure_ascii=False, indent=1), encoding="utf-8")
        for kind, svg in svgs[age].items():
            svg_path = out_dir / f"{_stem(age, month)}-{kind}.svg"
            svg_path.write_text(svg, encoding="utf-8")
            charts.png(svg_path, svg_path.with_suffix(".png"))
        paths.append(path)
    return paths


def build_backtest(snaps: list[dict], age: str, assumptions: dict | None = None,
                   holdings=None) -> tuple[str, list[Fact]]:
    """백테스트 스냅샷 전부로 연령별 백테스트 리포트를 만든다. 마지막 완결 월까지만 쓴다."""
    assumptions = assumptions or load_assumptions()
    holdings = holdings or load_holdings()
    snaps = [s for s in snaps if s["complete"]]
    if not snaps:
        raise ReportError("완결된 월이 없다")
    last = snaps[-1]
    ports = {p: last["portfolios"][f"{age}-{p.value}"] for p in PROFILES}
    F = Facts(age, ports[Profile.MODERATE]["as_of"])
    label = {p: p.label + "안" for p in PROFILES}
    start = _iso(last["start"])
    end = _iso(ports[Profile.MODERATE]["as_of"])
    v = {"AGE_LABEL": AGE_LABEL[age],
         "PERIOD_LABEL": f"{start.year}년 {start.month}월 ~ {end.year}년 {end.month}월",
         "AS_OF": F.date("as_of", "백테스트 마지막 평가일", end.isoformat(), "마지막 완결 월의 마지막 거래일")}

    rows, cum = [], {}
    for p in PROFILES:
        s, n = ports[p], p.value
        cum[p] = s["returns"]["cumulative"]["krw"]
        rows.append([label[p],
                     F.won(f"bt.{n}.value", f"{label[p]} 기말 평가액", s["value_krw"], "마지막 월말 평가액"),
                     F.won(f"bt.{n}.contributed", f"{label[p]} 누적 불입", s["contributed_krw"], "시작금액 + 월 불입 합"),
                     F.won(f"bt.{n}.gain", f"{label[p]} 원금 대비 손익", s["gain_krw"], "평가액 − 누적 불입", signed=True),
                     F.pct(f"bt.{n}.cum_krw", f"{label[p]} 기간 누적 수익률(원화)", cum[p], "일별 TWR 연결, 비용·세금 차감 후"),
                     F.pct(f"bt.{n}.cum_usd", f"{label[p]} 기간 누적 수익률(달러)", s["returns"]["cumulative"]["usd"], "달러 TWR")])
    for bid, b in last["benchmarks"].items():
        key = bid.removeprefix("bench-").replace("-", "_")
        rows.append([BENCH_LABEL[bid], "", "", "",
                     F.pct(f"bt.bench.{key}.cum", f"{BENCH_LABEL[bid]} 기간 누적", b["cumulative"], "같은 엔진, 1억원 일시 투자"), ""])
    v["PERIOD_TABLE"] = _table(["구분", "평가액", "누적 불입", "원금 대비 손익", "누적(원화)", "누적(달러)"], rows)
    best = max(PROFILES, key=cum.get)
    v["RETURNS_HEADLINE"] = (f"{_j(label[best], '이/가')} 가장 높았다({F.rows[f'{F.prefix}.bt.{best.value}.cum_krw'].display}), "
                             f"S&P 500 원화 환산은 {F.rows[f'{F.prefix}.bt.bench.sp500_krw.cum'].display}")

    path_rows, worst = [], (None, 0.0)
    for s in snaps:
        mo = s["month"]
        cells = [mo]
        for p in PROFILES:
            r = s["portfolios"][f"{age}-{p.value}"]["returns"]["month"]["krw"]
            cells.append(F.pct(f"bt.{p.value}.month.{mo}", f"{label[p]} {mo} 월간 수익률", r, "일별 TWR 연결"))
            if p is Profile.MODERATE and r < worst[1]:
                worst = (mo, r)
        cells.append(F.pct(f"bt.fx.{mo}", f"{mo} 원/달러 월간 변화", s["markets"]["fx"]["change"], "월말 ÷ 전월말 − 1"))
        path_rows.append(cells)
    v["PATH_TABLE"] = _table(["월", *(label[p] for p in PROFILES), "원/달러"], path_rows)
    v["PATH_HEADLINE"] = (f"중립안이 가장 크게 내린 달은 {worst[0]}({F.rows[f'{F.prefix}.bt.moderate.month.{worst[0]}'].display})"
                          if worst[0] else "중립안은 내린 달이 없었다")

    log, counts = [], {p: 0 for p in PROFILES}
    for s in snaps:
        for p in PROFILES:
            for r in s["portfolios"][f"{age}-{p.value}"]["month_events"]["rebalances"]:
                counts[p] += 1
                log.append([label[p], r["decided"], r["date"], REASON_LABEL[r["reason"]]])
    v["REBALANCE_LOG"] = _table(["성향", "판정일", "실행일", "사유"], log) if log else "리밸런싱 발동이 없었다."
    v["REBALANCE_HEADLINE"] = ", ".join(
        f"{label[p]} {F.count(f'bt.{p.value}.rebalances', f'{label[p]} 리밸런싱 실행 횟수', counts[p], '기간 중 실행 이벤트 수', '회')}"
        for p in PROFILES)
    v["ASSUMPTIONS"] = "추가 가정:\n\n" + _assumptions(F, age, assumptions["ages"][age], last["scenario"], assumptions,
                                                      last, ports, label, holdings, end.year)
    v["EXEC_SUMMARY"] = "\n".join([f"- **{v['RETURNS_HEADLINE']}.**", f"- **{v['PATH_HEADLINE']}.**",
                                   f"- **리밸런싱 실행: {v['REBALANCE_HEADLINE']}.**",
                                   "- 과거 구간의 가상 결과이며 부록 A의 세 가지 한계가 있다."])
    v["FACTS_TABLE"] = F.table()
    text = render((TEMPLATES / "age-backtest-report-template.md").read_text(encoding="utf-8"), v)
    guards.check(text, age)
    return text, list(F.rows.values())


def write_backtest(source: str, out_dir: Path = REPORTS / "backtest") -> list[Path]:
    snap_dir = ROOT / "out" / source / "snapshots"
    snaps = [json.loads(p.read_text(encoding="utf-8")) for p in sorted(snap_dir.glob("*.json"))]
    assumptions, holdings = load_assumptions(), load_holdings()
    out_dir.mkdir(parents=True, exist_ok=True)
    paths = []
    for age in AGES:
        text, facts = build_backtest(snaps, age, assumptions, holdings)
        last = [s for s in snaps if s["complete"]][-1]["month"]
        path = out_dir / f"age-portfolio-backtest-{age}-{snaps[0]['month']}-{last}.md"
        path.write_text(text, encoding="utf-8")
        path.with_suffix(".facts.json").write_text(
            json.dumps([asdict(f) for f in facts], ensure_ascii=False, indent=1), encoding="utf-8")
        paths.append(path)
    return paths
