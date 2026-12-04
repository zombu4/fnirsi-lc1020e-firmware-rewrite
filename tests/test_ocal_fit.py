#!/usr/bin/env python3
"""test_ocal_fit.py - tools/ocal_fit.py, the host-side gain fit of the own calibration area,
on synthetic data.

Usage (from the repository root):
    python3 -I tests/test_ocal_fit.py          (no meter, no emulator; tools/ocal_fit.py needs numpy, D54 a)

Test data: one generator, synth(), builds the windows of a run from injected factors. Per window the
nominal-K quotient is Znom = Zx / (zeta[c8][c6] * nu[c5]) times exp(n_mag + j n_pha), n_mag and n_pha
drawn from rng = random.Random(1) (created once below) with the standard deviation SD that the fit's
own window weight gives: A_V = A_I = 2000 counts, sigma2 = 1 count^2 for both channels, so
var = 1/2000^2 + 1/2000^2 = 5e-7 and SD = 7.07e-4 (the formula of the ocal_fit.py docstring).
The default plan is the grid c8 0..3 x c6 0..3 x c5 0..3 for each of four resistors (100 ohm, 1 kohm,
10 kohm, 100 kohm; relative uncertainty 1e-3) at three levels, 768 windows at fi 2 (1 kHz). Every
zeta and nu is injected as 1 + u(-0.03, 0.03) in magnitude and u(-0.03, 0.03) rad in phase, nu[0] = 1
(the gauge of a balanced plan is the lowest c5, c5 = 0).

Tolerances. Each (c8, c6) zeta is seen in 4 c5 x 4 resistors x 3 levels = 48 windows and each cell
(c8, c6, c5) in 12, so the standard deviation of any fitted log factor or product is at most
SD / sqrt(12) = 2.0e-4 (a cell mean with the resistor values known is an unbiased estimator of
that variance; the fit uses all windows and the anchors, so it is not worse). The tolerance TOL = 2e-3
is ten of these standard deviations, for the magnitude (ln ratio) and for the phase (radians) of every
one of the 64 cells and 32 factors.
"""
import cmath
import contextlib
import io
import json
import math
import os
import random
import re
import struct
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'tools'))
import ocal_fit as of

rng = random.Random(1)
AV = AI = 2000.0
S2 = 1.0
SD = math.sqrt(S2 / AV ** 2 + S2 / AI ** 2)
TOL = 2e-3


def err(a, b):
    """Largest of |ln |a/b|| and |arg(a/b)| (radians)."""
    q = a / b
    return max(abs(math.log(abs(q))), abs(cmath.phase(q)))


def draw_truth(c8s, c6s, c5s, nu0_one=True):
    """Injected factors: dicts zeta[(c8, c6)], nu[c5]."""
    zeta = {(c8, c6): cmath.rect(1 + rng.uniform(-0.03, 0.03), rng.uniform(-0.03, 0.03))
            for c8 in c8s for c6 in c6s}
    nu = {c5: cmath.rect(1 + rng.uniform(-0.03, 0.03), rng.uniform(-0.03, 0.03)) for c5 in c5s}
    if nu0_one:
        nu[0] = complex(1.0, 0.0)
    return zeta, nu


def mkwin(fi, lv, c8, c6, c5, z, target, auto=False, ins=0):
    """One window dict of the run file schema."""
    return {'fi': fi, 'level': lv, 'c5': c5, 'c6': c6, 'c8': c8, 'znom_re': z.real, 'znom_im': z.imag,
            'a_v': AV, 'a_i': AI, 'sigma2_v': S2, 'sigma2_i': S2, 'autoranged': auto,
            'target': target, 'insertion': ins}


def noisy(z):
    """z times exp(n_mag + j n_pha) with the standard deviation SD on both."""
    return z * cmath.exp(complex(rng.gauss(0.0, SD), rng.gauss(0.0, SD)))


def synth(fi=2, rvals=(100.0, 1000.0, 10000.0, 100000.0), c8s=range(4), c6s=range(4), c5s=range(4),
          levels=3, unc=1e-3, zeta=None, nu=None, nu0_one=True, auto=((1, 1, 1),), zx=None,
          level_fn=None, extra_c5=(), zeta_over=None):
    """A run dict from injected factors (returned with them as run['_zeta'], run['_nu'] removed by
    the caller before json). zx(R) = the terminal impedance of the resistor R (default R), level_fn(
    level, c8, c6, c5) a multiplicative level-dependent factor on Znom, extra_c5 repeats the windows
    of those c5 once more (moves the gauge)."""
    if zeta is None or nu is None:
        zeta, nu = draw_truth(c8s, c6s, c5s, nu0_one)
    if zeta_over:
        zeta = dict(zeta)
        zeta.update(zeta_over)
    resistors = {'R%g' % r: {'value': r, 'uncertainty': unc} for r in rvals}
    wins = []
    for r in rvals:
        zxr = zx(r) if zx else complex(r, 0.0)
        for lv in range(levels):
            for c8 in c8s:
                for c6 in c6s:
                    for c5 in c5s:
                        for rep in range(2 if c5 in extra_c5 else 1):
                            z = zxr / (zeta[(c8, c6)] * nu[c5])
                            if level_fn:
                                z *= level_fn(lv, c8, c6, c5)
                            wins.append(mkwin(fi, lv, c8, c6, c5, noisy(z), 'R%g' % r,
                                              auto=(c8, c6, c5) in auto))
    return {'resistors': resistors, 'windows': wins, '_zeta': zeta, '_nu': nu}


def fit(run):
    """fit_run on the run without the private truth keys."""
    r = {k: v for k, v in run.items() if not k.startswith('_')}
    return of.fit_run(r)


class WlsTest(unittest.TestCase):
    def test_exact_line_and_rank(self):
        # y = 2 + 3 t at four points: unique solution, both unknowns identified
        rows = [([(0, 1.0), (1, float(t))], 2.0 + 3.0 * t, 4.0) for t in range(4)]
        s = of.wls(rows, 2)
        self.assertEqual(s.rank, 2)
        self.assertAlmostEqual(s.x[0], 2.0, places=9)
        self.assertAlmostEqual(s.x[1], 3.0, places=9)
        self.assertEqual(s.ident, [True, True])
        self.assertAlmostEqual(sum(s.h), 2.0, places=9)        # trace of the hat matrix = rank

    def test_rank_deficient(self):
        # x0 - x1 = 1 twice and an unused x2: rank 1, nothing identified
        rows = [([(0, 1.0), (1, -1.0)], 1.0, 1.0), ([(0, 1.0), (1, -1.0)], 1.0, 1.0)]
        s = of.wls(rows, 3)
        self.assertEqual(s.rank, 1)
        self.assertEqual(s.ident, [False, False, False])
        self.assertAlmostEqual(s.x[0] - s.x[1], 1.0, places=9)

    def test_no_numpy(self):
        # D54 (a): numpy is imported by tools/ocal_fit.py and tools/ocal_run.py only, by lc1020e.py never
        tools = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'tools')
        for name in sorted(os.listdir(tools)):
            if name.endswith('.py') and name not in ('ocal_fit.py', 'ocal_run.py'):
                with open(os.path.join(tools, name)) as fh:
                    self.assertIsNone(re.search(r'^\s*(import|from)\s+numpy\b', fh.read(), re.M), name)


class FitTest(unittest.TestCase):
    def test_recovery(self):
        run = synth()
        f = fit(run).fits[2]
        self.assertTrue(f.ok, f.reasons)
        zm = sum(1 << (8 * c8 + c6) for c8 in range(4) for c6 in range(4))
        o = f.out
        self.assertEqual((o.zmag, o.zpha, o.nmag, o.npha), (zm, zm, 0xF, 0xF))
        zt, nt = run['_zeta'], run['_nu']
        for c8 in range(4):
            for c6 in range(4):
                self.assertLess(err(o.zeta[8 * c8 + c6], zt[(c8, c6)]), TOL)
                for c5 in range(4):
                    self.assertLess(err(o.zeta[8 * c8 + c6] * o.nu[c5], zt[(c8, c6)] * nt[c5]), TOL)
        for c5 in range(4):
            self.assertLess(err(o.nu[c5], nt[c5]), TOL)
        self.assertEqual(o.nu[0], complex(1.0, 0.0))

    def test_gauge(self):
        # c5 = 2 has twice the windows, so it is the gauge: nu[2] = 1 exactly, the others relative to it
        run = synth(nu0_one=False, extra_c5=(2,))
        f = fit(run).fits[2]
        self.assertTrue(f.ok, f.reasons)
        zt, nt = run['_zeta'], run['_nu']
        o = f.out
        self.assertEqual(o.nu[2], complex(1.0, 0.0))
        self.assertTrue((o.nmag >> 2) & 1 and (o.npha >> 2) & 1)
        for c5 in range(4):
            self.assertLess(err(o.nu[c5], nt[c5] / nt[2]), TOL)
        for c8 in range(4):
            for c6 in range(4):
                self.assertLess(err(o.zeta[8 * c8 + c6], zt[(c8, c6)] * nt[2]), TOL)

    def test_phase_bits_without_magnitude_anchor(self):
        # one 50 ohm resistor at 1 kHz: a phase anchor (no lower limit below 5 kHz) but no magnitude
        # anchor (95 ohm .. 100 kohm), so zeta magnitude cannot be identified; nu magnitude can
        # (differences at one zeta)
        f = fit(synth(fi=2, rvals=(50.0,))).fits[2]
        zm = sum(1 << (8 * c8 + c6) for c8 in range(4) for c6 in range(4))
        self.assertEqual((f.raw.zmag, f.raw.zpha, f.raw.nmag, f.raw.npha), (0, zm, 0xF, 0xF))
        self.assertFalse(f.ok)
        self.assertTrue(any('zeta magnitude' in r for r in f.reasons), f.reasons)
        self.assertEqual((f.out.zmag, f.out.zpha, f.out.nmag, f.out.npha), (0, 0, 0, 0))

    def test_all_or_nothing_names_the_cell(self):
        run = synth()
        # a 1 Mohm part seen once at a cell nobody else reaches (c8 3, c6 5, c5 6): no anchor, three
        # unknowns in one row, so none of them is identified; the meter's autoranging chose that cell
        run['resistors']['Rodd'] = {'value': 1e6, 'uncertainty': 1e-3}
        run['windows'].append(mkwin(2, 0, 3, 5, 6, noisy(complex(1e6, 0.0)), 'Rodd', auto=True))
        r = fit(run)
        f = r.fits[2]
        self.assertFalse(f.ok)
        self.assertEqual((f.out.zmag, f.out.zpha, f.out.nmag, f.out.npha), (0, 0, 0, 0))
        self.assertEqual([c['cell'] for c in f.bad_cells], [[3, 5, 6]])
        self.assertEqual(len(f.bad_cells[0]['missing']), 4)
        self.assertTrue(any('c8=3 c6=5 c5=6' in x for x in f.reasons), f.reasons)
        self.assertTrue(f.raw.zmag & (1 << 9))                      # the rest was identified, just not written
        self.assertFalse(f.raw.zmag & (1 << (8 * 3 + 5)))
        sec = of.gain_section(r.fits)
        self.assertEqual(struct.unpack_from('<IIBBH', sec, 4 + 2 * 332), (0, 0, 0, 0, 0))

    def test_level_residual_blocks_the_frequency(self):
        # level 1 alone has a c6-dependent factor (up to 3 %): a separable zeta cannot absorb it for
        # one level of three, the level-1 residual is about 0.0126 against SD = 7e-4 (ratio ~ 18)
        run = synth(level_fn=lambda lv, c8, c6, c5: 1.0 / (1.0 + 0.01 * c6) if lv == 1 else 1.0)
        f = fit(run).fits[2]
        self.assertFalse(f.ok)
        self.assertGreater(f.resid['mag']['levels'][1], of.RESID_K)
        self.assertTrue(any('at level 1' in r for r in f.reasons), f.reasons)
        self.assertEqual((f.out.zmag, f.out.zpha, f.out.nmag, f.out.npha), (0, 0, 0, 0))

    def test_short_open_referral_and_refit(self):
        # 100 kHz, terminals with Zs = 0.2 ohm + 20 nH and Yo = j w 50 pF; the short and open are taken
        # at the cell (0, 1, 1) whose injected product zeta * nu is about 1.2 at 8.6 degrees; the
        # anchors are Z_anchor = Zs + 1 / (1 / R + Yo). Read as they are the open's admittance is wrong
        # by about 25 %, which moves the 10 kohm anchor by about 4 %; referred by the first fit's factor
        # the error is the first fit's error times the sensitivity of the anchors (about 0.03).
        w = 2 * math.pi * 1e5
        zs = complex(0.2, w * 20e-9)
        yo = complex(0.0, w * 50e-12)
        zeta, nu = draw_truth(range(4), range(4), range(4))
        zeta[(0, 1)] = cmath.rect(1.2, 0.15)
        run = synth(fi=4, rvals=(100.0, 1000.0, 10000.0), zeta=zeta, nu=nu,
                    zx=lambda r: zs + 1.0 / (1.0 / r + yo))
        p = zeta[(0, 1)] * nu[1]
        for lv in range(3):
            for k in range(4):
                run['windows'].append(mkwin(4, lv, 0, 1, 1, noisy(zs / p), 'short', ins=k % 2))
                run['windows'].append(mkwin(4, lv, 0, 1, 1, noisy(1.0 / (yo * p)), 'open'))
        f = fit(run).fits[4]
        self.assertTrue(f.ok, f.reasons)
        self.assertFalse([a for c in of.COMPS for a in f.anchors[c] if a['dropped']])

        def worst(fac):
            e = 0.0
            for c8 in range(4):
                for c6 in range(4):
                    for c5 in range(4):
                        pr = fac.product(c8, c6, c5)
                        self.assertIsNotNone(pr)
                        e = max(e, err(pr, zeta[(c8, c6)] * nu[c5]))
            return e
        e1, e2 = worst(f.pass1), worst(f.raw)
        self.assertGreater(e1, 4e-3)
        self.assertLess(e2, 1.5e-3)
        self.assertLess(3 * e2, e1)
        self.assertAlmostEqual(f.terminal['yo'][1], yo.imag, delta=0.05 * yo.imag)

    def test_bound_violation_clears_the_bits(self):
        # zeta (3, 3) injected as 3.0: |m|^2 = 9 > 4; it is no autoranged cell, so the frequency keeps
        # its other bits and only the bits of that factor are cleared
        run = synth(zeta_over={(3, 3): complex(3.0, 0.0)})
        f = fit(run).fits[2]
        self.assertTrue(f.ok, f.reasons)
        i = 8 * 3 + 3
        self.assertTrue((f.raw.zmag >> i) & 1 and (f.raw.zpha >> i) & 1)
        self.assertLess(abs(f.raw.zeta[i] / 3.0 - 1.0), TOL)
        self.assertFalse((f.out.zmag >> i) & 1)
        self.assertFalse((f.out.zpha >> i) & 1)
        self.assertEqual(f.out.zeta[i], complex(1.0, 0.0))
        self.assertEqual([(v['kind'], v['index']) for v in f.violations], [('zeta', i)])
        self.assertEqual(f.out.zmag, f.raw.zmag & ~(1 << i))

    def test_bounds_function(self):
        self.assertTrue(of.factor_in_bounds(1.0, 0.0))
        self.assertTrue(of.factor_in_bounds(0.6, 1.0))        # re^2 + im^2 = 1.36, 4 re^2 = 1.44
        self.assertFalse(of.factor_in_bounds(0.5, 1.0))       # 4 re^2 = 1 < 1.25 (angle beyond 60 degrees)
        self.assertFalse(of.factor_in_bounds(0.1, 0.1))       # below 0.25
        self.assertFalse(of.factor_in_bounds(2.5, 0.0))       # above 4
        self.assertFalse(of.factor_in_bounds(-1.0, 0.0))      # re <= 0
        self.assertFalse(of.factor_in_bounds(float('nan'), 0.0))
        self.assertFalse(of.factor_in_bounds(float('inf'), 0.0))
        self.assertTrue(of.factor_in_bounds(0.5, 0.0))        # exactly 0.25
        self.assertTrue(of.factor_in_bounds(2.0, 0.0))        # exactly 4


OWNER = (99.986, 1000.0, 9997.9, 99988.0)       # the owner's references (decision of 2026-11-28)


def anchored(fi, r):
    """(magnitude anchor, phase anchor) of a resistor r at fi, from ocal_fit's own _anchors."""
    a = of._anchors(fi, {'R': (r, 1e-3)}, {'R'}, 0j, 0j, 0.0)
    return bool(a['mag']), bool(a['pha'])


def cells_run(fi, cells, zeta, nu, levels=3, auto=None):
    """A run dict: for each resistor value r in cells, one window per level at every cell (c8, c6, c5)
    of cells[r]; auto = {r: cell} marks the autoranged cell of each resistor."""
    resistors = {'R%g' % r: {'value': r, 'uncertainty': 1e-3} for r in cells}
    wins = []
    for r, cl in cells.items():
        for lv in range(levels):
            for (c8, c6, c5) in cl:
                z = complex(r, 0.0) / (zeta[(c8, c6)] * nu[c5])
                wins.append(mkwin(fi, lv, c8, c6, c5, noisy(z), 'R%g' % r,
                                  auto=auto is not None and auto.get(r) == (c8, c6, c5)))
    return {'resistors': resistors, 'windows': wins}


class AnchorLimitTest(unittest.TestCase):
    """The limits of the owner's decision of 2026-11-28: magnitude 95 ohm .. 100 kohm
    below 5 kHz and 95 ohm .. 10 kohm at 10 / 100 kHz; phase up to 100 kohm below 5 kHz and
    95 ohm .. 10 kohm at 10 / 100 kHz; relative slack 1e-9."""

    def test_limits_below_5_khz(self):
        for fi in (0, 1, 2, 5):
            self.assertEqual(anchored(fi, 95.0), (True, True))
            self.assertEqual(anchored(fi, 94.9), (False, True))        # phase has no lower limit
            self.assertEqual(anchored(fi, 99.986), (True, True))
            self.assertEqual(anchored(fi, 50.0), (False, True))
            self.assertEqual(anchored(fi, 99988.0), (True, True))
            self.assertEqual(anchored(fi, 1e5), (True, True))
            self.assertEqual(anchored(fi, 1.001e5), (False, False))
            self.assertEqual(anchored(fi, 1e6), (False, False))

    def test_limits_at_10_and_100_khz(self):
        for fi in (3, 4):
            self.assertEqual(anchored(fi, 95.0), (True, True))
            self.assertEqual(anchored(fi, 94.9), (False, False))
            self.assertEqual(anchored(fi, 99.986), (True, True))
            self.assertEqual(anchored(fi, 100.0), (True, True))
            self.assertEqual(anchored(fi, 5000.0), (True, True))       # was no phase anchor (2 kohm)
            self.assertEqual(anchored(fi, 9997.9), (True, True))
            self.assertEqual(anchored(fi, 1e4), (True, True))
            self.assertEqual(anchored(fi, 1.001e4), (False, False))
            self.assertEqual(anchored(fi, 99988.0), (False, False))

    def test_phase_sigma_keeps_the_parasitic_terms(self):
        # 100 kohm at 1 kHz and 10 kohm at 100 kHz: sigma = sqrt(1e-4^2 + (w L / R)^2 + (w R C)^2)
        for fi, r in ((2, 1e5), (4, 1e4)):
            w = 2 * math.pi * of.FREQ_HZ[fi]
            a = of._anchors(fi, {'R': (r, 1e-3)}, {'R'}, 0j, 0j, 0.0)['pha'][0]
            exp = math.sqrt(of.PHASE_FLOOR ** 2 + (w * of.PARA_L / r) ** 2 + (w * r * of.PARA_C) ** 2)
            self.assertAlmostEqual(a['sigma'], exp, delta=1e-12)
            self.assertGreater(a['sigma'], of.PHASE_FLOOR)


class OwnerSetTest(unittest.TestCase):
    """The owner's four references, each in its own c8 row (c8 = 0..3 for 99.986 ohm .. 99988 ohm,
    c6 0..3, c5 0..3, three levels): the rows share only nu, so a row's zeta is identified only through
    its resistor's anchor. Bridge windows (a resistor in a cell of its neighbour's row) join the rows."""

    def setUp(self):
        self.zeta, self.nu = draw_truth(range(4), range(4), range(4))
        self.cells = {r: [(k, c6, c5) for c6 in range(4) for c5 in range(4)] for k, r in enumerate(OWNER)}
        self.auto = {r: (k, 1, 1) for k, r in enumerate(OWNER)}

    def bits(self, f):
        row = lambda m, k: (m >> (8 * k)) & 0xF
        return [(row(f.raw.zmag, k), row(f.raw.zpha, k)) for k in range(4)], (f.raw.nmag, f.raw.npha)

    def test_1_khz_every_row_anchored(self):
        f = of.fit_run(cells_run(2, self.cells, self.zeta, self.nu, auto=self.auto)).fits[2]
        self.assertTrue(f.ok, f.reasons)
        self.assertEqual(self.bits(f), ([(0xF, 0xF)] * 4, (0xF, 0xF)))

    def test_10_khz_row_3_needs_bridges(self):
        f = of.fit_run(cells_run(3, self.cells, self.zeta, self.nu, auto=self.auto)).fits[3]
        # row 0 (99.986 ohm): magnitude and phase anchor; row 3 (99988 ohm): no anchor
        self.assertEqual(self.bits(f), ([(0xF, 0xF), (0xF, 0xF), (0xF, 0xF), (0x0, 0x0)], (0xF, 0xF)))
        self.assertFalse(f.ok)
        self.assertEqual(sorted(c['cell'] for c in f.bad_cells), [[3, 1, 1]])

    def test_10_khz_with_bridges(self):
        cells = dict(self.cells)
        cells[OWNER[0]] = cells[OWNER[0]] + [(1, 0, c5) for c5 in range(4)]     # 99.986 ohm in a 1 kohm cell
        cells[OWNER[3]] = cells[OWNER[3]] + [(2, 3, c5) for c5 in range(4)]     # 99988 ohm in a 10 kohm cell
        f = of.fit_run(cells_run(3, cells, self.zeta, self.nu, auto=self.auto)).fits[3]
        self.assertTrue(f.ok, f.reasons)
        self.assertEqual(self.bits(f), ([(0xF, 0xF)] * 4, (0xF, 0xF)))
        for (k, c6, c5) in [(k, c6, c5) for k in range(4) for c6 in range(4) for c5 in range(4)]:
            self.assertLess(err(f.out.product(k, c6, c5), self.zeta[(k, c6)] * self.nu[c5]), TOL)


def sample_factors():
    """Factors with a few set bits for the layout tests."""
    f = of.Factors()
    f.zeta[11] = complex(1.25, 0.1)
    f.zmag = f.zpha = 1 << 11
    f.zeta[5] = complex(2.0, 0.0)               # no bit: must be written (1, 0)
    f.nu[4] = complex(0.9, -0.05)
    f.nmag = f.npha = 1 << 4
    f.nu[6] = complex(1.5, 0.0)                 # no bit
    return f


class LayoutTest(unittest.TestCase):
    def test_gain_section_layout(self):
        ff = of.FreqFit(2)
        ff.out = sample_factors()
        sec = of.gain_section({2: ff})
        self.assertEqual(len(sec), 1992 + 4)
        self.assertEqual(struct.unpack_from('<HH', sec, 0), (1, 1992))
        base = 4 + 2 * 332
        self.assertEqual(struct.unpack_from('<IIBBH', sec, base), (1 << 11, 1 << 11, 1 << 4, 1 << 4, 0))
        self.assertEqual(sec[base + 12 + 8 * 11:base + 12 + 8 * 12], struct.pack('<ff', 1.25, 0.1))
        self.assertEqual(sec[base + 12 + 8 * 5:base + 12 + 8 * 6], struct.pack('<ff', 1.0, 0.0))
        self.assertEqual(sec[base + 12 + 256 + 8 * 4:base + 12 + 256 + 8 * 5], struct.pack('<ff', 0.9, -0.05))
        self.assertEqual(sec[base + 12 + 256 + 8 * 6:base + 12 + 256 + 8 * 7], struct.pack('<ff', 1.0, 0.0))
        for fi in (0, 1, 3, 4, 5):                         # frequencies without a fit: masks 0, all (1, 0)
            b = 4 + fi * 332
            self.assertEqual(struct.unpack_from('<IIBBH', sec, b), (0, 0, 0, 0, 0))
            self.assertEqual(sec[b + 12:b + 332], struct.pack('<ff', 1.0, 0.0) * 40)
        of.validate_gain_section(sec)

    def test_build_body(self):
        ff = of.FreqFit(2)
        ff.out = sample_factors()
        sec = of.gain_section({2: ff})
        clip = [[(0, 4095)] * 8, [(10, 4000)] * 8]
        settle = [[26] * 6 for _ in range(7)]
        mon = (0x3F, [0.01, 0.02, 0.03, 0.04, 0.05, 0.06])
        body = of.build_body(gain=sec, meta=(1700000000, 'unit test'), clip=clip, settle=settle,
                             monitor=mon, bias=100)
        self.assertEqual(len(body), 36 + 1996 + 68 + 88 + 32 + 8)
        ids, lens, pos = [], [], 0
        while pos < len(body):
            sid, ln = struct.unpack_from('<HH', body, pos)
            ids.append(sid)
            lens.append(ln)
            if sid == 0:
                self.assertEqual(struct.unpack_from('<I', body, pos + 4)[0], 1700000000)
                self.assertEqual(body[pos + 8:pos + 8 + 28], b'unit test' + b'\0' * 19)
            if sid == 2:
                self.assertEqual(struct.unpack_from('<HH', body, pos + 4), (0, 4095))
                self.assertEqual(struct.unpack_from('<HH', body, pos + 4 + 32), (10, 4000))
            if sid == 4:
                self.assertEqual(struct.unpack_from('<I', body, pos + 4)[0], 0x3F)
            if sid == 5:
                self.assertEqual(struct.unpack_from('<HH', body, pos + 4), (100, 0))
            pos += 4 + ln
        self.assertEqual(pos, len(body))
        self.assertEqual(ids, [0, 1, 2, 3, 4, 5])
        self.assertEqual(lens, [32, 1992, 64, 84, 28, 4])
        self.assertEqual(of.build_body(), b'')
        self.assertEqual(of.build_body(bias=7), struct.pack('<HHHH', 5, 4, 7, 0))

    def test_build_body_refuses_what_2_4_refuses(self):
        ok_clip = [[(0, 4095)] * 8] * 2
        with self.assertRaises(ValueError):
            of.build_body(clip=[[(0, 3000)] * 8] * 2)
        with self.assertRaises(ValueError):
            of.build_body(settle=[[0] * 6 for _ in range(7)])
        with self.assertRaises(ValueError):
            of.build_body(monitor=(1, [2.0] * 6))
        with self.assertRaises(ValueError):
            of.build_body(monitor=(0x40, [0.1] * 6))
        with self.assertRaises(ValueError):
            of.build_body(bias=0)
        with self.assertRaises(ValueError):
            of.build_body(meta=(0, 'x' * 29))
        of.build_body(clip=ok_clip)
        sec = bytearray(of.gain_section({}))
        struct.pack_into('<I', sec, 4, 1)                   # fi 0 zeta magnitude bit 0 set ...
        struct.pack_into('<ff', sec, 4 + 12, 3.0, 0.0)      # ... on a factor of 3.0
        with self.assertRaises(ValueError):
            of.build_body(gain=bytes(sec))

    def test_command_line(self):
        run = synth()
        run = {k: v for k, v in run.items() if not k.startswith('_')}
        run['meta'] = {'time': 1700000000, 'note': 'cli'}
        run['sections'] = {'bias': 100}
        d = tempfile.mkdtemp(prefix='ocal_fit_')
        rf, bf, jf = [os.path.join(d, n) for n in ('run.json', 'body.bin', 'report.json')]
        with open(rf, 'w') as fh:
            json.dump(run, fh)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(of.main([rf, '-o', bf, '--report', jf]), 0)
        with open(bf, 'rb') as fh:
            body = fh.read()
        self.assertEqual(len(body), 36 + 1996 + 8)
        zm = sum(1 << (8 * c8 + c6) for c8 in range(4) for c6 in range(4))
        self.assertEqual(struct.unpack_from('<IIBBH', body, 36 + 4 + 2 * 332), (zm, zm, 0xF, 0xF, 0))
        with open(jf) as fh:
            rep = json.load(fh)
        self.assertTrue(rep['2']['ok'])
        self.assertIn('GAIN written', out.getvalue())




# =============================================================================================
# Revision 10c (OWN_CAL_DESIGN R10c.13): the law fit, the drift gate G-D, the id-9 exponent rule
# =============================================================================================
#
# The revision-8 cases (synth8, f_off_synth .. f_off_bodymax) judged the staged fit, its REML of three
# epoch sigmas, the gates G1b / G4b / G5 / G8 / G9, id 1 in the body and planner_check, all replaced by
# revision 10c (R10c.12 ocal_fit items 3, 4, 6); R10c.13 names the cases below for the new paths.
# Synthetic runs: win10() builds RUNFILE windows at a known ln Z_nom; each case draws from its own
# rng = random.Random(seed) passed in, and checks its input's property before it judges the fit.

import lc1020e as LCX  # noqa: E402  (tools/ is on the path above)

CASES8 = []


def case8(fn):
    CASES8.append(fn)
    return fn


def check(cond, text):
    if not cond:
        raise AssertionError(text)


def make_record(body, seq=1, uid=b'\x10' * 12):
    """A record (PROTOCOL.md 16.1) around a body, CRC-32 over 0x00..0x37 and the body."""
    hdr = struct.pack('<IHHII', 0x4C41434F, 1, 0x40, 0x40 + len(body), seq) + uid + struct.pack('<I', 0) + bytes(24)
    hdr += struct.pack('<I', 0xFFFFFFFF)
    crc = LCX.crc32(hdr[:0x38] + body)
    return hdr + struct.pack('<I', crc) + body


NACQ10 = 479
S2_10 = 1.0          # noise power of every window, counts^2 (above the quantiser floor 1/12)


def win10(rng, fi, part, lid, c8, c5, c6, drive, av, ai, y, pas, ins, t):
    """One RUNFILE window at true ln Z_nom y (complex) plus N(0, the window formula) in each component; the
    reference term put in as the meter does (window_y takes it out again)."""
    var = S2_10 / (64.0 * NACQ10 * av * av) + S2_10 / (64.0 * NACQ10 * ai * ai)    # window_var's formula
    ref_i = 1 if ai >= av else 0
    b = of.noise_term(S2_10, ai if ref_i else av)
    ym = y.real + rng.gauss(0.0, math.sqrt(var)) - (math.log1p(b) if ref_i else math.log1p(-b))
    yp = y.imag + rng.gauss(0.0, math.sqrt(var))
    z = cmath.exp(complex(ym, yp))
    return {'fi': fi, 'bias': 0, 'part': part, 'kind': 'ladder', 'c5': c5, 'c6': c6, 'c8': c8, 'lock': lid,
            'step': lid, 'sweep': -1, 'epoch': lid, 'dir': '', 'drive': drive, 'round': 0, 'window': 0,
            'n': NACQ10, 'class': 1, 'ref_i': ref_i, 'flags': 0, 'znom_re': z.real, 'znom_im': z.imag,
            'a_v': av, 'a_i': ai, 's2v': S2_10, 's2i': S2_10, 'pass': pas, 'insertion': ins, 't': t}


def run10(parts, windows):
    """A RUNFILE dict (format ocal8) of these parts {name: (kind, value)} and windows; the firmware's
    capability bits 29 and 30 set."""
    return {'format': 'ocal8', 'windows': windows, 'autos': [], 'active_record': None, 'remeasured': [],
            'parts': {n: {'kind': k, 'value': v, 'uncertainty': 1e-4 if k == 'anchor' else 0.0}
                      for n, (k, v) in parts.items()},
            'collector': {'capabilities': (1 << 29) | (1 << 30)}}


def _codes(a1):
    """The highest gain code 0..7 that keeps a1 x 2^code at most 1800 counts (0 when none)."""
    return max([c for c in range(8) if a1 * 2 ** c <= 1800.0] or [0])


@case8
def f_off10c_law():
    """R10c.13 f_off10c_law: three parts of different V_DUT / I_DUT per volt, the step SD by the 'I' law
    (40 ppm x 400 / I_DUT): the fit keeps 'I' and rejects const, drive and V, which the input separates."""
    rng = random.Random(10)
    per = {'pa': (1000.0, 100.0), 'pb': (100.0, 1000.0), 'pc': (300.0, 300.0)}     # V_DUT, I_DUT per volt
    drives = (0.4, 0.6, 0.9, 1.3, 1.6)
    # input: two parts differ by more than the fit's SEP_MIN in both ln V_DUT and ln I_DUT per volt
    check(abs(math.log(per['pa'][0] / per['pb'][0])) > of.SEP_MIN
          and abs(math.log(per['pa'][1] / per['pb'][1])) > of.SEP_MIN, 'input: the parts do not separate the laws')
    sd = {}
    plan = []
    for part, (v0, i0) in sorted(per.items()):
        for d in drives:
            sd[(part, d)] = 40e-6 * 400.0 / (i0 * d)
            plan += [(part, d)] * 6
    # input: the true step variance spans more than a factor 100, so const and drive cannot carry it
    check(max(sd.values()) ** 2 / min(sd.values()) ** 2 > 100.0, 'input: the step variance range is too small')
    wins, t, lid = [], 0.0, 0
    for part in sorted(per):
        mine = [p for p in plan if p[0] == part]
        rng.shuffle(mine)
        v0, i0 = per[part]
        for _, d in mine:
            c5, c6 = _codes(v0 * d), _codes(i0 * d)
            av, ai = v0 * d * 2 ** c5, i0 * d * 2 ** c6
            y = complex(math.log(1000.0) + rng.gauss(0.0, sd[(part, d)]), rng.gauss(0.0, sd[(part, d)]))
            lid += 1
            for _ in range(2):
                wins.append(win10(rng, 2, part, lid, 0, c5, c6, d, av, ai, y, 'N', 0, t))
                t += 1.0
            t += 8.0
    r8 = of.parse_run8(run10({p: ('coverage', 1000.0) for p in per}, wins))
    for comp in of.COMPS:
        nl = of.noise_laws(r8, 2, comp)
        dl = {law: (v['dl'] if v else None) for law, v in nl['laws'].items()}
        check(nl['separable'], '%s: the fit finds the parts not separable' % comp)
        check('I' in nl['kept'], '%s: the true law I rejected (logL below the best: %r)' % (comp, dl))
        check(not {'const', 'drive', 'V'} & set(nl['kept']), '%s: kept %r (logL below the best: %r)'
              % (comp, nl['kept'], dl))
    return True


def gd_run(seed, offset):
    """The 1K anchor at fi 2: 12 points (4 cells x 3 drives) read 4 times in insertion 0 (pass 'L', 10 s
    apart, 2 windows), then 8 of them once in insertion 'end' (pass 'D'); ln Z_nom by the model with
    fixed zeta / nu effects, a step SD of 10 ppm; offset (complex) added to every drift lock. The same seed
    gives the same draws whatever the offset."""
    rng = random.Random(seed)
    zc6 = {0: complex(0.002, 0.001), 1: complex(-0.001, 0.0005)}
    nc5 = {0: complex(0.0, 0.0), 1: complex(0.0015, -0.0004)}
    pts = [(c5, c6, d) for c5 in (0, 1) for c6 in (0, 1) for d in (0.6, 0.9, 1.2)]
    wins, t, lid = [], 0.0, 0

    def lock(c5, c6, d, pas, ins, off):
        nonlocal t, lid
        av, ai = 800.0 * d * 2 ** c5, 800.0 * d * 2 ** c6
        y = complex(math.log(1000.0), 0.0) + zc6[c6] + nc5[c5] + off
        y += complex(rng.gauss(0.0, 10e-6), rng.gauss(0.0, 10e-6))
        lid += 1
        for _ in range(2):
            wins.append(win10(rng, 2, 'r1k', lid, 1, c5, c6, d, av, ai, y, pas, ins, t))
            t += 1.0
        t += 8.0
    order = pts * 4
    rng.shuffle(order)
    for p in order:
        lock(p[0], p[1], p[2], 'L', 0, 0j)
    t += 600.0
    for p in pts[:8]:
        lock(p[0], p[1], p[2], 'D', 'end', offset)
    return of.parse_run8(run10({'r1k': ('anchor', 1000.0)}, wins))


@case8
def f_off10c_gd():
    """R10c.13 f_off10c_gd: G-D passes with no drift and refuses its frequency with a drift of 5 SE(delta)
    (the same draws, the same noise model, so the same SE)."""
    r0 = gd_run(11, 0j)
    nl = {c: of.noise_laws(r0, 2, c) for c in of.COMPS}

    def gate(r8):
        m = of.Model10(r8, 2, nl)
        P = m.P
        g = of._gauge_c5(P.l0)
        return of.gate_gd(m, P.l0, P.ld, g, of._anchor_rows(2, r8.parts, 0j, 0j, 0.0))
    g0 = gate(r0)
    se = {c: g0[c]['se_ppm'] * 1e-6 for c in of.COMPS}
    zs = of.z_sidak(of.GD_FAMILY)
    check(all(math.isfinite(se[c]) and se[c] > 0 for c in of.COMPS), 'delta not estimable: %r' % g0)
    check(g0['pass'], 'no drift refused: %r' % g0)
    # input: with delta 5 SE the estimate is the null one + 5 SE, beyond z_S(12) when the null estimate lies
    # within (5 - z_S) SE of 0
    check(all(abs(g0[c]['delta_ppm'] * 1e-6) < (5.0 - zs) * se[c] for c in of.COMPS),
          'input: the null estimate %r leaves 5 SE within the threshold' % g0)
    r1 = gd_run(11, complex(5.0 * se['mag'], 5.0 * se['pha']))
    g1 = gate(r1)
    for c in of.COMPS:
        check(abs(g1[c]['se_ppm'] - g0[c]['se_ppm']) <= 1e-6 * g0[c]['se_ppm'], '%s: SE changed with the offset' % c)
        moved = (g1[c]['delta_ppm'] - g0[c]['delta_ppm']) * 1e-6
        check(abs(moved - 5.0 * se[c]) <= 1e-3 * se[c], '%s: delta moved by %.4g SE, 5 put in' % (c, moved / se[c]))
        check(not g1[c]['pass'], '%s: a drift of 5 SE passes: %r' % (c, g1[c]))
    F = of.Freq8(2)
    F.gates = {g: {'pass': True} for g in of.GATE_ORDER}
    F.gates['G-D'] = g1
    F._ctx = {'L0': []}
    of._outcome(r1, F)
    check(F.status == 'refused' and 'G-D' in F.failing and F.g9 is None and F.block6 is None,
          'status %s, failing %r' % (F.status, F.failing))
    return True


@case8
def f_off10c_e():
    """R10c.13 f_off10c_e: items at +-1.0471 rad (inside pi / 3) and 0.6931 (inside ln 2) encode with e 3;
    1.0472 and 0.6932 (outside) choose e 3 and keep no bit; the smallest e is chosen; the block is valid for
    lc1020e.gain2_validate and parses back."""
    # input: the id-1 factor bounds (|arg| <= pi / 3, |ln| <= ln 2) separate the items as named
    check(of.factor_in_bounds(math.cos(1.0471), math.sin(1.0471))
          and not of.factor_in_bounds(math.cos(1.0472), math.sin(1.0472)), 'input: 1.0471 / 1.0472 rad')
    check(of.factor_in_bounds(math.exp(0.6931), 0.0) and not of.factor_in_bounds(math.exp(0.6932), 0.0),
          'input: ln 0.6931 / 0.6932')
    pv = [1.0471, -1.0471, 1.0472] + [0.0] * 37
    pb = [True] * 3 + [False] * 37
    mv = [0.6931, 0.6932] + [0.0] * 38
    mb = [True] * 2 + [False] * 38
    ep, ip, kp, op = of.gain2_items(pv, pb, 'pha')
    em, im, km, om = of.gain2_items(mv, mb, 'mag')
    check(ep == 3 and ip[:3] == [32722, -32722, 0] and kp[:3] == [True, True, False] and op == [(2, 1.0472)],
          'phase: e %d items %r bits %r out %r' % (ep, ip[:3], kp[:3], op))
    check(em == 3 and im[:2] == [21659, 0] and km[:2] == [True, False] and om == [(1, 0.6932)],
          'magnitude: e %d items %r bits %r out %r' % (em, im[:2], km[:2], om))
    for v, e in ((0.13, 0), (0.14, 1), (0.3, 2), (0.6, 3)):
        got = of.gain2_items([v, -v / 2, 0.5], [True, True, False], 'pha')
        check(got[0] == e and got[1][2] == 0, '%.2f: e %d, %d expected (item without a bit %d)' % (v, got[0], e, got[1][2]))
    blk = {'zm': sum(1 << i for i in range(32) if km[i]), 'zp': sum(1 << i for i in range(32) if kp[i]),
           'nm': 0, 'np': 0, 'e_mag': em, 'e_pha': ep, 'items': list(zip(im, ip))}
    body = LCX.gain2_build([blk] + [None] * 5)
    check(LCX.gain2_validate(body) is None, 'the block is refused at %r' % LCX.gain2_validate(body))
    back = LCX.gain2_parse(body)[0]
    check(back['items'] == list(zip(im, ip)) and (back['e_mag'], back['e_pha']) == (3, 3), 'parse back')
    bad = dict(blk, zp=blk['zp'] | 4, items=[(0, 32725) if i == 2 else it for i, it in enumerate(blk['items'])])
    check(LCX.gain2_validate(LCX.gain2_build([bad] + [None] * 5)) == 2, 'the meter\'s rule takes 32725 at e 3')
    return True


@case8
def f_off_lib():
    """lc1020e: OCAL_INFO byte 26, the OCAL_RAW class byte (bits 0 / 1), MEASURE byte 65 names, the id-6 value
    rules (each broken once gives its index), the cross-mask rule, parse_record, active_record."""
    d = bytearray(64)
    d[26] = 0x3F
    check(LCX.OcalInfo.parse(bytes(d)).offs_freqs == 0x3F, 'OCAL_INFO byte 26')
    raw = struct.pack('<IBBBBIffHBBffffffHHHHHHf', 1, 2, 3, 1, 1, 1000, 0.6, 0.0, 10, 3, 0, 1.0, 0.0, 900.0, 800.0,
                      1.0, 1.0, 3000, 1000, 2048, 2900, 1100, 2048, 0.6)
    r = LCX.OcalRaw.parse(raw)
    check(r.klass == 1 and r.ref_i == 1 and r.cls_ == 3, 'class byte %r' % ((r.klass, r.ref_i, r.cls_),))
    check(set(LCX.MEAS_OCAL_NAMES) == {1, 2, 4, 8, 16, 32, 64, 128}, 'MEASURE byte 65 names')
    good = {('V', 0): (16 * 620, 16 * 1968, [(0, 0)] * 15),
            ('I', 1): (16 * 50, 16 * 2000, [(30000, -30000)] * 2 + [(0, 0)] + [(5, 5)] * 12)}
    blk = LCX.offs_block(3, 1, 2, good)
    body = LCX.offs_header() + bytes(964) * 2 + blk + bytes(964) * 3
    check(LCX.offs_validate(body) is None, 'a valid body refused: %r' % LCX.offs_validate(body))
    base = 64 + 2 * 964

    def broken(off, val, fmt='<B'):
        b = bytearray(body)
        struct.pack_into(fmt, b, off, val)
        return LCX.offs_validate(bytes(b))
    check(broken(0, 14) == 0xFFFA and broken(1, 3) == 0xFFFA and broken(4 + 8, 1140.0, '<f') == 0xFFFA, 'header rules')
    check(broken(4, 2048.0, '<f') == 0xFFFA and broken(4 + 56, 0.4, '<f') == 0xFFFA, 'A[0] / A[14] rules')
    check(broken(base, 8 | 1) == 34 and broken(base + 3, 1) == 34 and broken(64 + 964, 2) == 17
          and broken(64 + 964, 4) == 17, 'valid byte rules')
    check(broken(base, 4 | 2 | 1) == 34 + 1 + 9, 'valid bit 2: the im nodes of I entry 1 are not 0')
    check(broken(base + 4, 16 * 1968, '<H') == 35, 'A_lo < A_hi')
    check(broken(base + 4 + 2, 32761, '<H') == 35, 'A_hi <= 16 A[0]')
    check(broken(base + 4 + 60 * 9, 9, '<H') == 34 + 1 + 9, 'A_lo >= 16 A[14]')
    check(broken(base + 4 + 4, 30001, '<h') == 35, '|re| <= 30000')
    check(broken(base + 4 + 60 * 2 + 10, 1) == 34 + 1 + 2, 'an entry without its bit not 0')
    g = bytearray(1992)
    check(LCX.offs_cross_ok(body, bytes(g)) == (2, 'V', 0), 'cross-mask V')
    struct.pack_into('<IIBB', g, 2 * 332, 0, 0, 1, 1)
    check(LCX.offs_cross_ok(body, bytes(g)) == (2, 'I', 1), 'cross-mask I')
    struct.pack_into('<IIBB', g, 2 * 332, 1 << (8 * 2 + 1), 1 << (8 * 2 + 1), 1, 1)
    check(LCX.offs_cross_ok(body, bytes(g)) is None, 'cross-mask satisfied')
    rec = make_record(struct.pack('<HH', 1, 1992) + bytes(g) + struct.pack('<HH', 6, 5848) + body)
    hdr, secs = LCX.parse_record(rec)
    check(hdr['crc_ok'] and [s for s, _ in secs] == [1, 6] and secs[1][1] == body, 'parse_record')
    info = LCX.OcalInfo(1, 1, 1, len(rec), 1, 0, hdr['crc'], 0x42, 4, 0, 0, 26, 0, '')
    check(LCX.active_record(info, bytes(0x2000) + rec + bytes(0x2000 - len(rec))) == rec, 'active_record slot 1')
    return True


@case8
def legacy_unittest():
    """The cases of the GAIN fit (revision 5, the unittest classes above): 21 run, all pass."""
    suite = unittest.TestSuite()
    for cls in (WlsTest, FitTest, AnchorLimitTest, OwnerSetTest, LayoutTest):
        suite.addTests(unittest.defaultTestLoader.loadTestsFromTestCase(cls))
    res = unittest.TextTestRunner(stream=io.StringIO(), verbosity=0).run(suite)
    check(res.wasSuccessful() and res.testsRun == 21, '%d run, %d failures, %d errors: %s' % (
        res.testsRun, len(res.failures), len(res.errors), [str(t) for t, _ in res.failures + res.errors]))
    return True


def main8(sel):
    bad = n = 0
    for fn in CASES8:
        if sel and not any(fn.__name__.startswith(p) for p in sel):
            continue
        n += 1
        try:
            ok, msg = fn(), ''
        except AssertionError as e:
            ok, msg = False, str(e)
        except Exception as e:      # a failing case must not hide the others
            ok, msg = False, 'raised %r' % e
        print('%-36s %s %s' % (fn.__name__, 'ok' if ok else 'FAIL', msg), flush=True)
        bad += not ok
    print('%d tests, %d failed' % (n, bad))
    return 1 if bad else 0


if __name__ == '__main__':
    # with case prefixes (the revision-8 cases and legacy_unittest, as ~/.claude/bin/run_cases passes them):
    # main8; without arguments every unittest case of the GAIN fit, as before
    if len(sys.argv) > 1 and not sys.argv[1].startswith('-'):
        sys.exit(main8(sys.argv[1:]))
    unittest.main()
