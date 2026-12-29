"""
The window for sending G-code to a controller that answers: check the size
and depth, cut, watch the time and stop. Other cutters take a whole job at
once and don't say when it's done, so there's nothing to show for them.
"""
import threading
import time

from . import cutter, devices, notify, transports
from .i18n import _

#: ms between updates of the bar
TICK = 200


def duration(seconds):
    if seconds < 90:
        #: To the next 5 seconds: it's an estimate
        return _("{seconds} seconds").format(
            seconds=max(5, 5 * int(round(seconds / 5.0))))
    return _("{minutes} minutes").format(minutes=int(round(seconds / 60.0)))


#: What a machine is set up for (use in devices)
USES = {'paper': _("Cutting paper"), 'pen': _("Drawing with a pen"),
        'vinyl': _("Cutting vinyl")}


class Window(object):
    """ The window's contents. send(model, depth, stopped) cuts with that
    preset, and returns once the machine is done; stopped() says whether to
    give up. seconds is how long that should take.
    """
    def __init__(self, Gtk, background, what, model, seconds, send, after='',
                 close=None):
        self.Gtk = Gtk
        self.background = background
        self.what, self.model, self.seconds = what, model, seconds
        self.send = send
        self.after = after
        self.close = close or (lambda: None)
        self.state = 'ready'
        #: A bug, to report once the window has closed
        self.error = None
        self.stopping = threading.Event()
        self.content = self._build()
        #: Not Cut: the machine shouldn't start on a stray Return
        self.focus = self.cancel

    def _build(self):
        Gtk = self.Gtk
        box = notify.column(Gtk)
        self.heading = notify.heading(Gtk, _("Ready to cut"))
        box.pack_start(self.heading, False, False, 0)
        self.text = notify.paragraph(Gtk, _(
            "{what} on your {name}, about {time}.").format(
                what=self.what, name=machine(self.model),
                time=duration(self.seconds)) + '\n\n' + _("Load the material, and keep your hands clear of the "
                       "machine."))
        box.pack_start(self.text, False, False, 0)

        self.setup = Gtk.Grid(row_spacing=8, column_spacing=8)
        self.use = self.depth = None
        models = devices.uses(self.model)
        if len(models) > 1:
            self.use = Gtk.ComboBoxText()
            for m in models:
                self.use.append(m, USES[devices.get(m)['use']])
            self.use.set_active_id(self.model)
            self.use.connect('changed', self._on_use)
            self._row(0, _("Set up for:"), self.use)
        value, most = depth(self.model)
        if most:
            self.depth = Gtk.SpinButton.new_with_range(0.25, most, 0.25)
            self.depth.set_digits(2)
            self.depth.set_value(value)
            self._row(1, _("Depth (mm):"), self.depth)
            hint = Gtk.Label(label=_("Not deep enough? Add 0.25."))
            hint.get_style_context().add_class('dim-label')
            self.setup.attach(hint, 2, 1, 1, 1)
        box.pack_start(self.setup, False, False, 0)

        self.bar = Gtk.ProgressBar(no_show_all=True)
        self.bar.set_size_request(420, -1)
        box.pack_start(self.bar, False, False, 0)

        row = Gtk.Box(spacing=8)
        self.go = Gtk.Button(label=_("Cut"))
        self.go.connect('clicked', lambda _b: self.press())
        row.pack_end(self.go, False, False, 0)
        self.cancel = Gtk.Button(label=_("Cancel"))
        self.cancel.connect('clicked', lambda _b: self.close())
        row.pack_end(self.cancel, False, False, 0)
        box.pack_start(row, False, False, 0)
        return box

    def _row(self, row, label, widget):
        self.setup.attach(self.Gtk.Label(label=label, xalign=0), 0, row, 1, 1)
        self.setup.attach(widget, 1, row, 1, 1)

    def _on_use(self, _combo):
        self.model = self.use.get_active_id()
        if self.depth:
            value, most = depth(self.model)
            self.depth.set_range(0.25, most)
            self.depth.set_value(value)

    def press(self):
        """ The one button: Cut, then Stop, then Done """
        if self.state == 'ready':
            self.start()
        elif self.state == 'cutting':
            self.stop()
        elif self.state == 'over':
            self.close()

    def start(self):
        self.state = 'cutting'
        self.began = time.monotonic()
        mm = None
        if self.depth:
            #: Take what's typed but not entered yet
            self.depth.update()
            mm = self.depth.get_value()
        self.setup.hide()
        self.cancel.hide()
        self.heading.set_text(_("Cutting…"))
        self.go.set_label(_("Stop"))
        self.go.get_style_context().add_class('destructive-action')
        self.bar.show()
        self.tick()
        notify.shrink(self.content)
        self.background(
            lambda: self.send(self.model, mm, self.stopping.is_set), self.done)

    def tick(self):
        """ Move the bar along; returns whether to go on """
        if self.state != 'cutting':
            return False
        left = self.seconds - (time.monotonic() - self.began)
        #: The machine says when it's done, not how far it is
        self.bar.set_fraction(min(0.97, 1 - left / self.seconds)
                              if left < self.seconds else 0)
        self.text.set_text(_("About {time} left.").format(
            time=duration(left)) if left > 2 else _("Nearly done."))
        return True

    def stop(self):
        self.state = 'stopping'
        self.stopping.set()
        self.go.set_sensitive(False)
        self.heading.set_text(_("Stopping…"))

    def done(self, _result, error):
        took = time.monotonic() - self.began
        self.state = 'over'
        self.bar.hide()
        self.go.get_style_context().remove_class('destructive-action')
        self.go.set_sensitive(True)
        self.go.set_label(_("Done"))
        self.go.grab_focus()
        if isinstance(error, transports.Stopped):
            self.heading.set_text(_("Stopped"))
            self.text.set_text(str(error))
        elif isinstance(error, ValueError):
            #: Found before anything was sent
            self.heading.set_text(_("This can't be cut"))
            self.text.set_text(str(error))
        elif isinstance(error, transports.TransportError):
            self.heading.set_text(_("The cut didn't finish"))
            self.text.set_text(str(error) + '\n\n' + _(
                "Check that the tool is up and the machine is still before "
                "you reach in."))
        elif error:
            self.error = error
            self.close()
        else:
            self.heading.set_text(_("Done"))
            self.text.set_text(' '.join(x for x in (
                _("{what}, cut in {time}.").format(
                    what=self.what, time=duration(took)), self.after) if x))
        self.text.set_selectable(bool(error))
        notify.shrink(self.content)

    def leave(self):
        """ The window's close button, or Escape: stop first. Returns whether
        to keep the window open.
        """
        if self.state == 'cutting':
            self.stop()
        return self.state == 'stopping'


def machine(model):
    return devices.PRESETS[model]['machine'] if model in devices.PRESETS \
        else _("cutter")


def depth(model):
    """ (mm, the most it can be) for a machine whose preset knows how far
    down its tool can go, or (None, None). It's remembered for each preset,
    as it depends on the material and on how the tool sits.
    """
    options = devices.PRESETS.get(model, {}).get('options', {})
    if 'depth_max' not in options:
        return None, None
    saved = cutter.setting(cutter.DEPTHS, {}).get(model)
    return saved or -options['z_down'], options['depth_max']


def remember(model, mm):
    """ Offer the same depth next time, and the same use of the cutter you
    added
    """
    if mm:
        cutter.remember(cutter.DEPTHS,
                        dict(cutter.setting(cutter.DEPTHS, {}), **{model: mm}))
    if cutter.setting('model') in devices.uses(model):
        cutter.remember('model', model)


def run(Gtk, what, model, seconds, send, after=''):
    """ Show the window until the user is done with it """
    from gi.repository import GLib

    def build(close):
        window = Window(Gtk, notify.in_background, what, model, seconds, send,
                        after, close)
        GLib.timeout_add(TICK, lambda: window.state in ('ready', 'stopping')
                         or window.tick())
        return window
    window = notify.window(Gtk, _("Cut"), build, lambda w: w.leave())
    if window.error:
        raise window.error
