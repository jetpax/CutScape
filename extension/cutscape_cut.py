#!/usr/bin/env python3
# coding=utf-8
"""
CutScape: cut the selection (or the whole drawing if nothing is selected)
on a vinyl cutter or plotter, or preview the toolpath on the canvas.
"""
import os
import sys
import traceback
import warnings

#: Find the cutscape package next to this script, even through a symlink
sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))

import inkex  # noqa: E402

#: inkex turns on warnings Python normally hides, and Inkscape shows anything
#: on stderr under a warning of its own, even when all went well
warnings.simplefilter('ignore')

from cutscape import (  # noqa: E402
    __version__, add_window, align, align_window, apart, cut_window, cutter,
    devices, document, job, marks, notify, preview, protocols, transports)
from cutscape.i18n import _  # noqa: E402

CONNECTION = dict(transport=cutter.ADDED, printer='', device='/dev/usb/lp0',
                  port='', baud='9600', flow='xonxoff',
                  file='~/cutscape.plt')

#: Extensions > CutScape > Add Cutter
ADD = dict(model='', address='')

#: Extensions > CutScape > Add Crop Marks
MARKS = dict(distance=marks.DISTANCE)

#: mm; also checks the scale
TEST_SQUARE = 50.0

ISSUES = 'https://github.com/jetpax/CutScape/issues'

#: What Cut's "Apply will" offers
CUT_ACTIONS = ('preview', 'send', 'test', 'align', 'calibrate')

#: What doesn't change the drawing, so Inkscape needn't wait for it
APART = ('send', 'test', 'align', 'calibrate', 'add', 'remove')


class CutScape(inkex.EffectExtension):

    def add_arguments(self, pars):
        pars.add_argument('--tab')
        #: Cut's "Apply will". Not choices=: Inkscape passes a saved choice
        #: the dialog no longer offers (0.2.0's "find", say) as it is, while
        #: showing Preview as chosen
        pars.add_argument('--action', default='preview')
        #: The Add Cutter, Remove Cutter, Remove Preview and Add Crop Marks
        #: menu entries run this script too, with a fixed, hidden --entry and
        #: only their own parameters. Inkscape doesn't save hidden parameters,
        #: so these can't go stale.
        pars.add_argument('--entry',
                          choices=('add', 'remove', 'clear', 'marks'))
        for name, default in job.DEFAULTS.items():
            kind = inkex.Boolean if isinstance(default, bool) \
                else type(default)
            pars.add_argument('--' + name, type=kind, default=default)
        for name, default in list(CONNECTION.items()) + list(ADD.items()):
            pars.add_argument('--' + name, default=default)
        for name, default in MARKS.items():
            pars.add_argument('--' + name, type=float, default=default)

    def parse_arguments(self, args):
        self.args = args
        super(CutScape, self).parse_arguments(args)

    def effect(self):
        o = self.options
        if o.entry:
            o.action = o.entry
        elif o.action not in CUT_ACTIONS:
            o.action = 'preview'
        if o.action in APART and apart.run(
                os.path.abspath(__file__), self.args, o.input_file):
            return
        try:
            self.act()
        except (ValueError, cutter.CutterError, transports.TransportError,
                inkex.AbortExtension) as e:
            #: "No cutter found" is an answer, not a crash
            if not apart.show(str(e), kind=notify.WARNING):
                raise inkex.AbortExtension(str(e))
        except Exception:
            text = _("Something went wrong inside CutScape. Please report it "
                     "at {url} with this:").format(url=ISSUES) + '\n\n' + \
                'CutScape %s\n' % __version__ + traceback.format_exc()
            if not apart.show(text, kind=notify.WARNING, report=True):
                raise

    def act(self):
        o = self.options
        if o.action == 'clear':
            preview.remove(self.svg)
            return
        if o.action == 'marks':
            self.add_marks()
            return
        if o.action == 'add' and not (o.model or o.address):
            Gtk = notify.gtk()
            if Gtk:
                add_window.run(Gtk)
                return
        if o.action in ('add', 'remove'):
            if o.action == 'add':
                text, ready = cutter.add(o.model, o.address)
            else:
                text, ready = cutter.remove(), True
            self.say(text, notify.INFO if ready else notify.WARNING)
            return
        cutter.use(o, sending=o.action != 'preview')
        settings = self.settings()
        if o.action == 'align':
            self.cut_on_sheet(settings)
            return
        if o.action == 'calibrate':
            self.calibrate_laser(settings)
            return
        plan = self.job(settings)
        problems = plan.problems()
        if o.action == 'preview':
            preview.draw(self.svg, plan)
            if problems:
                self.say('\n'.join(problems), notify.WARNING)
            return
        if problems:
            raise ValueError('\n'.join(problems))
        data = job.encode(plan, settings)
        gcode = plan.device['protocol'] == 'gcode'
        if gcode and o.transport == 'serial':
            Gtk = notify.gtk()
            if Gtk:
                self.cut_in_window(Gtk, plan, settings.preset, data)
                return
        where = self.send(data, ack=gcode)
        if o.action == 'test':
            self.say(_("Sent a {size:.0f} mm test square to {where}. Measure "
                       "it: if it isn't {size:.0f} mm, the cutter's steps "
                       "per mm are wrong.").format(size=TEST_SQUARE,
                                                   where=where))
            return
        x0, y0, x1, y1 = plan.bbox
        self.say(_("Sent {width:.0f} × {height:.0f} mm, {metres:.2f} m of "
                   "cuts ({size} bytes) to {where}.").format(
            width=x1 - x0, height=y1 - y0, metres=plan.cut_length / 1000,
            size=len(data), where=where))

    def settings(self, **changes):
        values = {k: getattr(self.options, k) for k in job.DEFAULTS}
        return job.Settings(**dict(values, **changes))

    def job(self, settings):
        if self.options.action == 'test':
            return self.test_plan(settings)
        return self.plan(settings)

    def cut_in_window(self, Gtk, plan, preset, data):
        """ Cut with a G-code controller, which says when it's done, in a
        window that can stop it
        """
        x0, y0, x1, y1 = plan.bbox
        after = ''
        if self.options.action == 'test':
            after = _("Measure it: if it isn't {size:.0f} mm, the cutter's "
                      "steps per mm are wrong.").format(size=TEST_SQUARE)

        def send(model, depth, stopped):
            #: Again, as another use has another tool and blade offset
            settings = self.settings(preset=model)
            plan = self.job(settings)
            problems = plan.problems()
            if problems:
                raise ValueError('\n'.join(problems))
            options = plan.device['options']
            if depth:
                options['z_down'] = -depth
            cut_window.remember(model, depth)
            self.send(job.encode(plan, settings), ack=True, stopped=stopped,
                      home=options.get('gcode_start', ''))
        cut_window.run(
            Gtk, _("{width:.0f} × {height:.0f} mm").format(
                width=x1 - x0, height=y1 - y0), preset,
            protocols.gcode_seconds(data.decode('ascii')) +
            transports.WAKE_DELAY, send, after)

    def send(self, data, **options):
        """ Returns where it went, in words """
        o = self.options
        where = transports.send(
            data, o.transport, printer=o.printer, device=o.device, port=o.port,
            baud=o.baud, flow=o.flow, file=o.file, **options)
        #: Name the cutter: Cut's dialog only called it "The cutter you added"
        if o.transport != 'file' and o.preset in devices.PRESETS:
            return _("your {model} ({where})").format(
                model=o.preset, where=where)
        return where

    def add_marks(self):
        fits = marks.add(self.svg, list(self.options.ids or []) or None,
                         self.options.distance)
        lines = [_("Added four crop marks, and moved the lines to cut to a "
                   "hidden layer so they don't print.")]
        if not fits:
            lines.append(_("The marks don't all fit on the page, leaving room "
                           "for the printer's margin. Put them closer to the "
                           "design, or make the page bigger or the design "
                           "smaller, and add them again."))
        lines.append(_("Next, print it at 100%, with no \"fit to page\". Put "
                       "the sheet in the cutter and set the cutter's origin "
                       "just outside the marks, at the corner where the cutter "
                       "starts, so the head can reach all four. Then open "
                       "Extensions > CutScape > Cut, choose Line up with "
                       "printed crop marks and cut, and click Apply."))
        self.say('\n\n'.join(lines),
                 notify.INFO if fits else notify.WARNING)

    def cut_on_sheet(self, settings):
        """ Line up with the printed sheet in a window of its own, then cut
        what Add Crop Marks set aside
        """
        device = settings.device()
        align.check(device, self.options.transport)
        page_marks = document.crop_marks(self.svg)
        polys = self.polylines(settings, document.cut_lines)
        saved = cutter.setting('laser')
        session = align.Session(
            self.head(device, settings), page_marks,
            align.base(device, document.page_size(self.svg)[1]),
            saved or device.get('laser'), cutter.setting('arrow_turn', 0),
            assumed=not saved and bool(device.get('laser')))

        def plan():
            return job.plan_on_sheet(polys, session.to_head(), settings)
        if not align_window.run(session, lambda: plan().problems()):
            return
        cut = plan()
        where = self.send(job.encode(cut, settings))
        self.say(_("Sent {metres:.2f} m of cuts, lined up with the printed "
                   "sheet, to {where}.").format(
            metres=cut.cut_length / 1000, where=where))

    def calibrate_laser(self, settings):
        """ Find the laser in a window of its own. The drawing isn't used,
        so this needs no crop marks.
        """
        device = settings.device()
        align.check(device, self.options.transport)
        session = align.Session.for_calibration(
            self.head(device, settings), cutter.setting('laser'),
            cutter.setting('arrow_turn', 0))
        align_window.run(session, lambda: [])
        #: Closed before the end
        if session.calibrating:
            return
        self.say(_("Laser calibrated. It points {x:+.2f} mm along X and "
                   "{y:+.2f} mm along Y from the blade, and CutScape will "
                   "remember that.").format(x=session.laser[0],
                                            y=session.laser[1]))

    def head(self, device, settings):
        return align.Head(device, settings, lambda data: self.send(
            data, timeout=align.MOVE_TIMEOUT))

    def say(self, text, kind=notify.INFO, report=False):
        """ Tell the user something that isn't an error, in CutScape's own
        window when possible (see notify)
        """
        if not apart.show(text, kind=kind, report=report):
            self.msg(text)

    @staticmethod
    def test_plan(settings):
        """ A square at the origin, with the dialog's device, connection
        and cut settings, ignoring the drawing and the material layout
        """
        for name in ('mirror', 'rotate', 'weedline', 'prefeed'):
            setattr(settings, name, False)
        settings.copies, settings.passes = 1, 1
        settings.auto_align = True
        settings.margin_x = settings.margin_y = 0.0
        settings.feed = 0.0
        size = TEST_SQUARE
        square = [(0, 0), (size, 0), (size, size), (0, size), (0, 0)]
        return job.plan([square], size, settings)

    def plan(self, settings):
        #: inkex drops ids it can't find; an unmatched selection must fail
        #: rather than cut the whole document
        ids = list(self.options.ids or []) or None
        polys = self.polylines(
            settings, lambda svg: document.selected_roots(svg, ids))
        page_height = document.page_size(self.svg)[1]
        return job.plan(polys, page_height, settings)

    def polylines(self, settings, roots_of):
        """ Flatten what roots_of finds in a document to page polylines """
        svg = self.svg
        roots = roots_of(svg)
        texts = document.find_text(svg, roots)
        if texts:
            #: Convert text on a copy; the user's document is untouched
            converted = document.text_to_paths(
                self.document, [t.get('id') for t in texts])
            svg = converted.getroot()
            roots = roots_of(svg)
        return document.polylines(svg, roots, settings.tolerance)


if __name__ == '__main__':
    with apart.cleaned_up():
        CutScape().run()
