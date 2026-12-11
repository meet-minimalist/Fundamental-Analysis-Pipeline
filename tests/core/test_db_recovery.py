from pathlib import Path

from stockintel.core import db


def test_recover_skips_without_data(tmp_path: Path):
    assert db.recover_embedded(tmp_path) is False


def test_recover_skips_clean_shutdown(tmp_path: Path, monkeypatch):
    (tmp_path / "PG_VERSION").write_text("16")
    calls = []

    class R:
        stdout = "Database cluster state:               shut down\n"

    def fake_run(cmd, **kw):
        calls.append(cmd[0])
        return R()

    monkeypatch.setattr(db.subprocess, "run", fake_run)
    assert db.recover_embedded(tmp_path) is False
    assert len(calls) == 1  # only pg_controldata


def test_recover_runs_after_crash(tmp_path: Path, monkeypatch):
    (tmp_path / "pgdata").mkdir()
    pgdata = tmp_path / "pgdata"
    (pgdata / "PG_VERSION").write_text("16")
    calls = []

    class R:
        stdout = "Database cluster state:               in production\n"

    def fake_run(cmd, **kw):
        calls.append(cmd)
        return R()

    monkeypatch.setattr(db.subprocess, "run", fake_run)
    assert db.recover_embedded(pgdata) is True
    assert calls[1][-1] == "start" and "recovery.log" in calls[1][-2] and "stop" in calls[2]
    assert (tmp_path / "pglog").is_dir()
