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
    def __init__(self):
        self.screen, self.cursor, self.keys = "dialog", 0, []

    def lines(self):
        return DIALOG if self.screen == "dialog" else CONFIRM

    def capture(self, _s):
        if self.screen == "live":
            return "> \nauto mode on (shift+tab to cycle)"
        out = (HEADER if self.screen == "dialog" else ["Are you sure?"])
        out = out + [("\u276f " if i == self.cursor else "  ") + l
               for i, l in enumerate(self.lines())]
        footer = "enter to confirm \u00b7 esc to exit"
        return "\n".join(out + [footer])

    def send(self, _s, *keys):
        for k in keys:
            self.keys.append(k)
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


@pytest.fixture
def pane(monkeypatch):
    p = FakePane()
    monkeypatch.setattr(respawn, "tmux_capture_pane", p.capture)
    monkeypatch.setattr(respawn, "tmux_send_keys", p.send)
    monkeypatch.setattr(respawn, "tmux_send_enter", lambda s: p.send(s, "Enter"))
    monkeypatch.setattr(respawn.time, "sleep", lambda _x: None)
    return p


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
