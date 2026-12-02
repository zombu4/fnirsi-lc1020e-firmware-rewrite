#!/usr/bin/env python3
"""ocal_run.py - host collector of the own calibration area (the calibration run: lock cells, autoranged
resistor readings, neighbour, bridge and terminal readings): drives the LC1020E over USB with tools/lc1020e.py and writes the RUNFILE
that tools/ocal_fit.py reads, then fits it once and prints per frequency whether GAIN would be written.

Usage:
    python3 -I tools/ocal_run.py OUTDIR --resistor NAME=OHMS [--resistor NAME=OHMS ...]
                                 [--uncertainty U] [--note TEXT] [--port PORT] [--where NAME=TEXT ...]

    OUTDIR       created when absent; one directory per meter (a file LC1020E-<other UID>-* refuses)
    --resistor   at least once, in the order the run takes the parts; NAME unique, not short / open
    --uncertainty  relative 1-sigma of every resistor value (default 0.001)
    --note       META note, at most 28 ASCII characters (default "ocal_run <stamp>")
    --port       serial port (default: the first LC1020E found)
    --where      where the resistor NAME is taken, shown in its prompt (e.g. two binding posts)

    The owner's run: --resistor r100=99.986 --resistor r1k=1000.0 --resistor r10k=9997.9
                     --resistor r100k=99988 (DMMCheck Plus ZLM20: the four resistors in series on
                     binding posts, each between two neighbouring posts; --where names the posts)

Exit status: 0 complete run, RUNFILE written and the restore clean; 1 refused, aborted, interrupted
or a restore step failed (the backups and the raw log are kept; an aborted run writes no RUNFILE);
2 usage.

Run (the parts are swapped by hand; the collector prompts and waits for Enter, only while released):
  check      INFO protocol 1, capability bits 26 (OCAL), 21 (direct changes), 22 (frequency index 5);
             STATE screen 1, no hold, no calibration running, no power-off; the frequency, level and
             bias found are in the LCR_TABLES lists 2 / 3 / 4 (else they could not be restored)
  backup     LC1020E-<UID>-<stamp>.settings (copies A, B: CAL_READ) and .ocal (slots 0, 1: OCAL_READ),
             opened with mode 'x', before any LCR_SET or OCAL_LOCK
  prepare    release (FF FF FF), LCR_SET bias 0, speed, range AUTO
  normal     per resistor, per frequency, per level: release, LCR_SET frequency and level, the next
             window as the autoranged reading, then OCAL_LOCK of each neighbour cell (one code
             changed: c8 -1/+1, c5 -1/+1/-2/+2, c6 -1/+1/-2/+2) unless the skip rule rules it out
  bridges    per resistor again (newest first, the others re-inserted): at every level, OCAL_LOCK of
             every cell its neighbouring resistors (next value down and up) kept at that frequency;
             the first point of each insertion checks the part (autoranged |Z_nom| within 0.2
             relative of the normal pass)
  terminals  short (insertion 0), open, short (insertion 1): autoranged reading, then n_terminal
             windows locked at the autoranged cell or the nearest cell the resistors kept
  restore    in `finally`, SIGINT blocked: release, LCR_SET frequency, level, bias, speed, range to
             the values found (status 4 retried), STATE compared; every failed step is reported
  fit        ocal_fit.fit_run on the RUNFILE: per frequency "GAIN would be written" or the cells /
             checks that block it

Files in OUTDIR (stamp %Y%m%d-%H%M%S): LC1020E-<UID>-<stamp>.settings, .ocal, -raw.jsonl (every
OCAL_RAW / OCAL_LOCK answer whose 64 bytes differ from the previous one, every MEASURE answer, one
decision line per judged or skipped record or cell; raw bytes as hex), -run.json (the RUNFILE, only
after a complete run that ocal_fit.parse_run accepts).

The core (Collector) uses no input(), no time and no serial port: the meter, the clock, the prompt and
the log are passed in, so tests/test_ocal_run.py runs it on the emulator. Python 3 standard library
plus tools/lc1020e.py (pyserial only for a real meter) and tools/ocal_fit.py.

Since revision 8 (OWN_CAL_DESIGN revision 8 with 8a / 8b / 8c) the command line runs the sweep run
(SweepCollector); the run above needs --visits:
    python3 -I tools/ocal_run.py OUTDIR --resistor NAME=OHMS ... --coverage NAME=OHMS ... [--sum NAME=A+B ...]
                                 [--capacitor NAME=FARAD] [--where NAME=TEXT ...] [--approved-hours H]
                                 [--resume STATE [--remeasure REPORT.json]] [--port PORT] [--note TEXT]
    --resistor   the anchors (references, --uncertainty); --coverage the 1 ohm, 10 ohm, 1 Mohm, 10 Mohm
                 parts (required, R8c.1 item 6) and a 0.1 ohm one when there is one; --sum a series sum
                 of two parts (held out, G6); --capacitor report only (D26)
    --approved-hours  D31's approval (default 78); --resume continues a stopped run from its state file;
                 --remeasure (with --resume) collects the fit report's re-measure lists (R8b.4)
  Order (R8.3 [8c S14]): the anchor nearest 1 kohm, 1 ohm, 10 ohm (0.1 ohm), the other anchors, 1 Mohm,
  10 Mohm, the sums, the capacitor, short, open, short. Per single part: the part check (|Z| against the
  value: 2 % anchors and sums, 20 % coverage parts and the capacitor [J]), H1 (100R, 10R, 1R: 60 windows
  at 1.1 V, R8c.9 item 4), the autoranged record at every fi, then per fi and bias (0, then 0.5 V with
  STEADY): 4 sweeps (up, down, up, down) of the pairs (pair_c8s) over LADDER, every cell of step_cells
  read at 2 or more drives, w windows per lock (3, raised by the noise re-check), the clip stop on the
  up sweeps, after each sweep the targeted steps and the I0 bisection assigned to the part's pairs;
  after the first up sweep at bias 0 the noise re-check (n0, kappa^2, ocal_fit.planner_check). Sums:
  every fi, one up sweep; the capacitor at 1 kHz. Terminals as the run above (Collector._terminal).
  After each part `<base>-ins<NN>.json` (mode x) and `<base>-state.json` (os.replace); after the third
  part the time check (D32). Resume (R8c.7): resume_check (INFO, OCAL_INFO and the files only), the
  warm-up and link check on the 1K, then the next part. The final RUNFILE ("format": "ocal8", read by
  ocal_fit.fit_run8) merges the insertion files.
"""

import argparse
import contextlib
import hashlib
import json
import math
import os
import re
import signal
import struct
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))   # under -I the script's directory is not on the path
import lc1020e  # noqa: E402
import ocal_fit  # noqa: E402

C = lc1020e.C
FREQ_HZ = (100, 120, 1000, 10000, 100000, 60)      # LCR_SET frequency index = ocal_fit fi (ctl.s 2269-2280)
ALLOWED = frozenset(C[k] for k in ('INFO', 'STATE', 'LCR_TABLES', 'LCR_SET', 'MEASURE', 'OCAL_INFO',
                                   'OCAL_READ', 'OCAL_LOCK', 'OCAL_RAW', 'OCAL_LEVEL', 'CAL_READ'))
RELEASE = b'\xff\xff\xff'
OVL_Z = 0x501502F9          # |Z| 1e10 as float32 bits: the overload / no-reading set (meas.s meas_pub_ovl)
MEAS_LOCK = 0x04            # MEASURE byte 65 bit 2: OCAL_LOCK holds the codes (ocal.s ocal_meas_flags)
S_BUSY = 4
MASK32 = 0xFFFFFFFF
FLOOR = 1.0 / 12.0          # variance of a 1-count quantiser (meas.s 1281)
AMP_SAT = 2047.5            # peak amplitude that reaches code 0 / 4095 around the midpoint 2048
SETTINGS = {'frequency': 2, 'level': 3, 'bias': 4, 'range': 5, 'speed': 6}


class Refused(Exception):
    """check(): the run is not started and nothing was changed."""


class Aborted(Exception):
    """The run stopped before its end (the restore has run)."""


class NotAllowed(RuntimeError):
    """A command outside the collector's whitelist; raised before anything is sent."""


# ---------------------------------------------------------------------------------------------
# small helpers (each testable alone)
# ---------------------------------------------------------------------------------------------

def f32bits(x):
    """float32 bits of x (x a float that came from a float32)."""
    return struct.unpack('<I', struct.pack('<f', x))[0]


def after(w, ref):
    """True when the u32 window number w lies after ref: (w - ref) mod 2^32 in 1..0x7FFFFFFF."""
    return 1 <= ((w - ref) & MASK32) <= 0x7FFFFFFF


def sigma2(s2, n):
    """RUNFILE noise variance of one quadrature component of the window's amplitude from OCAL_RAW's
    per-sample residual variance s2 of the last acquisition and the window's N:
    max(s2, 1/12) / (64 N)."""
    return max(s2, FLOOR) / (64.0 * n)


def cell_of(rec):
    """(c8, c6, c5) of a record."""
    return (rec.c8, rec.c6, rec.c5)


def neighbours(cell):
    """The single-code neighbours of (c8, c6, c5) in the order c8 -1, +1, c5 -1, +1, -2, +2,
    c6 -1, +1, -2, +2; codes outside c8 0..3, c5 / c6 0..7 left out."""
    c8, c6, c5 = cell
    out = []
    for d8, d6, d5 in ((-1, 0, 0), (1, 0, 0), (0, 0, -1), (0, 0, 1), (0, 0, -2), (0, 0, 2),
                       (0, -1, 0), (0, 1, 0), (0, -2, 0), (0, 2, 0)):
        n = (c8 + d8, c6 + d6, c5 + d5)
        if 0 <= n[0] <= 3 and 0 <= n[1] <= 7 and 0 <= n[2] <= 7:
            out.append(n)
    return out


def predict(auto, cell):
    """(A_V, A_I) at cell for the part of the autoranged record auto, by the nominal code ratios of
    K (x 2 per c5 / c6 code, x 10 per c8 code: tables 0x0802AEE4 / 0x0802AEEC)."""
    c8, c6, c5 = cell
    return (auto.a_v * 2.0 ** (c5 - auto.c5),
            auto.a_i * 2.0 ** (c6 - auto.c6) * 10.0 ** (c8 - auto.c8))


def skip_reason(pred, keep_min, margin):
    """Text when the predicted amplitudes rule a locked cell out by more than `margin` (below
    keep_min / margin, or above the saturation amplitude x margin), else None. With margin 1.4 this
    holds c8 - 1 always (A_I <= 2047.5 / 10 < 300 / 1.4) and c8 + 1, c5 + 2, c6 + 2 whenever the
    autoranged p-p is at least 1500."""
    out = []
    for name, a in zip(('A_V', 'A_I'), pred):
        if a < keep_min / margin:
            out.append('%s %.0f below %.0f' % (name, a, keep_min / margin))
        elif a > AMP_SAT * margin:
            out.append('%s %.0f saturates (above %.0f)' % (name, a, AMP_SAT * margin))
    return 'skipped by rule: predicted ' + ', '.join(out) if out else None


def terminal_cell(auto_cell, kept):
    """The cell a terminal part is locked at: the autoranged one when the resistors kept it, else the
    kept cell with the least (|dc8|, |dc5| + |dc6|, |dc5|, c8, c6, c5); None when kept is empty."""
    if not kept:
        return None
    if auto_cell in kept:
        return auto_cell
    a8, a6, a5 = auto_cell
    return min(kept, key=lambda c: (abs(c[0] - a8), abs(c[2] - a5) + abs(c[1] - a6), abs(c[2] - a5),
                                    c[0], c[1], c[2]))


def judge(rec, rule, fi, level_bits, bias_bits, codes=None, zero_ok=False, keep_min=300.0):
    """'kept' or 'rejected: ...' for a record. rule: 'auto' (resistor autoranged), 'auto-terminal',
    'neighbour', 'bridge', 'terminal' (locked short / open). codes: the locked cell (c8, c6, c5) or
    None (autoranged). zero_ok: Z_nom 0 allowed (the short)."""
    why = []
    if rec.frequency != FREQ_HZ[fi]:
        why.append('frequency %d' % rec.frequency)
    if f32bits(rec.level) != level_bits:
        why.append('level %r' % rec.level)
    if f32bits(rec.bias) != bias_bits:
        why.append('bias %r' % rec.bias)
    if codes is not None and cell_of(rec) != tuple(codes):
        why.append('codes %r' % (cell_of(rec),))
    if rec.n < 3:
        why.append('N %d' % rec.n)
    vals = (rec.z_re, rec.z_im, rec.a_v, rec.a_i, rec.sig2_v, rec.sig2_i)
    if not all(math.isfinite(v) for v in vals):
        why.append('a value is not finite')
    else:
        if not (rec.a_v > 0 and rec.a_i > 0):
            why.append('amplitude 0')
        if not zero_ok and rec.z_re == 0 and rec.z_im == 0:
            why.append('Z_nom 0')
    if rec.flags:
        why.append('flags %d' % rec.flags)
    if rule in ('auto', 'neighbour', 'bridge') and rec.klass != 1:
        why.append('class %d' % rec.klass)
    if rule in ('neighbour', 'bridge') and math.isfinite(rec.a_v) and math.isfinite(rec.a_i) \
            and (rec.a_v < keep_min or rec.a_i < keep_min):
        why.append('A_V %.1f / A_I %.1f below %g' % (rec.a_v, rec.a_i, keep_min))
    return 'rejected: ' + '; '.join(why) if why else 'kept'


def entry(rec, fi, li, part, auto, bridge=False):
    """The RUNFILE window of a kept record (field mapping)."""
    d = {'fi': fi, 'level': li, 'c5': rec.c5, 'c6': rec.c6, 'c8': rec.c8,
         'znom_re': rec.z_re, 'znom_im': rec.z_im, 'a_v': rec.a_v, 'a_i': rec.a_i,
         'sigma2_v': sigma2(rec.sig2_v, rec.n), 'sigma2_i': sigma2(rec.sig2_i, rec.n),
         'autoranged': bool(auto), 'target': part.name, 'window': rec.window, 'n': rec.n, 'class': rec.klass}
    if part.kind != 'resistor':
        d['insertion'] = part.insertion
    if bridge:
        d['bridge'] = True
    return d


def _jf(x):
    return x if not isinstance(x, float) or math.isfinite(x) else None


def rec_fields(rec):
    """The decoded OcalRaw fields, JSON-safe (non-finite floats as None)."""
    return {'window': rec.window, 'c5': rec.c5, 'c6': rec.c6, 'c8': rec.c8, 'lock': rec.lock,
            'frequency': rec.frequency, 'level': _jf(rec.level), 'bias': _jf(rec.bias), 'n': rec.n,
            'class': rec.klass, 'ref_i': rec.ref_i, 'flags': rec.flags, 'z_re': _jf(rec.z_re), 'z_im': _jf(rec.z_im),
            'a_v': _jf(rec.a_v), 'a_i': _jf(rec.a_i), 'sig2_v': _jf(rec.sig2_v), 'sig2_i': _jf(rec.sig2_i),
            'adc1': list(rec.adc1), 'adc2': list(rec.adc2), 'tamp': _jf(rec.tamp)}


def fit_report(run):
    """ocal_fit.fit_run on a RUNFILE dict: (lines, {fi: {'ok', 'reasons', 'bad_cells'}}) per frequency
    index 0..5 (a frequency without windows gets masks 0)."""
    rf = ocal_fit.fit_run(run)
    lines, out = [], {}
    for fi in range(6):
        ff = rf.fits.get(fi)
        if ff is None:
            out[fi] = {'ok': False, 'reasons': ['no windows'], 'bad_cells': []}
            lines.append('fi %d (%d Hz): no windows, masks 0' % (fi, FREQ_HZ[fi]))
            continue
        out[fi] = {'ok': ff.ok, 'reasons': list(ff.reasons), 'bad_cells': [dict(c) for c in ff.bad_cells]}
        if ff.ok:
            lines.append('fi %d (%d Hz): GAIN would be written (%d resistor windows)' % (fi, FREQ_HZ[fi], ff.nwin))
        else:
            lines.append('fi %d (%d Hz): masks 0, blocked by:' % (fi, FREQ_HZ[fi]))
            lines += ['    ' + r for r in ff.reasons]
    return lines, out


# ---------------------------------------------------------------------------------------------
# plan
# ---------------------------------------------------------------------------------------------

class Part(object):
    """A part in the terminals: kind 'resistor' (value ohm), 'short' or 'open' (insertion 0 / 1)."""

    def __init__(self, name, kind, value=None, insertion=0):
        self.name, self.kind, self.value, self.insertion = name, kind, value, insertion

    def label(self):
        if self.kind == 'resistor':
            return '%s (%g ohm)' % (self.name, self.value)
        return '%s%s' % ('short bar' if self.kind == 'short' else 'open terminals',
                         ' (insertion %d)' % self.insertion if self.kind == 'short' else '')


def default_parts(resistors):
    """The resistors as given ([(name, ohms)]), then short (insertion 0), open, short (insertion 1)."""
    return ([Part(n, 'resistor', v) for n, v in resistors] +
            [Part('short', 'short', insertion=0), Part('open', 'open'), Part('short', 'short', insertion=1)])


class Plan(object):
    """What the run does. Times in seconds of the clock passed to the Collector."""

    def __init__(self, parts, fis=(0, 1, 2, 3, 4, 5), levels=(0, 1, 2), speed=0, uncertainty=0.001,
                 bridges=True, n_terminal=8, keep_min=300.0, margin=1.4, poll=0.1, every_measure=5,
                 t_auto=10.0, t_cell=3.0, t_term=3.0, max_term=16, keepalive=5.0, set_tries=3,
                 set_wait=0.5, check_tol=0.2):
        self.parts, self.fis, self.levels, self.speed = list(parts), tuple(fis), tuple(levels), speed
        self.uncertainty, self.bridges, self.n_terminal = uncertainty, bridges, n_terminal
        self.keep_min, self.margin, self.poll, self.every_measure = keep_min, margin, poll, every_measure
        self.t_auto, self.t_cell, self.t_term, self.max_term = t_auto, t_cell, t_term, max_term
        self.keepalive, self.set_tries, self.set_wait, self.check_tol = keepalive, set_tries, set_wait, check_tol
        res = [p for p in self.parts if p.kind == 'resistor']
        names = [p.name for p in res]
        if not res or len(set(names)) != len(names) or any(n in ('short', 'open') or not n for n in names):
            raise ValueError('at least one resistor, names unique, not empty, not short / open')
        if not all(isinstance(p.value, (int, float)) and math.isfinite(p.value) and p.value > 0 for p in res):
            raise ValueError('resistor values finite > 0')
        if any(p.kind not in ('resistor', 'short', 'open') for p in self.parts):
            raise ValueError('part kinds resistor / short / open')
        if any(p.kind != 'resistor' and (p.name != p.kind or p.insertion not in (0, 1)) for p in self.parts):
            raise ValueError('a short / open part is named short / open, insertion 0 or 1')
        if not (math.isfinite(uncertainty) and uncertainty > 0):
            raise ValueError('uncertainty finite > 0')
        if not self.fis or not set(self.fis) <= set(range(6)) or not self.levels or not set(self.levels) <= {0, 1, 2}:
            raise ValueError('fi 0..5, levels 0..2')
        if speed not in (0, 1, 2):
            raise ValueError('speed 0..2')

    def resistors(self):
        return [p for p in self.parts if p.kind == 'resistor']

    def terminals(self):
        return [p for p in self.parts if p.kind != 'resistor']

    def as_dict(self):
        d = {k: v for k, v in vars(self).items() if k != 'parts'}
        d['fis'], d['levels'] = list(self.fis), list(self.levels)
        d['parts'] = [{'name': p.name, 'kind': p.kind, 'value': p.value, 'insertion': p.insertion}
                      for p in self.parts]
        return d


# ---------------------------------------------------------------------------------------------
# the collector
# ---------------------------------------------------------------------------------------------

class Collector(object):
    """meter: an lc1020e.Meter (or a subclass); clock: now() / sleep(s); prompt(part, again): asks
    for the part (may raise KeyboardInterrupt); log: write(dict); shield: a context manager that
    blocks SIGINT for the restore (default none)."""

    def __init__(self, meter, clock, prompt, log, plan, note='', unix_time=0, shield=None):
        self.m, self.clock, self.prompt, self.log, self.plan = meter, clock, prompt, log, plan
        self.note, self.unix_time = note, unix_time
        self.shield = shield or contextlib.nullcontext
        self._request = meter.request
        meter.request = self._guarded            # every request of the core and of Meter's methods
        self.locked = False
        self.restoring = False
        self.t_keep = None
        self.last_hex = None
        self.found = None
        self.ctx = {}
        self.windows = []
        self.autos = {}                          # (name, fi, li) -> autoranged OcalRaw
        self.kept = {}                           # (name, fi) -> set of kept cells (normal pass)
        self.kept_lv = {}                        # (name, fi, li) -> set of kept cells (both passes)
        self.kept_all = {}                       # fi -> set of kept resistor cells (normal and bridges)
        self.points = []
        self.dropped_fi = set()
        self.short_points = []
        self.terminal_cells = []
        self.skipped = []
        self.abort = None
        self.restore_failures = []
        self.backups = []

    # -- transport ------------------------------------------------------------------------------
    def _guarded(self, cmd, payload=b'', timeout=None, on_frame=None):
        if cmd not in ALLOWED:
            raise NotAllowed('command 0x%02X is not one the collector sends' % cmd)
        now = self.clock.now()
        if self.locked and not self.restoring and self.t_keep is not None and now - self.t_keep > self.plan.keepalive:
            raise Aborted('keep-alive: %.2f s since the last OCAL_LOCK / OCAL_RAW while locked (limit %g s)'
                          % (now - self.t_keep, self.plan.keepalive))
        if cmd in (C['OCAL_LOCK'], C['OCAL_RAW'], C['OCAL_LEVEL']):     # each renews the lock timeout
            self.t_keep = now
        return self._request(cmd, payload, timeout=timeout, on_frame=on_frame)

    def _log(self, **d):
        d['t'] = round(self.clock.now(), 4)
        d.update(self.ctx)
        self.log.write(d)

    def _rec(self, cmd, d):
        rec = lc1020e.OcalRaw.parse(d)
        hx = bytes(d[:64]).hex()
        if hx != self.last_hex:
            self._log(cmd=cmd, lockstate=self.locked, hex=hx, **{'rec': rec_fields(rec)})
            self.last_hex = hx
        return rec, hx

    def _raw(self):
        st, d = self.m.request(C['OCAL_RAW'])
        if st:
            raise Aborted('OCAL_RAW: status %d' % st)
        return self._rec('OCAL_RAW', d)

    def _measure(self):
        """One MEASURE: (result number, |Z| bits); aborts when byte 65 bit 2 disagrees with the lock
        the collector holds."""
        st, d = self.m.request(C['MEASURE'])
        if st:
            raise Aborted('MEASURE: status %d' % st)
        if len(d) < 66:
            raise Aborted('MEASURE record of %d bytes, 66 expected (capability bit 26)' % len(d))
        res, zb, oc = struct.unpack_from('<I', d, 0)[0], struct.unpack_from('<I', d, 41)[0], d[65]
        self._log(cmd='MEASURE', hex=bytes(d).hex(), result=res, z_bits=zb, ocal=oc)
        if bool(oc & MEAS_LOCK) != self.locked:
            raise Aborted('lock lost (MEASURE byte 65 bit 2 clear while locked)' if self.locked else
                          'a lock the collector did not set (MEASURE byte 65 bit 2 set while released)')
        return res, zb

    def _lock(self, cell):
        self._measure()                          # the live lock bit before every OCAL_LOCK
        c8, c6, c5 = cell
        st, d = self.m.request(C['OCAL_LOCK'], bytes((c5, c6, c8)))
        if st:
            raise Aborted('OCAL_LOCK c5 %d c6 %d c8 %d: status %d (%s)'
                          % (c5, c6, c8, st, lc1020e.STATUS_NAME.get(st, '?')))
        self.locked = True
        return self._rec('OCAL_LOCK', d)[0]

    def _release(self, check=True):
        if check and self.locked:
            self._measure()
        st, d = self.m.request(C['OCAL_LOCK'], RELEASE)
        if st:
            raise Aborted('OCAL_LOCK release: status %d' % st)
        self.locked = False
        return self._rec('OCAL_LOCK', d)[0]

    def _set(self, name, index):
        st, d = self.m.request(C['LCR_SET'], bytes((SETTINGS[name], index)))
        self._log(cmd='LCR_SET', setting=name, index=index, status=st)
        if st:
            raise Aborted('LCR_SET %s %d: status %d (%s)' % (name, index, st, lc1020e.STATUS_NAME.get(st, '?')))

    def _set_retry(self, name, index):
        """LCR_SET for the restore: status 4 (a key held) retried, at most plan.set_tries times."""
        for k in range(self.plan.set_tries):
            st, d = self.m.request(C['LCR_SET'], bytes((SETTINGS[name], index)))
            self._log(cmd='LCR_SET', setting=name, index=index, status=st, attempt=k + 1)
            if st == 0:
                return
            if st != S_BUSY:
                raise Aborted('status %d (%s)' % (st, lc1020e.STATUS_NAME.get(st, '?')))
            self.clock.sleep(self.plan.set_wait)
        raise Aborted('status 4 (busy) %d times' % self.plan.set_tries)

    def _state(self):
        st, d = self.m.request(C['STATE'])
        if st:
            raise Aborted('STATE: status %d' % st)
        s = lc1020e.State.parse(d)
        self._log(cmd='STATE', hex=bytes(d[:32]).hex())
        return s

    # -- check and backup -----------------------------------------------------------------------
    def check(self, outdir):
        """The refusals before a run (nothing sent but reads). Returns (Info, State); raises Refused."""
        info = self.m.info()                     # first: the direct-command times need the capability word
        if info.protocol != 1:
            raise Refused('protocol version %d, 1 expected' % info.protocol)
        for bit, what in ((lc1020e.CAP_OCAL, 'own calibration area'), (lc1020e.CAP_DIRECT, 'direct changes'),
                          (22, 'frequency index 5 (60 Hz)')):
            if not info.has(bit):
                raise Refused('capability bit %d (%s) clear: firmware %s' % (bit, what, info.firmware))
        st = self._state()
        if st.screen != 1:
            raise Refused('screen %d: the measure screen (1) is needed (OCAL_LOCK, PROTOCOL.md 5.7)' % st.screen)
        for flag in ('calibration running', 'power off requested', 'powered-off mode', 'hold'):
            if st.flag(flag):
                raise Refused('STATE flag "%s" is set' % flag)
        lists = {}
        for name, lid in (('frequency', 2), ('level', 3), ('bias', 4)):
            lists[name] = self.m.lcr_tables(lid).entries
        freqs = [v for v, _ in lists['frequency']]
        if tuple(freqs) != FREQ_HZ:
            raise Refused('frequency list %r, %r expected (ocal_fit fi order)' % (freqs, FREQ_HZ))
        lbits = [f32bits(v) for v, _ in lists['level']]
        bbits = [f32bits(v) for v, _ in lists['bias']]
        if max(self.plan.levels) >= len(lbits) or len(bbits) < 1 or bbits[0] != 0:
            raise Refused('level list %r / bias list %r do not hold the plan' % (lbits, bbits))
        found = {'screen': st.screen, 'func': st.func, 'circuit': st.circuit, 'range': st.range, 'speed': st.speed}
        try:
            found['frequency'] = freqs.index(st.frequency)
            found['level'] = lbits.index(f32bits(st.level))
            found['bias'] = bbits.index(f32bits(st.bias))
        except ValueError:
            raise Refused('frequency %d / level %r / bias %r found: not in the lists, could not be restored'
                          % (st.frequency, st.level, st.bias))
        if not (0 <= st.range <= 4 and 0 <= st.speed <= 2):
            raise Refused('range %d / speed %d found: outside the lists' % (st.range, st.speed))
        uid = info.uid.hex().upper()
        if os.path.isdir(outdir):
            for name in sorted(os.listdir(outdir)):
                mm = re.match(r'LC1020E-([0-9A-Fa-f]+)-', name)
                if mm and mm.group(1).upper() != uid:
                    raise Refused('%s holds %s of another meter (UID %s); one directory per meter'
                                  % (outdir, name, mm.group(1)))
        oi = self.m.ocal_info()
        self._log(cmd='OCAL_INFO', flags=oi.flags, slot=oi.slot, sequence=oi.sequence, present=oi.present,
                  gain_freqs=oi.gain_freqs)
        self.info, self.uid = info, uid
        self.lbits, self.bbits = lbits, bbits
        self.found = found
        self._log(event='check', uid=uid, firmware=info.firmware, capabilities=info.capabilities, found=found)
        return info, st

    def backup(self, outdir, stamp):
        """Both settings copies and both area slots into OUTDIR (mode 'x'); returns [(path, text)]."""
        if self.found is None:
            raise RuntimeError('check() first')
        os.makedirs(outdir, exist_ok=True)
        copies = [self.m.read_copy(0), self.m.read_copy(1)]
        slots = self.m.ocal_slots()
        base = os.path.join(outdir, 'LC1020E-%s-%s' % (self.uid, stamp))
        out = []
        with open(base + '.settings', 'xb') as fh:
            fh.write(copies[0] + copies[1])
        out.append((base + '.settings', '; '.join('copy %s: %s' % (n, lc1020e.check_copy(c)[1])
                                                 for n, c in zip('AB', copies))))
        with open(base + '.ocal', 'xb') as fh:
            fh.write(slots)
        out.append((base + '.ocal', '%d bytes (slot 0, slot 1)' % len(slots)))
        self.backups = [p for p, _ in out]
        self._log(event='backup', files=self.backups)
        return out

    # -- one point ------------------------------------------------------------------------------
    def _point(self, fi, li):
        """Release, LCR_SET frequency and level; the window number after the answers (w_ref)."""
        if self.locked:
            self._release()
        self._set('frequency', fi)
        self._set('level', li)
        return self._raw()[0].window

    @staticmethod
    def _ref(w_ref, w_enter):
        """The reference of a point: w_ref, or w_enter + 1 when that lies later (first point after a
        prompt: the window before the first one used closed after the Enter)."""
        if w_enter is None:
            return w_ref
        e = (w_enter + 1) & MASK32
        return e if after(e, w_ref) else w_ref

    def _wait(self, ref, limit, ovl_base=None):
        """Poll OCAL_RAW until a record with after(window, ref): (rec, hex); (None, None) after `limit`;
        ('overload', None) when ovl_base is given and a MEASURE (every every_measure-th poll) shows
        the overload set with a result number after ovl_base."""
        t0 = self.clock.now()
        k = 0
        while True:
            rec, hx = self._raw()
            if after(rec.window, ref):
                if bool(rec.lock) != self.locked:
                    raise Aborted('lock lost (record %d has lock byte 0)' % rec.window if self.locked else
                                  'record %d has lock byte 1 while released' % rec.window)
                return rec, hx
            if self.clock.now() - t0 >= limit:
                return None, None
            k += 1
            if ovl_base is not None and k % self.plan.every_measure == 0:
                res, zb = self._measure()
                if zb == OVL_Z and after(res, ovl_base):
                    return 'overload', None
            self.clock.sleep(self.plan.poll)

    def _decide(self, verdict, rec=None, hx=None, **kw):
        d = dict(kw)
        if rec is not None:
            d['window'] = rec.window
            d['hex'] = hx
        self._log(verdict=verdict, **d)

    def _overload_rec(self, rec, cell):
        """True for the firmware's overload record of a locked, saturating cell (PROTOCOL.md 16.3,
        revision 18a B4): N 0, flags bit 1, the locked cell."""
        return cell is not None and rec.n == 0 and bool(rec.flags & 2) and cell_of(rec) == tuple(cell)

    def _reading(self, ref, limit, rule, fi, li, part, codes=None, ovl_base=None):
        """One judged window after ref with the carry-over rule: the window ref + 1 exactly with
        flags != 0 is skipped once and the next window judged (the limit starts again for it); a first
        record with window > ref + 1 is judged as it is. While locked, the overload record of the
        locked cell (N 0, flags bit 1) gives 'overload' at once, before the carry-over skip. For the
        rules 'auto' and 'auto-terminal' (revision 18a.5) a candidate is judged only when the next
        record (window + 1) carries the same cell (c8, c6, c5): the later record of the pair is
        judged; otherwise the candidate is skipped and the next record is the candidate, all within
        `limit` from the first candidate ('no window' after it). Returns (verdict, rec)."""
        retried = False
        while True:
            rec, hx = self._wait(ref, limit, ovl_base)
            if rec is None:
                self._decide('no window', limit=limit)
                return 'no window', None
            if rec == 'overload':
                self._decide('overload')
                return 'overload', None
            if self.locked and self._overload_rec(rec, codes):
                self._decide('overload', rec, hx)
                return 'overload', rec
            if not retried and rec.window == (ref + 1) & MASK32 and rec.flags:
                self._decide('skipped: flags %d in window ref + 1 (they may predate the change)' % rec.flags, rec, hx)
                retried = True
                ref = rec.window
                continue
            if rule in ('auto', 'auto-terminal'):
                rec, hx = self._confirmed(rec, hx, limit)
                if rec is None:
                    self._decide('no window', limit=limit)
                    return 'no window', None
            v = judge(rec, rule, fi, self.lbits[li], self.bbits[0], codes=codes, zero_ok=part.kind == 'short',
                      keep_min=self.plan.keep_min)
            self._decide(v, rec, hx)
            return v, rec

    def _confirmed(self, cand, hx, limit):
        """Revision 18a.5: the autoranged record of a steady cell. The firmware may move the cell one
        history bucket after a change (up to about 0.77 s at 60 Hz), so a window can close in the
        cell left behind. A candidate counts only when the next record (window + 1) carries the same
        cell; then that later record (rec, hx) is returned. Otherwise the candidate is skipped and
        the record read is the next candidate. (None, None) when `limit` (counted from the first
        candidate) runs out."""
        t0 = self.clock.now()
        while True:
            left = limit - (self.clock.now() - t0)
            if left <= 0:
                return None, None
            nxt, nhx = self._wait(cand.window, left)
            if nxt is None:
                return None, None
            if nxt.window == (cand.window + 1) & MASK32 and cell_of(nxt) == cell_of(cand):
                return nxt, nhx
            if nxt.window != (cand.window + 1) & MASK32:
                self._decide('skipped: window + 1 not read (window %d came next)' % nxt.window, cand, hx)
            else:
                self._decide('skipped: cell changed after it (to %r)' % (cell_of(nxt),), cand, hx)
            cand, hx = nxt, nhx

    def _expect_state(self, fi, li):
        """STATE after a point: a field the collector did not set, or a lost lock, aborts."""
        s = self._state()
        bad = []
        exp = {'screen': 1, 'func': self.found['func'], 'circuit': self.found['circuit'], 'range': 0,
               'speed': self.plan.speed, 'frequency': FREQ_HZ[fi]}
        for k, v in exp.items():
            if getattr(s, k) != v:
                bad.append('%s %r (expected %r)' % (k, getattr(s, k), v))
        if f32bits(s.level) != self.lbits[li]:
            bad.append('level %r' % s.level)
        if f32bits(s.bias) != self.bbits[0]:
            bad.append('bias %r' % s.bias)
        for flag in ('hold', 'calibration running', 'power off requested', 'powered-off mode'):
            if s.flag(flag):
                bad.append('flag "%s"' % flag)
        if bad:
            raise Aborted('changed outside the collector: ' + ', '.join(bad))

    def _ask(self, part, again=False):
        if self.locked:
            self._release()
        self.ctx = {'part': part.name, 'insertion': part.insertion}
        self._log(event='prompt', label=part.label(), again=again)
        self.prompt(part, again)
        self._log(event='entered')
        return self._raw()[0].window

    def _keep(self, rec, fi, li, part, auto=False, bridge=False):
        self.windows.append(entry(rec, fi, li, part, auto, bridge))
        if part.kind == 'resistor':
            c = cell_of(rec)
            if not bridge:
                self.kept.setdefault((part.name, fi), set()).add(c)
            self.kept_lv.setdefault((part.name, fi, li), set()).add(c)
            self.kept_all.setdefault(fi, set()).add(c)

    def _try_cell(self, cell, auto, fi, li, part, rule, pt):
        """A locked cell (neighbour or bridge): the skip rule, else lock and judge one window."""
        why = skip_reason(predict(auto, cell), self.plan.keep_min, self.plan.margin)
        self.ctx['step'], self.ctx['lock'] = rule, [cell[2], cell[1], cell[0]]
        if why:
            self._decide(why, cell=list(cell))
            self.skipped.append({'part': part.name, 'fi': fi, 'level': li, 'cell': list(cell), 'reason': why})
            pt['skipped'].append(list(cell))
            return
        w_l = self._lock(cell).window
        base, _ = self._measure()
        v, rec = self._reading(w_l, self.plan.t_cell, rule, fi, li, part, codes=cell, ovl_base=base)
        pt['tried'].append([list(cell), v])
        if v == 'kept':
            self._keep(rec, fi, li, part, bridge=rule == 'bridge')

    # -- the parts ------------------------------------------------------------------------------
    def _resistor(self, part):
        w_enter = self._ask(part)
        for fi in self.plan.fis:
            for li in self.plan.levels:
                self.ctx.update(fi=fi, level=li, step='auto', lock=None)
                w_ref = self._point(fi, li)
                ref = self._ref(w_ref, w_enter)
                w_enter = None
                v, rec = self._reading(ref, self.plan.t_auto, 'auto', fi, li, part)
                self._measure()
                pt = {'part': part.name, 'pass': 'normal', 'fi': fi, 'level': li, 'auto': v,
                      'cell': list(cell_of(rec)) if rec else None, 'tried': [], 'skipped': []}
                self.points.append(pt)
                if v != 'kept':
                    self.dropped_fi.add(fi)
                else:
                    self.autos[(part.name, fi, li)] = rec
                    self._keep(rec, fi, li, part, auto=True)
                    for n in neighbours(cell_of(rec)):
                        self._try_cell(n, rec, fi, li, part, 'neighbour', pt)
                    self._release()
                self._expect_state(fi, li)

    def _bridge(self, part, ask):
        """The bridge readings of one resistor."""
        res = sorted(self.plan.resistors(), key=lambda p: p.value)
        k = [p.name for p in res].index(part.name)
        nb = [res[j].name for j in (k - 1, k + 1) if 0 <= j < len(res)]
        w_enter = self._ask(part, again=True) if ask else self._raw()[0].window
        self.ctx = {'part': part.name, 'insertion': part.insertion}
        checked = False
        for fi in self.plan.fis:
            if fi in self.dropped_fi:
                continue
            for li in self.plan.levels:
                auto = self.autos.get((part.name, fi, li))
                if auto is None:
                    continue
                own = self.kept_lv.get((part.name, fi, li), set())
                cells = sorted(set().union(*[self.kept.get((n, fi), set()) for n in nb]) - own) if nb else []
                pt = {'part': part.name, 'pass': 'bridge', 'fi': fi, 'level': li, 'neighbours': nb,
                      'cells': [list(c) for c in cells], 'tried': [], 'skipped': []}
                self.points.append(pt)
                if checked and not cells:
                    continue
                self.ctx.update(fi=fi, level=li, step='bridge-check', lock=None)
                w_ref = self._point(fi, li)
                if not checked:
                    v, rec = self._reading(self._ref(w_ref, w_enter), self.plan.t_auto, 'auto', fi, li, part)
                    if v != 'kept':
                        raise Aborted('%s: the insertion check reading was %s' % (part.name, v))
                    q = complex(rec.z_re, rec.z_im) / complex(auto.z_re, auto.z_im)
                    if abs(abs(q) - 1.0) > self.plan.check_tol:
                        raise Aborted('%s: the part in the terminals reads |Z_nom| %.6g, before %.6g: another part?'
                                      % (part.name, abs(complex(rec.z_re, rec.z_im)), abs(complex(auto.z_re, auto.z_im))))
                    checked = True
                for c in cells:
                    self._try_cell(c, auto, fi, li, part, 'bridge', pt)
                if self.locked:
                    self._release()
                self._expect_state(fi, li)

    def _terminal(self, part):
        w_enter = self._ask(part)
        for fi in self.plan.fis:
            for li in self.plan.levels:
                self.ctx.update(fi=fi, level=li, step='auto', lock=None)
                name = {'part': part.name, 'insertion': part.insertion, 'fi': fi, 'level': li}
                if fi in self.dropped_fi:
                    self.short_points.append(dict(name, windows=0, reason='frequency dropped (a resistor point failed)'))
                    continue
                w_ref = self._point(fi, li)
                ref = self._ref(w_ref, w_enter)
                w_enter = None
                v, rec = self._reading(ref, self.plan.t_auto, 'auto-terminal', fi, li, part)
                self._measure()
                if v != 'kept':
                    self.short_points.append(dict(name, windows=0, reason='autoranged reading: ' + v))
                    self._expect_state(fi, li)
                    continue
                t = terminal_cell(cell_of(rec), self.kept_all.get(fi, set()))
                if t is None:
                    self.short_points.append(dict(name, windows=0, reason='no kept resistor cell at this frequency'))
                    self._expect_state(fi, li)
                    continue
                self.terminal_cells.append(dict(name, auto=list(cell_of(rec)), cell=list(t)))
                self.ctx.update(step='terminal', lock=[t[2], t[1], t[0]])
                w_l = self._lock(t).window
                last, got, seen = w_l, 0, 0
                while got < self.plan.n_terminal and seen < self.plan.max_term:
                    r, hx = self._wait(last, self.plan.t_term)
                    if r is None:
                        self._decide('no window', limit=self.plan.t_term)
                        break
                    seen += 1
                    last = r.window
                    if r.window == (w_l + 1) & MASK32 and r.flags:
                        self._decide('skipped: flags %d in window ref + 1 (they may predate the lock)' % r.flags, r, hx)
                        continue
                    vt = judge(r, 'terminal', fi, self.lbits[li], self.bbits[0], codes=t,
                               zero_ok=part.kind == 'short', keep_min=self.plan.keep_min)
                    self._decide(vt, r, hx)
                    if vt == 'kept':
                        got += 1
                        self._keep(r, fi, li, part)
                if got < self.plan.n_terminal:
                    self.short_points.append(dict(name, windows=got, reason='%d of %d windows' % (got, self.plan.n_terminal)))
                self._release()
                self._expect_state(fi, li)

    # -- run and restore ------------------------------------------------------------------------
    def _prepare(self):
        self.ctx = {'step': 'prepare'}
        self._release(check=False)               # a lock left from an earlier run
        self._measure()                          # released now: bit 2 must be clear
        self._set('bias', 0)
        self._set('speed', self.plan.speed)
        self._set('range', 0)

    def run(self):
        """The whole run; the restore runs in `finally`. Returns the RUNFILE dict (also after a restore
        failure, which is in self.restore_failures); raises Aborted when the run did not complete."""
        if self.found is None:
            raise RuntimeError('check() first')
        try:
            try:
                self._prepare()
                res = self.plan.resistors()
                for p in res:
                    self._resistor(p)
                if self.plan.bridges and len(res) > 1:
                    for k, p in enumerate(reversed(res)):
                        self._bridge(p, ask=k > 0)
                for p in self.plan.terminals():
                    self._terminal(p)
                self.ctx = {'step': 'end'}
                uid = self.m.info().uid.hex().upper()
                if uid != self.uid:
                    raise Aborted('INFO UID %s at the end, %s at the start' % (uid, self.uid))
            except KeyboardInterrupt:
                self.abort = 'interrupted'
            except (Aborted, NotAllowed) as e:
                self.abort = str(e)
            except lc1020e.MeterError as e:
                self.abort = 'request error: %s' % e
        finally:
            with self.shield():
                self.restore()
        if self.abort:
            self._log(event='aborted', reason=self.abort, restore_failures=self.restore_failures)
            raise Aborted(self.abort)
        run = self.runfile()
        try:
            ocal_fit.parse_run(run)
        except ValueError as e:
            raise Aborted('RUNFILE refused by ocal_fit.parse_run: %s' % e)
        return run

    def restore(self):
        """Release; LCR_SET frequency, level, bias, speed, range to the values found; STATE compared.
        Every step runs even when an earlier one failed; the failures go to self.restore_failures."""
        self.restoring = True
        self.ctx = {'step': 'restore'}
        fails = []

        def step(what, fn):
            try:
                fn()
            except Exception as e:           # every restore step runs and reports
                fails.append('%s: %s' % (what, e))
        f = self.found

        def olevel_off():                    # the DAC test amplitude ends before the release
            st, d = self.m.request(C['OCAL_LEVEL'], struct.pack('<f', 0.0))
            if st:
                raise Aborted('status %d' % st)
        info = getattr(self, 'info', None)   # set by check(); restore runs only after it
        if info is not None and info.has(lc1020e.CAP_OLEVEL):
            step('OCAL_LEVEL 0', olevel_off)

        def rel():
            st, d = self.m.request(C['OCAL_LOCK'], RELEASE)
            if st:
                raise Aborted('status %d' % st)
            self.locked = False
        step('release', rel)
        if getattr(self, 'bias_changed', False):  # R6.6 item 7: bias 0 first (0.6 V is refused under bias)
            step('LCR_SET bias 0', lambda: self._set_retry('bias', 0))
        for name in ('frequency', 'level', 'bias', 'speed', 'range'):
            step('LCR_SET ' + name, lambda n=name: self._set_retry(n, f[n]))

        def compare():
            s = self._state()
            got = {'screen': s.screen, 'func': s.func, 'circuit': s.circuit, 'range': s.range, 'speed': s.speed}
            for k, v in got.items():
                if v != f[k]:
                    fails.append('STATE %s %r, found %r' % (k, v, f[k]))
            if s.frequency != FREQ_HZ[f['frequency']]:
                fails.append('STATE frequency %d, found %d' % (s.frequency, FREQ_HZ[f['frequency']]))
            if f32bits(s.level) != self.lbits[f['level']]:
                fails.append('STATE level %r' % s.level)
            if f32bits(s.bias) != self.bbits[f['bias']]:
                fails.append('STATE bias %r' % s.bias)
        step('STATE', compare)

        def lockbit():
            st, d = self.m.request(C['MEASURE'])
            if st or len(d) < 66:
                raise Aborted('MEASURE status %d, %d bytes' % (st, len(d)))
            if d[65] & MEAS_LOCK:
                raise Aborted('MEASURE byte 65 bit 2 still set')
        step('lock bit', lockbit)
        self.restore_failures = fails
        self._log(event='restore', failures=fails)
        self.restoring = False

    def runfile(self):
        """The RUNFILE dict: every window of a frequency with a failed resistor autoranged
        reading is left out (the all-or-nothing rule by construction)."""
        res = {p.name: {'value': p.value, 'uncertainty': self.plan.uncertainty} for p in self.plan.resistors()}
        wins = [w for w in self.windows if w['fi'] not in self.dropped_fi]
        return {'resistors': res, 'windows': wins,
                'meta': {'time': int(self.unix_time) & MASK32, 'note': self.note},
                'collector': {'uid': self.uid, 'firmware': self.info.firmware,
                              'capabilities': self.info.capabilities, 'plan': self.plan.as_dict(),
                              'found': self.found, 'dropped_fi': sorted(self.dropped_fi),
                              'short_points': self.short_points, 'terminal_cells': self.terminal_cells,
                              'skipped': self.skipped, 'points': self.points, 'backups': self.backups}}

    def summary(self):
        """Text lines per part / pass / fi / level."""
        out = []
        for p in self.points:
            if p['pass'] == 'normal':
                kept = [c for c, v in p['tried'] if v == 'kept']
                out.append('%s fi %d level %d: autoranged %s %s; tried %d, kept %d, skipped %d'
                           % (p['part'], p['fi'], p['level'], p['auto'], p['cell'], len(p['tried']), len(kept),
                              len(p['skipped'])))
            else:
                kept = [c for c, v in p['tried'] if v == 'kept']
                out.append('%s bridge fi %d level %d: %d cells of %s, tried %d, kept %d %s'
                           % (p['part'], p['fi'], p['level'], len(p['cells']), '/'.join(p['neighbours']),
                              len(p['tried']), len(kept), kept))
        for t in self.terminal_cells:
            out.append('%s insertion %d fi %d level %d: autoranged %s, locked at %s'
                       % (t['part'], t['insertion'], t['fi'], t['level'], t['auto'], t['cell']))
        for s in self.short_points:
            out.append('named: %s insertion %d fi %d level %d: %s' % (s['part'], s['insertion'], s['fi'], s['level'],
                                                                     s['reason']))
        if self.dropped_fi:
            out.append('dropped frequencies (a resistor autoranged reading failed): %s' % sorted(self.dropped_fi))
        return out


# =============================================================================================
# Revision 8: the sweep collector (OWN_CAL_DESIGN R8.3 with 8a / 8b / 8c; the later mark wins)
# =============================================================================================

LADDER = tuple(0.05 * 2 ** (m / 3.0) for m in range(14)) + (1.1,)   # R8b.2 item 3 (OCAL_LEVEL drives, V)
LADDER6 = tuple(0.05 * 2 ** (m / 6.0) for m in range(27)) + (1.1,)  # R8b.4 G2 row: the ladder 2^(1/6)
DRIVE_MIN, DRIVE_MAX = 0.05, 1.1        # OCAL_LEVEL's lowest value (PROTOCOL 16.6); the clean drive (7b, E15)
SWEEP_DIRS = ('up', 'down', 'up', 'down')   # D29: 4 sweeps
WINDOWS = 3                             # D23
LEVEL_WORD = 2                          # 0.6 V, bias 0 (R8.3)
LEVEL_WORD_BIAS = 1                     # 0.3 V: the level 0.6 V is refused under bias (PROTOCOL 5.3, R6.6 item 5)
BIAS_INDEX = 1                          # 0.5 V
TOP_TARGET = 2030.0                     # the targeted top step (R8b.2 item 3)
FLOOR_FACTOR = 0.97                     # the targeted floor step at 0.97 x the needed floor (R8b.2 item 3)
PLAN_LO_MID = 38.75                     # low cells of a middle code from node 38.75 (R8b.1 table, p5_full.py)
BISECT_RATIO = 2 ** (1.0 / 12.0)        # the I0 overshoot steps (R8b.2 item 3)
BISECT_HALVINGS = 5                     # R8c.6 item 4
CLIP_SIG = 4.0                          # clip stop: sigma^2 above 4 x the reference (R8.3 item 3 [8a S17])
CLIP_REF_DRIVE = 0.6
ADC_HI, ADC_LO = 4095, 0                # clip stop: the ADC rails, RW_MAX >= 4095 or RW_MIN <= 0 ([R3 fix]: 4087 / 8
                                        # tripped on in-band windows, 2048 + 2040 = 4088; the drive clips at about
                                        # 3872 / 212 counts, E14 / E15, which the sigma^2 test catches)
T_BIAS = 34.0                           # STEADY timeout (R6.6 item 5 [E6])
STEADY_N = 4                            # N_STEADY + 1 consecutive kept windows (R6.6 item 5)
STEADY_TOL = 30e-6                      # mean of the last 3 within 30 ppm / 30 urad of the 3 before (R6.6 item 5)
BIAS_LIMIT_DEFAULT = 4                  # BIAS section default (PROTOCOL 16.1)
H1_WINDOWS, H1_LIMIT = 60, 30e-6        # H1 heating dwell (R8c.9 item 4)
H1_ROLES = ('100R', '10R', '1R')
H1_TAUS = tuple(10 ** (k / 10.0) for k in range(0, 29))   # [J, ocal_run] exponential time constants 1 .. 631 s
WARM_S, WARM_MAX_S, WARM_PERIOD = 1800.0, 5400.0, 60.0    # R8c.7 item 4
WARM_N, WARM_TOL = 5, 30e-6
LINK_K, LINK_TOL = 3.0, 30e-6           # R8c.7 item 5
CHECK_TOL_STATED = 0.02                 # part check of an anchor or sum against its stated value (R6.6 item 3a)
CHECK_TOL_LOOSE = 0.2                   # [J, ocal_run] coverage parts (leads add to 1 / 10 ohm) and the capacitor
CHECK_TRIES = 3
APPROVED_H = 78.0                       # D31 (owner 2026-11-29)
STOP_FACTOR = 1.1                       # D32: stop when the estimate exceeds the approved time by more than 10 %
RECHECK_INSERTIONS = 3                  # the time check after the first three insertions (R8c.5a item 3)
RAISE_STEPS = (6, 9, 12, 18)            # windows the noise re-check tries (R8c.5a item 2)
T_STEP, T_LOCK, T_WIN = 0.03, 0.76, 1.05    # E14 cadence (R8c.10); replaced by the run's own logged times
VOC, RSRC, I0_100 = 1756.6, 113.7, 825.0    # the divider of R8b.1 for parts not read yet (p5_full.py, labelled there)


class Stopped(Aborted):
    """A deliberate stop for the owner (D32 time, H1 heating, the warm-up or the link check): the restore
    has run; the insertion files and the state file stay, and --resume STATE continues."""


class Part8(object):
    """A part of the sweep run: kind 'anchor' (value ohm, uncertainty), 'coverage' (role by value),
    'sum' (sum_of two singles), 'capacitor' (value farad), 'short' / 'open' (insertion 0 / 1)."""

    def __init__(self, name, kind, value=None, uncertainty=0.001, sum_of=None, where='', insertion=0):
        self.name, self.kind, self.value, self.uncertainty = name, kind, value, uncertainty
        self.sum_of, self.where, self.insertion = sum_of, where, insertion
        self.role = ocal_fit.coverage_role(value) if kind == 'coverage' else None

    def label(self):
        if self.kind == 'short':
            return 'short bar (insertion %d)' % self.insertion
        if self.kind == 'open':
            return 'open terminals'
        if self.kind == 'capacitor':
            return '%s (%g F)' % (self.name, self.value)
        return '%s (%g ohm%s)' % (self.name, self.value, ', %s + %s' % tuple(self.sum_of) if self.sum_of else '')

    def single(self):
        return self.kind in ('anchor', 'coverage')

    def as_dict(self):
        return {'name': self.name, 'kind': self.kind, 'value': self.value, 'uncertainty': self.uncertainty,
                'sum_of': self.sum_of, 'insertion': self.insertion, 'role': self.role}


def order_parts(parts):
    """The insertion order of R8.3 [8c S14] / R8c.12: the 1K (the anchor nearest 1 kohm), 1R, 10R (0R1),
    then the other anchors by value, 1M, 10M, the sums, the capacitors, the terminals (short, open,
    short). Refuses (ValueError) without the 1 ohm, 10 ohm, 1 Mohm or 10 Mohm part (R8c.1 item 6)."""
    anchors = sorted([p for p in parts if p.kind == 'anchor'], key=lambda p: p.value)
    cov = {p.role: p for p in parts if p.kind == 'coverage'}
    if not anchors:
        raise ValueError('no anchor part (the references)')
    if None in cov:
        raise ValueError('a coverage part whose value is none of 0.1, 1, 10 ohm, 1, 10 Mohm (within a factor 2)')
    missing = [r for r in ('1R', '10R', '1M', '10M') if r not in cov]
    if missing:
        raise ValueError('the coverage parts %s are missing: no other part produces their nodes (R8c.1 item 6, '
                         'OWN_CAL_DESIGN D30)' % ', '.join(missing))
    if len([p for p in parts if p.kind == 'coverage']) != len(cov):
        raise ValueError('two coverage parts of one role')
    first = min(anchors, key=lambda p: abs(math.log10(p.value / 1000.0)))
    out = [first] + [cov[r] for r in ('1R', '10R', '0R1') if r in cov]
    out += [p for p in anchors if p is not first] + [cov[r] for r in ('1M', '10M')]
    out += [p for p in parts if p.kind == 'sum'] + [p for p in parts if p.kind == 'capacitor']
    out += [Part8('short', 'short', insertion=0), Part8('open', 'open'), Part8('short', 'short', insertion=1)]
    return out


def shortfall_estimate(parts):
    """Without a 0.1 ohm part: the listed V6 / V7 shortfall of R8c.1 item 2 estimated with the 1 ohm
    part's divider V0 (the fit computes it from the 1 ohm part's own autoranged record)."""
    one = [p for p in parts if p.kind == 'coverage' and p.role == '1R'][0]
    v0 = VOC * one.value / (one.value + RSRC)
    n7 = ocal_fit.N0_ASSUMED[('V', 7)]
    return ['V6: %.1f .. %.1f counts' % (ocal_fit.NEED_MID, v0 * DRIVE_MIN * 64),
            'V7: %.1f .. %.1f counts (sigma_V7 assumed %.1f)' % (ocal_fit.NEED_K * math.sqrt(n7), v0 * DRIVE_MIN * 128,
                                                                math.sqrt(n7))]


def pair_c8s(part, auto_c8):
    """The (part, c8) pairs of a part (R8.3 item 2 [8b], R8b.2 item 3): an anchor from c8 0 to its
    autoranged c8 + 1; 1R / 10R / 0R1 c8 0; 1M c8 0 and 3; 10M c8 0; sums and capacitors their
    autoranged c8."""
    if part.kind == 'anchor':
        return list(range(0, min(3, auto_c8 + 1) + 1))
    if part.kind == 'coverage':
        return {'1R': [0], '10R': [0], '0R1': [0], '1M': [0, 3], '10M': [0]}[part.role]
    return [auto_c8]


def nominal_z(part, fi):
    """|Z| the part has at fi: the value (a sum's stated value), a capacitor's 1 / (w C)."""
    if part.kind == 'capacitor':
        return 1.0 / (2.0 * math.pi * FREQ_HZ[fi] * part.value)
    return part.value


def per_volt_pred(z, c8):
    """(V0, I0) per volt by the divider of R8b.1 (a part not read yet)."""
    return VOC * z / (z + RSRC), I0_100 * (100.0 + RSRC) / (z + RSRC) * 10 ** c8


def per_volt(auto, c8):
    """(V0, I0) per volt from an autoranged record dict (a_v, a_i, c5, c6, c8, level): V0 the same on every
    c8, I0 x 10 per c8 step (R8b.1 "From the data")."""
    lv = auto['level']
    return auto['a_v'] / (lv * 2 ** auto['c5']), auto['a_i'] / (lv * 2 ** auto['c6']) * 10.0 ** (c8 - auto['c8'])


def plan_lo(key, n0):
    """Lowest amplitude a low cell is planned at: node 38.75 for a middle code, 0.56 sigma for code 7."""
    return ocal_fit.needed_range(key, n0)[0] if key[1] == 7 else PLAN_LO_MID


def step_cells(v0, i0, a, n0):
    """The cells of one step at drive a (R8.3 item 4 [8b]): every (c5, c6) with both predicted
    amplitudes in 620 .. 2040, and the low cells (one channel at a code's planned range below 620, the
    other at the in-band code nearest the band middle)."""
    lo, hi = ocal_fit.BAND8
    av = [v0 * a * 2 ** c for c in range(8)]
    ai = [i0 * a * 2 ** c for c in range(8)]
    inv = [c for c in range(8) if lo <= av[c] <= hi]
    ini = [c for c in range(8) if lo <= ai[c] <= hi]
    cells = {(c5, c6) for c5 in inv for c6 in ini}
    mid = math.sqrt(lo * hi)
    if ini:
        bi = min(ini, key=lambda c: abs(math.log(ai[c] / mid)))
        cells |= {(c5, bi) for c5 in range(8) if plan_lo(('V', c5), n0) <= av[c5] < lo}
    if inv:
        bv = min(inv, key=lambda c: abs(math.log(av[c] / mid)))
        cells |= {(bv, c6) for c6 in range(8) if plan_lo(('I', c6), n0) <= ai[c6] < lo}
    return cells


MIN_DRIVES = 2     # [J, ocal_run] a cell is locked when the ladder reads it at 2 or more drives: its free
                   # constant then leaves a contrast for the nodes (p5_full.py used 3; with 3 the cell of
                   # V6 / V7 below 77.5 counts from the 1R at 0.05 / 0.063 V is dropped and its node is not
                   # identified in stage 1)


def plan_pair(v0, i0, n0, ladder=LADDER):
    """{drive index: sorted cells} of one pair over the ladder, the cells with at least MIN_DRIVES
    drives."""
    per = {k: step_cells(v0, i0, a, n0) for k, a in enumerate(ladder)}
    count = {}
    for cells in per.values():
        for c in cells:
            count[c] = count.get(c, 0) + 1
    out = {}
    for k, cells in per.items():
        keep = sorted(c for c in cells if count[c] >= MIN_DRIVES)
        if keep:
            out[k] = keep
    return out


def targeted_plan(cands, n0):
    """The targeted steps (R8b.2 item 3): per code-channel a top step (the code at 2030 counts) and a
    floor step (0.97 x its needed floor), each with the pair (of cands {pair: (V0, I0)}) whose other
    channel is then in band, nearest the target: {(ch, code, 'top' | 'floor'): (pair, drive, (c5, c6))}.
    The partner code is that of the pair's ladder cell with the code at the nearest ladder drive when
    that partner is in band at the targeted drive (so the step shares the cell's constant), else the
    in-band code nearest the band middle."""
    lo, hi = ocal_fit.BAND8
    mid = math.sqrt(lo * hi)
    plans = {pair: plan_pair(v0, i0, n0) for pair, (v0, i0) in cands.items()}
    out = {}
    for ch in 'VI':
        for c in range(8):
            for kind in ('top', 'floor'):
                target = TOP_TARGET if kind == 'top' else FLOOR_FACTOR * ocal_fit.needed_range((ch, c), n0)[0]
                best = None
                for pair, (v0, i0) in sorted(cands.items()):
                    x0, o0 = (v0, i0) if ch == 'V' else (i0, v0)
                    a = min(max(target / (x0 * 2 ** c), DRIVE_MIN), DRIVE_MAX)
                    other = [oc for oc in range(8) if lo <= o0 * a * 2 ** oc <= hi]
                    if not other:
                        continue
                    oc = min(other, key=lambda k: abs(math.log(o0 * a * 2 ** k / mid)))
                    near = sorted((abs(math.log(LADDER[k] / a)), cell) for k, cells in plans[pair].items()
                                  for cell in cells if (cell[0] if ch == 'V' else cell[1]) == c)
                    for _, cell in near:
                        po = cell[1] if ch == 'V' else cell[0]
                        if po in other:
                            oc = po
                            break
                    score = (abs(math.log(x0 * a * 2 ** c / target)), abs(math.log(o0 * a * 2 ** oc / mid)))
                    cell = (c, oc) if ch == 'V' else (oc, c)
                    if best is None or score < best[0]:
                        best = (score, pair, a, cell)
                if best is not None:
                    out[(ch, c, kind)] = best[1:]
    return out


def bisect_plan(cands):
    """The I0 bisection (R8b.2 item 3, R8c.6 item 4): per c8 1 .. 3 the pair of that c8 whose V channel
    is in band nearest the middle at the drive putting I0 at 2030: {c8: (pair, start drive, c5)}."""
    lo, hi = ocal_fit.BAND8
    mid = math.sqrt(lo * hi)
    out = {}
    for c8 in (1, 2, 3):
        best = None
        for pair, (v0, i0) in sorted(cands.items()):
            if pair[1] != c8:
                continue
            a = min(max(TOP_TARGET / i0, DRIVE_MIN), DRIVE_MAX)
            inv = [c for c in range(8) if lo <= v0 * a * 2 ** c <= hi]
            if not inv:
                continue
            c5 = min(inv, key=lambda c: abs(math.log(v0 * a * 2 ** c / mid)))
            score = (abs(math.log(i0 * a / TOP_TARGET)), abs(math.log(v0 * a * 2 ** c5 / mid)))
            if best is None or score < best[0]:
                best = (score, pair, a, c5)
        if best is not None:
            out[c8] = best[1:]
    return out


class Plan8(object):
    """The sweep run's plan: parts (Part8, the insertion order), fis, windows, approved hours, and the
    timing parameters the base Collector's terminal pass reads (levels, n_terminal, ...)."""

    def __init__(self, parts, fis=(0, 1, 2, 3, 4, 5), windows=WINDOWS, approved_h=APPROVED_H, speed=0, bias=True,
                 poll=0.1, keepalive=5.0, t_auto=10.0, t_cell=3.0, t_term=3.0, n_terminal=8, max_term=16,
                 keep_min=300.0, every_measure=5, set_tries=3, set_wait=0.5, levels=(0, 1, 2), check_fi=2):
        self.parts = order_parts(parts)
        self.fis, self.windows, self.approved_h, self.speed, self.bias = tuple(fis), windows, approved_h, speed, bias
        self.poll, self.keepalive, self.t_auto, self.t_cell, self.t_term = poll, keepalive, t_auto, t_cell, t_term
        self.n_terminal, self.max_term, self.keep_min, self.every_measure = n_terminal, max_term, keep_min, every_measure
        self.set_tries, self.set_wait, self.levels, self.check_fi = set_tries, set_wait, tuple(levels), check_fi
        names = [p.name for p in self.parts if p.kind not in ('short', 'open')]
        if len(set(names)) != len(names) or any(n in ('short', 'open') or not n for n in names):
            raise ValueError('part names unique, not empty, not short / open')
        byname = {p.name: p for p in self.parts}
        for p in self.parts:
            if p.kind == 'sum' and not (p.sum_of and len(p.sum_of) == 2 and all(s in byname and byname[s].single()
                                                                                 for s in p.sum_of)):
                raise ValueError('sum %s: two single parts' % p.name)
            if p.kind in ('anchor', 'coverage', 'sum', 'capacitor') and not (
                    isinstance(p.value, (int, float)) and math.isfinite(p.value) and p.value > 0):
                raise ValueError('%s: value finite > 0' % p.name)
            if p.kind == 'anchor' and not (math.isfinite(p.uncertainty) and p.uncertainty > 0):
                raise ValueError('%s: uncertainty finite > 0' % p.name)
        if not self.fis or not set(self.fis) <= set(range(6)) or check_fi not in self.fis:
            raise ValueError('fi 0..5, the check frequency among them')
        if windows < 1 or speed not in (0, 1, 2):
            raise ValueError('windows >= 1, speed 0..2')

    def singles(self):
        return [p for p in self.parts if p.single()]

    def as_dict(self):
        """The plan definition (its SHA-256 names it in the state file)."""
        return {'parts': [p.as_dict() for p in self.parts], 'fis': list(self.fis), 'windows': self.windows,
                'sweeps': list(SWEEP_DIRS), 'ladder': list(LADDER), 'speed': self.speed, 'bias': self.bias,
                'levels': list(self.levels), 'n_terminal': self.n_terminal, 'band': list(ocal_fit.BAND8),
                'check_fi': self.check_fi}

    def digest(self):
        return hashlib.sha256(json.dumps(self.as_dict(), sort_keys=True).encode()).hexdigest()


def trend_fit(ts, ys, alpha=None):
    """H1 (R8c.9 item 4, [R3 fix] a test): per model, a line in t and a + c (1 - exp(-(t - t0) / tau))
    for every tau of H1_TAUS, the least-squares c, its SE from the window scatter about that model
    (residual variance on n - 2 dof) and the two-sided p of t = c / SE (Student t, f_sf(t^2, 1, n - 2)).
    The model with the smallest p is taken; its p is Sidak-corrected over the 1 + len(H1_TAUS) models
    (the models are correlated, so the family level is at most alpha). Returns a dict: change (the
    fitted change over the dwell), se (its SE), model, p, p_family, significant (p_family < alpha)."""
    alpha = ocal_fit.ALPHA if alpha is None else alpha
    n = len(ts)
    t0 = ts[0]
    span = ts[-1] - t0
    my = sum(ys) / n

    def ls(xs):
        mx = sum(xs) / n
        sxx = sum((x - mx) ** 2 for x in xs)
        if sxx <= 0 or n < 3:
            return None
        b = sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / sxx
        a = my - b * mx
        rss = sum((y - a - b * x) ** 2 for x, y in zip(xs, ys))
        se = math.sqrt(rss / (n - 2) / sxx)
        if se == 0.0:
            p = 0.0 if b != 0.0 else 1.0
        else:
            p = ocal_fit.f_sf((b / se) ** 2, 1, n - 2)
        return b, se, p
    models = [('linear', [t - t0 for t in ts], span)]
    for tau in H1_TAUS:
        models.append(('exponential, tau %.3g s' % tau, [1.0 - math.exp(-(t - t0) / tau) for t in ts],
                       1.0 - math.exp(-span / tau)))
    best = None
    for name, xs, g in models:
        r = ls(xs)
        if r is None:
            continue
        b, se, p = r
        if best is None or p < best['p']:
            best = {'change': b * g, 'se': se * g, 'model': name, 'p': p}
    if best is None:
        return {'change': 0.0, 'se': float('inf'), 'model': 'none (fewer than 3 distinct times)', 'p': 1.0,
                'p_family': 1.0, 'significant': False}
    best['p_family'] = -math.expm1(len(models) * math.log1p(-min(best['p'], 1.0 - 1e-16)))
    best['significant'] = best['p_family'] < alpha
    return best


def entry8(rec, meta):
    """The RUNFILE window (revision 8) of a kept record; meta: fi, bias, part, kind, lock, step, sweep,
    epoch, dir, drive, round, t (and insertion for a terminal window)."""
    d = dict(meta)
    d.update({'c5': rec.c5, 'c6': rec.c6, 'c8': rec.c8, 'window': rec.window, 'n': rec.n, 'class': rec.klass,
              'ref_i': rec.ref_i, 'flags': rec.flags, 'znom_re': rec.z_re, 'znom_im': rec.z_im, 'a_v': rec.a_v,
              'a_i': rec.a_i, 's2v': rec.sig2_v, 's2i': rec.sig2_i, 'adc1': list(rec.adc1), 'adc2': list(rec.adc2)})
    return d


def judge8(rec, fi, level_bits, bias_bits, codes, drive_bits):
    """'kept' or 'rejected: ...' for a sweep window: frequency, level and bias bits, codes, N >= 3,
    finite values, amplitudes > 0, Z_nom != 0, flags 0, class 1 (resolved), test amplitude bits = the
    OCAL_LEVEL sent (7a S5)."""
    why = []
    if rec.frequency != FREQ_HZ[fi]:
        why.append('frequency %d' % rec.frequency)
    if f32bits(rec.level) != level_bits:
        why.append('level %r' % rec.level)
    if f32bits(rec.bias) != bias_bits:
        why.append('bias %r' % rec.bias)
    if cell_of(rec) != tuple(codes):
        why.append('codes %r' % (cell_of(rec),))
    if rec.n < 3:
        why.append('N %d' % rec.n)
    vals = (rec.z_re, rec.z_im, rec.a_v, rec.a_i, rec.sig2_v, rec.sig2_i)
    if not all(math.isfinite(v) for v in vals):
        why.append('a value is not finite')
    elif not (rec.a_v > 0 and rec.a_i > 0) or (rec.z_re == 0 and rec.z_im == 0):
        why.append('amplitude or Z_nom 0')
    if rec.flags:
        why.append('flags %d' % rec.flags)
    if rec.klass != 1:
        why.append('class %d' % rec.klass)
    if f32bits(rec.tamp) != drive_bits:
        why.append('test amplitude %r' % rec.tamp)
    return 'rejected: ' + '; '.join(why) if why else 'kept'


class _WinLock(object):
    """A lock of collected windows in the shape ocal_fit.noise_floors reads (c5, c6, wins)."""

    def __init__(self, c5, c6, wins):
        self.c5, self.c6, self.wins = c5, c6, wins


class SweepCollector(Collector):
    """The revision-8 run on top of the Collector's transport, guards, check, backup and restore:
    run8(outdir, stamp) for a new run, resume_check(outdir, state) then run8(outdir, stamp, state) to
    continue one. The core uses no input(), no time and no serial port (meter, clock, prompt and log
    passed in)."""

    def check(self, outdir):
        """Collector.check, and capability bits 28 (OCAL_LEVEL) and 29 (section 6, the class byte's bit 1)
        set (else Refused, nothing sent but reads)."""
        info, st = Collector.check(self, outdir)
        for bit, what in ((lc1020e.CAP_OLEVEL, 'OCAL_LEVEL'), (lc1020e.CAP_OCAL_OFFS, 'section 6 OFFS')):
            if not info.has(bit):
                raise Refused('capability bit %d (%s) clear: firmware %s' % (bit, what, info.firmware))
        return info, st

    def __init__(self, meter, clock, prompt, log, plan, note='', unix_time=0, shield=None, remeasure=None):
        Collector.__init__(self, meter, clock, prompt, log, plan, note=note, unix_time=unix_time, shield=shield)
        self.wins8 = []                  # RUNFILE windows of the insertion in hand
        self.autos8 = []
        self.raised = {}                 # (fi, c5, c6) -> windows (the noise re-check)
        self.noise = {}                  # fi -> {'n0': {...}, 'kappa2': ...}
        self.clip_max = {}               # (fi, bias, part, c8) -> highest ladder index the sweeps take
        self.clip_ref = {}               # (fi, bias, part, c8, ch, code) -> reference sigma^2
        self.lock_id = self.step_id = self.epoch = 0
        self.round = 0
        self.cadence = {'lock': [], 'win': []}
        self.stops = []
        self.h1 = []
        self.remeasure = remeasure or []
        self.remeasured = set()
        self.bias_changed = False
        self.stopped = False
        self.state = None
        self.active = None
        self.bias_limit = BIAS_LIMIT_DEFAULT
        self.read8 = {}                  # (part, fi) -> (V0, I0, autoranged c8) at bias 0

    # -- the plan of one frequency ----------------------------------------------------------------
    def cands(self, fi):
        """{pair: (V0, I0)} of every single part at fi: from its autoranged record when read, else the
        divider of R8b.1 (its c8 by the decade of the value)."""
        out = {}
        for p in self.plan.singles():
            r = self.read8.get((p.name, fi))
            if r is not None:
                v0, i0, ac8 = r
                for c8 in pair_c8s(p, ac8):
                    out[(p.name, c8)] = (v0, i0 * 10.0 ** (c8 - ac8))
            else:
                ac8 = min(3, max(0, int(round(math.log10(max(p.value, 100.0) / 100.0)))))
                for c8 in pair_c8s(p, ac8):
                    out[(p.name, c8)] = per_volt_pred(p.value, c8)
        return out

    def n0_of(self, fi):
        return self.noise.get(fi, {}).get('n0', {})

    def wins_for(self, fi, cell):
        return self.raised.get((fi,) + tuple(cell), self.plan.windows)

    def plan_locks(self, fi):
        """[ocal_fit.PlanLock] of the whole fi (every single part, 4 sweeps, bias 0) for the planner."""
        n0 = self.n0_of(fi)
        locks = []
        sid = 0
        for pair, (v0, i0) in sorted(self.cands(fi).items()):
            pp = plan_pair(v0, i0, n0)
            for r, d in enumerate(SWEEP_DIRS):
                for k in sorted(pp):
                    sid += 1
                    a = LADDER[k]
                    for (c5, c6) in pp[k]:
                        locks.append(ocal_fit.PlanLock(fi=fi, bias=0, part=pair[0], kind='ladder', c8=pair[1], c5=c5,
                                                       c6=c6, step=sid, sweep=r, dir=d, drive=a, av=v0 * a * 2 ** c5,
                                                       ai=i0 * a * 2 ** c6, w=self.wins_for(fi, (c5, c6)),
                                                       lock=len(locks)))
        return locks

    def plan_time(self):
        """Estimated meter time (s) of every single part's sweeps (bias 0 and, when planned, 0.5 V) with
        the windows in force, at the run's own cadence (the median lock overhead and window time logged
        so far; E14's before any lock)."""
        tl = sorted(self.cadence['lock'])[len(self.cadence['lock']) // 2] if self.cadence['lock'] else T_LOCK
        tw = sorted(self.cadence['win'])[len(self.cadence['win']) // 2] if self.cadence['win'] else T_WIN
        total = 0.0
        for fi in self.plan.fis:
            for pair, (v0, i0) in sorted(self.cands(fi).items()):
                pp = plan_pair(v0, i0, self.n0_of(fi))
                one = sum(T_STEP + sum(tl + tw * self.wins_for(fi, c) for c in cells) for cells in pp.values())
                total += one * len(SWEEP_DIRS) * (2 if self.plan.bias else 1)
        return total

    def planner(self, fi):
        """The noise re-check (R8c.5a item 3) at fi with the noise read so far: the cells predicted to
        fail G4 / G4b get the windows the planner needs (6, 9, 12, 18) from the next sweep on."""
        nz = self.noise.get(fi, {})
        k2 = nz.get('kappa2', ocal_fit.KAPPA_PLAN ** 2)
        anchors = {p.name: p.uncertainty for p in self.plan.parts if p.kind == 'anchor'}
        locks = self.plan_locks(fi)
        if not locks:
            return {'fi': fi, 'locks': 0}
        res = ocal_fit.planner_check(locks, anchors, k2, n0=nz.get('n0', {}))
        bad = set(res['failing_cells']) | {(x['cell'][2], x['cell'][1]) for x in res['failing_nodes']}
        out = {'fi': fi, 'kappa2': k2, 'locks': len(locks), 'failing': sorted(bad), 'raised': None}
        if bad:
            still = bad
            for w in RAISE_STEPS:
                for c in bad:
                    self.raised[(fi,) + c] = max(w, self.raised.get((fi,) + c, 0))
                r2 = ocal_fit.planner_check(self.plan_locks(fi), anchors, k2, n0=nz.get('n0', {}))
                still = (set(r2['failing_cells']) | {(x['cell'][2], x['cell'][1]) for x in r2['failing_nodes']}) & bad
                out['raised'] = w
                if not still:
                    break
            out['still_failing'] = sorted(still)
        self._log(event='planner', **out)
        return out

    def noise_update(self, fi):
        """n0 per code (s2 = n0 + h A^2 on the bias-0 windows read at fi so far) and kappa^2 (the
        within-lock spread over the window formula with that n0) (R8c.5a item 3)."""
        locks = {}
        for w in self.all_windows():
            if w['fi'] == fi and w['bias'] == 0 and w['kind'] in ocal_fit.STAGE1_KINDS:
                locks.setdefault(w['lock'], []).append(w)
        n0 = ocal_fit.noise_floors([_WinLock(v[0]['c5'], v[0]['c6'], v) for v in locks.values()])
        num = den = 0.0
        for v in locks.values():
            if len(v) < 2:
                continue
            ys = [ocal_fit.window_y(w)[0] for w in v]
            m = sum(ys) / len(ys)
            pv = sum(ocal_fit.plan_var(w['c5'], w['c6'], w['a_v'], w['a_i'], n0, w['n']) for w in v) / len(v)
            num += sum((y - m) ** 2 for y in ys) / pv
            den += len(v) - 1
        self.noise[fi] = {'n0': n0, 'kappa2': num / den if den else ocal_fit.KAPPA_PLAN ** 2}
        self._log(event='noise', fi=fi, kappa2=self.noise[fi]['kappa2'], n0={'%s%d' % k: v for k, v in n0.items()})
        return self.noise[fi]

    def all_windows(self):
        prior = []
        if self.state:
            for ins in self.state['insertions']:
                prior += ins.get('_windows', [])
        return prior + self.wins8

    # -- transport helpers ---------------------------------------------------------------------------
    def _olevel(self, v):
        st, d = self.m.request(C['OCAL_LEVEL'], struct.pack('<f', v))
        self._log(cmd='OCAL_LEVEL', volts=v, status=st)
        if st:
            raise Aborted('OCAL_LEVEL %g: status %d (%s)' % (v, st, lc1020e.STATUS_NAME.get(st, '?')))
        return self._rec('OCAL_LEVEL', d)[0]

    def _windows(self, cell, w, ref, drive, fi, li, bias, limit=None):
        """The w kept windows of a lock after ref (R5.6 carry-over rule; 7a S5: the test amplitude bits
        equal the drive sent): (kept records, their clock times, flagged records). The overload record
        of the locked cell (N 0, flags bit 1; revision 18a B4) is logged 'overload', put in the flagged
        records and ends the wait."""
        db = f32bits(drive) if drive else 0
        lb, bb = self.lbits[li], self.bbits[bias]
        limit = limit if limit is not None else self.plan.t_cell * (w + 2)
        got, times, flagged = [], [], []
        t0 = self.clock.now()
        last, carried = ref, False
        while len(got) < w and self.clock.now() - t0 < limit:
            rec, hx = self._raw()
            if not after(rec.window, last):
                self.clock.sleep(self.plan.poll)
                continue
            if bool(rec.lock) != self.locked:
                raise Aborted('lock lost (record %d has lock byte %d)' % (rec.window, rec.lock))
            last = rec.window
            if f32bits(rec.tamp) != db:
                continue
            if self._overload_rec(rec, cell):
                # revision 18a B4: the locked cell saturates and closes no window; its overload record
                # ends the wait (before the carry-over skip: it is often window ref + 1)
                self._decide('overload', rec, hx)
                flagged.append(rec)
                break
            if not carried and rec.window == (ref + 1) & MASK32 and rec.flags:
                carried = True
                self._decide('skipped: flags %d in window ref + 1' % rec.flags, rec, hx)
                continue
            if rec.flags:
                flagged.append(rec)
            v = judge8(rec, fi, lb, bb, cell, db)
            self._decide(v, rec, hx)
            if v == 'kept':
                now = self.clock.now()
                if not got:
                    self.cadence['lock'].append(now - t0)
                else:
                    self.cadence['win'].append(now - times[-1])
                got.append(rec)
                times.append(now)
        return got, times, flagged

    def _keep8(self, recs, times, meta):
        self.lock_id += 1
        for r, t in zip(recs, times):
            self.wins8.append(entry8(r, dict(meta, lock=self.lock_id, t=round(t, 4))))
        return self.lock_id

    def _expect8(self, fi, li, bias):
        """STATE after a block: a field the collector did not set aborts (as _expect_state, with the bias)."""
        s = self._state()
        bad = []
        exp = {'screen': 1, 'func': self.found['func'], 'circuit': self.found['circuit'], 'range': 0,
               'speed': self.plan.speed, 'frequency': FREQ_HZ[fi]}
        for k, v in exp.items():
            if getattr(s, k) != v:
                bad.append('%s %r (expected %r)' % (k, getattr(s, k), v))
        if f32bits(s.level) != self.lbits[li]:
            bad.append('level %r' % s.level)
        if f32bits(s.bias) != self.bbits[bias]:
            bad.append('bias %r' % s.bias)
        for flag in ('hold', 'calibration running', 'power off requested', 'powered-off mode'):
            if s.flag(flag):
                bad.append('flag "%s"' % flag)
        if bad:
            raise Aborted('changed outside the collector: ' + ', '.join(bad))

    # -- one step --------------------------------------------------------------------------------------
    def _step(self, part, c8, drive, cells, fi, bias, kind, sweep, d, clip_key=None):
        """One OCAL_LEVEL epoch of the pair (part, c8): lock the first cell, OCAL_LEVEL drive, then every
        cell its windows (OCAL_LOCK while locked for the next). Returns {'clip': reason or None,
        'overload': saturation or the overload set seen, 'kept': cells kept}."""
        li = LEVEL_WORD_BIAS if bias else LEVEL_WORD
        self.step_id += 1
        self.epoch += 1
        meta = {'fi': fi, 'bias': bias, 'part': part.name, 'kind': kind, 'step': self.step_id, 'sweep': sweep,
                'epoch': self.epoch, 'dir': d, 'drive': drive, 'round': self.round}
        self.ctx.update(fi=fi, bias=bias, step=kind, drive=drive, sweep=sweep)
        out = {'clip': None, 'overload': False, 'kept': 0}
        first = True
        refs = {}
        for (c5, c6) in cells:
            cell = (c8, c6, c5)
            self.ctx['lock'] = [c5, c6, c8]
            ref = self._lock(cell).window
            if first:
                ref = self._olevel(drive).window
                first = False
            got, times, flagged = self._windows(cell, self.wins_for(fi, (c5, c6)), ref, drive, fi, li, bias)
            if any(r.flags & 3 for r in flagged):
                out['overload'] = True
            if got:
                self._keep8(got, times, meta)
                out['kept'] += 1
                if bias == 0:
                    self.kept_all.setdefault(fi, set()).add(cell)
            if clip_key is None:
                continue
            # clip stop (R8.3 item 3 [8a S17]): ADC extremes, the DAC clamp, sigma^2 against the reference
            why = []
            for r in got + flagged:
                if max(r.adc1[0], r.adc2[0]) >= ADC_HI or min(r.adc1[1], r.adc2[1]) <= ADC_LO:
                    why.append('ADC extreme %s / %s' % (list(r.adc1[:2]), list(r.adc2[:2])))
                if r.flags & lc1020e.RAW_DCLAMP:
                    why.append('DAC clamp')
            for ch, code, attr in (('V', c5, 'sig2_v'), ('I', c6, 'sig2_i')):
                vals = [getattr(r, attr) for r in got]
                if not vals:
                    continue
                s2 = max(vals)
                rk = clip_key + (ch, code)
                ref_s2 = self.clip_ref.get(rk)
                if ref_s2 is None:
                    refs[rk] = s2
                elif s2 > CLIP_SIG * ref_s2:
                    why.append('%s%d sigma^2 %.4g > %g x %.4g' % (ch, code, s2, CLIP_SIG, ref_s2))
            if why and out['clip'] is None:
                out['clip'] = '; '.join(why)
        # a first reading becomes the reference at a drive <= 0.6 V, or when the step's other cells passed
        if clip_key is not None and (drive <= CLIP_REF_DRIVE + 1e-9 or (out['clip'] is None and len(cells) > 1
                                                                          and len(refs) < 2 * len(cells))):
            for rk, s2 in refs.items():
                self.clip_ref.setdefault(rk, s2)
        return out

    # -- one insertion -----------------------------------------------------------------------------------
    def _check_part(self, part):
        """The part check at the check frequency, level 0.6 V, bias 0 (R6.6 item 3a): the autoranged
        |Z_nom| against the stated value; the prompt repeats on a miss, at most CHECK_TRIES times."""
        fi = self.plan.check_fi
        tol = CHECK_TOL_STATED if part.kind in ('anchor', 'sum') else CHECK_TOL_LOOSE
        want = nominal_z(part, fi)
        z = None
        again = False
        for k in range(CHECK_TRIES):
            w_enter = self._ask(part, again)
            self.ctx.update(fi=fi, level=LEVEL_WORD, step='check', lock=None)
            ref = self._ref(self._point(fi, LEVEL_WORD), w_enter)
            v, rec = self._reading(ref, self.plan.t_auto, 'auto', fi, LEVEL_WORD, part)
            self._measure()
            z = abs(complex(rec.z_re, rec.z_im)) if rec is not None and math.isfinite(rec.z_re) else None
            dev = z / want - 1.0 if z else None
            self._log(event='part check', part=part.name, verdict=v, ohm=z, want=want, dev=dev, tol=tol)
            if v == 'kept' and dev is not None and abs(dev) <= tol:
                return
            again = True
        raise Aborted('%s: the part check failed %d times (|Z| %s, %.6g ohm expected within %g)'
                      % (part.name, CHECK_TRIES, z, want, tol))

    def _auto(self, part, fi, bias):
        """The autoranged record at (fi, the level word, bias), appended to autos8; None when not kept."""
        li = LEVEL_WORD_BIAS if bias else LEVEL_WORD
        self.ctx.update(fi=fi, bias=bias, step='auto', lock=None)
        if self.locked:
            self._release()
        self._set('frequency', fi)
        self._set('level', li)
        ref = self._raw()[0].window
        rec = None
        for _ in range(2):
            w, hx = self._wait(ref, self.plan.t_auto)
            if w is None:
                break
            ref = w.window
            v = judge(w, 'auto', fi, self.lbits[li], self.bbits[bias])
            self._decide(v, w, hx)
            if v == 'kept':
                rec = w
                break
        if rec is None:
            self._log(event='no autoranged record', part=part.name, fi=fi, bias=bias)
            return None
        a = {'part': part.name, 'fi': fi, 'bias': bias, 'c5': rec.c5, 'c6': rec.c6, 'c8': rec.c8, 'a_v': rec.a_v,
             'a_i': rec.a_i, 'level': lc1020e._f32(self.lbits[li]), 'z_re': rec.z_re, 'z_im': rec.z_im,
             'window': rec.window, 's2v': rec.sig2_v, 's2i': rec.sig2_i, 'n': rec.n, 'ref_i': rec.ref_i,
             'round': self.round}
        self.autos8.append(a)
        return a

    def _set_bias(self, bias, fi):
        """LCR_SET of the level word and the bias (released), then STEADY (R6.6 item 5 [B2]): 4 consecutive
        kept windows with both midpoints within the BIAS limit of the previous one's, the mean of the last 3
        within 30 ppm / 30 urad of the 3 before; t_bias 34 s. Returns True when steady."""
        if self.locked:
            self._release()
        li = LEVEL_WORD_BIAS if bias else LEVEL_WORD
        if bias:
            self._set('level', li)
            self._set('bias', BIAS_INDEX)
            self.bias_changed = True
        else:
            self._set('bias', 0)
            self._set('level', li)
        self.ctx.update(step='steady', bias=bias, fi=fi, lock=None)
        ref = self._raw()[0].window
        t0 = self.clock.now()
        seq = []
        lim = self.bias_limit
        while self.clock.now() - t0 < T_BIAS:
            rec, hx = self._wait(ref, T_BIAS)
            if rec is None:
                break
            ref = rec.window
            v = judge(rec, 'auto', fi, self.lbits[li], self.bbits[bias])
            self._decide(v, rec, hx)
            if v != 'kept':
                seq = []
                continue
            if seq and (abs(rec.adc1[2] - seq[-1].adc1[2]) > lim or abs(rec.adc2[2] - seq[-1].adc2[2]) > lim):
                seq = []
            seq.append(rec)
            if len(seq) >= STEADY_N:
                lz = [math.log(abs(complex(r.z_re, r.z_im))) for r in seq[-STEADY_N:]]
                pz = [math.atan2(r.z_im, r.z_re) for r in seq[-STEADY_N:]]
                if (abs(sum(lz[1:]) / 3.0 - sum(lz[:3]) / 3.0) <= STEADY_TOL
                        and abs(sum(pz[1:]) / 3.0 - sum(pz[:3]) / 3.0) <= STEADY_TOL):
                    self._log(event='steady', bias=bias, fi=fi, after=round(self.clock.now() - t0, 3))
                    return True
        self._log(event='bias transient did not end in t_bias', bias=bias, fi=fi)
        return False

    def _h1(self, part, auto):
        """H1 heating dwell (R8c.9 item 4): the in-band cell of the autoranged pair at 1.1 V nearest the
        band middle, OCAL_LEVEL 0.05 then 1.1 V, 60 windows; a fitted change above 30 ppm stops the run
        before the part's sweeps."""
        fi = self.plan.check_fi
        v0, i0 = per_volt(auto, auto['c8'])
        lo, hi = ocal_fit.BAND8
        mid = math.sqrt(lo * hi)
        inb = [(c5, c6) for c5 in range(8) for c6 in range(8) if lo <= v0 * DRIVE_MAX * 2 ** c5 <= hi
               and lo <= i0 * DRIVE_MAX * 2 ** c6 <= hi]
        if not inb:
            raise Stopped('H1 %s: no in-band cell at 1.1 V' % part.name)
        c5, c6 = min(inb, key=lambda c: abs(math.log(v0 * DRIVE_MAX * 2 ** c[0] / mid))
                     + abs(math.log(i0 * DRIVE_MAX * 2 ** c[1] / mid)))
        cell = (auto['c8'], c6, c5)
        self.ctx.update(fi=fi, bias=0, step='h1', lock=[c5, c6, auto['c8']])
        if self.locked:
            self._release()
        self._set('frequency', fi)
        self._set('level', LEVEL_WORD)
        self._lock(cell)
        self._olevel(DRIVE_MIN)
        ref = self._olevel(DRIVE_MAX).window
        self.step_id += 1
        self.epoch += 1
        meta = {'fi': fi, 'bias': 0, 'part': part.name, 'kind': 'h1', 'step': self.step_id, 'sweep': -1,
                'epoch': self.epoch, 'dir': '', 'drive': DRIVE_MAX, 'round': self.round}
        got, times, _ = self._windows(cell, H1_WINDOWS, ref, DRIVE_MAX, fi, LEVEL_WORD, 0,
                                      limit=self.plan.t_cell * (H1_WINDOWS + 2))
        self._release()
        if len(got) < 10:
            raise Stopped('H1 %s: %d windows at 1.1 V, too few for the trend' % (part.name, len(got)))
        self._keep8(got, times, meta)
        ys = [ocal_fit.window_y(w)[0] for w in self.wins8[-len(got):]]
        tf = trend_fit(times, ys)
        res = {'part': part.name, 'windows': len(got), 'change_ppm': tf['change'] * 1e6, 'se_ppm': tf['se'] * 1e6,
               'model': tf['model'], 'p': tf['p'], 'p_family': tf['p_family'], 'significant': tf['significant']}
        self.h1.append(res)
        self._log(event='h1', **res)
        # [R3 fix] the 30 ppm limit acts on a significant trend only (Sidak over the models at ALPHA); a
        # trend inside the window scatter is reported with its SE and does not stop the run
        if tf['significant'] and abs(tf['change']) > H1_LIMIT:
            raise Stopped('H1 heating: %s changed %.1f +- %.1f ppm over the 1.1 V dwell (%s, p %.3g over the %d '
                          'models), more than %.0f ppm: the run stops before its sweeps; fix the part more firmly or '
                          'replace it, then resume' % (part.name, tf['change'] * 1e6, tf['se'] * 1e6, tf['model'],
                                                       tf['p_family'], 1 + len(H1_TAUS), H1_LIMIT * 1e6))

    def _sweeps(self, part, fi, bias, pairs, only_cells=None, ladder=LADDER, targeted=True, after_first=None):
        """The four sweeps of the part's pairs at (fi, bias) (clip stop on the up sweeps), each followed
        by the targeted steps and the I0 bisection assigned to these pairs."""
        n0 = self.n0_of(fi)
        cands = self.cands(fi)
        tplan = targeted_plan(cands, n0) if targeted else {}
        bplan = bisect_plan(cands) if targeted else {}
        mine = {pr for pr in cands if pr[0] == part.name and pr[1] in pairs}
        for r, d in enumerate(SWEEP_DIRS):
            for pr in sorted(mine):
                v0, i0 = cands[pr]
                pp = plan_pair(v0, i0, n0, ladder)
                key = (fi, bias, pr[0], pr[1])
                top = self.clip_max.get(key, len(ladder) - 1)
                ks = sorted(k for k in pp if k <= top)
                if d == 'down':
                    ks = ks[::-1]
                for k in ks:
                    cells = [c for c in pp[k] if only_cells is None or c in only_cells]
                    if not cells:
                        continue
                    res = self._step(part, pr[1], ladder[k], cells, fi, bias, 'ladder', r, d, clip_key=key)
                    if res['clip'] and d == 'up':
                        self.clip_max[key] = k - 1
                        self.stops.append({'pair': list(pr), 'fi': fi, 'bias': bias, 'sweep': r, 'drive': ladder[k],
                                           'why': res['clip']})
                        self._log(event='clip stop', pair=list(pr), fi=fi, bias=bias, drive=ladder[k], why=res['clip'])
                        break
            for (ch, code, kind), (pr, a, cell) in sorted(tplan.items()):
                if pr in mine:
                    self._step(part, pr[1], a, [cell], fi, bias, kind, r, d)
            for c8, (pr, a0, c5) in sorted(bplan.items()):
                if pr in mine:
                    self._bisect(part, c8, a0, c5, fi, bias, r, d)
            if r == 0 and after_first is not None:
                after_first()

    def _bisect(self, part, c8, a0, c5, fi, bias, r, d):
        """I0 at c8 under the lock (a forced range): the top step repeated with drives x 2^(1/12) up to
        the overload set, then five halvings between the last clean and the first overloaded drive."""
        good, bad = None, None
        a = a0
        while a <= DRIVE_MAX + 1e-12:
            res = self._step(part, c8, a, [(c5, 0)], fi, bias, 'bisect', r, d)
            if res['overload'] or not res['kept']:
                bad = a
                break
            good = a
            a *= BISECT_RATIO
        if bad is None:
            self._log(event='bisect', c8=c8, fi=fi, bias=bias, result='no overload up to %.3g V' % DRIVE_MAX)
            return
        lo = good if good is not None else a0 / BISECT_RATIO
        hi = bad
        for _ in range(BISECT_HALVINGS):
            m = 0.5 * (lo + hi)
            res = self._step(part, c8, m, [(c5, 0)], fi, bias, 'bisect', r, d)
            if res['overload'] or not res['kept']:
                hi = m
            else:
                lo = m
        self._log(event='bisect', c8=c8, fi=fi, bias=bias, edge=[lo, hi])

    def _single(self, part):
        """A single part's insertion: the part check, H1 (100R, 10R, 1R), the autoranged record at every
        fi, then per fi the sweeps at bias 0 (the noise re-check after the first up sweep) and the same
        under bias 0.5 V (R8b.5)."""
        self._check_part(part)
        autos = {}
        for fi in self.plan.fis:
            a = self._auto(part, fi, 0)
            if a is not None:
                autos[fi] = a
                v0, i0 = per_volt(a, a['c8'])
                self.read8[(part.name, fi)] = (v0, i0, a['c8'])
        role = part.role or ('100R' if part.kind == 'anchor' and abs(math.log10(part.value / 100.0)) < 0.3 else None)
        if role in H1_ROLES and self.plan.check_fi in autos:
            self._h1(part, autos[self.plan.check_fi])
        for fi in self.plan.fis:
            a = autos.get(fi)
            if a is None:
                continue
            pairs = pair_c8s(part, a['c8'])
            if self.locked:
                self._release()
            self._set('frequency', fi)
            self._set('level', LEVEL_WORD)

            def recheck(fi=fi):
                if self.locked:
                    self._release()
                self.noise_update(fi)
                self.planner(fi)
            self._sweeps(part, fi, 0, pairs, after_first=recheck)
            if self.locked:
                self._release()
            self._expect8(fi, LEVEL_WORD, 0)
            if self.plan.bias:
                if self._set_bias(1, fi):
                    self._auto(part, fi, 1)
                    self._sweeps(part, fi, 1, pairs)
                    if self.locked:
                        self._release()
                    self._expect8(fi, LEVEL_WORD_BIAS, 1)
                else:
                    self.stops.append({'part': part.name, 'fi': fi, 'bias': 1, 'why': 'bias transient did not end in t_bias'})
                self._set_bias(0, fi)

    def _once(self, part):
        """A sum (every fi) or the capacitor (the check frequency only): the autoranged c8, one up sweep."""
        self._check_part(part)
        fis = self.plan.fis if part.kind == 'sum' else (self.plan.check_fi,)
        kind = 'sum' if part.kind == 'sum' else 'cap'
        for fi in fis:
            a = self._auto(part, fi, 0)
            if a is None:
                continue
            v0, i0 = per_volt(a, a['c8'])
            pp = plan_pair(v0, i0, self.n0_of(fi))
            if self.locked:
                self._release()
            self._set('frequency', fi)
            self._set('level', LEVEL_WORD)
            for k in sorted(pp):
                self._step(part, a['c8'], LADDER[k], pp[k], fi, 0, kind, -1, 'up')
            if self.locked:
                self._release()
            self._expect8(fi, LEVEL_WORD, 0)

    def _keep(self, rec, fi, li, part, auto=False, bridge=False):
        """The terminal windows of the base Collector's _terminal as revision-8 RUNFILE windows."""
        if part.kind in ('short', 'open'):
            self.lock_id += 1
            self.wins8.append(entry8(rec, {'fi': fi, 'bias': 0, 'part': part.name, 'kind': 'terminal',
                                           'lock': self.lock_id, 'step': -1, 'sweep': -1, 'epoch': self.epoch,
                                           'dir': '', 'drive': 0.0, 'round': self.round, 'insertion': part.insertion,
                                           'level': li, 't': round(self.clock.now(), 4)}))
        else:
            Collector._keep(self, rec, fi, li, part, auto, bridge)

    def insertion(self, part):
        """One insertion: its windows and autoranged records go to wins8 / autos8."""
        self.ctx = {'part': part.name, 'insertion': part.insertion}
        if part.single():
            self._single(part)
        elif part.kind in ('sum', 'capacitor'):
            self._once(part)
        else:
            self._terminal(part)
        if self.locked:
            self._release()

    # -- files ---------------------------------------------------------------------------------------
    def _log_digest(self):
        d = getattr(self.log, 'digest', None)
        if d is not None:
            return d()
        return hashlib.sha256(json.dumps(getattr(self.log, 'lines', []), sort_keys=True).encode()).hexdigest()

    def _write_insertion(self, base, idx, part):
        """<stamp>-ins<NN>.json (mode x), then the state file (a temporary name, os.replace) (R8c.7 items
        1, 2). A stop between the two leaves an insertion file the state does not name: ignored, the
        insertion is collected again."""
        stem = '%s-ins%02d%s' % (base, idx, '-r%d' % self.round if self.round else '')
        name = stem + '.json'
        k = 2
        while os.path.exists(name):          # an insertion file the state does not name (a stop between)
            name = '%s-%d.json' % (stem, k)
            k += 1
        doc = {'index': idx, 'part': part.as_dict(), 'round': self.round, 'windows': self.wins8, 'autos': self.autos8,
               'noise': {str(k): {'n0': {'%s%d' % kk: vv for kk, vv in v['n0'].items()}, 'kappa2': v['kappa2']}
                         for k, v in sorted(self.noise.items())},
               'plan': {'sha256': self.plan.digest(),
                        'raised': [[k[0], k[1], k[2], v] for k, v in sorted(self.raised.items())],
                        'clip_max': [list(k) + [v] for k, v in sorted(self.clip_max.items())]},
               'stops': self.stops, 'h1': self.h1, 'raw_log_sha256': self._log_digest(),
               'remeasured': sorted(self.remeasured)}
        text = json.dumps(doc, sort_keys=True, allow_nan=False)
        with open(name, 'x') as fh:
            fh.write(text)
        sha = hashlib.sha256(text.encode()).hexdigest()
        self.state['insertions'].append({'index': idx, 'part': part.name, 'file': os.path.basename(name), 'sha256': sha,
                                         'round': self.round, '_windows': list(self.wins8), '_autos': list(self.autos8)})
        self._save_state(base)
        self.wins8, self.autos8, self.stops, self.h1 = [], [], [], []
        return name

    def _save_state(self, base):
        st = {k: v for k, v in self.state.items() if k != 'insertions'}
        st['insertions'] = [{k: v for k, v in i.items() if not k.startswith('_')} for i in self.state['insertions']]
        tmp = base + '-state.json.tmp'
        with open(tmp, 'w') as fh:
            json.dump(st, fh, sort_keys=True, indent=1, allow_nan=False)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, base + '-state.json')

    def new_state(self, base):
        oi = self.m.ocal_info()
        self.state = {'uid': self.uid, 'firmware': self.info.firmware, 'capabilities': self.info.capabilities,
                      'parts': [p.as_dict() for p in self.plan.parts], 'plan_sha256': self.plan.digest(),
                      'ocal_crc': oi.crc, 'backups': [os.path.basename(p) for p in self.backups],
                      'base': os.path.basename(base), 'approved_h': self.plan.approved_h, 'insertions': []}
        self._save_state(base)

    # -- resume ----------------------------------------------------------------------------------------
    def resume_check(self, outdir, state):
        """R8c.7 item 3: refused (Refused; nothing sent but INFO and OCAL_INFO) when the UID, firmware,
        capabilities, plan hash or active record CRC differ, or an insertion file's SHA-256 does not
        match. Then loads the insertion files (windows, records, noise, raised windows, clip limits)."""
        info = self.m.info()
        uid = info.uid.hex().upper()
        why = []
        if uid != state['uid']:
            why.append('UID %s, the state has %s' % (uid, state['uid']))
        if info.firmware != state['firmware']:
            why.append('firmware %s, the state has %s' % (info.firmware, state['firmware']))
        if info.capabilities != state['capabilities']:
            why.append('capabilities 0x%08X, the state has 0x%08X' % (info.capabilities, state['capabilities']))
        if self.plan.digest() != state['plan_sha256']:
            why.append('the plan differs from the state\'s (parts, frequencies or windows)')
        oi = self.m.ocal_info()
        if oi.crc != state['ocal_crc']:
            why.append('active OCAL record CRC 0x%08X, the state has 0x%08X' % (oi.crc, state['ocal_crc']))
        loaded = []
        for ins in state['insertions']:
            path = os.path.join(outdir, ins['file'])
            try:
                with open(path) as fh:
                    text = fh.read()
            except OSError as e:
                why.append('%s: %s' % (ins['file'], e))
                continue
            if hashlib.sha256(text.encode()).hexdigest() != ins['sha256']:
                why.append('%s: SHA-256 differs from the state\'s' % ins['file'])
                continue
            loaded.append((ins, json.loads(text)))
        if why:
            raise Refused('resume refused: ' + '; '.join(why))
        for ins, doc in loaded:
            ins['_windows'] = doc['windows']
            ins['_autos'] = doc['autos']
            for a in doc['autos']:
                if a['bias'] == 0:
                    v0, i0 = per_volt(a, a['c8'])
                    self.read8[(a['part'], a['fi'])] = (v0, i0, a['c8'])
            for fi, c5, c6, w in doc['plan']['raised']:
                self.raised[(fi, c5, c6)] = w
            for row in doc['plan']['clip_max']:
                self.clip_max[tuple(row[:4])] = row[4]
            for k, v in doc['noise'].items():
                self.noise[int(k)] = {'n0': {(kk[0], int(kk[1:])): vv for kk, vv in v['n0'].items()},
                                      'kappa2': v['kappa2']}
            self.remeasured |= set(doc.get('remeasured', []))
            for w in doc['windows']:
                if w['kind'] in ocal_fit.STAGE1_KINDS and w['bias'] == 0:
                    self.kept_all.setdefault(w['fi'], set()).add((w['c8'], w['c6'], w['c5']))
            self.lock_id = max([self.lock_id] + [w['lock'] for w in doc['windows']])
            self.step_id = max([self.step_id] + [w['step'] for w in doc['windows']])
            self.epoch = max([self.epoch] + [w['epoch'] for w in doc['windows']])
        self.info, self.uid = info, uid
        self.state = state
        self.round = max([0] + [i.get('round', 0) for i in state['insertions']])
        return loaded

    def warmup(self, ref_part):
        """R8c.7 items 4, 5: the 1K autoranged at the check frequency every 60 s until the meter has been
        on 30 min (STATE time) and the last five lie within 30 ppm of their mean (at most 90 min); then the
        link check at every fi against the first insertion's records (3 SE or 30 ppm), repeated once after
        the rest of the 90 min; a failure stops the run."""
        self._check_part(ref_part)
        fi = self.plan.check_fi
        t0 = self.clock.now()
        vals = []
        first = {a['fi']: a for ins in self.state['insertions'] for a in ins.get('_autos', [])
                 if a['part'] == ref_part.name and a['bias'] == 0 and a.get('round', 0) == 0}
        ready = False
        while self.clock.now() - t0 < WARM_MAX_S:
            a = self._auto(ref_part, fi, 0)
            st = self._state()
            if a is not None:
                vals.append(math.log(math.hypot(a['z_re'], a['z_im'])))
            last = vals[-WARM_N:]
            if (st.time / 1000.0 >= WARM_S and len(last) == WARM_N
                    and max(abs(v - sum(last) / WARM_N) for v in last) <= WARM_TOL):
                ready = True
                break
            self.clock.sleep(WARM_PERIOD)
        rel = ['%.1f' % ((v - vals[0]) * 1e6) for v in vals]
        self._log(event='warm-up', ready=ready, readings_ppm=rel)
        if not ready:
            raise Stopped('warm-up: no five readings within %.0f ppm after %.0f min (ppm from the first: %s)'
                          % (WARM_TOL * 1e6, WARM_MAX_S / 60.0, ', '.join(rel)))
        bad = []
        for attempt in range(2):
            bad = []
            for f in self.plan.fis:
                a = self._auto(ref_part, f, 0)
                b = first.get(f)
                if a is None or b is None:
                    bad.append('fi %d: no record' % f)
                    continue
                za, zb = complex(a['z_re'], a['z_im']), complex(b['z_re'], b['z_im'])
                se = math.sqrt(sum(ocal_fit.window_var({'s2v': x['s2v'], 's2i': x['s2i'], 'n': x['n'], 'a_v': x['a_v'],
                                                        'a_i': x['a_i']}) for x in (a, b)))
                lim = max(LINK_K * se, LINK_TOL)
                dm = math.log(abs(za) / abs(zb))
                q = za / zb
                dp = math.atan2(q.imag, q.real)
                if abs(dm) > lim or abs(dp) > lim:
                    bad.append('fi %d: %+.1f ppm / %+.1f urad (limit %.1f)' % (f, dm * 1e6, dp * 1e6, lim * 1e6))
            self._log(event='link check', attempt=attempt, bad=bad)
            if not bad:
                self.autos8 = []                 # the warm-up records are not the run's
                return
            if attempt == 0:
                while self.clock.now() - t0 < WARM_MAX_S:
                    self._auto(ref_part, fi, 0)
                    self.clock.sleep(WARM_PERIOD)
        raise Stopped('link check: the 1K differs from its first insertion (%s); the meter has changed between the '
                      'sessions, the owner decides' % '; '.join(bad))

    # -- the run ---------------------------------------------------------------------------------------
    def run8(self, outdir, stamp, state=None):
        """The whole sweep run (with state: its continuation after resume_check); the restore runs in
        `finally`. Returns the RUNFILE dict when every insertion is done; raises Stopped or Aborted."""
        if self.found is None:
            raise RuntimeError('check() first')
        base = os.path.join(outdir, state['base'] if state else 'LC1020E-%s-%s' % (self.uid, stamp))
        try:
            try:
                oi = self.m.ocal_info()
                if state is None:
                    self.new_state(base)
                slots = b''
                for b in self.state['backups']:
                    if b.endswith('.ocal'):
                        with open(os.path.join(outdir, b), 'rb') as fh:
                            slots += fh.read()
                self.active = lc1020e.active_record(oi, slots) if len(slots) == 0x4000 else None
                if self.active is not None:
                    try:
                        secs = dict(lc1020e.parse_record(self.active)[1])
                    except ValueError as e:
                        raise Aborted('the active record does not parse: %s' % e)
                    if lc1020e.SID_BIAS in secs:
                        self.bias_limit = struct.unpack_from('<H', secs[lc1020e.SID_BIAS], 0)[0]
                self._log(event='active record', bytes=len(self.active) if self.active else 0, crc=oi.crc)
                self._prepare()
                done = {i['index'] for i in self.state['insertions'] if i.get('round', 0) == 0}
                if state is not None:
                    self.warmup(self.plan.parts[0])
                for idx, part in enumerate(self.plan.parts):
                    if idx in done:
                        continue
                    self.insertion(part)
                    self._write_insertion(base, idx, part)
                    if len([i for i in self.state['insertions'] if i.get('round', 0) == 0]) == RECHECK_INSERTIONS:
                        est = self.plan_time()
                        self._log(event='time check', estimate_h=est / 3600.0, approved_h=self.plan.approved_h)
                        if est > self.plan.approved_h * 3600.0 * STOP_FACTOR:
                            raise Stopped('D32: with the noise of the first insertions the singles need about %.1f h, '
                                          'more than the approved %.1f h by more than 10 %%; the insertion files are '
                                          'kept: approve the time (--approved-hours) and resume'
                                          % (est / 3600.0, self.plan.approved_h))
                if self.remeasure:
                    self._remeasure(base)
                self.ctx = {'step': 'end'}
                uid = self.m.info().uid.hex().upper()
                if uid != self.uid:
                    raise Aborted('INFO UID %s at the end, %s at the start' % (uid, self.uid))
            except KeyboardInterrupt:
                self.abort = 'interrupted'
            except Stopped as e:
                self.abort = str(e)
                self.stopped = True
            except (Aborted, NotAllowed) as e:
                self.abort = str(e)
            except lc1020e.MeterError as e:
                self.abort = 'request error: %s' % e
        finally:
            with self.shield():
                self.restore()
        if self.abort:
            self._log(event='aborted', reason=self.abort, restore_failures=self.restore_failures)
            if self.stopped:
                raise Stopped(self.abort)
            raise Aborted(self.abort)
        return self.runfile8()

    def runfile8(self):
        """The final RUNFILE: the insertion files' windows and records merged in order (R8c.7 item 6)."""
        wins, autos = [], []
        for ins in self.state['insertions']:
            wins += ins.get('_windows', [])
            autos += ins.get('_autos', [])
        parts = {p.name: {'kind': p.kind, 'value': p.value, 'uncertainty': p.uncertainty, 'sum_of': p.sum_of}
                 for p in self.plan.parts if p.kind not in ('short', 'open')}
        return {'format': 'ocal8', 'parts': parts, 'windows': wins, 'autos': autos,
                'active_record': self.active.hex() if self.active else None, 'remeasured': sorted(self.remeasured),
                'meta': {'time': int(self.unix_time) & MASK32, 'note': self.note},
                'collector': {'uid': self.uid, 'firmware': self.info.firmware, 'capabilities': self.info.capabilities,
                              'plan': self.plan.as_dict(), 'found': self.found, 'backups': self.state['backups'],
                              'insertions': [{k: v for k, v in i.items() if not k.startswith('_')}
                                             for i in self.state['insertions']]}}

    # -- re-measurement (R8b.4) -----------------------------------------------------------------------
    def _remeasure(self, base):
        """The fit's re-measure items (ocal_fit --report JSON, 'remeasure' per fi, each with its fi): per
        part named, one re-insertion (round r), at each item's fi: 'sweeps' (the pairs, 4 sweeps; warm_s
        at the fi first), 'bias' (the bias sweeps), 'cells' (those cells at that many windows), 'ladder6'
        (the ladder 2^(1/6)), 'sum' (one up sweep), 'targeted' (the targeted steps of the codes);
        'none' items are reported only."""
        self.round = max([0] + [i.get('round', 0) for i in self.state['insertions']]) + 1
        byname = {p.name: p for p in self.plan.parts}
        order = [p.name for p in self.plan.parts]
        work = {}
        for it in self.remeasure:
            parts = list(it.get('parts') or [])
            if it['what'] == 'targeted':
                tp = targeted_plan(self.cands(it['fi']), self.n0_of(it['fi']))
                for code in it.get('codes', []):
                    for kind in ('top', 'floor'):
                        e = tp.get((code[0], int(code[1:]), kind))
                        if e:
                            parts.append(e[0][0])
            for p in parts:
                if p in byname and it['what'] != 'none':
                    work.setdefault(p, []).append(it)
        idx = len(self.plan.parts)
        for name in sorted(work, key=order.index):
            part = byname[name]
            self.ctx = {'part': name, 'insertion': part.insertion, 'round': self.round}
            self._check_part(part)
            for it in work[name]:
                fi = it['fi']
                a = self._auto(part, fi, 0)
                if a is None:
                    continue
                v0, i0 = per_volt(a, a['c8'])
                self.read8[(name, fi)] = (v0, i0, a['c8'])
                pairs = [p[1] for p in it.get('pairs', []) if p[0] == name] or pair_c8s(part, a['c8'])
                if self.locked:
                    self._release()
                self._set('frequency', fi)
                self._set('level', LEVEL_WORD)
                if it.get('warm_s'):
                    t0 = self.clock.now()
                    while self.clock.now() - t0 < it['warm_s']:
                        self._raw()
                        self.clock.sleep(WARM_PERIOD)
                what = it['what']
                if what == 'sweeps':
                    self._sweeps(part, fi, 0, pairs)
                elif what == 'bias':
                    if self._set_bias(1, fi):
                        self._auto(part, fi, 1)
                        self._sweeps(part, fi, 1, pairs)
                    self._set_bias(0, fi)
                elif what == 'cells':
                    cells = {(int(c[1]), int(c[3])) for c in it.get('lock_cells', [])}
                    old = dict(self.raised)
                    for (c5, c6) in cells:
                        self.raised[(fi, c5, c6)] = it.get('windows') or RAISE_STEPS[-1]
                    self._sweeps(part, fi, 0, pairs, only_cells=cells, targeted=False)
                    self.raised = old
                elif what == 'ladder6':
                    self._sweeps(part, fi, 0, pairs, ladder=LADDER6, targeted=False)
                elif what == 'sum':
                    pp = plan_pair(v0, i0, self.n0_of(fi))
                    for k in sorted(pp):
                        self._step(part, a['c8'], LADDER[k], pp[k], fi, 0, 'sum', -1, 'up')
                elif what == 'targeted':
                    tp = targeted_plan(self.cands(fi), self.n0_of(fi))
                    for code in it.get('codes', []):
                        for kind in ('top', 'floor'):
                            e = tp.get((code[0], int(code[1:]), kind))
                            if e and e[0][0] == name:
                                for r, d in enumerate(SWEEP_DIRS):
                                    self._step(part, e[0][1], e[1], [e[2]], fi, 0, kind, r, d)
                self.remeasured.add(fi)
                if self.locked:
                    self._release()
            self._write_insertion(base, idx, part)
            idx += 1


# ---------------------------------------------------------------------------------------------
# command line
# ---------------------------------------------------------------------------------------------

class JsonLog(object):
    """One JSON line per write, flushed; lines written before open() are kept and written then."""

    def __init__(self):
        self.fh = None
        self.pending = []

    def open(self, path):
        self.fh = open(path, 'x')
        for d in self.pending:
            self._put(d)
        self.pending = []

    def _put(self, d):
        self.fh.write(json.dumps(d, sort_keys=True, allow_nan=False) + '\n')
        self.fh.flush()

    def write(self, d):
        if self.fh is None:
            self.pending.append(d)
        else:
            self._put(d)

    def close(self):
        if self.fh is not None:
            self.fh.close()

    def digest(self):
        """SHA-256 of the log file so far (the lines held before open() included once it is open)."""
        if self.fh is None:
            return hashlib.sha256(''.join(json.dumps(d, sort_keys=True, allow_nan=False) + '\n'
                                          for d in self.pending).encode()).hexdigest()
        self.fh.flush()
        with open(self.fh.name, 'rb') as fh:
            return hashlib.sha256(fh.read()).hexdigest()


class RealClock(object):
    def __init__(self):
        import time
        self._t = time

    def now(self):
        return self._t.monotonic()

    def sleep(self, s):
        self._t.sleep(s)


@contextlib.contextmanager
def sigint_blocked():
    """SIGINT ignored for the restore (a second Ctrl-C must not cut it)."""
    old = signal.signal(signal.SIGINT, signal.SIG_IGN)
    try:
        yield
    finally:
        signal.signal(signal.SIGINT, old)


def make_ask(where):
    """The prompt of the command line; where = {NAME: text} from --where (where a resistor is taken,
    e.g. the two binding posts of a series chain)."""
    def ask_part(part, again):
        if part.kind == 'resistor':
            what = '%s %s in the terminals' % ('re-insert' if again else 'insert', part.label())
            if part.name in where:
                what += ' (%s)' % where[part.name]
        elif part.kind == 'short':
            what = 'insert the short bar (insertion %d)' % part.insertion
        else:
            what = 'remove every part: open terminals'
        input('%s, then press Enter: ' % what)
    return ask_part


def make_ask8(where):
    """The prompt of the sweep run (Part8): the part and where it is taken (--where); the 1 ohm and 10
    ohm soldered or screwed, no spring clips; nothing touched during the insertion (R8c.9 item 5)."""
    def ask_part(part, again):
        if part.kind == 'short':
            what = 'insert the short bar (insertion %d)' % part.insertion
        elif part.kind == 'open':
            what = 'remove every part: open terminals'
        else:
            what = '%s %s in the terminals' % ('re-insert' if again else 'insert', part.label())
            if part.name in where:
                what += ' (%s)' % where[part.name]
            if part.role in ('1R', '10R', '0R1'):
                what += '; soldered or screwed with short leads, no spring clips'
        input('%s; do not touch the leads or the part until the next prompt; then press Enter: ' % what)
    return ask_part


def _named(ap, opt, items, conv):
    out = []
    for s in items:
        name, sep, val = s.partition('=')
        try:
            v = conv(val)
        except ValueError:
            v = None
        if not sep or not name or v is None:
            ap.error('%s %r: NAME=VALUE' % (opt, s))
        out.append((name, v))
    return out


def _pos(val):
    v = float(val)
    if not (math.isfinite(v) and v > 0):
        raise ValueError(val)
    return v


def _sum_of(val):
    a, sep, b = val.partition('+')
    if not sep or not a or not b:
        raise ValueError(val)
    return [a, b]


def parse_args(argv):
    ap = argparse.ArgumentParser(description='host collector of the own calibration area (the calibration run)')
    ap.add_argument('outdir', metavar='OUTDIR')
    ap.add_argument('--resistor', action='append', default=[], metavar='NAME=OHMS')
    ap.add_argument('--uncertainty', type=float, default=0.001)
    ap.add_argument('--note')
    ap.add_argument('--port')
    ap.add_argument('--where', action='append', default=[], metavar='NAME=TEXT')
    ap.add_argument('--visits', action='store_true', help='the revision-5 run (no sweeps, GAIN only)')
    ap.add_argument('--coverage', action='append', default=[], metavar='NAME=OHMS',
                    help='sweep run: 1 ohm, 10 ohm, 1 Mohm, 10 Mohm (and 0.1 ohm), not anchors')
    ap.add_argument('--sum', action='append', default=[], metavar='NAME=A+B', help='sweep run: a series sum, held out')
    ap.add_argument('--capacitor', action='append', default=[], metavar='NAME=FARAD', help='sweep run: report only')
    ap.add_argument('--approved-hours', type=float, default=None, help='sweep run: approved meter time (D31, 78)')
    ap.add_argument('--resume', metavar='STATE', help='sweep run: continue from the state file')
    ap.add_argument('--remeasure', metavar='REPORT', help='sweep run with --resume: the fit report (JSON) lists')
    a = ap.parse_args(argv)
    res = []
    for s in a.resistor:
        name, sep, val = s.partition('=')
        try:
            v = float(val)
        except ValueError:
            v = float('nan')
        if not sep or not name or not (math.isfinite(v) and v > 0):
            ap.error('--resistor %r: NAME=OHMS with OHMS finite > 0' % s)
        res.append((name, v))
    a.coverage_parts = _named(ap, '--coverage', a.coverage, _pos)
    a.sum_parts = _named(ap, '--sum', a.sum, _sum_of)
    a.cap_parts = _named(ap, '--capacitor', a.capacitor, _pos)
    names = [n for n, _ in res]
    allnames = names + [n for n, _ in a.coverage_parts + a.sum_parts + a.cap_parts]
    if not res or len(set(allnames)) != len(allnames) or any(n in ('short', 'open') for n in allnames):
        ap.error('--resistor at least once; every NAME unique, not short / open')
    if a.visits and (a.coverage_parts or a.sum_parts or a.cap_parts or a.resume or a.remeasure):
        ap.error('--visits takes --resistor parts only')
    if a.remeasure and not a.resume:
        ap.error('--remeasure needs --resume STATE')
    for n, (x, y) in a.sum_parts:
        if x not in names + [m for m, _ in a.coverage_parts] or y not in names + [m for m, _ in a.coverage_parts]:
            ap.error('--sum %s: A and B are --resistor or --coverage names' % n)
    a.where_map = {}
    for s in a.where:
        name, sep, text = s.partition('=')
        if not sep or name not in allnames or not text:
            ap.error('--where %r: NAME=TEXT with NAME one of the part names' % s)
        a.where_map[name] = text
    if not (math.isfinite(a.uncertainty) and a.uncertainty > 0):
        ap.error('--uncertainty finite > 0')
    if a.note is not None and (len(a.note) > 28 or not all(32 <= ord(c) < 127 for c in a.note)):
        ap.error('--note at most 28 printable ASCII characters')
    if a.approved_hours is not None and not (math.isfinite(a.approved_hours) and a.approved_hours > 0):
        ap.error('--approved-hours finite > 0')
    return a, res


def parts8(a, res):
    """The Part8 list of the command line."""
    val = dict(res + a.coverage_parts)
    out = [Part8(n, 'anchor', v, a.uncertainty, where=a.where_map.get(n, '')) for n, v in res]
    out += [Part8(n, 'coverage', v, 0.0, where=a.where_map.get(n, '')) for n, v in a.coverage_parts]
    out += [Part8(n, 'sum', val[s[0]] + val[s[1]], 0.0, sum_of=s, where=a.where_map.get(n, '')) for n, s in a.sum_parts]
    out += [Part8(n, 'capacitor', v, 0.0, where=a.where_map.get(n, '')) for n, v in a.cap_parts]
    return out


def main8(a, res):
    """The sweep run of the command line (OWN_CAL_DESIGN revision 8)."""
    import time
    stamp = time.strftime('%Y%m%d-%H%M%S')
    note = a.note if a.note is not None else 'ocal_run ' + stamp
    state = None
    outdir = a.outdir
    if a.resume:
        with open(a.resume) as fh:
            state = json.load(fh)
        outdir = os.path.dirname(os.path.abspath(a.resume))
    approved = a.approved_hours if a.approved_hours is not None else (state['approved_h'] if state else APPROVED_H)
    try:
        plan = Plan8(parts8(a, res), approved_h=approved)
    except ValueError as e:
        print('refused: %s' % e)
        return 1
    if not [p for p in plan.parts if p.kind == 'coverage' and p.role == '0R1']:
        print('no 0.1 ohm part: the listed shortfall applies (R8c.1), readings there get zeta nu only:')
        for line in shortfall_estimate(plan.parts):
            print('  ' + line)
    remeasure = []
    if a.remeasure:
        with open(a.remeasure) as fh:
            rep = json.load(fh)
        for k, v in rep.items():
            if k.isdigit():
                for it in v.get('remeasure', []):
                    remeasure.append(dict(it, fi=int(k)))
        print('re-measure items: %d' % len(remeasure))
    log = JsonLog()
    try:
        meter = lc1020e.Meter(port=a.port)
    except lc1020e.MeterError as e:
        print('no meter: %s' % e)
        return 1
    col = SweepCollector(meter, RealClock(), make_ask8(a.where_map), log, plan, note=note,
                         unix_time=int(time.time()), shield=sigint_blocked, remeasure=remeasure)
    try:
        try:
            if state is not None:
                col.resume_check(outdir, state)
                state['approved_h'] = approved
            info, st = col.check(outdir)
        except (Refused, lc1020e.MeterError) as e:
            print('refused: %s' % e)
            return 1
        print('meter %s, firmware %s; found frequency %d Hz, level index %d, bias index %d, range %d, speed %d'
              % (col.uid, info.firmware, st.frequency, col.found['level'], col.found['bias'], st.range, st.speed))
        if state is None:
            try:
                for path, text in col.backup(outdir, stamp):
                    print('backup %s: %s' % (path, text))
            except (OSError, lc1020e.MeterError) as e:
                print('backup failed, nothing changed: %s' % e)
                return 1
            base = os.path.join(outdir, 'LC1020E-%s-%s' % (col.uid, stamp))
            log.open(base + '-raw.jsonl')
        else:
            base = os.path.join(outdir, state['base'])
            log.open('%s-raw-%s.jsonl' % (base, stamp))
        try:
            run = col.run8(outdir, stamp, state)
        except Aborted as e:
            print('%s: %s' % ('stopped' if isinstance(e, Stopped) else 'aborted', e))
            for f in col.restore_failures:
                print('restore failed: %s' % f)
            print('state %s-state.json (resume with --resume); no RUNFILE yet' % base)
            return 1
        try:
            ocal_fit.parse_run8(run)
        except ValueError as e:
            print('RUNFILE refused by ocal_fit.parse_run8: %s' % e)
            return 1
        path = base + ('-run-r%d.json' % col.round if col.round else '-run.json')
        with open(path, 'x') as fh:
            json.dump(run, fh, indent=1, sort_keys=True, allow_nan=False)
        print('RUNFILE %s: %d windows; the fit follows (the meter is free now)' % (path, len(run['windows'])))
        rf = ocal_fit.fit_run8(run)
        for fi in range(6):
            f = rf.fits[fi]
            print('fi %d (%d Hz): %s%s' % (fi, FREQ_HZ[fi], f.status, '; ' + '; '.join(f.reasons) if f.reasons else ''))
        print('body: %s' % ('%d bytes' % len(rf.body) if rf.body else rf.why))
        print('full report and body: python3 -I tools/ocal_fit.py %s -o BODY --report REPORT.json' % path)
        for f in col.restore_failures:
            print('restore failed: %s' % f)
        return 1 if col.restore_failures else 0
    finally:
        log.close()
        meter.close()


def main(argv=None):
    import time
    a, res = parse_args(argv)
    if not a.visits:
        return main8(a, res)
    stamp = time.strftime('%Y%m%d-%H%M%S')
    note = a.note if a.note is not None else 'ocal_run ' + stamp
    plan = Plan(default_parts(res), uncertainty=a.uncertainty)
    log = JsonLog()
    try:
        meter = lc1020e.Meter(port=a.port)
    except lc1020e.MeterError as e:
        print('no meter: %s' % e)
        return 1
    col = Collector(meter, RealClock(), make_ask(a.where_map), log, plan, note=note, unix_time=int(time.time()),
                    shield=sigint_blocked)
    try:
        try:
            info, st = col.check(a.outdir)
        except (Refused, lc1020e.MeterError) as e:
            print('refused: %s' % e)
            return 1
        print('meter %s, firmware %s; found frequency %d Hz, level index %d, bias index %d, range %d, speed %d'
              % (col.uid, info.firmware, st.frequency, col.found['level'], col.found['bias'], st.range, st.speed))
        try:
            for path, text in col.backup(a.outdir, stamp):
                print('backup %s: %s' % (path, text))
        except (OSError, lc1020e.MeterError) as e:
            print('backup failed, nothing changed: %s' % e)
            return 1
        base = os.path.join(a.outdir, 'LC1020E-%s-%s' % (col.uid, stamp))
        log.open(base + '-raw.jsonl')
        try:
            run = col.run()
        except Aborted as e:
            print('aborted: %s' % e)
            for f in col.restore_failures:
                print('restore failed: %s' % f)
            print('raw log %s-raw.jsonl; no RUNFILE' % base)
            return 1
        for line in col.summary():
            print(line)
        run['collector']['raw_log'] = base + '-raw.jsonl'
        with open(base + '-run.json', 'x') as fh:
            json.dump(run, fh, indent=1, sort_keys=True, allow_nan=False)
        print('RUNFILE %s-run.json: %d windows' % (base, len(run['windows'])))
        lines, _ = fit_report(run)
        for line in lines:
            print(line)
        for f in col.restore_failures:
            print('restore failed: %s' % f)
        return 1 if col.restore_failures else 0
    finally:
        log.close()
        meter.close()


if __name__ == '__main__':
    sys.exit(main())
