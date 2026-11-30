#!/usr/bin/env python3
"""ocal_fit.py - host-side gain fit of the own calibration area (the GAIN section
body) and the body builder for the OCAL_WRITE record.

Usage:
    python3 -I tools/ocal_fit.py RUNFILE [-o BODY] [--report FILE]

Python 3 standard library only (the repository uses no numpy: nothing in tools/ or tests/ imports it).
RUNFILE is read, the fit is done per frequency, the text report goes to standard output, BODY (-o)
receives the record body (sections META 0 .. BIAS 5, each {id u16, length u16} + body, ascending ids)
and FILE (--report) receives the report: JSON when its name ends in .json, else the text.

RUNFILE (JSON object):
    "resistors": {NAME: {"value": ohms, "uncertainty": relative 1-sigma of the DMM value}, ...}
        NAME is any string except "short" and "open"; value > 0, uncertainty > 0.
    "windows": [ one object per closed window:
        "fi"       frequency index 0..5 = 100, 120, 1000, 10000, 100000, 60 Hz
        "level"    excitation level index (integer >= 0; 0..2 on the meter)
        "c5","c6","c8"  gain codes: c5 V-gain 0..7, c6 I-gain 0..7, c8 range resistor 0..3
        "znom_re","znom_im"  the nominal-K quotient Z of the window (meter record, K = R[c8]*G[c6]/G[c5])
        "a_v","a_i"          amplitudes of the V and I channel in counts (> 0)
        "sigma2_v","sigma2_i"  noise variance of one quadrature component of the complex amplitude of
                             the V and I channel, in counts squared (>= 0)
        "autoranged"  true when the meter's autoranging chose this cell (the autoranged readings of the run)
        "target"   a NAME of "resistors", or "short" / "open" (the terminal readings of the run)
        "insertion" (short / open only, optional integer, default 0): which insertion of the bar
    ]
    "meta": {"time": u32, "note": "ASCII, at most 28 characters"}          optional
    "sections": optional constants of the other sections, written as given after the per-factor and GAIN checks below:
        "clip": [[ [lo, hi] x 8 ] x 2]   "settle": [[u16 x 6] x 7]
        "monitor": {"mask": u32, "kv": [f x 6]}   "bias": u16

Model per frequency: log Znom = log Zx - log zeta[c8][c6] - log nu[c5] with complex logs;
the real part (ln |Znom|, "mag") and the imaginary part (arg Znom in radians, "pha") are two separate
real linear systems. Unknowns: zeta (index 8*c8 + c6), nu (c5; nu[g] = 1 where g = the reached c5
with the most resistor windows, the lowest c5 on a tie) and one Zx per resistor.

Window weight (stated formula): a quadrature component with noise variance s2 on an amplitude A has
the relative error variance s2 / A^2 in magnitude and the same in radians in phase; the quotient of V
by I adds both: var = sigma2_v / a_v^2 + sigma2_i / a_i^2, weight = 1 / var, the same for the mag and
the pha row of the window.

Anchors (limits widened by the owner on 2026-11-28): magnitude rows for resistors
of 95 ohm .. 100 kohm below 5 kHz and 95 ohm .. 10 kohm at 10 kHz and 100 kHz (10 ohm never; 95 lets
a 100-ohm part a little below its nominal value anchor); phase rows for resistors up to 100 kohm below
5 kHz (no lower limit) and 95 ohm .. 10 kohm at 10 kHz and 100 kHz, each limit with a relative slack of
1e-9. The parasitic terms of the phase sigma below weight the high-value parts (10 kohm at 100 kHz:
w R C = 1.9e-3 rad). The anchor value is Z_anchor = Zs + 1 / (1/R + Yo):
ln |Z_anchor| and arg Z_anchor (which is the anchor phase 0 when Zs and Yo are absent).
Magnitude sigma = sqrt(u^2 + (dZs/R)^2) with u the resistor's relative uncertainty and dZs half the
largest distance between the insertion means of the short; phase sigma = sqrt(1e-4^2 + (w L/R)^2 +
(w R C)^2 + (dZs/R)^2) rad with the assumed parasitics L = 10 nH, C = 0.3 pF (the 1e-4 rad
floor is an engineering choice [J]). Weight = 1 / sigma^2.

Short and open: per frequency the windows of target "short" and "open" are referred back by the fitted
factor of the cell each was taken at: Zs = Znom_short * (zeta nu), Yo = (1 / Znom_open) / (zeta nu);
the means over all their windows are used. The first fit uses the readings as they are (factor 1), the
second fit uses the referred values and is the result ("the fit repeated once"); a cell whose factors
the first fit did not identify is not referred and is named in the report.

Numerical method: the rows are scaled by sqrt(weight), the columns to unit norm; Householder QR with
column pivoting (rank tolerance RANK_TOL = 1e-9 of the largest column norm) gives the basic solution,
the rank, an orthonormal basis of the null space (modified Gram-Schmidt, twice) and the leverages.
A factor is identified when its unit vector lies in the row space with the gauge fixed: the norm of its
row of the null-space basis is at most NULL_TOL = 1e-6. Mag bit and pha bit are set from the two
systems separately.

Checks: (a) anchor residual |r| / sigma <= 3 else the worst anchor is dropped and the fit
repeated; (b) residual ratio sqrt(sum w r^2 / sum (1 - h)) over the window rows (h = leverage) <= 3 for
the frequency and for each (frequency, level), mag and pha; (c) the value bounds per factor: finite
float32, 0.25 <= re^2 + im^2 <= 4, re > 0, 4 re^2 >= re^2 + im^2; a factor outside clears both its
bits; (d) all-or-nothing: every autoranged cell of the resistor windows needs zeta mag, zeta pha,
nu mag and nu pha bits, there must be at least one autoranged cell; else the frequency gets all four
masks 0 and the failing cells / checks are named. (e) the steps between neighbouring codes.

Output GAIN section: id 1, length 1992 (+4 header): per fi 0..5 zeta mag mask u32 (bit 8*c8 + c6),
zeta pha mask u32, nu mag mask u8 (bit c5), nu pha mask u8, pad u16 = 0, zeta[32] (re f32, im f32) at
8*c8 + c6, nu[8] (re, im); a factor without a bit is written (1.0, 0.0).

Revision 8 (OWN_CAL_DESIGN revision 8 / 8a / 8b / 8c): a RUNFILE with "format": "ocal8", written by
tools/ocal_run.py's sweep collector, is fitted by fit_run8 (the staged fit, the gates G1 .. G11 with
their Sidak thresholds, the re-measure lists, D33 (a), the body with section 6 OFFS). Its keys:
    "format": "ocal8"
    "parts": {NAME: {"kind": "anchor" | "coverage" | "sum" | "capacitor", "value": ohms (farads for the
        capacitor), "uncertainty": relative 1-sigma (anchors), "sum_of": [A, B] (sums)}}
    "windows": one object per kept window: fi, bias (0 / 1 = 0.5 V), part, kind ("ladder", "top",
        "floor", "bisect": single parts; "sum", "cap", "h1"; "terminal" with part short / open and
        insertion), c5, c6, c8, lock (id), step (id: one OCAL_LEVEL epoch of one pair), sweep (0..3, -1
        outside the four sweeps), epoch, dir ("up" / "down" / ""), drive (V), round (0, re-measure
        rounds 1..), window, n, class (bit 0 resolved), ref_i (OCAL_RAW class byte bit 1), flags (0),
        znom_re, znom_im, a_v, a_i, s2v, s2i (OCAL_RAW sigma^2 as read), t
    "autos": [{part, fi, bias, c5, c6, c8, a_v, a_i, level (V)}] the autoranged records per insertion
    "active_record": hex of the active record read with OCAL_READ (null without one)
    "remeasured": [fi] the frequencies of which a re-measurement round has run (D33 (a) applies)
    "meta", "sections" as above; "collector": {capabilities, ...}
Every fi with single-part locks is fitted; its outcome: "written" (all gates but G8 pass), "pending"
(a gate fails: id-6 block 0, id-1 block carried, the re-measure list of R8b.4), "written with cuts"
(after a re-measurement only local gates fail: D33 (a)), "refused" (a fi-level gate still failing, or
G7), "not calibrated" (no locks: both blocks carried). With no fi written, -o writes nothing (exit 1).
"""

import argparse
import bisect
import json
import math
import os
import struct
import sys
from operator import mul as _mul

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))   # under -I the script's directory is not on the path
import lc1020e as LC  # noqa: E402  (the record format: section 6 OFFS, parse_record; no serial port is opened)

FREQ_HZ = (100.0, 120.0, 1000.0, 10000.0, 100000.0, 60.0)    # host list order, fi 0..5
RANK_TOL = 1e-9          # QR: a pivot below this fraction of the first pivot ends the rank
NULL_TOL = 1e-6          # identifiability: norm of the null-space part of a factor's unit vector
RESID_K = 3.0            # residual RMS at most 3 x the expected RMS
ANCHOR_K = 3.0           # anchor residual at most 3 x its uncertainty
PARA_L = 10e-9           # assumed series inductance of a leaded resistor [J]
PARA_C = 0.3e-12         # assumed parallel capacitance [J]
PHASE_FLOOR = 1e-4       # radians, lowest phase anchor sigma [J]
LOW_MAG = (95.0, 1e5)    # magnitude anchors below 5 kHz, ohms (owner 2026-11-28: low end 95 ohm)
HIGH_MAG = (95.0, 1e4)   # magnitude anchors at 10 kHz and 100 kHz
LOW_PHA = (0.0, 1e5)     # phase anchors below 5 kHz (owner 2026-11-28: up to 100 kohm)
HIGH_PHA = (95.0, 1e4)   # phase anchors at 10 kHz and 100 kHz (owner 2026-11-28: 95 ohm .. 10 kohm)
BODY_MAX = LC.BODY_MAX   # 0x1FA0: staging 0x2001E000 + 0x40 header (OWN_CAL_DESIGN R8b.6 item 2, R8c.6 item 7)
SEC_META, SEC_GAIN, SEC_CLIP, SEC_SETTLE, SEC_MONITOR, SEC_BIAS = 0, 1, 2, 3, 4, 5
GAIN_LEN = 6 * (12 + 32 * 8 + 8 * 8)       # 1992
COMPS = ('mag', 'pha')


# ---------------------------------------------------------------------------------------------
# numerics: weighted linear least squares by pivoted Householder QR
# ---------------------------------------------------------------------------------------------

class Sol(object):
    """Result of wls(): x, ident (per column: unit vector in the row space), rank, h (leverage per
    row), wr (weighted residual per row), nrows."""


def _back(cols, rank, rhs):
    """Solve R11 y = rhs for the upper triangle R11 held in cols[j][i] (i <= j < rank)."""
    y = [0.0] * rank
    for i in range(rank - 1, -1, -1):
        s = rhs[i]
        for j in range(i + 1, rank):
            s -= cols[j][i] * y[j]
        y[i] = s / cols[i][i]
    return y


def wls(rows, n):
    """Weighted least squares of rows = [([(col, coef), ...], rhs, weight), ...] over n unknowns.
    Rows are scaled by sqrt(weight), columns to unit norm, then Householder QR with column pivoting.
    Free (rank-deficient) unknowns are set 0 in the returned basic solution x; ident[j] is True when
    the unit vector of unknown j is in the row space (unique value). h[i] is the leverage of row i,
    wr[i] = sqrt(weight) * (rhs - A x) the weighted residual."""
    m = len(rows)
    cols = [[0.0] * m for _ in range(n)]
    b = [0.0] * m
    for i, (coef, rhs, wt) in enumerate(rows):
        s = math.sqrt(wt)
        for j, v in coef:
            cols[j][i] += s * v
        b[i] = s * rhs
    scale = []
    for j in range(n):
        nrm = math.sqrt(sum(v * v for v in cols[j]))
        if nrm > 0.0:
            cols[j] = [v / nrm for v in cols[j]]
        else:
            nrm = 1.0
        scale.append(nrm)
    scaled = [c[:] for c in cols]               # untouched copy, for the leverages
    perm = list(range(n))
    rank = 0
    first = 0.0
    for k in range(min(m, n)):
        best, bj = -1.0, k
        for j in range(k, n):
            s = sum(v * v for v in cols[j][k:])
            if s > best:
                best, bj = s, j
        nk = math.sqrt(best)
        if k == 0:
            first = nk
        if first <= 0.0 or nk <= RANK_TOL * first:
            break
        cols[k], cols[bj] = cols[bj], cols[k]
        perm[k], perm[bj] = perm[bj], perm[k]
        x = cols[k]
        alpha = -math.copysign(nk, x[k])
        v = x[k:]
        v[0] -= alpha
        vv = sum(t * t for t in v)
        cnt = len(v)
        for col in cols[k + 1:] + [b]:           # b is transformed with the columns
            d = 2.0 * sum(v[i] * col[k + i] for i in range(cnt)) / vv
            if d != 0.0:
                for i in range(cnt):
                    col[k + i] -= d * v[i]
        x[k] = alpha
        for i in range(k + 1, m):
            x[i] = 0.0
        rank += 1
    sol = Sol()
    sol.rank = rank
    sol.nrows = m
    yb = _back(cols, rank, b[:rank]) if rank else []
    sol.x = [0.0] * n
    for k in range(rank):
        sol.x[perm[k]] = yb[k] / scale[perm[k]]
    # null space: for each free unknown f the vector (-R11^-1 R12 e_f, e_f), orthonormalised
    basis = []
    for f in range(rank, n):
        zb = _back(cols, rank, [-cols[f][i] for i in range(rank)]) if rank else []
        v = zb + [0.0] * (n - rank)
        v[f] = 1.0
        for _ in range(2):
            for u in basis:
                d = sum(p * q for p, q in zip(u, v))
                v = [p - d * q for p, q in zip(v, u)]
        nv = math.sqrt(sum(t * t for t in v))
        basis.append([t / nv for t in v])
    sol.ident = [True] * n
    for k in range(n):
        if sum(u[k] * u[k] for u in basis) > NULL_TOL * NULL_TOL:
            sol.ident[perm[k]] = False
    # leverages: q = R11^-T a_i, h = |q|^2
    sol.h = []
    for i in range(m):
        q = []
        for j in range(rank):
            s = scaled[perm[j]][i]
            for t in range(j):
                s -= cols[j][t] * q[t]
            q.append(s / cols[j][j])
        sol.h.append(sum(t * t for t in q))
    sol.wr = []
    for coef, rhs, wt in rows:
        r = rhs - sum(sol.x[j] * v for j, v in coef)
        sol.wr.append(math.sqrt(wt) * r)
    return sol


# ---------------------------------------------------------------------------------------------
# factors, bounds, packing
# ---------------------------------------------------------------------------------------------

def _f32(x):
    """Round x to float32 (OverflowError when it does not fit)."""
    return struct.unpack('<f', struct.pack('<f', x))[0]


def factor_in_bounds(re, im):
    """The value rules for one factor: finite float32, 0.25 <= re^2 + im^2 <= 4, re > 0 and
    4 re^2 >= re^2 + im^2."""
    try:
        r, i = _f32(re), _f32(im)
    except (OverflowError, struct.error):
        return False
    if not (math.isfinite(r) and math.isfinite(i)):
        return False
    s = r * r + i * i
    return 0.25 <= s <= 4.0 and r > 0.0 and 4.0 * r * r >= s


def _cexp(lm, lp):
    """exp(lm) * (cos lp + j sin lp); an overflow gives an infinite real part (fails the bounds)."""
    try:
        m = math.exp(lm)
    except OverflowError:
        return complex(float('inf'), 0.0)
    return complex(m * math.cos(lp), m * math.sin(lp))


class Factors(object):
    """zeta[32] (index 8*c8 + c6), nu[8] and the four masks; default: all (1, 0), masks 0."""

    def __init__(self):
        self.zeta = [complex(1.0, 0.0) for _ in range(32)]
        self.nu = [complex(1.0, 0.0) for _ in range(8)]
        self.zmag = self.zpha = self.nmag = self.npha = 0

    def product(self, c8, c6, c5):
        """zeta * nu of the cell when all four bits are set, else None."""
        i = 8 * c8 + c6
        if (self.zmag >> i) & 1 and (self.zpha >> i) & 1 and (self.nmag >> c5) & 1 and (self.npha >> c5) & 1:
            return self.zeta[i] * self.nu[c5]
        return None

    def missing(self, c8, c6, c5):
        """Names of the bits the cell lacks."""
        i = 8 * c8 + c6
        out = []
        if not (self.zmag >> i) & 1:
            out.append('zeta magnitude')
        if not (self.zpha >> i) & 1:
            out.append('zeta phase')
        if not (self.nmag >> c5) & 1:
            out.append('nu magnitude')
        if not (self.npha >> c5) & 1:
            out.append('nu phase')
        return out


def gain_section(fits):
    """The GAIN section (id 1, length 1992) with its 4-byte header from fits, a dict fi -> FreqFit
    (absent frequencies get masks 0). A factor with neither bit is written (1.0, 0.0)."""
    body = b''
    for fi in range(6):
        ff = fits.get(fi)
        f = ff.out if ff is not None else Factors()
        body += struct.pack('<IIBBH', f.zmag, f.zpha, f.nmag, f.npha, 0)
        for i in range(32):
            z = f.zeta[i] if ((f.zmag | f.zpha) >> i) & 1 else complex(1.0, 0.0)
            body += struct.pack('<ff', z.real, z.imag)
        for c in range(8):
            z = f.nu[c] if ((f.nmag | f.npha) >> c) & 1 else complex(1.0, 0.0)
            body += struct.pack('<ff', z.real, z.imag)
    if len(body) != GAIN_LEN:
        raise ValueError('GAIN body is %d bytes, not %d' % (len(body), GAIN_LEN))
    return struct.pack('<HH', SEC_GAIN, GAIN_LEN) + body


def validate_gain_section(sec):
    """The GAIN rules on a packed section (with header): structure, pad 0, and for every
    factor with a bit set the bounds. Raises ValueError naming the frequency and factor."""
    if len(sec) != 4 + GAIN_LEN or struct.unpack_from('<HH', sec, 0) != (SEC_GAIN, GAIN_LEN):
        raise ValueError('GAIN section: wrong header or length')
    for fi in range(6):
        base = 4 + fi * 332
        zm, zp, nm, npa, pad = struct.unpack_from('<IIBBH', sec, base)
        if pad:
            raise ValueError('GAIN fi %d: pad is not 0' % fi)
        for i in range(32):
            if ((zm | zp) >> i) & 1:
                re, im = struct.unpack_from('<ff', sec, base + 12 + 8 * i)
                if not factor_in_bounds(re, im):
                    raise ValueError('GAIN fi %d: zeta[%d] (%g, %g) outside the value bounds' % (fi, i, re, im))
        for c in range(8):
            if ((nm | npa) >> c) & 1:
                re, im = struct.unpack_from('<ff', sec, base + 12 + 256 + 8 * c)
                if not factor_in_bounds(re, im):
                    raise ValueError('GAIN fi %d: nu[%d] (%g, %g) outside the value bounds' % (fi, c, re, im))


def _section(sid, body):
    """{id u16, length u16} + body."""
    return struct.pack('<HH', sid, len(body)) + body


def build_body(gain=None, meta=None, clip=None, settle=None, monitor=None, bias=None, offs=None):
    """The record body: the sections given, ascending ids, each checked by the value rules above.
    gain: the bytes of gain_section(); meta: (time u32, note str <= 28 ASCII); clip: [2][8] of (lo, hi);
    settle: [7][6] ms; monitor: (mask, [6 kV]); bias: u16 limit; offs: the 5848-byte body of section 6
    (lc1020e.offs_validate, the pair rule: id 1 present, and lc1020e.offs_cross_ok). A section left None
    is absent."""
    out = b''
    if meta is not None:
        t, note = meta
        raw = note.encode('ascii')
        if not 0 <= t <= 0xFFFFFFFF or len(raw) > 28:
            raise ValueError('META: time must be a u32 and the note at most 28 ASCII characters')
        out += _section(SEC_META, struct.pack('<I', t) + raw + b'\0' * (28 - len(raw)))
    if gain is not None:
        validate_gain_section(gain)
        out += gain
    if clip is not None:
        body = b''
        for ch in range(2):
            for g in range(8):
                lo, hi = clip[ch][g]
                if not (0 <= lo < hi <= 4095 and hi - lo > 3600):
                    raise ValueError('CLIP[%d][%d] (%d, %d): need hi <= 4095, lo < hi, hi - lo > 3600' % (ch, g, lo, hi))
                body += struct.pack('<HH', lo, hi)
        out += _section(SEC_CLIP, body)
    if settle is not None:
        body = b''
        for k in range(7):
            for f in range(6):
                v = settle[k][f]
                if not 1 <= v <= 500:
                    raise ValueError('SETTLE[%d][%d] = %d: need 1..500 ms' % (k, f, v))
                body += struct.pack('<H', v)
        out += _section(SEC_SETTLE, body)
    if monitor is not None:
        mask, kv = monitor
        if mask & ~0x3F or len(kv) != 6:
            raise ValueError('MONITOR: mask bits 0..5 only, six kV values')
        for f in range(6):
            if (mask >> f) & 1 and not (math.isfinite(kv[f]) and 1e-6 <= kv[f] <= 1.0):
                raise ValueError('MONITOR kV[%d] = %r: need 1e-6..1' % (f, kv[f]))
        out += _section(SEC_MONITOR, struct.pack('<I6f', mask, *kv))
    if bias is not None:
        if not 1 <= bias <= 4095:
            raise ValueError('BIAS limit %d: need 1..4095' % bias)
        out += _section(SEC_BIAS, struct.pack('<HH', bias, 0))
    if offs is not None:
        if gain is None:
            raise ValueError('section 6 without section 1 (the pair rule, index 0xFFFC)')
        bad = LC.offs_validate(offs)
        if bad is not None:
            raise ValueError('section 6 breaks a value rule (entry index 0x%04X)' % bad)
        cr = LC.offs_cross_ok(offs, gain[4:])
        if cr is not None:
            raise ValueError('section 6 fi %d %s%d has a mask bit without its id-1 bits (index 0xFFFB)' % cr)
        out += _section(LC.SID_OFFS, offs)
    if len(out) > BODY_MAX:
        raise ValueError('body of %d bytes exceeds the staging buffer room of %d' % (len(out), BODY_MAX))
    return out


# ---------------------------------------------------------------------------------------------
# run file
# ---------------------------------------------------------------------------------------------

class Win(object):
    """One window of the run file, validated."""

    def __init__(self, d, resistors):
        try:
            self.fi, self.level = int(d['fi']), int(d['level'])
            self.c5, self.c6, self.c8 = int(d['c5']), int(d['c6']), int(d['c8'])
            self.z = complex(float(d['znom_re']), float(d['znom_im']))
            self.av, self.ai = float(d['a_v']), float(d['a_i'])
            self.s2v, self.s2i = float(d['sigma2_v']), float(d['sigma2_i'])
            self.auto = bool(d.get('autoranged', False))
            self.target = d['target']
            self.ins = int(d.get('insertion', 0))
        except (KeyError, TypeError, ValueError) as e:
            raise ValueError('window %r: %s' % (d, e))
        if not (0 <= self.fi <= 5 and self.level >= 0 and 0 <= self.c5 <= 7 and 0 <= self.c6 <= 7
                and 0 <= self.c8 <= 3):
            raise ValueError('window %r: fi 0..5, level >= 0, c5 0..7, c6 0..7, c8 0..3' % (d,))
        vals = (self.z.real, self.z.imag, self.av, self.ai, self.s2v, self.s2i)
        if not all(math.isfinite(v) for v in vals) or self.av <= 0 or self.ai <= 0 or self.s2v < 0 or self.s2i < 0:
            raise ValueError('window %r: finite values, amplitudes > 0, variances >= 0' % (d,))
        if self.target not in ('short', 'open') and self.target not in resistors:
            raise ValueError('window %r: unknown target' % (d,))
        if self.target != 'short' and self.z == 0:
            raise ValueError('window %r: Znom is 0' % (d,))
        self.var = self.s2v / (self.av * self.av) + self.s2i / (self.ai * self.ai)
        if self.target not in ('short', 'open') and not self.var > 0.0:
            raise ValueError('window %r: zero variance gives no weight' % (d,))


def parse_run(run):
    """(resistors {name: (value, uncertainty)}, windows [Win]) from the run dict."""
    res = {}
    for name, r in run.get('resistors', {}).items():
        v, u = float(r['value']), float(r['uncertainty'])
        if name in ('short', 'open') or not (math.isfinite(v) and v > 0 and math.isfinite(u) and u > 0):
            raise ValueError('resistor %r: value > 0, uncertainty > 0, name not short / open' % name)
        res[name] = (v, u)
    return res, [Win(d, res) for d in run.get('windows', [])]


# ---------------------------------------------------------------------------------------------
# the fit of one frequency
# ---------------------------------------------------------------------------------------------

class FreqFit(object):
    """Result of one frequency: ok, reasons (why masks are 0), raw (identified Factors before the
    bounds), out (Factors written), pass1 (Factors of the first fit or None), the residual ratios,
    anchors, terminals, steps, failing cells, bound violations, ranks."""

    def __init__(self, fi):
        self.fi = fi
        self.ok = False
        self.reasons = []
        self.raw = Factors()
        self.out = Factors()
        self.pass1 = None
        self.resid = {}
        self.anchors = {}
        self.terminal = {}
        self.steps = {}
        self.bad_cells = []
        self.violations = []
        self.rank = {}
        self.nwin = 0


def _anchor_ok(r, lim):
    """r inside lim = (lo, hi) with a relative slack of 1e-9."""
    return lim[0] * (1 - 1e-9) <= r <= lim[1] * (1 + 1e-9)


def _anchors(fi, resistors, targets, zs, yo, dzs):
    """Anchor rows for the resistors in targets: {'mag': [...], 'pha': [...]} of dicts with
    target, value, sigma, dropped, resid."""
    hz = FREQ_HZ[fi]
    w = 2.0 * math.pi * hz
    high = hz >= 5000.0
    out = {'mag': [], 'pha': []}
    for t in sorted(targets):
        r, u = resistors[t]
        za = zs + 1.0 / (1.0 / r + yo)
        if za == 0:
            raise ValueError('anchor of %s is 0 ohm' % t)
        sm = math.sqrt(u * u + (dzs / r) ** 2)
        sp = math.sqrt(PHASE_FLOOR ** 2 + (w * PARA_L / r) ** 2 + (w * r * PARA_C) ** 2 + (dzs / r) ** 2)
        if _anchor_ok(r, HIGH_MAG if high else LOW_MAG):
            out['mag'].append({'target': t, 'value': math.log(abs(za)), 'sigma': sm, 'dropped': False, 'resid': None})
        if _anchor_ok(r, HIGH_PHA if high else LOW_PHA):
            out['pha'].append({'target': t, 'value': math.atan2(za.imag, za.real), 'sigma': sp, 'dropped': False, 'resid': None})
    return out


def _terminal(shorts, opens, factor_fn):
    """Zs, Yo, dZs and notes from the short / open windows, each referred back by factor_fn(window)
    (a complex zeta*nu or None = not identified, taken as 1)."""
    notes = []

    def fac(w):
        f = factor_fn(w)
        if f is None:
            notes.append('%s window cell c8=%d c6=%d c5=%d not referred (factor not identified)' % (w.target, w.c8, w.c6, w.c5))
            return complex(1.0, 0.0)
        return f
    zs, dzs = complex(0.0, 0.0), 0.0
    if shorts:
        ref = [(w.ins, w.z * fac(w)) for w in shorts]
        zs = sum(v for _, v in ref) / len(ref)
        means = []
        for ins in sorted({i for i, _ in ref}):
            vs = [v for i, v in ref if i == ins]
            means.append(sum(vs) / len(vs))
        dzs = max(abs(a - b) for a in means for b in means) / 2.0
    yo = complex(0.0, 0.0)
    if opens:
        ref = [(1.0 / w.z) / fac(w) for w in opens]
        yo = sum(ref) / len(ref)
    return zs, yo, dzs, notes


def _columns(res, gauge):
    """Unknown index per key: ('x', resistor), ('z', 8*c8 + c6), ('n', c5) for c5 != gauge."""
    cols = {}
    for w in res:
        keys = [('x', w.target), ('z', 8 * w.c8 + w.c6)]
        if w.c5 != gauge:
            keys.append(('n', w.c5))
        for k in keys:
            if k not in cols:
                cols[k] = len(cols)
    return cols


def _rows(comp, res, cols, gauge, anchors):
    """Window rows (in the order of res) followed by the active anchor rows."""
    rows = []
    for w in res:
        co = [(cols[('x', w.target)], 1.0), (cols[('z', 8 * w.c8 + w.c6)], -1.0)]
        if w.c5 != gauge:
            co.append((cols[('n', w.c5)], -1.0))
        v = math.log(abs(w.z)) if comp == 'mag' else math.atan2(w.z.imag, w.z.real)
        rows.append((co, v, 1.0 / w.var))
    for a in anchors:
        if not a['dropped']:
            rows.append(([(cols[('x', a['target'])], 1.0)], a['value'], 1.0 / (a['sigma'] ** 2)))
    return rows


def _solve_comp(comp, res, cols, gauge, anchors, reject):
    """Solve one component; with reject the worst anchor beyond ANCHOR_K sigma is dropped and the
    fit repeated until none is. Returns the Sol (rows: windows, then active anchors)."""
    while True:
        sol = wls(_rows(comp, res, cols, gauge, anchors), len(cols))
        active = [a for a in anchors if not a['dropped']]
        for k, a in enumerate(active):
            a['resid'] = sol.wr[len(res) + k]
        if not reject or not active:
            return sol
        worst = max(active, key=lambda a: abs(a['resid']))
        if abs(worst['resid']) <= ANCHOR_K:
            return sol
        worst['dropped'] = True


def _factors_from(cols, gauge, sols, c5s):
    """Raw Factors (identified values only) from the two solutions."""
    f = Factors()
    sm, sp = sols['mag'], sols['pha']
    for i in range(32):
        j = cols.get(('z', i))
        if j is None:
            continue
        mi, pi = sm.ident[j], sp.ident[j]
        f.zeta[i] = _cexp(sm.x[j] if mi else 0.0, sp.x[j] if pi else 0.0)
        f.zmag |= int(mi) << i
        f.zpha |= int(pi) << i
    for c in c5s:
        if c == gauge:
            f.nmag |= 1 << c
            f.npha |= 1 << c
            continue
        j = cols[('n', c)]
        mi, pi = sm.ident[j], sp.ident[j]
        f.nu[c] = _cexp(sm.x[j] if mi else 0.0, sp.x[j] if pi else 0.0)
        f.nmag |= int(mi) << c
        f.npha |= int(pi) << c
    return f


def _ratio(obs, exp):
    """sqrt(obs / exp) with the empty case defined: 0 when both vanish, infinity when only exp does."""
    if exp < 1e-6:
        return 0.0 if obs < 1e-6 else float('inf')
    return math.sqrt(obs / exp)


def _residuals(sols, res):
    """Residual ratios per component: {'all': r, 'levels': {level: r}} over the window rows."""
    out = {}
    for comp in COMPS:
        sol = sols[comp]
        acc = {}
        for k, w in enumerate(res):
            o = acc.setdefault(w.level, [0.0, 0.0])
            o[0] += sol.wr[k] ** 2
            o[1] += 1.0 - min(sol.h[k], 1.0)
        to = sum(a[0] for a in acc.values())
        te = sum(a[1] for a in acc.values())
        out[comp] = {'all': _ratio(to, te), 'levels': {l: _ratio(a[0], a[1]) for l, a in sorted(acc.items())}}
    return out


def _steps(f):
    """Steps between neighbouring codes of the identified factors (zeta along c6 and c8, nu along
    c5): largest |ln magnitude ratio| and largest phase difference in degrees."""
    pairs = []
    for c8 in range(4):
        for c6 in range(8):
            if c6 < 7:
                pairs.append((8 * c8 + c6, 8 * c8 + c6 + 1, 'z'))
            if c8 < 3:
                pairs.append((8 * c8 + c6, 8 * (c8 + 1) + c6, 'z'))
    pairs += [(c, c + 1, 'n') for c in range(7)]
    mags, phas = [], []
    for a, b, kind in pairs:
        if kind == 'z':
            ok = all((f.zmag >> i) & 1 and (f.zpha >> i) & 1 for i in (a, b))
            za, zb = f.zeta[a], f.zeta[b]
        else:
            ok = all((f.nmag >> i) & 1 and (f.npha >> i) & 1 for i in (a, b))
            za, zb = f.nu[a], f.nu[b]
        if ok:
            mags.append(abs(math.log(abs(zb) / abs(za))))
            q = zb / za
            phas.append(abs(math.degrees(math.atan2(q.imag, q.real))))
    mm, mp = (max(mags), max(phas)) if mags else (0.0, 0.0)
    return {'n': len(mags), 'max_mag': mm, 'max_phase_deg': mp,
            'little': bool(mags) and mm < 1e-3 and mp < 0.05}


def fit_frequency(fi, resistors, wins):
    """Fit one frequency from its windows; see the module docstring."""
    ff = FreqFit(fi)
    res = [w for w in wins if w.target not in ('short', 'open')]
    shorts = [w for w in wins if w.target == 'short']
    opens = [w for w in wins if w.target == 'open']
    ff.nwin = len(res)
    if not res:
        ff.reasons.append('no resistor windows')
        return ff
    count = {}
    for w in res:
        count[w.c5] = count.get(w.c5, 0) + 1
    gauge = min(count, key=lambda c: (-count[c], c))
    cols = _columns(res, gauge)
    c5s = sorted(count)
    targets = {w.target for w in res}
    if shorts or opens:
        zs, yo, dzs, notes = _terminal(shorts, opens, lambda w: 1.0 + 0j)
        anc = _anchors(fi, resistors, targets, zs, yo, dzs)
        sols = {c: _solve_comp(c, res, cols, gauge, anc[c], False) for c in COMPS}
        ff.pass1 = _factors_from(cols, gauge, sols, c5s)
        zs, yo, dzs, notes = _terminal(shorts, opens, lambda w: ff.pass1.product(w.c8, w.c6, w.c5))
        ff.terminal = {'zs': [zs.real, zs.imag], 'yo': [yo.real, yo.imag], 'dzs': dzs, 'notes': notes}
    else:
        zs = yo = complex(0.0, 0.0)
        dzs = 0.0
    anc = _anchors(fi, resistors, targets, zs, yo, dzs)
    sols = {c: _solve_comp(c, res, cols, gauge, anc[c], True) for c in COMPS}
    ff.anchors = {c: [dict(a) for a in anc[c]] for c in COMPS}
    ff.rank = {c: [sols[c].rank, len(cols)] for c in COMPS}
    ff.raw = _factors_from(cols, gauge, sols, c5s)
    ff.resid = _residuals(sols, res)
    ff.steps = _steps(ff.raw)
    # value bounds: a factor outside clears both its bits (value stays (1, 0))
    out = Factors()
    r = ff.raw
    for i in range(32):
        if not ((r.zmag | r.zpha) >> i) & 1:
            continue
        z = r.zeta[i]
        if factor_in_bounds(z.real, z.imag):
            out.zeta[i] = z
            out.zmag |= r.zmag & (1 << i)
            out.zpha |= r.zpha & (1 << i)
        else:
            ff.violations.append({'kind': 'zeta', 'index': i, 're': z.real, 'im': z.imag})
    for c in range(8):
        if not ((r.nmag | r.npha) >> c) & 1:
            continue
        z = r.nu[c]
        if factor_in_bounds(z.real, z.imag):
            out.nu[c] = z
            out.nmag |= r.nmag & (1 << c)
            out.npha |= r.npha & (1 << c)
        else:
            ff.violations.append({'kind': 'nu', 'index': c, 're': z.real, 'im': z.imag})
    # all-or-nothing: residuals, then the autoranged cells
    for comp in COMPS:
        if ff.resid[comp]['all'] > RESID_K:
            ff.reasons.append('%s residual ratio %.3g > %g over the frequency' % (comp, ff.resid[comp]['all'], RESID_K))
        for lv, v in ff.resid[comp]['levels'].items():
            if v > RESID_K:
                ff.reasons.append('%s residual ratio %.3g > %g at level %d' % (comp, v, RESID_K, lv))
    autos = sorted({(w.c8, w.c6, w.c5) for w in res if w.auto})
    if not autos:
        ff.reasons.append('no autoranged cell in the run')
    for (c8, c6, c5) in autos:
        miss = out.missing(c8, c6, c5)
        if miss:
            ff.bad_cells.append({'cell': [c8, c6, c5], 'missing': miss})
            ff.reasons.append('autoranged cell c8=%d c6=%d c5=%d lacks %s' % (c8, c6, c5, ', '.join(miss)))
    ff.ok = not ff.reasons
    ff.out = out if ff.ok else Factors()
    return ff


class RunFit(object):
    """fits: dict fi -> FreqFit for the frequencies that have windows."""

    def __init__(self):
        self.fits = {}


def fit_run(run):
    """Fit every frequency of a run dict (see the module docstring)."""
    resistors, wins = parse_run(run)
    rf = RunFit()
    for fi in range(6):
        w = [x for x in wins if x.fi == fi]
        if w:
            rf.fits[fi] = fit_frequency(fi, resistors, w)
    return rf


# ---------------------------------------------------------------------------------------------
# report
# ---------------------------------------------------------------------------------------------

def _jf(x):
    """JSON-safe number: None for inf / nan, else x."""
    return None if isinstance(x, float) and not math.isfinite(x) else x


def report_dict(rf):
    """The report as a JSON-able dict, per frequency index."""
    out = {}
    for fi, ff in sorted(rf.fits.items()):
        out[str(fi)] = {
            'hz': FREQ_HZ[fi], 'ok': ff.ok, 'reasons': ff.reasons, 'resistor_windows': ff.nwin,
            'rank': ff.rank,
            'identified': {'zeta_mag': ff.raw.zmag, 'zeta_pha': ff.raw.zpha, 'nu_mag': ff.raw.nmag, 'nu_pha': ff.raw.npha},
            'written': {'zeta_mag': ff.out.zmag, 'zeta_pha': ff.out.zpha, 'nu_mag': ff.out.nmag, 'nu_pha': ff.out.npha},
            'residual_ratio': {c: {'all': _jf(ff.resid[c]['all']),
                                   'levels': {str(l): _jf(v) for l, v in ff.resid[c]['levels'].items()}}
                               for c in ff.resid},
            'anchors': {c: [{'target': a['target'], 'sigma': a['sigma'], 'dropped': a['dropped'],
                             'resid_sigma': _jf(a['resid'])} for a in ff.anchors[c]] for c in ff.anchors},
            'terminal': ff.terminal, 'steps': ff.steps, 'bad_cells': ff.bad_cells, 'bound_violations': ff.violations,
        }
    return out


def report_text(rf):
    """The report as text lines."""
    lines = []
    for fi, ff in sorted(rf.fits.items()):
        lines.append('fi %d (%g Hz): %s, %d resistor windows' % (fi, FREQ_HZ[fi], 'GAIN written' if ff.ok else 'masks 0', ff.nwin))
        for r in ff.reasons:
            lines.append('  blocked: ' + r)
        for c in ff.rank:
            lines.append('  %s system rank %d of %d unknowns; residual ratio %.3g; levels %s; anchors dropped %s'
                         % (c, ff.rank[c][0], ff.rank[c][1], ff.resid[c]['all'],
                            ', '.join('%d:%.3g' % (l, v) for l, v in ff.resid[c]['levels'].items()),
                            [a['target'] for a in ff.anchors[c] if a['dropped']] or 'none'))
        lines.append('  identified masks zeta mag %08X pha %08X, nu mag %02X pha %02X; written %08X %08X %02X %02X'
                     % (ff.raw.zmag, ff.raw.zpha, ff.raw.nmag, ff.raw.npha, ff.out.zmag, ff.out.zpha, ff.out.nmag, ff.out.npha))
        for v in ff.violations:
            lines.append('  bound violation: %s[%d] = (%g, %g), bits cleared' % (v['kind'], v['index'], v['re'], v['im']))
        if ff.terminal:
            lines.append('  Zs %s ohm, Yo %s S, dZs %g' % (ff.terminal['zs'], ff.terminal['yo'], ff.terminal['dzs']))
            for n in ff.terminal['notes']:
                lines.append('    ' + n)
        s = ff.steps
        lines.append('  steps over %d neighbour pairs: max %.3g in magnitude, %.3g deg%s'
                     % (s['n'], s['max_mag'], s['max_phase_deg'], '; the correction changes little' if s['little'] else ''))
    return '\n'.join(lines)


# =============================================================================================
# Revision 8: the amplitude tables d (section 6 OFFS), the staged fit, the gates G1 .. G11, the body
# (OWN_CAL_DESIGN revision 8 with 8a / 8b / 8c; where they differ the later mark is used)
# =============================================================================================
#
# Model per frequency fi and component (re = ln magnitude "mag", im = phase "pha"), bias 0:
#     Z = K zeta[c8][c6] nu[c5] (sum V' / sum I') exp(-d_V[c5](A_V)) exp(+d_I[c6](A_I)) (1 +- b)
# d[ch][code](A) piecewise linear in s = 1000 / A on the 15 nodes of lc1020e.OFFS_NODES, node 2 (1141
# counts) 0 in every table (the gauge); b = sigma_ref^2 / (64 A_ref^2) the reference channel's noise
# term (R8c.4: + with I the reference, - with V).
#
# Stage 1 (R8.6 item 1): one row per lock, y = ln(Z_nom) + ln(1 +- b) = k[pair][cell] + d_V(A_V) - d_I(A_I),
# k free per ((part, c8), (c5, c6)). Covariance (R8.6 item 3): per lock kappa^2 sum(var_w) / w^2 (var_w the
# window formula of fit_frequency, kappa^2 the pooled within-lock spread over that formula) plus one random
# effect per step (one OCAL_LEVEL epoch): s_com^2 + s_c6^2 [same c6] + s_c5^2 [same c5], the three sigmas
# by REML on the run's own rows (Nelder-Mead on their logarithms), GLS in both stages.
# Stage 2 (R8.6 item 2): zeta, nu (and the part values x) from the stage-1 constants, computed as the joint
# GLS of the structured model k = x[part] - ln zeta[c8][c6] - ln nu[c5] with the nodes profiled out, which
# equals the GLS of the constants with their full stage-1 covariance; anchors, ANCHOR_K, RESID_K, NULL_TOL
# as fit_frequency; nu gauge = the c5 with the most locks (lowest on a tie).

NODES8 = LC.OFFS_NODES
NK = LC.OFFS_K
GAUGE8 = LC.OFFS_GAUGE
S_NODE = tuple(1000.0 / a for a in NODES8)          # increasing
STAGE1_KINDS = ('ladder', 'top', 'floor', 'bisect')  # the single parts' locks (R8.3, R8b.2 item 3)
OTHER_KINDS = ('sum', 'cap', 'h1')
PART_KINDS = ('anchor', 'coverage', 'sum', 'capacitor')
BAND8 = (620.0, 2040.0)      # in-band amplitudes (R8b.2 item 3)
QBAND = (620.0, 1968.0)      # the square of Q_level / Q_lin (R8a.1 item 3, crit8b q1.py LO / HI)
ALPHA = 0.01                 # family-wise level of every Sidak threshold and p-value gate (R8.6 item 4)
DOF_MIN = 20                 # G1 (R8.6 item 3)
Q_LIM = 100e-6               # G4 (R8.6 G4)
G4B_FLOOR = 100e-6           # G4b: the larger of 100 ppm and 2 x the one-window noise (R8b.3 item 2)
G4B_K = 2.0
G5_RMS = 1.5                 # G5 / G5s rms z (R8.6 G5, R8c.2 item 3)
G6_LIM = 300e-6              # G6 per point (R8.6 G6)
C8_VAR_K = 3.0               # G1 c8 variance ratio (R8.6 G1)
NEED_MID = 44.1              # lowest amplitude a middle code can read (R8b.1 item 4)
NEED_K = 0.56                # V7 / I7: 0.56 sigma of the code (R8c.6 item 3)
NEED_TOP = 2030.0            # top of the needed range: the targeted step's 2030 counts (R8b.2 item 3)
NEED_TOP_V0 = 1054.0         # V c5 0 reads at most V0 x 0.6 = 1054 (R8b.1 item 3)
TOP_TOL = 0.01               # [J, ocal_fit] the extent's top may lie this fraction below NEED_TOP
LIST_TOL = 0.02              # [J, ocal_fit] the listed V6 / V7 shortfall top: 1R at 0.05 V, plus this fraction
LIST_DRIVE = 0.05            # the lowest OCAL_LEVEL (PROTOCOL 16.6): the listed shortfall's drive (R8c.1 item 2)
PIVOT_TOL = 1e-10            # [J] Cholesky with skipping: a scaled pivot below this is a dependent column
SCHUR_TOL = 1e-9             # [J] a global column whose diagonal after eliminating the locals is below this
                             # fraction of its diagonal before depends on the locals (skipped)
LEV_TOL = 1e-6               # [J] a lock whose residual variance is below this fraction of its own has
                             # leverage 1 (it alone fixes an unknown): no studentized residual
REF_B_MAX = 1.0 / 16.0       # no reference term when b exceeds this (the reference's S/N 8 A / sigma below 4)
                             # or is not finite: the firmware's rule as PROTOCOL.md 16.1 states it
ANCHOR_FIXED = 1e-7          # G4b: the anchors held at their values (the part values' own uncertainty
                             # is the absolute accuracy, R8a.2, not the correction's determination)
FLOOR_S2 = 1.0 / 12.0        # quantiser floor of a residual variance (meas.s 1281, as ocal_run.FLOOR)
NM_EVALS = 80                # REML: at most this many evaluations (Nelder-Mead)
SIG_LIMS = (0.01e-6, 1e-2)   # REML: the sigmas are kept inside these bounds
SIG_START = 10e-6            # REML: start of every sigma (the res10 values are the planner's only, R8.6 item 3)
EPS_PLAN = (13.2e-6, 13.6e-6, 23.3e-6)   # planner only: res10's epoch effects (R8b.2 item 4)
KAPPA_PLAN = 0.71            # planner only: the E14 median of the observed over the predicted noise (R8b.2 item 4)
N0_ASSUMED = {('V', 0): 7.75, ('V', 1): 7.75, ('V', 2): 8.12, ('V', 3): 19.71, ('V', 4): 42.16,
              ('V', 5): 140.39, ('V', 6): 140.39 * 3.33, ('V', 7): 140.39 * 3.33 ** 2, ('I', 0): 11.28,
              ('I', 1): 11.28, ('I', 2): 18.09, ('I', 3): 34.58, ('I', 4): 12.65, ('I', 5): 34.58,
              ('I', 6): 34.58, ('I', 7): 34.58}   # for a code the run has not read (R8b.1 "From the data", labelled there)
NACQ_PLAN = 479              # planner only: acquisitions per window (R8b.2 item 4)


# --- statistics (standard library only) -------------------------------------------------------

def norm_sf(z):
    """P(Z > z) for a standard normal Z."""
    return 0.5 * math.erfc(z / math.sqrt(2.0))


def norm_isf(p):
    """z with norm_sf(z) = p (bisection, 200 halvings of [-40, 40])."""
    lo, hi = -40.0, 40.0
    for _ in range(200):
        mid = 0.5 * (lo + hi)
        if norm_sf(mid) > p:
            lo = mid
        else:
            hi = mid
    return 0.5 * (lo + hi)


def z_sidak(n, alpha=ALPHA):
    """Sidak threshold of max |z| over n values at the family-wise level alpha (two-sided)."""
    if n < 1:
        return float('inf')
    return norm_isf(-math.expm1(math.log1p(-alpha) / n) / 2.0)


def _gser(a, x):
    s = d = 1.0 / a
    ap = a
    for _ in range(10000):
        ap += 1.0
        d *= x / ap
        s += d
        if abs(d) < abs(s) * 1e-16:
            break
    return s * math.exp(-x + a * math.log(x) - math.lgamma(a))


def _gcf(a, x):
    tiny = 1e-300
    b = x + 1.0 - a
    c = 1.0 / tiny
    d = 1.0 / b
    h = d
    for i in range(1, 10000):
        an = -i * (i - a)
        b += 2.0
        d = an * d + b
        d = tiny if abs(d) < tiny else d
        c = b + an / c
        c = tiny if abs(c) < tiny else c
        d = 1.0 / d
        de = d * c
        h *= de
        if abs(de - 1.0) < 1e-16:
            break
    return math.exp(-x + a * math.log(x) - math.lgamma(a)) * h


def chi2_sf(x, k):
    """P(chi2_k > x)."""
    if k <= 0:
        return 1.0 if x <= 0 else 0.0
    if x <= 0:
        return 1.0
    a, xx = 0.5 * k, 0.5 * x
    return 1.0 - _gser(a, xx) if xx < a + 1.0 else _gcf(a, xx)


def _betacf(a, b, x):
    tiny = 1e-300
    qab, qap, qam = a + b, a + 1.0, a - 1.0
    c, d = 1.0, 1.0 - qab * x / qap
    d = tiny if abs(d) < tiny else d
    d = 1.0 / d
    h = d
    for m in range(1, 10000):
        m2 = 2 * m
        aa = m * (b - m) * x / ((qam + m2) * (a + m2))
        d = 1.0 + aa * d
        d = tiny if abs(d) < tiny else d
        c = 1.0 + aa / c
        c = tiny if abs(c) < tiny else c
        d = 1.0 / d
        h *= d * c
        aa = -(a + m) * (qab + m) * x / ((a + m2) * (qap + m2))
        d = 1.0 + aa * d
        d = tiny if abs(d) < tiny else d
        c = 1.0 + aa / c
        c = tiny if abs(c) < tiny else c
        d = 1.0 / d
        de = d * c
        h *= de
        if abs(de - 1.0) < 1e-16:
            break
    return h


def betai(a, b, x):
    """Regularized incomplete beta I_x(a, b)."""
    if x <= 0.0:
        return 0.0
    if x >= 1.0:
        return 1.0
    bt = math.exp(math.lgamma(a + b) - math.lgamma(a) - math.lgamma(b) + a * math.log(x) + b * math.log1p(-x))
    if x < (a + 1.0) / (a + b + 2.0):
        return bt * _betacf(a, b, x) / a
    return 1.0 - bt * _betacf(b, a, 1.0 - x) / b


def f_sf(f, d1, d2):
    """P(F(d1, d2) > f)."""
    if f <= 0:
        return 1.0
    if d1 <= 0 or d2 <= 0:
        return float('nan')
    if not math.isfinite(f):
        return 0.0
    return betai(0.5 * d2, 0.5 * d1, d2 / (d2 + d1 * f))


# --- dense linear algebra ---------------------------------------------------------------------

def _dot(a, b):
    return sum(map(_mul, a, b))


def inv_small(a):
    """(inverse, log det) of a symmetric positive definite matrix (list of lists) by Cholesky;
    ValueError when it is not positive definite."""
    n = len(a)
    L = [[0.0] * n for _ in range(n)]
    for j in range(n):
        s = a[j][j] - _dot(L[j][:j], L[j][:j])
        if not s > 0.0:
            raise ValueError('matrix not positive definite (pivot %r at %d)' % (s, j))
        r = math.sqrt(s)
        L[j][j] = r
        for i in range(j + 1, n):
            L[i][j] = (a[i][j] - _dot(L[i][:j], L[j][:j])) / r
    ld = 2.0 * sum(math.log(L[j][j]) for j in range(n))
    M = [[0.0] * n for _ in range(n)]                  # L^-1
    for j in range(n):
        M[j][j] = 1.0 / L[j][j]
        for i in range(j + 1, n):
            M[i][j] = -_dot(L[i][j:i], [M[k][j] for k in range(j, i)]) / L[i][i]
    cols = [[M[k][i] for k in range(n)] for i in range(n)]
    inv = [[_dot(cols[i][max(i, k):], cols[k][max(i, k):]) for k in range(n)] for i in range(n)]
    return inv, ld


def matvec(a, x):
    return [_dot(r, x) for r in a]


class Chol(object):
    """Cholesky with skipping of a symmetric positive semi-definite matrix S (list of lists), after the
    diagonal scaling D = sqrt(diag S): a column whose scaled pivot is at most PIVOT_TOL depends on the
    kept columns before it and is skipped (its unknown is set 0 in the basic solution). kept[j], rank,
    logdet (of the kept block, unscaled), solve(b), qf(u) / cov(us) (quadratic forms of the kept
    block's inverse, inf when a form is not estimable: it touches a skipped or empty column, or its
    scaled coefficient vector has a null-space part above NULL_TOL of its norm), ident() (NULL_TOL on
    the orthonormal null space, as wls), estimable(u).
    [R3 fix] A kept column can still lie partly in the null space (it depends on a skipped one); the
    basic solution then sets the skipped unknown 0 and a form through that column is arbitrary, with a
    kept-block variance that is too small. qf / cov test the whole form, not only the kept flags."""

    def __init__(self, S, tol=PIVOT_TOL):
        n = len(S)
        self.n = n
        d = [math.sqrt(S[i][i]) if S[i][i] > 0.0 else 0.0 for i in range(n)]
        self.d = d
        L = [[0.0] * n for _ in range(n)]
        kept = [False] * n
        for j in range(n):
            if d[j] == 0.0:
                continue
            Lj = L[j]
            # the partial row of j (L_P^-1 S_Pj over the kept columns before it) stays for the null vectors
            s = S[j][j] / (d[j] * d[j]) - _dot(Lj[:j], Lj[:j])
            if s <= tol:
                continue
            r = math.sqrt(s)
            Lj[j] = r
            kept[j] = True
            dj = d[j]
            pre = Lj[:j]
            for i in range(j + 1, n):
                if d[i] == 0.0:
                    continue
                Li = L[i]
                Li[j] = (S[i][j] / (d[i] * dj) - _dot(Li[:j], pre)) / r
        self.L = L
        self.kept = kept
        self.rank = sum(kept)
        self.logdet = sum(2.0 * math.log(L[j][j]) + 2.0 * math.log(d[j]) for j in range(n) if kept[j])
        self._inv = None
        self._ident = None

    def _fwd(self, b):
        """y = L^-1 b over the kept rows (skipped rows 0); b scaled."""
        L, kept = self.L, self.kept
        y = [0.0] * self.n
        for i in range(self.n):
            if kept[i]:
                y[i] = (b[i] - _dot(L[i][:i], y[:i])) / L[i][i]
        return y

    def _bwd(self, y):
        """x = L^-T y over the kept rows."""
        L, kept, n = self.L, self.kept, self.n
        x = [0.0] * n
        for i in range(n - 1, -1, -1):
            if kept[i]:
                s = y[i]
                for k in range(i + 1, n):
                    if kept[k] and x[k] != 0.0:
                        s -= L[k][i] * x[k]
                x[i] = s / L[i][i]
        return x

    def solve(self, b):
        """Basic solution of S x = b (skipped unknowns 0)."""
        d, kept = self.d, self.kept
        bs = [b[i] / d[i] if kept[i] else 0.0 for i in range(self.n)]
        xs = self._bwd(self._fwd(bs))
        return [xs[i] / d[i] if kept[i] else 0.0 for i in range(self.n)]

    def inverse(self):
        """The inverse of the kept block (dense n x n, 0 outside it), computed once."""
        if self._inv is None:
            n, L, kept, d = self.n, self.L, self.kept, self.d
            idx = [i for i in range(n) if kept[i]]
            m = len(idx)
            Lk = [[L[idx[a]][idx[b]] for b in range(m)] for a in range(m)]
            M = [[0.0] * m for _ in range(m)]
            for j in range(m):
                M[j][j] = 1.0 / Lk[j][j]
                for i in range(j + 1, m):
                    M[i][j] = -_dot(Lk[i][j:i], [M[k][j] for k in range(j, i)]) / Lk[i][i]
            cols = [[M[k][i] for k in range(m)] for i in range(m)]
            C = [[0.0] * n for _ in range(n)]
            for a in range(m):
                ia = idx[a]
                ca = cols[a]
                for b in range(a, m):
                    ib = idx[b]
                    v = _dot(ca[b:], cols[b][b:]) / (d[ia] * d[ib])
                    C[ia][ib] = v
                    C[ib][ia] = v
            self._inv = C
        return self._inv

    def qf(self, u):
        """u^T S+ u for u a dict {index: coef}; inf when u has weight on a skipped or empty column."""
        items = [(j, a) for j, a in u.items() if a != 0.0]
        if not self._est_items(items):
            return float('inf')
        C = self.inverse()
        s = 0.0
        for j, a in items:
            Cj = C[j]
            s += a * sum(b * Cj[k] for k, b in items)
        return max(s, 0.0)

    def cov(self, us):
        """Covariance matrix of the linear forms us (list of index dicts); a form touching a skipped
        column gets inf on the diagonal and 0 elsewhere."""
        C = self.inverse()
        items = [[(j, a) for j, a in u.items() if a != 0.0] for u in us]
        bad = [not self._est_items(it) for it in items]
        out = []
        for p, ip in enumerate(items):
            row = []
            for q, iq in enumerate(items):
                if bad[p] or bad[q]:
                    row.append(float('inf') if p == q else 0.0)
                    continue
                s = 0.0
                for j, a in ip:
                    Cj = C[j]
                    s += a * sum(b * Cj[k] for k, b in iq)
                row.append(s)
            out.append(row)
        return out

    def _est_items(self, items):
        """True when the form [(j, a)] is estimable: no skipped or empty column, and the null-space part
        of its scaled coefficients (a / d_j, the unknowns' scaling of S) at most NULL_TOL of their norm."""
        if any(not self.kept[j] for j, _ in items):
            return False
        if self.rank == self.n or not items:
            return True
        self.ident()
        us = [(j, a / self.d[j]) for j, a in items]
        nu = math.sqrt(sum(a * a for _, a in us))
        if nu == 0.0:
            return True
        null = 0.0
        for b in self._null:
            p = sum(a * b[j] for j, a in us)
            null += p * p
        return math.sqrt(null) <= NULL_TOL * nu

    def estimable(self, u):
        """True when the linear form u {index: coef} is estimable (see _est_items)."""
        return self._est_items([(j, a) for j, a in u.items() if a != 0.0])

    def ident(self):
        """Per column: True when its unit vector lies in the row space (the null-space part of its
        unit vector at most NULL_TOL), as wls."""
        if self._ident is None:
            n, L, kept = self.n, self.L, self.kept
            basis = []
            for f in range(n):
                if kept[f]:
                    continue
                v = [0.0] * n
                v[f] = 1.0
                if self.d[f] != 0.0:
                    w = [L[f][i] if (i < f and kept[i]) else 0.0 for i in range(n)]
                    z = self._bwd(w)
                    for i in range(f):
                        if kept[i]:
                            v[i] = -z[i]
                for _ in range(2):
                    for u in basis:
                        dd = _dot(u, v)
                        v = [p - dd * q for p, q in zip(v, u)]
                nv = math.sqrt(_dot(v, v))
                if nv > 0.0:
                    basis.append([t / nv for t in v])
            self._null = basis
            self._ident = [sum(u[k] * u[k] for u in basis) <= NULL_TOL * NULL_TOL for k in range(n)]
        return self._ident


class Gls(object):
    """GLS normal equations with local (per-group) unknowns eliminated by Schur complement: the rows of
    one step (one covariance block) touch global unknowns and the local unknowns of one group. add_step,
    add_prior (an anchor), solve()."""

    def __init__(self, n, groups):
        self.n = n
        self.F = [[0.0] * n for _ in range(n)]
        self.b = [0.0] * n
        self.g = {gid: {'m': m, 'F': [[0.0] * m for _ in range(m)], 'G': {}, 'b': [0.0] * m}
                  for gid, m in groups.items()}
        self.yy = 0.0
        self.ldv = 0.0
        self.nrow = 0

    def add_step(self, rows, cov, gid=None):
        """rows: [(global [(j, a)], local [(k, a)], y)]; cov: the rows' covariance (list of lists)."""
        Ci, ld = inv_small(cov)
        self.ldv += ld
        self.nrow += len(rows)
        F, b = self.F, self.b
        grp = self.g[gid] if gid is not None else None
        for i, (gi, li, yi) in enumerate(rows):
            Cr = Ci[i]
            for k, (gk, lk, yk) in enumerate(rows):
                c = Cr[k]
                if c == 0.0:
                    continue
                for j, a in gi:
                    ca = c * a
                    Fj = F[j]
                    for j2, a2 in gk:
                        Fj[j2] += ca * a2
                    if lk:
                        Gj = grp['G'].get(j)
                        if Gj is None:
                            Gj = grp['G'][j] = [0.0] * grp['m']
                        for k2, a2 in lk:
                            Gj[k2] += ca * a2
                    b[j] += ca * yk
                for k1, a in li:
                    ca = c * a
                    Fl = grp['F'][k1]
                    for k2, a2 in lk:
                        Fl[k2] += ca * a2
                    grp['b'][k1] += ca * yk
                self.yy += c * yi * yk

    def add_prior(self, j, value, sigma):
        """An observation of global unknown j: value with standard deviation sigma."""
        w = 1.0 / (sigma * sigma)
        self.F[j][j] += w
        self.b[j] += w * value
        self.yy += w * value * value
        self.nrow += 1

    def solve(self):
        S = [r[:] for r in self.F]
        rhs = self.b[:]
        ldl = 0.0
        for gid, g in self.g.items():
            Ci, ld = inv_small(g['F'])
            g['Ci'] = Ci
            ldl += ld
            T = sorted(g['G'])
            g['T'] = T
            W = {j: matvec(Ci, g['G'][j]) for j in T}
            g['W'] = W
            wb = matvec(Ci, g['b'])
            g['wb'] = wb
            for j in T:
                rhs[j] -= _dot(g['G'][j], wb)
                Sj = S[j]
                Wj = W[j]
                for j2 in T:
                    Sj[j2] -= _dot(g['G'][j2], Wj)
        for j in range(self.n):                 # a column the local unknowns absorb (rounding left over)
            if S[j][j] <= SCHUR_TOL * self.F[j][j]:
                S[j][j] = 0.0
        ch = Chol(S)
        x = ch.solve(rhs)
        sol = Sol8()
        sol.ch, sol.x, sol.gls = ch, x, self
        sol.xl = {}
        bx = _dot(self.b, x)
        for gid, g in self.g.items():
            xl = [g['wb'][k] - sum(g['W'][j][k] * x[j] for j in g['T']) for k in range(g['m'])]
            sol.xl[gid] = xl
            bx += _dot(g['b'], xl)
        sol.chi2 = max(self.yy - bx, 0.0)
        sol.rank = ch.rank + sum(g['m'] for g in self.g.values())
        sol.dof = self.nrow - sol.rank
        sol.logdetF = ldl + ch.logdet
        sol.ldv = self.ldv
        return sol


class Sol8(object):
    """A Gls solution: x (globals), xl {gid: locals}, chi2, rank, dof, logdetF, ldv, ch (Chol)."""

    def var(self, gcoef, gid=None, lcoef=None):
        """Variance of sum gcoef[j] x[j] + sum lcoef[k] xl[gid][k] (index dicts)."""
        u = dict(gcoef)
        v = 0.0
        if lcoef:
            g = self.gls.g[gid]
            a = [0.0] * g['m']
            for k, c in lcoef.items():
                a[k] += c
            w = matvec(g['Ci'], a)
            v = _dot(a, w)
            for j in g['T']:
                u[j] = u.get(j, 0.0) - _dot(g['G'][j], w)
        return v + self.ch.qf(u)

    def value(self, gcoef, gid=None, lcoef=None):
        s = sum(a * self.x[j] for j, a in gcoef.items())
        if lcoef:
            s += sum(a * self.xl[gid][k] for k, a in lcoef.items())
        return s


# --- run file (revision 8) ----------------------------------------------------------------------

def coverage_role(ohm):
    """The coverage role of a part by its nominal value (within a factor 2): '0R1', '1R', '10R', '1M',
    '10M' (OWN_CAL_DESIGN R8b.2 item 2, D30), else None."""
    for name, v in (('0R1', 0.1), ('1R', 1.0), ('10R', 10.0), ('1M', 1e6), ('10M', 1e7)):
        if abs(math.log10(ohm / v)) < 0.3:
            return name
    return None


def noise_term(s2_ref, a_ref):
    """b = sigma_ref^2 / (64 A_ref^2) (R8c.4 item 2)."""
    return s2_ref / (64.0 * a_ref * a_ref)


def window_var(w):
    """Relative error variance of one window's ln Z (both components): the fit_frequency formula on
    the raw OCAL_RAW noise powers, max(s2, 1/12) / (64 N A^2) summed over V and I."""
    return (max(w['s2v'], FLOOR_S2) / (64.0 * w['n'] * w['a_v'] ** 2)
            + max(w['s2i'], FLOOR_S2) / (64.0 * w['n'] * w['a_i'] ** 2))


def window_y(w, ref_term=True):
    """(y_mag, y_pha) of a window: ln |Z_nom| with the reference term removed (+ ln(1 + b) with I the
    reference, + ln(1 - b) with V, R8c.4), and arg Z_nom. ref_term False: ln |Z_nom| as read (the
    f-off-ref control only)."""
    z = complex(w['znom_re'], w['znom_im'])
    ym = math.log(abs(z))
    if ref_term:
        b = noise_term(w['s2i'], w['a_i']) if w['ref_i'] else noise_term(w['s2v'], w['a_v'])
        if math.isfinite(b) and b <= REF_B_MAX:          # the firmware's rule (PROTOCOL.md 16.1)
            ym += math.log1p(b) if w['ref_i'] else math.log1p(-b)
    return ym, math.atan2(z.imag, z.real)


class Lock8(object):
    """One lock: its windows' means. Fields fi, bias, part, kind, c8, c5, c6, pair (part, c8), step,
    sweep, epoch, dir, drive, round, lock, w (windows), av, ai, y {'mag', 'pha'}, var (formula, before
    kappa^2), wy {'mag': [...], 'pha': [...]}, wvar [...], wins (the window dicts)."""

    def key(self, bias_split=False):
        k = (self.part, self.c8, self.c5, self.c6)
        return k + (self.bias,) if bias_split else k


W_FIELDS = ('fi', 'bias', 'part', 'kind', 'c5', 'c6', 'c8', 'lock', 'step', 'sweep', 'epoch', 'dir', 'drive',
            'znom_re', 'znom_im', 'a_v', 'a_i', 's2v', 's2i', 'n', 'class', 'ref_i', 'flags')


class Run8(object):
    """A parsed revision-8 RUNFILE: parts, locks, terms (short / open windows), autos, fis (with single
    locks), remeasured, active (record bytes or None), caps, meta, sections."""


def parse_run8(run, ref_term=True):
    """Validate a revision-8 RUNFILE (format "ocal8", the module docstring) and build Run8 (ref_term:
    window_y's)."""
    r8 = Run8()
    parts = {}
    for name, p in run.get('parts', {}).items():
        kind = p.get('kind')
        if kind not in PART_KINDS or name in ('short', 'open') or not name:
            raise ValueError('part %r: kind %r (one of %s), name not short / open' % (name, kind, PART_KINDS))
        v = float(p['value'])
        if not (math.isfinite(v) and v > 0):
            raise ValueError('part %r: value > 0' % name)
        d = {'kind': kind, 'value': v, 'uncertainty': float(p.get('uncertainty', 0.0)), 'sum_of': p.get('sum_of')}
        if kind == 'anchor' and not (math.isfinite(d['uncertainty']) and d['uncertainty'] > 0):
            raise ValueError('anchor %r: uncertainty > 0' % name)
        parts[name] = d
    for name, d in parts.items():
        if d['kind'] == 'sum':
            so = d['sum_of']
            if not (isinstance(so, list) and len(so) == 2
                    and all(s in parts and parts[s]['kind'] in ('anchor', 'coverage') for s in so)):
                raise ValueError('sum %r: sum_of two single parts' % name)
    r8.parts = parts
    locks = {}
    terms = []
    for w in run.get('windows', []):
        try:
            if w.get('kind') == 'terminal':
                t = {'fi': int(w['fi']), 'target': w['part'], 'c5': int(w['c5']), 'c6': int(w['c6']), 'c8': int(w['c8']),
                     'z': complex(float(w['znom_re']), float(w['znom_im'])), 'a_v': float(w['a_v']),
                     'a_i': float(w['a_i']), 's2v': float(w['s2v']), 's2i': float(w['s2i']), 'n': int(w['n']),
                     'ref_i': int(w['ref_i']), 'ins': int(w.get('insertion', 0))}
                if t['target'] not in ('short', 'open') or not all(math.isfinite(v) for v in
                                                                    (t['z'].real, t['z'].imag, t['a_v'], t['a_i'])):
                    raise ValueError('terminal window: target short / open, finite values')
                if t['target'] == 'open' and t['z'] == 0:
                    raise ValueError('open window with Z_nom 0')
                terms.append(t)
                continue
            for f in W_FIELDS:
                if f not in w:
                    raise KeyError(f)
            fi, bias, c5, c6, c8 = int(w['fi']), int(w['bias']), int(w['c5']), int(w['c6']), int(w['c8'])
            vals = (float(w['znom_re']), float(w['znom_im']), float(w['a_v']), float(w['a_i']), float(w['s2v']),
                    float(w['s2i']))
        except (KeyError, TypeError, ValueError) as e:
            raise ValueError('window %r: %s' % (w, e))
        if not (0 <= fi <= 5 and bias in (0, 1) and 0 <= c5 <= 7 and 0 <= c6 <= 7 and 0 <= c8 <= 3):
            raise ValueError('window %r: fi 0..5, bias 0 / 1, c5 / c6 0..7, c8 0..3' % (w,))
        if w['part'] not in parts or w['kind'] not in STAGE1_KINDS + OTHER_KINDS:
            raise ValueError('window %r: unknown part or kind' % (w,))
        if not all(math.isfinite(v) for v in vals) or vals[2] <= 0 or vals[3] <= 0 or vals[4] < 0 or vals[5] < 0 \
                or complex(vals[0], vals[1]) == 0 or int(w['n']) < 1:
            raise ValueError('window %r: finite values, amplitudes > 0, variances >= 0, Z_nom != 0, N >= 1' % (w,))
        if int(w['class']) & 1 != 1 or int(w['flags']) != 0:
            raise ValueError('window %r: a RUNFILE window has class 1 and flags 0' % (w,))
        lid = int(w['lock'])
        lk = locks.get(lid)
        sig = (fi, bias, w['part'], w['kind'], c8, c5, c6, int(w['step']), int(w['sweep']), int(w['epoch']),
               w['dir'], float(w['drive']), int(w.get('round', 0)))
        if lk is None:
            lk = locks[lid] = Lock8()
            (lk.fi, lk.bias, lk.part, lk.kind, lk.c8, lk.c5, lk.c6, lk.step, lk.sweep, lk.epoch, lk.dir, lk.drive,
             lk.round) = sig
            lk.lock = lid
            lk.pair = (lk.part, lk.c8)
            lk.wins = []
            lk.sig = sig
        elif lk.sig != sig:
            raise ValueError('lock %d: its windows differ in %r / %r' % (lid, lk.sig, sig))
        lk.wins.append({k: w[k] for k in W_FIELDS})
    out = []
    for lid in sorted(locks):
        lk = locks[lid]
        ys = [window_y(w, ref_term) for w in lk.wins]
        vs = [window_var(w) for w in lk.wins]
        n = len(ys)
        lk.w = n
        lk.wy = {'mag': [y[0] for y in ys], 'pha': [y[1] for y in ys]}
        lk.y = {'mag': sum(lk.wy['mag']) / n, 'pha': sum(lk.wy['pha']) / n}
        lk.wvar = vs
        lk.var = sum(vs) / (n * n)
        lk.av = sum(w['a_v'] for w in lk.wins) / n
        lk.ai = sum(w['a_i'] for w in lk.wins) / n
        out.append(lk)
    steps = {}
    for lk in out:
        steps.setdefault((lk.fi, lk.bias, lk.step), set()).add(lk.pair)
    for k, v in steps.items():
        if len(v) != 1:
            raise ValueError('step %r holds locks of several pairs %r (one OCAL_LEVEL epoch per pair)' % (k, sorted(v)))
    r8.locks = out
    r8.terms = terms
    r8.autos = {}
    for a in run.get('autos', []):
        r8.autos[(a['part'], int(a['fi']), int(a['bias']))] = a
    r8.fis = sorted({l.fi for l in out if l.kind in STAGE1_KINDS})
    r8.remeasured = set(int(f) for f in run.get('remeasured', []))
    hx = run.get('active_record')
    r8.active = bytes.fromhex(hx) if hx else None
    r8.caps = run.get('collector', {}).get('capabilities')
    r8.meta = run.get('meta')
    r8.sections = run.get('sections', {})
    return r8


# --- designs ------------------------------------------------------------------------------------

def basis8(a):
    """[(node k, weight)] of the piecewise linear table in s = 1000 / a (R8b.6 item 3; an amplitude
    beyond an end node takes that node)."""
    s = 1000.0 / a
    if s <= S_NODE[0]:
        return [(0, 1.0)]
    if s >= S_NODE[-1]:
        return [(NK - 1, 1.0)]
    j = bisect.bisect_right(S_NODE, s) - 1
    t = (s - S_NODE[j]) / (S_NODE[j + 1] - S_NODE[j])
    return [(j, 1.0 - t), (j + 1, t)]


def dvec(ch, code, a, coef=1.0):
    """{('d', ch, code, k): coef w_k} of the table value d[ch][code](a); the gauge node left out."""
    return {('d', ch, code, k): coef * w for k, w in basis8(a) if k != GAUGE8 and w != 0.0}


class Design(object):
    """The rows of one fit. mode 'free' (stage 1: a constant per (pair, cell[, bias]) local to the pair),
    'struct' (x[part] - ln zeta - ln nu, all global) or 'point' (the variance components' model: a
    constant per (pair, drive, cell[, bias]), no table). Options: bias_split (constants per bias),
    c8dev ((ch, code, ref_c8): per-c8 deviation tables of that code-channel, G3), cross (the terms
    x[c6] s_V and y[c5] s_I, R8a.1 item 6), nu_gauge (struct). steps: per step [(gl {key: a}, lo
    {key: a}, lock, gid)]."""

    def __init__(self, locks, mode='free', bias_split=False, c8dev=None, cross=False, nu_gauge=None):
        self.mode, self.locks = mode, list(locks)
        self.keys = {}
        self.lkeys = {}
        steps = {}
        for lk in self.locks:
            if mode == 'point':
                # [R3 fix] the pure-error model of the variance components: a free mean per (pair, drive,
                # cell), shared by that point's repeats over the sweeps; no table, so no form error of the
                # tables can enter the step sigmas (a table term at a step's amplitudes is constant per
                # (step, c6) and (step, c5), the shape of s_c6 / s_c5, and REML on the table model takes it)
                gid = (lk.pair, lk.drive)
                lm = self.lkeys.setdefault(gid, {})
                key = lk.key(bias_split)
                if key not in lm:
                    lm[key] = len(lm)
                steps.setdefault((lk.fi, lk.bias, lk.step), []).append(({}, {key: 1.0}, lk, gid))
                continue
            gl = dvec('V', lk.c5, lk.av, 1.0)
            for key, a in dvec('I', lk.c6, lk.ai, -1.0).items():
                gl[key] = gl.get(key, 0.0) + a
            if c8dev is not None:
                ch, code, ref = c8dev
                if lk.c8 != ref and ((ch == 'V' and lk.c5 == code) or (ch == 'I' and lk.c6 == code)):
                    a0 = lk.av if ch == 'V' else lk.ai
                    for key, a in dvec(ch, code, a0, 1.0 if ch == 'V' else -1.0).items():
                        gl[('e', ch, code, lk.c8, key[3])] = a
            if cross:
                gl[('xv', lk.c6)] = 1000.0 / lk.av
                gl[('xi', lk.c5)] = 1000.0 / lk.ai
            lo = {}
            gid = None
            if mode == 'free':
                gid = lk.pair
                lo[lk.key(bias_split)] = 1.0
            else:
                gl[('x', lk.part)] = 1.0
                gl[('z', lk.c8, lk.c6)] = -1.0
                if lk.c5 != nu_gauge:
                    gl[('n', lk.c5)] = -1.0
            for key in gl:
                if key not in self.keys:
                    self.keys[key] = len(self.keys)
            if gid is not None:
                lm = self.lkeys.setdefault(gid, {})
                for key in lo:
                    if key not in lm:
                        lm[key] = len(lm)
            steps.setdefault((lk.fi, lk.bias, lk.step), []).append((gl, lo, lk, gid))
        self.steps = [steps[k] for k in sorted(steps)]

    def fit(self, comp, sig, kappa2, priors=(), var_scale=None):
        """Solve with the step covariance s_com^2 + s_c6^2 [c6] + s_c5^2 [c5] + kappa2 var x scale;
        priors: [(key, value, sigma)]; var_scale(lock) -> factor of the lock's window variance."""
        sc, s6, s5 = sig
        g = Gls(len(self.keys), {gid: len(m) for gid, m in self.lkeys.items()})
        K = self.keys
        for st in self.steps:
            rows, cov = [], []
            for i, (gl, lo, lk, gid) in enumerate(st):
                lm = self.lkeys.get(gid, {})
                rows.append(([(K[k], a) for k, a in gl.items()], [(lm[k], a) for k, a in lo.items()], lk.y[comp]))
                r = []
                for j, (gl2, lo2, lk2, gid2) in enumerate(st):
                    c = sc * sc + (s6 * s6 if lk.c6 == lk2.c6 else 0.0) + (s5 * s5 if lk.c5 == lk2.c5 else 0.0)
                    if i == j:
                        c += kappa2 * lk.var * (var_scale(lk) if var_scale else 1.0)
                    r.append(c)
                cov.append(r)
            g.add_step(rows, cov, st[0][3])
        for key, value, sigma in priors:
            if key in K:
                g.add_prior(K[key], value, sigma)
        sol = g.solve()
        sol.design = self
        sol.comp = comp
        sol.sig, sol.kappa2 = sig, kappa2
        sol.var_scale = var_scale
        return sol

    def gvec(self, d):
        """A key dict as an index dict; None when a key with a non-zero coefficient has no column."""
        out = {}
        for k, a in d.items():
            if a == 0.0:
                continue
            j = self.keys.get(k)
            if j is None:
                return None
            out[j] = out.get(j, 0.0) + a
        return out


def sol_var(sol, d):
    """Variance of a key-dict linear form under sol (inf when not estimable)."""
    g = sol.design.gvec(d)
    return float('inf') if g is None else sol.var(g)


def sol_val(sol, d):
    g = sol.design.gvec(d)
    return float('nan') if g is None else sol.value(g)


def _est(sol, key):
    """(value, SE, identified) of one global unknown by key."""
    j = sol.design.keys.get(key)
    if j is None or not sol.ch.kept[j] or not sol.ch.ident()[j]:
        return 0.0, float('inf'), False
    return sol.x[j], math.sqrt(sol.ch.qf({j: 1.0})), True


def node_est(sol, ch, code, k):
    """(value, SE, identified) of node k of the table (ch, code); the gauge node (0, 0, True)."""
    if k == GAUGE8:
        return 0.0, 0.0, True
    return _est(sol, ('d', ch, code, k))


def lock_resid(sol, comp):
    """[(lock, residual, studentized z)] of a fit: z = residual / sqrt(V_ii - x_i F^-1 x_i); z None for
    a lock of leverage 1 (its residual variance below LEV_TOL of its own, or a lock touching an unknown
    the fit cannot estimate)."""
    d = sol.design
    out = []
    sc, s6, s5 = sol.sig
    for st in d.steps:
        for gl, lo, lk, gid in st:
            g = d.gvec(gl)
            lm = d.lkeys.get(gid, {})
            lc = {lm[k]: a for k, a in lo.items()}
            r = lk.y[comp] - sol.value(g, gid, lc)
            vii = sc * sc + s6 * s6 + s5 * s5 + sol.kappa2 * lk.var * (sol.var_scale(lk) if sol.var_scale else 1.0)
            vr = vii - sol.var(g, gid, lc)
            out.append((lk, r, r / math.sqrt(vr) if math.isfinite(vr) and vr > LEV_TOL * vii else None))
    return out


def constants(sol):
    """{cell key: (value, variance)} of the constants of a free fit."""
    out = {}
    for gid, lm in sol.design.lkeys.items():
        for key, k in lm.items():
            out[key] = (sol.xl[gid][k], sol.var({}, gid, {k: 1.0}))
    return out


# --- variance components (REML) -------------------------------------------------------------------

def within_kappa2(locks, comp):
    """kappa^2: the pooled within-lock spread of the windows over the window formula (sum over locks of
    sum_k (y_k - mean)^2 / mean var_w, over sum (w - 1)); 1 with no lock of 2 or more windows."""
    num = den = 0.0
    for lk in locks:
        if lk.w < 2:
            continue
        ys = lk.wy[comp]
        m = sum(ys) / lk.w
        vbar = sum(lk.wvar) / lk.w
        num += sum((y - m) ** 2 for y in ys) / vbar
        den += lk.w - 1
    return num / den if den > 0 else 1.0


def reml(design, comp, kappa2, max_evals=NM_EVALS):
    """REML estimates (s_com, s_c6, s_c5): Nelder-Mead on their logarithms over -2 log L = log det V
    + log det F + r^T V^-1 r (constant left out). Returns (sig, -2 log L, evaluations)."""
    lo, hi = math.log(SIG_LIMS[0]), math.log(SIG_LIMS[1])
    cache = {}

    def f(t):
        t = tuple(min(max(v, lo), hi) for v in t)
        if t not in cache:
            s = design.fit(comp, tuple(math.exp(v) for v in t), kappa2)
            cache[t] = s.ldv + s.logdetF + s.chi2
        return cache[t]
    x0 = [math.log(SIG_START)] * 3
    simplex = [x0] + [[x0[i] + (1.0 if i == j else 0.0) for i in range(3)] for j in range(3)]
    vals = [f(p) for p in simplex]
    while len(cache) < max_evals:
        order = sorted(range(4), key=lambda i: vals[i])
        simplex = [simplex[i] for i in order]
        vals = [vals[i] for i in order]
        if vals[-1] - vals[0] < 1e-3 and max(abs(simplex[i][k] - simplex[0][k])
                                             for i in range(1, 4) for k in range(3)) < 0.02:
            break
        cen = [sum(simplex[i][k] for i in range(3)) / 3.0 for k in range(3)]
        xr = [cen[k] + (cen[k] - simplex[3][k]) for k in range(3)]
        fr = f(xr)
        if fr < vals[0]:
            xe = [cen[k] + 2.0 * (cen[k] - simplex[3][k]) for k in range(3)]
            fe = f(xe)
            simplex[3], vals[3] = (xe, fe) if fe < fr else (xr, fr)
        elif fr < vals[2]:
            simplex[3], vals[3] = xr, fr
        else:
            xc = [cen[k] + 0.5 * (simplex[3][k] - cen[k]) for k in range(3)]
            fc = f(xc)
            if fc < vals[3]:
                simplex[3], vals[3] = xc, fc
            else:
                for i in range(1, 4):
                    simplex[i] = [simplex[0][k] + 0.5 * (simplex[i][k] - simplex[0][k]) for k in range(3)]
                    vals[i] = f(simplex[i])
    i = min(range(4), key=lambda i: vals[i])
    t = tuple(min(max(v, lo), hi) for v in simplex[i])
    return tuple(math.exp(v) for v in t), vals[i], len(cache)


# --- extents, noise, coverage -------------------------------------------------------------------

def extents(locks):
    """{(ch, code): [lowest, highest]} of the lock amplitudes."""
    ext = {}
    for lk in locks:
        for key, a in ((('V', lk.c5), lk.av), (('I', lk.c6), lk.ai)):
            e = ext.get(key)
            if e is None:
                ext[key] = [a, a]
            else:
                e[0] = min(e[0], a)
                e[1] = max(e[1], a)
    return ext


def noise_floors(locks):
    """{(ch, code): n0} from s2 = n0 + h A^2 per code (least squares over the windows, R8b.1), n0 at
    least the quantiser floor 1/12; a code read at one amplitude only takes its mean s2."""
    acc = {}
    for lk in locks:
        for w in lk.wins:
            acc.setdefault(('V', lk.c5), []).append((w['a_v'] ** 2, w['s2v']))
            acc.setdefault(('I', lk.c6), []).append((w['a_i'] ** 2, w['s2i']))
    out = {}
    for key, pts in acc.items():
        n = len(pts)
        mx = sum(p[0] for p in pts) / n
        my = sum(p[1] for p in pts) / n
        sxx = sum((p[0] - mx) ** 2 for p in pts)
        n0 = my - (sum((p[0] - mx) * (p[1] - my) for p in pts) / sxx) * mx if sxx > 0 else my
        out[key] = max(n0, FLOOR_S2)
    return out


def needed_range(key, n0):
    """(low, high) amplitude a reading of code key can have (R8b.1, R8c.6 item 3; V0's top R8b.1 item 3)."""
    ch, c = key
    lo = NEED_K * math.sqrt(n0.get(key, N0_ASSUMED[key])) if c == 7 else NEED_MID
    hi = NEED_TOP_V0 if key == ('V', 0) else NEED_TOP
    return lo, hi


def listed_shortfall(r8, fi, n0):
    """The listed V6 / V7 shortfall of R8c.1 item 2 at fi: {('V', 6): (low, top), ('V', 7): (low, top),
    'v0_1r': V0} with top = V0 of the 1 ohm part (its autoranged record, A_V / (level x 2^c5)) x 0.05 V x
    2^c5; {} without a 1 ohm part or its record."""
    one = [n for n, p in r8.parts.items() if p['kind'] == 'coverage' and coverage_role(p['value']) == '1R']
    if not one:
        return {}
    a = r8.autos.get((one[0], fi, 0))
    if a is None:
        return {}
    v0 = a['a_v'] / (a['level'] * 2 ** a['c5'])
    return {('V', 6): (NEED_MID, v0 * LIST_DRIVE * 64.0),
            ('V', 7): (NEED_K * math.sqrt(n0.get(('V', 7), N0_ASSUMED[('V', 7)])), v0 * LIST_DRIVE * 128.0),
            'v0_1r': v0}


def coverage(ext0, ext1, n0, listed):
    """G10 per code-channel: {(ch, code): {'state': 'covered' | 'listed' | 'short' | 'unread', 'need',
    'ext0', 'ext1', 'why'}} for bias 0 (ext0) and bias 0.5 V (ext1) (R8c.1 item 4)."""
    out = {}
    for ch in 'VI':
        for c in range(8):
            key = (ch, c)
            lo, hi = needed_range(key, n0)
            state = 'covered'
            why = []
            for name, e in (('bias 0', ext0.get(key)), ('bias 0.5 V', ext1.get(key))):
                if e is None:
                    state = 'unread'
                    why.append('%s: not read' % name)
                    continue
                if e[1] < hi * (1.0 - TOP_TOL):
                    state = 'short'
                    why.append('%s: top %.2f below %.2f' % (name, e[1], hi))
                if e[0] > lo:
                    lim = listed.get(key)
                    if lim is not None and e[0] <= lim[1] * (1.0 + LIST_TOL):
                        if state == 'covered':
                            state = 'listed'
                        why.append('%s: %.2f .. %.2f listed (no 0.1 ohm part)' % (name, lo, e[0]))
                    else:
                        state = 'short'
                        why.append('%s: lowest %.2f above %.2f' % (name, e[0], lo))
            out[key] = {'state': state, 'need': [lo, hi], 'ext0': ext0.get(key), 'ext1': ext1.get(key), 'why': why}
    return out


# --- gate helpers -------------------------------------------------------------------------------

def qcells(locks, ext):
    """Band cells (c5, c6) of the locks with the square of Q_level / Q_lin: {cell: (vl, vh, il, ih)}
    (crit8b q1.py)."""
    out = {}
    for (c5, c6) in sorted({(lk.c5, lk.c6) for lk in locks}):
        ev, ei = ext.get(('V', c5)), ext.get(('I', c6))
        if ev is None or ei is None or ev[1] < QBAND[0] or ei[1] < QBAND[0]:
            continue
        vl, vh = max(QBAND[0], ev[0]), min(QBAND[1], ev[1])
        il, ih = max(QBAND[0], ei[0]), min(QBAND[1], ei[1])
        if vh <= vl * 1.05 or ih <= il * 1.05:
            continue
        out[(c5, c6)] = (vl, vh, il, ih)
    return out


def cellvec(c5, c6, av, ai):
    """Key dict of d_V(av) - d_I(ai)."""
    v = dvec('V', c5, av, 1.0)
    for k, a in dvec('I', c6, ai, -1.0).items():
        v[k] = v.get(k, 0.0) + a
    return v


def _sub(a, b):
    out = dict(a)
    for k, v in b.items():
        out[k] = out.get(k, 0.0) - v
    return out


def q_level(sol, cell, box):
    """Q_level of a cell: over 9 rays the SE of the change along the ray's segment in the square, worst
    ray (R8a.1 item 3)."""
    c5, c6 = cell
    vl, vh, il, ih = box
    worst = 0.0
    r0, r1 = vl / ih, vh / il
    for i in range(9):
        r = r0 * (r1 / r0) ** (i / 8.0)
        a0, a1 = max(il, vl / r), min(ih, vh / r)
        if a1 / a0 < 1.1:
            continue
        worst = max(worst, sol_var(sol, _sub(cellvec(c5, c6, r * a1, a1), cellvec(c5, c6, r * a0, a0))))
    return math.sqrt(worst)


def q_lin(sol, cell, box):
    """Q_lin of a cell: SE of the change from A_V low to high at A_I in the middle (R8a.1 item 3)."""
    c5, c6 = cell
    vl, vh, il, ih = box
    im = math.sqrt(il * ih)
    return math.sqrt(sol_var(sol, _sub(cellvec(c5, c6, vh, im), cellvec(c5, c6, vl, im))))


def contrasts(locks):
    """In-cell contrasts: per (pair, cell), consecutive locks by drive: [(lock a, lock b)]."""
    cells = {}
    for lk in locks:
        cells.setdefault(lk.key(), []).append(lk)
    out = []
    for key in sorted(cells):
        ls = sorted(cells[key], key=lambda l: (l.drive, l.lock))
        out += list(zip(ls[:-1], ls[1:]))
    return out


def lock_cov(locks, sig, kappa2):
    """Data covariance of locks (the step blocks), dense."""
    sc, s6, s5 = sig
    n = len(locks)
    C = [[0.0] * n for _ in range(n)]
    for i, a in enumerate(locks):
        for j, b in enumerate(locks):
            if (a.fi, a.bias, a.step) == (b.fi, b.bias, b.step):
                c = sc * sc + (s6 * s6 if a.c6 == b.c6 else 0.0) + (s5 * s5 if a.c5 == b.c5 else 0.0)
                if i == j:
                    c += kappa2 * a.var
                C[i][j] = c
    return C


def whiten(delta, cov):
    """z = L^-1 delta for cov = L L^T (Chol with skipping; skipped components left out)."""
    ch = Chol(cov)
    d = ch.d
    y = ch._fwd([delta[i] / d[i] if ch.kept[i] else 0.0 for i in range(len(delta))])
    return [y[i] for i in range(len(delta)) if ch.kept[i]]


def predicted_contrasts(sol, comp, pairs):
    """(z list, n, excluded) of the contrasts pairs [(a, b)] predicted by sol's tables: delta = (y_b -
    y_a) - the table difference, covariance = the data covariance + the tables' covariance, whitened.
    Contrasts touching a node sol cannot estimate are excluded (returned with their key dicts)."""
    keep, vecs, excl = [], [], []
    for a, b in pairs:
        v = _sub(cellvec(b.c5, b.c6, b.av, b.ai), cellvec(a.c5, a.c6, a.av, a.ai))
        g = sol.design.gvec(v)
        if g is None or not sol.ch.estimable(g):       # [R3 fix] the whole form, not only the kept flags
            excl.append((a, b, v))
            continue
        keep.append((a, b))
        vecs.append(g)
    if not keep:
        return [], 0, excl
    locks = sorted({l for p in keep for l in p}, key=lambda l: l.lock)
    li = {l: i for i, l in enumerate(locks)}
    D = lock_cov(locks, sol.sig, sol.kappa2)
    P = sol.ch.cov(vecs)
    m = len(keep)
    S = [[0.0] * m for _ in range(m)]
    delta = []
    for p, (a, b) in enumerate(keep):
        delta.append((b.y[comp] - a.y[comp]) - sol.value(vecs[p]))
        for q, (c, e) in enumerate(keep):
            S[p][q] = D[li[b]][li[e]] - D[li[b]][li[c]] - D[li[a]][li[e]] + D[li[a]][li[c]] + P[p][q]
    z = whiten(delta, S)
    return z, len(z), excl


def _rms(z):
    return math.sqrt(sum(v * v for v in z) / len(z)) if z else 0.0


def _zmax(z):
    return max([abs(v) for v in z] or [0.0])


# --- the fit of one frequency (revision 8) ------------------------------------------------------

class Freq8(object):
    """Result of one frequency: status ('written', 'written with cuts', 'pending', 'refused', 'not
    calibrated'), gates {name: {...}}, failing, reasons, remeasure [...], cuts [...], tables {comp:
    {(ch, code): [15 (value, se, identified)]}}, extents, factors (stage-2 Factors), block1 / block6
    (bytes when written, else None: carried or 0 by build_body8), info."""

    def __init__(self, fi):
        self.fi = fi
        self.status = 'not calibrated'
        self.gates = {}
        self.failing = []
        self.reasons = []
        self.remeasure = []
        self.cuts = []
        self.tables = {}
        self.extents = {}
        self.factors = None
        self.block1 = None
        self.block6 = None
        self.masks = (0, 0)
        self.excluded_c8 = 0
        self.bias_ok = False
        self.info = {}


# gate roles (R8c.5): 'fi' = the fi is refused when it still fails after the re-measurement; 'local' =
# D33 (a) cuts the failing part (cells, nodes, codes, c8 or bias); 'report' = printed only. S2 is the
# stage-2 rule of fit_frequency (RESID_K, the factor value bounds): without valid zeta nu no d.
GATE_ROLE = {'G1': 'fi', 'G1c8': 'local', 'G1b': 'fi', 'G2': 'fi', 'G3': 'fi', 'G4': 'local', 'G4b': 'local',
             'G5': 'local', 'G5s': 'local', 'G6': 'fi', 'G7': 'fi', 'G8': 'report', 'G9': 'local', 'G10': 'local',
             'G11': 'local', 'S2': 'fi'}
GATE_ORDER = ('G1', 'G1c8', 'G1b', 'G2', 'G3', 'G4', 'G4b', 'G5', 'G5s', 'G6', 'G7', 'G8', 'G9', 'G10', 'G11', 'S2')


def _anchor_rows(fi, parts, zs, yo, dzs):
    """{comp: [anchor dicts]} of the anchor parts by _anchors (coverage parts are never anchors, R8b.2
    item 2; sums are held out, D16)."""
    res = {n: (p['value'], p['uncertainty']) for n, p in parts.items() if p['kind'] == 'anchor'}
    anc = _anchors(fi, res, set(res), zs, yo, dzs)
    return {c: [dict(a) for a in anc[c]] for c in COMPS}


def _struct_fit(locks, comp, sig, kappa2, gauge, anchors, reject):
    """The structured fit with the anchor rule of _solve_comp (ANCHOR_K); returns (sol, anchors)."""
    d = Design(locks, 'struct', nu_gauge=gauge)
    while True:
        act = [a for a in anchors if not a['dropped']]
        sol = d.fit(comp, sig, kappa2, priors=[(('x', a['target']), a['value'], a['sigma']) for a in act])
        for a in act:
            j = d.keys.get(('x', a['target']))
            a['resid'] = (a['value'] - sol.x[j]) / a['sigma'] if j is not None else None
        if not reject or not act:
            return sol, anchors
        cand = [a for a in act if a['resid'] is not None]
        if not cand:
            return sol, anchors
        worst = max(cand, key=lambda a: abs(a['resid']))
        if abs(worst['resid']) <= ANCHOR_K:
            return sol, anchors
        worst['dropped'] = True


def correction(st, ft, comp, c8, c6, c5, av, ai, gauge, ext):
    """ln of the correction of a reading (component comp): ln zeta + ln nu - d_V + d_I, d only when both
    amplitudes lie in their codes' extents (the one rule, R8b.3 item 4). st: struct fit (zeta, nu),
    ft: free fit (the tables). nan when zeta or nu has no column."""
    v = sol_val(st, {('z', c8, c6): 1.0}) + (0.0 if c5 == gauge else sol_val(st, {('n', c5): 1.0}))
    ev, ei = ext.get(('V', c5)), ext.get(('I', c6))
    if ev and ei and ev[0] <= av <= ev[1] and ei[0] <= ai <= ei[1]:
        v += -sol_val(ft, dvec('V', c5, av)) + sol_val(ft, dvec('I', c6, ai))
    return v


def _g1b(L0, comp, sig, k2):
    """G1b (up against down) and G1's c8 variance from the same two fits."""
    up = [l for l in L0 if l.dir == 'up']
    dn = [l for l in L0 if l.dir == 'down']
    if not up or not dn:
        return {'pass': False, 'why': 'no up / down sweeps'}, {'c8': {}, 'pass': True}
    su = Design(up, 'free').fit(comp, sig, k2)
    sd = Design(dn, 'free').fit(comp, sig, k2)
    dk, vu, vd = [], [], []
    for key in sorted(set(su.design.keys) & set(sd.design.keys)):
        if key[0] != 'd':
            continue
        ju, jd = su.design.keys[key], sd.design.keys[key]
        if su.ch.kept[ju] and sd.ch.kept[jd] and su.ch.ident()[ju] and sd.ch.ident()[jd]:
            dk.append(su.x[ju] - sd.x[jd])
            vu.append({ju: 1.0})
            vd.append({jd: 1.0})
    m = len(dk)
    Cu, Cd = (su.ch.cov(vu), sd.ch.cov(vd)) if m else ([], [])
    Sd = [[Cu[i][j] + Cd[i][j] for j in range(m)] for i in range(m)]
    zn = [dk[i] / math.sqrt(Sd[i][i]) for i in range(m)]
    zw = whiten(dk, Sd) if m else []
    chi = sum(v * v for v in zw)
    cu, cd = constants(su), constants(sd)
    zc = []
    for key in sorted(set(cu) & set(cd)):
        vv = cu[key][1] + cd[key][1]
        if vv > 0 and math.isfinite(vv):
            zc.append((key, (cu[key][0] - cd[key][0]) / math.sqrt(vv)))
    g = {'nodes': m, 'chi2': chi, 'dof': len(zw), 'p': chi2_sf(chi, len(zw)), 'max_z_nodes': _zmax(zn),
         'z_s_nodes': z_sidak(m), 'cells': len(zc), 'max_z_cells': _zmax([z for _, z in zc]),
         'z_s_cells': z_sidak(len(zc)),
         'worst_cells': [{'pair': list(k[:2]), 'cell': list(k[2:4]), 'z': z}
                         for k, z in sorted(zc, key=lambda t: -abs(t[1]))[:5]]}
    g['pass'] = g['p'] >= ALPHA and g['max_z_nodes'] <= g['z_s_nodes'] and g['max_z_cells'] <= g['z_s_cells']
    allv = sum(z * z for _, z in zc) / len(zc) if zc else 0.0
    c8v = {}
    for c8 in range(4):
        zz = [z for k, z in zc if k[1] == c8]
        if zz and allv > 0:
            v = sum(z * z for z in zz) / len(zz)
            p = f_sf(v / (C8_VAR_K * allv), len(zz), len(zc))
            c8v[c8] = {'n': len(zz), 'var': v, 'fi_var': allv, 'p': p, 'excluded': p < ALPHA}
    return g, {'c8': c8v, 'pass': not any(v['excluded'] for v in c8v.values())}


def _g3(L0, comp, sig, k2, sol):
    """G3: per code-channel read on two or more c8, the F-test of per-c8 deviation tables; the gate
    passes when every p is at least the Sidak level over the code-channels tested."""
    tests = []
    for ch in 'VI':
        for c in range(8):
            c8s = sorted({l.c8 for l in L0 if (l.c5 if ch == 'V' else l.c6) == c})
            if len(c8s) < 2:
                continue
            se = Design(L0, 'free', c8dev=(ch, c, c8s[0])).fit(comp, sig, k2)
            q = se.rank - sol.rank
            if q <= 0 or se.dof <= 0:
                continue
            fs = ((sol.chi2 - se.chi2) / q) / (se.chi2 / se.dof) if se.chi2 > 0 else float('inf')
            tests.append({'code': '%s%d' % (ch, c), 'c8': c8s, 'q': q, 'F': fs, 'p': f_sf(fs, q, se.dof)})
    thr = -math.expm1(math.log1p(-ALPHA) / len(tests)) if tests else ALPHA
    return {'tests': tests, 'p_min': min([t['p'] for t in tests] or [1.0]), 'p_sidak': thr,
            'pass': all(t['p'] >= thr for t in tests)}


def _g5(L0, pairs, comp, sig, k2):
    """G5 leave one (part, c8) pair out: the held-out pair's in-cell contrasts predicted by the tables
    fitted without it, pooled (rms z, max z against z_S(n)); the nodes it alone determines go to G5s."""
    zall, per, single = [], [], set()
    for p in pairs:
        rest = [l for l in L0 if l.pair != p]
        mine = [l for l in L0 if l.pair == p]
        if not rest:
            continue
        sp = Design(rest, 'free').fit(comp, sig, k2)
        z, n, excl = predicted_contrasts(sp, comp, contrasts(mine))
        for _, _, v in excl:
            for key in v:
                if key[0] == 'd':
                    j = sp.design.keys.get(key)
                    if j is None or not sp.ch.kept[j] or not sp.ch.ident()[j]:
                        single.add((key, p))
        zall += z
        per.append({'pair': list(p), 'n': n, 'rms': _rms(z), 'max_z': _zmax(z), 'excluded': len(excl)})
    g = {'n': len(zall), 'rms': _rms(zall), 'max_z': _zmax(zall), 'z_s': z_sidak(len(zall)), 'pairs': per}
    g['pass'] = g['rms'] <= G5_RMS and g['max_z'] <= g['z_s']
    return g, single


def fit8_frequency(r8, fi):
    """The fit of one frequency: stage 1, stage 2, every gate, the outcome (Freq8)."""
    F = Freq8(fi)
    singles = [l for l in r8.locks if l.fi == fi and l.kind in STAGE1_KINDS]
    L0 = [l for l in singles if l.bias == 0]
    L1 = [l for l in singles if l.bias == 1]
    sums = [l for l in r8.locks if l.fi == fi and l.kind == 'sum' and l.bias == 0]
    caps = [l for l in r8.locks if l.fi == fi and l.kind == 'cap']
    terms = [t for t in r8.terms if t['fi'] == fi]
    if not L0:
        F.reasons.append('no single-part locks at this frequency: its id-1 and id-6 blocks are carried')
        return F
    G = F.gates
    ext0, ext1 = extents(L0), extents(L1)
    n0 = noise_floors(L0)
    ns = sorted(w['n'] for l in L0 for w in l.wins)
    nacq = ns[len(ns) // 2]
    count = {}
    for l in L0:
        count[l.c5] = count.get(l.c5, 0) + 1
    gauge = min(count, key=lambda c: (-count[c], c))
    pairs = sorted({l.pair for l in L0})
    A, base, sig, k2 = {}, {}, {}, {}
    single = set()
    for comp in COMPS:
        a = A[comp] = {}
        k2[comp] = within_kappa2(L0 + L1, comp)
        d0 = Design(L0, 'free')
        # [R3 fix] the sigmas by REML on the pure-error model (Design 'point'), not on the table model
        dp = Design(L0, 'point')
        sig[comp], m2ll, nev = reml(dp, comp, k2[comp])
        reml_dof = dp.fit(comp, sig[comp], k2[comp]).dof
        sol = base[comp] = d0.fit(comp, sig[comp], k2[comp])
        a.update(kappa2=k2[comp], sig=sig[comp], m2ll=m2ll, reml_evals=nev, dof=sol.dof, chi2=sol.chi2, rank=sol.rank)
        rz = [t for t in lock_resid(sol, comp) if t[2] is not None]
        zs2 = [z for _, _, z in rz]
        a['G2'] = {'chi2': sol.chi2, 'dof': sol.dof, 'p': chi2_sf(sol.chi2, sol.dof), 'max_z': _zmax(zs2),
                   'n': len(rz), 'z_s': z_sidak(len(rz)), 'leverage_1': len(d0.locks) - len(rz),
                   'worst': [{'pair': list(l.pair), 'cell': [l.c5, l.c6], 'a_v': l.av, 'a_i': l.ai, 'z': z}
                             for l, _, z in sorted(rz, key=lambda t: -abs(t[2]))[:5]]}
        a['G2']['pass'] = a['G2']['p'] >= ALPHA and a['G2']['max_z'] <= a['G2']['z_s']
        a['G1'] = {'dof': reml_dof, 'pass': reml_dof >= DOF_MIN, 'sig_ppm': [s * 1e6 for s in sig[comp]]}
        a['G1b'], a['G1c8'] = _g1b(L0, comp, sig[comp], k2[comp])
        a['G3'] = _g3(L0, comp, sig[comp], k2[comp], sol)
        dc = Design(L0, 'free', cross=True)
        sx = dc.fit(comp, sig[comp], k2[comp])
        a['cross_se_ppm'] = {('x_c6 %d' if key[0] == 'xv' else 'y_c5 %d') % key[1]: math.sqrt(sx.ch.qf({j: 1.0})) * 1e6
                             for key, j in dc.keys.items() if key[0] in ('xv', 'xi')}
        a['G5'], s1 = _g5(L0, pairs, comp, sig[comp], k2[comp])
        single |= s1
    for name in ('G1', 'G1c8', 'G1b', 'G2', 'G3', 'G5'):
        G[name] = {c: A[c][name] for c in COMPS}
        G[name]['pass'] = all(A[c][name]['pass'] for c in COMPS)
    F.info['components'] = {c: {k: A[c][k] for k in ('kappa2', 'sig', 'dof', 'chi2', 'rank', 'reml_evals', 'cross_se_ppm')}
                            for c in COMPS}
    F.info['noise_n0'] = {'%s%d' % k: v for k, v in sorted(n0.items())}
    F.info['nacq'] = nacq
    F.info['gauge_c5'] = gauge
    # stage 2 (structured), the terminals referred back first as fit_frequency does
    shorts = [t for t in terms if t['target'] == 'short']
    opens = [t for t in terms if t['target'] == 'open']
    zs = yo = complex(0.0, 0.0)
    dzs = 0.0
    if shorts or opens:
        anc1 = _anchor_rows(fi, r8.parts, zs, yo, dzs)
        st1 = {c: _struct_fit(L0, c, sig[c], k2[c], gauge, anc1[c], False)[0] for c in COMPS}

        def fac(t):
            lm = correction(st1['mag'], base['mag'], 'mag', t['c8'], t['c6'], t['c5'], t['a_v'], t['a_i'], gauge, ext0)
            lp = correction(st1['pha'], base['pha'], 'pha', t['c8'], t['c6'], t['c5'], t['a_v'], t['a_i'], gauge, ext0)
            b = noise_term(t['s2i'], t['a_i']) if t['ref_i'] else noise_term(t['s2v'], t['a_v'])
            b = (b if t['ref_i'] else -b) if math.isfinite(b) and b <= REF_B_MAX else 0.0
            if not (math.isfinite(lm) and math.isfinite(lp)):
                F.reasons.append('%s window cell c8=%d c6=%d c5=%d not referred (factor not identified)'
                                 % (t['target'], t['c8'], t['c6'], t['c5']))
                return complex(1.0, 0.0)
            return _cexp(lm, lp) * (1.0 + b)
        if shorts:
            ref = [(t['ins'], t['z'] * fac(t)) for t in shorts]
            zs = sum(v for _, v in ref) / len(ref)
            means = []
            for ins in sorted({i for i, _ in ref}):
                vs = [v for i, v in ref if i == ins]
                means.append(sum(vs) / len(vs))
            dzs = max(abs(x - y) for x in means for y in means) / 2.0
        if opens:
            yo = sum((1.0 / t['z']) / fac(t) for t in opens) / len(opens)
        F.info['terminal'] = {'zs': [zs.real, zs.imag], 'yo': [yo.real, yo.imag], 'dzs': dzs}
    anc = _anchor_rows(fi, r8.parts, zs, yo, dzs)
    st = {}
    for comp in COMPS:
        st[comp], anc[comp] = _struct_fit(L0, comp, sig[comp], k2[comp], gauge, anc[comp], True)
    F.info['anchors'] = {c: [{'target': x['target'], 'value': x['value'], 'sigma': x['sigma'], 'dropped': x['dropped'],
                              'resid_sigma': x['resid']} for x in anc[c]] for c in COMPS}
    fac8 = Factors()
    s2why = []
    for i in range(32):
        c8, c6 = divmod(i, 8)
        e = [_est(st[c], ('z', c8, c6)) for c in COMPS]
        z = _cexp(e[0][0], e[1][0])
        if factor_in_bounds(z.real, z.imag):
            fac8.zeta[i] = z
            fac8.zmag |= int(e[0][2]) << i
            fac8.zpha |= int(e[1][2]) << i
        elif e[0][2] or e[1][2]:
            s2why.append('zeta[%d][%d] = (%g, %g) outside the value bounds' % (c8, c6, z.real, z.imag))
    for c5 in range(8):
        if c5 == gauge:
            fac8.nmag |= 1 << c5
            fac8.npha |= 1 << c5
            continue
        e = [_est(st[c], ('n', c5)) for c in COMPS]
        z = _cexp(e[0][0], e[1][0])
        if factor_in_bounds(z.real, z.imag):
            fac8.nu[c5] = z
            fac8.nmag |= int(e[0][2]) << c5
            fac8.npha |= int(e[1][2]) << c5
        elif e[0][2] or e[1][2]:
            s2why.append('nu[%d] = (%g, %g) outside the value bounds' % (c5, z.real, z.imag))
    F.factors = fac8
    miss_z = [(i // 8, i % 8) for i in range(32) if not ((fac8.zmag >> i) & 1 and (fac8.zpha >> i) & 1)]
    miss_n = [c for c in range(8) if not ((fac8.nmag >> c) & 1 and (fac8.npha >> c) & 1)]
    G['G11'] = {'missing_zeta': miss_z, 'missing_nu': miss_n, 'pass': not miss_z and not miss_n}
    g8 = {}
    for comp in COMPS:
        zc = []
        for key, (kv, kvar) in constants(base[comp]).items():
            part, c8, c5, c6 = key
            dd = {('x', part): 1.0, ('z', c8, c6): -1.0}
            if c5 != gauge:
                dd[('n', c5)] = -1.0
            pv, pvar = sol_val(st[comp], dd), sol_var(st[comp], dd)
            if math.isfinite(pv) and math.isfinite(pvar) and kvar - pvar > 0:
                zc.append((kv - pv) / math.sqrt(kvar - pvar))
        chi = max(st[comp].chi2 - base[comp].chi2, 0.0)
        dof = st[comp].dof - base[comp].dof
        g8[comp] = {'chi2': chi, 'dof': dof, 'p': chi2_sf(chi, dof), 'max_z': _zmax(zc), 'cells': len(zc),
                    'z_s': z_sidak(len(zc)), 'ratio': _ratio(chi, max(dof, 0))}
        if g8[comp]['ratio'] > RESID_K:
            s2why.append('%s stage-2 residual ratio %.3g > %g' % (comp, g8[comp]['ratio'], RESID_K))
    G['G8'] = dict(g8, **{'pass': True})
    G['S2'] = {'pass': not s2why, 'why': s2why}
    # G4 (Q_level: free covariance; Q_lin: structured with the anchors' SD) and G4b (structured with the
    # anchors held: the correction's determination; the part values' uncertainty is the absolute accuracy)
    stx = {}
    for comp in COMPS:
        pri = [(('x', x['target']), x['value'], ANCHOR_FIXED) for x in anc[comp] if not x['dropped']]
        stx[comp] = Design(L0, 'struct', nu_gauge=gauge).fit(comp, sig[comp], k2[comp], priors=pri)
    sq = qcells(L0, ext0)
    g4, g4b = {}, []
    for comp in COMPS:
        for cell, box in sq.items():
            g4.setdefault(cell, {})[comp] = {'q_level': q_level(base[comp], cell, box), 'q_lin': q_lin(st[comp], cell, box)}
        kap = math.sqrt(k2[comp])
        for ch in 'VI':
            for c in range(8):
                e = ext0.get((ch, c))
                if e is None:
                    continue
                pts = sorted({max(a, e[0]) for k, a in enumerate(NODES8)
                              if a < BAND8[0] and k >= 1 and NODES8[k - 1] > e[0] and max(a, e[0]) <= e[1]})
                if not pts:
                    continue
                cells = sorted({(l.c8, l.c6, l.c5) for l in L0 if (l.c5 if ch == 'V' else l.c6) == c
                                and BAND8[0] <= (l.ai if ch == 'V' else l.av) <= BAND8[1]})
                for amp in pts:
                    for (c8, c6, c5) in cells:
                        dd = {('z', c8, c6): 1.0}
                        if c5 != gauge:
                            dd[('n', c5)] = 1.0
                        # stage-wise: the stored nodes' variance from stage 1, zeta nu's from stage 2
                        se = math.sqrt(sol_var(base[comp], dvec(ch, c, amp)) + sol_var(stx[comp], dd))
                        pk = ('I', c6) if ch == 'V' else ('V', c5)
                        noise = kap * math.sqrt(n0.get((ch, c), N0_ASSUMED[(ch, c)]) / (64.0 * nacq * amp * amp)
                                                + n0.get(pk, N0_ASSUMED[pk]) / (64.0 * nacq * 1141.0 ** 2))
                        lim = max(G4B_FLOOR, G4B_K * noise)
                        g4b.append({'comp': comp, 'code': '%s%d' % (ch, c), 'ch': ch, 'c': c, 'amp': amp,
                                    'cell': [c8, c6, c5], 'se': se, 'noise': noise, 'limit': lim, 'pass': se <= lim})
    bad4 = sorted(c for c, e in g4.items() if any(v['q_level'] > Q_LIM or v['q_lin'] > Q_LIM for v in e.values()))
    G['G4'] = {'cells': {'V%dI%d' % c: e for c, e in g4.items()}, 'failing': ['V%dI%d' % c for c in bad4],
               'pass': not bad4, '_bad': bad4}
    bad4b = [x for x in g4b if not x['pass']]
    G['G4b'] = {'points': len(g4b), 'failing': bad4b, 'pass': not bad4b}
    # G5s: leave one sweep out at the nodes and zeta cells only one pair measures (R8c.2)
    sn = {}
    for key, p in sorted(single):
        sn[key] = p
    zpairs = {}
    for l in L0:
        zpairs.setdefault((l.c8, l.c6), set()).add(l.pair)
    szc = sorted(k for k, v in zpairs.items() if len(v) == 1)
    sweeps = sorted({l.sweep for l in L0 if l.sweep >= 0})
    z5, items = [], []
    if (sn or szc) and len(sweeps) >= 2:
        for s in sweeps:
            oth = [l for l in L0 if l.sweep != s]
            one = [l for l in L0 if l.sweep == s]
            for comp in COMPS:
                if sn:
                    fa = Design(oth, 'free').fit(comp, sig[comp], k2[comp])
                    fb = Design(one, 'free').fit(comp, sig[comp], k2[comp])
                    for key in sorted(sn):
                        va, ea, oka = _est(fa, key)
                        vb, eb, okb = _est(fb, key)
                        if oka and okb:
                            z = (vb - va) / math.sqrt(ea * ea + eb * eb)
                            z5.append(z)
                            items.append({'sweep': s, 'comp': comp, 'node': '%s%d@%g' % (key[1], key[2], NODES8[key[3]]),
                                          'key': list(key[1:]), 'z': z})
                if szc:
                    cp = [dict(x) for x in anc[comp]]
                    sa = _struct_fit(oth, comp, sig[comp], k2[comp], gauge, cp, False)[0]
                    sb = _struct_fit(one, comp, sig[comp], k2[comp], gauge, [dict(x) for x in anc[comp]], False)[0]
                    for (c8, c6) in szc:
                        va, ea, oka = _est(sa, ('z', c8, c6))
                        vb, eb, okb = _est(sb, ('z', c8, c6))
                        if oka and okb:
                            z = (vb - va) / math.sqrt(ea * ea + eb * eb)
                            z5.append(z)
                            items.append({'sweep': s, 'comp': comp, 'zeta': [c8, c6], 'z': z})
    g5s = {'nodes': ['%s%d@%g' % (k[1], k[2], NODES8[k[3]]) for k in sorted(sn)], 'zeta_cells': [list(c) for c in szc],
           'n': len(z5), 'rms': _rms(z5), 'max_z': _zmax(z5), 'z_s': z_sidak(len(z5)),
           'worst': sorted(items, key=lambda t: -abs(t['z']))[:8]}
    if not (sn or szc):
        g5s['pass'] = True
    elif len(sweeps) < 2 or not z5:
        g5s['pass'] = False
        g5s['why'] = 'the single-pair nodes and cells could not be tested (fewer than 2 sweeps, or none estimable per sweep)'
    else:
        g5s['pass'] = g5s['rms'] <= G5_RMS and g5s['max_z'] <= g5s['z_s']
    G['G5s'] = g5s
    # G6: the held-out sums, absolute (the sum of the two parts' fitted x) and in-cell
    if sums:
        g6 = {}
        ok = True
        for comp in COMPS:
            pts, vecs, delta = [], [], []
            for l in sums:
                ev, ei = ext0.get(('V', l.c5)), ext0.get(('I', l.c6))
                if not (ev and ei and ev[0] <= l.av <= ev[1] and ei[0] <= l.ai <= ei[1]):
                    continue
                pa, pb = r8.parts[l.part]['sum_of']
                xa = _cexp(sol_val(st['mag'], {('x', pa): 1.0}), sol_val(st['pha'], {('x', pa): 1.0}))
                xb = _cexp(sol_val(st['mag'], {('x', pb): 1.0}), sol_val(st['pha'], {('x', pb): 1.0}))
                tot = xa + xb
                if not (math.isfinite(tot.real) and math.isfinite(tot.imag)) or tot == 0:
                    continue
                wa, wb = (xa / tot).real, (xb / tot).real
                pred = math.log(abs(tot)) if comp == 'mag' else math.atan2(tot.imag, tot.real)
                dd = {('z', l.c8, l.c6): 1.0, ('x', pa): -wa, ('x', pb): -wb}
                if l.c5 != gauge:
                    dd[('n', l.c5)] = 1.0
                gv = st[comp].design.gvec(dd)
                gn = base[comp].design.gvec(_sub(dvec('I', l.c6, l.ai), dvec('V', l.c5, l.av)))
                corr = correction(st[comp], base[comp], comp, l.c8, l.c6, l.c5, l.av, l.ai, gauge, ext0)
                if gv is None or gn is None or not math.isfinite(corr):
                    continue
                pts.append(l)
                vecs.append((gv, gn))
                delta.append(l.y[comp] + corr - pred)
            n = len(pts)
            if not n:
                g6[comp] = {'points': 0, 'pass': False, 'why': 'no sum lock inside the extents'}
                ok = False
                continue
            D = lock_cov(pts, sig[comp], k2[comp])
            Ps = st[comp].ch.cov([v[0] for v in vecs])
            Pn = base[comp].ch.cov([v[1] for v in vecs])
            S = [[D[i][j] + Ps[i][j] + Pn[i][j] for j in range(n)] for i in range(n)]
            zw = whiten(delta, S)
            chi = sum(v * v for v in zw)
            zi = [delta[i] / math.sqrt(S[i][i]) for i in range(n)]
            zc, nc, _ = predicted_contrasts(base[comp], comp, contrasts(sums))
            cc = sum(v * v for v in zc)
            # 300 ppm / urad at every point in band; below 620 counts on either channel the larger of 300
            # and z_S(n) x the point's SE. [R3 fix] z_S(n), not 3: a per-point 3 SE over the 40 .. 60 low
            # points whose 3 SE exceeds 300 refused clean data at 0.10 .. 0.15 per component (scratchpad
            # r3fix/d12.py, 1 - (1 - 0.0027)^n), against ALPHA for every other max |z| (R8.6 item 4)
            zl = z_sidak(n)
            lims = [G6_LIM if min(l.av, l.ai) >= BAND8[0] else max(G6_LIM, zl * math.sqrt(S[i][i]))
                    for i, l in enumerate(pts)]
            over = [i for i in range(n) if abs(delta[i]) > lims[i]]
            inb = [abs(delta[i]) for i, l in enumerate(pts) if min(l.av, l.ai) >= BAND8[0]]
            e = {'points': n, 'chi2': chi, 'dof': len(zw), 'p': chi2_sf(chi, len(zw)), 'max_z': _zmax(zi),
                 'z_s': z_sidak(n), 'max_abs_resid_ppm': max(inb or [0.0]) * 1e6, 'over_limit': len(over),
                 'incell': {'n': nc, 'chi2': cc, 'p': chi2_sf(cc, nc), 'max_z': _zmax(zc), 'z_s': z_sidak(nc)},
                 'per_sum': {}}
            for l, dv in zip(pts, delta):
                ps = e['per_sum'].setdefault(l.part, [0, 0.0])
                ps[0] += 1
                ps[1] = max(ps[1], abs(dv) * 1e6)
            e['pass'] = (e['p'] >= ALPHA and e['max_z'] <= e['z_s'] and not over
                         and e['incell']['p'] >= ALPHA and e['incell']['max_z'] <= e['incell']['z_s'])
            ok = ok and e['pass']
            g6[comp] = e
        g6['pass'] = ok
    else:
        g6 = {'pass': False, 'why': 'no sum locks at this frequency'}
    G['G6'] = g6
    # G9 bias: the bias rows with the shared tables (constants per (pair, cell, bias)), nested on the bias-0 fit
    if L1:
        g9 = {}
        ok = True
        for comp in COMPS:
            sj = Design(L0 + L1, 'free', bias_split=True).fit(comp, sig[comp], k2[comp])
            chi = max(sj.chi2 - base[comp].chi2, 0.0)
            dof = sj.dof - base[comp].dof
            rz = [z for l, _, z in lock_resid(sj, comp) if l.bias == 1 and z is not None]
            e = {'chi2': chi, 'dof': dof, 'p': chi2_sf(chi, dof), 'n': len(rz), 'max_z': _zmax(rz), 'z_s': z_sidak(len(rz))}
            e['pass'] = e['p'] >= ALPHA and e['max_z'] <= e['z_s']
            ok = ok and e['pass']
            g9[comp] = e
        g9['pass'] = ok
    else:
        g9 = {'pass': False, 'why': 'no bias 0.5 V locks at this frequency'}
    G['G9'] = g9
    # G10 coverage
    listed = listed_shortfall(r8, fi, n0)
    cov = coverage(ext0, ext1, n0, listed)
    G['G10'] = {'codes': {'%s%d' % k: v for k, v in cov.items()},
                'listed': {('%s%d' % k if isinstance(k, tuple) else k): v for k, v in listed.items()},
                'pass': not any(v['state'] in ('short', 'unread') for v in cov.values()),
                '_short': sorted(k for k, v in cov.items() if v['state'] in ('short', 'unread'))}
    excl = 0
    for c in COMPS:
        for c8, v in A[c]['G1c8']['c8'].items():
            if v['excluded']:
                excl |= 1 << c8
    # the tables, G7 (the stored integers within 30000)
    viol = []
    for comp in COMPS:
        t = {}
        for key in sorted(ext0):
            t[key] = [node_est(base[comp], key[0], key[1], k) for k in range(NK)]
            for k in range(NK):
                if abs(int(round(t[key][k][0] / LC.offs_unit(k)))) > LC.OFFS_LIM:
                    viol.append({'comp': comp, 'code': '%s%d' % key, 'node': NODES8[k], 'value': t[key][k][0]})
        F.tables[comp] = t
    G['G7'] = {'violations': viol, 'pass': not viol}
    F.extents = {'bias0': {'%s%d' % k: v for k, v in ext0.items()}, 'bias1': {'%s%d' % k: v for k, v in ext1.items()}}
    capl = []
    w = 2.0 * math.pi * FREQ_HZ[fi]
    for l in caps:
        lm = correction(st['mag'], base['mag'], 'mag', l.c8, l.c6, l.c5, l.av, l.ai, gauge, ext0)
        lp = correction(st['pha'], base['pha'], 'pha', l.c8, l.c6, l.c5, l.av, l.ai, gauge, ext0)
        if not (math.isfinite(lm) and math.isfinite(lp)):
            continue
        z = _cexp(l.y['mag'] + lm, l.y['pha'] + lp)
        capl.append({'part': l.part, 'drive': l.drive, 'cell': [l.c8, l.c6, l.c5], 'z': [z.real, z.imag],
                     'farad': -1.0 / (w * z.imag) if z.imag else None})
    F.info['capacitor'] = capl
    F._ctx = {'L0': L0, 'L1': L1, 'ext0': ext0, 'ext1': ext1, 'cov': cov, 'excl': excl, 'base': base, 'st': st,
              'pairs': pairs, 'sn': sn, 'szc': szc, 'gauge': gauge, 'sig': sig, 'k2': k2}
    _outcome(r8, F)
    return F


def _remeasure_list(r8, F):
    """The re-measure list (R8b.4 table, R8c.5) of every failing gate of F."""
    G, cx = F.gates, F._ctx
    L0 = cx['L0']
    out = []
    if not G['G1']['pass'] or not G['G1c8']['pass']:
        bad = sorted({c8 for c in COMPS for c8, v in G['G1c8'][c]['c8'].items() if v['excluded']})
        out.append({'gate': 'G1', 'what': 'sweeps', 'c8': bad,
                    'parts': sorted({l.part for l in L0 if not bad or l.c8 in bad}),
                    'text': 'the named pairs, 4 sweeps (up / down variance per (pair, c8) against the frequency\'s)'})
    if not G['G1b']['pass']:
        out.append({'gate': 'G1b', 'what': 'sweeps', 'warm_s': 1800,
                    'parts': sorted({w['pair'][0] for c in COMPS for w in G['G1b'][c].get('worst_cells', [])}
                                    or {l.part for l in L0}),
                    'text': 'the named pairs after 30 min of the meter on at the frequency, 4 sweeps'})
    if not G['G2']['pass']:
        iv = set()
        for c in COMPS:
            for w in G['G2'][c]['worst']:
                for ch, code, amp in (('V', w['cell'][0], w['a_v']), ('I', w['cell'][1], w['a_i'])):
                    k = basis8(amp)[0][0]
                    lo = NODES8[k + 1] if k + 1 < NK and NODES8[k] >= amp else NODES8[k]
                    hi = NODES8[k] if NODES8[k] >= amp else NODES8[k - 1]
                    iv.add('%s%d %g..%g' % (ch, code, lo, hi))
        out.append({'gate': 'G2', 'what': 'ladder6', 'intervals': sorted(iv),
                    'parts': sorted({w['pair'][0] for c in COMPS for w in G['G2'][c]['worst']}),
                    'text': 'the failing node intervals on the ladder 2^(1/6); still failing: the node set is wrong, '
                            'the owner decides'})
    if not G['G3']['pass']:
        codes = sorted({t['code'] for c in COMPS for t in G['G3'][c]['tests'] if t['p'] < G['G3'][c]['p_sidak']})
        out.append({'gate': 'G3', 'what': 'sweeps', 'codes': codes,
                    'parts': sorted({l.part for l in L0 if ('V%d' % l.c5) in codes or ('I%d' % l.c6) in codes}),
                    'text': 'the code on every c8 that reads it; confirmed: no per-c8 table fits the format, the '
                            'owner decides'})
    if not G['G4']['pass'] or not G['G4b']['pass']:
        need = _windows_needed(r8, F, G['G4']['_bad'], G['G4b']['failing'])
        out.append({'gate': 'G4', 'what': 'cells', 'cells': ['V%dI%d' % c for c in G['G4']['_bad']],
                    'nodes': sorted({'%s@%.4g' % (x['code'], x['amp']) for x in G['G4b']['failing']}),
                    'windows': need['windows'], 'lock_cells': need['cells'],
                    'parts': sorted({l.part for l in L0 if 'V%dI%d' % (l.c5, l.c6) in need['cells']}),
                    'text': 'those locks with that many windows' + ('' if need['windows'] else '; ' + need['why'])})
    if not G['G5']['pass']:
        pp = sorted({tuple(p['pair']) for c in COMPS for p in G['G5'][c]['pairs']
                     if p['n'] and (p['rms'] > G5_RMS or p['max_z'] > G['G5'][c]['z_s'])})
        out.append({'gate': 'G5', 'what': 'sweeps', 'reseat': True, 'pairs': [list(p) for p in pp],
                    'parts': sorted({p[0] for p in pp}), 'text': 'that pair re-inserted (re-seated) and swept again'})
    if not G['G5s']['pass']:
        pp = sorted({p[0] for p in cx['sn'].values()} | {l.part for l in L0 if (l.c8, l.c6) in cx['szc']})
        out.append({'gate': 'G5s', 'what': 'sweeps', 'reseat': True, 'parts': pp,
                    'text': 'the pair re-seated and its four sweeps again; G5s then compares the insertions'})
    if not G['G6']['pass']:
        out.append({'gate': 'G6', 'what': 'sum', 'parts': sorted({p for p, v in r8.parts.items() if v['kind'] == 'sum'}),
                    'text': 'the sums re-seated; still failing: the form is refused, the owner decides'})
    if not G['G7']['pass']:
        out.append({'gate': 'G7', 'what': 'none', 'parts': [],
                    'text': 'no re-measurement: the format bound; the owner decides'})
    if not G['G9']['pass']:
        out.append({'gate': 'G9', 'what': 'bias', 'parts': sorted({l.part for l in L0}),
                    'text': 'the bias sweep of the named pairs'})
    if not G['G10']['pass']:
        codes = ['%s%d' % k for k in G['G10']['_short']]
        need, readers = [], set()
        for key in G['G10']['_short']:
            st = cx['cov'][key]
            e = st['ext0']
            if e is not None:          # the part that reads the code nearest the missing end
                low = e[0] > st['need'][0]
                amp = (lambda l: l.av if key[0] == 'V' else l.ai)
                cand = [l for l in L0 if (l.c5 if key[0] == 'V' else l.c6) == key[1]]
                if cand:
                    readers.add((min if low else max)(cand, key=amp).part)
                if low:
                    need.append('%s%d: a part of %s value reads it lower (D30: %s)'
                                % (key[0], key[1], 'lower' if key[0] == 'V' else 'higher',
                                   '0.1 ohm, 1 ohm, 10 ohm' if key[0] == 'V' else '1 Mohm, 10 Mohm'))
                else:
                    need.append('%s%d: the targeted top step at 2030 counts' % key)
            else:
                need.append('%s%d: not read at all (D30: %s)' % (key[0], key[1], '0.1 ohm, 1 ohm, 10 ohm'
                                                                 if key[0] == 'V' else '1 Mohm, 10 Mohm'))
        out.append({'gate': 'G10', 'what': 'targeted', 'codes': codes, 'parts': sorted(readers), 'need': need,
                    'text': 'the targeted steps; the part that can produce it, or D30\'s missing part named'})
    if not G['G11']['pass']:
        mz = set(G['G11']['missing_zeta'])
        out.append({'gate': 'G11', 'what': 'sweeps', 'zeta': [list(c) for c in sorted(mz)], 'nu': G['G11']['missing_nu'],
                    'parts': sorted({l.part for l in L0 if (l.c8, l.c6) in mz or l.c5 in G['G11']['missing_nu']}),
                    'text': 'the cells stage 2 lacks: a pair that reads them'})
    if not G['S2']['pass']:
        out.append({'gate': 'S2', 'what': 'none', 'parts': [], 'text': 'stage 2: ' + '; '.join(G['S2']['why'])})
    return out


def _windows_needed(r8, F, cells, nodes):
    """The windows per lock (6, 9, 12, 18: R8c.5a item 2) at which the run's own covariance model (its
    sigmas and kappa, the locks of the failing cells at w windows) passes G4 / G4b at the failing cells
    and points: {'windows': w or None, 'cells': [...], 'why'}."""
    cx = F._ctx
    L0, ext0, gauge = cx['L0'], cx['ext0'], cx['gauge']
    bad = set(cells) | {(x['cell'][2], x['cell'][1]) for x in nodes}
    names = ['V%dI%d' % c for c in sorted(bad)]
    sq = qcells(L0, ext0)
    for w in (6, 9, 12, 18):
        def vs(lk, w=w):
            return float(lk.w) / w if (lk.c5, lk.c6) in bad else 1.0
        ok = True
        for comp in COMPS:
            sig, k2 = cx['sig'][comp], cx['k2'][comp]
            fb = Design(L0, 'free').fit(comp, sig, k2, var_scale=vs)
            act = [a for a in F.info['anchors'][comp] if not a['dropped']]
            dst = Design(L0, 'struct', nu_gauge=gauge)
            ss = dst.fit(comp, sig, k2, priors=[(('x', a['target']), a['value'], a['sigma']) for a in act], var_scale=vs)
            ssx = dst.fit(comp, sig, k2, priors=[(('x', a['target']), a['value'], ANCHOR_FIXED) for a in act],
                          var_scale=vs)
            for cell in cells:
                if cell in sq and (q_level(fb, cell, sq[cell]) > Q_LIM or q_lin(ss, cell, sq[cell]) > Q_LIM):
                    ok = False
            for x in nodes:
                if x['comp'] != comp:
                    continue
                c8, c6, c5 = x['cell']
                dd = {('z', c8, c6): 1.0}
                if c5 != gauge:
                    dd[('n', c5)] = 1.0
                if math.sqrt(sol_var(fb, dvec(x['ch'], x['c'], x['amp'])) + sol_var(ssx, dd)) > x['limit']:
                    ok = False
        if ok:
            return {'windows': w, 'cells': names}
    return {'windows': None, 'cells': names, 'why': '18 windows do not reach the limits: the owner decides'}


def _outcome(r8, F):
    """Status, the re-measure list, the D33 (a) cuts after a re-measurement and the blocks (R8.6 items
    6, 7; R8b.4; R8c.5)."""
    G = F.gates
    failing = [g for g in GATE_ORDER if g in G and GATE_ROLE[g] != 'report' and not G[g]['pass']]
    F.failing = failing
    if r8.caps is not None and not (r8.caps >> LC.CAP_OCAL_OFFS) & 1:
        F.status = 'refused'
        F.reasons.append('the run\'s firmware lacks capability bit 29: no section 6 is sent')
        return
    F.remeasure = _remeasure_list(r8, F) if failing else []
    if failing:
        hard = [g for g in failing if GATE_ROLE[g] == 'fi']
        if 'G7' in failing:
            F.status = 'refused'
            F.reasons.append('G7: a stored node beyond the format bound (no re-measurement; the owner decides)')
            return
        if F.fi not in r8.remeasured:
            F.status = 'pending'
            F.reasons.append('gates failing: %s; re-measure first (R8b.4), then fit again' % ', '.join(failing))
            if hard:
                F.reasons.append('fi-level gates %s: still failing after the re-measurement, the fi is refused (R8c.5)'
                                 % ', '.join(hard))
            return
        if hard:
            F.status = 'refused'
            F.reasons.append('still failing after the re-measurement: %s (R8c.5: fi refused; D33)' % ', '.join(hard))
            return
        F.status = 'written with cuts'
        F.reasons.append('still failing after the re-measurement: %s; written with those ranges cut (D33 (a))'
                         % ', '.join(failing))
    else:
        F.status = 'written'
    _build_blocks(F, failing)


def _build_blocks(F, failing):
    """The id-1 block (stage 2) and the id-6 block of a written fi, with the D33 (a) cuts of the failing
    local gates, each listed in F.cuts (the format has no per-cell bit: a failing cell clears its two
    code-channels)."""
    G, cx = F.gates, F._ctx
    ext0, ext1 = cx['ext0'], cx['ext1']
    mask = {key: key in ext0 for key in [('V', c) for c in range(8)] + [('I', c) for c in range(8)]}
    lo_cut = {}
    excl = 0
    bias_ok = G['G9']['pass']
    if 'G1c8' in failing:
        excl = cx['excl']
        F.cuts.append('G1: c8 %s excluded' % [c8 for c8 in range(4) if (excl >> c8) & 1])
    if 'G4' in failing:
        for (c5, c6) in G['G4']['_bad']:
            mask[('V', c5)] = mask[('I', c6)] = False
            F.cuts.append('G4 cell V%dI%d: V%d and I%d get no d' % (c5, c6, c5, c6))
    if 'G4b' in failing:
        for x in G['G4b']['failing']:
            key = (x['ch'], x['c'])
            up = min(a for a in NODES8 if a > x['amp'] * (1.0 + 1e-12))
            lo_cut[key] = max(lo_cut.get(key, 0.0), up)
        for key, a in sorted(lo_cut.items()):
            F.cuts.append('G4b %s%d: the extent starts at %.4g counts' % (key[0], key[1], a))
    if 'G5' in failing or 'G5s' in failing:
        bad = set()
        if 'G5' in failing:
            for c in COMPS:
                for p in G['G5'][c]['pairs']:
                    if p['n'] and (p['rms'] > G5_RMS or p['max_z'] > G['G5'][c]['z_s']):
                        for l in cx['L0']:
                            if list(l.pair) == p['pair']:
                                bad.add(('V', l.c5))
                                bad.add(('I', l.c6))
        if 'G5s' in failing:
            for w in G['G5s']['worst']:
                if abs(w['z']) > G['G5s']['z_s'] or G['G5s']['rms'] > G5_RMS:
                    bad.add((w['key'][0], w['key'][1]) if 'key' in w else ('I', w['zeta'][1]))
        for key in sorted(bad):
            mask[key] = False
            F.cuts.append('G5 / G5s: %s%d gets no d' % key)
    if 'G9' in failing:
        bias_ok = False
        F.cuts.append('G9: bias 0.5 V readings get no d (valid bit 1 clear)')
    if 'G10' in failing:
        for key in G['G10']['_short']:
            F.cuts.append('G10 %s%d: the extent as read, %s' % (key[0], key[1], '; '.join(cx['cov'][key]['why'])))
    fac = F.factors
    if 'G11' in failing:
        F.cuts.append('G11: zeta %s, nu %s missing; their codes get no d (cross-mask rule)'
                      % (G['G11']['missing_zeta'], G['G11']['missing_nu']))
    for c in range(8):
        if not ((fac.nmag >> c) & 1 and (fac.npha >> c) & 1):
            mask[('V', c)] = False
        if not any((fac.zmag >> (8 * c8 + c)) & 1 and (fac.zpha >> (8 * c8 + c)) & 1 for c8 in range(4)):
            mask[('I', c)] = False
    entries = {}
    mv = mi = 0
    for key in sorted(mask):
        if not mask[key]:
            continue
        e = list(ext0[key])
        if bias_ok and key in ext1:
            e = [max(e[0], ext1[key][0]), min(e[1], ext1[key][1])]
        if key in lo_cut:
            e[0] = max(e[0], lo_cut[key])
        lo16 = max(int(math.ceil(16.0 * e[0])), int(math.ceil(16.0 * NODES8[-1])))
        hi16 = min(int(math.floor(16.0 * e[1])), int(16.0 * NODES8[0]))
        if not lo16 < hi16:
            F.cuts.append('%s%d: extent %.3f .. %.3f too short for an entry, no d' % (key[0], key[1], e[0], e[1]))
            continue
        nodes = []
        for k in range(NK):
            if k == GAUGE8:
                nodes.append((0, 0))
                continue
            vm, vp = F.tables['mag'][key][k], F.tables['pha'][key][k]
            u = LC.offs_unit(k)
            nodes.append((int(round(vm[0] / u)) if vm[2] else 0, int(round(vp[0] / u)) if vp[2] else 0))
        entries[key] = (lo16, hi16, nodes)
        if key[0] == 'V':
            mv |= 1 << key[1]
        else:
            mi |= 1 << key[1]
    F.bias_ok = bias_ok
    F.excluded_c8 = excl
    F.masks = (mv, mi)
    F.block6 = LC.offs_block(1 | (2 if bias_ok else 0) | (excl << 4), mv, mi, entries)
    F.block1 = _gain_block(fac)


def _gain_block(f):
    """The 332-byte id-1 block of one frequency from Factors (a factor without a bit written (1, 0))."""
    out = struct.pack('<IIBBH', f.zmag, f.zpha, f.nmag, f.npha, 0)
    for i in range(32):
        z = f.zeta[i] if ((f.zmag | f.zpha) >> i) & 1 else complex(1.0, 0.0)
        out += struct.pack('<ff', z.real, z.imag)
    for c in range(8):
        z = f.nu[c] if ((f.nmag | f.npha) >> c) & 1 else complex(1.0, 0.0)
        out += struct.pack('<ff', z.real, z.imag)
    return out


class Run8Fit(object):
    """r8 (Run8), fits {fi: Freq8}, active {id: body} of the active record, body (bytes or None), why."""


def active_sections(r8):
    """{id: body} of the active record the collector read with OCAL_READ, {} without one."""
    if r8.active is None:
        return {}
    hdr, secs = LC.parse_record(r8.active)
    if not hdr['crc_ok']:
        raise ValueError('the active record in the RUNFILE fails its CRC')
    return dict(secs)


def fit_run8(run, fis=range(6), ref_term=True):
    """Fit the frequencies fis of a revision-8 RUNFILE (the others "not calibrated") and build the
    body (ref_term False only for the f-off-ref control)."""
    r8 = parse_run8(run, ref_term)
    rf = Run8Fit()
    rf.r8 = r8
    rf.fits = {fi: (fit8_frequency(r8, fi) if fi in fis else Freq8(fi)) for fi in range(6)}
    rf.active = active_sections(r8)
    rf.body, rf.why = build_body8(r8, rf)
    return rf


def build_body8(r8, rf):
    """(body, None) or (None, why): ids 0, 1 (stage 2 where d is written, else the active record's block
    byte for byte, 0 without one), 2 .. 5 (the RUNFILE's sections, else the active record's), 6 (the
    written blocks; a pending or refused fi 0; a fi this run did not calibrate carried from the active
    record, 0 without one) (R8.4 item 2, R8.6 items 6, 7)."""
    act = rf.active
    if r8.caps is not None and not (r8.caps >> LC.CAP_OCAL_OFFS) & 1:
        return None, 'the firmware of the run lacks capability bit 29: nothing is sent'
    if not [fi for fi, f in rf.fits.items() if f.status in ('written', 'written with cuts')]:
        return None, 'no frequency gets d: OCAL_WRITE is not sent (R8.6 item 6)'
    g_act, o_act = act.get(LC.SID_GAIN), act.get(LC.SID_OFFS)
    if o_act is not None and o_act[:LC.OFFS_HDR] != LC.offs_header():
        raise ValueError('the active record\'s id-6 header differs from this format: its blocks cannot be carried')
    gain, offs = b'', LC.offs_header()
    for fi in range(6):
        f = rf.fits[fi]
        if f.status in ('written', 'written with cuts'):
            gain += f.block1
            offs += f.block6
            continue
        gain += g_act[fi * 332:(fi + 1) * 332] if g_act is not None else b'\0' * 332
        if f.status == 'not calibrated' and o_act is not None:
            offs += o_act[LC.OFFS_HDR + fi * LC.OFFS_BLOCK:LC.OFFS_HDR + (fi + 1) * LC.OFFS_BLOCK]
        else:
            offs += b'\0' * LC.OFFS_BLOCK
    kw = {'gain': struct.pack('<HH', SEC_GAIN, GAIN_LEN) + gain, 'offs': offs}
    if r8.meta is not None:
        kw['meta'] = (int(r8.meta['time']), str(r8.meta.get('note', '')))
    s = r8.sections
    if 'clip' in s:
        kw['clip'] = s['clip']
    elif LC.SID_CLIP in act:
        kw['clip'] = [[struct.unpack_from('<HH', act[LC.SID_CLIP], 4 * (8 * ch + g)) for g in range(8)] for ch in range(2)]
    if 'settle' in s:
        kw['settle'] = s['settle']
    elif LC.SID_SETTLE in act:
        kw['settle'] = [list(struct.unpack_from('<6H', act[LC.SID_SETTLE], 12 * k)) for k in range(7)]
    if 'monitor' in s:
        kw['monitor'] = (int(s['monitor']['mask']), [float(v) for v in s['monitor']['kv']])
    elif LC.SID_MONITOR in act:
        v = struct.unpack_from('<I6f', act[LC.SID_MONITOR], 0)
        kw['monitor'] = (v[0], list(v[1:]))
    if 'bias' in s:
        kw['bias'] = int(s['bias'])
    elif LC.SID_BIAS in act:
        kw['bias'] = struct.unpack_from('<H', act[LC.SID_BIAS], 0)[0]
    return build_body(**kw), None


# --- planner (revision 8; the collector's plan check, R8c.5a) ------------------------------------

class PlanLock(object):
    """A planned lock for the planner: fi, bias, part, kind, c8, c5, c6, pair, step, sweep, dir, drive,
    av, ai, w (windows), var (the window formula), y {'mag': 0, 'pha': 0}, lock (index)."""

    def __init__(self, **kw):
        self.__dict__.update(kw)
        self.pair = (self.part, self.c8)
        self.y = {'mag': 0.0, 'pha': 0.0}

    def key(self, bias_split=False):
        k = (self.part, self.c8, self.c5, self.c6)
        return k + (self.bias,) if bias_split else k


def plan_var(c5, c6, av, ai, n0, nacq=NACQ_PLAN):
    """One window's relative variance at (av, ai) from the noise floors n0 (assumed where not read)."""
    return (n0.get(('V', c5), N0_ASSUMED[('V', c5)]) / (64.0 * nacq * av * av)
            + n0.get(('I', c6), N0_ASSUMED[('I', c6)]) / (64.0 * nacq * ai * ai))


def planner_check(locks, anchors, kappa2, sig=EPS_PLAN, n0=None, nacq=NACQ_PLAN):
    """G4 / G4b of a planned collection (no data): locks [PlanLock] (var already the window variance,
    w windows), anchors {part: relative SD} of the anchor parts. Returns {'q': {cell: (Q_level,
    Q_lin)}, 'failing_cells', 'g4b': [...], 'failing_nodes'} (R8.3 item 5 as R8c.5a)."""
    n0 = n0 or {}
    for lk in locks:
        lk.var = plan_var(lk.c5, lk.c6, lk.av, lk.ai, n0, nacq) / lk.w
    ext = extents(locks)
    count = {}
    for l in locks:
        count[l.c5] = count.get(l.c5, 0) + 1
    gauge = min(count, key=lambda c: (-count[c], c))
    fb = Design(locks, 'free').fit('mag', sig, kappa2)
    dst = Design(locks, 'struct', nu_gauge=gauge)
    ss = dst.fit('mag', sig, kappa2, priors=[(('x', p), 0.0, u) for p, u in anchors.items()])
    ssx = dst.fit('mag', sig, kappa2, priors=[(('x', p), 0.0, ANCHOR_FIXED) for p in anchors])
    q = {}
    for cell, box in qcells(locks, ext).items():
        q[cell] = (q_level(fb, cell, box), q_lin(ss, cell, box))
    g4b = []
    kap = math.sqrt(kappa2)
    for (ch, c), e in sorted(ext.items()):
        pts = sorted({max(a, e[0]) for k, a in enumerate(NODES8)
                      if a < BAND8[0] and k >= 1 and NODES8[k - 1] > e[0] and max(a, e[0]) <= e[1]})
        cells = sorted({(l.c8, l.c6, l.c5) for l in locks if (l.c5 if ch == 'V' else l.c6) == c
                        and BAND8[0] <= (l.ai if ch == 'V' else l.av) <= BAND8[1]})
        for amp in pts:
            for (c8, c6, c5) in cells:
                dd = {('z', c8, c6): 1.0}
                if c5 != gauge:
                    dd[('n', c5)] = 1.0
                se = math.sqrt(sol_var(fb, dvec(ch, c, amp)) + sol_var(ssx, dd))
                pk = ('I', c6) if ch == 'V' else ('V', c5)
                noise = kap * math.sqrt(n0.get((ch, c), N0_ASSUMED[(ch, c)]) / (64.0 * nacq * amp * amp)
                                        + n0.get(pk, N0_ASSUMED[pk]) / (64.0 * nacq * 1141.0 ** 2))
                g4b.append({'code': '%s%d' % (ch, c), 'amp': amp, 'cell': [c8, c6, c5], 'se': se,
                            'limit': max(G4B_FLOOR, G4B_K * noise)})
    return {'q': q, 'failing_cells': sorted(c for c, v in q.items() if v[0] > Q_LIM or v[1] > Q_LIM),
            'g4b': g4b, 'failing_nodes': [x for x in g4b if x['se'] > x['limit']]}


# --- report (revision 8) --------------------------------------------------------------------------

def _clean(x):
    """JSON-safe copy (tuples as lists, non-finite floats as None, keys starting with _ left out)."""
    if isinstance(x, dict):
        return {(k if isinstance(k, str) else str(k)): _clean(v) for k, v in x.items()
                if not (isinstance(k, str) and k.startswith('_'))}
    if isinstance(x, (list, tuple)):
        return [_clean(v) for v in x]
    if isinstance(x, float):
        return x if math.isfinite(x) else None
    return x


def report_dict8(rf):
    """The revision-8 report as a JSON-able dict per frequency index, and the body line."""
    out = {}
    for fi, f in sorted(rf.fits.items()):
        tab = {}
        for comp, t in f.tables.items():
            tab[comp] = {'%s%d' % k: [{'node': NODES8[i], 'value': v[0], 'se': v[1], 'identified': v[2]}
                                      for i, v in enumerate(vals)] for k, vals in t.items()}
        out[str(fi)] = _clean({'hz': FREQ_HZ[fi], 'status': f.status, 'reasons': f.reasons, 'failing': f.failing,
                               'gates': f.gates, 'remeasure': f.remeasure, 'cuts': f.cuts, 'extents': f.extents,
                               'tables': tab, 'info': f.info, 'bias_ok': f.bias_ok, 'excluded_c8': f.excluded_c8,
                               'masks': list(f.masks)})
    out['body'] = {'bytes': len(rf.body) if rf.body else 0, 'why': rf.why}
    return out


def _gate_text(name, g):
    """One text line of a gate with its values, n and z_S."""
    if name in ('G1', 'G1c8', 'G1b', 'G2', 'G3', 'G5'):
        parts = []
        for c in COMPS:
            e = g[c]
            if name == 'G1':
                parts.append('%s dof %d (>= %d), sigmas %s ppm' % (c, e['dof'], DOF_MIN,
                                                                  ' / '.join('%.3g' % s for s in e['sig_ppm'])))
            elif name == 'G1c8':
                parts.append('%s %s' % (c, ', '.join('c8 %d p %.3g%s' % (k, v['p'], ' excluded' if v['excluded'] else '')
                                                    for k, v in sorted(e['c8'].items())) or 'no c8 tested'))
            elif name == 'G1b':
                parts.append(('%s nodes %d chi2 %.4g / %d p %.3g max z %.3g (z_S(%d) %.3g); cells %d max z %.3g (z_S %.3g)'
                              % (c, e['nodes'], e['chi2'], e['dof'], e['p'], e['max_z_nodes'], e['nodes'], e['z_s_nodes'],
                                 e['cells'], e['max_z_cells'], e['z_s_cells'])) if 'nodes' in e else '%s %s' % (c, e['why']))
            elif name == 'G2':
                parts.append('%s chi2 %.4g / %d p %.3g, max z %.3g (z_S(%d) %.3g)'
                             % (c, e['chi2'], e['dof'], e['p'], e['max_z'], e['n'], e['z_s']))
            elif name == 'G3':
                parts.append('%s %d code-channels, smallest p %.3g (Sidak %.3g)' % (c, len(e['tests']), e['p_min'], e['p_sidak']))
            else:
                parts.append('%s n %d rms z %.3g max z %.3g (z_S %.3g)' % (c, e['n'], e['rms'], e['max_z'], e['z_s']))
        return '; '.join(parts)
    if name == 'G4':
        lin = sorted(c for c, e in g['cells'].items() if any(v['q_lin'] > Q_LIM for v in e.values()))
        return '%d cells; failing %s%s' % (len(g['cells']), g['failing'] or 'none',
                                            '; Q_lin above %.0f ppm in %s: the V / I split is not determined'
                                            % (Q_LIM * 1e6, ', '.join(lin)) if lin else '')
    if name == 'G4b':
        return '%d points below 620 counts; failing %s' % (g['points'], ', '.join(
            '%s %s@%.4g se %.0f > %.0f ppm' % (x['comp'], x['code'], x['amp'], x['se'] * 1e6, x['limit'] * 1e6)
            for x in g['failing'][:6]) or 'none')
    if name == 'G5s':
        return ('%d single-pair nodes, %d zeta cells: n %d rms z %.3g max z %.3g (z_S %.3g)%s'
                % (len(g['nodes']), len(g['zeta_cells']), g['n'], g['rms'], g['max_z'], g['z_s'],
                   '; ' + g['why'] if 'why' in g else ''))
    if name == 'G6':
        if 'why' in g:
            return g['why']
        return '; '.join(('%s %d points chi2 %.4g / %d p %.3g max z %.3g (z_S %.3g) max |r| in band %.1f ppm (<= %g), '
                          '%d over their limit; in-cell n %d p %.3g max z %.3g'
                          % (c, g[c]['points'], g[c]['chi2'], g[c]['dof'], g[c]['p'], g[c]['max_z'], g[c]['z_s'],
                             g[c]['max_abs_resid_ppm'], G6_LIM * 1e6, g[c]['over_limit'], g[c]['incell']['n'],
                             g[c]['incell']['p'], g[c]['incell']['max_z']))
                         if g[c].get('points') else '%s %s' % (c, g[c].get('why', 'no points')) for c in COMPS)
    if name == 'G7':
        return '%d violations' % len(g['violations'])
    if name == 'G8':
        return '; '.join('%s chi2 %.4g / %d p %.3g max z %.3g over %d cells (z_S %.3g), ratio %.3g (report)'
                         % (c, g[c]['chi2'], g[c]['dof'], g[c]['p'], g[c]['max_z'], g[c]['cells'], g[c]['z_s'], g[c]['ratio'])
                         for c in COMPS)
    if name == 'G9':
        if 'why' in g:
            return g['why']
        return '; '.join('%s chi2 %.4g / %d p %.3g max z %.3g over %d (z_S %.3g)'
                         % (c, g[c]['chi2'], g[c]['dof'], g[c]['p'], g[c]['max_z'], g[c]['n'], g[c]['z_s']) for c in COMPS)
    if name == 'G10':
        bad = ['%s %s: %s' % (k, v['state'], '; '.join(v['why'])) for k, v in sorted(g['codes'].items())
               if v['state'] != 'covered']
        return 'not fully covered: %s' % (' | '.join(bad) if bad else 'none')
    if name == 'G11':
        return 'missing zeta %s, nu %s' % (g['missing_zeta'] or 'none', g['missing_nu'] or 'none')
    if name == 'S2':
        return '; '.join(g['why']) or 'stage 2 within RESID_K and the value bounds'
    return str(g)


def report_text8(rf):
    """The revision-8 report as text (R8.6 item 8)."""
    lines = []
    for fi, f in sorted(rf.fits.items()):
        lines.append('fi %d (%g Hz): %s' % (fi, FREQ_HZ[fi], f.status))
        for r in f.reasons:
            lines.append('  ' + r)
        if not f.gates:
            continue
        for name in GATE_ORDER:
            g = f.gates.get(name)
            if g is not None:
                lines.append('  %-4s %s  %s' % (name, 'pass' if g['pass'] else 'FAIL', _gate_text(name, g)))
        for comp in COMPS:
            i = f.info['components'][comp]
            lines.append('  %s: kappa^2 %.3g, sigmas %s ppm (REML, %d evaluations), cross-term SE at 1000 counts %s ppm'
                         % (comp, i['kappa2'], ' / '.join('%.3g' % (s * 1e6) for s in i['sig']), i['reml_evals'],
                            ', '.join('%s %.0f' % kv for kv in sorted(i['cross_se_ppm'].items()))))
        for comp in COMPS:
            for key, vals in sorted(f.tables.get(comp, {}).items()):
                lines.append('  %s %s%d (ppm / urad +- SE): %s' % (comp, key[0], key[1], ' '.join(
                    '%g:%+.1f+-%.1f' % (NODES8[k], v[0] * 1e6, v[1] * 1e6) for k, v in enumerate(vals)
                    if v[2] and k != GAUGE8)))
        for k, e in sorted(f.extents.get('bias0', {}).items()):
            lines.append('  extent %s: %.3f .. %.3f counts (bias 0.5 V: %s)' % (k, e[0], e[1], f.extents['bias1'].get(k)))
        for c, e in sorted(f.gates.get('G4', {}).get('cells', {}).items()):
            lines.append('  Q %s: %s' % (c, '; '.join('%s level %.1f lin %.1f' % (cc, v['q_level'] * 1e6, v['q_lin'] * 1e6)
                                                      for cc, v in sorted(e.items()))))
        for c in f.cuts:
            lines.append('  cut: ' + c)
        for r in f.remeasure:
            lines.append('  re-measure (%s): %s %s' % (r['gate'], r['text'],
                                                      {k: v for k, v in r.items() if k not in ('gate', 'text')}))
        for c in f.info.get('capacitor', []):
            lines.append('  %s (report only): drive %.4g V cell %s C %s F' % (c['part'], c['drive'], c['cell'], c['farad']))
    lines.append('body: %s' % ('%d bytes' % len(rf.body) if rf.body else rf.why))
    return '\n'.join(lines)


# ---------------------------------------------------------------------------------------------
# command line
# ---------------------------------------------------------------------------------------------

def sections_from_run(run, gain):
    """Keyword arguments for build_body from the run's optional meta / sections and the GAIN bytes."""
    kw = {'gain': gain}
    if 'meta' in run:
        kw['meta'] = (int(run['meta']['time']), str(run['meta'].get('note', '')))
    s = run.get('sections', {})
    if 'clip' in s:
        kw['clip'] = s['clip']
    if 'settle' in s:
        kw['settle'] = s['settle']
    if 'monitor' in s:
        kw['monitor'] = (int(s['monitor']['mask']), [float(v) for v in s['monitor']['kv']])
    if 'bias' in s:
        kw['bias'] = int(s['bias'])
    return kw


def main(argv=None):
    """Command line entry; see the module docstring."""
    ap = argparse.ArgumentParser(description='gain fit of the own calibration area (body of OCAL_WRITE, PROTOCOL.md section 16)')
    ap.add_argument('runfile', metavar='RUNFILE')
    ap.add_argument('-o', metavar='BODY', help='write the record body here')
    ap.add_argument('--report', metavar='FILE', help='write the report here (JSON when the name ends in .json)')
    a = ap.parse_args(argv)
    with open(a.runfile) as fh:
        run = json.load(fh)
    if run.get('format') == 'ocal8':
        rf = fit_run8(run)
        text = report_text8(rf)
        print(text)
        if a.o:
            if rf.body is None:
                print('%s not written: %s' % (a.o, rf.why))
            else:
                with open(a.o, 'xb') as fh:
                    fh.write(rf.body)
                print('%s: %d bytes' % (a.o, len(rf.body)))
        if a.report:
            with open(a.report, 'w') as fh:
                if a.report.endswith('.json'):
                    json.dump(report_dict8(rf), fh, indent=1, sort_keys=True, allow_nan=False)
                else:
                    fh.write(text + '\n')
        return 0 if (rf.body is not None or not a.o) else 1
    rf = fit_run(run)
    text = report_text(rf)
    print(text)
    if a.o:
        body = build_body(**sections_from_run(run, gain_section(rf.fits)))
        with open(a.o, 'wb') as fh:
            fh.write(body)
        print('%s: %d bytes' % (a.o, len(body)))
    if a.report:
        with open(a.report, 'w') as fh:
            if a.report.endswith('.json'):
                json.dump(report_dict(rf), fh, indent=1, sort_keys=True)
            else:
                fh.write(text + '\n')
    return 0


if __name__ == '__main__':
    sys.exit(main())
