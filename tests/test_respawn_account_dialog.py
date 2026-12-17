"""The account-mismatch startup dialog is answered, and never by a blind Enter.

Its default is "Exit Claude Code"; the confirm screen defaults to "Go Back".
A fake tmux pane steps through both screens and records every key.
"""
import importlib.util
import os

import pytest

_spec = importlib.util.spec_from_file_location(
    "respawn", os.path.join(os.path.dirname(__file__), "..", ".claude",
                            "skills", "respawn-sessions", "respawn.py"))
respawn = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(respawn)

HEADER = ["This session belongs to another account",
          "Started as    old@x", "Logged in as  new@x"]
DIALOG = ["Exit Claude Code", "Change login", "Copy to new@x and continue",
          "Continue, and don't ask again for old@x -> new@x"]
CONFIRM = ["Continue", "Go Back"]


class FakePane:
    def __init__(self, lag=0, header_stays=False, numbered=False):
        self.screen, self.cursor, self.keys = "dialog", 0, []
        self.lag, self.header_stays, self.numbered = lag, header_stays, numbered
        self.shown = None  # (screen, cursor) the pane renders; lags the truth
        self.pending = 0

    def lines(self):
        return DIALOG if self.screen == "dialog" else CONFIRM

    def capture(self, _s):
        # A lagging pane keeps showing the previous state for `lag` captures.
        if self.pending > 0 and self.shown is not None:
            self.pending -= 1
            screen, cursor = self.shown
        else:
            screen, cursor = self.screen, self.cursor
            self.shown = (screen, cursor)
        if screen == "live":
            return "> \nauto mode on (shift+tab to cycle)"
        opts = DIALOG if screen == "dialog" else CONFIRM
        out = (HEADER if screen == "dialog" or self.header_stays
               else ["Are you sure?"])
        out = out + [("\u276f " if i == cursor else "  ")
                     + (f"{i + 1}. " if self.numbered else "") + l
                     for i, l in enumerate(opts)]
        footer = "enter to confirm \u00b7 esc to exit"
        return "\n".join(out + [footer])

    def send(self, _s, *keys):
        for k in keys:
            self.keys.append(k)
            self.pending = self.lag
            n = len(self.lines())
            if k == "Down":
                self.cursor = min(self.cursor + 1, n - 1)
            elif k == "Up":
                self.cursor = max(self.cursor - 1, 0)
            elif k == "Enter":
                hl = self.lines()[self.cursor]
                if self.screen == "dialog" and hl.startswith("Continue, and"):
                    self.screen, self.cursor = "confirm", 1  # Go Back
                elif self.screen == "confirm" and hl == "Continue":
                    self.screen = "live"
                else:
                    self.screen = "wrong:" + hl
        return True


def _install(monkeypatch, p):
    monkeypatch.setattr(respawn, "tmux_capture_pane", p.capture)
    monkeypatch.setattr(respawn, "tmux_send_keys", p.send)
    monkeypatch.setattr(respawn, "tmux_send_enter", lambda s: p.send(s, "Enter"))
    monkeypatch.setattr(respawn.time, "sleep", lambda _x: None)
    return p


@pytest.fixture
def pane(monkeypatch):
    return _install(monkeypatch, FakePane())


def test_account_dialog_reaches_live_session(pane):
    respawn.auto_accept_dialogs_tmux(["s"])
    assert pane.screen == "live"
    assert pane.keys == ["Down", "Down", "Down", "Enter", "Up", "Enter"]


def test_enter_only_after_highlight_matches(pane):
    pane.cursor = 3  # already on the wanted option
    assert respawn.select_and_confirm("s", respawn.ACCOUNT_CHOICE, "Down")
    assert pane.keys == ["Enter"]


def test_no_enter_when_target_never_highlighted(pane, monkeypatch):
    monkeypatch.setattr(pane, "send", lambda s, *k: True)
    assert not respawn.select_and_confirm("s", "No such option", "Down")
    assert "Enter" not in pane.keys


def test_lagging_redraw_does_not_misfire(monkeypatch):
    p = _install(monkeypatch, FakePane(lag=2))
    respawn.auto_accept_dialogs_tmux(["s"])
    assert p.screen == "live"
    assert not p.screen.startswith("wrong")


def test_confirm_screen_with_header_still_in_view(monkeypatch):
    p = _install(monkeypatch, FakePane(header_stays=True))
    respawn.auto_accept_dialogs_tmux(["s"])
    assert p.screen == "live"
    assert p.keys.count("Down") == 3  # no Down presses on the confirm screen


def test_numbered_options(monkeypatch):
    p = _install(monkeypatch, FakePane(numbered=True))
    respawn.auto_accept_dialogs_tmux(["s"])
    assert p.screen == "live"


def test_no_second_enter_while_confirm_still_drawn(monkeypatch):
    """A pane that keeps showing the confirm screen after we answered it must
    get no further key; a second Enter would hit the next prompt."""
    p = _install(monkeypatch, FakePane())
    state = {}
    region = lambda: respawn.dialog_region(p.capture("s"))
    assert respawn.handle_account_dialog("s", region(), state) is True
    assert respawn.handle_account_dialog("s", region(), state) is True
    assert p.screen == "live"
    keys = list(p.keys)
    # pane lags: still renders the confirm screen
    p.screen, p.cursor, p.shown, p.pending = "confirm", 0, ("confirm", 0), 0
    assert respawn.handle_account_dialog("s", region(), state) is False
    assert p.keys == keys


def test_confirm_screen_ignored_unless_we_answered_first(monkeypatch):
    p = _install(monkeypatch, FakePane())
    p.screen, p.cursor = "confirm", 1
    region = respawn.dialog_region(p.capture("s"))
    assert respawn.handle_account_dialog("s", region, {}) is None
    assert p.keys == []
