"""
Add Cutter's window: choose the model, and see in the same place whether the
cutter was found. Inkscape would keep a dialog of its own open after Apply,
so the menu entry has none (implements-custom-gui in the .inx).
"""
from . import __version__, cutter, devices, notify, printers, transports
from .i18n import _

#: What CutScape can explain; anything else is a bug, and goes to effect()
EXPECTED = (ValueError, cutter.CutterError, printers.PrinterError,
            transports.TransportError)


class Window(object):
    """ The window's contents. background(work, done) calls work() without
    freezing the window, then done(result, error).
    """
    def __init__(self, Gtk, background, close=None):
        self.Gtk = Gtk
        self.background = background
        self.close = close or (lambda: None)
        #: A bug, to report once the window has closed
        self.error = None
        self.added = False
        self.content = self._build()
        self.focus = self.search
        self.choose((cutter.load() or {}).get('model'))

    def _build(self):
        Gtk = self.Gtk
        box = notify.column(Gtk)
        self.heading = notify.heading(Gtk, _("Which cutter do you have?"))
        box.pack_start(self.heading, False, False, 0)

        self.form = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        #: Which one "The cutter you added" is, as Cut's dialog can't say
        self.have = notify.paragraph(Gtk, cutter.describe())
        if self.have.get_text():
            self.form.pack_start(self.have, False, False, 0)
        self.form.pack_start(notify.paragraph(Gtk, _(
            "Plug it in, switch it on and choose its model.")),
            False, False, 0)
        self.search = Gtk.SearchEntry(placeholder_text=_("Search"))
        self.search.connect('search-changed', self._on_search)
        self.form.pack_start(self.search, False, False, 0)
        self.models = Gtk.ListBox()
        self.rows = {}
        for model in list(devices.PRESETS) + [devices.CUSTOM]:
            row = Gtk.ListBoxRow()
            row.model = model
            row.text = _("Not listed (set it up on Cut's Custom cutter tab)") \
                if model == devices.CUSTOM else model
            row.add(Gtk.Label(label=row.text, xalign=0, margin=6))
            self.models.add(row)
            self.rows[model] = row
        self.models.set_filter_func(self._matches)
        self.models.connect('row-selected', lambda *_a: self._refresh())
        self.models.connect('row-activated', lambda *_a: self.add())
        scroll = Gtk.ScrolledWindow(shadow_type=Gtk.ShadowType.IN)
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroll.set_size_request(440, 240)
        scroll.add(self.models)
        self.form.pack_start(scroll, True, True, 0)

        self.several = Gtk.ComboBoxText(no_show_all=True)
        self.form.pack_start(self.several, False, False, 0)
        self.other = Gtk.Expander(label=_(
            "Address, if it's connected another way"))
        self.address = Gtk.Entry(margin_top=6, placeholder_text=_(
            "Printer queue, serial port, device file or usb:… id"))
        self.address.connect('activate', lambda _e: self.add())
        self.other.add(self.address)
        self.form.pack_start(self.other, False, False, 0)
        box.pack_start(self.form, True, True, 0)

        self.message = notify.paragraph(Gtk, '', selectable=True)
        self.message.set_no_show_all(True)
        box.pack_start(self.message, False, False, 0)

        row = Gtk.Box(spacing=8)
        self.version = Gtk.Label(label='CutScape ' + __version__)
        self.version.get_style_context().add_class('dim-label')
        row.pack_start(self.version, False, False, 0)
        self.spinner = Gtk.Spinner()
        row.pack_start(self.spinner, False, False, 0)
        self.go = Gtk.Button(label=_("Add"))
        self.go.connect('clicked', lambda _b: self.add())
        row.pack_end(self.go, False, False, 0)
        self.cancel = Gtk.Button(label=_("Cancel"))
        self.cancel.connect('clicked', lambda _b: self.close())
        row.pack_end(self.cancel, False, False, 0)
        box.pack_start(row, False, False, 0)
        return box

    # -- The list ----------------------------------------------------------
    def _matches(self, row, *_args):
        text = row.text.lower()
        #: "Not listed" is always an answer
        return row.model == devices.CUSTOM or all(
            word in text for word in self.search.get_text().lower().split())

    def _on_search(self, _entry):
        self.models.invalidate_filter()
        row = self.models.get_selected_row()
        if row and not self._matches(row):
            self.models.unselect_all()
        shown = [r for m, r in self.rows.items()
                 if m != devices.CUSTOM and self._matches(r)]
        if len(shown) == 1:
            self.models.select_row(shown[0])

    def choose(self, model):
        row = self.rows.get(model)
        if row:
            self.models.select_row(row)
        self._refresh()

    def _refresh(self):
        self.go.set_sensitive(self.models.get_selected_row() is not None)

    # -- Adding it ---------------------------------------------------------
    def add(self):
        if self.added:
            self.close()
            return
        row = self.models.get_selected_row()
        if row is None or not self.go.get_sensitive():
            return
        address = self.address.get_text().strip()
        if self.several.get_visible() and not address:
            address = self.several.get_active_id() or ''
        self._say('')
        self.form.set_sensitive(False)
        self.go.set_sensitive(False)
        self.spinner.start()
        self.background(lambda: cutter.add(row.model, address), self._done)

    def _done(self, result, error):
        self.spinner.stop()
        self.form.set_sensitive(True)
        self.go.set_sensitive(True)
        if isinstance(error, cutter.SeveralCutters):
            self.several.remove_all()
            for c in error.found:
                self.several.append(c['address'], ' – '.join(
                    x for x in (c['label'], c['address']) if x))
            self.several.set_active(0)
            self.several.show()
            self._say(_("More than one possible cutter is connected. Choose "
                        "yours from the list, then click Add again."))
        elif isinstance(error, EXPECTED):
            self._say(str(error))
            #: What the message may ask for
            self.other.set_expanded(True)
            self.go.set_label(_("Try again"))
        elif error:
            self.error = error
            self.close()
        else:
            text, ready = result
            self.added = True
            self.form.hide()
            self.cancel.hide()
            self.heading.set_text(_("Your cutter is ready") if ready else
                                  _("One more step"))
            self._say(text)
            self.go.set_label(_("Done"))
            self.go.grab_focus()

    def _say(self, text):
        self.message.set_text(text)
        self.message.set_visible(bool(text))
        notify.shrink(self.content)


def run(Gtk):
    """ Show the window until the user is done with it """
    window = notify.window(Gtk, _("Add Cutter"), lambda close: Window(
        Gtk, notify.in_background, close))
    if window.error:
        raise window.error
