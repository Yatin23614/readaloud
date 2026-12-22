import shutil
import subprocess
import sys
from pathlib import Path

import pytest

if not sys.platform.startswith("linux"):
    pytest.skip("Linux only", allow_module_level=True)
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import linux_support as ls  # noqa: E402


def test_combos():
    assert ls.split_combo("ctrl+alt+page up") == (["ctrl", "alt"], "Page_Up")
    assert ls.accelerator("shift+ctrl+alt+r") == "<Control><Alt><Shift>r"
    assert ls.accelerator("windows+f5") == "<Super>F5"
    for bad in ("", "ctrl+alt", "ctrl+a+b", "ctrl+nosuchkey"):
        with pytest.raises(ValueError):
            ls.split_combo(bad)


def test_recorded_keys_use_the_same_spelling_as_the_defaults():
    assert ls.combo_from_event(0x4 | 0x8, "Prior") == "ctrl+alt+page up"
    assert ls.combo_from_event(0x4 | 0x8 | 0x1, "R") == "ctrl+alt+shift+r"
    assert ls.combo_from_event(0x4, "grave") == "ctrl+`"
    assert ls.accelerator("ctrl+`") == "<Control>grave"
    assert ls.combo_from_event(0x4, "Control_L") is None
    assert ls.combo_from_event(0, "Escape") == "esc"


def test_rounded_rects_stay_inside():
    for w, h, r in ((420, 41, 16), (10, 10, 30), (100, 3, 2)):
        rects = ls.rounded_rects(w, h, r)
        assert sum(b for _, _, _, b in rects) == h // 2 * 2 or h % 2
        assert all(x >= 0 and y >= 0 and x + a <= w and y + b <= h for x, y, a, b in rects)


def test_desktop_entry_quotes_paths():
    line = next(x for x in ls.desktop_entry(["/a b/py", "50%.py"], "N", "C").splitlines() if x.startswith("Exec"))
    assert line == 'Exec="/a b/py" "50%%.py"'


@pytest.fixture
def gnome(monkeypatch, tmp_path):
    """The real gsettings program, writing to a file in tmp_path."""
    if not shutil.which("gsettings"):
        pytest.skip("gsettings not installed")
    monkeypatch.setenv("GSETTINGS_BACKEND", "keyfile")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    if subprocess.run(["gsettings", "get", ls.GS_LIST, "custom-keybindings"], capture_output=True).returncode:
        pytest.skip("GNOME's keyboard settings are not installed")


def test_gnome_shortcuts_keep_the_users_own(gnome):
    mine = "/org/gnome/settings-daemon/plugins/media-keys/custom-keybindings/custom0/"
    ls._gsettings("set", ls.GS_LIST, "custom-keybindings", str([mine]))
    for _ in range(2):  # binding again must not pile up
        hk = ls.GnomeHotkeys({"read_selection": "ctrl+alt+r", "faster": "ctrl+alt+page up", "stop": "bad"})
    paths = ls._gnome_paths()
    assert paths[0] == mine and len(paths) == 3 and hk.failed == ["bad"]
    item = f"{ls.GS_ITEM}:{ls.GS_PATH}read-selection/"
    assert ls._gsettings("get", item, "binding") == "'<Control><Alt>r'"
    assert "ctl.py" in ls._gsettings("get", item, "command")
    hk.stop()
    assert ls._gnome_paths() == [mine]
    assert ls._gsettings("get", item, "binding") == "''"
