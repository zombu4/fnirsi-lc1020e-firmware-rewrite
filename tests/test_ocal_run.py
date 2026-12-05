#!/usr/bin/env python3
"""test_ocal_run.py - tools/ocal_run.py, the host collector of the own calibration area
on our build in the emulator and on a canned meter.

Usage (from the repository root, after `make -C starter`, `make -C bootloader slot` and
`make -C firmware own`):
    <python with unicorn 2.1.4> tests/test_ocal_run.py [case-name-prefix ...]
The h cases need no emulator (any python3 -I; the h_off cases need numpy for tools/ocal_fit.py). RUN LIMIT:
one process per case: h_helpers, h_reading, the nine h_off_* cases of revision 8 and the five h_off10c_*
cases of revision 10c (below), u01, u02, u03, u04, u05a, u05b.

Rig: test_own_control.Ctl (tests/test_own_control.py 454: mode 'app' with timing, USB, the
measurement path) with the area erased (test_own_ocal.ocal_patch()). EmuMeter is a tools/lc1020e.py
Meter whose request() goes through the emulated USB host (tests/usb_host.py UsbHost.request); the
clock is the emulated time (now = Meter.now(), sleep = Ctl.run). The prompt swaps the signal source
of the measurement path (measure_model.MeasurePath.source) to the part's source.

Sources: test_own_ocal.ErrSource (complex front-end errors a[c5] = A5, b[c8, c6] = B86, so the
stage-1 quotient is Z a b and zeta nu = 1 / (a b) is the truth; V codes mid + k G[c5] Re(a v),
I codes mid + k G[c6] R[c8] Re(v / (Z b)), an ideal source: the DUT gets the whole generator
voltage, measure_model.DutSource). NoisyErr adds uniform noise of +- 2 counts before the rounding
(the LCG of DutSource._noise, no random.Random): it dithers the quantisation, whose error repeats
with the coherent samples (NOTES "Own calibration area", o10), so the window variance is the one
ocal_fit's weight assumes and its residual test applies.

Model amplitudes (from those formulas, used for the expected values): with gk = k |g| for the
level (k counts per volt, |g| the generator amplitude), A_V(c5) = gk 2^c5 |A5[c5]| and
A_I(c8, c6) = gk 2^c6 R[c8] / |Z B86[c8, c6]|. gk is read back from a record of the same point:
gk = A_V / (2^c5 |A5[c5]|). A locked cell is expected kept when both amplitudes lie in 310..2000,
expected not kept when one is below 290 or above 2100 (saturation at about 2047.5 around the
midpoint 2048, the 300-count rule of 3.3), and marginal (not asserted) in between.

Cases:
  h    the helpers, check()'s refusals, the whitelist, the keep-alive bound, the restore with status
       3 / 4, runfile()'s frequency drop, the CLI parsing (canned meter, no emulator)
  h_reading  revision 18a.5 (an autoranged record is judged only when the next record carries its
       cell) and B4 (the overload record of a locked saturating cell in _reading and _windows) on a
       scripted canned meter (ScriptMeter), no emulator
  u01  sequence on 1 kohm, fi 2 level 1, speed 0: whitelist, backups, no flash operation, RUNFILE
       mapping from the logged hex, verdicts, clean windows (code hooks), restore
  u02  terminals: 1 kohm, short, open, short at fi 2 level 1: expected window counts from the model
  u03  overload verdict and the carry-over skip (fi 0)
  u04  refusals (screen 2, calibration running, hold) and aborts (Ctrl-C at a prompt, a physical key)
  u05a / u05b  the owner's four references (99.986, 1000.0, 9997.9, 99988 ohm) at fi 2 / fi 3, three
       levels, bridges, speed 2: verdicts against the model, identifiability against an exact
       rational rank test with the widened anchor limits, the fit's products against the truth
  h_off_read, h_off_restore, h_off_target, h_off_parts, h_off_insfile, h_off_resume, h_off_warmup,
  h_off_link, h_off_dwell: the calibration run's collector (OWN_CAL_DESIGN R8.8, R8b.6 item 4, R8c.7, R8c.8,
       as revision 10c runs them) on ModelMeter (below); each case's docstring states what it expects; the
       owner's parts, fi 2 only, poll 0.5 s
  h_off10c_survey, h_off10c_transition, h_off10c_overload, h_off10c_planpoint, h_off10c_gp: revision 10c
       (R10c.13): the survey's reads and spacing, the OCAL_LEVEL / OCAL_LOCK order, the overload rule, the
       plan point's STOP and resume, G-P with its scale and top-ups
"""

import cmath
import contextlib
import fractions
import hashlib
import io
import json
import math
import os
import struct
import sys
import types
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, '..', 'tools'))
import lc1020e  # noqa: E402
import ocal_fit  # noqa: E402
import ocal_run as R  # noqa: E402

CASES = []
NOTES = []
UID = bytes(range(0x10, 0x1C))           # test_own_control.UID (the test UID of OwnMeter)
OVL = 0x501502F9
OWNER = (('r100', 99.986), ('r1k', 1000.0), ('r10k', 9997.9), ('r100k', 99988.0))
RANGE = (100.0, 1000.0, 10000.0, 100000.0)


def case(fn):
    CASES.append(fn)
    return fn


def check(cond, text):
    if not cond:
        raise AssertionError(text)


def emu():
    """The emulator modules, imported only by the u cases (the h cases run without unicorn)."""
    import test_own_ocal as O          # noqa: F401  (its import extends test_own_control.C by OCAL_*)
    import test_own_control as T
    import measure_model as M
    import usb_host as U
    return O, T, M, U


# ---------------------------------------------------------------------------------------------
# independent reference code (not taken from ocal_run.py)
# ---------------------------------------------------------------------------------------------

RAW_FMT = '<IBBBBIffHBBffffffHHHHHH'


def ref_raw(hx):
    """The OCAL_RAW fields of PROTOCOL.md 16.3 from 64 bytes of hex."""
    v = struct.unpack_from(RAW_FMT, bytes.fromhex(hx), 0)
    return dict(window=v[0], c5=v[1], c6=v[2], c8=v[3], lock=v[4], frequency=v[5], level=v[6], bias=v[7],
                n=v[8], cls=v[9], flags=v[10], z_re=v[11], z_im=v[12], a_v=v[13], a_i=v[14], s2v=v[15],
                s2i=v[16])


def ref_window(r, fi, li, target, auto):
    """The RUNFILE fields from raw fields: sigma2 = max(s2, 1/12) / (64 N)."""
    return {'fi': fi, 'level': li, 'c5': r['c5'], 'c6': r['c6'], 'c8': r['c8'], 'znom_re': r['z_re'],
            'znom_im': r['z_im'], 'a_v': r['a_v'], 'a_i': r['a_i'],
            'sigma2_v': max(r['s2v'], 1.0 / 12) / (64.0 * r['n']), 'sigma2_i': max(r['s2i'], 1.0 / 12) / (64.0 * r['n']),
            'autoranged': auto, 'target': target}


def ref_keep(r, cell, keep_min=300.0):
    """The neighbour / bridge keep rule: codes, N >= 3, finite, flags 0, class 1 (bit 0 of the class byte;
    bit 1 is the reference channel, capability bit 29, PROTOCOL.md 16.3), both amplitudes >= 300."""
    vals = (r['z_re'], r['z_im'], r['a_v'], r['a_i'], r['s2v'], r['s2i'])
    return ((r['c8'], r['c6'], r['c5']) == tuple(cell) and r['n'] >= 3 and all(math.isfinite(v) for v in vals)
            and r['flags'] == 0 and r['cls'] & 1 == 1 and r['a_v'] >= keep_min and r['a_i'] >= keep_min)


def ref_neighbours(cell):
    c8, c6, c5 = cell
    out = [(c8 - 1, c6, c5), (c8 + 1, c6, c5), (c8, c6, c5 - 1), (c8, c6, c5 + 1), (c8, c6, c5 - 2), (c8, c6, c5 + 2),
           (c8, c6 - 1, c5), (c8, c6 + 1, c5), (c8, c6 - 2, c5), (c8, c6 + 2, c5)]
    return [c for c in out if 0 <= c[0] <= 3 and 0 <= c[1] <= 7 and 0 <= c[2] <= 7]


def anchors_of(hz, r):
    """(magnitude, phase) anchor of a resistor r at hz by the owner's limits of 2026-11-28 ,
    restated here: magnitude 95 ohm .. 100 kohm below 5 kHz, 95 ohm .. 10 kohm at 10 / 100 kHz; phase
    up to 100 kohm below 5 kHz, 95 ohm .. 10 kohm at 10 / 100 kHz; relative slack 1e-9."""
    inside = lambda lo, hi: lo * (1 - 1e-9) <= r <= hi * (1 + 1e-9)
    if hz < 5000:
        return inside(95.0, 1e5), inside(0.0, 1e5)
    return inside(95.0, 1e4), inside(95.0, 1e4)


def _reduce(basis, vec):
    v = {k: fractions.Fraction(x) for k, x in vec.items() if x}
    for p, row in basis.items():
        f = v.get(p)
        if f:
            for k, x in row.items():
                y = v.get(k, 0) - f * x
                if y:
                    v[k] = y
                else:
                    v.pop(k, None)
    return v


def _add(basis, vec):
    v = _reduce(basis, vec)
    if not v:
        return
    p = sorted(v)[0]
    c = v[p]
    v = {k: x / c for k, x in v.items()}
    for q, row in basis.items():
        f = row.get(p)
        if f:
            for k, x in v.items():
                y = row.get(k, 0) - f * x
                if y:
                    row[k] = y
                else:
                    row.pop(k, None)
    basis[p] = v


def exact_bits(wins, resistors, hz):
    """Identifiability masks (zmag, zpha, nmag, npha) by exact rational elimination: unknowns x per
    resistor, zeta per (c8, c6), nu per c5 with nu[gauge] fixed (gauge = the c5 with the most resistor
    windows, the lowest on a tie: ocal_fit's rule); rows x - zeta - nu per window cell, anchors x.
    A factor is identified when its unit vector reduces to 0 against the row space."""
    res = [w for w in wins if w['target'] not in ('short', 'open')]
    count = {}
    for w in res:
        count[w['c5']] = count.get(w['c5'], 0) + 1
    gauge = min(count, key=lambda c: (-count[c], c))
    out = []
    for comp in (0, 1):
        basis = {}
        for w in res:
            row = {('x', w['target']): 1, ('z', 8 * w['c8'] + w['c6']): -1}
            if w['c5'] != gauge:
                row[('n', w['c5'])] = -1
            _add(basis, row)
        for t in sorted({w['target'] for w in res}):
            if anchors_of(hz, resistors[t]['value'])[comp]:
                _add(basis, {('x', t): 1})
        zm = 0
        for i in sorted({8 * w['c8'] + w['c6'] for w in res}):
            if not _reduce(basis, {('z', i): 1}):
                zm |= 1 << i
        nm = 0
        for c in sorted(count):
            if c == gauge or not _reduce(basis, {('n', c): 1}):
                nm |= 1 << c
        out.append((zm, nm))
    return out[0][0], out[1][0], out[0][1], out[1][1]


# ---------------------------------------------------------------------------------------------
# canned meter (h)
# ---------------------------------------------------------------------------------------------

def lcr_list(lid, vtype, name, values, texts):
    b = bytes((lid, len(values), vtype)) + name + b'\0' + b'\0'
    for v, t in zip(values, texts):
        b += struct.pack('<I', v if vtype != 2 else R.f32bits(v)) + t + b'\0'
    return b


def raw_bytes(window=1, c5=2, c6=3, c8=1, lock=0, frequency=1000, level=0.3, bias=0.0, n=10, cls=1, flags=0,
              z=complex(1000.0, 0.5), a_v=1000.0, a_i=800.0, s2v=0.5, s2i=0.04):
    return struct.pack(RAW_FMT, window, c5, c6, c8, lock, frequency, level, bias, n, cls, flags, z.real, z.imag,
                       a_v, a_i, s2v, s2i, 3000, 1000, 2048, 2900, 1100, 2048) + b'\0' * 4


class FakeClock(object):
    def __init__(self):
        self.t = 0.0

    def now(self):
        return self.t

    def sleep(self, s):
        self.t += s


class FakeMeter(lc1020e.Meter):
    """Canned answers: INFO, STATE, LCR_TABLES 2 / 3 / 4, OCAL_INFO, OCAL_LOCK / OCAL_RAW (raw_bytes),
    MEASURE (lock bit from the lock held), LCR_SET (status from lcr_status, a list consumed per call,
    then 0). Records every request in sent."""

    def __init__(self, protocol=1, caps=0x07EFFFFF, screen=1, flags=0, freq=1000, level=0.3, bias=0.0, uid=UID):
        lc1020e.Meter.__init__(self, connect=False)
        self.sent = []
        self.protocol, self.caps, self.screen, self.flags = protocol, caps, screen, flags
        self.freq, self.level, self.bias, self.uid = freq, level, bias, uid
        self.lock = False
        self.lcr_status = []

    def request(self, cmd, payload=b'', timeout=None, on_frame=None):
        self.sent.append((cmd, bytes(payload)))
        C = lc1020e.C
        if cmd == C['INFO']:
            return 0, struct.pack('<BI16s12sBIII', self.protocol, self.caps, b'test', self.uid, 1, 3, 0x30000, 0)
        if cmd == C['STATE']:
            return 0, struct.pack('<BHBBBIffBBBBBBBHBI', self.screen, self.flags, 1, 1, 4, self.freq, self.level,
                                  self.bias, 0, 0, 0, 0, 0, 0xFF, 1, 0, 0, 1234)
        if cmd == C['LCR_TABLES']:
            lid = payload[0]
            if lid == 2:
                return 0, lcr_list(2, 1, b'FREQ', list(R.FREQ_HZ), [b'f'] * 6)
            if lid == 3:
                return 0, lcr_list(3, 2, b'AMP', [0.1, 0.3, 0.6], [b'a'] * 3)
            return 0, lcr_list(4, 2, b'BIAS', [0.0, 0.5], [b'b'] * 2)
        if cmd == C['OCAL_INFO']:
            return 0, b'\0' * 64
        if cmd == C['OCAL_LOCK']:
            self.lock = bytes(payload) != R.RELEASE
            return 0, raw_bytes(lock=int(self.lock))
        if cmd == C['OCAL_RAW']:
            return 0, raw_bytes(lock=int(self.lock))
        if cmd == C['MEASURE']:
            d = bytearray(66)
            d[65] = 4 if self.lock else 0
            return 0, bytes(d)
        if cmd == C['LCR_SET']:
            st = self.lcr_status.pop(0) if self.lcr_status else 0
            return st, bytes(66)
        return 1, b''


class ListLog(object):
    """Keeps every line; each must survive json.dumps(allow_nan=False) like the real log's."""

    def __init__(self):
        self.lines = []

    def write(self, d):
        self.lines.append(json.loads(json.dumps(d, allow_nan=False)))


def new_h_collector(meter, plan=None, clock=None, shield=None):
    plan = plan or R.Plan([R.Part('r1k', 'resistor', 1000.0)], fis=(2,), levels=(1,))
    return R.Collector(meter, clock or FakeClock(), lambda p, a: None, ListLog(), plan, shield=shield)


@case
def h_helpers_refusals_restore_and_cli():
    """Helpers, check() refusals, whitelist, keep-alive, restore (status 3 / 4),
    runfile()'s frequency drop, CLI parsing."""
    # after across the wrap
    check(R.after(0, 0xFFFFFFFF) and R.after(6, 5) and not R.after(5, 5) and not R.after(5 + 0x80000000, 5)
          and not R.after(6 + 0x80000000, 5) and R.after(5 + 0x7FFFFFFF, 5) and not R.after(4, 5), 'after()')
    # sigma2: floor 1/12, divided by 64 N
    check(R.sigma2(0.0, 4) == (1.0 / 12) / 256 and R.sigma2(2.0, 10) == 2.0 / 640, 'sigma2')
    # neighbours at the edges, the order of the neighbour step
    check(R.neighbours((0, 0, 0)) == [(1, 0, 0), (0, 0, 1), (0, 0, 2), (0, 1, 0), (0, 2, 0)], 'neighbours at 0')
    check(R.neighbours((3, 6, 7)) == [(2, 6, 7), (3, 6, 6), (3, 6, 5), (3, 5, 7), (3, 7, 7), (3, 4, 7)], 'at 3 / 6 / 7')
    check(R.neighbours((1, 3, 3)) == ref_neighbours((1, 3, 3)), 'neighbours middle')
    # skip rule: c8 - 1 always; c8 + 1, c5 + 2, c6 + 2 at an autoranged amplitude of 750 (p-p 1500)
    auto = lc1020e.OcalRaw.parse(raw_bytes(c5=3, c6=3, c8=1, a_v=750.0, a_i=750.0))
    for cell, skipped in (((0, 3, 3), True), ((2, 3, 3), True), ((1, 3, 5), True), ((1, 5, 3), True),
                          ((1, 3, 4), False), ((1, 4, 3), False), ((1, 3, 2), False), ((1, 3, 1), True),
                          ((1, 2, 3), False), ((1, 1, 3), True)):
        got = R.skip_reason(R.predict(auto, cell), 300.0, 1.4) is not None
        check(got == skipped, 'skip rule at %r: %r' % (cell, got))
    full = lc1020e.OcalRaw.parse(raw_bytes(c8=1, a_v=2047.0, a_i=2047.0))
    check(R.skip_reason(R.predict(full, (0, 3, 2)), 300.0, 1.4) is not None, 'c8 - 1 at the largest unsaturated A_I')
    # terminal_cell
    check(R.terminal_cell((1, 2, 2), {(1, 2, 2), (2, 2, 2)}) == (1, 2, 2), 'auto kept')
    check(R.terminal_cell((1, 2, 2), {(1, 3, 2), (1, 2, 3)}) == (1, 3, 2), 'tie on |dc5| + |dc6|: least |dc5|')
    check(R.terminal_cell((1, 2, 2), {(1, 3, 3), (1, 1, 1)}) == (1, 1, 1), 'full tie: lowest codes')
    check(R.terminal_cell((1, 2, 2), {(0, 2, 2), (1, 7, 7)}) == (1, 7, 7), '|dc8| first')
    check(R.terminal_cell((1, 2, 2), set()) is None, 'empty')
    # judge and entry on crafted records
    lb, bb = R.f32bits(0.3), 0
    rec = lc1020e.OcalRaw.parse(raw_bytes(lock=1))
    check(R.judge(rec, 'neighbour', 2, lb, bb, codes=(1, 3, 2)) == 'kept', 'judge kept')
    for kw, rule, exp in (({'flags': 1}, 'neighbour', False), ({'cls': 0}, 'neighbour', False), ({'cls': 0}, 'terminal', True),
                          ({'a_i': 299.0}, 'neighbour', False), ({'a_i': 299.0}, 'terminal', True),
                          ({'z': complex(float('nan'), 0)}, 'terminal', False), ({'level': 0.6}, 'terminal', False),
                          ({'n': 2}, 'terminal', False), ({'c5': 3}, 'neighbour', False), ({'frequency': 100}, 'auto', False),
                          ({'z': 0j}, 'terminal', False)):
        r = lc1020e.OcalRaw.parse(raw_bytes(lock=1, **kw))
        v = R.judge(r, rule, 2, lb, bb, codes=(1, 3, 2))
        check((v == 'kept') == exp, 'judge %r %s: %s' % (kw, rule, v))
    r0 = lc1020e.OcalRaw.parse(raw_bytes(z=0j))
    check(R.judge(r0, 'terminal', 2, lb, bb, codes=(1, 3, 2), zero_ok=True) == 'kept', 'short Z 0 allowed')
    hx = raw_bytes(s2v=0.01, s2i=3.0, n=7).hex()
    e = R.entry(lc1020e.OcalRaw.parse(bytes.fromhex(hx)), 2, 1, R.Part('open', 'open'), False)
    ref = ref_window(ref_raw(hx), 2, 1, 'open', False)
    check(all(e[k] == v for k, v in ref.items()) and e['insertion'] == 0 and 'bridge' not in e, 'entry %r' % e)
    e = R.entry(lc1020e.OcalRaw.parse(bytes.fromhex(hx)), 2, 1, R.Part('r1k', 'resistor', 1000.0), False, bridge=True)
    check('insertion' not in e and e['bridge'] is True, 'entry of a bridge window')
    # check() refusals: nothing but reads sent
    reads = {lc1020e.C[k] for k in ('INFO', 'STATE', 'LCR_TABLES', 'OCAL_INFO')}
    d = tempfile.mkdtemp(prefix='ocal_run_h_')
    for kw, what in (({'protocol': 2}, 'protocol'), ({'caps': 0x07EFFFFF & ~(1 << 26)}, 'bit 26'),
                     ({'caps': 0x07EFFFFF & ~(1 << 21)}, 'bit 21'), ({'caps': 0x07EFFFFF & ~(1 << 22)}, 'bit 22'),
                     ({'screen': 2}, 'screen'), ({'flags': 1 << 6}, 'calibration'), ({'flags': 1}, 'hold'),
                     ({'flags': 1 << 3}, 'power off'), ({'flags': 1 << 10}, 'powered-off mode'),
                     ({'level': 0.45}, 'level not in the list'), ({'freq': 50}, 'frequency not in the list')):
        fm = FakeMeter(**kw)
        try:
            new_h_collector(fm).check(d)
            raise AssertionError('%s: not refused' % what)
        except R.Refused:
            pass
        check(all(c in reads for c, _ in fm.sent), '%s: sent %r' % (what, fm.sent))
    open(os.path.join(d, 'LC1020E-00112233445566778899AABB-x.settings'), 'w').close()
    try:
        new_h_collector(FakeMeter()).check(d)
        raise AssertionError('another UID in OUTDIR: not refused')
    except R.Refused:
        pass
    d2 = tempfile.mkdtemp(prefix='ocal_run_h_')
    open(os.path.join(d2, 'LC1020E-%s-x.settings' % UID.hex().upper()), 'w').close()
    fm = FakeMeter()
    col = new_h_collector(fm)
    col.check(d2)
    check(fm.sent[0][0] == lc1020e.C['INFO'] and col.found['level'] == 1 and col.found['frequency'] == 2, 'check found')
    # whitelist: refused before sending
    n = len(fm.sent)
    for name in ('KEY', 'SETTINGS_SAVE', 'OCAL_WRITE', 'OCAL_ROLLBACK', 'CALIBRATE', 'HOLD', 'SCREEN', 'MEM_READ'):
        try:
            fm.request(lc1020e.C[name])
            raise AssertionError('%s passed the whitelist' % name)
        except R.NotAllowed:
            pass
    check(len(fm.sent) == n, 'a refused command was sent')
    # keep-alive bound while locked
    col.locked, col.t_keep = True, col.clock.now() - 5.01
    try:
        fm.request(lc1020e.C['STATE'])
        raise AssertionError('keep-alive gap not detected')
    except R.Aborted as e:
        check('keep-alive' in str(e), str(e))
    col.locked = False
    # restore: status 4 retried, status 3 reported for every step, the restore goes on
    fm.lcr_status = [4, 4, 0]
    col.restore()
    sets = [p for c, p in fm.sent if c == lc1020e.C['LCR_SET']]
    check(not col.restore_failures and sets[:3] == [b'\x02\x02'] * 3 and len(sets) == 7, 'restore with status 4: %r / %r'
          % (col.restore_failures, sets))
    fm.lcr_status = [3] * 5
    col.restore()
    f = col.restore_failures
    check(len([x for x in f if x.startswith('LCR_SET')]) == 5 and not any(x.startswith('release') for x in f),
          'restore with status 3: %r' % f)
    # run(): the shield wraps the restore, an abort raises Aborted after it
    entered = []

    @contextlib.contextmanager
    def shield():
        entered.append(1)
        yield
    fm3 = FakeMeter()
    col3 = new_h_collector(fm3, shield=shield)
    col3.check(d2)
    fm3.lcr_status = [3]                     # LCR_SET bias in the preparation refused
    try:
        col3.run()
        raise AssertionError('run with a refused LCR_SET did not abort')
    except R.Aborted as e:
        check('LCR_SET bias' in str(e) and entered == [1], 'abort %s, shield %r' % (e, entered))
    # runfile(): every window of a dropped frequency left out
    col.windows = [dict(ref_window(ref_raw(raw_bytes().hex()), fi, 0, 'r1k', True)) for fi in (2, 3)]
    col.dropped_fi = {3}
    run = col.runfile()
    check([w['fi'] for w in run['windows']] == [2] and run['collector']['dropped_fi'] == [3], 'dropped fi')
    ocal_fit.parse_run(run)
    # CLI parsing
    a, res = R.parse_args(['out', '--resistor', 'r100=99.986', '--resistor', 'r1k=1000'])
    check(res == [('r100', 99.986), ('r1k', 1000.0)] and a.uncertainty == 0.001 and a.note is None, 'CLI %r' % res)
    a, res = R.parse_args(['out', '--resistor', 'r100=99.986', '--where', 'r100=posts 100R and 1K'])
    check(a.where_map == {'r100': 'posts 100R and 1K'}, 'CLI --where %r' % a.where_map)
    for bad in (['out', '--resistor', 'r1=1', '--where', 'r2=x'], ['out', '--resistor', 'r1=1', '--where', 'r1=']):
        try:
            R.parse_args(bad)
        except SystemExit:
            continue
        check(False, 'CLI accepted %r' % bad)
    for bad in (['out'], ['out', '--resistor', 'x'], ['out', '--resistor', 'x=-1'], ['out', '--resistor', 'short=10'],
                ['out', '--resistor', 'a=1', '--resistor', 'a=2'], ['out', '--resistor', 'a=1', '--note', 'n' * 29],
                ['out', '--resistor', 'a=inf'], ['out', '--resistor', 'a=1', '--uncertainty', '0']):
        try:
            with contextlib.redirect_stderr(io.StringIO()):
                R.parse_args(bad)
            raise AssertionError('CLI accepted %r' % bad)
        except SystemExit as e:
            check(e.code == 2, 'exit %r for %r' % (e.code, bad))
    return True


class ScriptMeter(FakeMeter):
    """FakeMeter whose OCAL_RAW and OCAL_LOCK answer from a timeline [(t, 64 raw bytes)]: the last entry
    with t <= clock.now() (the record the meter would hold then)."""

    def __init__(self, clock, timeline):
        FakeMeter.__init__(self)
        self.clock, self.timeline = clock, timeline

    def request(self, cmd, payload=b'', timeout=None, on_frame=None):
        C = lc1020e.C
        if cmd in (C['OCAL_RAW'], C['OCAL_LOCK']):
            self.sent.append((cmd, bytes(payload)))
            if cmd == C['OCAL_LOCK']:
                self.lock = bytes(payload) != R.RELEASE
            return 0, [r for t, r in self.timeline if t <= self.clock.now() + 1e-9][-1]
        return FakeMeter.request(self, cmd, payload, timeout, on_frame)


def script_collector(timeline, locked=False, sweep=False):
    """A checked collector on a ScriptMeter (fi 2 = 1000 Hz, level index 1 = 0.3 V, bias 0). sweep: a
    SweepCollector (its _windows), checked by Collector.check only: the ScriptMeter's canned INFO is not the
    subject here, and SweepCollector.check adds only the capability bits 28 / 29 test."""
    clock = FakeClock()
    fm = ScriptMeter(clock, timeline)
    if sweep:
        plan = R.Plan([R.Part('r1k', 'resistor', 1000.0)], fis=(2,), levels=(1,))
        col = R.SweepCollector(fm, clock, lambda p, a: None, ListLog(), plan)
        R.Collector.check(col, tempfile.mkdtemp(prefix='ocal_run_h_'))
    else:
        col = new_h_collector(fm, clock=clock)
        col.check(tempfile.mkdtemp(prefix='ocal_run_h_'))
    col.ctx = {'step': 'h'}
    col.locked = fm.lock = locked
    return col, fm, clock


@case
def h_reading_pair_and_overload():
    """Revision 18a.5 and B4 in tools/ocal_run.py on a canned meter (no emulator). Records 1 s apart,
    cells (c8, c6, c5). Auto rule: (a) the candidate w11 in cell A, w12 in cell B, w13 in B: w11 logged
    'skipped: cell changed after it', w13 judged (kept); (b) cells alternating every record: 'no window'
    within the limit of 5 s from the first candidate; (c) w11 in A, then w13 (w12 never read), w14 in A:
    w11 skipped ('window + 1 not read'), w14 judged. Locked (neighbour rule, codes X): (d) w11 = ref + 1 is
    the overload record of X (N 0, flags 3, NaN): 'overload' at once, not the carry-over skip; (e) an
    overload record of another cell in ref + 1 is the carry-over skip, the next window of X is kept;
    (f) _windows on X: the overload record of X ends the wait at once, in the flagged records. Each
    scripted input's property (cells, windows, overload fields) is checked first."""
    nan = float('nan')
    A, B, X, Y = (1, 3, 2), (2, 0, 2), (1, 2, 3), (1, 3, 3)

    def rec(w, cell, lock=0, **kw):
        return raw_bytes(window=w, c8=cell[0], c6=cell[1], c5=cell[2], lock=lock, **kw)

    def ovl(w, cell):
        return rec(w, cell, lock=1, n=0, flags=3, z=complex(nan, nan), a_v=nan, a_i=nan)

    def inputs(tl, what):
        """The input property: window numbers rising, the cells as stated (ref_raw, independent of ocal_run)."""
        rs = [ref_raw(r.hex()) for t, r in tl]
        check(all(b['window'] > a['window'] for a, b in zip(rs, rs[1:])), '%s input: windows %r'
              % (what, [r['window'] for r in rs]))
        return rs
    part = R.Part('r1k', 'resistor', 1000.0)
    # (a)
    tl = [(0.0, rec(10, A)), (1.0, rec(11, A)), (2.0, rec(12, B)), (3.0, rec(13, B))]
    rs = inputs(tl, '(a)')
    check((rs[1]['c8'], rs[1]['c6'], rs[1]['c5']) == A and (rs[2]['c8'], rs[2]['c6'], rs[2]['c5']) == B ==
          (rs[3]['c8'], rs[3]['c6'], rs[3]['c5']), '(a) input cells')
    col, fm, clock = script_collector(tl)
    v, r = col._reading(10, 10.0, 'auto', 2, 1, part)
    sk = [x for x in decisions(col.log) if x['verdict'].startswith('skipped')]
    check(v == 'kept' and r.window == 13 and R.cell_of(r) == B, '(a) %s window %r' % (v, r and r.window))
    check(len(sk) == 1 and sk[0]['window'] == 11 and sk[0]['verdict'].startswith('skipped: cell changed after it'),
          '(a) skips %r' % sk)
    # (b)
    tl = [(0.0, rec(10, A))] + [(float(k), rec(10 + k, A if k % 2 else B)) for k in range(1, 30)]
    rs = inputs(tl, '(b)')
    check(all((a['c8'], a['c6'], a['c5']) != (b['c8'], b['c6'], b['c5']) for a, b in zip(rs[1:], rs[2:])),
          '(b) input: two consecutive records in one cell')
    col, fm, clock = script_collector(tl)
    v, r = col._reading(10, 5.0, 'auto', 2, 1, part)
    t_first = min(l['t'] for l in col.log.lines if l.get('cmd') == 'OCAL_RAW' and l['rec']['window'] == 11)
    check(v == 'no window' and r is None and clock.now() - t_first <= 5.0 + col.plan.poll + 1e-3,
          '(b) %s at %.2f s, first candidate read at %.2f s' % (v, clock.now(), t_first))
    # (c)
    tl = [(0.0, rec(10, A)), (0.95, rec(11, A)), (1.12, rec(12, A)), (1.15, rec(13, A)), (3.0, rec(14, A))]
    inputs(tl, '(c)')
    col, fm, clock = script_collector(tl)
    v, r = col._reading(10, 10.0, 'auto', 2, 1, part)
    sk = [x for x in decisions(col.log) if x['verdict'].startswith('skipped')]
    seen = {l['rec']['window'] for l in col.log.lines if l.get('cmd') == 'OCAL_RAW'}
    check(11 in seen and 12 not in seen, '(c) input: records read %r (11 read, 12 stepped over expected)'
          % sorted(seen))
    check(v == 'kept' and r.window == 14 and len(sk) == 1 and sk[0]['window'] == 11
          and sk[0]['verdict'].startswith('skipped: window + 1 not read'), '(c) %s %r, skips %r'
          % (v, r and r.window, sk))
    # (d)
    tl = [(0.0, rec(10, X, lock=1)), (0.5, ovl(11, X)), (1.5, rec(12, X, lock=1))]
    rs = inputs(tl, '(d)')
    check(rs[1]['n'] == 0 and rs[1]['flags'] & 3 == 3 and math.isnan(rs[1]['a_i'])
          and (rs[1]['c8'], rs[1]['c6'], rs[1]['c5']) == X, '(d) input: overload record %r' % rs[1])
    col, fm, clock = script_collector(tl, locked=True)
    v, r = col._reading(10, 3.0, 'neighbour', 2, 1, part, codes=X)
    check(v == 'overload' and r is not None and r.window == 11 and clock.now() < 1.5, '(d) %s %r at %.2f s'
          % (v, r and r.window, clock.now()))
    # (e)
    tl = [(0.0, rec(10, X, lock=1)), (0.5, ovl(11, Y)), (1.5, rec(12, X, lock=1))]
    rs = inputs(tl, '(e)')
    check((rs[1]['c8'], rs[1]['c6'], rs[1]['c5']) == Y != X, '(e) input cells')
    col, fm, clock = script_collector(tl, locked=True)
    v, r = col._reading(10, 3.0, 'neighbour', 2, 1, part, codes=X)
    sk = [x for x in decisions(col.log) if x['verdict'].startswith('skipped: flags')]
    check(v == 'kept' and r.window == 12 and len(sk) == 1 and sk[0]['window'] == 11, '(e) %s %r, skips %r'
          % (v, r and r.window, sk))
    # (f)
    tl = [(0.0, rec(10, X, lock=1)), (0.5, ovl(11, X)), (1.5, rec(12, X, lock=1))]
    inputs(tl, '(f)')
    col, fm, clock = script_collector(tl, locked=True, sweep=True)
    got, times, flagged, ovl8 = col._windows(X, 3, 10, 0.0, 2, 1, 0, limit=3.0)
    ov = [x for x in decisions(col.log) if x['verdict'] == 'overload']
    check(ovl8 and not got and [f.window for f in flagged] == [11] and len(ov) == 1 and ov[0]['window'] == 11
          and clock.now() < 1.5, '(f) got %d, flagged %r, decisions %r at %.2f s'
          % (len(got), [f.window for f in flagged], ov, clock.now()))
    return True


# ---------------------------------------------------------------------------------------------
# emulator rig (u)
# ---------------------------------------------------------------------------------------------

def emu_classes():
    O, T, M, U = emu()

    class EmuMeter(lc1020e.Meter):
        """Meter over the emulated USB host; sent = [(time, cmd, payload)], answers likewise with the
        status and data; hook(meter, cmd, payload, (status, data)) after every answer."""

        def __init__(self, rig, hook=None):
            lc1020e.Meter.__init__(self, connect=False)
            self.rig, self.hook, self.sent, self.answers = rig, hook, [], []

        def request(self, cmd, payload=b'', timeout=None, on_frame=None):
            t = self.rig.m.now()
            self.sent.append((t, cmd, bytes(payload)))
            try:
                f = self.rig.host.request(cmd, payload, timeout=timeout or self.timeout_for(cmd, payload))
            except U.UsbError as e:
                raise lc1020e.AnswerTimeout(str(e))
            p = f['payload']
            out = (p[0], bytes(p[1:]))
            self.answers.append((self.rig.m.now(), cmd, bytes(payload), out[0], out[1]))
            if self.hook:
                self.hook(self, cmd, payload, out)
            return out

        def close(self):
            pass

    class EmuClock(object):
        def __init__(self, rig):
            self.rig = rig

        def now(self):
            return self.rig.m.now()

        def sleep(self, s):
            self.rig.run(s)

    class NoisyErr(O.ErrSource):
        """ErrSource with uniform noise +- noise counts on ADC1 / ADC2 before the rounding (DutSource._noise)."""

        def __init__(self, zfun, noise=2.0):
            super().__init__(zfun, noise_lsb=noise)

        def samples(self, path, adc, channel, times):
            if adc in (3, 4):
                return M.DutSource.samples(self, path, adc, channel, times)
            g = path.generator(times)
            c5, c6, c8 = path.front_end()
            f = path.frequency()
            if adc == 1:
                vals = [self.mid + self.k * M.GAIN[c5] * (O.A5[c5] * x).real + self._noise() for x in g]
            else:
                if f <= 0:
                    return int(self.mid)
                zz = self.z(f)
                vals = [self.mid + self.k * M.GAIN[c6] * M.RANGE_OHM[c8] * (x / (zz * O.B86[(c8, c6)])).real
                        + self._noise() for x in g]
            return [min(4095, max(0, int(round(v)))) for v in vals]

    return EmuMeter, EmuClock, NoisyErr


def make_rig(src):
    O, T, M, U = emu()
    rig = T.Ctl(source=src, patch=O.ocal_patch()).up()
    rig.run(1.0)
    return rig


def code_hooks(rig):
    """Code hooks at meas_change and ocal_raw entry: changes [t], closes {window: t}. Every record is taken
    by ocal_raw after MO_SEQ + 1 (meas_publish at a window close, meas_acq for the overload record of a
    locked saturating cell, revision 18a B4), so the record's window is MO_SEQ at its entry."""
    O, T, M, U = emu()
    from unicorn import UC_HOOK_CODE
    changes, closes = [], {}
    a = rig.s['meas_change'] & ~1
    rig.m.uc.hook_add(UC_HOOK_CODE, lambda uc, ad, s, u: changes.append(rig.m.now()), begin=a, end=a)

    def rec(uc, ad, s, u):
        w = struct.unpack('<I', uc.mem_read(O.OWN_MEAS + O.MO['SEQ'], 4))[0] & 0xFFFFFFFF
        closes[w] = rig.m.now()
    b = rig.s['ocal_raw'] & ~1
    rig.m.uc.hook_add(UC_HOOK_CODE, rec, begin=b, end=b)
    return changes, closes


def window_start(w, changes, closes):
    """Lower bound of the first acquisition of window w: the later of its predecessor's close and the
    last meas_change before its close."""
    tc = closes.get(w)
    if tc is None:
        return None
    s = [t for t in changes if t < tc]
    return max(closes.get((w - 1) & 0xFFFFFFFF, float('-inf')), s[-1] if s else float('-inf'))


def build(rig, plan, sources, hook=None):
    EmuMeter, EmuClock, NoisyErr = emu_classes()
    meter = EmuMeter(rig, hook)
    log = ListLog()
    swaps = []

    def prompt(part, again):
        rig.meas.source = sources[part.name]
        swaps.append((rig.m.now(), part.name, part.insertion, again))
    col = R.Collector(meter, EmuClock(rig), prompt, log, plan, note='test', unix_time=1764288000)
    return col, meter, log, swaps


def state_of(rig_meter):
    st, d = rig_meter.request(lc1020e.C['STATE'])
    check(st == 0, 'STATE status %d' % st)
    return lc1020e.State.parse(d)


def same_state(a, b):
    return (a.frequency, R.f32bits(a.level), R.f32bits(a.bias), a.speed, a.range, a.screen) == \
           (b.frequency, R.f32bits(b.level), R.f32bits(b.bias), b.speed, b.range, b.screen)


def decisions(log):
    return [l for l in log.lines if 'verdict' in l]


def gk_of(rec, O):
    """k |g| of the point from a record: A_V / (2^c5 |A5[c5]|)."""
    return rec['a_v'] / (2 ** rec['c5'] * abs(O.A5[rec['c5']]))


def model_amp(gk, cell, z, O):
    c8, c6, c5 = cell
    return gk * 2 ** c5 * abs(O.A5[c5]), gk * 2 ** c6 * RANGE[c8] / abs(z * O.B86[(c8, c6)])


def model_verdict(amps):
    lo, hi = min(amps), max(amps)
    if hi < 2000.0 and lo > 310.0:
        return 'kept'
    if hi > 2100.0 or lo < 290.0:
        return 'not'
    return 'marginal'


def clean_check(log, meter, changes, closes, swaps):
    """Every judged or carry-over-skipped window starts after the request of its step."""
    bad = []
    for d in decisions(log):
        if 'window' not in d:
            continue
        if d['step'] in ('auto', 'bridge-check'):
            reqs = [t for t, c, p in meter.sent if c == lc1020e.C['LCR_SET'] and t < d['t']]
        else:
            reqs = [t for t, c, p in meter.sent if c == lc1020e.C['OCAL_LOCK'] and list(p) == d['lock'] and t < d['t']]
        reqs += [t for t, *_ in swaps if t < d['t']]
        st = window_start(d['window'], changes, closes)
        if not reqs or st is None or not st > max(reqs):
            bad.append((d['window'], d['step'], st, max(reqs) if reqs else None))
    return bad


# ---------------------------------------------------------------------------------------------
# u cases
# ---------------------------------------------------------------------------------------------

@case
def u01_sequence():
    """Sequence: 1 kohm; before the run LCR_SET 10 kHz, 0.6 V, speed 1, range 2; plan fi 2,
    level 1, one part, speed 0."""
    O, T, M, U = emu()
    src = O.ErrSource(lambda f: complex(1000.0, 0.0))
    rig = make_rig(src)
    for pay in (b'\x02\x03', b'\x03\x02', b'\x06\x01', b'\x05\x02'):
        check(rig.ask('LCR_SET', pay)[0] == 0, 'LCR_SET %s' % pay.hex())
    rig.run(0.5)
    plan = R.Plan([R.Part('r1k', 'resistor', 1000.0)], fis=(2,), levels=(1,), speed=0)
    col, meter, log, swaps = build(rig, plan, {'r1k': src})
    before = state_of(meter)
    changes, closes = code_hooks(rig)
    ops0 = len(rig.flash_ops())
    n0 = len(meter.sent)
    d = tempfile.mkdtemp(prefix='ocal_run_u01_')
    col.check(d)
    files = col.backup(d, 'test')
    run = col.run()
    C = lc1020e.C
    cmds = [c for _, c, _ in meter.sent[n0:]]
    # (a) whitelist, INFO first, the backups before any change, the files equal flash
    check(set(cmds) <= R.ALLOWED, 'commands %r' % sorted(set(cmds) - R.ALLOWED))
    first_change = min(i for i, c in enumerate(cmds) if c in (C['LCR_SET'], C['OCAL_LOCK']))
    check(cmds.index(C['INFO']) < cmds.index(C['STATE']) and cmds.index(C['INFO']) < first_change, 'INFO first')
    check(cmds[:first_change].count(C['CAL_READ']) == 32 and cmds[:first_change].count(C['OCAL_READ']) == 64,
          'backup reads before the first change')
    data = [open(p, 'rb').read() for p, _ in files]
    flash_set = rig.rd(lc1020e.COPY_BASE[0], 0x1000) + rig.rd(lc1020e.COPY_BASE[1], 0x1000)
    check(data[0] == flash_set and data[1] == rig.rd(O.OCAL_BASE, 0x4000), 'backup files differ from flash')
    # (b) no flash operation
    check(len(rig.flash_ops()) == ops0, 'flash operations %r' % rig.flash_ops()[ops0:])
    # (c) RUNFILE windows from their logged hex; the autoranged cell; neighbours tried or skipped by rule
    dec = decisions(log)
    kept = [x for x in dec if x['verdict'] == 'kept']
    check(len(run['windows']) == len(kept), 'windows %d, kept decisions %d' % (len(run['windows']), len(kept)))
    for w, x in zip(run['windows'], kept):
        ref = ref_window(ref_raw(x['hex']), 2, 1, 'r1k', x['step'] == 'auto')
        check(all(w[k] == v for k, v in ref.items()) and w['window'] == x['window'], 'window %r against %r' % (w, ref))
    autos = [x for x in kept if x['step'] == 'auto']
    check(len(autos) == 1 and ref_raw(autos[0]['hex'])['lock'] == 0, 'autoranged %r' % autos)
    ar = ref_raw(autos[0]['hex'])
    a = (ar['c8'], ar['c6'], ar['c5'])
    pt = run['collector']['points'][0]
    tried = [tuple(c) for c, v in pt['tried']]
    check(sorted(tried + [tuple(c) for c in pt['skipped']]) == sorted(ref_neighbours(a)), 'cells %r / %r'
          % (tried, pt['skipped']))
    for c in pt['skipped']:
        c8, c6, c5 = c
        pv = ar['a_v'] * 2.0 ** (c5 - ar['c5'])
        pi = ar['a_i'] * 2.0 ** (c6 - ar['c6']) * 10.0 ** (c8 - ar['c8'])
        check(min(pv, pi) < 300 / 1.4 or max(pv, pi) > 2047.5 * 1.4, 'skipped %r with predictions %g %g' % (c, pv, pi))
    check((a[0] - 1, a[1], a[2]) not in tried, 'c8 - 1 tried')
    for x in dec:
        if x['step'] == 'neighbour' and 'hex' in x and not x['verdict'].startswith('skipped'):
            exp = ref_keep(ref_raw(x['hex']), [x['lock'][2], x['lock'][1], x['lock'][0]])
            check((x['verdict'] == 'kept') == exp, 'verdict %s of %r' % (x['verdict'], ref_raw(x['hex'])))
    # (d) every used window clean by the hooks
    bad = clean_check(log, meter, changes, closes, swaps)
    check(not bad, 'windows not clean: %r' % bad[:4])
    # (e) no LCR_SET while locked; keep-alive gaps
    locked, last, gap = False, None, 0.0
    for t, c, p in meter.sent:
        if c == C['OCAL_LOCK']:
            locked = p != R.RELEASE
        check(not (locked and c == C['LCR_SET']), 'LCR_SET while locked at %.3f' % t)
        if locked and c in (C['OCAL_LOCK'], C['OCAL_RAW']):
            if last is not None:
                gap = max(gap, t - last)
            last = t
        if not locked:
            last = None
    check(gap <= 5.0, 'keep-alive gap %.2f s' % gap)
    # (f) restore
    after = state_of(meter)
    check(same_state(before, after) and O.ctl_ocs(rig, 'LOCK') == 0 and not col.restore_failures,
          'state %r -> %r, lock %r, %r' % (before, after, O.ctl_ocs(rig, 'LOCK'), col.restore_failures))
    # (g) ocal_fit reads the RUNFILE
    ocal_fit.parse_run(run)
    NOTES.append('u01: autoranged %r, tried %d, skipped %d, kept %d' % (a, len(tried), len(pt['skipped']), len(kept)))
    return True


@case
def u02_terminals():
    """Terminals: 1 kohm, short (insertion 0), open, short (insertion 1) at fi 2, level 1,
    speed 2, n_terminal 8. The ideal source of the model gives the expected counts: the short's I
    amplitude at the least-gain cell (c8 0, c6 0) is gk 100 / |ZS B86[0, 0]|, far above saturation, so
    every cell saturates (no autoranged window: both short points named, 0 short windows); the open's
    I amplitude at its terminal cell t is gk 2^c6 R[c8] / |(1 / YO) B86[t]|: below 0.4 counts every
    sample is the midpoint (sum I' = 0, Z_nom NaN, 0 open windows), above 0.6 the windows are finite and
    kept (8)."""
    O, T, M, U = emu()
    zs = 0.03 + 2j * math.pi * 1000 * 20e-9
    yo = 2j * math.pi * 1000 * 2e-12
    src = {'r1k': O.ErrSource(lambda f: complex(1000.0, 0.0)), 'short': O.ErrSource(lambda f: zs),
           'open': O.ErrSource(lambda f: 1 / yo)}
    rig = make_rig(src['r1k'])
    parts = [R.Part('r1k', 'resistor', 1000.0), R.Part('short', 'short', insertion=0), R.Part('open', 'open'),
             R.Part('short', 'short', insertion=1)]
    plan = R.Plan(parts, fis=(2,), levels=(1,), speed=2, t_auto=4.0)
    col, meter, log, swaps = build(rig, plan, src)
    col.check(tempfile.mkdtemp(prefix='ocal_run_u02_'))
    run = col.run()
    autos = [ref_raw(x['hex']) for x in decisions(log) if x['part'] == 'r1k' and x['step'] == 'auto' and x['verdict'] == 'kept']
    check(len(autos) == 1, 'r1k autoranged %r' % autos)
    gk = gk_of(autos[0], O)
    i_short = gk * 1 * RANGE[0] / abs(zs * O.B86[(0, 0)])
    check(i_short > 2100.0, 'model: short I amplitude %g at the least gain' % i_short)
    sw = [w for w in run['windows'] if w['target'] == 'short']
    named = [s for s in run['collector']['short_points'] if s['part'] == 'short']
    check(not sw and sorted(s['insertion'] for s in named) == [0, 1]
          and all(s['reason'].startswith('autoranged reading') for s in named), 'short: %r / %r' % (sw, named))
    tc = [t for t in run['collector']['terminal_cells'] if t['part'] == 'open']
    ow = [w for w in run['windows'] if w['target'] == 'open']
    check(len(tc) == 1, 'open terminal cell %r' % tc)
    c8, c6, c5 = tc[0]['cell']
    kept_cells = {(w['c8'], w['c6'], w['c5']) for w in run['windows'] if w['target'] == 'r1k'}
    check(tuple(tc[0]['cell']) == R.terminal_cell(tuple(tc[0]['auto']), kept_cells), 'terminal cell rule')
    i_open = gk * 2 ** c6 * RANGE[c8] / abs((1 / yo) * O.B86[(c8, c6)])
    if i_open < 0.4:
        exp = 0
    elif i_open > 0.6:
        exp = 8
    else:
        exp = None
    check(exp is None or len(ow) == exp, 'open windows %d, model I amplitude %.3g at %r expects %r'
          % (len(ow), i_open, tc[0]['cell'], exp))
    check(all(w.get('insertion') == 0 for w in ow), 'open insertion')
    NOTES.append('u02: gk %.1f, short I amplitude %.3g, open cell %r I amplitude %.3g, open windows %d'
                 % (gk, i_short, tc[0]['cell'], i_open, len(ow)))
    ocal_fit.parse_run(run)
    return True


@case
def u03_overload_and_carry_over():
    """Overload verdict and the carry-over skip, 1 kohm at fi 0 (100 Hz: an
    acquisition takes 10 ms, so the three saturated acquisitions of the overload set come after the
    MEASURE that follows the lock): lock (c8 0, c6 0, c5 7) saturates ADC1, verdict "overload"
    before t_cell, taken from the overload record of the locked cell (revision 18a B4: N 0, flags
    bits 0 and 1, lock 1, Z_nom / A_V / A_I NaN); then the autoranged cell: the window w_l + 1 carries the flags of the saturated
    acquisitions (those after the last overload record) and is skipped, the next one is kept; the skipped window
    starts after the lock request (hooks), so its flags predate its own acquisitions."""
    O, T, M, U = emu()
    src = O.ErrSource(lambda f: complex(1000.0, 0.0))
    rig = make_rig(src)
    part = R.Part('r1k', 'resistor', 1000.0)
    plan = R.Plan([part], fis=(0,), levels=(1,), speed=0)
    col, meter, log, swaps = build(rig, plan, {'r1k': src})
    changes, closes = code_hooks(rig)
    col.check(tempfile.mkdtemp(prefix='ocal_run_u03_'))
    col._prepare()
    col.ctx = {'part': 'r1k', 'insertion': 0, 'fi': 0, 'level': 1, 'step': 'auto', 'lock': None}
    w_ref = col._point(0, 1)
    v, auto = col._reading(w_ref, plan.t_auto, 'auto', 0, 1, part)
    check(v == 'kept', 'autoranged reading %s' % v)
    a = R.cell_of(auto)
    sat = (0, 0, 7)
    col.ctx.update(step='neighbour', lock=[7, 0, 0])
    t0 = rig.m.now()
    w_l = col._lock(sat).window
    base, _ = col._measure()
    v, orec = col._reading(w_l, plan.t_cell, 'neighbour', 0, 1, part, codes=sat, ovl_base=base)
    check(v == 'overload' and rig.m.now() - t0 < plan.t_cell, 'saturated cell: %s after %.2f s' % (v, rig.m.now() - t0))
    # revision 18a B4: the verdict comes from the overload record of the locked cell (PROTOCOL.md 16.3)
    check(orec is not None and R.cell_of(orec) == sat and orec.lock == 1 and orec.n == 0 and orec.flags & 3 == 3
          and math.isnan(orec.z_re) and math.isnan(orec.a_v) and math.isnan(orec.a_i),
          'overload verdict not from the overload record: %r' % (orec,))
    col.ctx.update(lock=[a[2], a[1], a[0]])
    w2 = col._lock(a).window
    base, _ = col._measure()
    v, rec = col._reading(w2, plan.t_cell, 'neighbour', 0, 1, part, codes=a, ovl_base=base)
    sk = [x for x in decisions(log) if x['verdict'].startswith('skipped: flags') and x['window'] == (w2 + 1) & 0xFFFFFFFF]
    check(len(sk) == 1 and ref_raw(sk[0]['hex'])['flags'] != 0, 'carry-over window %r' % sk)
    check(v == 'kept' and rec.window == (w2 + 2) & 0xFFFFFFFF and rec.flags == 0, 'judged %s window %r' % (v, rec))
    t_lock = max(t for t, c, p in meter.sent if c == lc1020e.C['OCAL_LOCK'] and list(p) == [a[2], a[1], a[0]])
    st = window_start(sk[0]['window'], changes, closes)
    check(st is not None and st > t_lock, 'skipped window start %r, lock %.4f' % (st, t_lock))
    col.restore()
    check(not col.restore_failures and O.ctl_ocs(rig, 'LOCK') == 0, 'restore %r' % col.restore_failures)
    return True


@case
def u04_refusals_and_aborts():
    """Refusals and aborts: screen 2, calibration running (0x200050E4 = 1), hold on: Refused with
    no LCR_SET / OCAL_LOCK sent; Ctrl-C at the second prompt and a physical key at the third locked
    cell: the restore ran (STATE as found, lock word 0), the raw log holds the run, run() raised
    Aborted ("interrupted" / "lock lost")."""
    O, T, M, U = emu()
    C = lc1020e.C
    src = O.ErrSource(lambda f: complex(1000.0, 0.0))
    plan1 = R.Plan([R.Part('r1k', 'resistor', 1000.0)], fis=(2,), levels=(1,), speed=2)
    for what, act in (('screen 2', lambda r: r.ask('SCREEN', b'\x02')),
                      ('calibration running', lambda r: (r.wr(O.V_CAL_RUN, 1), r.run(0.2))),
                      ('hold', lambda r: r.ask('HOLD', b'\x01'))):
        rig = make_rig(src)
        act(rig)
        rig.run(0.3)
        col, meter, log, swaps = build(rig, plan1, {'r1k': src})
        try:
            col.check(tempfile.mkdtemp(prefix='ocal_run_u04_'))
            raise AssertionError('%s: not refused' % what)
        except R.Refused:
            pass
        check(not any(c in (C['LCR_SET'], C['OCAL_LOCK']) for _, c, _ in meter.sent), '%s: a change was sent' % what)
    # Ctrl-C at the second prompt
    rig = make_rig(src)
    plan2 = R.Plan([R.Part('r1k', 'resistor', 1000.0), R.Part('r10k', 'resistor', 10000.0)], fis=(2,), levels=(1,),
                   speed=2, bridges=False)
    col, meter, log, swaps = build(rig, plan2, {'r1k': src, 'r10k': src})
    before = state_of(meter)
    asked = []

    def prompt(part, again):
        asked.append(part.name)
        if len(asked) == 2:
            raise KeyboardInterrupt
    col.prompt = prompt
    col.check(tempfile.mkdtemp(prefix='ocal_run_u04_'))
    try:
        col.run()
        raise AssertionError('Ctrl-C: run completed')
    except R.Aborted as e:
        check(str(e) == 'interrupted', 'Ctrl-C abort %s' % e)
    after = state_of(meter)
    check(same_state(before, after) and O.ctl_ocs(rig, 'LOCK') == 0 and not col.restore_failures
          and decisions(log), 'Ctrl-C: state %r -> %r, %r' % (before, after, col.restore_failures))
    # a physical key at the third locked cell
    rig = make_rig(src)
    count = []

    def press(mt, cmd, payload, out):
        if cmd == C['OCAL_LOCK'] and bytes(payload) != R.RELEASE:
            count.append(1)
            if len(count) == 3:
                rig.press(T.KEY_UP)
    col, meter, log, swaps = build(rig, plan1, {'r1k': src}, hook=press)
    before = state_of(meter)
    ops0 = len(rig.flash_ops())
    col.check(tempfile.mkdtemp(prefix='ocal_run_u04_'))
    try:
        col.run()
        raise AssertionError('key: run completed (%d locks)' % len(count))
    except R.Aborted as e:
        check(str(e).startswith('lock lost') and len(count) == 3, 'key abort %s after %d locks' % (e, len(count)))
    after = state_of(meter)
    check(same_state(before, after) and O.ctl_ocs(rig, 'LOCK') == 0 and not col.restore_failures,
          'key: state %r -> %r, %r' % (before, after, col.restore_failures))
    NOTES.append('u04: flash operations during the key case: %d '
                 % (len(rig.flash_ops()) - ops0))
    return True


def identifiability(fi):
    """The owner's four references at fi, three levels, bridges, speed 2 (decision of 2026-11-28)."""
    O, T, M, U = emu()
    EmuMeter, EmuClock, NoisyErr = emu_classes()
    src = {n: NoisyErr(lambda f, v=v: complex(v, 0.0)) for n, v in OWNER}
    rig = make_rig(src['r100'])
    plan = R.Plan([R.Part(n, 'resistor', v) for n, v in OWNER], fis=(fi,), levels=(0, 1, 2), speed=2)
    col, meter, log, swaps = build(rig, plan, src)
    col.check(tempfile.mkdtemp(prefix='ocal_run_u05_'))
    run = col.run()
    check(not col.restore_failures and not run['collector']['dropped_fi'], 'restore %r, dropped %r'
          % (col.restore_failures, run['collector']['dropped_fi']))
    val = dict(OWNER)
    dec = decisions(log)
    autos = {}
    for x in dec:
        if x['step'] == 'auto' and x['verdict'] == 'kept':
            autos[(x['part'], x['level'])] = ref_raw(x['hex'])
    check(len(autos) == 12, 'autoranged readings %d' % len(autos))
    # verdicts against the model; the skip rule never drops a cell the model keeps
    wins = run['windows']
    order = sorted(OWNER, key=lambda p: p[1])
    marginal = 0
    for pt in run['collector']['points']:
        part, li = pt['part'], pt['level']
        gk = gk_of(autos[(part, li)], O)
        if pt['pass'] == 'normal':
            ar = autos[(part, li)]
            cand = ref_neighbours((ar['c8'], ar['c6'], ar['c5']))
        else:
            k = [n for n, _ in order].index(part)
            nb = [order[j][0] for j in (k - 1, k + 1) if 0 <= j < len(order)]
            nk = {(w['c8'], w['c6'], w['c5']) for w in wins if w['target'] in nb and not w.get('bridge')}
            own = {(w['c8'], w['c6'], w['c5']) for w in wins if w['target'] == part and w['level'] == li
                   and not w.get('bridge')}
            cand = sorted(nk - own)
            check(sorted(tuple(c) for c in pt['cells']) == cand, '%s level %d bridge cells %r, expected %r'
                  % (part, li, pt['cells'], cand))
        got = {tuple(c): v for c, v in pt['tried']}
        got.update({tuple(c): 'skipped' for c in pt['skipped']})
        check(sorted(got) == sorted(cand), '%s %s level %d: cells %r, expected %r' % (part, pt['pass'], li, sorted(got), cand))
        for c in cand:
            mv = model_verdict(model_amp(gk, c, val[part], O))
            if mv == 'marginal':
                marginal += 1
                continue
            check((got[c] == 'kept') == (mv == 'kept'), '%s %s level %d cell %r: %s, model %s %r'
                  % (part, pt['pass'], li, c, got[c], mv, model_amp(gk, c, val[part], O)))
    # identifiability: exact rank with the widened limits against ocal_fit
    rf = ocal_fit.fit_run(run)
    ff = rf.fits[fi]
    exp = exact_bits(wins, run['resistors'], R.FREQ_HZ[fi])
    got = (ff.raw.zmag, ff.raw.zpha, ff.raw.nmag, ff.raw.npha)
    check(got == exp, 'identified masks %r, exact rank %r' % (['%X' % v for v in got], ['%X' % v for v in exp]))
    check(not [a for c in ocal_fit.COMPS for a in ff.anchors[c] if a['dropped']], 'an anchor was dropped')
    zm, zp, nm, npa = exp
    full = lambda c8, c6, c5: (zm >> (8 * c8 + c6)) & 1 and (zp >> (8 * c8 + c6)) & 1 and (nm >> c5) & 1 and (npa >> c5) & 1
    auto_cells = sorted({(w['c8'], w['c6'], w['c5']) for w in wins if w['autoranged']})
    bad = [list(c) for c in auto_cells if not full(*c)]
    check(ff.ok == (not bad), 'fit ok %r, autoranged cells without four bits %r, reasons %r' % (ff.ok, bad, ff.reasons))
    check(sorted(b['cell'] for b in ff.bad_cells) == sorted(bad), 'bad cells %r, expected %r' % (ff.bad_cells, bad))
    # the products of every cell with four bits against the truth 1 / (A5 B86)
    sd = max(math.sqrt(w['sigma2_v'] / w['a_v'] ** 2 + w['sigma2_i'] / w['a_i'] ** 2) for w in wins)
    tol = 10 * sd
    worst = 0.0
    for c8 in range(4):
        for c6 in range(8):
            for c5 in range(8):
                if full(c8, c6, c5):
                    q = ff.raw.zeta[8 * c8 + c6] * ff.raw.nu[c5] * O.A5[c5] * O.B86[(c8, c6)]
                    worst = max(worst, abs(math.log(abs(q))), abs(cmath.phase(q)))
    check(worst <= tol, 'worst product error %.3g, tolerance %.3g' % (worst, tol))
    lines, _ = R.fit_report(run)
    NOTES.append('u05 fi %d: %d windows (%d bridge), %d marginal cells, masks %s, worst %.2g / tol %.2g; %s'
                 % (fi, len(wins), sum(1 for w in wins if w.get('bridge')), marginal, ['%X' % v for v in got],
                    worst, tol, ' | '.join(l.strip() for l in lines if l.startswith('fi %d' % fi) or l.startswith('    '))))
    return True


@case
def u06_quick_10_khz():
    """The quick calibration (OWN_CAL_DESIGN revision 11) at fi 3 (10 kHz), level 2: one autoranged window per
    reference and only its c5 -1 / +1 neighbours, no bridge; the partial fit writes the cells of the anchored references (99.986,
    1000, 9997.9 ohm) with all four bits, matching the model's truth, and lists every other autoranged cell (the
    99988 ohm, no anchor above 10 kohm at 10 kHz) as a vendor-path cell instead of blocking the frequency."""
    a, _ = R.parse_args(['d', '--quick', '--resistor', 'r1k=1000'])
    check(a.visits and a.quick and a.level == 2, 'quick args %r' % vars(a))
    a, _ = R.parse_args(['d', '--quick', '--level', '0', '--resistor', 'r1k=1000'])
    check(a.level == 0, 'level %r' % a.level)
    for bad in (['d', '--level', '1', '--resistor', 'r1k=1000'], ['d', '--quick', '--resistor', 'r1k=1000', '--coverage',
                                                                   'r1=1']):
        try:
            R.parse_args(bad)
            raise AssertionError('accepted %r' % bad)
        except SystemExit:
            pass
    fi = 3
    O, T, M, U = emu()
    EmuMeter, EmuClock, NoisyErr = emu_classes()
    src = {n: NoisyErr(lambda f, v=v: complex(v, 0.0)) for n, v in OWNER}
    rig = make_rig(src['r100'])
    plan = R.Plan([R.Part(n, 'resistor', v) for n, v in OWNER], fis=(fi,), levels=(2,), speed=2, bridges=False,
                  neighbours='c5')
    col, meter, log, swaps = build(rig, plan, src)
    col.check(tempfile.mkdtemp(prefix='ocal_run_u06_'))
    run = col.run()
    check(not col.restore_failures and not run['collector']['dropped_fi'], 'restore %r, dropped %r'
          % (col.restore_failures, run['collector']['dropped_fi']))
    check(run['collector']['plan']['neighbours'] == 'c5', 'plan %r' % run['collector']['plan'])
    allw = run['windows']
    wins = [w for w in allw if w['autoranged']]
    check(len(wins) == len(OWNER) and all(not w.get('bridge') and w['level'] == 2 for w in allw),
          'windows %r' % [(w['target'], w['autoranged'], w.get('bridge'), w['level']) for w in allw])
    pts = run['collector']['points']
    check(len(pts) == len(OWNER) and all(p['pass'] == 'normal' for p in pts), 'points %r' % pts)
    for p in pts:
        c8, c6, c5 = p['cell']
        tried = [tuple(c) for c, _ in p['tried']] + [tuple(c) for c in p['skipped']]
        check(sorted(tried) == sorted((c8, c6, c5 + d) for d in (-1, 1) if 0 <= c5 + d <= 7),
              '%s neighbours %r of cell %r' % (p['part'], tried, p['cell']))
    nonauto = [w for w in allw if not w['autoranged']]
    acell = {p['part']: tuple(p['cell']) for p in pts}
    check(all((w['c8'], w['c6']) == acell[w['target']][:2] and abs(w['c5'] - acell[w['target']][2]) == 1
              for w in nonauto), 'neighbour windows %r' % [(w['target'], w['c8'], w['c6'], w['c5']) for w in nonauto])
    verdicts = [(p['part'], p['tried'], p['skipped']) for p in pts]
    rf = ocal_fit.fit_run(run)
    ff = rf.fits[fi]
    check(ff.partial and not ff.bad_cells, 'partial %r, bad cells %r' % (ff.partial, ff.bad_cells))
    o = ff.out
    full = lambda c8, c6, c5: ((o.zmag >> (8 * c8 + c6)) & 1 and (o.zpha >> (8 * c8 + c6)) & 1 and (o.nmag >> c5) & 1
                               and (o.npha >> c5) & 1)
    cell = {w['target']: (w['c8'], w['c6'], w['c5']) for w in wins}
    anchored = [n for n, v in OWNER if 95.0 <= v <= 1e4]
    check(all(full(*cell[n]) for n in anchored), 'anchored cells %r, written %08X %08X %02X %02X'
          % ([cell[n] for n in anchored], o.zmag, o.zpha, o.nmag, o.npha))
    vend = sorted(c for c in set(cell.values()) if not full(*c))
    check(sorted(tuple(v['cell']) for v in ff.vendor_cells) == vend, 'vendor cells %r, expected %r'
          % (ff.vendor_cells, vend))
    check(cell['r100k'] in vend or cell['r100k'] in [cell[n] for n in anchored], 'r100k cell %r' % (cell['r100k'],))
    check(ff.ok and not ff.reasons, 'ok %r, reasons %r' % (ff.ok, ff.reasons))
    sd = max(math.sqrt(w['sigma2_v'] / w['a_v'] ** 2 + w['sigma2_i'] / w['a_i'] ** 2) for w in wins)
    worst = 0.0
    for n in anchored:
        c8, c6, c5 = cell[n]
        q = o.zeta[8 * c8 + c6] * o.nu[c5] * O.A5[c5] * O.B86[(c8, c6)]
        worst = max(worst, abs(math.log(abs(q))), abs(cmath.phase(q)))
    check(worst <= 10 * sd, 'worst product error %.3g, tolerance %.3g' % (worst, 10 * sd))
    check(sorted(a['target'] for a in ff.after) == sorted(anchored)
          and all(abs(a['mag_ppm']) <= 10 * sd * 1e6 and abs(a['pha_urad']) <= 10 * sd * 1e6 for a in ff.after),
          'after %r' % ff.after)
    lines, out = R.fit_report(run)
    check(len([l for l in lines if 'vendor path' in l]) == len(vend), 'report %r' % lines)
    NOTES.append('u06: cells %r, vendor %r, neighbours %r, worst %.2g / tol %.2g, after %r; %s'
                 % (cell, vend, verdicts, worst, 10 * sd,
                    [(a['target'], round(a['mag_ppm']), round(a['pha_urad'])) for a in ff.after], ' | '.join(l.strip() for l in lines if l.startswith('fi %d' % fi)
                                                           or l.startswith('    '))))
    return True


@case
def u05a_owner_set_1_khz():
    """Identifiability at fi 2 (1 kHz): every reference anchors magnitude and phase (95 ohm .. 100 kohm)."""
    return identifiability(2)


@case
def u05b_owner_set_10_khz():
    """Identifiability at fi 3 (10 kHz): 99.986 ohm anchors magnitude and phase, 99988 ohm nothing; the
    bridges decide whether row c8 3 is identified (the expectation from the model)."""
    return identifiability(3)


# ---------------------------------------------------------------------------------------------
# revision 8: the sweep collector on a model meter (h_off cases, no emulator, no serial port)
# ---------------------------------------------------------------------------------------------
#
# ModelMeter answers every command of the collector's allow-list from a model: the part in the
# terminals (set by the prompt), amplitudes per volt by the divider of R8b.1 (ocal_run.per_volt_pred),
# Z_nom = Z_part x exp(noise) with the window formula's noise (s2 = ocal_fit.N0_ASSUMED of the codes,
# N 479) times kappa, the reference channel the larger amplitude, saturation (flags bit 0) above 2047.5
# counts (or above `edge` for I code 0 under the lock), a window every 1.05 s after the last change
# (LCR_SET, OCAL_LOCK, OCAL_LEVEL restart it). The noise of a window comes from random.Random keyed by
# (seed, part, fi, bias, codes, drive, count) with count per configuration since the part's insertion,
# so a run stopped between insertions and resumed draws the same windows as one uninterrupted run.

import random  # noqa: E402
import zlib  # noqa: E402

PARTS8 = (('r100', 'anchor', 99.986), ('r1k', 'anchor', 1000.0), ('r10k', 'anchor', 9997.9),
          ('r100k', 'anchor', 99988.0), ('r10', 'coverage', 10.0), ('r1', 'coverage', 1.0),
          ('r1m', 'coverage', 1e6), ('r10m', 'coverage', 1e7))
LEVELS = (0.1, 0.3, 0.6)
CAPS8 = 0x3FEFFFFF


def parts8(names=None):
    return [R.Part8(n, k, v, 0.001 if k == 'anchor' else 0.0) for n, k, v in PARTS8 if names is None or n in names]


class ModelMeter(lc1020e.Meter):
    T_WINDOW = 1.05

    def __init__(self, clock, seed=1, kappa=1.0, caps=CAPS8, uid=UID, firmware=b'test', slots=None, t_on=3600.0,
                 z_fn=None, s2_fn=None, adc_fn=None, edge=None):
        lc1020e.Meter.__init__(self, connect=False)
        self.clock, self.seed, self.kappa, self.caps, self.uid, self.firmware = clock, seed, kappa, caps, uid, firmware
        self.slots = slots if slots is not None else bytes(0x4000)
        self.t_on, self.z_fn, self.s2_fn, self.adc_fn, self.edge = t_on, z_fn, s2_fn, adc_fn, edge
        self.values = {n: v for n, k, v in PARTS8}
        self.values.update({'short': 0.05, 'open': 5e8})
        self.part = None
        self.fi, self.li, self.bi, self.range, self.speed = 2, 2, 0, 0, 0
        self.lock = None
        self.damp = 0.0
        self.t_damp = 0.0
        self.t_change = 0.0
        self.w0 = 100
        self.prev = None
        self.cache = {}
        self.count = {}
        self.sent = []
        self.ocal_crc = 0x12345678

    def insert(self, name):
        self.part = name
        self.count = {}
        self._change()

    # -- the model ---------------------------------------------------------------------------------
    def _drive(self):
        return self.damp if (self.lock is not None and self.damp) else LEVELS[self.li]

    def _codes(self, z):
        if self.lock is not None:
            return self.lock
        c8 = min(3, max(0, int(round(math.log10(max(abs(z), 100.0) / 100.0)))))
        v0, i0 = R.per_volt_pred(abs(z), c8)
        a = self._drive()
        c5 = max([c for c in range(8) if v0 * a * 2 ** c <= 1800.0] or [0])
        c6 = max([c for c in range(8) if i0 * a * 2 ** c <= 1800.0] or [0])
        return c5, c6, c8

    def _record(self, w):
        if w in self.cache:
            return self.cache[w]
        name = self.part or 'open'
        z = complex(self.values[name], 0.0)
        if self.z_fn is not None:
            z = self.z_fn(name, self.fi, self.bi, self.clock.now(), self)
        c5, c6, c8 = self._codes(z)
        v0, i0 = R.per_volt_pred(abs(z), c8)
        a = self._drive()
        av, ai = v0 * a * 2 ** c5, i0 * a * 2 ** c6
        n0 = ocal_fit.N0_ASSUMED
        s2v, s2i = n0[('V', c5)], n0[('I', c6)]
        if self.s2_fn is not None:
            s2v, s2i = self.s2_fn(name, c5, c6, a, s2v, s2i)
        var = s2v / (64.0 * 479 * av * av) + s2i / (64.0 * 479 * ai * ai)
        tb = R.f32bits(self.damp) if (self.lock is not None and self.damp) else 0
        key = (self.seed, name, self.fi, self.bi, c5, c6, c8, tb)
        k = self.count.get(key, 0)
        self.count[key] = k + 1
        rng = random.Random(zlib.crc32(repr(key + (k,)).encode()))
        sd = self.kappa * math.sqrt(var)
        zn = z * cmath.exp(complex(rng.gauss(0.0, sd), rng.gauss(0.0, sd)))
        flags = 0
        if av > 2047.5 or ai > 2047.5 or (self.edge is not None and self.lock is not None and c6 == 0 and ai > self.edge):
            flags = 1
        ref_i = 1 if ai >= av else 0
        cls = 1 if min(av / math.sqrt(s2v), ai / math.sqrt(s2i)) >= ocal_fit.NEED_K else 0
        mid = 2048                         # the model's ADC midpoint ([R3 fix]: the rail rule is 4095 / 0)
        adc1 = (min(4095, int(mid + av)), max(0, int(mid - av)), mid)
        adc2 = (min(4095, int(mid + ai)), max(0, int(mid - ai)), mid)
        if self.adc_fn is not None:
            adc1, adc2 = self.adc_fn(name, c5, c6, a, adc1, adc2)
        rec = struct.pack('<IBBBBIffHBBffffffHHHHHHf', w & 0xFFFFFFFF, c5, c6, c8, int(self.lock is not None),
                          R.FREQ_HZ[self.fi], LEVELS[self.li], (0.0, 0.5)[self.bi], 479, cls | (ref_i << 1), flags,
                          zn.real, zn.imag, av, ai, s2v, s2i, adc1[0], adc1[1], adc1[2], adc2[0], adc2[1], adc2[2],
                          self.damp if (self.lock is not None and self.damp) else 0.0)
        self.cache[w] = rec
        return rec

    def _latest(self):
        k = int((self.clock.now() - self.t_change) / self.T_WINDOW)
        if k < 1:
            return self.prev if self.prev is not None else self._record(self.w0)
        return self._record(self.w0 + k)

    def _change(self):
        self.prev = self._latest()
        self.w0 = struct.unpack_from('<I', self.prev, 0)[0]
        self.cache = {self.w0: self.prev}
        self.t_change = self.clock.now()

    def request(self, cmd, payload=b'', timeout=None, on_frame=None):
        self.sent.append((round(self.clock.now(), 4), cmd, bytes(payload)))
        C = lc1020e.C
        if cmd == C['INFO']:
            return 0, struct.pack('<BI16s12sBIII', 1, self.caps, self.firmware, self.uid, 1, 3, 0x30000, 0)
        if cmd == C['STATE']:
            return 0, struct.pack('<BHBBBIffBBBBBBBHBI', 1, 0, 1, 1, 4, R.FREQ_HZ[self.fi], LEVELS[self.li],
                                  (0.0, 0.5)[self.bi], self.range, self.speed, 0, 0, 0, 0xFF, 1, 0, 0,
                                  int((self.clock.now() + self.t_on) * 1000) & 0xFFFFFFFF)
        if cmd == C['LCR_TABLES']:
            lid = payload[0]
            if lid == 2:
                return 0, lcr_list(2, 1, b'FREQ', list(R.FREQ_HZ), [b'f'] * 6)
            if lid == 3:
                return 0, lcr_list(3, 2, b'AMP', list(LEVELS), [b'a'] * 3)
            return 0, lcr_list(4, 2, b'BIAS', [0.0, 0.5], [b'b'] * 2)
        if cmd == C['LCR_SET']:
            s, i = payload[0], payload[1]
            if s == 2:
                self.fi = i
            elif s == 3:
                if i == 2 and self.bi:
                    return 3, bytes(66)
                self.li = i
            elif s == 4:
                self.bi = i
                if i and self.li == 2:
                    self.li = 1
            elif s == 5:
                if self.lock is not None:
                    return 3, bytes(66)
                self.range = i
            elif s == 6:
                self.speed = i
            self._change()
            return 0, bytes(66)
        if cmd == C['MEASURE']:
            rec = lc1020e.OcalRaw.parse(self._latest())
            d = bytearray(66)
            struct.pack_into('<I', d, 0, rec.window)
            struct.pack_into('<I', d, 41, OVL if rec.flags & 1 else R.f32bits(abs(complex(rec.z_re, rec.z_im))))
            d[65] = 4 if self.lock is not None else 0
            return 0, bytes(d)
        if cmd == C['OCAL_INFO']:
            active = self.slots[:4] == struct.pack('<I', 0x4C41434F)
            ln = struct.unpack_from('<I', self.slots, 8)[0] if active else 0
            d = struct.pack('<IBBHIIIBBBBHBBI', 1 | 2 if active else 0, 0 if active else 0xFF, 1, ln, 1, 0,
                            self.ocal_crc, 0, 0, 0, 0, 26, 0, 0, 0) + bytes(32)
            return 0, d
        if cmd == C['OCAL_READ']:
            slot, off, ln = struct.unpack('<BHH', payload)
            return 0, self.slots[0x2000 * slot + off:0x2000 * slot + off + ln]
        if cmd == C['CAL_READ']:
            copy, off, ln = struct.unpack('<BHH', payload)
            return 0, bytes(ln)
        if cmd == C['OCAL_LOCK']:
            before = self._latest()
            if bytes(payload) == R.RELEASE:
                self.lock = None
                self.damp = 0.0
            else:
                self.lock = (payload[0], payload[1], payload[2])
            self._change()
            return 0, before
        if cmd == C['OCAL_RAW']:
            return 0, self._latest()
        if cmd == C['OCAL_LEVEL']:
            v = struct.unpack('<f', payload)[0]
            before = self._latest()
            if v != 0.0 and self.lock is None:
                return 3, before
            self.damp = v
            self.t_damp = self.clock.now()
            self._change()
            return 0, before
        return 1, b''


class Shield(object):
    def __init__(self):
        self.n = 0

    @contextlib.contextmanager
    def __call__(self):
        self.n += 1
        yield


def collector8(meter, clock, plan, prompt=None, outdir=None, log=None, shield=None):
    """A SweepCollector on the model meter; the prompt inserts the part (prompt(part, again) may wrap it) and
    answers the plan point's DECISION with GO."""
    def ins(part, again):
        if part.kind == 'decision':
            return 'GO'
        meter.insert(part.name if part.kind not in ('short', 'open') else part.kind)
    col = R.SweepCollector(meter, clock, prompt or ins, log or ListLog(), plan, note='h8', unix_time=1764400000,
                           shield=shield)
    return col


def started(meter, clock, plan, outdir, prompt=None, shield=None):
    """check() and backup() done."""
    col = collector8(meter, clock, plan, prompt=prompt, shield=shield)
    col.check(outdir)
    col.backup(outdir, 'test')
    return col


# Frequencies of the cases that need a round 2. At one frequency sweep 2 runs in the same stay and block as
# sweep 1, every point's locks lie in one block, the block variance is not estimable (noise_laws
# 'block_estimable' False, held at the top of VAR_LIMS) and P proves every plan out of reach: round 2 is
# empty. With two frequencies sweep 2 lies in other stays (R10c.3 item 3) and P plans round 2.
FIS_R2 = (1, 2)


def plan8(names=None, **kw):
    kw.setdefault('fis', (2,))
    kw.setdefault('bias', False)
    kw.setdefault('poll', 0.5)
    return R.Plan8(parts8(names), **kw)


def strip(ws):
    return [{k: v for k, v in w.items() if k not in ('t', 'window')} for w in ws]


class Stop(Exception):
    pass


def stop_at(meter, name, again_too=False):
    """A prompt that inserts the part, answers the plan point with GO and raises KeyboardInterrupt when asked
    for part `name`."""
    def p(part, again):
        if part.kind == 'decision':
            return 'GO'
        if part.name == name:
            raise KeyboardInterrupt
        meter.insert(part.name if part.kind not in ('short', 'open') else part.kind)
    return p


def _run8(meter, clock, plan, outdir, prompt=None, state=None, shield=None):
    col = collector8(meter, clock, plan, prompt=prompt, shield=shield)
    if state is not None:
        col.resume_check(outdir, state)
        col.check(outdir)
    else:
        col.check(outdir)
        col.backup(outdir, 'test')
    return col, col.run8(outdir, 'test', state)


def _state_of(outdir):
    names = [n for n in os.listdir(outdir) if n.endswith('-state.json')]
    with open(os.path.join(outdir, names[0])) as fh:
        return json.load(fh)


@case
def h_off_read():
    """h-off-read: the active record is read with OCAL_READ (the backup) before any OCAL_LOCK and lands in the
    RUNFILE byte for byte."""
    import test_ocal_fit as TF
    rec = TF.make_record(struct.pack('<HH', 5, 4) + struct.pack('<HH', 9, 0))
    slots = rec + bytes(0x4000 - len(rec))
    clock = FakeClock()
    m = ModelMeter(clock, slots=slots)
    d = tempfile.mkdtemp(prefix='ocal_run_h8_')
    col, run = _run8(m, clock, plan8(), d)
    C = lc1020e.C
    cmds = [c for _, c, _ in m.sent]
    first_lock = cmds.index(C['OCAL_LOCK'])
    check(cmds[:first_lock].count(C['OCAL_READ']) == 64, 'OCAL_READ before the first OCAL_LOCK: %d'
          % cmds[:first_lock].count(C['OCAL_READ']))
    check(run['active_record'] == rec.hex() and col.bias_limit == 9, 'active record %r, bias limit %r'
          % (run['active_record'][:40] if run['active_record'] else None, col.bias_limit))
    ocal_fit.parse_run8(run)
    return True


@case
def h_off_restore():
    """h-off-restore: every exit (complete, Ctrl-C at a prompt, an OCAL_LEVEL refused) runs the restore in the
    shield: OCAL_LEVEL 0, then the release, then (when the bias was changed) LCR_SET bias 0 before frequency,
    level, bias, speed, range. (The deliberate stop at the plan point is h_off10c_planpoint.)"""
    C = lc1020e.C

    def tail(m, n0):
        return [(c, p) for _, c, p in m.sent[n0:]]

    def check_restore(m, col, what, bias=False):
        seq = [(c, p) for _, c, p in m.sent if c in (C['OCAL_LEVEL'], C['OCAL_LOCK'], C['LCR_SET'])]
        k = max(i for i, (c, p) in enumerate(seq) if c == C['OCAL_LEVEL'] and p == struct.pack('<f', 0.0))
        rest = seq[k:]
        check(rest[0] == (C['OCAL_LEVEL'], struct.pack('<f', 0.0)) and rest[1] == (C['OCAL_LOCK'], R.RELEASE),
              '%s: restore begins %r' % (what, rest[:2]))
        sets = [p for c, p in rest[2:] if c == C['LCR_SET']]
        want = ([b'\x04\x00'] if bias else []) + [bytes((2, 2)), bytes((3, 2)), bytes((4, 0)), bytes((6, 0)), bytes((5, 0))]
        check(sets == want, '%s: restore LCR_SET %r, expected %r' % (what, sets, want))
        check(m.lock is None and m.damp == 0.0 and not col.restore_failures, '%s: lock %r damp %r failures %r'
              % (what, m.lock, m.damp, col.restore_failures))
    # complete (the plan at fi 2 with the bias pass, the end 1K; bias 0 first in the restore only when P
    # planned bias locks and the collector set the bias)
    clock = FakeClock()
    m = ModelMeter(clock)
    sh = Shield()
    col, run = _run8(m, clock, plan8(bias=True), tempfile.mkdtemp(prefix='ocal_run_h8_'), shield=sh)
    check(sh.n == 1, 'shield %d' % sh.n)
    check_restore(m, col, 'complete', bias=col.bias_changed)
    # Ctrl-C at the second prompt
    clock = FakeClock()
    m = ModelMeter(clock)
    try:
        _run8(m, clock, plan8(), tempfile.mkdtemp(prefix='ocal_run_h8_'), prompt=stop_at(m, 'r1'))
        raise AssertionError('Ctrl-C: the run completed')
    except R.Aborted as e:
        check(str(e) == 'interrupted', 'Ctrl-C: %s' % e)
    # an OCAL_LEVEL answered with status 3 (the lock released under it)
    clock = FakeClock()
    m = ModelMeter(clock)
    orig = m.request
    state = {'n': 0}

    def req(cmd, payload=b'', timeout=None, on_frame=None):
        if cmd == C['OCAL_LEVEL'] and payload != struct.pack('<f', 0.0):
            state['n'] += 1
            if state['n'] == 5:
                return 3, m._latest()
        return orig(cmd, payload, timeout, on_frame)
    m.request = req
    col = collector8(m, clock, plan8())
    col.check(tempfile.mkdtemp(prefix='ocal_run_h8_'))
    d = tempfile.mkdtemp(prefix='ocal_run_h8_')
    col.backup(d, 'test')
    try:
        col.run8(d, 'test')
        raise AssertionError('status 3: the run completed')
    except R.Aborted as e:
        check('OCAL_LEVEL' in str(e) and 'status 3' in str(e), 'status 3: %s' % e)
    m.request = orig
    check_restore(m, col, 'OCAL_LEVEL status 3')
    return True


@case
def h_off_target():
    """h-off-target: the targeted steps (top: the code at 2030 counts, floor: 0.97 x its needed floor, the drive
    clamped to 0.05 .. 1.1 V, the other channel in band) and the I0 bisection: drives x 2^(1/12) to the overload,
    then five halvings, the bracket at most 1 / 538 of the clean drive."""
    cands = {}
    for n, k, v in PARTS8:
        p = R.Part8(n, k, v)
        ac8 = min(3, max(0, int(round(math.log10(max(v, 100.0) / 100.0)))))
        for c8 in R.pair_c8s(p, ac8):
            cands[(n, c8)] = R.per_volt_pred(v, c8)
    tp = R.targeted_plan(cands, {})
    check(len(tp) == 32, 'targeted steps %d of 32' % len(tp))
    for (ch, c, kind), (pair, a, cell) in tp.items():
        v0, i0 = cands[pair]
        x0, o0 = (v0, i0) if ch == 'V' else (i0, v0)
        target = 2030.0 if kind == 'top' else 0.97 * ocal_fit.needed_range((ch, c), {})[0]
        check(0.05 <= a <= 1.1, '%s%d %s drive %g' % (ch, c, kind, a))
        if 0.05 < a < 1.1:
            check(abs(x0 * a * 2 ** c / target - 1.0) < 1e-9, '%s%d %s amplitude %g, target %g' % (ch, c, kind, x0 * a * 2 ** c, target))
        oc = cell[1] if ch == 'V' else cell[0]
        check(620.0 <= o0 * a * 2 ** oc <= 2040.0 and (cell[0] if ch == 'V' else cell[1]) == c,
              '%s%d %s partner %d at %g' % (ch, c, kind, oc, o0 * a * 2 ** oc))
    bp = R.bisect_plan(cands)
    check(sorted(bp) == [1, 2, 3], 'bisect c8 %r' % sorted(bp))
    clock = FakeClock()
    edge = 1900.0
    m = ModelMeter(clock, edge=edge)
    col = started(m, clock, plan8(), tempfile.mkdtemp(prefix='ocal_run_h8_'))
    col._prepare()
    pair, a0, c5 = bp[1]
    part = [p for p in col.plan.parts if p.name == pair[0]][0]
    m.insert(part.name)
    a = col._auto(part, 2, 0)
    col.read8[(part.name, 2)] = R.per_volt(a, a['c8'])[:2] + (a['c8'],)
    i0 = R.per_volt(a, 1)[1]
    n0 = len(m.sent)
    col._bisect(part, 1, a0, c5, 2, 0)
    drives = [struct.unpack('<f', p)[0] for _, c, p in m.sent[n0:] if c == lc1020e.C['OCAL_LEVEL']]
    over = [d for d in drives if i0 * d > edge]
    k = drives.index(over[0])
    check(all(abs(drives[j + 1] / drives[j] - 2 ** (1 / 12.0)) < 1e-6 for j in range(k)), 'overshoot ratio %r' % drives[:k + 1])
    halv = drives[k + 1:]
    check(len(halv) == 5, 'halvings %d: %r' % (len(halv), halv))
    lo, hi = (drives[k - 1] if k else a0 / 2 ** (1 / 12.0)), drives[k]
    for d in halv:
        check(abs(d - 0.5 * (lo + hi)) < 1e-6, 'halving %g of %g .. %g' % (d, lo, hi))
        if i0 * d > edge:
            hi = d
        else:
            lo = d
    check((hi - lo) / lo <= 1.0 / 538.0 + 1e-9, 'bracket %g .. %g' % (lo, hi))
    col.restore()
    return True


@case
def h_off_parts():
    """h-off-parts: the plan is refused without the 1 ohm, 10 ohm, 1 Mohm or 10 Mohm part (each named); without
    0.1 ohm it is made (the terminals before the end 1K, R10c.2) and the listed shortfall estimate names V6 to
    49.0 and V7 to 98.0 counts."""
    for missing in ('r1', 'r10', 'r1m', 'r10m'):
        try:
            R.Plan8(parts8([n for n, _, _ in PARTS8 if n != missing]))
            raise AssertionError('no %s: plan made' % missing)
        except ValueError as e:
            role = {'r1': '1R', 'r10': '10R', 'r1m': '1M', 'r10m': '10M'}[missing]
            check(role in str(e), 'no %s: %s' % (missing, e))
    plan = R.Plan8(parts8())
    check([p.name for p in plan.parts][:3] == ['r1k', 'r1', 'r10'] and [p.kind for p in plan.parts][-4:-1] ==
          ['short', 'open', 'short'] and (plan.parts[-1].name, plan.parts[-1].insertion) == ('r1k', 'end'),
          'order %r' % [(p.name, p.insertion) for p in plan.parts])
    lines = R.shortfall_estimate(plan.parts)
    check('49.0' in lines[0] and '98.0' in lines[1], 'shortfall %r' % lines)
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        rc = R.main(['out', '--resistor', 'r1k=1000', '--coverage', 'r1=1', '--coverage', 'r10=10', '--coverage',
                     'r1m=1e6'])
    check(rc == 1 and 'refused' in out.getvalue() and '10M' in out.getvalue(), 'CLI without 10 Mohm: %r %r'
          % (rc, out.getvalue()))
    return True


@case
def h_off_insfile():
    """h-off-insfile: each insertion file is opened with mode x (an orphan file of the same index is left as it
    is and the next free name taken), the state file is replaced atomically (no temporary left, every named
    file's SHA-256 matching), and a stop between the insertion file and the state update leaves that insertion
    to be collected again on resume."""
    clock = FakeClock()
    m = ModelMeter(clock)
    d = tempfile.mkdtemp(prefix='ocal_run_h8_')
    col = collector8(m, clock, plan8(), prompt=stop_at(m, 'r100'))
    col.check(d)
    col.backup(d, 'test')
    calls = {'n': 0}
    orig = col._save_state

    def failing(base):
        calls['n'] += 1
        if calls['n'] == 4:              # new_state, ins00, ins01, then the state after ins02
            raise R.Aborted('simulated stop between the insertion file and the state')
        return orig(base)
    col._save_state = failing
    try:
        col.run8(d, 'test')
        raise AssertionError('the simulated stop did not stop the run')
    except R.Aborted as e:
        check('simulated stop' in str(e), str(e))
    st = _state_of(d)
    check([i['index'] for i in st['insertions']] == [0, 1], 'state after the stop %r' % st['insertions'])
    files = sorted(n for n in os.listdir(d) if '-ins' in n)
    check(len(files) == 3 and not [n for n in os.listdir(d) if n.endswith('.tmp')], 'files %r' % files)
    for i in st['insertions']:
        with open(os.path.join(d, i['file'])) as fh:
            check(hashlib.sha256(fh.read().encode()).hexdigest() == i['sha256'], 'SHA-256 of %s' % i['file'])
    try:
        open(os.path.join(d, files[0]), 'x')
        raise AssertionError('mode x reopened an insertion file')
    except FileExistsError:
        pass
    m2 = ModelMeter(clock)
    col2 = collector8(m2, clock, plan8(), prompt=stop_at(m2, 'r100'))
    col2.resume_check(d, st)
    col2.check(d)
    try:
        col2.run8(d, 'test', st)
        raise AssertionError('the resumed run did not stop at r100')
    except R.Aborted as e:
        check(str(e) == 'interrupted', str(e))
    st2 = _state_of(d)
    names = [i['file'] for i in st2['insertions']]
    check([i['index'] for i in st2['insertions']] == [0, 1, 2] and names[2].endswith('-ins02-2.json'),
          'state after the resume %r' % names)
    return True


@case
def h_off_resume():
    """h-off-resume: a run stopped (Ctrl-C) at the fourth prompt and resumed gives the same windows and records
    as an uninterrupted run on the same model (apart from times and window numbers); a changed UID, firmware,
    plan, active record CRC or insertion file is refused with nothing sent but INFO and OCAL_INFO. Every
    coverage resistor's actual value is asked once, at its first insertion (r10 given as 10.5 ohm, the others kept):
    run A asks each single once; run B before the stop and after the resume asks disjoint sets covering them
    (the resume restores r10's value from the state); the RUNFILE and parse_run8 carry 10.5, nominal 10."""
    names = None

    def valued(inner, asked):
        def p(part, again):
            r = inner(part, again)
            if part.ask_value:
                asked.append(part.name)
                return 10.5 if part.name == 'r10' else None
            return r
        return p
    singles = sorted(n for n, k, _ in PARTS8 if k == 'coverage')   # the anchors' certificate values are not asked
    clock = FakeClock()
    mA = ModelMeter(clock, seed=7)
    dA = tempfile.mkdtemp(prefix='ocal_run_h8_')
    askA, askB1, askB2 = [], [], []
    colA, runA = _run8(mA, clock, plan8(names), dA, prompt=valued(stop_at(mA, None), askA))
    check(sorted(askA) == singles, 'run A asked values of %r' % askA)
    clock = FakeClock()
    mB = ModelMeter(clock, seed=7)
    dB = tempfile.mkdtemp(prefix='ocal_run_h8_')
    try:
        _run8(mB, clock, plan8(names), dB, prompt=valued(stop_at(mB, 'r100'), askB1))
        raise AssertionError('run B completed')
    except R.Aborted as e:
        check(str(e) == 'interrupted', str(e))
    st = _state_of(dB)
    check(len(st['insertions']) == 3, 'insertions before the stop %d' % len(st['insertions']))
    check(st['actual'].get('r10') == 10.5, 'state actual %r' % st.get('actual'))
    clock2 = FakeClock()
    mB2 = ModelMeter(clock2, seed=7)
    colB, runB = _run8(mB2, clock2, plan8(names), dB, state=st,
                       prompt=valued(stop_at(mB2, None), askB2))
    check(not set(askB1) & set(askB2) and sorted(askB1 + askB2) == singles, 'run B asked %r, after the resume %r'
          % (askB1, askB2))
    p10 = runB['parts']['r10']
    check(p10['value'] == 10.5 and p10['nominal'] == 10.0 and runA['parts']['r10']['value'] == 10.5
          and ocal_fit.parse_run8(runB).parts['r10']['value'] == 10.5, 'RUNFILE r10 %r' % p10)
    wa, wb = strip(runA['windows']), strip(runB['windows'])
    check(len(wa) == len(wb) and wa == wb, 'windows differ: %d / %d, first difference %r' % (
        len(wa), len(wb), next(((x, y) for x, y in zip(wa, wb) if x != y), None)))
    check(strip(runA['autos']) == strip(runB['autos']), 'autoranged records differ')
    # refusals
    C = lc1020e.C
    import copy
    for what, mod in (('UID', lambda s, m: setattr(m, 'uid', bytes(12))),
                      ('firmware', lambda s, m: setattr(m, 'firmware', b'other')),
                      ('capabilities', lambda s, m: setattr(m, 'caps', CAPS8 & ~(1 << 27))),
                      ('plan', lambda s, m: s.__setitem__('plan_sha256', '0' * 64)),
                      ('record CRC', lambda s, m: setattr(m, 'ocal_crc', 1)),
                      ('file', None)):
        s = copy.deepcopy(st)
        m = ModelMeter(FakeClock(), seed=7)
        if mod is not None:
            mod(s, m)
        else:
            s['insertions'][1]['sha256'] = '0' * 64
        col = collector8(m, FakeClock(), plan8(names))
        try:
            col.resume_check(dB, s)
            raise AssertionError('%s: resume not refused' % what)
        except R.Refused:
            pass
        check({c for _, c, _ in m.sent} <= {C['INFO'], C['OCAL_INFO']}, '%s: sent %r' % (what, {c for _, c, _ in m.sent}))
    NOTES.append('h_off_resume: %d windows, %d insertions' % (len(wa), len(st['insertions'])))
    return True


def _warm_collector(z_fn, t_on=0.0):
    clock = FakeClock()
    m = ModelMeter(clock, z_fn=z_fn, t_on=t_on, kappa=0.2)
    plan = plan8()
    col = collector8(m, clock, plan)
    col.check(tempfile.mkdtemp(prefix='ocal_run_h8_'))
    col._prepare()
    first = []
    for f in plan.fis:
        m.insert('r1k')
        rec = None
        col.autos8 = []
        rec = col._auto(plan.parts[0], f, 0)
        first.append(rec)
    col.state = {'insertions': [{'index': 0, '_autos': first, 'round': 0}]}
    col.autos8 = []
    return col, m, clock


@case
def h_off_warmup():
    """h-off-warmup: the run starts only when the meter has been on 30 min (STATE time) and the last five
    readings lie within 30 ppm of their mean; a 1K still drifting stops the run after 90 min with the
    readings. Input property checked first, against the warm-up criterion: the drift rate is chosen so that
    five readings at the warm-up period, noise-free, lie at least 30 ppm + 6 SD from their mean, the SD being
    the reading noise of the first (steady) part on the same model (20 ppm per minute did not have that
    property: on 2026-12-01 its five last readings fell within 29.5 ppm of their mean)."""
    col, m, clock = _warm_collector(None, t_on=0.0)
    col.warmup(col.plan.parts[0])
    check(clock.now() >= 1800.0 - 1e-6, 'started after %.0f s' % clock.now())
    steady = [float(x) for l in col.log.lines if l.get('event') == 'warm-up' for x in l['readings_ppm']]
    check(len(steady) >= 5, 'input: %d steady readings for the noise' % len(steady))
    mean = sum(steady) / len(steady)
    sd = math.sqrt(sum((x - mean) ** 2 for x in steady) / (len(steady) - 1))
    rate = 60.0                                   # ppm per minute
    span = rate * R.WARM_PERIOD / 60.0 * (R.WARM_N - 1)
    check(span / 2.0 >= R.WARM_TOL * 1e6 + 6.0 * sd, 'input: drift %.0f ppm/min gives a five-reading deviation of '
          '%.1f ppm, needs >= %.1f + 6 x %.2f' % (rate, span / 2.0, R.WARM_TOL * 1e6, sd))
    drift = lambda name, fi, bias, t, mm: complex(1000.0 * (1.0 + rate * 1e-6 * t / 60.0), 0.0)
    col, m, clock = _warm_collector(drift, t_on=3600.0)
    t0 = clock.now()
    try:
        col.warmup(col.plan.parts[0])
        raise AssertionError('a drifting 1K passed the warm-up')
    except R.Stopped as e:
        check('warm-up' in str(e) and clock.now() - t0 >= 5400.0 - 61.0, 'stop %s after %.0f s' % (e, clock.now() - t0))
    return True


@case
def h_off_link():
    """h-off-link: after the warm-up the 1K reads 200 ppm above its first insertion at every fi: the link check
    fails, repeats once after the rest of the 90 min and stops the run. [R3 fix] 200 ppm, not 100: the limit
    is 3 SE of two single windows, and the 1K's autoranged cell (c8 1, V0 / I0 at 946 / 950 counts, s2 7.75 /
    11.28) gives SE 37.2 ppm, limit 111.5 ppm, above the 100 ppm planted before (scratchpad r3fix/d8.py);
    200 ppm is 5.4 SE of the formula, 2.4 SE beyond the limit at kappa 1 (power 0.99)."""
    col, m, clock = _warm_collector(None, t_on=3600.0)
    m.z_fn = lambda name, fi, bias, t, mm: complex(1000.0 * (1.0 + 200e-6), 0.0)
    try:
        col.warmup(col.plan.parts[0])
        raise AssertionError('a shifted 1K passed the link check')
    except R.Stopped as e:
        check('link check' in str(e), str(e))
    checks = [l for l in col.log.lines if l.get('event') == 'link check']
    check(len(checks) == 2 and all(c['bad'] for c in checks), 'link checks %r' % checks)
    return True


@case
def h_off_dwell():
    """h-off-dwell: H1 runs on the certified 100R only (owner 2026-12-04: the 1R / 10R are not precision
    parts). A rise of 200 ppm with a 20 s time constant after the drive goes to 1.1 V, on both the 1 ohm and
    the 100 ohm part: the 1 ohm passes without a dwell, the run stops before the 100R's sweeps and names it;
    a stable 100R passes (no significant trend, [R3 fix]) and its sweeps follow. [R3 fix] 200 ppm, not 100:
    the H1 window SD of r1 (V6 at 1078 counts) is 114.6 ppm x kappa 0.3; 100 ppm gave a median t of 5.80
    and stopped 485 of 500 simulated dwells (scratchpad r3fix/d7.py), 200 ppm doubles t to about 11.6."""
    def heat(name, fi, bias, t, mm):
        if name in ('r1', 'r100') and mm.lock is not None and mm.damp >= 1.0:
            return complex(mm.values[name] * (1.0 + 200e-6 * (1.0 - math.exp(-(t - mm.t_damp) / 20.0))), 0.0)
        return complex(mm.values[name], 0.0)
    clock = FakeClock()
    m = ModelMeter(clock, z_fn=heat, kappa=0.3)
    d = tempfile.mkdtemp(prefix='ocal_run_h8_')
    try:
        _run8(m, clock, plan8(), d)
        raise AssertionError('the heating 100R passed H1')
    except R.Stopped as e:
        check('H1' in str(e) and 'r100 ' in str(e), str(e))
    st = _state_of(d)
    check([i['part'] for i in st['insertions']] == ['r1k', 'r1', 'r10'], 'insertions %r' % st['insertions'])
    clock = FakeClock()
    m = ModelMeter(clock, kappa=0.3)
    d = tempfile.mkdtemp(prefix='ocal_run_h8_')
    col = collector8(m, clock, plan8(), prompt=stop_at(m, 'r10k'))
    col.check(d)
    col.backup(d, 'test')
    try:
        col.run8(d, 'test')
        raise AssertionError('the run did not stop at r10k')
    except R.Aborted as e:
        check(str(e) == 'interrupted', str(e))
    st = _state_of(d)
    docs = {}
    for i in st['insertions']:
        with open(os.path.join(d, i['file'])) as fh:
            docs[i['part']] = json.load(fh)
    check(not docs['r1']['h1'] and not docs['r10']['h1'], 'H1 on a coverage part')
    doc = docs['r100']
    check(doc['h1'] and not doc['h1'][0]['significant'] and doc['h1'][0]['windows'] == 60
          and any(w['kind'] == 'ladder' for w in doc['windows']), 'stable 100R: %r' % doc['h1'])
    return True


# ---------------------------------------------------------------------------------------------
# revision 10c (OWN_CAL_DESIGN R10c.13)
# ---------------------------------------------------------------------------------------------

def _amps(m, name, state):
    """(A_V, A_I) the model meter gives part `name` in state (lock, drive, li): lock (c5, c6, c8) or None
    (released: ModelMeter._codes' autoranged codes at the level word)."""
    lock, drive, li = state
    z = m.values[name]
    if lock is None:
        c8 = min(3, max(0, int(round(math.log10(max(z, 100.0) / 100.0)))))
        v0, i0 = R.per_volt_pred(z, c8)
        a = LEVELS[li]
        c5 = max([c for c in range(8) if v0 * a * 2 ** c <= 1800.0] or [0])
        c6 = max([c for c in range(8) if i0 * a * 2 ** c <= 1800.0] or [0])
        return v0 * a * 2 ** c5, i0 * a * 2 ** c6
    c5, c6, c8 = lock
    v0, i0 = R.per_volt_pred(z, c8)
    return v0 * drive * 2 ** c5, i0 * drive * 2 ** c6


def _transitions(m, n0=0):
    """The meter's lock states replayed from m.sent[n0:] (ModelMeter's rules: OCAL_LOCK sets the cell and keeps the
    drive, the release clears both, OCAL_LEVEL sets the drive, a lock without OCAL_LEVEL runs at the level word),
    cut into transitions: runs of OCAL_LOCK (a cell) / OCAL_LEVEL with no OCAL_RAW between them, each started at the
    state of the last OCAL_RAW, release or LCR_SET. Returns [(start, [state after each command], [commands])]."""
    C = lc1020e.C
    lock, damp, li = None, 0.0, 2

    def state():
        return (lock, damp if (lock is not None and damp) else LEVELS[li], li)
    out, run, cmds = [], [], []
    start = state()
    for _, cmd, p in m.sent[n0:]:
        if cmd == C['OCAL_LOCK'] and bytes(p) != R.RELEASE:
            lock = (p[0], p[1], p[2])
            run.append(state())
            cmds.append('lock')
            continue
        if cmd == C['OCAL_LEVEL']:
            v = struct.unpack('<f', p)[0]
            if v != 0.0 and lock is None:
                continue                 # the model refuses it (status 3), nothing changes
            damp = v
            run.append(state())
            cmds.append('level')
            continue
        if cmd not in (C['OCAL_RAW'], C['OCAL_LOCK'], C['LCR_SET']):
            continue
        if run:
            out.append((start, run, cmds))
            run, cmds = [], []
        if cmd == C['OCAL_LOCK']:
            lock, damp = None, 0.0
        elif cmd == C['LCR_SET'] and p[0] == 3:
            li = p[1]
        start = state()
    if run:
        out.append((start, run, cmds))
    return out


def _r1_collector(meter, name):
    """A started collector, prepared, with the part `name` read as in round 1 (part check, autoranged records,
    survey) at fi 2."""
    clock = meter.clock
    col = started(meter, clock, plan8(), tempfile.mkdtemp(prefix='ocal_run_h10c_'))
    col._prepare()
    part = [p for p in col.plan.parts if p.name == name][0]
    return col, part


def _locks_of(wins):
    """{lock id: {'key', 'pass', 'kind', 'sweep', 'stay', 'w', 't0', 't1'}} of RUNFILE windows."""
    out = {}
    for w in wins:
        d = out.setdefault(w['lock'], {'key': (w['fi'], w['bias'], w['part'], w['c8'], w['c5'], w['c6'],
                                               round(w['drive'], 9)), 'pass': w.get('pass'), 'kind': w['kind'],
                                       'sweep': w['sweep'], 'stay': w.get('stay'), 'w': 0, 't0': w['t'], 't1': w['t']})
        d['w'] += 1
        d['t0'], d['t1'] = min(d['t0'], w['t']), max(d['t1'], w['t'])
    return out


@case
def h_off10c_survey():
    """h-off10c-survey (R10c.3, R10c.6 item 1): the 10M at fi 2 (12 in-band points by the divider, fewer than
    G1_MIN, so it reads G1_MIN - n of them a third time; asserted on the input first): sweep 1 reads every survey
    point exactly once (the repeat subset with two windows, the others with one), sweep 2 reads the repeat subset
    once more with one window and the third reads with two, each repeat point's sweep-1 and sweep-2 locks lie in
    different stays, and two locks of one point are at least 10 s apart on the log times (from the last window of
    the earlier lock to the first of the later)."""
    clock = FakeClock()
    m = ModelMeter(clock)
    col, part = _r1_collector(m, 'r10m')
    col._single_r1(part)
    cands = {pr: v for pr, v in col.cands(2).items() if pr[0] == 'r10m'}
    sv = R.survey_points(part, 2, cands, {})
    pts = {R.pkey(p) for p in sv['points']}
    rep = {tuple(k) for k in sv['repeat']}
    third = {tuple(k) for k in sv['third']}
    n = len(pts)
    lo, hi = ocal_fit.BAND8
    check(0 < n < R.G1_MIN and len(rep) == n and len(third) == R.G1_MIN - n,
          'input: n %d, repeat %d, third %d (want 0 < n < %d, repeat n, third %d - n)' % (n, len(rep), len(third),
                                                                                         R.G1_MIN, R.G1_MIN))
    check(all(lo <= p['av'] <= hi and lo <= p['ai'] <= hi for p in sv['points']), 'input: a survey point out of band')
    locks = [d for d in _locks_of(col.wins8).values() if d['pass'] == 'N' and d['kind'] == 'ladder']
    s1 = [d for d in locks if d['sweep'] == 0]
    s2 = [d for d in locks if d['sweep'] == 1]
    keys1 = [d['key'] for d in s1]
    check(sorted(keys1) == sorted(pts), 'sweep 1 read %d locks of %d points; missing %r, extra %r'
          % (len(keys1), n, sorted(pts - set(keys1))[:3], sorted(set(keys1) - pts)[:3]))
    check(all(d['w'] == (2 if d['key'] in rep else 1) for d in s1), 'sweep 1 windows %r'
          % sorted({(d['key'] in rep, d['w']) for d in s1}))
    want2 = sorted([(k, 1) for k in rep] + [(k, 2) for k in third])
    check(sorted((d['key'], d['w']) for d in s2) == want2, 'sweep 2 locks %r, expected %r'
          % (sorted((d['key'], d['w']) for d in s2)[:4], want2[:4]))
    for k in rep:
        st1 = {d['stay'] for d in s1 if d['key'] == k}
        st2 = {d['stay'] for d in s2 if d['key'] == k}
        check(st1 and st2 and not st1 & st2, 'point %r: stays %r / %r' % (k, st1, st2))
    by = {}
    for d in locks:
        by.setdefault(d['key'], []).append(d)
    gaps = []
    for k, ds in by.items():
        ds.sort(key=lambda d: d['t0'])
        gaps += [b['t0'] - a['t1'] for a, b in zip(ds, ds[1:])]
    check(gaps and min(gaps) >= R.SPACING_S - 1e-6, 'spacing: smallest gap %s s of %d'
          % (min(gaps) if gaps else None, len(gaps)))
    floors = [d for d in _locks_of(col.wins8).values() if d['pass'] == 'N' and d['kind'] == 'floor']
    check(len(floors) == len(col.survey_meta[2]['bottom']) and all(d['sweep'] == 0 and d['w'] == 1 for d in floors),
          'bottom steps: %d locks, %d planned' % (len(floors), len(col.survey_meta[2]['bottom'])))
    col.restore()
    NOTES.append('h_off10c_survey: 10M n %d, repeat %d, third %d, smallest gap %.2f s' % (n, len(rep), len(third),
                                                                                         min(gaps)))
    return True


@case
def h_off10c_transition():
    """h-off10c-transition (R10c.6 item 2): the 1K's round-1 reads at fi 2 replayed from the commands sent:
    every state between two window reads (after each OCAL_LOCK / OCAL_LEVEL but the last of a transition) has
    both amplitudes at or below those of one end (the state the transition starts from, or the one it reads);
    the input holds the three kinds of transition (from released, to a lower drive, to a drive not lower)."""
    clock = FakeClock()
    m = ModelMeter(clock)
    col, part = _r1_collector(m, 'r1k')
    n0 = len(m.sent)
    col._single_r1(part)
    col.restore()
    tr = _transitions(m, n0)
    kinds = {'released': 0, 'lower': 0, 'not lower': 0}
    for start, states, cmds in tr:
        if start[0] is None:
            kinds['released'] += 1
        elif cmds[0] == 'level':
            kinds['lower'] += 1
        else:
            kinds['not lower'] += 1
    check(all(v > 0 for v in kinds.values()), 'input: transitions by kind %r' % kinds)
    bad = []
    for start, states, cmds in tr:
        ends = [_amps(m, 'r1k', start), _amps(m, 'r1k', states[-1])]
        for s in states[:-1]:
            a = _amps(m, 'r1k', s)
            if not any(a[0] <= e[0] * (1 + 1e-9) and a[1] <= e[1] * (1 + 1e-9) for e in ends):
                bad.append((start, s, states[-1], a, ends))
    check(not bad, '%d intermediate states above both ends, first %r' % (len(bad), bad[:1]))
    NOTES.append('h_off10c_transition: %d transitions %r' % (len(tr), kinds))
    return True


class OvlMeter(ModelMeter):
    """ModelMeter whose locked cell `cell` (c5, c6, c8) at a drive >= `dmin` gives the firmware's overload record
    (N 0, flags bit 1; PROTOCOL.md 16.3) instead of a window."""

    def __init__(self, clock, **kw):
        ModelMeter.__init__(self, clock, **kw)
        self.ovl_cell, self.ovl_dmin = None, None

    def ovl(self, lock, drive):
        return self.ovl_cell is not None and lock == self.ovl_cell and drive >= self.ovl_dmin - 1e-6

    def _record(self, w):
        if w in self.cache:
            return self.cache[w]
        rec = ModelMeter._record(self, w)
        if self.lock is not None and self.ovl(self.lock, self._drive()):
            rec = rec[:20] + struct.pack('<HBB', 0, rec[22], 2) + rec[24:]
            self.cache[w] = rec
        return rec


@case
def h_off10c_overload():
    """h-off10c-overload (R10c.6 item 4): a 1K cell with in-band points at three ladder drives k - 1, k, k + 1
    overloads (the overload record) at k and k + 1 and reads clean at k - 1 (asserted on the emulation and the
    predicted amplitudes first); the locks planned at k and k + 1 (k - 1 not planned) end with no window counted
    at k or above, the cell's limit at the drive k, one counted lock at k - 1 (the replacement one drive down), and
    after every overloaded attempt no later attempt of the cell at that drive or higher."""
    lo, hi = ocal_fit.BAND8
    clock = FakeClock()
    m = OvlMeter(clock)
    col, part = _r1_collector(m, 'r1k')
    m.insert('r1k')
    au = col._auto(part, 2, 0)
    check(au is not None, 'input: no autoranged record of the 1K')
    col.read8[('r1k', 2)] = tuple(R.per_volt(au, au['c8'])[:2]) + (au['c8'],)
    pick = None
    for (name, c8), (v0p, i0p) in sorted(col.cands(2).items()):
        if name != 'r1k':
            continue
        inb = {}
        for k, cells in R.plan_pair(v0p, i0p, {}).items():
            a = R.LADDER[k]
            for (c5, c6) in cells:
                if lo <= v0p * a * 2 ** c5 <= hi and lo <= i0p * a * 2 ** c6 <= hi:
                    inb.setdefault((c5, c6), set()).add(k)
        pick = next(((c8, c5, c6, k) for (c5, c6), ks in sorted(inb.items()) for k in sorted(ks)
                     if k - 1 in ks and k + 1 in ks), None)
        if pick:
            break
    check(pick is not None, 'input: no 1K cell with three consecutive in-band drives')
    c8, c5, c6, k = pick
    v0p, i0p = col.cands(2)[('r1k', c8)]
    m.ovl_cell, m.ovl_dmin = (c5, c6, c8), R.LADDER[k]
    check(m.ovl((c5, c6, c8), R.LADDER[k]) and m.ovl((c5, c6, c8), R.LADDER[k + 1])
          and not m.ovl((c5, c6, c8), R.LADDER[k - 1]), 'input: the emulated overload')
    a = R.LADDER[k - 1]
    check(lo <= v0p * a * 2 ** c5 <= hi and lo <= i0p * a * 2 ** c6 <= hi, 'input: k - 1 not in band')
    locks = [{'part': 'r1k', 'c8': c8, 'c5': c5, 'c6': c6, 'drive': R.LADDER[j], 'kind': 'ladder', 'w': 1}
             for j in (k, k + 1)]
    n0 = len(m.sent)
    col._open_stay(2)
    col._run_queue(locks, 2, 0, 'L', -1)
    n1 = len(m.sent)                     # the attempts end here; restore's OCAL_LEVEL 0 is no attempt
    col.restore()
    kept = sorted({round(w['drive'], 9) for w in col.wins8 if (w['c8'], w['c5'], w['c6']) == (c8, c5, c6)})
    check(kept == [round(R.LADDER[k - 1], 9)], 'kept drives %r, expected [%g]' % (kept, R.LADDER[k - 1]))
    check(abs(col.limits.get((2, 0, 'r1k', c8, c5, c6), 0.0) - R.LADDER[k]) < 1e-9, 'limit %r' % col.limits)
    tries = [s[-1][1] for _, s, _ in _transitions(types.SimpleNamespace(sent=m.sent[:n1]), n0) if s[-1][0] == (c5, c6, c8)]
    over = [d for d in tries if m.ovl((c5, c6, c8), d)]
    check(over and abs(tries[-1] - R.LADDER[k - 1]) < 1e-6, 'attempts %r' % tries)
    for j, d in enumerate(tries):
        if m.ovl((c5, c6, c8), d):
            check(all(x < d - 1e-9 for x in tries[j + 1:]),
                  'an attempt at or above %g after its overload: %r' % (d, tries))
    return True


@case
def h_off10c_planpoint():
    """h-off10c-planpoint (R10c.5): the run (FIS_R2) with STOP at the plan point raises PlanStop, exit status 3
    (status_of), leaves `<base>-plan.json` named in the state with its SHA-256 and the state in round 2; the
    resume (prompt GO never asked) runs round 2 and the end 1K only: no round-1 insertion is added, no terminal,
    and the round-1 insertion files stay as they were. Input: the plan point plans round 2 at a frequency
    (the block variance estimable, R10c.3 item 3)."""
    clock = FakeClock()
    m = ModelMeter(clock)
    d = tempfile.mkdtemp(prefix='ocal_run_h10c_')
    asked = []

    def stop(part, again):
        asked.append(part.kind)
        if part.kind == 'decision':
            return 'STOP'
        m.insert(part.name if part.kind not in ('short', 'open') else part.kind)
    col = collector8(m, clock, plan8(fis=FIS_R2), prompt=stop)
    col.check(d)
    col.backup(d, 'test')
    try:
        col.run8(d, 'test')
        raise AssertionError('the run went past the plan point')
    except R.PlanStop as e:
        check(R.status_of(e) == 3, 'exit status %r' % R.status_of(e))
    check(asked.count('decision') == 1, 'input: decisions asked %d' % asked.count('decision'))
    st = _state_of(d)
    r1 = [i for i in st['insertions'] if i['stage'] == 'r1']
    check(st['round'] == 2 and len(r1) == len(col.plan.round1()) and len(st['insertions']) == len(r1),
          'state round %r, insertions %r' % (st['round'], [(i['part'], i['stage']) for i in st['insertions']]))
    path = os.path.join(d, st['plan_file'])
    with open(path) as fh:
        text = fh.read()
    check(path.endswith('-plan.json') and hashlib.sha256(text.encode()).hexdigest() == st['plan_file_sha256'],
          'plan file %s' % path)
    doc = json.loads(text)
    check(doc['fis_ok'] and not [x for x in doc['lines'] if 'not estimable' in x],
          'input: frequencies planned %r, block variance lines %r' % (doc['fis_ok'], [x for x in doc['lines'] if 'block SD' in x]))
    shas = {i['file']: i['sha256'] for i in r1}
    clock2 = FakeClock()
    m2 = ModelMeter(clock2)
    asked2 = []

    def go(part, again):
        asked2.append((part.kind, part.name))
        if part.kind == 'decision':
            return 'GO'
        m2.insert(part.name if part.kind not in ('short', 'open') else part.kind)
    n0 = len(st['insertions'])               # the resumed collector keeps st as its state and appends to it
    col2, run = _run8(m2, clock2, plan8(fis=FIS_R2), d, prompt=go, state=st)
    st2 = _state_of(d)
    new = st2['insertions'][n0:]
    check(new and all(i['stage'] in ('r2', 'end') for i in new) and new[-1]['stage'] == 'end'
          and any(i['stage'] == 'r2' for i in new), 'after the resume %r' % [(i['part'], i['stage']) for i in new])
    check(not [k for k, _ in asked2 if k in ('short', 'open', 'sum', 'capacitor')],
          'resume prompts %r' % asked2)
    for f, sha in shas.items():
        with open(os.path.join(d, f)) as fh:
            check(hashlib.sha256(fh.read().encode()).hexdigest() == sha, '%s changed' % f)
    ocal_fit.parse_run8(run)
    return True


class GpMeter(ModelMeter):
    """ModelMeter whose part `target`, once `r2` is set (the plan point's GO), reads every lock with one offset
    drawn per lock (the same for all its windows, both components) of variance 2 var / w, var the window
    variance of the lock's cell (the model's formula, kappa 1) and w the lock's window count (lock_w, set by
    the case before each lock): the lock mean's variance is var / w + 2 var / w, 3 x what its windows'
    scatter shows, while the windows' scatter around the lock mean (f_w, R10c.4 item 1) is the survey's.
    offs: per such lock (w, offset variance, var)."""

    def __init__(self, clock, **kw):
        ModelMeter.__init__(self, clock, **kw)
        self.target, self.r2, self.lock_w, self.draw, self.n_off, self.offs = None, False, None, None, 0, []

    def new_lock(self, w):
        self.lock_w, self.draw = w, None

    def _record(self, w):
        if w in self.cache:
            return self.cache[w]
        rec = ModelMeter._record(self, w)
        if not (self.r2 and self.part == self.target and self.lock is not None and self.lock_w):
            return rec
        f = list(struct.unpack('<IBBBBIffHBBffffffHHHHHHf', rec))
        zr, zi, av, ai, s2v, s2i = f[11:17]
        var = s2v / (64.0 * 479 * av * av) + s2i / (64.0 * 479 * ai * ai)
        if self.draw is None or self.draw[0] != var:
            self.n_off += 1
            rng = random.Random(zlib.crc32(repr((self.seed, 'lock offset', self.n_off)).encode()))
            self.draw = (var, rng.gauss(0.0, 1.0), rng.gauss(0.0, 1.0))
            self.offs.append((self.lock_w, 2.0 * var / self.lock_w, var))
        sd = math.sqrt(2.0 * var / self.lock_w)
        z = complex(zr, zi) * cmath.exp(complex(sd * self.draw[1], sd * self.draw[2]))
        f[11], f[12] = z.real, z.imag
        rec = struct.pack('<IBBBBIffHBBffffffHHHHHHf', *f)
        self.cache[w] = rec
        return rec


@case
def h_off10c_gp():
    """h-off10c-gp (R10c.6 item 3, R10c.8): at the plan point (FIS_R2) the first single part with round-2 locks at
    the first frequency P planned becomes the target; from then on its lock means read at 3 x the variance its
    windows show (GpMeter: a per-lock offset, asserted on the emulation first). A larger window variance would
    not do: f_w comes from the part's own within-lock pairs of every round, so V would carry it and G-P rightly
    pass. G-P judges the round-2 insertion against the noise model fitted without that insertion's locks
    (ocal_fit gp_model), so the part cannot fit its own excess away: it fails there with no top-up at window
    scale 1. Then the rule of R10c.8 (owner 2026-12-03): the failing judgement's excess, per component the
    judged scale x max(chi2 / dof, 1), is recorded as the part's G-P scale (above 1 in some component) and
    carried into V; P re-plans with it; locks it adds are read at once and the part is judged again with that
    scale (each judged scale the scale of the judgement before), at most TOPUPS top-ups; P adding none with
    the targets met passes the part with its scale. The insertion file and the RUNFILE carry the last scale
    (gp_scale), and the final fit's model (Model10 of the RUNFILE) carries it on the part's window part. The
    run stops (Stopped naming the part and fi, gp_failed in the insertion file) only with the targets unmet:
    P still adding locks after TOPUPS top-ups, or adding none without meeting them."""
    clock = FakeClock()
    m = GpMeter(clock)
    d = tempfile.mkdtemp(prefix='ocal_run_h10c_')
    box = {'fi': None}

    def prompt(part, again):
        if part.kind == 'decision':
            col = box['col']
            names = [p.name for p in col.plan.singles()]
            if not m.r2:                 # the plan point (a runaway guard's prompt keeps the target)
                fis = col.state.get('r2_fis') or []
                box['fi'] = fis[0] if fis else None
                have = [n for n in names if any(lk['part'] == n for lk in col.r2locks.get(box['fi'], []))]
                m.target = have[0] if have else None
                m.r2 = True
            return 'GO'
        m.insert(part.name if part.kind not in ('short', 'open') else part.kind)
    col = collector8(m, clock, plan8(fis=FIS_R2), prompt=prompt)
    box['col'] = col
    lock_point = col._lock_point

    def each_lock(lk, *a):
        m.new_lock(lk['w'])
        return lock_point(lk, *a)
    col._lock_point = each_lock
    col.check(d)
    col.backup(d, 'test')
    run = stop = None
    try:
        run = col.run8(d, 'test')
    except R.Stopped as e:
        stop = str(e)
    check(box['fi'] is not None and m.target is not None, 'input: frequencies planned %r, target %r'
          % (col.state.get('r2_fis'), m.target))
    check(m.offs and m.kappa == 1.0 and all(abs((v + o * w) / v - 3.0) < 1e-12 for w, o, v in m.offs),
          'input: lock-mean over window-part variance %r, kappa %r'
          % (sorted({round((v + o * w) / v, 12) for w, o, v in m.offs}), m.kappa))
    st = _state_of(d)
    ins = [i for i in st['insertions'] if i['stage'] == 'r2' and i['part'] == m.target]
    check(len(ins) == 1, 'round-2 insertions of %s: %r' % (m.target, ins))
    with open(os.path.join(d, ins[0]['file'])) as fh:
        doc = json.load(fh)
    gp = [g for g in doc['gp'] if g['fi'] == box['fi']]
    failed = [g for g in doc['gp_failed'] if g['fi'] == box['fi'] and g['part'] == m.target]
    one = {c: 1.0 for c in ocal_fit.COMPS}
    check(gp and not gp[0]['ok'] and gp[0]['topups'] == 0 and gp[0]['judged_scale'] == one
          and max(gp[0]['scale'].values()) > 1.0, '%s first G-P %r' % (m.target, gp))
    check([g['topups'] for g in gp] == list(range(len(gp))) and len(gp) <= R.TOPUPS + 1
          and not any(g['ok'] or g['passed'] for g in gp[:-1])
          and all(gp[k]['judged_scale'] == gp[k - 1]['scale'] for k in range(1, len(gp))),
          '%s G-P %r' % (m.target, gp))
    last = gp[-1]['scale']
    rows = [r for r in doc['gp_scale'] if r['fi'] == box['fi'] and r['part'] == m.target]
    check(rows == [dict({'fi': box['fi'], 'part': m.target}, **last)], 'gp_scale of the insertion %r, last scale %r'
          % (doc['gp_scale'], last))
    if gp[-1]['passed']:
        check(stop is None and not failed and (gp[-1]['ok'] or gp[-1]['added'] == 0),
              'G-P passes, yet stop %r, failed %r, G-P %r' % (stop, failed, gp))
        r8 = ocal_fit.parse_run8(run)
        check(r8.gps.get(box['fi'], {}).get(m.target) == last, 'RUNFILE gp_scale %r, last scale %r'
              % (run.get('gp_scale'), last))
        m1, m0 = ocal_fit.Model10(r8, box['fi']), ocal_fit.Model10(r8, box['fi'], gps={})
        lk = [l for l in m1.P.l0 if l.part == m.target][0]
        check(all(abs(m1.fw(lk, c) - m0.fw(lk, c) * last[c]) <= 1e-12 * m1.fw(lk, c)
                  and m1.dvar(lk, c) > m0.dvar(lk, c) * (1.0 - 1e-12) for c in ocal_fit.COMPS),
              'final fit V of %s: f_w %r against %r x %r' % (m.target, [m1.fw(lk, c) for c in ocal_fit.COMPS],
                                                             [m0.fw(lk, c) for c in ocal_fit.COMPS], last))
    else:
        why = ('targets not met after %d top-ups' % R.TOPUPS if len(gp) == R.TOPUPS + 1 and gp[-1]['added']
               else 'targets not met, P adds no lock')
        check(stop is not None and failed == [{'part': m.target, 'fi': box['fi'], 'topups': len(gp) - 1, 'why': why}]
              and '%s at fi %d (%s)' % (m.target, box['fi'], why) in stop, 'G-P fails: stop %r, failed %r, G-P %r'
              % (stop, failed, gp))
    NOTES.append('h_off10c_gp: target %s, G-P %r, stop %r' % (m.target, gp, stop))
    return True


def main():
    sel = sys.argv[1:]
    bad = run = 0
    for fn in CASES:
        if sel and not any(fn.__name__.startswith(p) for p in sel):
            continue
        run += 1
        try:
            ok = fn()
            msg = ''
        except AssertionError as e:
            ok, msg = False, str(e)
        except Exception as e:      # a failing case must not hide the others
            ok, msg = False, 'raised %r' % e
        print('%-52s %s %s' % (fn.__name__, 'ok' if ok else 'FAIL', msg), flush=True)
        bad += not ok
    for n in NOTES:
        print('  note:', n)
    print('%d tests, %d failed' % (run, bad))
    sys.exit(1 if bad else 0)


if __name__ == '__main__':
    main()
