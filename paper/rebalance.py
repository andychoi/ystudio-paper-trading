"""리밸런싱 규칙. 판정은 종가 기준이고, 실행은 엔진이 다음 미국·한국 공통 거래일에 한다.

정책 세 가지(원 스펙 §2, docs/design.md):
  daily_5_25_plus_quarterly  매 거래일 5/25 밴드 + 분기 점검월 말 평가 후 전체 리밸런싱(기본값)
  monthly_flat_5             월말에 모든 행을 일괄 ±5%p로 판정(구 규칙)
  quarterly_fixed            분기 점검월 말마다 무조건 전체 리밸런싱
"""
from __future__ import annotations

import datetime as dt
from dataclasses import dataclass
from enum import Enum


class Policy(str, Enum):
    DAILY_5_25 = "daily_5_25_plus_quarterly"
    MONTHLY_FLAT_5 = "monthly_flat_5"
    QUARTERLY_FIXED = "quarterly_fixed"


@dataclass(frozen=True)
class Bands:
    core_threshold_pct: float = 20.0
    core_band_pp: float = 5.0
    satellite_band_rel: float = 0.25
    review_months: tuple[int, ...] = (2, 5, 8, 11)
    reviews_from: dt.date | None = None

    @classmethod
    def from_config(cls, cfg: dict, live: bool = False) -> "Bands":
        return cls(cfg["core_threshold_pct"], cfg["core_band_pp"], cfg["satellite_band_rel"],
                   tuple(cfg["review_months"]), cfg.get("live_reviews_from") if live else None)

    def is_review(self, day: dt.date) -> bool:
        """day가 월말일 때 분기 점검 대상인가."""
        return day.month in self.review_months and (self.reviews_from is None or day >= self.reviews_from)


@dataclass(frozen=True)
class Breach:
    holding: str
    target_pct: float
    actual_pct: float
    rule: str  # "core" | "satellite" | "flat"


def weights(values: dict[str, float]) -> dict[str, float]:
    total = sum(values.values())
    return {k: 100 * v / total for k, v in values.items()} if total else {}


def band_breaches(values: dict[str, float], targets: dict[str, float], bands: Bands) -> list[Breach]:
    """5/25 법칙. 목표 ≥ 20%는 절대 ±5%p, 미만은 상대 ±25%. 경계값(정확히 5%p, 정확히 25%)은 발동이다."""
    w = weights(values)
    out = []
    for hid, target in targets.items():
        actual = w.get(hid, 0.0)
        if target >= bands.core_threshold_pct:
            hit, rule = abs(actual - target) >= bands.core_band_pp - 1e-9, "core"
        else:
            hit, rule = abs(actual / target - 1) >= bands.satellite_band_rel - 1e-9, "satellite"
        if hit:
            out.append(Breach(hid, target, actual, rule))
    return out


def flat_breaches(values: dict[str, float], targets: dict[str, float], band_pp: float) -> list[Breach]:
    w = weights(values)
    return [Breach(h, t, w.get(h, 0.0), "flat") for h, t in targets.items()
            if abs(w.get(h, 0.0) - t) >= band_pp - 1e-9]


def decide(policy: Policy, values, targets, bands: Bands, day: dt.date, month_ends: bool) -> tuple[str | None, list[Breach]]:
    """그날 종가 뒤의 판정. (실행 사유 또는 None, 기록할 이탈 목록)."""
    review = month_ends and bands.is_review(day)
    if policy is Policy.DAILY_5_25:
        found = band_breaches(values, targets, bands)
        if found:
            return "band", found
        return ("quarterly", []) if review else (None, [])
    if policy is Policy.MONTHLY_FLAT_5:
        if not month_ends:
            return None, []
        found = flat_breaches(values, targets, bands.core_band_pp)
        return ("monthly_band", found) if found else (None, [])
    return ("quarterly", []) if review else (None, [])


def rebalance_targets(values: dict[str, float], targets: dict[str, float], frozen: set[str]) -> dict[str, float]:
    """목표 금액(원). 매도할 수 없는 행(frozen)이 목표보다 크면 그대로 두고, 나머지를 남은 금액 안에서 목표 비율로 맞춘다."""
    total = sum(values.values())
    held = {h for h in frozen if values.get(h, 0.0) > targets[h] / 100 * total}
    rest_total = total - sum(values.get(h, 0.0) for h in held)
    rest_weight = sum(t for h, t in targets.items() if h not in held)
    out = {h: values.get(h, 0.0) for h in held}
    for h, t in targets.items():
        if h not in held:
            out[h] = rest_total * t / rest_weight
    return out
