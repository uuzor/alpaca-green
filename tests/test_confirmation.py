from bot.confirmation import ConfirmationTracker
from bot.strategies import Signal


def test_signal_confirms_after_required_consecutive_bars():
    t = ConfirmationTracker(required_bars=2)
    assert t.update("BTC/USD|trend", Signal.LONG) is False   # first bar
    assert t.update("BTC/USD|trend", Signal.LONG) is True    # second consecutive bar


def test_interruption_resets_count():
    t = ConfirmationTracker(required_bars=2)
    assert t.update("k", Signal.LONG) is False
    assert t.update("k", Signal.NONE) is False               # noise bar breaks the streak
    assert t.update("k", Signal.LONG) is False               # count restarts
    assert t.update("k", Signal.LONG) is True


def test_direction_change_restarts_count():
    t = ConfirmationTracker(required_bars=2)
    t.update("k", Signal.LONG)
    assert t.update("k", Signal.SHORT) is False
    assert t.update("k", Signal.SHORT) is True


def test_flat_never_confirms_and_clears_state():
    t = ConfirmationTracker(required_bars=2)
    t.update("k", Signal.LONG)
    assert t.update("k", Signal.FLAT) is False
    assert t.update("k", Signal.LONG) is False               # streak was cleared
