import sys

from stockintel.core import power


def test_keep_awake_disabled_does_nothing(monkeypatch):
    calls = []
    monkeypatch.setattr(power, "_set_state", lambda flags: calls.append(flags) or True)
    with power.keep_awake(False) as active:
        assert active is False
    assert calls == []


def test_keep_awake_sets_and_clears(monkeypatch):
    calls = []
    monkeypatch.setattr(power, "_set_state", lambda flags: calls.append(flags) or True)
    with power.keep_awake(True) as active:
        assert active is True
    assert calls == [power.ES_CONTINUOUS | power.ES_SYSTEM_REQUIRED, power.ES_CONTINUOUS]


def test_set_state_is_noop_off_windows(monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    assert power._set_state(power.ES_CONTINUOUS) is False
