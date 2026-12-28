#!/usr/bin/env python3
"""Duck Recorder: play a MIDI keyboard into LMMS with four buttons. Start, Pause, Discard, Done.
Done adds the part to the song that is open and reloads it in the same LMMS window. Every take is also kept in takes/ inside the songs folder."""
import os, sys, re, json, time, math, shutil, subprocess, tempfile, argparse, copy, xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
os.environ.setdefault('QT_QPA_PLATFORM', 'xcb')   # Wayland does not let a window keep itself on top
import numpy as np
import song as sg, lmmsctl as lm
from PyQt6.QtCore import Qt, QTimer, QIODevice, QSocketNotifier, QProcess, pyqtSignal
from PyQt6.QtWidgets import QApplication, QWidget, QVBoxLayout, QHBoxLayout, QPushButton, QLabel, QButtonGroup
from PyQt6.QtMultimedia import QAudioSink, QAudioFormat, QMediaDevices
HERE = os.path.dirname(os.path.abspath(__file__)); SONGS = os.path.expanduser('~/Music/duck-recorder'); RATE = 44100; IN = 16   # steps of clicks before the loop
PARTS = [('Left hand', 'second'), ('Right hand', 'lead'), ('Bass', 'bass')]

# ---------- the song ----------
def info(path, part):
    """step length in s, song length in steps (0 = nothing to play along to), does this part have notes"""
    r = ET.parse(path).getroot(); end = 0; mine = False
    for t in r.findall('song/trackcontainer/track'):
        name = t.get('name').lower()
        for q in t.findall('pattern'):
            if q.findall('note'):
                if t.get('type') == '0' and part in name: mine = True
                else: end = max(end, int(q.get('pos')) + int(q.get('len')))
    if r.findall('song/trackcontainer/track/bbtrack/trackcontainer//note'):
        end = max([end] + [int(b.get('pos')) + int(b.get('len')) for b in r.findall('song/trackcontainer/track/bbtco')])
    bar = int(r.find('head').get('timesig_numerator')) * 192 // int(r.find('head').get('timesig_denominator'))
    return 15 / int(r.find('head').get('bpm')), math.ceil(end / bar) * bar // 12, mine

def backing(path, part, L, step):
    """clicks, then the song without the part being recorded; int16 stereo"""
    r = ET.parse(path).getroot(); r.find('song/timeline').set('lpstate', '0')
    for t in r.findall('song/trackcontainer/track'):
        if t.get('type') == '0' and part in t.get('name').lower(): t.set('muted', '1')
    with tempfile.TemporaryDirectory() as d:
        rc = os.path.expanduser('~/.lmmsrc.xml')   # a copy, so that rendering never changes the real settings
        if os.path.exists(rc): shutil.copy(rc, d + '/rc.xml')
        open(d + '/b.mmp', 'w').write(sg.HEAD + ET.tostring(r, encoding='unicode'))
        subprocess.run(['lmms', '-c', d + '/rc.xml', 'render', d + '/b.mmp', '-f', 'wav', '-o', d + '/b.wav'], capture_output=True, timeout=120, env=dict(os.environ, QT_QPA_PLATFORM='offscreen'))
        if not os.path.exists(d + '/b.wav'): raise RuntimeError('could not render the song')
        x = np.frombuffer(subprocess.run(['ffmpeg', '-v', 'error', '-i', d + '/b.wav', '-ac', '2', '-ar', str(RATE), '-f', 's16le', '-'], capture_output=True).stdout, '<i2').reshape(-1, 2)
    at = lambda s: round(s * step * RATE); body = np.zeros((at(L), 2), '<i2'); n = min(len(x), at(L)); body[:n] = x[:n]
    lead = np.zeros((at(IN), 2), '<i2'); k = np.arange(1500)
    for i in range(IN // 2): lead[at(i * 2):at(i * 2) + 1500] = (9000 * np.sin(2 * np.pi * (1760 if i % 4 == 0 else 1320) * k / RATE) * np.exp(-k / 300))[:, None]
    return lead.tobytes(), body.tobytes()

# ---------- from key presses to notes on the grid ----------
def strikes(raw):
    """keys pressed within 40 ms are one chord: [[start, [(end, key), ...]], ...]"""
    out = []
    for s, e, k, *_ in sorted(raw):
        if out and s - out[-1][0] < 0.04: out[-1][1].append((e, k))
        else: out.append([s, [(e, k)]])
    return out

def follow(starts, step):
    """grid step of each start; follows small drifts instead of rounding every gap on its own. Also returns the misfit."""
    x = np.array(starts) / step; h = x[:8]; ph = np.angle(np.mean(np.exp(2j * np.pi * h))) / (2 * np.pi); q = []; miss = 0
    for v in x:
        g = max(round(v - ph), q[-1] + 1 if q else -10 ** 9); e = v - ph - g; miss += e * e; ph += 0.25 * e; q.append(g)
    return [i - q[0] for i in q], miss / len(q)

def forgive(q, starts, step):
    """a short pause while the hand moves is not an extra step: take it out, but only in a part that clearly repeats bar after bar"""
    gaps = np.diff(starts) / step; score = lambda p: (np.bincount(np.array(p) % 8, minlength=8) ** 2).sum() / len(p) ** 2
    while len(q) >= 12:
        best = None
        for i, g in enumerate(gaps):
            for d in (-1, 1):
                if q[i + 1] - q[i] + d < 1 or abs(q[i + 1] - q[i] + d - g) > 1.5: continue
                p = q[:i + 1] + [x + d for x in q[i + 1:]]; v = score(p)
                if v >= 0.24 and v > score(q) * 1.12 and (not best or v > best[0]): best = (v, p)
        if not best: return q
        q = best[1]
    return q

def place_free(raw):
    """first part of a song: the tempo comes from the playing. -> bpm, [[step, length, key]]"""
    st = strikes(raw); starts = [s for s, _ in st]
    if len(starts) < 4: step = 0.15; q = [round((s - starts[0]) / step) for s in starts]
    else:
        u = sg.find_step(starts); step = min((15 / b for b in range(max(50, round(15 / u) - 6), round(15 / u) + 7)), key=lambda c: follow(starts, c)[1]); q = forgive(follow(starts, step)[0], starts, step)
    return round(15 / step), tidy([[g, max(1, round((e - s) / step)), k] for g, (s, ks) in zip(q, st) for e, k in ks])

def place_loop(raw, step, L):
    """a part played over the loop: undo the constant delay, keep the last full go. -> [[step, length, key]], which go"""
    st = strikes([n for n in raw if n[0] > -step]); ph = np.angle(np.mean([np.exp(2j * np.pi * s / step) for s, _ in st])) / (2 * np.pi)
    late = ph if ph >= -0.2 else ph + 1; goes = {}
    for s, ks in st:
        p, g = divmod(max(0, round(s / step - late)), L)
        goes.setdefault(p, []).extend([g, max(1, round((e - s) / step)), k] for e, k in ks)
    most = max(map(len, goes.values())); p = max(p for p, v in goes.items() if len(v) >= 0.6 * most)
    return tidy(goes[p], L), p + 1

def tidy(ns, L=None):
    out = []
    for n in sorted(ns):
        if not any(m[0] == n[0] and m[2] == n[2] for m in out): out.append(n)
    for a in out: a[1] = min([a[1]] + ([L - a[0]] if L else []) + [b[0] - a[0] for b in out if b[2] == a[2] and b[0] > a[0]])
    return out

def add(path, part, raw, step, L):
    """writes the part into the song file; -> what to say"""
    ns, go = (place_loop(raw, step, L) if L else (None, 1))
    bpm = None
    if not L: bpm, ns = place_free(raw)
    with tempfile.TemporaryDirectory() as d:
        sg.write(path, d + '/n.mmp', part, ns, bpm)
        os.makedirs(SONGS + '/backup', exist_ok=True); shutil.copy(path, SONGS + '/backup/before last take.mmp'); shutil.copy(d + '/n.mmp', path)
    return f'{len(ns)} notes added' + (f' (go {go})' if L and go > 1 else '')

def midi_inputs():
    """[(address, client name, port name, is hardware)] of everything that can send notes"""
    out = []; client = None
    for l in subprocess.run(['aconnect', '-i'], capture_output=True, text=True, env=dict(os.environ, LC_ALL='C')).stdout.splitlines():
        c = re.match(r"client (\d+): '(.*)' \[(.*)\]", l); p = re.match(r"\s+(\d+) '(.*)'", l)
        if c: client = c[1], c[2].rstrip(), 'card=' in c[3]
        elif p and client and client[0] != '0': out.append((f'{client[0]}:{p[1]}', client[1], p[2].rstrip(), client[2]))
    return out

def keyboard(want=None):
    """the input asked for (address or part of its name), else the first hardware one"""
    for i in midi_inputs():
        if (want == i[0] or want.lower() in f'{i[1]} {i[2]}'.lower()) if want else i[3]: return i

def new_song(midi=None):
    os.makedirs(SONGS, exist_ok=True); n = 1
    while os.path.exists(f'{SONGS}/tune {n}.mmp'): n += 1
    last = f'{SONGS}/tune {n - 1}.mmp'
    if n > 1 and not ET.parse(last).getroot().findall('.//note'): return last   # still empty: use it
    p = f'{SONGS}/tune {n}.mmp'; tree = ET.parse(HERE + '/starter.mpt'); k = keyboard(midi)
    if k:   # so that the keyboard also sounds in LMMS, on the LEAD row
        for t in tree.getroot().findall('song/trackcontainer/track'):
            if t.get('type') == '0' and 'lead' in t.get('name').lower(): t.find('instrumenttrack/midiport').attrib.update(readable='1', inports=f'{k[0]} {k[1]}:{k[2]}')
    open(p, 'w').write(sg.HEAD + ET.tostring(tree.getroot(), encoding='unicode') + '\n'); return p

# ---------- window ----------
class Loop(QIODevice):
    def __init__(self, lead, body): super().__init__(); self.a, self.b, self.p = lead, body, 0; self.open(QIODevice.OpenModeFlag.ReadOnly)
    def readData(self, n):
        n -= n % 4; out = b''
        while len(out) < n:
            q = self.p + len(out)
            out += self.a[q:q + n - len(out)] if q < len(self.a) else self.b[(q - len(self.a)) % len(self.b):][:n - len(out)]
        self.p += len(out); return out
    def writeData(self, d): return 0
    def bytesAvailable(self): return 1 << 20
    def isSequential(self): return True

class Recorder(QWidget):
    finished = pyqtSignal(object, object, object)   # callback, result, error
    def __init__(self, midi=None):
        super().__init__(); self.midi_want = midi
        self.song = None; self.state = 'busy'; self.raw = []; self.held = {}; self.sink = None; self.midi = None; self.buf = b''; self.seen = 0
        self.pool = ThreadPoolExecutor(1); self.finished.connect(lambda f, r, e: f(r, e))
        self.setWindowTitle('Duck Recorder'); self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint); self.setFixedWidth(430)
        v = QVBoxLayout(self); top = QHBoxLayout(); v.addLayout(top)
        self.name = QLabel(); self.name.setStyleSheet('font-weight:600'); self.fresh = QPushButton('New song'); top.addWidget(self.name, 1); top.addWidget(self.fresh)
        row = QHBoxLayout(); v.addLayout(row); self.parts = QButtonGroup(self)
        for i, (label, _) in enumerate(PARTS):
            b = QPushButton(label); b.setCheckable(True); b.setMinimumHeight(34); self.parts.addButton(b, i); row.addWidget(b)
        self.parts.button(0).setChecked(True); self.parts.idClicked.connect(lambda _: self.idle())
        self.big = QLabel(); self.big.setAlignment(Qt.AlignmentFlag.AlignCenter); self.big.setStyleSheet('font-size:34px;font-weight:700'); self.big.setMinimumHeight(64); v.addWidget(self.big)
        self.say = QLabel(); self.say.setAlignment(Qt.AlignmentFlag.AlignCenter); self.say.setWordWrap(True); self.say.setMinimumHeight(42); v.addWidget(self.say)
        row = QHBoxLayout(); v.addLayout(row); self.b = {}
        for k, label, f in (('start', '●  Start', self.start), ('pause', '❚❚  Pause', self.pause), ('discard', '✕  Discard', self.discard), ('done', '✓  Done', self.done)):
            b = QPushButton(label); b.setMinimumHeight(48); b.clicked.connect(f); row.addWidget(b); self.b[k] = b
        self.b['start'].setStyleSheet('QPushButton{font-weight:700} QPushButton:enabled{color:#e44}'); self.b['done'].setStyleSheet('font-weight:700')
        self.keys = QLabel(); self.keys.setAlignment(Qt.AlignmentFlag.AlignCenter); v.addWidget(self.keys)
        self.fresh.clicked.connect(self.new); self.tick = QTimer(self, interval=60, timeout=self.show_time); self.tick.start()
        self.look = QTimer(self, interval=2000, timeout=self.listen); self.look.start(); self.listen(); self.boot()

    def job(self, text, work, then):
        """slow things run beside the window, one at a time"""
        self.set('busy', '…', text)
        def run():
            try: r, e = work(), None
            except Exception as x: r, e = None, x
            self.finished.emit(then, r, e)
        self.pool.submit(run)
    def set(self, state, big=None, say=None):
        self.state = state
        if big is not None: self.big.setText(big)
        if say is not None: self.say.setText(say)
        on = {'idle': 'start', 'rec': 'pause discard done', 'pause': 'start discard done', 'closed': 'start'}.get(state, '')
        for k, b in self.b.items(): b.setEnabled(k in on)
        self.b['start'].setText('●  Resume' if state == 'pause' else 'Open LMMS' if state == 'closed' else '●  Start')
        for b in self.parts.buttons() + [self.fresh]: b.setEnabled(state == 'idle')
        self.name.setText(os.path.basename(self.song)[:-4] if self.song else 'no song')
    @property
    def part(self): return PARTS[self.parts.checkedId()][1]
    def idle(self, note=''):
        _, L, mine = info(self.song, self.part); label = PARTS[self.parts.checkedId()][0]
        t = f'{label}: ' + ('8 clicks, then the song loops. Play over it.' if L else 'press Start and play. Your speed sets the tempo.')
        if mine: t += ' This replaces the one you have.'
        self.set('idle', note or 'Ready', t)

    # LMMS
    def boot(self):
        def work():
            if lm.running():
                now = lm.wait(lm.current, 3)
                if not now: raise lm.Trouble('Save and close the LMMS window that is open, then press Open LMMS. Only needed this once.')
                p = f'{SONGS}/{now}.mmp'
                if os.path.exists(p) and not self.song: return p
                if not self.song: return self.swap(new_song(self.midi_want))
                return self.song if now == os.path.basename(self.song)[:-4] else self.swap(self.song)
            p = self.song or new_song(self.midi_want); lm.start(p); return p
        def then(p, e):
            if e: return self.set('closed', 'LMMS', str(e))
            self.song = p; self.idle()
        self.job('Opening LMMS', work, then)
    def ours(self):
        """LMMS is open, shows this song, and its changes are saved"""
        if not lm.running(): lm.start(self.song); return
        now = lm.wait(lm.current, 3); want = os.path.basename(self.song)[:-4]
        if now != want:
            if not now or not os.path.exists(f'{SONGS}/{now}.mmp'): raise lm.Trouble(f'LMMS shows "{now}", not "{want}". Open "{want}" there again, or press New song.')
            self.song = f'{SONGS}/{now}.mmp'   # another song was opened in LMMS: go with it
        lm.stop()
        if lm.modified(): lm.save()
    def swap(self, path):
        lm.stop()
        if lm.modified(): lm.save()
        lm.open_song(path); return path
    def new(self):
        def then(p, e):
            if e: return self.idle_after(e)
            self.song = p; self.parts.button(0).setChecked(True); self.idle('New song')
        def work():
            p = new_song(self.midi_want)
            if lm.running(): return self.swap(p)
            lm.start(p); return p
        self.job('Saving this song and starting a new one', work, then)
    def idle_after(self, e): self.idle('Hm'); self.say.setText(str(e))

    # keyboard
    def listen(self):
        k = keyboard(self.midi_want)
        if self.midi and self.midi.poll() is None and k and k[0] == self.port: return
        if self.midi: self.midi.kill(); self.midi.wait(); self.note.setEnabled(False); self.midi = None
        if not k: self.keys.setText('⚠ Keyboard not found: is it on and plugged in?'); return
        self.port = k[0]; self.midi = subprocess.Popen(['stdbuf', '-oL', 'aseqdump', '-p', k[0]], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        self.note = QSocketNotifier(self.midi.stdout.fileno(), QSocketNotifier.Type.Read, self); self.note.activated.connect(self.hear); self.keys.setText(f'{k[1]} connected')
    def hear(self):
        now = time.monotonic(); got = os.read(self.midi.stdout.fileno(), 65536)
        if not got: self.note.setEnabled(False); return
        self.buf += got; *ls, self.buf = self.buf.split(b'\n')
        for l in ls:
            m = re.search(r'Note (on|off)\D+\d+, note (\d+)(?:, velocity (\d+))?', l.decode(errors='replace'))
            if not m: continue
            k, vel = int(m[2]), int(m[3] or 0); down = m[1] == 'on' and vel > 0
            if down: self.keys.setText('♪ ' + sg.name(k))
            if self.state != 'rec': continue
            t = now - self.zero
            if k in self.held: s, sv = self.held.pop(k); self.raw.append([s, t, k, sv])
            if down: self.held[k] = (t, vel); self.seen += 1

    # buttons
    def start(self):
        if self.state == 'closed': return self.boot()
        if self.state == 'pause':
            self.zero += time.monotonic() - self.stopped
            if self.sink: self.sink.resume()
            return self.set('rec', say='Recording')
        part = self.part
        def work():
            self.ours(); step, L, _ = info(self.song, part)
            return step, L, backing(self.song, part, L, step) if L else None
        def then(r, e):
            if e: return self.idle_after(e)
            self.step, self.L, sound = r; self.raw = []; self.held = {}; self.seen = 0; self.exact = not sound; self.zero = time.monotonic()
            if sound:
                f = QAudioFormat(); f.setSampleRate(RATE); f.setChannelCount(2); f.setSampleFormat(QAudioFormat.SampleFormat.Int16)
                self.src = Loop(*sound); self.sink = QAudioSink(QMediaDevices.defaultAudioOutput(), f, self); self.sink.setBufferSize(RATE * 4 // 12)
                self.sink.start(self.src); self.zero = time.monotonic() + IN * self.step
            self.set('rec', say='Recording. Press Done when you are happy.' if sound else 'Recording. Take your time, it counts from your first key.')
        self.job('Getting the song ready', work, then)
    def pause(self):
        self.stopped = time.monotonic(); self.lift(self.stopped)
        if self.sink: self.sink.suspend()
        self.set('pause', say='Paused')
    def lift(self, now):
        self.raw += [[s, now - self.zero, k, v] for k, (s, v) in self.held.items()]; self.held = {}
    def hush(self):
        if self.sink: self.sink.stop(); self.sink.deleteLater(); self.sink = None
    def discard(self): self.hush(); self.raw = []; self.held = {}; self.idle('Discarded')
    def done(self):
        if self.state == 'rec': self.lift(time.monotonic())
        self.hush(); raw, part, step, L = sorted(self.raw), self.part, self.step, self.L
        if not [n for n in raw if not L or n[0] > -step]: return self.idle('No notes yet')
        def work():
            os.makedirs(SONGS + '/takes', exist_ok=True)
            json.dump({'part': part, 'step': step, 'steps_in_song': L, 'notes': raw}, open(f'{SONGS}/takes/{os.path.basename(self.song)[:-4]} - {part} {time.strftime("%m-%d %H.%M.%S")}.json', 'w'))
            self.ours(); msg = add(self.song, part, raw, step, L); lm.open_song(self.song); return msg
        def then(msg, e):
            if e: self.idle('Take kept'); return self.say.setText(f'The take is safe in takes/, but it did not get into LMMS: {e}')
            i = self.parts.checkedId(); self.idle('In LMMS ✓'); self.say.setText(f'{msg}. Press space in LMMS to hear it.')
        self.job('Putting it into LMMS', work, then)
    def show_time(self):
        if self.state != 'rec': return
        t = time.monotonic() - self.zero
        if self.L and t < 0: self.big.setText(str(max(1, math.ceil(-t / self.step / 2)))); return
        if not self.L: self.big.setText(f'● {self.seen} notes' if self.seen else '● play'); return
        g = int(t / self.step); self.big.setText(f'● bar {g % self.L // 8 + 1} of {self.L // 8}'); self.say.setText(f'Go {g // self.L + 1}. {self.seen} notes so far. Press Done when you are happy.')
    def closeEvent(self, e):
        self.hush()
        if self.midi: self.midi.kill(); self.midi.wait()
        self.pool.shutdown(wait=False); e.accept()

if __name__ == '__main__':
    p = argparse.ArgumentParser(description='Play a MIDI keyboard into LMMS.')
    p.add_argument('--songs', default=SONGS, help='folder for your songs (default: ~/Music/duck-recorder)')
    p.add_argument('--midi', help='MIDI input, by name or address as shown by aconnect -i (default: the first hardware one)')
    a, qt = p.parse_known_args(); SONGS = os.path.abspath(os.path.expanduser(a.songs))
    q = QApplication(sys.argv[:1] + qt); q.setApplicationName('Duck Recorder'); q.setDesktopFileName('duck-recorder'); w = Recorder(a.midi); w.show(); sys.exit(q.exec())
