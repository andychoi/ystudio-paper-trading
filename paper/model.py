"""설정 파일을 읽어 검증된 도메인 타입으로 바꾼다. 검증은 여기서 한 번만 하고, 안쪽 코드는 타입을 믿는다."""
from __future__ import annotations

import datetime as dt
from dataclasses import dataclass
from enum import Enum
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
CONFIG = ROOT / "config"


class Market(str, Enum):
    XNYS = "XNYS"
    XKRX = "XKRX"
    ACCRUAL = "accrual"


class Currency(str, Enum):
    USD = "USD"
    KRW = "KRW"


class AssetClass(str, Enum):
    EQUITY = "equity"
    BOND = "bond"
    CASH = "cash"


class Profile(str, Enum):
    CONSERVATIVE = "conservative"
    MODERATE = "moderate"
    AGGRESSIVE = "aggressive"

    @property
    def label(self) -> str:
        return {"conservative": "보수", "moderate": "중립", "aggressive": "공격"}[self.value]


PROFILE_BY_LABEL = {p.label: p for p in Profile}
AGES = ("20s", "30s", "40s", "50s", "60s")


@dataclass(frozen=True)
class Holding:
    id: str
    match: str
    name: str
    ticker: str | None
    market: Market
    currency: Currency
    asset_class: AssetClass
    region: str
    usd_exposure: bool
    tax_class: str
    sellable: bool
    accrual_rate_key: str | None = None
    series_ticker: str | None = None
    substitution_note: str | None = None

    def __post_init__(self):
        if (self.market is Market.ACCRUAL) != (self.ticker is None):
            raise ValueError(f"{self.id}: accrual holdings have no ticker, priced holdings need one")
        if (self.market is Market.ACCRUAL) != (self.accrual_rate_key is not None):
            raise ValueError(f"{self.id}: accrual holdings need accrual_rate_key, priced holdings must not have one")


@dataclass(frozen=True)
class Row:
    """시리즈 문서 표의 한 행. 비중과 함께 문서가 적은 보수·분배율을 그대로 보존한다(검증용)."""
    holding_id: str
    weight_pct: float
    fee_pct: float | None
    yield_pct: float | None
    line: int


@dataclass(frozen=True)
class Allocation:
    age: str
    profile: Profile
    effective_from: dt.date
    source_file: str
    source_line: int
    heading: dict  # 문서 제목 줄의 주식/채권/현금/달러 노출 %
    doc_totals: dict  # 문서 합계 행의 가중평균 보수·분배율 %
    rows: tuple[Row, ...]

    @property
    def id(self) -> str:
        return f"{self.age}-{self.profile.value}"

    def weights(self) -> dict[str, float]:
        return {r.holding_id: r.weight_pct for r in self.rows}

    def __post_init__(self):
        if self.age not in AGES:
            raise ValueError(f"unknown age {self.age}")
        total = sum(r.weight_pct for r in self.rows)
        if abs(total - 100) > 1e-9:
            raise ValueError(f"{self.id}: weights sum to {total}, not 100")
        ids = [r.holding_id for r in self.rows]
        if len(ids) != len(set(ids)):
            raise ValueError(f"{self.id}: duplicate holding rows")


def load_holdings(path: Path = CONFIG / "holdings.yaml") -> dict[str, Holding]:
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))["holdings"]
    return {
        hid: Holding(
            id=hid,
            match=h["match"],
            name=h["name"],
            ticker=h.get("ticker"),
            market=Market(h["market"]),
            currency=Currency(h["currency"]),
            asset_class=AssetClass(h["asset_class"]),
            region=h["region"],
            usd_exposure=bool(h["usd_exposure"]),
            tax_class=h["tax_class"],
            sellable=bool(h["sellable"]),
            accrual_rate_key=h.get("accrual_rate_key"),
            series_ticker=h.get("series_ticker"),
            substitution_note=h.get("substitution_note"),
        )
        for hid, h in raw.items()
    }


def allocation_from_dict(d: dict, holdings: dict[str, Holding]) -> Allocation:
    rows = tuple(
        Row(holding_id=hid, weight_pct=r["pct"], fee_pct=r.get("fee_pct"), yield_pct=r.get("yield_pct"), line=r["line"])
        for hid, r in d["rows"].items()
    )
    unknown = {r.holding_id for r in rows} - holdings.keys()
    if unknown:
        raise ValueError(f"{d['age']}-{d['profile']}: unknown holdings {sorted(unknown)}")
    return Allocation(
        age=d["age"],
        profile=Profile(d["profile"]),
        effective_from=d["effective_from"],
        source_file=d["source_file"],
        source_line=d["source_line"],
        heading=d["heading"],
        doc_totals=d["doc_totals"],
        rows=rows,
    )


def load_allocations(path: Path = CONFIG / "allocations.yaml",
                     holdings: dict[str, Holding] | None = None) -> list[Allocation]:
    holdings = holdings or load_holdings()
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    return [allocation_from_dict(d, holdings) for d in raw["allocations"]]
