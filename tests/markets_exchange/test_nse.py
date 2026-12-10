from datetime import date, datetime
from decimal import Decimal

import httpx

from stockintel.markets.india import nse as n
from stockintel.markets.india.exchange_common import IST


def test_equity_list(fxp):
    recs = n.parse_equity_list(fxp("nse", "EQUITY_L.csv").read_text(encoding="utf-8"))
    by = {r.listings[0].symbol: r for r in recs}
    c = by["CRAFTSMAN"]
    assert c.isin == "INE00LO01017" and c.face_value == Decimal("5")
    assert c.listings[0].series_or_group == "EQ" and c.listings[0].listed_on == date(2021, 3, 25)
    assert by["AGSTRA"].listings[0].series_or_group == "BZ"
    sme = n.parse_equity_list(fxp("nse", "SME_EQUITY_L.csv").read_text(encoding="utf-8"), sme=True)
    assert sme and sme[0].meta == {"nse_sme": True} and sme[0].listings[0].listed_on == date(2026, 12, 8)


def test_announcements(jload):
    recs = n.parse_announcements(jload("nse", "announcements.json"))
    assert len(recs) > 100
    r = recs[0]
    assert r.exchange == "NSE" and r.exchange_ref == "106884084" and r.symbol == "MOTHERSON"
    assert r.isin == "INE775A01035" and r.category == "General Updates"
    assert r.announced_at == datetime(2026, 12, 10, 20, 27, 2, tzinfo=IST)
    assert r.attachment_url.startswith("https://") and r.attachment_url.endswith(".pdf")
    assert "voiceSummary" not in r.raw
    assert len({x.exchange_ref for x in recs}) == len(recs)


def test_event_calendar(jload):
    recs = n.parse_event_calendar(jload("nse", "event_calendar.json"), {"VIKASLIFE": "INE161L01027"})
    vik = next(r for r in recs if r.symbol == "VIKASLIFE")
    assert vik.event_type == "results" and vik.period_end == date(2026, 6, 30) and vik.isin == "INE161L01027"
    split = next(r for r in recs if r.symbol == "GALAXYSURF")
    assert split.event_type == "board_meeting" and split.purpose == "Stock Split" and split.period_end is None


def test_integrated_results(jload):
    refs = n.parse_integrated_results(jload("nse", "integrated_results_CRAFTSMAN.json"))
    pdfs = [r for r in refs if r.doc_type == "results"]
    assert len(pdfs) == 2 and all("/null" not in r.url for r in refs)  # ".../corporate/null" is skipped
    assert sum(r.doc_type == "results_xbrl" for r in refs) == 20  # first page of 21 rows
    first = refs[0]
    assert first.period_end == date(2026, 9, 30) and first.basis == "standalone" and first.period_type == "Q"
    assert first.meta["submission"] == "Revision" and first.url.endswith(".xml")
    assert {r.basis for r in refs} == {"standalone", "consolidated"}


def test_legacy_results(jload):
    refs = n.parse_legacy_results(jload("nse", "legacy_results_CRAFTSMAN.json"))
    r = refs[0]
    assert r.isin == "INE00LO01017" and r.period_end == date(2024, 12, 31) and r.period_type == "Q"
    assert r.basis == "consolidated" and refs[1].basis == "standalone"
    assert r.meta["audited"] == "Un-Audited"


def test_result_pdfs_from_announcements(jload):
    anns = n.parse_announcements(jload("nse", "announcements_CRAFTSMAN.json"))
    refs = n.result_pdf_filings(anns)
    assert len(refs) >= 4
    assert all(r.doc_type == "results" for r in refs)
    assert date(2026, 9, 30) in {r.period_end for r in refs}


def test_annual_reports(jload):
    refs = n.parse_annual_reports(jload("nse", "annual_reports_CRAFTSMAN.json"), "CRAFTSMAN", "INE00LO01017")
    assert refs[0].period_end == date(2026, 3, 31) and refs[0].period_type == "FY"
    assert refs[0].doc_type == "annual_report" and refs[0].url.endswith(".pdf")
    assert refs[0].published_at == datetime(2026, 6, 27, 18, 3, 37, tzinfo=IST)


def test_shareholding(jload):
    data = jload("nse", "shareholding_CRAFTSMAN.json")
    recs = n.parse_shareholding(data)
    q = {(r.period_end, r.category): r.pct for r in recs}
    assert q[(date(2026, 9, 30), "promoter")] == 42.41 and q[(date(2026, 9, 30), "public")] == 57.59
    assert all(r.period_end != date(2026, 6, 18) for r in recs)  # not a quarter end
    files = n.parse_shareholding_filings(data)
    assert files[0].doc_type == "shareholding_xbrl" and files[0].isin == "INE00LO01017"
    assert any(f.period_type == "I" for f in files)


def test_insider_and_pledges(jload):
    trades = n.parse_insider_trades(jload("nse", "pit_OLECTRA.json"), {"OLECTRA": "INE260D01016"})
    t = trades[0]
    assert t.txn_type == "sell" and t.shares == 5000 and t.person_category == "Promoter Group"
    assert t.txn_date_from == date(2022, 2, 4) and t.source_ref.startswith("NSE:PIT:")
    files = n.parse_insider_filings(jload("nse", "pit_filings.json"), {"AURUM": "INE898S01010"})
    assert files[0].meta["kind"] == "insider_trading_xbrl" and files[0].isin == "INE898S01010"
    data = jload("nse", "pledges.json")
    names = {n.normalize_company_name(r["comName"]): f"INE{i:08d}0" for i, r in enumerate(data["data"])}
    pl = n.parse_pledges(data, names)
    assert pl and pl[0].as_of == date(2026, 9, 30) and pl[0].promoter_holding_pct == 45.04
    assert any((p.pledged_pct_of_promoter or 0) > 0 for p in pl)


def test_deals(fxp):
    deals = n.parse_deals_csv(fxp("nse", "bulk.csv").read_text(encoding="utf-8"), "bulk", {"AJPACK": "INE0HTK01014"})
    d = deals[0]
    assert d.symbol == "AJPACK" and d.isin == "INE0HTK01014" and d.side == "buy" and d.quantity == 91200
    assert d.price == 231.13 and d.deal_date == date(2026, 12, 10)
    block = n.parse_deals_csv(fxp("nse", "block.csv").read_text(encoding="utf-8"), "block")
    assert block[0].deal_type == "block" and block[0].isin is None


def test_quote_industry_parser():
    # The live API refuses this client (HTTP 403); shape from the NSE quote page.
    data = {"info": {"isin": "INE00LO01017"}, "industryInfo": {
        "macro": "Consumer Discretionary", "sector": "Automobile and Auto Components",
        "industry": "Auto Components", "basicIndustry": "Auto Components & Equipments"}}
    rec = n.parse_quote_industry(data, "CRAFTSMAN")
    assert rec.basic_industry == "Auto Components & Equipments" and rec.isin == "INE00LO01017"
    assert n.parse_quote_industry({}, "X") is None


def _nse_route(resp, extra=None):
    def route(req: httpx.Request):
        p = req.url.path
        if extra and (r := extra(req)) is not None:
            return r
        if p == "/":
            return httpx.Response(200, text="<html></html>")
        if p.endswith("EQUITY_L.csv") and "SME" not in p:
            return resp.file("nse", "EQUITY_L.csv")
        if p.endswith("SME_EQUITY_L.csv"):
            return resp.file("nse", "SME_EQUITY_L.csv")
        if p.endswith("_20261210_F_0000.csv.zip"):
            return resp.file("nse", "BhavCopy_NSE_CM_0_0_0_20261210_F_0000.csv.zip")
        if p.endswith("sec_bhavdata_full_10122026.csv"):
            return resp.file("nse", "sec_bhavdata_full_10122026.csv")
        if p == "/api/integrated-filing-results":
            return resp.json("nse", "integrated_results_CRAFTSMAN.json")
        if p == "/api/corporates-financial-results":
            return resp.json("nse", "legacy_results_CRAFTSMAN.json")
        if p == "/api/corporate-announcements":
            return resp.json("nse", "announcements_CRAFTSMAN.json")
        if p == "/api/quote-equity":
            return httpx.Response(403)
        return None
    return route


def test_adapter_prices_and_holiday(make_client, resp):
    calls = []
    with n.NseAdapter(http=make_client("nse", _nse_route(resp), calls)) as nse:
        bars = nse.daily_prices(date(2026, 12, 10))
        assert nse.daily_prices(date(2026, 12, 6)) == []  # holiday: 404
    by = {b.symbol: b for b in bars}
    c = by["CRAFTSMAN"]
    assert c.isin == "INE00LO01017" and c.close and c.volume and c.delivery_qty
    assert all(b.isin.startswith("INE") for b in bars)
    assert "SGBJUN28" not in by  # gold bonds are not company equity
    assert len({b.isin for b in bars}) == len(bars)


def test_adapter_quote_refused_stops(make_client, resp):
    calls = []
    with n.NseAdapter(http=make_client("nse", _nse_route(resp), calls)) as nse:
        out = nse.industry_classification(["CRAFTSMAN", "GABRIEL", "OLECTRA"], use_cache=False)
    assert out == {} and nse.quote_refused == "HTTP 403"
    assert sum(1 for r in calls if r.url.path == "/api/quote-equity") == 1


def test_adapter_result_filings(make_client, resp):
    with n.NseAdapter(http=make_client("nse", _nse_route(resp))) as nse:
        refs = nse.financial_result_filings("CRAFTSMAN", date(2024, 4, 1), date(2026, 12, 10))
    types = {r.doc_type for r in refs}
    assert types == {"results_xbrl", "results"}
    assert all(r.isin == "INE00LO01017" for r in refs)
    assert refs[0].period_end == date(2026, 9, 30)
    assert min(r.period_end for r in refs if r.doc_type == "results_xbrl") >= date(2024, 4, 1)
