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
"""

import argparse
import contextlib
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
    if rule in ('auto', 'neighbour', 'bridge') and rec.cls_ != 1:
        why.append('class %d' % rec.cls_)
    if rule in ('neighbour', 'bridge') and math.isfinite(rec.a_v) and math.isfinite(rec.a_i) \
            and (rec.a_v < keep_min or rec.a_i < keep_min):
        why.append('A_V %.1f / A_I %.1f below %g' % (rec.a_v, rec.a_i, keep_min))
    return 'rejected: ' + '; '.join(why) if why else 'kept'


def entry(rec, fi, li, part, auto, bridge=False):
    """The RUNFILE window of a kept record (field mapping)."""
    d = {'fi': fi, 'level': li, 'c5': rec.c5, 'c6': rec.c6, 'c8': rec.c8,
         'znom_re': rec.z_re, 'znom_im': rec.z_im, 'a_v': rec.a_v, 'a_i': rec.a_i,
         'sigma2_v': sigma2(rec.sig2_v, rec.n), 'sigma2_i': sigma2(rec.sig2_i, rec.n),
         'autoranged': bool(auto), 'target': part.name, 'window': rec.window, 'n': rec.n, 'class': rec.cls_}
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
            'class': rec.cls_, 'flags': rec.flags, 'z_re': _jf(rec.z_re), 'z_im': _jf(rec.z_im),
            'a_v': _jf(rec.a_v), 'a_i': _jf(rec.a_i), 'sig2_v': _jf(rec.sig2_v), 'sig2_i': _jf(rec.sig2_i),
            'adc1': list(rec.adc1), 'adc2': list(rec.adc2)}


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

    def _reading(self, ref, limit, rule, fi, li, part, codes=None, ovl_base=None):
        """One judged window after ref with the carry-over rule: the window ref + 1 exactly with
        flags != 0 is skipped once and the next window judged (the limit starts again for it); a first
        record with window > ref + 1 is judged as it is. Returns (verdict, rec)."""
        retried = False
        while True:
            rec, hx = self._wait(ref, limit, ovl_base)
            if rec is None:
                self._decide('no window', limit=limit)
                return 'no window', None
            if rec == 'overload':
                self._decide('overload')
                return 'overload', None
            if not retried and rec.window == (ref + 1) & MASK32 and rec.flags:
                self._decide('skipped: flags %d in window ref + 1 (they may predate the change)' % rec.flags, rec, hx)
                retried = True
                ref = rec.window
                continue
            v = judge(rec, rule, fi, self.lbits[li], self.bbits[0], codes=codes, zero_ok=part.kind == 'short',
                      keep_min=self.plan.keep_min)
            self._decide(v, rec, hx)
            return v, rec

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


def parse_args(argv):
    ap = argparse.ArgumentParser(description='host collector of the own calibration area (the calibration run)')
    ap.add_argument('outdir', metavar='OUTDIR')
    ap.add_argument('--resistor', action='append', default=[], metavar='NAME=OHMS')
    ap.add_argument('--uncertainty', type=float, default=0.001)
    ap.add_argument('--note')
    ap.add_argument('--port')
    ap.add_argument('--where', action='append', default=[], metavar='NAME=TEXT')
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
    names = [n for n, _ in res]
    if not res or len(set(names)) != len(names) or any(n in ('short', 'open') for n in names):
        ap.error('--resistor at least once; NAME unique, not short / open')
    a.where_map = {}
    for s in a.where:
        name, sep, text = s.partition('=')
        if not sep or name not in names or not text:
            ap.error('--where %r: NAME=TEXT with NAME one of the --resistor names' % s)
        a.where_map[name] = text
    if not (math.isfinite(a.uncertainty) and a.uncertainty > 0):
        ap.error('--uncertainty finite > 0')
    if a.note is not None and (len(a.note) > 28 or not all(32 <= ord(c) < 127 for c in a.note)):
        ap.error('--note at most 28 printable ASCII characters')
    return a, res


def main(argv=None):
    import time
    a, res = parse_args(argv)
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
