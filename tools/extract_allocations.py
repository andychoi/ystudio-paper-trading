"""시리즈 ETF 부록 §0의 3안 표를 읽어 config/allocations.yaml을 만든다.

  uv run python tools/extract_allocations.py           # 다시 추출해 파일을 쓴다
  uv run python tools/extract_allocations.py --check   # 다시 추출한 결과가 커밋된 파일과 같은지만 본다
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import re
import sys
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from paper.model import AGES, CONFIG, PROFILE_BY_LABEL, allocation_from_dict, load_holdings  # noqa: E402

DOCS = Path.home() / "project" / "briefing" / "research" / "age-planning"
FILE = "age-portfolio-{age}-etf-composition-2026-11-26.md"
OUT = CONFIG / "allocations.yaml"
EFFECTIVE_FROM = dt.date(2026, 12, 1)

HEADING = re.compile(
    r"^### (보수|중립|공격) — 주식 (\d+)% / 채권 (\d+)% / 현금 (\d+)% \(달러 노출 (\d+)%\)\s*$")
PCT = re.compile(r"(\d+(?:\.\d+)?)%")


def pct(cell: str) -> float | None:
    m = PCT.search(cell)
    return float(m.group(1)) if m else None


def cells(line: str) -> list[str]:
    return [c.strip() for c in line.strip().strip("|").split("|")]


def holding_for(etf_cell: str, holdings) -> str:
    found = [h.id for h in holdings.values() if h.match in etf_cell]
    if len(found) != 1:
        raise ValueError(f"ETF cell {etf_cell!r} matches {found or 'no holding'}")
    return found[0]


def parse_file(path: Path, age: str, holdings) -> list[dict]:
    lines = path.read_text(encoding="utf-8").splitlines()
    out, cur = [], None
    for no, line in enumerate(lines, 1):
        if line.startswith("## §1"):
            break
        if m := HEADING.match(line):
            cur = {
                "age": age,
                "profile": PROFILE_BY_LABEL[m.group(1)].value,
                "effective_from": EFFECTIVE_FROM,
                "source_file": path.name,
                "source_line": no,
                "heading": {"equity_pct": int(m.group(2)), "bond_pct": int(m.group(3)),
                            "cash_pct": int(m.group(4)), "usd_exposure_pct": int(m.group(5))},
                "rows": {},
            }
            out.append(cur)
            continue
        if cur is None or not line.startswith("| ") or line.startswith("| 슬리브"):
            continue
        c = cells(line)
        if c[0].startswith("**합계"):
            cur["doc_totals"] = {"fee_pct": pct(c[3]), "yield_pct": pct(c[4]), "line": no}
            cur = None
            continue
        hid = holding_for(c[1], holdings)
        cur["rows"][hid] = {"pct": pct(c[2]), "fee_pct": pct(c[3]), "yield_pct": pct(c[4]), "line": no}
    return out


def extract(docs: Path = DOCS) -> dict:
    holdings = load_holdings()
    allocations, sources = [], {}
    for age in AGES:
        path = docs / FILE.format(age=age)
        sources[path.name] = hashlib.sha256(path.read_bytes()).hexdigest()
        found = parse_file(path, age, holdings)
        if len(found) != 3:
            raise ValueError(f"{path.name}: expected 3 allocation tables in §0, found {len(found)}")
        allocations += found
    for a in allocations:
        allocation_from_dict(a, holdings)  # 합 100, 알 수 없는 행, 중복을 여기서 거른다
    return {"source": {"repo": "andychoi/briefing", "dir": "research/age-planning", "sha256": sources},
            "allocations": allocations}


class _NoAliases(yaml.SafeDumper):
    def ignore_aliases(self, data):
        return True


def render(data: dict) -> str:
    header = ("# tools/extract_allocations.py가 만든 파일이다. 손으로 고치지 말고 다시 추출한다.\n"
              "# 각 행의 line은 source_file의 줄 번호다.\n")
    return header + yaml.dump(data, Dumper=_NoAliases, allow_unicode=True, sort_keys=False, width=120)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--docs", type=Path, default=DOCS)
    args = ap.parse_args(argv)
    data = extract(args.docs)
    text = render(data)
    n = len(data["allocations"])
    if args.check:
        if not OUT.exists() or OUT.read_text(encoding="utf-8") != text:
            print(f"{OUT.relative_to(CONFIG.parent)} differs from a fresh extraction; rerun without --check")
            return 1
        print(f"{n} allocations, all sum to 100, {OUT.relative_to(CONFIG.parent)} matches the series documents")
        return 0
    OUT.write_text(text, encoding="utf-8")
    print(f"wrote {n} allocations to {OUT.relative_to(CONFIG.parent)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
