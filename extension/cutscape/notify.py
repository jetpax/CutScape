"""
Show the user a message in a small window of CutScape's own.

Inkscape shows anything an extension writes to stderr with the warning
"Inkscape has received additional data from the script executed ... this
may indicate the results will not be as expected", even when it's the
result the user asked for. show-stderr in the .inx doesn't change that.
So reports, confirmations and problems go in a GTK window (PyGObject ships
with Inkscape for its Extension Manager); without GTK, or with
CUTSCAPE_STDERR=1 set, show() returns False and the caller falls back to
stderr.
"""
import ctypes
import os
import sys
import threading
import xml.etree.ElementTree as ET

INFO, WARNING = 'info', 'warning'


def _dark():
    """ Whether Inkscape is set to a dark theme """
    #: Inkscape tells extensions its profile; else, the one this is
    #: installed in, somewhere under <profile>/extensions
    profile = os.environ.get('INKSCAPE_PROFILE_DIR')
    if not profile:
        profile = os.path.abspath(__file__)
        while os.path.basename(profile) not in ('extensions', ''):
            profile = os.path.dirname(profile)
        profile = os.path.dirname(profile)
    try:
        root = ET.parse(os.path.join(profile, 'preferences.xml')).getroot()
    except (OSError, ET.ParseError):
        return False
    theme = next((g for g in root if g.get('id') == 'theme'), {})
    return theme.get('darkTheme', theme.get('preferDarkTheme')) == '1'


def _start_gtk():
    try:
        import gi
        gi.require_version('Gtk', '3.0')
        from gi.repository import Gtk
    except (ImportError, ValueError):
        return None
    #: No display (a batch run, CI): don't try
    if not Gtk.init_check()[0]:
        return None
    if _dark():
        Gtk.Settings.get_default().set_property(
            'gtk-application-prefer-dark-theme', True)
    return Gtk


def available():
    """ Whether a window can be shown, without starting GTK to find out: that
    puts another icon in macOS's Dock
    """
    if os.environ.get('CUTSCAPE_STDERR'):
        return False
    if sys.platform not in ('darwin', 'win32') and not (
            os.environ.get('DISPLAY') or os.environ.get('WAYLAND_DISPLAY')):
        return False
    try:
        import gi
        gi.require_version('Gtk', '3.0')
    except (ImportError, ValueError):
        return False
    return True


def gtk():
    if os.environ.get('CUTSCAPE_STDERR'):
        return None
    #: GTK's own messages, about a missing theme or module, say, would bring
    #: up Inkscape's warning too, and it says some of them while starting. So
    #: stderr goes first, and comes back only if there's no window for problems
    #: to go to.
    stderr = os.dup(2)
    devnull = os.open(os.devnull, os.O_WRONLY)
    os.dup2(devnull, 2)
    os.close(devnull)
    Gtk = None
    try:
        Gtk = _start_gtk()
    finally:
        if Gtk is None:
            os.dup2(stderr, 2)
        os.close(stderr)
    return Gtk


def _objc(target, selector, *args, returns=ctypes.c_void_p, types=()):
    """ Call an Objective-C method """
    objc = ctypes.CDLL('/usr/lib/libobjc.dylib')
    objc.sel_registerName.restype = ctypes.c_void_p
    objc.sel_registerName.argtypes = [ctypes.c_char_p]
    method = ctypes.CFUNCTYPE(returns, ctypes.c_void_p, ctypes.c_void_p,
                              *types)(('objc_msgSend', objc))
    return method(target, objc.sel_registerName(selector.encode()), *args)


def _mac_to_front():
    objc = ctypes.CDLL('/usr/lib/libobjc.dylib')
    objc.objc_getClass.restype = ctypes.c_void_p
    objc.objc_getClass.argtypes = [ctypes.c_char_p]
    app = _objc(objc.objc_getClass(b'NSApplication'), 'sharedApplication')
    #: NSApplicationActivationPolicyAccessory: no Dock icon, and no stage of
    #: its own, so clicking it leaves Inkscape in view
    _objc(app, 'setActivationPolicy:', 1, returns=ctypes.c_bool,
          types=(ctypes.c_long,))
    windows = _objc(app, 'windows')
    for i in range(_objc(windows, 'count', returns=ctypes.c_long)):
        window = _objc(windows, 'objectAtIndex:', i, types=(ctypes.c_long,))
        if _objc(window, 'isVisible', returns=ctypes.c_bool):
            #: NSFloatingWindowLevel; GTK's keep_above doesn't set it
            _objc(window, 'setLevel:', 3, returns=None,
                  types=(ctypes.c_long,))
            _objc(window, 'orderFrontRegardless', returns=None)
    #: For the keyboard: Return for OK, and the arrows when lining up
    _objc(app, 'activateIgnoringOtherApps:', True, returns=None,
          types=(ctypes.c_bool,))


def to_front(window):
    """ Show a window in front of Inkscape. To macOS it's another program's,
    so it opened behind, or with Stage Manager as a thumbnail at the side.
    """
    window.show_all()
    window.present()
    if sys.platform == 'darwin':
        _mac_to_front()


def in_background(work, done):
    """ Call work() in a thread, so the window stays alive, then done(result,
    error) back in the window's own
    """
    from gi.repository import GLib

    def go():
        result = error = None
        try:
            result = work()
        except Exception as e:
            error = e
        #: idle_add calls it again unless it returns False
        GLib.idle_add(lambda: done(result, error) and False)
    threading.Thread(target=go, daemon=True).start()


def spaced(box):
    box.set_spacing(12)
    for side in ('top', 'bottom', 'start', 'end'):
        getattr(box, 'set_margin_' + side)(16)
    return box


def column(Gtk):
    """ What a window's contents go in """
    box = spaced(Gtk.Box(orientation=Gtk.Orientation.VERTICAL))
    #: Wide enough to read, however little there is to say
    box.set_size_request(440, -1)
    return box


def heading(Gtk, text):
    from gi.repository import Pango
    label = Gtk.Label(label=text, xalign=0)
    attributes = Pango.AttrList()
    for a in (Pango.attr_weight_new(Pango.Weight.BOLD),
              Pango.attr_scale_new(1.2)):
        attributes.insert(a)
    label.set_attributes(attributes)
    return label


def paragraph(Gtk, text, selectable=False):
    label = Gtk.Label(label=text, selectable=selectable, wrap=True, xalign=0)
    label.set_max_width_chars(60)
    return label


def shrink(content):
    """ Fit the window around what its contents show now """
    win = content.get_toplevel()
    if win.is_toplevel():
        win.resize(1, 1)


def window(Gtk, title, build, on_close=None):
    """ Show a window until its contents close it, and return them. build
    makes them, given what closes the window; focus is where the keyboard
    starts. on_close is asked, with the contents, when the user closes the
    window or presses Escape, and returning True keeps it open.
    """
    win = Gtk.Window(title=title)
    win.set_position(Gtk.WindowPosition.CENTER)
    contents = build(Gtk.main_quit)
    win.add(contents.content)

    def leave(*_args):
        if not (on_close and on_close(contents)):
            Gtk.main_quit()
        return True

    def on_key(_win, event):
        from gi.repository import Gdk
        return event.keyval == Gdk.KEY_Escape and leave()
    win.connect('delete-event', leave)
    win.connect('key-press-event', on_key)
    to_front(win)
    contents.focus.grab_focus()
    Gtk.main()
    win.destroy()
    while Gtk.events_pending():
        Gtk.main_iteration()
    return contents


def show(text, title='CutScape', kind=INFO, report=False):
    """ Show text and wait for OK. report=True uses a fixed-width,
    scrollable text box for listings and commands to copy.
    Returns False if no window could be shown.
    """
    Gtk = gtk()
    if Gtk is None:
        return False
    dialog = Gtk.Dialog(title=title)
    dialog.add_button('OK', Gtk.ResponseType.OK)
    dialog.set_default_response(Gtk.ResponseType.OK)
    dialog.set_keep_above(True)
    dialog.set_position(Gtk.WindowPosition.CENTER)

    box = spaced(dialog.get_content_area())

    lines = text.count('\n') + 1
    if report:
        view = Gtk.TextView(editable=False, cursor_visible=False,
                            monospace=True, left_margin=8, right_margin=8,
                            top_margin=8, bottom_margin=8,
                            wrap_mode=Gtk.WrapMode.WORD_CHAR)
        view.get_buffer().set_text(text)
        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroll.set_size_request(720, min(480, 40 + 18 * lines))
        scroll.add(view)
        box.pack_start(scroll, True, True, 0)
    else:
        icon = 'dialog-warning' if kind == WARNING else 'dialog-information'
        row = Gtk.Box(spacing=12)
        row.pack_start(Gtk.Image.new_from_icon_name(icon, Gtk.IconSize.DIALOG),
                       False, False, 0)
        row.pack_start(paragraph(Gtk, text, selectable=True), True, True, 0)
        box.pack_start(row, True, True, 0)

    to_front(dialog)
    dialog.run()
    dialog.destroy()
    while Gtk.events_pending():
        Gtk.main_iteration()
    return True
