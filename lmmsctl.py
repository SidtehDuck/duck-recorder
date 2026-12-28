"""Drives an open LMMS window through the desktop's accessibility layer: save, open a song in the same window, stop.
LMMS must have been started by start(), which turns that layer on for it."""
import os, re, socket, subprocess, time, warnings
warnings.filterwarnings('ignore')

def bus():
    """our own small accessibility bus, shared only by the recorder and the LMMS it starts; the desktop's may be off or broken.
    It keeps running so a reopened recorder finds the same LMMS."""
    p = os.environ['XDG_RUNTIME_DIR'] + '/duck-recorder-bus'; os.environ['AT_SPI_BUS_ADDRESS'] = a = 'unix:path=' + p
    def up():
        with socket.socket(socket.AF_UNIX) as s:
            try: s.connect(p); return True
            except OSError: return False
    if up(): return
    if os.path.exists(p): os.remove(p)
    quiet = dict(stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    subprocess.Popen(['dbus-daemon', '--config-file=/usr/share/defaults/at-spi2/accessibility.conf', '--nofork', '--address=' + a], **quiet)
    for _ in range(50):
        if up(): break
        time.sleep(0.05)
    registry = next(f for f in ('/usr/lib/at-spi2-registryd', '/usr/libexec/at-spi2-registryd', '/usr/lib/at-spi2-core/at-spi2-registryd') if os.path.exists(f))
    subprocess.Popen([registry], **quiet); time.sleep(0.5)
bus()
import gi; gi.require_version('Atspi', '2.0')
from gi.repository import Atspi
class Trouble(Exception): pass

def app():
    Atspi.init(); Atspi.set_timeout(700, 3000); d = Atspi.get_desktop(0); d.clear_cache()
    for i in range(d.get_child_count()):
        try:
            a = d.get_child_at_index(i)
            if a and (a.get_name() or '').lower() == 'lmms' and a.get_child_count(): return a
        except Exception: pass

def kids(x):
    for i in range(x.get_child_count()):
        c = x.get_child_at_index(i)
        if c: yield c

def find(x, role, text, depth=8):
    """first widget with this role whose name or tooltip matches"""
    try:
        if x.get_role_name() == role and (re.search(text, x.get_name() or '') or re.search(text, x.get_description() or '')): return x
        if depth:
            for c in kids(x):
                f = find(c, role, text, depth - 1)
                if f: return f
    except Exception: return None

def press(w):
    if not w: raise Trouble('LMMS button not found')
    try: w.get_action_iface().do_action(0)
    except Exception: pass   # a button that opens a dialog answers only after the dialog closes

def wait(test, secs=8):
    t = time.monotonic()
    while time.monotonic() - t < secs:
        r = test()
        if r: return r
        time.sleep(0.1)

def main():
    a = app()
    return next((c for c in kids(a) if ' - LMMS' in (c.get_name() or '')), None) if a else None
def title():
    m = main(); return m.get_name() if m else None
def dialog():
    a = app()
    return next((c for c in kids(a) if c.get_role_name() in ('dialog', 'alert', 'file chooser')), None) if a else None
def current(): t = title(); return re.sub(r'\*?( - LMMS.*)$', '', t).strip() if t else None
def modified(): return '*' in (title() or '')

def running(): return subprocess.run(['pgrep', '-x', 'lmms'], capture_output=True).returncode == 0

def start(path):
    e = dict(os.environ, QT_LINUX_ACCESSIBILITY_ALWAYS_ON='1'); e.pop('QT_QPA_PLATFORM', None)
    subprocess.Popen(['lmms', path], env=e, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    name = os.path.basename(path).rsplit('.', 1)[0]
    if not wait(lambda: current() == name, 20): raise Trouble('LMMS did not start')

def stop():
    m = main()
    for w in ('^Stop song', 'Stop playback of current beat'):
        b = find(m, 'button', w)
        if b: press(b)

def save():
    if dialog(): raise Trouble('LMMS has a dialog open: answer it first')
    press(find(main(), 'button', '^Save current project|^Save'))
    if not wait(lambda: not modified(), 5): raise Trouble('LMMS did not save')

def open_song(path):
    """load a song in the window that is open; the current one must be saved"""
    if modified(): raise Trouble('unsaved changes in LMMS')
    press(find(main(), 'button', '^Open existing project'))
    d = wait(dialog)
    if not d: raise Trouble('the Open dialog did not appear')
    box = wait(lambda: find(d, 'text', '.*', 12), 3)
    if not box: raise Trouble('no file name box in the Open dialog')
    Atspi.EditableText.set_text_contents(box, path); time.sleep(0.2)
    press(find(d, 'button', '^&?Open', 12))
    name = os.path.basename(path).rsplit('.', 1)[0]
    if not wait(lambda: not dialog() and current() == name, 12): raise Trouble('LMMS did not load the song')
