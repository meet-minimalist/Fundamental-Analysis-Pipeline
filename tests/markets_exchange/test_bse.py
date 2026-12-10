from datetime import date, datetime

import httpx

from stockintel.markets.india import bse as b
from stockintel.markets.india.exchange_common import IST


def test_scrip_list(jload):
    recs = b.parse_scrip_list(jload("bse", "ListofScripData.json"))
    by = {r.isin: r for r in recs}
    c = by["INE00LO01017"]
    assert c.listings[0].exchange == "BSE" and c.listings[0].symbol == "543276"
    assert c.listings[0].series_or_group == "A" and c.meta["bse_scrip_id"] == "CRAFTSMAN"
    assert all(r.isin.startswith("INE") for r in recs)


def test_comheader_industry(jload):
    rec = b.parse_comheader(jload("bse", "ComHeadernew_543276.json"), "543276")
    assert (rec.macro, rec.sector, rec.industry, rec.basic_industry) == (
        "Consumer Discretionary", "Automobile and Auto Components", "Auto Components",
        "Auto Components & Equipments")
    assert rec.isin == "INE00LO01017" and rec.source == "bse"


def test_announcements(jload):
    recs, total = b.parse_announcements(jload("bse", "announcements.json"), {"513023": "INE725A01030"})
    assert total == 533 and len(recs) == 50
    r = recs[0]
    assert r.exchange_ref == "466433f5-f02d-4fc1-86ab-f10fcb54328c" and r.symbol == "513023"
    assert r.isin == "INE725A01030" and r.subcategory == "Analyst / Investor Meet"
    assert r.subject.startswith("Announcement under Regulation 30")
    assert r.attachment_url == "https://www.bseindia.com/xml-data/corpfiling/AttachLive/561a9848-8b72-447f-9a4c-ee2fe1b75534.pdf"
    assert r.raw["_attachment_alt"].startswith(b.ATTACH_HIS)
    assert r.announced_at == datetime(2026, 12, 10, 20, 35, 50, 160000, tzinfo=IST)


def test_old_attachments_use_attachhis(jload):
    recs, _ = b.parse_announcements(jload("bse", "announcements_result_543276.json"), {})
    assert all(r.attachment_url.startswith(b.ATTACH_HIS) for r in recs)
    refs = b.result_pdf_filings(recs, source="bse")
    assert len(refs) == 4 and all(r.doc_type == "results" and r.source == "bse" for r in refs)


def test_forthcoming_and_annual_reports(jload):
    ev = b.parse_forthcoming_results(jload("bse", "forthcoming_results.json"), {"542655": "INE161L01027"})
    v = next(e for e in ev if e.symbol == "542655")
    assert v.event_type == "results" and v.event_date == date(2026, 12, 10) and v.isin == "INE161L01027"
    ar = b.parse_annual_reports(jload("bse", "AnnualReport_543276.json"), "543276", "INE00LO01017")
    assert ar[0].period_end == date(2026, 3, 31) and ar[0].url.endswith(".pdf")


def test_adapter_prices_and_pagination(make_client, resp, fxp):
    pages = []

    def route(req: httpx.Request):
        p = req.url.path
        if p.endswith("_20261210_F_0000.CSV"):
            return resp.file("bse", "BhavCopy_BSE_CM_0_0_0_20261210_F_0000.CSV")
        if p.endswith("/ListofScripData/w"):
            return resp.json("bse", "ListofScripData.json")
        if p.endswith("/AnnSubCategoryGetData/w"):
            pages.append(int(req.url.params["pageno"]))
            if int(req.url.params["pageno"]) <= 2:
                return resp.json("bse", "announcements.json")
            return httpx.Response(200, json={"Table": [], "Table1": [{"ROWCNT": 533}]})
        return None

    with b.BseAdapter(http=make_client("bse", route)) as bse:
        bars = bse.daily_prices(date(2026, 12, 10))
        assert bse.daily_prices(date(2026, 12, 6)) == []
        anns = bse.announcements(datetime(2026, 12, 10, tzinfo=IST), datetime(2026, 12, 11, tzinfo=IST))
    craft = next(x for x in bars if x.isin == "INE00LO01017")
    assert craft.symbol == "543276" and craft.close
    assert not any(x.isin.startswith("INF") for x in bars)
    assert pages == [1, 2, 3] and len(anns) == 50  # page 2 repeats page 1 -> deduplicated
