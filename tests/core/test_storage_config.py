from stockintel.core.config import deep_merge, get_settings, load_yaml, source_config
from stockintel.core.storage import Storage


def test_settings_env_override(monkeypatch, tmp_path):
    s = get_settings()
    assert s.data_root == (tmp_path / "data")  # from the autouse fixture
    assert s.universe.mode in {"pilot", "india_all"}


def test_source_config_applies_defaults():
    cfg = source_config("sebi")
    assert cfg["min_interval_seconds"] == 3.0
    assert cfg["respect_robots"] is True
    assert cfg["base_url"].startswith("https://")


def test_llm_config_has_no_claude():
    llm = load_yaml("llm")
    text = str(llm).lower()
    assert "claude" not in text and "anthropic" not in text


def test_deep_merge():
    assert deep_merge({"a": {"b": 1, "c": 2}}, {"a": {"c": 3}}) == {"a": {"b": 1, "c": 3}}


def test_storage_round_trip(tmp_path):
    st = Storage(tmp_path)
    f = st.save_raw(b"abc", company_key="INE000000001", doc_type="annual_report", period="FY25")
    assert f.path.exists() and f.size == 3
    again = st.save_raw(b"abc", company_key="INE000000001", doc_type="annual_report", period="FY25")
    assert again.path == f.path
    tp = st.save_pages(["page one", "page two"], company_key="INE000000001", doc_type="annual_report", sha256=f.sha256)
    assert Storage.load_pages(tp) == ["page one", "page two"]
    assert st.free_gb() > 0
