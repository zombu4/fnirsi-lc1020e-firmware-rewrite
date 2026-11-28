#!/usr/bin/env python3
"""test_ocal_run.py - tools/ocal_run.py, the host collector of the own calibration area
on our build in the emulator and on a canned meter.

Usage (from the repository root, after `make -C starter`, `make -C bootloader slot` and
`make -C firmware own`):
    <python with unicorn 2.1.4> tests/test_ocal_run.py [case-name-prefix ...]
The h cases need no emulator (any python3 -I). RUN LIMIT: 7 processes, one per prefix: h, u01, u02,
u03, u04, u05a, u05b.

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
  u01  sequence on 1 kohm, fi 2 level 1, speed 0: whitelist, backups, no flash operation, RUNFILE
       mapping from the logged hex, verdicts, clean windows (code hooks), restore
  u02  terminals: 1 kohm, short, open, short at fi 2 level 1: expected window counts from the model
  u03  overload verdict and the carry-over skip (fi 0)
  u04  refusals (screen 2, calibration running, hold) and aborts (Ctrl-C at a prompt, a physical key)
  u05a / u05b  the owner's four references (99.986, 1000.0, 9997.9, 99988 ohm) at fi 2 / fi 3, three
       levels, bridges, speed 2: verdicts against the model, identifiability against an exact
       rational rank test with the widened anchor limits, the fit's products against the truth
"""

import cmath
import contextlib
import fractions
import io
import json
import math
import os
import struct
import sys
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
    """The neighbour / bridge keep rule: codes, N >= 3, finite, flags 0, class 1, both
    amplitudes >= 300."""
    vals = (r['z_re'], r['z_im'], r['a_v'], r['a_i'], r['s2v'], r['s2i'])
    return ((r['c8'], r['c6'], r['c5']) == tuple(cell) and r['n'] >= 3 and all(math.isfinite(v) for v in vals)
            and r['flags'] == 0 and r['cls'] == 1 and r['a_v'] >= keep_min and r['a_i'] >= keep_min)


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
    """Code hooks at meas_change and meas_publish entry: changes [t], closes {window: t} (meas_publish
    adds 1 to MO_SEQ and takes the record, so the closing window is MO_SEQ + 1 at its entry)."""
    O, T, M, U = emu()
    from unicorn import UC_HOOK_CODE
    changes, closes = [], {}
    a = rig.s['meas_change'] & ~1
    rig.m.uc.hook_add(UC_HOOK_CODE, lambda uc, ad, s, u: changes.append(rig.m.now()), begin=a, end=a)

    def pub(uc, ad, s, u):
        w = (struct.unpack('<I', uc.mem_read(O.OWN_MEAS + O.MO['SEQ'], 4))[0] + 1) & 0xFFFFFFFF
        closes[w] = rig.m.now()
    b = rig.s['meas_publish'] & ~1
    rig.m.uc.hook_add(UC_HOOK_CODE, pub, begin=b, end=b)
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
    before t_cell; then the autoranged cell: the window w_l + 1 carries the flags of the saturated
    acquisitions (no window closed since) and is skipped, the next one is kept; the skipped window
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
    v, _ = col._reading(w_l, plan.t_cell, 'neighbour', 0, 1, part, codes=sat, ovl_base=base)
    check(v == 'overload' and rig.m.now() - t0 < plan.t_cell, 'saturated cell: %s after %.2f s' % (v, rig.m.now() - t0))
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
def u05a_owner_set_1_khz():
    """Identifiability at fi 2 (1 kHz): every reference anchors magnitude and phase (95 ohm .. 100 kohm)."""
    return identifiability(2)


@case
def u05b_owner_set_10_khz():
    """Identifiability at fi 3 (10 kHz): 99.986 ohm anchors magnitude and phase, 99988 ohm nothing; the
    bridges decide whether row c8 3 is identified (the expectation from the model)."""
    return identifiability(3)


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
