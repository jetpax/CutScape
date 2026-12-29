"""
Inkscape is frozen while it waits for an extension, so CutScape's windows
run apart from it. Inkscape waits until the extension has closed stdout and
stderr, which a program it started would hold open if it had them too.
"""
import os
import subprocess
import sys
import time

import pytest

from cutscape import apart, notify

EXTENSION = os.path.abspath('extension')

#: Stands in for the extension's script: says what it got, and stays
SCRIPT = """
import os, sys, time
sys.path.insert(0, %r)
from cutscape import apart
with apart.cleaned_up():
    with open(sys.argv[1], 'w') as f:
        f.write(open(sys.argv[2]).read() + '|' + os.environ[apart.MARK])
    time.sleep(3)
""" % EXTENSION


@pytest.fixture
def windows(monkeypatch):
    monkeypatch.delenv(apart.MARK, raising=False)
    monkeypatch.setattr(notify, 'available', lambda: True)


def wait_for(check, seconds=10):
    end = time.monotonic() + seconds
    while not check():
        assert time.monotonic() < end
        time.sleep(0.05)


def test_inkscape_gets_its_answer_at_once(tmp_path):
    """ As Inkscape waits: until both pipes close. What runs apart lives on,
    with its own copy of the drawing, and removes that when it's done.
    """
    script, drawing = tmp_path / 'script.py', tmp_path / 'drawing.svg'
    said = tmp_path / 'said'
    script.write_text(SCRIPT)
    drawing.write_text('<svg/>')
    start = time.monotonic()
    done = subprocess.run([sys.executable, '-c', (
        "import sys; sys.path.insert(0, %r)\n"
        "from cutscape import apart, notify\n"
        "notify.available = lambda: True\n"
        "assert apart.run(%r, [%r, %r], %r)") % (
            EXTENSION, str(script), str(said), drawing.name, str(drawing))],
        cwd=str(tmp_path), stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    took = time.monotonic() - start
    drawing.unlink()
    assert (done.returncode, done.stdout, done.stderr) == (0, b'', b'')
    assert took < 2.5
    wait_for(lambda: said.exists() and '|' in said.read_text())
    text, folder = said.read_text().split('|')
    assert text == '<svg/>'
    assert os.path.exists(folder)
    wait_for(lambda: not os.path.exists(folder))


def test_not_twice_and_not_without_a_window(monkeypatch, windows):
    assert apart.possible()
    monkeypatch.setenv(apart.MARK, '-')
    assert not apart.possible()
    monkeypatch.delenv(apart.MARK)
    monkeypatch.setattr(notify, 'available', lambda: False)
    assert not apart.possible()


def test_stays_when_it_cannot_start(tmp_path, monkeypatch, windows):
    def fail(*_args, **_kwargs):
        raise OSError
    drawing = tmp_path / 'drawing.svg'
    drawing.write_text('<svg/>')
    monkeypatch.setattr(subprocess, 'Popen', fail)
    monkeypatch.setattr(apart.tempfile, 'mkdtemp',
                        lambda prefix: str(tmp_path / 'copy'))
    (tmp_path / 'copy').mkdir()
    assert not apart.run('script.py', [str(drawing)], str(drawing))
    assert not (tmp_path / 'copy').exists()
    shown = []
    monkeypatch.setattr(notify, 'show',
                        lambda text, **k: shown.append(text) or True)
    assert apart.show('Hello')
    assert shown == ['Hello']


def test_messages_are_shown_apart(monkeypatch, windows):
    started = []
    monkeypatch.setattr(subprocess, 'Popen',
                        lambda args, **k: started.append((args, k)))
    monkeypatch.setattr(notify, 'show', lambda *a, **k: pytest.fail())
    assert apart.show('Hello', kind=notify.WARNING, report=True)
    (args, options), = started
    assert args[1:] == ['-m', 'cutscape.apart', 'warning', 'report', 'Hello']
    assert options['cwd'] == EXTENSION


def test_stderr_when_there_are_no_windows():
    """ conftest sets CUTSCAPE_STDERR """
    assert not notify.available()
    assert not apart.show('Hello')
