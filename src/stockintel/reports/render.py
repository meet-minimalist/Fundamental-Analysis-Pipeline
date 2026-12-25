"""Render Markdown reports from a fact pack (Jinja2 templates in ``reports/templates``).

Every number in a report comes from the fact pack through a template filter. The narrative
(optional, from ``reports.narrative``) is inserted as text blocks; when it is missing the report
says "Narrative pending".
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from jinja2 import Environment, FileSystemLoader, StrictUndefined, Undefined

DISCLAIMER = "Personal research tool. Not investment advice."
TEMPLATES = Path(__file__).parent / "templates"
NA = "n/a"

KEY_METRICS = ("roe", "roce", "roce_3y_avg", "roa", "ebitda_margin_ttm", "pat_margin_ttm", "gross_margin_ttm",
               "margin_stability_5y", "debt_to_equity", "interest_coverage", "cfo_to_ebitda_3y", "cfo_to_pat",
               "receivable_days", "inventory_days", "cash_conversion_cycle", "piotroski_f", "altman_z", "beneish_m",
               "nim_proxy", "gnpa_pct", "nnpa_pct", "capital_adequacy_ratio", "cost_to_income", "credit_cost",
               "promoter_holding", "pledge_pct")

LABELS = {
    "pe_ttm": "P/E (TTM)", "pb": "P/B", "ev_ebitda": "EV/EBITDA", "ev": "Enterprise value", "market_cap": "Market cap",
    "fcf_yield": "FCF yield", "roe": "ROE", "roce": "ROCE", "roa": "ROA", "roce_3y_avg": "ROCE 3-year average",
    "eps_diluted": "EPS diluted", "pat": "PAT", "ebitda": "EBITDA", "fcf": "Free cash flow", "nii": "Net interest income",
    "cfo_to_ebitda_3y": "CFO / EBITDA 3 years", "cfo_to_pat": "CFO / PAT", "ebitda_margin_pct": "EBITDA margin %",
    "gnpa_pct": "Gross NPA", "nnpa_pct": "Net NPA", "nim_proxy": "NIM (proxy)", "beneish_m": "Beneish M-score",
    "altman_z": "Altman Z''", "piotroski_f": "Piotroski F-score", "cash_from_operations": "Cash from operations",
    "capex": "Capex", "management_governance": "Management and governance", "pe_vs_own_history": "P/E vs own history",
    "ev_ebitda_vs_peers": "EV/EBITDA vs peers",
}


_WORDS = {"yoy": "YoY", "qoq": "QoQ", "cagr": "CAGR", "ttm": "TTM", "ebitda": "EBITDA", "pat": "PAT", "eps": "EPS",
          "pe": "P/E", "pb": "P/B", "ev": "EV", "fcf": "FCF", "roe": "ROE", "roce": "ROCE", "cfo": "CFO", "pbt": "PBT",
          "q": "(quarter)", "3y": "3 years", "5y": "5 years", "4q": "4 quarters", "kmp": "KMP", "mna": "M&A",
          "inr": "INR", "pct": "%", "npa": "NPA", "fii": "FII", "dii": "DII", "mf": "MF"}


def label(key: Any) -> str:
    k = str(key or "")
    if k in LABELS:
        return LABELS[k]
    words = [_WORDS.get(w, w) for w in k.replace("-", "_").split("_") if w]
    text = " ".join(words).strip()
    return text[:1].upper() + text[1:]


def num(v: Any, digits: int = 1) -> str:
    if v is None or isinstance(v, Undefined):
        return NA
    try:
        f = float(v)
    except (TypeError, ValueError):
        return str(v)
    return f"{f:,.{digits}f}"


def pct100(v: Any) -> str:
    """Share 0..1 -> percent text without decimals."""
    if v is None or isinstance(v, Undefined):
        return NA
    return f"{num(float(v) * 100, 0)}"


def crore(v: Any, digits: int = 1) -> str:
    """INR value -> INR crore text."""
    if v is None or isinstance(v, Undefined):
        return NA
    return num(float(v) / 1e7, digits)


def metric(entry: Any) -> str:
    """A fact-pack metric entry ({value, unit, ...}) as text, or n/a with the reason."""
    if not isinstance(entry, dict):
        return num(entry, 2)
    v, unit = entry.get("value"), (entry.get("unit") or "")
    if v is None:
        reason = entry.get("reason")
        return f"{NA} ({reason})" if reason else NA
    if unit == "pct":
        return f"{num(v, 1)}%"
    if unit == "x":
        return f"{num(v, 2)}x"
    if unit in ("INR", "inr"):
        return f"INR {crore(v)} cr"
    if unit in ("INR crore", "inr_cr", "cr"):
        return f"INR {num(v, 1)} cr"
    if unit == "pp":
        return f"{num(v, 1)} pp"
    if unit == "days":
        return f"{num(v, 0)} days"
    return num(v, 2)


def cell(text: Any, limit: int = 120) -> str:
    """Text safe for a Markdown table cell or list item (one line, no pipes)."""
    if text is None or isinstance(text, Undefined):
        return ""
    s = " ".join(str(text).split()).replace("|", "/")
    return s if len(s) <= limit else s[: limit - 3].rstrip() + "..."


def src(ids: Any) -> str:
    if not ids or isinstance(ids, Undefined):
        return ""
    if isinstance(ids, str):
        ids = [ids]
    ids = [i for i in ids if i]
    return ("[" + ", ".join(ids) + "]") if ids else ""


def factvalue(value: Any) -> str:
    """Short text of an extracted-fact value dict."""
    if not isinstance(value, dict):
        return cell(value, 200)
    for key in ("summary", "text", "description", "name", "statement", "claim", "target_text"):
        if value.get(key):
            extra = [f"{k}: {cell(v, 40)}" for k, v in value.items()
                     if k != key and isinstance(v, str | int | float) and v not in ("", None)][:3]
            return cell(str(value[key]) + (f" ({'; '.join(extra)})" if extra else ""), 240)
    parts = [f"{k}: {cell(v, 60)}" for k, v in value.items() if isinstance(v, str | int | float) and v not in ("", None)]
    return cell("; ".join(parts) or json.dumps(value)[:200], 240)


def change(ch: dict[str, Any]) -> str:
    kind = ch.get("kind")
    item = label(ch.get("item"))
    if kind in ("score", "pillar", "metric"):
        return f"{item}: {num(ch.get('from'), 2)} -> {num(ch.get('to'), 2)}"
    if kind == "price":
        return f"Price: INR {num(ch.get('from'), 2)} -> INR {num(ch.get('to'), 2)} ({num(ch.get('change_pct'), 1)}%)"
    if kind == "flag_opened":
        return f"New {ch.get('severity')} flag: {ch.get('title')}"
    if kind == "flag_closed":
        return f"Flag closed: {ch.get('title')}"
    if kind == "rating":
        return f"Rating: {ch.get('item')} {ch.get('action')} {ch.get('to') or ''} on {ch.get('date')}"
    if kind == "third_party":
        return f"New third-party report: {ch.get('item')} - {cell(ch.get('title'), 100)}"
    return cell(json.dumps(ch), 160)


def environment() -> Environment:
    env = Environment(loader=FileSystemLoader(str(TEMPLATES)), undefined=StrictUndefined, autoescape=False,
                      trim_blocks=False, lstrip_blocks=False, keep_trailing_newline=True)
    env.undefined = _LenientUndefined
    env.filters.update({"num": num, "cr": crore, "metric": metric, "label": label, "cell": cell, "src": src,
                        "factvalue": factvalue, "change": change, "pct100": pct100})
    return env


class _LenientUndefined(Undefined):
    """Missing keys render as empty text (fact packs are sparse); attribute access stays safe."""

    def __getattr__(self, name: str) -> Any:
        if name.startswith("__"):
            raise AttributeError(name)
        return self

    def __getitem__(self, key: Any) -> Any:
        return self


# --------------------------------------------------------------------------- company report


def strengths_weaknesses(pack: dict[str, Any], hi: float = 75.0, lo: float = 25.0, n: int = 5
                         ) -> tuple[list[dict], list[dict]]:
    items = []
    for pname, pl in ((pack.get("scores") or {}).get("pillars") or {}).items():
        for cname, comp in (pl.get("components") or {}).items():
            if comp.get("score") is None:
                continue
            items.append({"pillar": pname, "name": cname, **comp})
    strong = sorted((x for x in items if x["score"] >= hi), key=lambda x: -x["score"])[:n]
    weak = sorted((x for x in items if x["score"] <= lo), key=lambda x: x["score"])[:n]
    return strong, weak


def _narrative_fn(narrative: dict[str, Any] | None):
    def block(section: str) -> str:
        item = (narrative or {}).get(section) or {}
        if item.get("status") == "ok" and item.get("text"):
            by = item.get("model") or "a language model"
            return item["text"].strip() + f"\n\n_(Text written by {by}, only from the facts in this report.)_\n"
        if item.get("status") == "error":
            return "_Narrative pending (the language model gave no usable text)._\n"
        return "_Narrative pending (local language model not available)._\n"
    return block


def _facts_fn(pack: dict[str, Any]):
    def block(module: str, title: str) -> str:
        facts = (((pack.get("business") or {}).get("facts") or {}).get(module)
                 or ((pack.get("management") or {}).get("facts") or {}).get(module) or [])
        if not facts:
            return f"\n**{title}:** not disclosed or not extracted yet.\n"
        lines = ["", f"**{title}**", ""]
        for f in facts[:12]:
            period = f" ({f['period_end']})" if f.get("period_end") else ""
            lines.append(f"- {label(f.get('key'))}{period}: {factvalue(f.get('value'))} {src(f.get('src'))}".rstrip())
        return "\n".join(lines) + "\n"
    return block


def render_company(pack: dict[str, Any], narrative: dict[str, Any] | None = None) -> str:
    strong, weak = strengths_weaknesses(pack)
    tpl = environment().get_template("company.md.j2")
    text = tpl.render(pack=pack, strengths=strong, weaknesses=weak, key_metrics=KEY_METRICS,
                      narrative=_narrative_fn(narrative), facts_block=_facts_fn(pack), disclaimer=DISCLAIMER)
    return _tidy(text)


def render_digest(data: dict[str, Any]) -> str:
    return _tidy(environment().get_template("weekly_digest.md.j2").render(data=data, disclaimer=DISCLAIMER))


def render_alerts(data: dict[str, Any]) -> str:
    return _tidy(environment().get_template("alerts.md.j2").render(data=data, disclaimer=DISCLAIMER))


def _tidy(text: str) -> str:
    """Collapse 3+ blank lines; make sure the disclaimer is the last line."""
    lines, blank = [], 0
    for line in text.splitlines():
        if not line.strip():
            blank += 1
            if blank > 1:
                continue
        else:
            blank = 0
        lines.append(line.rstrip())
    out = "\n".join(lines).strip() + "\n"
    if not out.rstrip().endswith(DISCLAIMER):
        out += f"\n{DISCLAIMER}\n"
    return out
