"""
What Add Cutter's and Cut's windows do, driven by their own buttons, where
GTK is available. The windows themselves aren't opened.
"""
import pytest

gi = pytest.importorskip('gi')
try:
    gi.require_version('Gtk', '3.0')
except ValueError:
    pytest.skip("No GTK", allow_module_level=True)
from gi.repository import Gtk  # noqa: E402

from cutscape import (  # noqa: E402
    add_window, cut_window, cutter, devices, transports)

VINYL = 'Cricut Maker 3 vinyl (CutCutGo)'


@pytest.fixture(autouse=True)
def english(monkeypatch):
    if not Gtk.init_check()[0]:
        pytest.skip("No display")
    monkeypatch.delenv('LANGUAGE', raising=False)


def at_once(work, done):
    try:
        result = work()
    except Exception as e:
        done(None, e)
    else:
        done(result, None)


# -- Add Cutter -----------------------------------------------------------
@pytest.fixture
def add(monkeypatch):
    def build(result):
        calls, closed = [], []

        def fake(model, address):
            calls.append((model, address))
            answer = result.pop(0)
            if isinstance(answer, Exception):
                raise answer
            return answer
        monkeypatch.setattr(cutter, 'add', fake)
        window = add_window.Window(Gtk, at_once, lambda: closed.append(True))
        return window, calls, closed
    return build


def shown(window):
    return [m for m, r in window.rows.items() if window._matches(r)]


def test_add_needs_a_model(add):
    window, calls, closed = add([])
    assert not window.go.get_sensitive()
    window.add()
    assert not calls
    assert list(window.rows) == list(devices.PRESETS) + [devices.CUSTOM]


def test_search_finds_and_chooses(add):
    window, calls, closed = add([('Added', True)])
    window.search.set_text('maker 3')
    window._on_search(None)
    assert len(shown(window)) == 4 and not window.go.get_sensitive()
    window.search.set_text('vinyl cricut')
    window._on_search(None)
    assert shown(window) == [VINYL, devices.CUSTOM]
    window.go.clicked()
    assert calls == [(VINYL, '')]
    assert window.heading.get_text() == 'Your cutter is ready'
    assert window.message.get_text() == 'Added'
    assert not closed
    assert window.go.get_label() == 'Done'
    window.go.clicked()
    assert closed and len(calls) == 1


def test_the_cutter_you_have_is_chosen(add):
    cutter.save(dict(model=VINYL, transport='serial', port='usb:1:2'))
    window, calls, closed = add([])
    assert window.models.get_selected_row().model == VINYL
    assert window.go.get_sensitive()


def test_add_says_which_cutter_is_added(add):
    """ Cut's dialog can only call it "The cutter you added" """
    window, calls, closed = add([])
    assert window.have.get_text() == ''
    cutter.save(dict(model=VINYL, transport='serial', port='usb:1:2'))
    window, calls, closed = add([])
    assert window.have.get_text() == (
        'Your Cricut Maker 3 vinyl (CutCutGo) is added, connected through '
        'the serial port usb:1:2. Adding another replaces it.')


def test_add_shows_the_version(add):
    import cutscape
    window, calls, closed = add([])
    assert window.version.get_text() == 'CutScape ' + cutscape.__version__


def test_not_found_can_be_tried_again(add):
    window, calls, closed = add([cutter.CutterError('No cutter found'),
                                 ('Unplug it once', False)])
    window.choose(VINYL)
    assert not window.other.get_expanded()
    window.go.clicked()
    assert window.message.get_text() == 'No cutter found'
    assert window.other.get_expanded()
    assert window.go.get_sensitive() and not closed
    window.go.clicked()
    assert window.heading.get_text() == 'One more step'


def test_choosing_between_several(add):
    found = [dict(address='usb:1:2', label='One'),
             dict(address='usb:3:4', label='')]
    window, calls, closed = add([cutter.SeveralCutters('Which?', found),
                                 ('Added', True)])
    window.choose(VINYL)
    window.go.clicked()
    assert window.several.get_visible()
    window.several.set_active(1)
    window.go.clicked()
    assert calls[1] == (VINYL, 'usb:3:4')


def test_add_hands_over_a_bug(add):
    bug = KeyError('oops')
    window, calls, closed = add([bug])
    window.choose(VINYL)
    window.go.clicked()
    assert window.error is bug and closed


# -- Cut ------------------------------------------------------------------
PAPER = 'Cricut Maker 3 paper (CutCutGo)'
PEN = 'Cricut Maker 3 pen (CutCutGo)'


def cut(send, background=at_once, model=VINYL, after=''):
    closed = []
    window = cut_window.Window(Gtk, background, '40 × 40 mm', model, 47, send,
                               after, lambda: closed.append(True))
    return window, closed


def test_cut_at_the_depth_shown():
    sent = []
    window, closed = cut(lambda *a: sent.append(a[:2]), after='Measure it.')
    assert '40 × 40 mm on your Cricut Maker 3 (CutCutGo), about 45 seconds' \
        in window.text.get_text()
    assert window.depth.get_value() == 9 and not sent
    window.depth.set_value(12)
    window.go.clicked()
    assert sent == [(VINYL, 10.0)]
    assert window.heading.get_text() == 'Done'
    assert window.text.get_text().endswith('Measure it.')
    window.go.clicked()
    assert closed


def test_switch_between_uses():
    """ Each has its own depth, and no deeper than its own tool goes """
    sent = []
    window, closed = cut(lambda *a: sent.append(a[:2]))
    window.use.set_active_id(PAPER)
    assert window.depth.get_value() == 8.5
    window.use.set_active_id(PEN)
    assert window.depth.get_value() == 6
    window.depth.set_value(10)
    window.go.clicked()
    assert sent == [(PEN, 9.5)]


def test_other_machines_have_neither():
    window, closed = cut(lambda *a: None, model='CNC 3018 (GRBL)')
    assert window.use is None and window.depth is None
    window.go.clicked()
    assert window.heading.get_text() == 'Done'


def test_cancel_sends_nothing():
    sent = []
    window, closed = cut(lambda *a: sent.append(a), model=devices.CUSTOM)
    assert 'on your cutter' in window.text.get_text()
    assert window.focus is window.cancel
    window.cancel.clicked()
    assert closed and not sent


@pytest.mark.parametrize('how', ['press', 'leave'])
def test_stop(how):
    """ With the button, or by closing the window: it stays to say how that
    went """
    waiting = []
    window, closed = cut(lambda *a: None,
                         lambda work, done: waiting.append(done))
    assert not window.leave()
    window.go.clicked()
    assert window.go.get_label() == 'Stop' and window.tick()
    if how == 'leave':
        assert window.leave()
    else:
        window.go.clicked()
    assert window.stopping.is_set() and not closed
    assert not window.go.get_sensitive() and window.leave()
    waiting[0](None, transports.Stopped('Its tool is up.'))
    assert window.heading.get_text() == 'Stopped'
    assert window.text.get_text() == 'Its tool is up.'
    assert not window.leave()


@pytest.mark.parametrize('error, heading, reach_in', [
    (transports.TransportError('Why'), "The cut didn't finish", True),
    (ValueError('Why'), "This can't be cut", False)])
def test_a_failure_is_explained(error, heading, reach_in):
    def fail(*_args):
        raise error
    window, closed = cut(fail)
    window.go.clicked()
    assert window.heading.get_text() == heading
    text = window.text.get_text()
    assert 'Why' in text and ('before you reach in' in text) == reach_in
    assert not closed


def test_depth_and_use_are_remembered():
    cutter.save(dict(model=VINYL, transport='serial', port='usb:1:2'))
    assert cut_window.depth(PAPER) == (8.5, 10.0)
    cut_window.remember(PAPER, 8.75)
    assert cut_window.depth(PAPER) == (8.75, 10.0)
    assert cut_window.depth(VINYL) == (9.0, 10.0)
    assert cutter.load()['model'] == PAPER
    #: Another machine, chosen on the Device tab: not the one you added
    cut_window.remember('CNC 3018 (GRBL)', None)
    assert cutter.load()['model'] == PAPER
