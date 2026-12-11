"""Job flows with mocked services (offline, no database)."""

from __future__ import annotations

from datetime import UTC, date, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from stockintel.core.contracts import FilingRef
from stockintel.jobs import flows


def _ref(url: str, pe: date, basis: str = "standalone", published: datetime | None = None,
         doc_type: str = "results_xbrl") -> FilingRef:
    return FilingRef(url=url, doc_type=doc_type, source="nse", isin="INE0CALJ0001", period_end=pe,
                     period_type="Q", basis=basis, published_at=published)


def test_latest_revisions_per_period_and_basis():
    refs = [
        _ref("a1", date(2026, 6, 30), published=datetime(2026, 8, 1, tzinfo=UTC)),
        _ref("a2", date(2026, 6, 30), published=datetime(2026, 8, 20, tzinfo=UTC)),  # revision
        _ref("b1", date(2026, 6, 30), basis="consolidated", published=datetime(2026, 8, 1, tzinfo=UTC)),
        _ref("c1", date(2026, 3, 31), published=datetime(2026, 5, 20, tzinfo=UTC)),
    ]
    got = [r.url for r in flows.latest_revisions(refs)]
    assert got == ["c1", "b1", "a2"]


def test_ingest_results_xbrl_skips_saved_and_tried(monkeypatch):
    from stockintel.markets.india import exchange_service as ex
    from stockintel.xbrl import service as xs

    refs = [_ref("u-old", date(2026, 3, 31)), _ref("u-new", date(2026, 6, 30)),
            _ref("u-pdf", date(2026, 6, 30), doc_type="results")]
    monkeypatch.setattr(ex, "list_result_filings", lambda isin, f, t: refs)
    monkeypatch.setattr(flows, "saved_fact_urls", lambda isin: {"u-old"})
    parsed = []
    monkeypatch.setattr(xs, "parse_and_save", lambda data, isin, url: parsed.append(url) or SimpleNamespace(
        saved=7, kind="results"))
    out = flows.ingest_results_xbrl("INE0CALJ0001", years=1, download=lambda r: b"<xbrl/>")
    assert parsed == ["u-new"] and out["skipped"] == 1 and out["facts_saved"] == 7 and out["filings"] == 2
    # second run: the ledger remembers the URL even when nothing new is in the database
    out2 = flows.ingest_results_xbrl("INE0CALJ0001", years=1, download=lambda r: b"<xbrl/>")
    assert parsed == ["u-new"] and out2["skipped"] == 2 and out2["parsed"] == 0


def test_ingest_results_xbrl_keeps_going_after_error(monkeypatch):
    from stockintel.markets.india import exchange_service as ex
    from stockintel.xbrl import service as xs

    refs = [_ref("bad", date(2026, 3, 31)), _ref("good", date(2026, 6, 30))]
    monkeypatch.setattr(ex, "list_result_filings", lambda isin, f, t: refs)
    monkeypatch.setattr(flows, "saved_fact_urls", lambda isin: set())
    monkeypatch.setattr(xs, "parse_and_save", lambda data, isin, url: SimpleNamespace(saved=1, kind="results"))

    def download(r):
        if r.url == "bad":
            raise OSError("timeout")
        return b"x"

    out = flows.ingest_results_xbrl("INE0CALJ0001", years=1, download=download)
    assert out["parsed"] == 1 and len(out["errors"]) == 1


class _Storage:
    def __init__(self, space: list[bool]):
        self.space = space

    def has_space(self) -> bool:
        return self.space.pop(0) if self.space else False

    def free_gb(self) -> float:
        return 1.0


def test_process_documents_disk_guard_and_known(monkeypatch):
    refs = [FilingRef(url=f"u{i}", doc_type="transcript", source="nse") for i in range(4)]
    monkeypatch.setattr(flows, "document_refs", lambda isin, types, years=None, max_per_type=None: refs)
    monkeypatch.setattr(flows, "parsed_urls", lambda urls: {"u0"})
    calls = []

    def process(ref, isin):
        calls.append(ref.url)
        return SimpleNamespace(status="processed", document_id=len(calls) + 100, related_document_ids=[])

    out = flows.process_documents("INE0CALJ0001", ["transcript"], storage=_Storage([True, False]), process=process)
    assert calls == ["u1"] and out["known"] == 1 and out["new_document_ids"] == [101]
    assert out["stopped"].startswith("disk guard")


def test_run_extractors_llm_unavailable(monkeypatch):
    monkeypatch.setattr(flows, "document_info", lambda d: ("rating_rationale", 1, "parsed"))
    monkeypatch.setattr(flows, "extractors_for", lambda doc_type, modules=None: ["rating"])
    llm = SimpleNamespace(is_available=lambda task="extract": False)
    out = flows.run_extractors(5, llm=llm)
    assert out["status"] == "llm_unavailable"

    from stockintel.jobs import tasks

    monkeypatch.setattr(flows, "run_extractors", lambda d, modules=None: {"status": "llm_unavailable"})
    with pytest.raises(flows.LLMNotReady):
        tasks.run_extractors(5)


def test_run_extractors_skips_unparsed_and_no_extractor(monkeypatch):
    monkeypatch.setattr(flows, "document_info", lambda d: ("transcript", 1, "pending"))
    assert flows.run_extractors(1)["status"].startswith("not parsed")
    monkeypatch.setattr(flows, "document_info", lambda d: ("other", 1, "parsed"))
    monkeypatch.setattr(flows, "extractors_for", lambda doc_type, modules=None: [])
    assert flows.run_extractors(1)["status"] == "no extractor"


def test_extractor_registry_finds_builtin():
    names = flows.extractors_for("rating_rationale")
    assert "rating" in names
    assert flows.extractors_for("annual_report", modules=["audit"]) in (["audit"], [])


def test_call_optional_missing_module_is_skipped():
    out = flows.call_optional("stockintel.not_built_yet_module", "run", "x")
    assert "skipped" in out
    out = flows.call_optional("stockintel.jobs.flows", "no_such_function")
    assert "skipped" in out


def test_backup_runs_pg_dump_and_prunes(tmp_path, monkeypatch):
    from stockintel.core import db

    monkeypatch.setattr(db, "libpq_conninfo", lambda: "postgresql://u@localhost/x")
    folder = flows.Storage().backups_dir
    folder.mkdir(parents=True)
    for i in range(16):
        (folder / f"stockintel-20260101-0000{i:02d}.dump").write_bytes(b"x")

    def fake_run(cmd, **kw):
        target = cmd[cmd.index("-f") + 1]
        Path(target).write_bytes(b"dump")
        return SimpleNamespace(returncode=0, stderr="")

    out = flows.backup_database(keep=14, pg_dump="pg_dump", run=fake_run)
    assert out["status"] == "ok" and len(list(folder.glob("*.dump"))) == 14 and len(out["removed"]) == 3


def test_backup_skips_without_pg_dump(monkeypatch):
    monkeypatch.setattr(flows, "find_pg_dump", lambda: None)
    assert flows.backup_database()["status"] == "skipped"


def test_priority_key_order():
    from stockintel.jobs.app import PRIORITY

    keys = [flows.priority_key("A", True), flows.priority_key("C", False), flows.priority_key("B", False),
            flows.priority_key("A", False), flows.priority_key("C", True, backfill=True)]
    assert keys == ["watchlist", "deep_tier", "tier_b", "normal", "backfill"]
    assert [PRIORITY[k] for k in keys] == sorted((PRIORITY[k] for k in keys), reverse=True)


def test_bootstrap_runs_steps_in_order_with_limit(monkeypatch):
    calls: list[str] = []
    comps = [{"isin": f"INE0CALJ000{i}", "symbol": f"S{i}", "tier": "C", "watchlist": False,
              "priority_key": "deep_tier"} for i in range(1, 5)]

    def rec(name, result=None):
        def f(*a, **k):
            calls.append(name)
            return result if result is not None else {"ok": True}
        return f

    monkeypatch.setattr(flows, "deep_tier_companies", lambda limit=None, isins=None: comps)
    monkeypatch.setattr(flows, "nse_symbols", lambda isins: ["S1", "S2"])
    for name in ("sync_industries", "sync_prices_range", "sync_announcements", "refresh_calendar",
                 "ingest_results_xbrl", "ingest_shareholding", "sync_surveillance", "sync_sebi",
                 "sync_exchange_fines", "sync_ratings", "sync_ibbi", "sync_news", "sync_pledges", "compute_peers",
                 "run_management", "run_business", "score_all", "update_tiers", "build_reports"):
        monkeypatch.setattr(flows, name, rec(name))
    monkeypatch.setattr(flows, "process_documents", rec("process_documents", {"new_document_ids": [9]}))
    monkeypatch.setattr(flows, "llm_available", lambda llm=None: False)

    out = flows.bootstrap_pilot(limit=2, history_quarters=2, skip=["companies"])
    assert out["companies"] == ["INE0CALJ0001", "INE0CALJ0002"]
    assert calls.index("sync_industries") < calls.index("ingest_results_xbrl") < calls.index("process_documents") \
        < calls.index("compute_peers") < calls.index("score_all") < calls.index("build_reports")
    assert calls.count("ingest_results_xbrl") == 2 and not out["failures"]
    llm_step = next(s for s in out["steps"] if s["name"] == "llm_extract")
    assert llm_step["result"]["documents_waiting"] == 2  # one new document per company


def test_bootstrap_records_failures(monkeypatch):
    comps = [{"isin": "INE0CALJ0001", "symbol": "S1", "tier": "C", "watchlist": False, "priority_key": "deep_tier"}]
    monkeypatch.setattr(flows, "deep_tier_companies", lambda limit=None, isins=None: comps)

    def boom(*a, **k):
        raise RuntimeError("source down")

    monkeypatch.setattr(flows, "ingest_results_xbrl", boom)
    out = flows.bootstrap_pilot(skip=[s for s in flows.BOOTSTRAP_STEPS if s != "results_xbrl"])
    assert "results_xbrl" in out["failures"] and "source down" in out["failures"]["results_xbrl"][0]


def test_jsonable_drops_records_and_rows():
    from stockintel.markets.india.risk_service import SyncResult

    res = flows.jsonable(SyncResult("x", fetched=2, rows=[{"a": 1}]))
    assert res["fetched"] == 2 and "rows" not in res
    assert flows.jsonable({"records": [1], "d": date(2026, 1, 1)}) == {"d": "2026-01-01"}


def test_cli_parse_kv():
    from stockintel.jobs.cli import parse_kv

    assert parse_kv(["isin=INE0CALJ0001", "years=2", "doc_types=[\"transcript\"]", "flag=true"]) == {
        "isin": "INE0CALJ0001", "years": 2, "doc_types": ["transcript"], "flag": True}
