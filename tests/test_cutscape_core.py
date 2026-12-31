"""
CutScape core: plain Python, no inkex or Qt needed.
"""
import glob
import importlib.util
import math
import os
import re
import subprocess
import sys
import xml.etree.ElementTree as ET

import pytest

from cutscape import cutter, devices, filters, geometry, job, protocols

SQUARE = [(0, 0), (50, 0), (50, 50), (0, 50), (0, 0)]
HOLE = [(10, 10), (20, 10), (20, 20), (10, 20), (10, 10)]


# -----------------------------------------------------------------------------
# Protocols
# -----------------------------------------------------------------------------
def test_hpgl():
    p = protocols.get('hpgl', speed=10, force=80)
    out = p.encode([[(0, 0), (40.4, 0), (40.6, 0), (80, 40)]], (0, 0))
    #: Rounded, with repeated points dropped
    assert out == b"IN;SP1;VS10;FS80;PU0,0;PD40,0;PD41,0;PD80,40;PU0,0;IN;"


def test_hpgl_options():
    p = protocols.get('hpgl', pen=0, separate_z=True, newline=True)
    assert p.encode([[(1, 2), (3, 4)]], (0, 0)) == \
        b"IN;\nPU;\nPA1,2;\nPD;\nPA3,4;\nPU;\nPA0,0;\nIN;\n"


@pytest.mark.parametrize('mode, expected', [
    (1, b";:HAEC1BP80 V10  U0,0  D10,0  U0,0 "),
    (2, b" ;:ECN A L0 BP80 V10  U0,0  D10,0  U0,0 "),
    (3, b" ;:H A L0 BP80 V10  U0,0  D10,0  U0,0 "),
    (6, b"IN;PA;BP80 V10 PU0,0;PD10,0;PU0,0;"),
    (7, b";:H A L0 ECN U BP80 V10  U0,0  D10,0  U0,0  U F @ "),
])
def test_dmpl(mode, expected):
    p = protocols.get('dmpl', speed=10, force=80, mode=mode)
    assert p.encode([[(0, 0), (10, 0)]], (0, 0)) == expected


def test_dmpl_units():
    assert protocols.DMPL.default_steps(mode=1) == pytest.approx(1000 / 25.4)
    assert protocols.DMPL.default_steps(mode=2) == 40
    assert protocols.DMPL.default_steps(mode=7) == 40


def test_gpgl_terminates_commands():
    p = protocols.get('gpgl', speed=10, force=20)
    assert p.encode([[(0, 0), (10, 5)]], (0, 0)) == \
        b"H\x03!10\x03FX20,1\x03M0,0\x03D10,5\x03M0,0\x03"


def test_gcode():
    p = protocols.get('gcode', speed=2, z_up=5, z_down=-1)
    #: The plunge needs a feed rate too: GRBL refuses a G1 without one
    assert p.encode([[(0, 0), (10.25, 3)], [(20, 0), (25, 0)]], (0, 0)) == (
        b"G21\nG90\nG00 Z5\nG00 X0 Y0\nG01 Z-1 F1200\nG01 X10.25 Y3 F1200\n"
        b"G00 Z5\nG00 X20 Y0\nG01 Z-1 F1200\nG01 X25 Y0 F1200\n"
        b"G00 Z5\nG00 X0 Y0\nM2\n")


def test_gcode_without_z():
    """ The same height for both: G0/G1 alone mean up and down """
    p = protocols.get('gcode', speed=1, z_up=0, z_down=0)
    assert p.encode([[(0, 0), (1, 2)]], (0, 0)) == (
        b"G21\nG90\nG00 X0 Y0\nG01 X1 Y2 F600\nG00 X0 Y0\nM2\n")


def test_3018_preset():
    s = job.Settings(preset='CNC 3018 (GRBL)', speed=2)
    plan = job.plan([page(SQUARE)], 100, s)
    assert not plan.problems()
    out = job.encode(plan, s).decode()
    #: Millimetres, lifted to the default 5 mm and cut at 0
    assert out.startswith('G21\nG90\nG00 Z5\nG00 X0 Y0\nG01 Z0 F1200\n')
    assert 'G01 X50 Y0 F1200\n' in out
    assert s.device()['serial'] == dict(baud='115200', flow='none')


def test_3018_too_big():
    s = job.Settings(preset='CNC 3018 (GRBL)', speed=2)
    plan = job.plan([page([(0, 0), (250, 0), (250, 200)], 300)], 300, s)
    assert plan.problems() == [
        'The job is 200.0 mm long but the material is only 180.0 mm.']


#: Across the top of the page, then 10 mm down it
TOP_THEN_DOWN = [(0, 0), (40, 0), (40, 10)]


def test_cutcutgo_preset():
    """ Tool A homed first, and CutCutGo's own heights whatever Cut's are,
    with Y down the mat from the top left as its own extension sends it
    """
    s = job.Settings(preset='Cricut Maker (CutCutGo)', speed=2,
                     gcode_z_up=5, gcode_z_down=0)
    plan = job.plan([TOP_THEN_DOWN], 297, s)
    assert not plan.problems()
    out = job.encode(plan, s).decode()
    assert out.startswith('T0\n$H\nG21\nG90\nG00 Z0\nG00 X0 Y0\n'
                          'G01 Z-8.5 F1200\n')
    assert 'G01 X40 Y0 F1200\nG01 X40 Y10 F1200\n' in out
    assert s.device()['serial'] == dict(baud='115200', flow='none')


#: An F, which shows a design that's turned or mirrored
F = [(10, 30), (10, 0), (30, 0)]


@pytest.mark.parametrize('kind, z', [('paper', '-8.5'), ('vinyl', '-9')])
def test_maker_3_blade_presets(kind, z):
    """ Holder B after both tools have homed, at the material's own depth
    and the speeds that worked, whatever Cut's heights are
    """
    s = job.Settings(preset='Cricut Maker 3 %s (CutCutGo)' % kind,
                     gcode_z_up=5, gcode_z_down=-1)
    assert (s.speed, s.blade_offset) == (1, 0.25)
    s.blade_offset = 0
    plan = job.plan([F], 297, s)
    assert not plan.problems()
    lines = job.encode(plan, s).decode().splitlines()
    assert lines == ['$HZ', 'G90 G21', 'T0', 'G1 Z0 F300', 'T1', 'G1 Z0 F300',
                     'M5', 'G21', 'G90',
                     'G01 Z0 F300', 'G01 X20 Y30 F1500', 'G01 Z%s F300' % z,
                     'G01 X20 Y0 F600', 'G01 X0 Y0 F600',
                     'G01 Z0 F300', 'G01 X0 Y0 F1500', 'M2']


def test_presets_fill_in_only_what_is_left_at_0():
    maker = 'Cricut Maker 3 vinyl (CutCutGo)'
    s = job.Settings(preset=maker, speed=2, blade_offset=0.5)
    assert (s.speed, s.blade_offset) == (2, 0.5)
    #: The pen has no blade, and other presets leave it to the cutter
    s = job.Settings(preset='Cricut Maker 3 pen (CutCutGo)')
    assert (s.speed, s.blade_offset) == (1, 0)
    s = job.Settings(preset='Summa D760')
    assert (s.speed, s.blade_offset) == (0, 0)


def test_gcode_seconds():
    """ 60 mm at 600 mm/min, 30 at 300, 25 mm of rapids at 1500 """
    assert protocols.gcode_seconds(
        'G21\nG00 X25 Y0\nG01 Z-30 F300\nG01 X25 Y60 F600\nM2\n') == \
        pytest.approx(1 + 6 + 6)


def test_maker_3_pen_preset():
    """ Holder A, never touching the blade's """
    s = job.Settings(preset='Cricut Maker 3 pen (CutCutGo)', speed=1)
    lines = job.encode(job.plan([F], 297, s), s).decode().splitlines()
    assert 'T0' in lines and 'T1' not in lines
    assert 'G01 Z-6 F300' in lines


def test_maker_3_stays_on_the_mat():
    """ The firmware has no soft limits, so the preset has the mat's """
    s = job.Settings(preset='Cricut Maker 3 paper (CutCutGo)',
                     overcut=0)
    s.blade_offset = 0
    big = [(0, 0), (302, 0), (302, 306)]
    assert job.plan([big], 400, s).problems() == [
        'The job is 302.0 mm wide but the material is only 301.0 mm.',
        'The job is 306.0 mm long but the material is only 304.8 mm.']


def test_freeexpression_preset():
    """ HPGL units of 1/400 inch, with X along the mat feed """
    s = job.Settings(preset='Cricut Expression / Cake (FreeExpression)')
    plan = job.plan([TOP_THEN_DOWN], 297, s)
    assert job.encode(plan, s) == b'IN;SP1;PU157,0;PD157,630;PD0,630;PU0,0;IN;'
    assert s.device()['width'] == pytest.approx(304.8)
    assert s.device()['serial'] == dict(baud='9600', flow='xonxoff')


def test_gcode_needs_a_speed():
    s = job.Settings(protocol='gcode')
    plan = job.plan([page(SQUARE)], 100, s)
    assert any('Set a speed' in p for p in plan.problems())
    s = job.Settings(protocol='hpgl')
    assert not job.plan([page(SQUARE)], 100, s).problems()


# -----------------------------------------------------------------------------
# Filters
# -----------------------------------------------------------------------------
def test_order_inside_first():
    ordered = filters.order([SQUARE, HOLE], 'inside')
    assert ordered[0][0] in HOLE
    assert ordered[1][0] in SQUARE


def test_order_nearest_moves_start():
    far = [(100, 100), (110, 100), (110, 110), (100, 110), (100, 100)]
    ordered = filters.order([far, SQUARE], 'nearest', start=(60, 60))
    #: Square first, starting at its closest corner
    assert ordered[0][0] == (50, 50)
    assert geometry.is_closed(ordered[0])


def test_order_document():
    assert filters.order([SQUARE, HOLE], 'document') == [SQUARE, HOLE]


def test_overcut():
    cut = filters.overcut(SQUARE, 70)
    assert cut[-2:] == [(50, 0), (50, 20)]
    #: Open paths are left alone
    assert filters.overcut(SQUARE[:3], 5) == SQUARE[:3]


def test_repeat():
    loop, = filters.repeat(SQUARE, 3)
    assert len(loop) == 1 + 3 * 4 and loop[-1] == SQUARE[0]
    assert filters.repeat(SQUARE[:3], 2) == [SQUARE[:3], SQUARE[:3]]


def test_blade_offset_line_and_corner():
    r = 0.5
    out, = filters.blade_offset([[(0, 0), (10, 0), (10, 10)]], r)
    #: Starts with the tip on the first point, axis leading by r
    assert out[0] == (r, 0)
    assert out[1] == (10 + r, 0)
    #: Then swings round the corner on an arc of radius r about it
    for p in out[2:-1]:
        assert geometry.dist(p, (10, 0)) == pytest.approx(r)
    assert out[-1] == pytest.approx((10, 10 + r))


def test_blade_offset_ignores_small_turns():
    out, = filters.blade_offset([[(0, 0), (10, 0), (20, 0.1)]], 0.5)
    assert len(out) == 3


def test_weedline():
    assert filters.weedline([HOLE], 2) == [
        (8, 8), (22, 8), (22, 22), (8, 22), (8, 8)]


# -----------------------------------------------------------------------------
# Job
# -----------------------------------------------------------------------------
def page(poly, height=100):
    """ Material-ish coords (y up) to page coords (y down) """
    return [(x, height - y) for x, y in poly]


def test_plan_auto_aligns_to_margin():
    sq = [(x + 30, y + 20) for x, y in SQUARE]
    s = job.Settings(margin_x=5, margin_y=7, overcut=0)
    plan = job.plan([page(sq)], 100, s)
    assert plan.bbox == (5, 7, 55, 57)
    assert plan.page_bbox == (30, 30, 80, 80)


def test_plan_keeps_position():
    sq = [(x + 30, y + 20) for x, y in SQUARE]
    plan = job.plan([page(sq)], 100, job.Settings(auto_align=False,
                                                  overcut=0))
    assert plan.bbox == (30, 20, 80, 70)


def test_plan_mirror_and_rotate():
    tri = [(0, 0), (20, 0), (0, 10), (0, 0)]
    plan = job.plan([page(tri)], 100, job.Settings(mirror=True, overcut=0))
    assert (20, 10) in plan.design[0]
    plan = job.plan([page(tri)], 100, job.Settings(rotate=True, overcut=0))
    assert plan.bbox == (0, 0, 10, 20)


def test_plan_copies_wrap_at_width():
    s = job.Settings(copies=3, spacing=10, width=120, overcut=0)
    plan = job.plan([page(SQUARE)], 100, s)
    assert plan.bbox == (0, 0, 110, 110)
    assert len(plan.paths) == 3


def test_plan_problems():
    s = job.Settings(width=40, overcut=0)
    problems = job.plan([page(SQUARE)], 100, s).problems()
    assert any('only 40.0 mm' in p for p in problems)


def test_plan_nothing():
    with pytest.raises(job.NoPathsError):
        job.plan([[(1, 1)]], 100, job.Settings())


def test_blade_offset_stays_on_material():
    s = job.Settings(blade_offset=0.5)
    plan = job.plan([page(SQUARE)], 100, s)
    x0, y0, _, _ = geometry.bbox(plan.paths)
    assert x0 >= 0 and y0 >= 0
    assert not plan.problems()


def test_prefeed():
    s = job.Settings(prefeed=True, overcut=0)
    plan = job.plan([page([(0, 0), (0, 25)])], 100, s)
    assert plan.prefeed == [(0, 10), (0, 20), (0, 25), (0, 20), (0, 10),
                            (0, 0)]
    assert job.encode(plan, s).startswith(
        b"IN;SP1;PU0,400;PU0,800;PU0,1000;PU0,800;PU0,400;PU0,0;")


def _moves(data):
    return [(c.decode(), int(x), int(y)) for c, x, y in
            re.findall(rb'(PU|PD)(-?\d+),(-?\d+)', data)]


@pytest.mark.parametrize('swap', [False, True])
@pytest.mark.parametrize('feed', [0, 10])
def test_encode_park(swap, feed):
    """ The head parks at the origin, or past the job along the feed axis
    (see inkcut/inkcut#442)
    """
    s = job.Settings(swap_xy=swap, invert_y=swap, feed=feed, overcut=0)
    plan = job.plan([page([(0, 0), (20, 0), (20, 30)])], 100, s)
    park = _moves(job.encode(plan, s))[-1]
    along = (30 + feed) * 40 if feed else 0
    assert park == (('PU', along, 0) if swap else ('PU', 0, along))


def test_encode_invert_stays_at_origin():
    s = job.Settings(invert_x=True, invert_y=True, margin_x=5, overcut=0)
    plan = job.plan([page([(0, 0), (20, 0), (20, 30)])], 100, s)
    moves = _moves(job.encode(plan, s))[:-1]
    xs = [m[1] for m in moves]
    ys = [m[2] for m in moves]
    assert (min(xs), max(xs)) == (5 * 40, 25 * 40)
    assert (min(ys), max(ys)) == (0, 30 * 40)
    #: Reflected: the first point moved to the opposite corner
    assert moves[0][1:] in ((25 * 40, 30 * 40), (5 * 40, 0))


def test_settings_reject_unknown():
    with pytest.raises(TypeError):
        job.Settings(nope=1)


# -----------------------------------------------------------------------------
# Presets and the dialog
# -----------------------------------------------------------------------------
INX = 'extension/cutscape_cut.inx'
NS = {'i': 'http://www.inkscape.org/namespace/inkscape/extension'}


def _inx():
    return ET.parse(INX).getroot()


@pytest.mark.parametrize('name', list(devices.PRESETS))
def test_presets(name):
    s = job.Settings(preset=name)
    d = s.device()
    assert d['protocol'] in protocols.PROTOCOLS
    assert d['steps'][0] > 0 and d['width'] >= 0
    plan = job.plan([page(SQUARE)], 100, s)
    assert job.encode(plan, s)


@pytest.mark.parametrize('name, width', [
    ('Summa T600', 575), ('Rheinstern LB-720A', 720),
    ('Roland Stika SV-8', 157.48), ('Roland Stika SV-12', 248.92),
    ('Roland Stika SV-15', 337.82), ('Roland PNC-900', 279.4)])
def test_preset_widths(name, width):
    assert job.Settings(preset=name).device()['width'] == pytest.approx(width)


@pytest.mark.parametrize('name', list(devices.PRESETS))
def test_preset_width_is_believable(name):
    """ No cutter here is 2 m wide, so more is a unit typo like Inkcut's
    "575cm" for the 575 mm Summa T600
    """
    assert devices.get(name)['width'] < 2000


def test_preset_dmpl_mode():
    d = job.Settings(preset='Summa D760').device()
    assert d['steps'][0] == pytest.approx(1000 / 25.4)
    plan = job.plan([page(SQUARE)], 100, job.Settings(preset='Creation PCut CT-630'))
    assert job.encode(plan, job.Settings(preset='Creation PCut CT-630')
                      ).endswith(b" U F @ ")


def test_inx_presets_match():
    preset = [p for p in _inx().iter('{%s}param' % NS['i'])
              if p.get('name') == 'preset'][0]
    values = [o.get('value') for o in preset.iter('{%s}option' % NS['i'])]
    assert values == [cutter.ADDED, devices.CUSTOM] + list(devices.PRESETS)


#: What only a Custom cutter uses
CUSTOM_ONLY = dict(protocol='gpgl', dmpl_mode=4, steps_x=7.0, steps_y=9.0,
                   swap_xy=True, invert_x=True, invert_y=True)


def test_custom_cutter_has_its_own_tab():
    """ Beside a listed cutter's name, "Language: HPGL" read as that
    cutter's, and Invert x as something it would do
    """
    q = '{%s}' % NS['i']
    pages = {p.get('name'): [x.get('name') for x in p.iter(q + 'param')]
             for p in _inx().iter(q + 'page')}
    assert pages['custom_cutter'] == list(CUSTOM_ONLY)
    assert pages['device'] == ['preset', 'pen', 'hpgl_newline',
                               'hpgl_separate_z', 'gcode_z_up',
                               'gcode_z_down']


@pytest.mark.parametrize('name', list(devices.PRESETS))
def test_a_listed_cutter_ignores_the_custom_tab(name):
    plain = job.Settings(preset=name)
    changed = job.Settings(preset=name, **CUSTOM_ONLY)
    assert job.encode(job.plan([page(SQUARE)], 100, changed), changed) == \
        job.encode(job.plan([page(SQUARE)], 100, plain), plain)


def test_dialog_shows_the_installed_version():
    """ Fixed text, as Inkscape reads the dialog once: change it with
    __version__
    """
    import cutscape
    labels = _inx().findall('i:label', NS)
    assert [x.text for x in labels] == ['CutScape ' + cutscape.__version__]
    assert labels[0].get('translatable') == 'no'


def test_add_cutter_has_no_dialog_of_inkscapes():
    """ Inkscape would leave it open behind CutScape's own window """
    root = ET.parse('extension/cutscape_add.inx').getroot()
    assert [p.get('name') for p in root.iter('{%s}param' % NS['i'])] == [
        'entry']
    effect = root.find('i:effect', NS)
    assert effect.get('implements-custom-gui') == 'true'


def test_inx_params_match_arguments():
    names = {p.get('name') for p in _inx().iter('{%s}param' % NS['i'])}
    names -= {'tab', 'action'}
    import importlib.util
    spec = importlib.util.spec_from_file_location(
        'cutscape_cut', 'extension/cutscape_cut.py')
    if importlib.util.find_spec('inkex') is None:
        pytest.skip("inkex not installed")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert names == set(job.DEFAULTS) | set(mod.CONNECTION)


def test_inx_defaults_match_dataclass():
    """ The dialog's defaults are what a fresh install sends """
    expected = job.DEFAULTS
    for p in _inx().iter('{%s}param' % NS['i']):
        name = p.get('name')
        if name not in job.DEFAULTS or p.get('type') in ('optiongroup',):
            continue
        text = (p.text or '').strip()
        default = expected[name]
        if isinstance(default, bool):
            assert text == ('true' if default else 'false'), name
        elif isinstance(default, (int, float)):
            assert math.isclose(float(text), default), name


# -----------------------------------------------------------------------------
# The other menu entries: Add Cutter, Remove Cutter, Remove Preview, Add
# Crop Marks
# -----------------------------------------------------------------------------
MENU = {
    'extension/cutscape_add.inx': ('add', set()),
    'extension/cutscape_remove.inx': ('remove', set()),
    'extension/cutscape_clear.inx': ('clear', set()),
    'extension/cutscape_marks.inx': ('marks', {'distance'}),
}


@pytest.mark.parametrize('inx', sorted(MENU))
def test_menu_entries(inx):
    """ Each runs the effect script with a fixed, hidden --entry and only
    parameters the script knows
    """
    entry, visible = MENU[inx]
    root = ET.parse(inx).getroot()
    q = '{%s}' % NS['i']
    params = {p.get('name'): p for p in root.iter(q + 'param')}
    assert params['entry'].get('gui-hidden') == 'true'
    assert params['entry'].text == entry
    assert set(params) - {'entry'} == visible
    assert root.find(q + 'script/' + q + 'command').text == 'cutscape_cut.py'
    assert root.find('.//' + q + 'submenu').get('name') == 'CutScape'
    if importlib.util.find_spec('inkex') is None:
        pytest.skip("inkex not installed")
    spec = importlib.util.spec_from_file_location(
        'cutscape_cut', 'extension/cutscape_cut.py')
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert visible <= set(mod.CONNECTION) | set(mod.ADD) | set(mod.MARKS)


def test_cut_actions_match():
    """ Anything else Inkscape passes as --action (an old saved choice)
    previews, as the dialog shows """
    action = [p for p in _inx().iter('{%s}param' % NS['i'])
              if p.get('name') == 'action'][0]
    values = [o.get('value') for o in action.iter('{%s}option' % NS['i'])]
    if importlib.util.find_spec('inkex') is None:
        pytest.skip("inkex not installed")
    spec = importlib.util.spec_from_file_location(
        'cutscape_cut', 'extension/cutscape_cut.py')
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert values == list(mod.CUT_ACTIONS)
    assert values[0] == 'preview'


def test_menu_ids_unique():
    ids = [ET.parse(p).getroot().find('{%s}id' % NS['i']).text
           for p in sorted(glob.glob('extension/*.inx'))]
    assert len(ids) == len(set(ids)) == 5


# -----------------------------------------------------------------------------
# Inkscape's warning: nothing on stderr while GTK starts
# -----------------------------------------------------------------------------
#: Stands in for PyGObject on a Linux desktop whose GTK_MODULES names a module
#: that isn't installed. Real GTK says this while starting, before CutScape gets
#: anything back from it.
STARTING_GTK = """
import os, warnings
warnings.warn('GLib.unix_signal_add_full is deprecated', DeprecationWarning)
os.write(2, b'Gtk-Message: Failed to load module "xapp-gtk3-module"\\n')
class Gtk:
    init_check = staticmethod(lambda: (%s, []))
"""


def start_gtk(tmp_path, gi='require_version = lambda *args: None',
              display=True):
    """ Run apart: notify.gtk changes stderr for good, as in the extension.
    inkex turns on all warnings, so this does too.
    """
    (tmp_path / 'gi' / 'repository').mkdir(parents=True)
    (tmp_path / 'gi' / '__init__.py').write_text(gi)
    (tmp_path / 'gi' / 'repository' / '__init__.py').write_text(
        STARTING_GTK % display)
    code = ("import os, warnings; warnings.simplefilter('default');"
            "from cutscape import notify;"
            "print('window' if notify.gtk() else 'none', flush=True);"
            "os.write(2, b'afterwards')")
    env = dict(os.environ, PYTHONPATH=os.pathsep.join(
        [str(tmp_path), 'extension']))
    env.pop('CUTSCAPE_STDERR', None)
    return subprocess.run([sys.executable, '-c', code], env=env,
                          capture_output=True, text=True)


def test_gtk_starting_stays_off_stderr(tmp_path):
    result = start_gtk(tmp_path)
    assert result.stdout.strip() == 'window'
    assert result.stderr == ''


@pytest.mark.parametrize('gi, display', [
    ('require_version = lambda *args: None', False),
    ("def require_version(*args): raise ValueError('No Gtk 3')", True),
    ("raise ImportError('No PyGObject')", True),
])
def test_stderr_is_back_when_no_window_can_open(tmp_path, gi, display):
    """ The caller falls back to stderr then, so it has to work """
    result = start_gtk(tmp_path, gi, display)
    assert result.stdout.strip() == 'none'
    assert result.stderr == 'afterwards'


def test_gtk_going_wrong_still_shows(tmp_path):
    result = start_gtk(tmp_path, "raise RuntimeError('Broken PyGObject')")
    assert result.returncode != 0
    assert 'Broken PyGObject' in result.stderr


# -----------------------------------------------------------------------------
# The pyserial that comes with CutScape
# -----------------------------------------------------------------------------
def test_pyserial_comes_with_cutscape():
    import serial
    assert os.path.dirname(os.path.abspath(serial.__file__)) == \
        os.path.abspath(os.path.join('extension', 'serial'))
    assert os.path.exists(os.path.join('extension', 'serial', 'LICENSE.txt'))


def test_pyserial_loads_without_warnings(tmp_path):
    """ Inkscape would show them, and pyserial is older than this Python """
    env = dict(os.environ, PYTHONPATH='extension',
               PYTHONPYCACHEPREFIX=str(tmp_path))
    result = subprocess.run(
        [sys.executable, '-W', 'error', '-c',
         'import serial; from serial.tools import list_ports'],
        env=env, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert result.stderr == ''
