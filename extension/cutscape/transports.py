"""
Ways to get the encoded job to the cutter. Everything here uses the
standard library, except serial which uses the pyserial that comes with
CutScape (extension/serial): Inkscape's Flatpak and most Linux systems
don't have it.
"""
import configparser
import errno
import glob
import os
import re
import select
import subprocess
import sys
import time

from .i18n import _

TRANSPORTS = ('file', 'printer', 'serial', 'device')

#: Give up when the cutter accepts nothing for this long. Not a limit on the
#: whole job: a cutter takes data only as fast as it cuts, which can be
#: minutes, but it never stops taking it for this long unless it is offline,
#: paused, out of material or unplugged.
STALL_TIMEOUT = 30.0

SYSFS = '/sys'

#: Flatpak describes the running app here
FLATPAK_INFO = '/.flatpak-info'


class TransportError(Exception):
    pass


class Stopped(TransportError):
    """ The user stopped the job """


def to_file(data, path):
    path = os.path.expanduser(path)
    if not path:
        raise TransportError(_("No output file set"))
    with open(path, 'wb') as f:
        f.write(data)
    return path


def printer_queues():
    """ Names of the CUPS queues, or [] if CUPS isn't available """
    try:
        out = subprocess.run(['lpstat', '-e'], stdout=subprocess.PIPE,
                             stderr=subprocess.DEVNULL, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return []
    return out.stdout.decode(errors='replace').split()


def _run(args, timeout=10):
    """ stdout of a command as text, or None if it can't be run """
    try:
        p = subprocess.run(args, stdout=subprocess.PIPE,
                           stderr=subprocess.DEVNULL, timeout=timeout,
                           env=dict(os.environ, LC_ALL='C'))
    except (OSError, subprocess.SubprocessError):
        return None
    return p.stdout.decode(errors='replace')


def queue_state(queue):
    """ 'enabled', 'disabled' or None if unknown, from lpstat -p. A
    disabled queue accepts jobs and holds them, so the cutter never moves.
    """
    out = _run(['lpstat', '-p', queue])
    if not out:
        return None
    if re.search(r'\bdisabled\b', out):
        return 'disabled'
    return 'enabled'


def queue_devices():
    """ {queue: device URI} from lpstat -v """
    out = _run(['lpstat', '-v']) or ''
    found = {}
    for line in out.splitlines():
        m = re.match(r'device for (\S+):\s*(\S+)', line)
        if m:
            found[m.group(1)] = m.group(2)
    return found


def to_printer(data, queue):
    """ Spool raw to a CUPS queue with lp. The queue should be a raw queue
    (no driver) so CUPS passes the commands through untouched.

    CUPS takes the job and returns at once, so a cutter that is offline
    shows up only as a job that never finishes; a stopped queue at least
    is caught here.
    """
    if sys.platform == 'win32':
        return _to_win32_printer(data, queue)
    if not queue:
        queues = printer_queues()
        raise TransportError(
            _("No printer queue set. Available queues: {queues}").format(
                queues=', '.join(queues) or _("none found")))
    if queue_state(queue) == 'disabled':
        raise TransportError(
            _("The printer queue {queue} is stopped, so the job would wait "
              "in it. Run Extensions > CutScape > Add Cutter again to "
              "restart it and clear the stuck jobs, or run: cupsenable "
              "{queue}").format(queue=queue))
    try:
        p = subprocess.run(['lp', '-d', queue, '-o', 'raw'], input=data,
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                           timeout=60, env=dict(os.environ, LC_ALL='C'))
    except OSError as e:
        raise TransportError(_("Could not run lp: {error}").format(error=e))
    if p.returncode:
        raise TransportError(_("lp failed ({code}): {error}").format(
            code=p.returncode,
            error=p.stderr.decode(errors='replace').strip()))
    m = re.search(r'request id is (\S+)', p.stdout.decode(errors='replace'))
    return m.group(1) if m else queue


def _to_win32_printer(data, queue):
    try:
        import win32print
    except ImportError:
        raise TransportError(_("Printing on Windows needs pywin32"))
    h = win32print.OpenPrinter(queue or win32print.GetDefaultPrinter())
    try:
        win32print.StartDocPrinter(h, 1, ("CutScape job", None, "RAW"))
        try:
            win32print.StartPagePrinter(h)
            win32print.WritePrinter(h, data)
            win32print.EndPagePrinter(h)
        finally:
            win32print.EndDocPrinter(h)
    finally:
        win32print.ClosePrinter(h)
    return queue


def to_serial(data, port, baud=9600, flow='xonxoff', ack=False,
              timeout=STALL_TIMEOUT, stopped=lambda: False, home=''):
    """ Write to a serial port and wait for it to drain. Flow control is
    done by the driver: 'xonxoff', 'rtscts', 'dsrdtr' or 'none'.

    With ack, data is sent a line at a time, waiting for the controller's
    "ok" after each (G-code controllers such as GRBL); based on the idea in
    inkcut/inkcut#388 by karliss. Once stopped() is true the machine is
    halted, its tool lifted with home, and Stopped raised.
    """
    import serial
    if not port:
        raise TransportError(_("No serial port set"))
    port = resolve_serial(port)
    try:
        with serial.Serial(port, int(baud), timeout=timeout,
                           write_timeout=timeout,
                           xonxoff=flow == 'xonxoff',
                           rtscts=flow == 'rtscts',
                           dsrdtr=flow == 'dsrdtr',
                           #: Two jobs at once would mix their moves
                           exclusive=True) as s:
            if ack:
                _send_acked(s, data, timeout, stopped, home)
            else:
                _write_serial(s, data, timeout)
            _drain_serial(s, timeout)
    except serial.SerialTimeoutException:
        raise TransportError(_stalled(port, timeout))
    except serial.SerialException as e:
        if e.errno in (errno.EAGAIN, errno.EWOULDBLOCK):
            raise TransportError(_(
                "{port} is in use. If CutScape is still cutting, wait until "
                "it's done, or stop it in its window.").format(port=port))
        raise TransportError(_serial_error(port, e))
    return port


def _serial_group(path):
    """ The group to join to use a serial port: dialout on most systems,
    uucp on Arch. A port that seems to belong to no such group doesn't say.
    """
    try:
        import grp
        name = grp.getgrgid(os.stat(path).st_gid).gr_name
    except (ImportError, OSError, KeyError):
        return 'dialout'
    return 'dialout' if name in ('root', 'nobody') else name


def serial_access_note(path):
    return _("You can't use {path} yet. To fix that, run this in a terminal, "
             "then log out and back in:\n  sudo usermod -aG {group} "
             "$USER").format(path=path, group=_serial_group(path))


def _serial_error(port, e):
    if e.errno in (errno.EACCES, errno.EPERM) and \
            sys.platform.startswith('linux'):
        return serial_access_note(port)
    if e.errno in (errno.ENOENT, errno.ENODEV, errno.ENXIO):
        return _("{path} isn't there. Is the cutter plugged in and switched "
                 "on?").format(path=port)
    return _("Serial port {port}: {error}").format(port=port, error=e)


def _write_serial(s, data, timeout, chunk=256):
    """ Write in chunks so write_timeout measures a stall, not the job """
    view = memoryview(data)
    while view:
        part = view[:chunk]
        n = s.write(part)
        #: Old pyserial returns None; a timeout raises instead
        view = view[len(part) if n is None else n:]


def _drain_serial(s, timeout):
    """ Wait for the OS buffer to empty, giving up if it stops shrinking """
    try:
        waiting = s.out_waiting
    except (AttributeError, OSError, NotImplementedError):
        s.flush()
        return
    last, since = waiting, time.monotonic()
    while waiting:
        time.sleep(0.05)
        waiting = s.out_waiting
        if waiting < last:
            last, since = waiting, time.monotonic()
        elif time.monotonic() - since > timeout:
            raise TransportError(_stalled(s.port, timeout))


def _stalled(where, seconds):
    return _("{where} stopped accepting data for {seconds:.0f} s. Is the "
             "cutter online, with material loaded? Check its panel.").format(
        where=where, seconds=seconds)


#: s. Opening the port restarts an Arduino-based controller such as GRBL,
#: which drops anything sent while it boots.
WAKE_DELAY = 2.0

#: s between asking a controller for its status while it's busy
POLL = 0.25

#: s a machine may take to come to a halt
HALT = 5.0


def _reports_status(s):
    """ Whether the controller answers "?" with <State|position...>, as GRBL
    does at any time. Others take it as part of a line, so end the line.
    """
    s.timeout = POLL
    s.write(b'?\n')
    found, since = False, time.monotonic()
    #: Until it falls quiet; some send reports of their own all the time
    while time.monotonic() - since < 4 * POLL:
        reply = s.readline()
        if not reply:
            break
        found = found or reply.startswith(b'<')
    s.reset_input_buffer()
    return found


def _await_ok(s, line, timeout, polls, stopped=lambda: False):
    """ Wait for the "ok" to line. A controller that holds many moves (GRBL
    takes up to 128) answers late when it's full, and M2 or a dwell only
    after all of them. So where it reports its status, timeout is how long
    it may stay silent or still, not how long the moves may take.
    """
    s.timeout = min(POLL, timeout)
    since, last, buf = time.monotonic(), None, b''
    while True:
        if stopped():
            raise Stopped()
        got = s.readline()
        buf += got
        if not buf.endswith(b'\n'):
            #: Nothing yet, or half a line
            if time.monotonic() - since > timeout:
                raise TransportError(
                    _("No reply to {command} within {seconds} s").format(
                        command=line, seconds=timeout))
            if polls and not got:
                s.write(b'?')
            continue
        reply = buf.decode('ascii', errors='replace').strip().lower()
        buf = b''
        if reply.startswith('ok'):
            return
        if reply.startswith(('error', 'alarm', '<alarm')):
            raise TransportError("%r: %s" % (line, reply))
        if reply.startswith('<'):
            #: State and position; what follows them changes by itself. On
            #: hold it's waiting for the user.
            status = reply.split('|')[:2]
            if status != last or status[0].startswith(('<hold', '<door')):
                last, since = status, time.monotonic()


def _halt(s, timeout, home):
    """ Bring GRBL to a halt, drop the moves it holds and lift the tool
    with home, G-code that does that from anywhere. Resetting it while it
    moves would lose its position, so it's held first. Returns whether the
    tool is up.
    """
    s.timeout = POLL
    s.write(b'!')
    since = time.monotonic()
    while time.monotonic() - since < HALT:
        s.write(b'?')
        if s.readline().lower().startswith((b'<hold:0', b'<idle', b'<alarm')):
            break
        #: It answers in a millisecond, and has a tool to slow down
        time.sleep(0.05)
    s.write(b'\x18')
    time.sleep(WAKE_DELAY)
    s.reset_input_buffer()
    if not home:
        return False
    try:
        for line in home.splitlines():
            s.write(line.encode('ascii') + b'\n')
            _await_ok(s, line, timeout, True)
    except TransportError:
        return False
    return True


def _send_acked(s, data, timeout, stopped=lambda: False, home=''):
    #: Wake it, let it boot, then drop its welcome message and the replies
    #: to the blank lines
    s.write(b'\r\n\r\n')
    time.sleep(WAKE_DELAY)
    s.reset_input_buffer()
    polls = _reports_status(s)
    for line in data.decode('ascii').splitlines():
        line = line.split(';', 1)[0].strip()
        if not line:
            continue
        s.write(line.encode('ascii') + b'\n')
        try:
            _await_ok(s, line, timeout, polls, stopped)
        except Stopped:
            if not polls:
                raise Stopped(_("CutScape stopped sending. The machine may "
                                "still finish the moves it has."))
            if _halt(s, timeout, home):
                raise Stopped(_("The machine has stopped and its tool is "
                                "up."))
            raise Stopped(_("The machine has stopped, but its tool may still "
                            "be down. Raise it before you move anything."))


def to_device(data, path, timeout=STALL_TIMEOUT):
    """ Write straight to a device node, eg /dev/usb/lp0 (USB printer
    class cutters on Linux) or a parallel port. path may also be a USB
    id, usb:VID:PID or usb:VID:PID:SERIAL, which is looked up each time so
    it survives the lp number changing.

    Writes don't block: if the cutter takes nothing for timeout seconds
    the job is abandoned with an error, instead of hanging Inkscape.
    """
    if not path:
        raise TransportError(_("No device file set"))
    path = resolve_device(path)
    flags = os.O_WRONLY | getattr(os, 'O_NONBLOCK', 0)
    try:
        fd = os.open(path, flags)
    except OSError as e:
        raise TransportError(_device_error(path, e))
    sent = 0
    try:
        view = memoryview(data)
        since = time.monotonic()
        while view:
            try:
                n = os.write(fd, view)
            except BlockingIOError:
                n = 0
            except OSError as e:
                if e.errno in (errno.EAGAIN, errno.EINTR):
                    n = 0
                else:
                    raise TransportError(_device_error(path, e))
            if n:
                view = view[n:]
                sent += n
                since = time.monotonic()
                continue
            left = timeout - (time.monotonic() - since)
            if left <= 0:
                raise TransportError(
                    _stalled(path, timeout) + ' ' +
                    _("{sent} of {total} bytes were sent.").format(
                        sent=sent, total=len(data)))
            try:
                select.select([], [fd], [], min(left, 1.0))
            except (OSError, ValueError):
                time.sleep(min(left, 0.1))
    finally:
        os.close(fd)
    return path


def _device_error(path, e):
    if e.errno in (errno.EACCES, errno.EPERM):
        return _("No permission to write to {path}. Extensions > CutScape > "
                 "Add Cutter fixes that with a udev rule; or join the lp "
                 "group: sudo usermod -aG lp $USER, then log out and back "
                 "in.").format(path=path)
    if e.errno in (errno.ENOENT, errno.ENODEV, errno.ENXIO):
        return _("{path} isn't there. Is the cutter plugged in and switched "
                 "on?").format(path=path)
    return _("Could not write to {path}: {error}").format(path=path, error=e)


# -----------------------------------------------------------------------------
# Finding cutters
# -----------------------------------------------------------------------------
def _read(path):
    try:
        with open(path) as f:
            return f.read().strip()
    except (OSError, UnicodeDecodeError):
        return ''


def usb_printers(sysfs=None):
    """ USB printer-class devices the Linux usblp driver has bound, as
    dicts with path, vid, pid, serial, manufacturer and product. Empty on
    other systems.
    """
    sysfs = sysfs or SYSFS
    found = []
    for node in sorted(glob.glob(os.path.join(sysfs, 'class', 'usbmisc',
                                              'lp*'))):
        name = os.path.basename(node)
        #: device -> the USB interface; its parent holds the descriptors
        usb = os.path.dirname(os.path.realpath(os.path.join(node, 'device')))
        vid = _read(os.path.join(usb, 'idVendor'))
        if not vid:
            continue
        found.append(dict(
            path='/dev/usb/' + name,
            vid=vid.lower(),
            pid=_read(os.path.join(usb, 'idProduct')).lower(),
            serial=_read(os.path.join(usb, 'serial')),
            manufacturer=_read(os.path.join(usb, 'manufacturer')),
            product=_read(os.path.join(usb, 'product'))))
    return found


def usb_id(d):
    """ The usb:VID:PID[:SERIAL] string that finds this device again """
    ident = 'usb:%s:%s' % (d['vid'], d['pid'])
    #: Only printable serials are worth matching on; some cutters report
    #: junk bytes there
    if d.get('serial') and re.match(r'^[\x21-\x7e]+$', d['serial']):
        ident += ':' + d['serial']
    return ident


def resolve_device(path, sysfs=None):
    """ A device path for path, looking up usb:VID:PID[:SERIAL] ids """
    if not path.lower().startswith('usb:'):
        return os.path.expanduser(path)
    parts = path.split(':')[1:]
    if len(parts) < 2:
        raise TransportError(
            _("A USB id looks like usb:0483:5750, optionally followed by "
              ":SERIAL; got {path}").format(path=path))
    vid, pid = parts[0].lower(), parts[1].lower()
    serial = ':'.join(parts[2:])
    matches = [d for d in usb_printers(sysfs)
               if d['vid'] == vid and d['pid'] == pid
               and (not serial or d['serial'] == serial)]
    if not matches:
        raise TransportError(
            _("No USB printer {path} is connected. Is the cutter plugged in "
              "and switched on?").format(path=path))
    if len(matches) > 1:
        raise TransportError(
            _("More than one USB printer matches {path}: {paths}. Add the "
              "serial number to tell them apart.").format(
                path=path, paths=', '.join(d['path'] for d in matches)))
    return matches[0]['path']


def serial_ports():
    """ Serial ports pyserial can see, as dicts with path, description and
    the USB vid/pid/serial when there is one.
    """
    from serial.tools import list_ports
    found = []
    for p in sorted(list_ports.comports(), key=lambda p: p.device):
        d = dict(path=p.device, description=p.description or '',
                 vid='', pid='', serial=p.serial_number or '')
        if p.vid is not None:
            d['vid'], d['pid'] = '%04x' % p.vid, '%04x' % p.pid
        found.append(d)
    return found


def resolve_serial(port):
    """ A port for port, looking up usb:VID:PID[:SERIAL] ids """
    if not port.lower().startswith('usb:'):
        return port
    parts = port.split(':')[1:]
    vid, pid = (parts + ['', ''])[0].lower(), (parts + ['', ''])[1].lower()
    serial = ':'.join(parts[2:])
    matches = [p for p in serial_ports()
               if p['vid'] == vid and p['pid'] == pid
               and (not serial or p['serial'] == serial)]
    if len(matches) != 1:
        raise TransportError(
            _("No single serial port matches {port}; found {count}.").format(
                port=port, count=len(matches)))
    return matches[0]['path']


def udev_rule(d):
    """ A rule giving the logged-in user access, and a stable /dev/cutter """
    rule = ('SUBSYSTEM=="usbmisc", KERNEL=="lp[0-9]*", '
            'ATTRS{idVendor}=="%s", ATTRS{idProduct}=="%s"' % (
                d['vid'], d['pid']))
    if d.get('product'):
        rule += ', ATTRS{product}=="%s"' % d['product'].replace('"', '')
    return rule + ', SYMLINK+="cutter", TAG+="uaccess"'


def sandbox_note():
    """ How to let Inkscape reach the cutter, if it's a Flatpak that can't:
    Flathub's may use only the graphics card. '' if it isn't, or it can.
    """
    info = configparser.ConfigParser(interpolation=None)
    try:
        info.read(FLATPAK_INFO)
    except (configparser.Error, UnicodeDecodeError):
        return ''
    if not info.has_section('Application') or \
            'all' in info.get('Context', 'devices', fallback='').split(';'):
        return ''
    return _("Inkscape is running as a Flatpak, which can't see USB or serial "
             "ports. To let it, run this in a terminal, then restart "
             "Inkscape:\n  flatpak override --user --device=all {app}").format(
                 app=info.get('Application', 'name',
                              fallback='org.inkscape.Inkscape'))


def send(data, transport, **options):
    """ Send data with the named transport; returns where it went """
    if transport in ('serial', 'device') and sandbox_note():
        raise TransportError(sandbox_note())
    if transport == 'file':
        return to_file(data, options.get('file', ''))
    if transport == 'printer':
        return to_printer(data, options.get('printer', ''))
    if transport == 'serial':
        return to_serial(data, options.get('port', ''),
                         options.get('baud', 9600),
                         options.get('flow', 'xonxoff'),
                         options.get('ack', False),
                         options.get('timeout', STALL_TIMEOUT),
                         options.get('stopped', lambda: False),
                         options.get('home', ''))
    if transport == 'device':
        return to_device(data, options.get('device', ''),
                         options.get('timeout', STALL_TIMEOUT))
    raise TransportError("Unknown transport %r" % transport)
