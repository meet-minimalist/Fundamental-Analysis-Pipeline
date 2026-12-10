"""Exchange surveillance lists -> ``SurveillanceRecord``.

NSE (public JSON, needs the homepage session cookie):
* ``/api/reportASM`` -> {"longterm": {"data": [...]}, "shortterm": {"data": [...]}}  (ASM_LT / ASM_ST)
* ``/api/reportGSM`` -> [...]  (GSM stages and IBC; combined codes such as "LTASM I & GSM 0 (50)")
* ``/api/reportESM`` -> [...]  (ESM stages)
* ``nsearchives /content/equities/sec_list.csv`` -> series BE / BZ = trade-for-trade (T2T)
* non-compliant companies workbook (see ``exchange_actions``) -> movement to "Z" category

BSE lists are not collected yet (no public JSON mapped; see report).
"""

from __future__ import annotations

import csv
import io
import re
from datetime import date, datetime
from typing import Any

from stockintel.core.contracts import SurveillanceRecord
from stockintel.core.http import HealthHook, HttpClient
from stockintel.core.logging import get_logger

log = get_logger(__name__)

NSE_SEC_LIST = "https://nsearchives.nseindia.com/content/equities/sec_list.csv"
_ROMAN = r"(?:0|IV|V?I{0,3}|IX|X)"


def _stage(text: str) -> str | None:
    m = re.search(rf"(?:Stage|-)\s*({_ROMAN})\b", text or "", re.I)
    if m and m.group(1):
        return m.group(1).upper()
    return None


def _as_of(raw: Any, default: date) -> date:
    if not raw:
        return default
    for fmt in ("%d-%b-%Y %H:%M:%S", "%d-%b-%Y"):
        try:
            return datetime.strptime(str(raw).strip(), fmt).date()
        except ValueError:
            continue
    return default


def parse_surv_code(code: str) -> list[tuple[str, str | None]]:
    """"LTASM I & GSM 0 (50)" -> [("ASM_LT", "I"), ("GSM", "0")]; "IBC - Receipt & GSM 0 (62)" -> IBC + GSM."""
    code = re.sub(r"\(\d+\)\s*$", "", code or "").strip()
    out: list[tuple[str, str | None]] = []
    for part in re.split(r"\s*&\s*", code):
        p = part.strip()
        up = p.upper()
        m = re.search(rf"\b({_ROMAN})\s*$", up.replace("-", " ").strip())
        stage = m.group(1) if m and m.group(1) else None
        if up.startswith("LTASM"):
            out.append(("ASM_LT", stage))
        elif up.startswith("STASM"):
            out.append(("ASM_ST", stage))
        elif up.startswith("GSM"):
            out.append(("GSM", stage))
        elif up.startswith("ESM"):
            out.append(("ESM", stage))
        elif up.startswith("IBC"):
            ibc = p.split("-", 1)[1].strip() if "-" in p else None
            out.append(("IBC", ibc))
    return out


def parse_nse_asm(data: dict[str, Any], today: date) -> list[SurveillanceRecord]:
    out = []
    for key, measure in (("longterm", "ASM_LT"), ("shortterm", "ASM_ST")):
        for row in (data.get(key) or {}).get("data") or []:
            stage = _stage(row.get("asmSurvIndicator") or "") or _stage(row.get("survCode") or "")
            out.append(SurveillanceRecord(exchange="NSE", symbol=row.get("symbol"), isin=row.get("isin"),
                                          measure=measure, stage=stage, as_of=_as_of(row.get("asmTime"), today)))
    return dedupe(out)


def parse_nse_coded(rows: list[dict[str, Any]], time_key: str, today: date) -> list[SurveillanceRecord]:
    out = []
    for row in rows or []:
        for measure, stage in parse_surv_code(row.get("survCode") or ""):
            out.append(SurveillanceRecord(exchange="NSE", symbol=row.get("symbol"), isin=row.get("isin"),
                                          measure=measure, stage=stage, as_of=_as_of(row.get(time_key), today)))
    return dedupe(out)


def parse_nse_sec_list(text: str, today: date) -> list[SurveillanceRecord]:
    """Series BE / BZ in the NSE security list = trade-for-trade segment."""
    out = []
    for row in csv.DictReader(io.StringIO(text)):
        series = (row.get("Series") or "").strip().upper()
        if series in {"BE", "BZ"}:
            out.append(SurveillanceRecord(exchange="NSE", symbol=(row.get("Symbol") or "").strip(),
                                          measure="T2T", stage=series, as_of=today))
    return dedupe(out)


def dedupe(records: list[SurveillanceRecord]) -> list[SurveillanceRecord]:
    seen: dict[tuple, SurveillanceRecord] = {}
    for r in records:
        seen.setdefault((r.exchange, r.isin or r.symbol, r.measure, r.as_of), r)
    return list(seen.values())


class NseSurveillance:
    def __init__(self, http: HttpClient | None = None, *, health_hook: HealthHook | None = None):
        self._own = http is None
        self.http = http or HttpClient("nse", health_hook=health_hook)
        self._warm = False

    def close(self) -> None:
        if self._own:
            self.http.close()

    def _api(self, path: str, referer: str) -> Any:
        if not self._warm:
            self.http.warmup("/")
            self._warm = True
        return self.http.get_json(path, headers={"Referer": self.http.url(referer), "Accept": "application/json"})

    def collect(self, today: date | None = None, *, include_t2t: bool = True) -> list[SurveillanceRecord]:
        today = today or date.today()
        out: list[SurveillanceRecord] = []
        out += parse_nse_asm(self._api("/api/reportASM", "/reports/asm"), today)
        out += parse_nse_coded(self._api("/api/reportGSM", "/reports/gsm"), "gsmTime", today)
        out += parse_nse_coded(self._api("/api/reportESM", "/reports/esm"), "esmTime", today)
        if include_t2t:
            out += parse_nse_sec_list(self.http.get_text(NSE_SEC_LIST), today)
        return dedupe(out)
