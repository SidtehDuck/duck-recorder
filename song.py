"""Note names, tempo guessing and writing notes into an LMMS project."""
import xml.etree.ElementTree as ET
import numpy as np

NAMES = 'C C# D D# E F F# G G# A A# B'.split()
name = lambda m: f'{NAMES[m % 12]}{m // 12 - 1}'
HEAD = '<?xml version="1.0"?>\n<!DOCTYPE lmms-project>\n'

def find_step(starts):
    """seconds per grid step: the longest unit that fits the gaps between notes, halved down to step size"""
    gaps = np.diff(starts); gaps = gaps[gaps > 0.06]
    if len(gaps) < 3: return 15 / 139
    c = np.arange(0.09, 1.0, 0.0005)
    r = gaps[:, None] / c; cost = np.abs(r - np.maximum(np.round(r), 1)).mean(0)   # in units
    u = float(c[np.flatnonzero(cost <= max(cost.min() + 0.02, 0.07))[-1]])
    near = np.abs(c - u) < u * 0.06; u = float(c[near][cost[near].argmin()])   # centre of that dip
    while u > 0.22: u /= 2
    return u

def write(src, out, voice, notes, bpm=None):
    """copy of the song src with the row whose name contains voice replaced by notes [[step, length, midi]]"""
    raw = open(src, 'rb').read()
    if raw.lstrip()[:1] != b'<': import zlib; raw = zlib.decompress(raw[4:])
    root = ET.fromstring(raw); head = root.find('head')
    if bpm: head.set('bpm', str(bpm))
    bar = int(head.get('timesig_numerator')) * 192 // int(head.get('timesig_denominator'))
    t = next((t for t in root.findall('song/trackcontainer/track') if t.get('type') == '0' and voice in t.get('name').lower()), None)
    if t is None: raise ValueError(f'this song has no {voice} row')
    for q in t.findall('pattern'): t.remove(q)
    end = -(-max(s + l for s, l, _ in notes) * 12 // bar) * bar
    q = ET.SubElement(t, 'pattern', steps='16', muted='0', type='1', name=voice.upper(), pos='0', len=str(end))
    for s, l, k in notes: ET.SubElement(q, 'note', pan='0', key=str(k - 12), vol='100', pos=str(s * 12), len=str(l * 12))
    tl = root.find('song/timeline')
    if tl is not None: tl.set('lp1pos', str(max(end, int(tl.get('lp1pos')))))
    open(out, 'w').write(HEAD + ET.tostring(root, encoding='unicode') + '\n')
