"""
CutScape's own window. Whether macOS really shows it in front can only be
seen inside Inkscape, which has GTK and a screen.
"""
import sys

import pytest

from cutscape import notify


class FakeWindow(object):
    def __init__(self):
        self.calls = []

    def show_all(self):
        self.calls.append('show_all')

    def present(self):
        self.calls.append('present')


@pytest.mark.parametrize('platform, extra', [
    ('darwin', ['mac']), ('linux', []), ('win32', [])])
def test_to_front(monkeypatch, platform, extra):
    """ macOS needs more than present(), once the window is there """
    win = FakeWindow()
    monkeypatch.setattr(sys, 'platform', platform)
    monkeypatch.setattr(notify, '_mac_to_front',
                        lambda: win.calls.append('mac'))
    notify.to_front(win)
    assert win.calls == ['show_all', 'present'] + extra


@pytest.mark.skipif(sys.platform != 'darwin', reason='macOS only')
def test_mac_to_front_without_a_window():
    notify._mac_to_front()


@pytest.mark.parametrize('theme, dark', [
    ('darkTheme="1" preferDarkTheme="0"', True),
    ('darkTheme="0" preferDarkTheme="1"', False),
    ('preferDarkTheme="1"', True),
    ('', False)])
def test_dark_as_inkscape(tmp_path, monkeypatch, theme, dark):
    monkeypatch.setenv('INKSCAPE_PROFILE_DIR', str(tmp_path))
    (tmp_path / 'preferences.xml').write_text(
        '<inkscape><group id="tools"/><group id="theme" %s/></inkscape>'
        % theme)
    assert notify._dark() is dark


@pytest.mark.parametrize('content', [None, '<inkscape><gro', '<inkscape/>'])
def test_light_without_inkscapes_settings(tmp_path, monkeypatch, content):
    monkeypatch.setenv('INKSCAPE_PROFILE_DIR', str(tmp_path))
    if content is not None:
        (tmp_path / 'preferences.xml').write_text(content)
    assert notify._dark() is False
