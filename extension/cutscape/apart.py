"""
Run CutScape apart from Inkscape.

Inkscape does nothing at all while an extension runs, so a window the
extension opens leaves Inkscape frozen until it's closed: a beachball, on
macOS. What needs a window, or takes a while, therefore starts again as a
program of its own, and the extension is done at once. Only what changes
the drawing has to happen while Inkscape waits.
"""
import contextlib
import os
import shutil
import subprocess
import sys
import tempfile

from . import notify

#: Set for the program apart: the folder with its copy of the drawing, or
#: '-' without one
MARK = 'CUTSCAPE_APART'


def _start(args, folder='-', cwd=None):
    """ Start Python with args, sharing nothing Inkscape waits for """
    options = {}
    if os.name == 'nt':
        options['creationflags'] = subprocess.DETACHED_PROCESS | \
            subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        options['start_new_session'] = True
    try:
        subprocess.Popen(
            [sys.executable] + args, stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, cwd=cwd,
            env=dict(os.environ, **{MARK: folder}), **options)
    except OSError:
        return False
    return True


def possible():
    """ Not again from there, and not without a window to answer in """
    return not os.environ.get(MARK) and notify.available()


def run(script, args, drawing):
    """ Run the extension's script again, apart, on a copy of the drawing:
    Inkscape deletes its own when the extension is done. Returns whether it
    started.
    """
    if not possible():
        return False
    folder = tempfile.mkdtemp(prefix='cutscape-')
    copy = os.path.join(folder, 'drawing.svg')
    try:
        shutil.copyfile(drawing, copy)
        #: inkex has made its path absolute
        started = _start([script] + [
            copy if os.path.abspath(a) == os.path.abspath(drawing) else a
            for a in args], folder)
    except OSError:
        started = False
    if not started:
        shutil.rmtree(folder, ignore_errors=True)
    return started


def show(text, **options):
    """ notify.show, without waiting for OK where that would freeze Inkscape
    """
    if possible() and _start(
            ['-m', 'cutscape.apart', options.get('kind', notify.INFO),
             'report' if options.get('report') else '', text],
            cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__)))):
        return True
    return notify.show(text, **options)


@contextlib.contextmanager
def cleaned_up():
    """ Remove the copy of the drawing afterwards """
    try:
        yield
    finally:
        folder = os.environ.get(MARK, '-')
        if folder != '-':
            shutil.rmtree(folder, ignore_errors=True)


if __name__ == '__main__':
    notify.show(sys.argv[3], kind=sys.argv[1], report=bool(sys.argv[2]))
