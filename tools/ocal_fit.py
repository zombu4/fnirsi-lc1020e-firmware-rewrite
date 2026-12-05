#!/usr/bin/env python3
"""ocal_fit.py - host-side gain fit of the own calibration area (the GAIN section
body) and the body builder for the OCAL_WRITE record.

Usage:
    python3 -I tools/ocal_fit.py RUNFILE [-o BODY] [--report FILE]

Python 3 standard library and numpy (D54 a: numpy in tools/ocal_fit.py and tools/ocal_run.py only; lc1020e.py never).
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

Revisions 8 .. 10c (OWN_CAL_DESIGN revision 8 / 8a / 8b / 8c for the tables and the record, 10 / 10a /
10b / 10c for the rest): a RUNFILE with "format": "ocal8", written by tools/ocal_run.py's collector, is
fitted by fit_run8 (the noise laws, the joint fit, the gates G0 .. G11, V-cal, G-P, G-B, G-below, G-D,
the re-measure lists, the body with section 6 OFFS and section 9 GAIN2, never section 1). The planner P
(plan_run) and the noise fit (noise_laws) serve the collector. Its keys:
    "format": "ocal8"
    "parts": {NAME: {"kind": "anchor" | "coverage" | "sum" | "capacitor", "value": ohms (farads for the
        capacitor), "uncertainty": relative 1-sigma (anchors), "sum_of": [A, B] (sums)}}
    "windows": one object per kept window: fi, bias (0 / 1 = 0.5 V), part, kind ("ladder", "top",
        "floor", "bisect": single parts; "sum", "cap", "h1"; "terminal" with part short / open and
        insertion), c5, c6, c8, lock (id), step (id: one OCAL_LEVEL epoch of one pair), sweep (0..3, -1
        outside the four sweeps), epoch, dir ("up" / "down" / ""), drive (V), round (0, re-measure
        rounds 1..), window, n, class (bit 0 resolved), ref_i (OCAL_RAW class byte bit 1), flags (0),
        znom_re, znom_im, a_v, a_i, s2v, s2i (OCAL_RAW sigma^2 as read), t (s, the window's time: the
        stays and 300 s blocks of R10c.4 item 3), pass ("N" survey, "L" level locks, "B" bias, "S" sums
        and capacitor, "D" drift set; default "L"), insertion (the part's insertion, integer or string;
        default 0)
    "autos": [{part, fi, bias, c5, c6, c8, a_v, a_i, level (V)}] the autoranged records per insertion
    "active_record": hex of the active record read with OCAL_READ (null without one)
    "remeasured": [fi] the frequencies of which a re-measurement round has run
    "terminal_not_steady": [{fi, target}] the terminals read as 'autoranged: not steady' (R10c.6 item 7)
    "gp_scale": [{fi, part, mag, pha}] the G-P scales of the run (R10c.8): per part, frequency and
        component the factor (>= 1) on the window part of the part's bias-0 single-part locks; Model10
        applies it everywhere V is formed (the planner, the final fit, V-cal, G4, every gate on V)
    "meta", "sections" as above; "collector": {capabilities, ...}
Every fi with single-part locks is fitted; its outcome: "written" (every gate passes), "pending" (a
gate fails: the re-measure list of R8b.4), "written with cuts" (after a re-measurement only G4 fails:
those zeta items keep no bit), "refused" (a gate still failing after the re-measurement, or G7, G10,
G-D at once), "not calibrated" (no locks). A fi not written carries its id-9 and id-6 blocks from the
active record together, or neither (R10c.12 ocal_fit item 4). With no fi written, -o writes nothing
(exit 1).
"""

import argparse
import bisect
import copy
import json
import math
import os
import struct
import sys
from operator import mul as _mul

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))   # under -I the script's directory is not on the path
import lc1020e as LC  # noqa: E402  (the record format: sections 6 OFFS and 9 GAIN2, parse_record; no serial port is opened)
import numpy as np  # noqa: E402  (D54 a)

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


def build_body(gain=None, meta=None, clip=None, settle=None, monitor=None, bias=None, offs=None, gain2=None):
    """The record body: the sections given, ascending ids, each checked by the value rules above.
    gain: the bytes of gain_section(); meta: (time u32, note str <= 28 ASCII); clip: [2][8] of (lo, hi);
    settle: [7][6] ms; monitor: (mask, [6 kV]); bias: u16 limit; offs: the 5848-byte body of section 6
    (lc1020e.offs_validate, the pair rule: id 1 or id 9 present, and lc1020e.offs_cross_ok); gain2: the
    1560-byte body of section 9 GAIN2 (lc1020e.gain2_build; lc1020e.gain2_validate, gain2_bias_ok against
    offs). A body holds id 1 or id 9, never both (R10a.8). A section left None is absent."""
    if gain is not None and gain2 is not None:
        raise ValueError('a body holds id 1 or id 9, never both (R10a.8)')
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
        if gain is None and gain2 is None:
            raise ValueError('section 6 without section 1 or 9 (the pair rule, index 0xFFFC)')
        bad = LC.offs_validate(offs)
        if bad is not None:
            raise ValueError('section 6 breaks a value rule (entry index 0x%04X)' % bad)
        if gain is not None:
            cr = LC.offs_cross_ok(offs, gain[4:])
        else:
            cr = LC.offs_cross_ok(offs, gain2, LC.SID_GAIN2)
        if cr is not None:
            raise ValueError('section 6 fi %d %s%d has a mask bit without its gain bits (index 0xFFFB)' % cr)
        out += _section(LC.SID_OFFS, offs)
    if gain2 is not None:
        bad = LC.gain2_validate(gain2)
        if bad is not None:
            raise ValueError('section 9 breaks a value rule (entry index %d)' % bad)
        bb = LC.gain2_bias_ok(gain2, offs)
        if bb is not None:
            raise ValueError('section 9 fi %d: bias valid without id 6 valid bit 1' % bb)
        out += _section(LC.SID_GAIN2, gain2)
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
        self.partial = False
        self.vendor_cells = []      # partial fit (revision 11): autoranged cells left on the vendor path
        self.notes = []             # partial fit: the residual ratios above RESID_K (reported, not blocking)
        self.after = []             # partial fit: per autoranged window, ln |F Znom| / arg against its anchor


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


def fit_frequency(fi, resistors, wins, partial=False):
    """Fit one frequency from its windows; see the module docstring. partial (OWN_CAL_DESIGN R11.2, the quick
    calibration): an autoranged cell without its four bits does not block the frequency; it is listed in
    vendor_cells (the firmware gives it the vendor path) and the frequency is written when one cell has all four."""
    ff = FreqFit(fi)
    ff.partial = bool(partial)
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
    # all-or-nothing: residuals, then the autoranged cells (partial: the residuals are notes, R11.2 item 3)
    for comp in COMPS:
        txt = []
        if ff.resid[comp]['all'] > RESID_K:
            txt.append('%s residual ratio %.3g > %g over the frequency' % (comp, ff.resid[comp]['all'], RESID_K))
        for lv, v in ff.resid[comp]['levels'].items():
            if v > RESID_K:
                txt.append('%s residual ratio %.3g > %g at level %d' % (comp, v, RESID_K, lv))
        (ff.notes if partial else ff.reasons).extend(txt)
    autos = sorted({(w.c8, w.c6, w.c5) for w in res if w.auto})
    if not autos:
        ff.reasons.append('no autoranged cell in the run')
    for (c8, c6, c5) in autos:
        miss = out.missing(c8, c6, c5)
        if miss and partial:
            ff.vendor_cells.append({'cell': [c8, c6, c5], 'missing': miss,
                                    'parts': sorted({w.target for w in res if w.auto and (w.c8, w.c6, w.c5) == (c8, c6, c5)})})
        elif miss:
            ff.bad_cells.append({'cell': [c8, c6, c5], 'missing': miss})
            ff.reasons.append('autoranged cell c8=%d c6=%d c5=%d lacks %s' % (c8, c6, c5, ', '.join(miss)))
    if partial and autos and len(ff.vendor_cells) == len(autos):
        ff.reasons.append('no autoranged cell has all four bits')
    if partial:
        av = {a['target']: a['value'] for a in anc['mag']}
        ap = {a['target']: a['value'] for a in anc['pha']}
        for w in res:
            f = out.product(w.c8, w.c6, w.c5) if w.auto else None
            if f is None or w.target not in av or w.target not in ap:
                continue
            z = f * w.z
            ff.after.append({'target': w.target, 'cell': [w.c8, w.c6, w.c5],
                             'mag_ppm': (math.log(abs(z)) - av[w.target]) * 1e6,
                             'pha_urad': (math.atan2(z.imag, z.real) - ap[w.target]) * 1e6})
    ff.ok = not ff.reasons
    ff.out = out if ff.ok else Factors()
    return ff


class RunFit(object):
    """fits: dict fi -> FreqFit for the frequencies that have windows."""

    def __init__(self):
        self.fits = {}


def fit_run(run):
    """Fit every frequency of a run dict (see the module docstring); a run whose plan has neighbours other than
    true (the quick calibration, OWN_CAL_DESIGN revision 11: 'c5' or false) is fitted in partial mode."""
    resistors, wins = parse_run(run)
    partial = run.get('collector', {}).get('plan', {}).get('neighbours', True) is not True
    rf = RunFit()
    for fi in range(6):
        w = [x for x in wins if x.fi == fi]
        if w:
            rf.fits[fi] = fit_frequency(fi, resistors, w, partial)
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
            'partial': ff.partial, 'vendor_cells': ff.vendor_cells, 'notes': ff.notes, 'after': ff.after,
        }
    return out


def report_text(rf):
    """The report as text lines."""
    lines = []
    for fi, ff in sorted(rf.fits.items()):
        lines.append('fi %d (%g Hz): %s, %d resistor windows' % (fi, FREQ_HZ[fi], 'GAIN written' if ff.ok else 'masks 0', ff.nwin))
        for r in ff.reasons:
            lines.append('  blocked: ' + r)
        for v in ff.vendor_cells:
            lines.append('  vendor path: cell c8=%d c6=%d c5=%d (%s) lacks %s'
                         % (tuple(v['cell']) + (', '.join(v['parts']), ', '.join(v['missing']))))
        for n in ff.notes:
            lines.append('  note (not blocking, quick calibration): ' + n)
        for a in ff.after:
            lines.append('  after: %s in cell c8=%d c6=%d c5=%d: %+.0f ppm, %+.0f urad against its anchor'
                         % ((a['target'],) + tuple(a['cell']) + (a['mag_ppm'], a['pha_urad'])))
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
# Revision 10c: the noise model and its law fit, the planner P, the fit with its gates, id 9 GAIN2
# and the body (OWN_CAL_DESIGN revisions 8 .. 8c for the tables and the record, 10, 10a, 10b and 10c
# for the rest; where they differ the later revision holds)
# =============================================================================================
#
# Model per frequency fi and component (re = ln magnitude "mag", im = phase "pha"), bias 0:
#     Z = K zeta[c8][c6] nu[c5] (sum V' / sum I') exp(-d_V[c5](A_V)) exp(+d_I[c6](A_I)) (1 +- b)
# d[ch][code](A) piecewise linear in s = 1000 / A on the 15 nodes of lc1020e.OFFS_NODES, node 2 (1141
# counts) 0 in every table (the gauge); b = sigma_ref^2 / (64 A_ref^2) the reference channel's noise
# term (R8c.4: + with I the reference, - with V). A_V, A_I are nominal amplitudes (R10a.5 item 1): the
# lock's drive x its cell's mean gain A / drive over all the cell's locks of that frequency and bias.
#
# Variance of a lock mean (R10c.4): f_w[part] x the window formula / w (window_var), plus the step
# part s^2(x) = c + exp(a + p (ln x - centre)) of every law the data does not reject (the envelope,
# the largest), plus a random effect per block (a stay cut every BLOCK_S seconds) and one per (part,
# insertion). The random effects enter every GLS through the mixed-model equations (Gls10), so the
# fixed effects get the GLS of the full covariance without a dense n x n matrix.
#
# Stage 1 ('free', G2 / G3): y = k[part, c8, c5, c6] + d_V - d_I. The written correction ('struct'):
# y = x[part] - ln zeta[c8][c6] - ln nu[c5] + d_V - d_I, the anchors' x as priors (ANCHOR_K rule);
# the written zeta, nu and nodes come from this joint fit, and G4 judges its covariance with the
# anchors held (ANCHOR_FIXED), so the gate judges exactly the correction the record carries [J].

NODES8 = LC.OFFS_NODES
NK = LC.OFFS_K
GAUGE8 = LC.OFFS_GAUGE
S_NODE = tuple(1000.0 / a for a in NODES8)          # increasing
STAGE1_KINDS = ('ladder', 'top', 'floor', 'bisect')  # the single parts' locks (R8.3, R8b.2 item 3)
OTHER_KINDS = ('sum', 'cap', 'h1')
PART_KINDS = ('anchor', 'coverage', 'sum', 'capacitor')
PASSES = ('N', 'L', 'B', 'S', 'D')  # survey, level (round 2), bias, sums / terminals, drift set (R10c.12 ocal_run 10)
ROUND1_KINDS = ('top', 'floor', 'bisect')   # read once per frequency in round 1 (R10c.3 item 5)
BAND8 = (620.0, 2040.0)      # in-band amplitudes (R8b.2 item 3)
ALPHA = 0.01                 # family-wise level of every Sidak threshold and p-value gate (R8.6 item 4)
Q99 = 0.99                   # the error bound's probability (D50)
LIM_RMS = 100e-6             # G4 / P: 0.99 quantile of the rms over the in-band plan points (R10b.3 item 1)
LIM_MAX = 333e-6             # G4 / P: 0.99 quantile of the max over the grid (R10b.3 item 1)
MC_DRAWS = 4000              # Monte Carlo draws of the fit's or the plan's covariance (R10a.6 G4)
MC_SEED = 7                  # numpy generator seed of every Monte Carlo (a4 / b1_plan)
MC_CHUNK = 500               # draws per matrix product (memory)
G1_MIN = 15                  # G1: contrasts and within-lock pairs per (part, frequency, component) (R10c.8)
BELOW_DOF_MIN = 15           # G-below: pure-error dof of the below-band points (R10b.5 G1)
G6_LIM = 300e-6              # G6 per point (R8.6 G6)
DL_MIN = 4.8                 # a law whose REML logL lies more than this below the best is rejected (R10c.4 item 4)
LAWS = ('const', 'drive', 'V', 'I', 'VI')
LAW_COVS = {'const': (), 'drive': (0,), 'V': (1,), 'I': (2,), 'VI': (1, 2)}   # columns of (ln drive, ln V, ln I)
SEP_MIN = math.log(1.1)      # [J] two parts separate the laws when their ln V_DUT / volt and ln I_DUT / volt
                             # both differ by more than this (G1: "different V_DUT / I_DUT per volt")
BLOCK_S = 300.0              # a block: a stay cut into pieces of at most this many seconds (R10c.4 item 3)
WIN_RULE_K = 6.0             # window rule: |y - median| > 6 sqrt(f_w var) is not kept, locks of >= 3 (R10a.4 item 5)
VAR_LIMS = (1e-16, 1e-2)     # REML: every variance parameter inside these bounds (relative units squared)
EXP_LIMS = (-8.0, 8.0)       # REML: the law exponents p (q3f analyse.py P_LO, P_HI)
JOINT_STARTS = 3             # REML: law VI fitted from this many best grid points (its profile can have two maxima)
SCAN_GTOL = 1e-4             # REML: projected-gradient tolerance of the exponent grid's fits (the joint fit: 1e-7)
WS = (1, 2, 4, 8, 18)        # P: windows per candidate lock (R10a.4 item 2)
RIDGE = 1.0                  # P: prior N(0, 1) in ln units on every fixed parameter (R10b.3 item 2)
T_WIN = 1.039                # s per further window (R9a.7)
T_LOCK_FI = {0: 1.309, 1: 1.413, 2: 1.434}   # s per lock with its restart (R10c.11, R10c.12 ocal_run item 1)
T_LOCK_DEF = 1.434           # the other frequencies until the run's own cadence exists
T_LOCK_BIAS_FI = {0: 1.200 + 0.344, 1: 1.220 + 0.356}   # bias 0.5 V lock with its restart (R10c.11)
T_LOCK_BIAS_DEF = 1.241 + 0.356
FI_CAP_S = 86400.0           # P: at most 24 h of meter time per frequency (R10c.5)
MAX_ADD = 80000              # P: at most this many added locks per plan (b1_plan max_add)
BOUND_EVERY = 1000           # P: the information bound (_plan_bound) at the first step and every this many locks
BOUND_MARGIN = 1.01          # P: a bound proves the target out of reach only above target^2 x this [J: rounding]
BIAS_MAX = 4000              # P: at most this many bias locks per frequency and component (a7 bias_plan nmax)
GAIN2_LSB = 4e-6             # id 9 item LSB at e 0 (R10c.10)
GAIN2_E_MAX = 3
GAIN2_K_LN3 = 21660          # floor(ln 2 / 32e-6), q3h/h4_limits.out
GAIN2_K_ARG3 = 32724         # floor((pi / 3) / 32e-6)
BIAS2_LSB = 1e-6             # id 9 bias item LSB at e 0 (R10a.8)
BIAS2_E_MAX = 7
BIAS2_LIM = 127              # [J] an i8 item within -127 .. 127 (-128 left out as -32768 is for the gains)
GD_FAMILY = 12               # G-D: six frequencies x two components (R10c.7 item 2)
G10_LO = 875.0               # G10 low end of the codes that step (R10c.9 item 3); 808.4 at 100 kHz
G10_LO_100K = 808.4
G10_TOP_0 = 2030.0           # V0 and I0 up to the top steps
G10_TOP = 1800.0             # every other code-channel
BOTTOM_A = 625.0             # V7, I7, I3 from their bottom step (R10c.3 item 5)
BOTTOM_CODES = (('V', 7), ('I', 7), ('I', 3))
TOP_TOL = 0.01               # [J, ocal_fit] an extent end may miss its G10 end by this fraction
NEED_MID = 44.1              # lowest amplitude a middle code can read (R8b.1 item 4); ocal_run's listing
NEED_K = 0.56                # V7 / I7: 0.56 sigma of the code (R8c.6 item 3)
NEED_TOP = 2030.0            # top of the needed range: the targeted step's 2030 counts (R8b.2 item 3)
NEED_TOP_V0 = 1054.0         # V c5 0 reads at most V0 x 0.6 = 1054 (R8b.1 item 3)
LEV_TOL = 1e-6               # [J] a point whose residual variance is below this fraction of its own has
                             # leverage 1: no studentized residual
EIG_TOL = 1e-9               # [J] an eigenvalue of the scaled normal matrix below this fraction of the largest
                             # is a null direction (as RANK_TOL)
REF_B_MAX = 1.0 / 16.0       # no reference term when b exceeds this (the reference's S/N 8 A / sigma below 4)
                             # or is not finite: the firmware's rule as PROTOCOL.md 16.1 states it
ANCHOR_FIXED = 1e-7          # G4: the anchors held at their values (the part values' own uncertainty is the
                             # absolute accuracy, R8a.2, not the correction's determination)
FLOOR_S2 = 1.0 / 12.0        # quantiser floor of a residual variance (meas.s 1281, as ocal_run.FLOOR)
N0_ASSUMED = {('V', 0): 7.75, ('V', 1): 7.75, ('V', 2): 8.12, ('V', 3): 19.71, ('V', 4): 42.16,
              ('V', 5): 140.39, ('V', 6): 140.39 * 3.33, ('V', 7): 140.39 * 3.33 ** 2, ('I', 0): 11.28,
              ('I', 1): 11.28, ('I', 2): 18.09, ('I', 3): 34.58, ('I', 4): 12.65, ('I', 5): 34.58,
              ('I', 6): 34.58, ('I', 7): 34.58}   # for a code the run has not read (R8b.1 "From the data", labelled there)
NACQ_PLAN = 479              # acquisitions per window of a predicted candidate (R8b.2 item 4)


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


def f_ppf(p, d1, d2):
    """f with P(F(d1, d2) <= f) = p (bisection on f_sf over [0, 1e6], 200 halvings)."""
    lo, hi = 0.0, 1e6
    for _ in range(200):
        mid = 0.5 * (lo + hi)
        if 1.0 - f_sf(mid, d1, d2) < p:
            lo = mid
        else:
            hi = mid
    return 0.5 * (lo + hi)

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
    sweep, epoch, dir, drive, round, pas (pass 'N' / 'L' / 'B' / 'S' / 'D'), ins (the part's insertion),
    lock, t (mean window time, s), stay, block ((stay, piece): R10c.4 item 3), w (windows), av, ai (the
    nominal amplitudes once nominal() ran; av_m, ai_m the means as read), y {'mag', 'pha'}, var (the
    window formula of the lock mean, before f_w), wy {'mag': [...], 'pha': [...]}, wvar [...], wins
    (the window dicts)."""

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
        pas = str(w.get('pass', 'L'))
        # the lock's insertion: ocal_run writes the insertion index as 'ins' on every lock window (each
        # insertion of a part its own: round 1, round 2, the end 1K); 'insertion' is the part's label
        # (0 for every single part), kept for run files without 'ins'
        ins = w['ins'] if 'ins' in w else w.get('insertion', 0)
        if pas not in PASSES or not isinstance(ins, (int, str)):
            raise ValueError('window %r: pass one of %s, insertion an integer or a string' % (w, PASSES))
        lid = int(w['lock'])
        lk = locks.get(lid)
        sig = (fi, bias, w['part'], w['kind'], c8, c5, c6, int(w['step']), int(w['sweep']), int(w['epoch']),
               w['dir'], float(w['drive']), int(w.get('round', 0)), pas, ins)
        if lk is None:
            lk = locks[lid] = Lock8()
            (lk.fi, lk.bias, lk.part, lk.kind, lk.c8, lk.c5, lk.c6, lk.step, lk.sweep, lk.epoch, lk.dir, lk.drive,
             lk.round, lk.pas, lk.ins) = sig
            lk.lock = lid
            lk.pair = (lk.part, lk.c8)
            lk.wins = []
            lk.sig = sig
        elif lk.sig != sig:
            raise ValueError('lock %d: its windows differ in %r / %r' % (lid, lk.sig, sig))
        d = {k: w[k] for k in W_FIELDS}
        d['t'] = float(w.get('t', 0.0))
        if not math.isfinite(d['t']):
            raise ValueError('window %r: t not finite' % (w,))
        lk.wins.append(d)
    out = []
    for lid in sorted(locks):
        lk = locks[lid]
        lk.ref_term = ref_term
        _lock_means(lk)
        out.append(lk)
    _stays(out)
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
    r8.not_steady = [(int(x['fi']), str(x['target'])) for x in run.get('terminal_not_steady', [])]
    r8.gps = {}
    for x in run.get('gp_scale', []):
        sc = {c: float(x[c]) for c in COMPS}
        if not all(math.isfinite(v) and v >= 1.0 for v in sc.values()):
            raise ValueError('gp_scale %r: each component a finite factor >= 1' % (x,))
        r8.gps.setdefault(int(x['fi']), {})[str(x['part'])] = sc
    r8.prep = {}
    return r8


def _lock_means(lk):
    """The lock's means from its window dicts lk.wins (window_y with the lock's ref_term rule)."""
    ys = [window_y(w, lk.ref_term) for w in lk.wins]
    vs = [window_var(w) for w in lk.wins]
    n = len(ys)
    lk.w = n
    lk.wy = {'mag': [y[0] for y in ys], 'pha': [y[1] for y in ys]}
    lk.y = {'mag': sum(lk.wy['mag']) / n, 'pha': sum(lk.wy['pha']) / n}
    lk.wvar = vs
    lk.var = sum(vs) / (n * n)
    lk.av = lk.av_m = sum(w['a_v'] for w in lk.wins) / n
    lk.ai = lk.ai_m = sum(w['a_i'] for w in lk.wins) / n
    lk.t = sum(w['t'] for w in lk.wins) / n


def _stays(locks):
    """Stay and block of every lock (R10c.3 item 3, R10c.4 item 3): in the order of the lock ids (the
    collector's lock counter, one per lock, carried over a resume) a stay is a run of consecutive locks of
    one (frequency, bias, part, insertion), i.e. it ends at every LCR_SET change and at every other part's
    lock; a block is a stay cut every BLOCK_S seconds from its first lock. OCAL_LEVEL restarts are no cut
    points (their effect is per lock). Not in the order of the times: they are the session's clock, which a
    resumed run starts again, so by time its locks interleaved with the earlier session's (h_off_resume:
    points split over blocks, the block variance estimable where the uninterrupted run has it not)."""
    stay, prev, t0 = -1, None, 0.0
    for lk in sorted(locks, key=lambda l: l.lock):
        key = (lk.fi, lk.bias, lk.part, lk.ins)
        if key != prev:
            stay += 1
            prev, t0 = key, lk.t
        lk.stay = stay
        lk.block = (stay, int(math.floor((lk.t - t0) / BLOCK_S)))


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


def plan_var(c5, c6, av, ai, n0, nacq=NACQ_PLAN):
    """One window's relative variance at (av, ai) from the noise floors n0 (N0_ASSUMED where not read)."""
    return (n0.get(('V', c5), N0_ASSUMED[('V', c5)]) / (64.0 * nacq * av * av)
            + n0.get(('I', c6), N0_ASSUMED[('I', c6)]) / (64.0 * nacq * ai * ai))


def chi2_ppf(p, k):
    """x with P(chi2_k <= x) = p (bisection on chi2_sf over [0, 10 k + 200], 200 halvings)."""
    lo, hi = 0.0, 10.0 * k + 200.0
    for _ in range(200):
        mid = 0.5 * (lo + hi)
        if 1.0 - chi2_sf(mid, k) < p:
            lo = mid
        else:
            hi = mid
    return 0.5 * (lo + hi)


def _median(v):
    s = sorted(v)
    n = len(s)
    return 0.5 * (s[(n - 1) // 2] + s[n // 2])


# --- nominal amplitudes, f_w, the window rule (R10a.5 item 1, R10c.4 item 1, R10a.4 item 5) ------

def nominal(locks):
    """Nominal amplitudes (R10a.5 item 1): per (fi, bias, part, c8, c5, c6) the cell's mean gain A / drive
    over its locks; each lock's av, ai = its drive x that gain (a lock without a drive keeps its means as
    read). Also lk.lx = (ln drive, ln V_DUT, ln I_DUT) with V_DUT = A_V / 2^c5 and I_DUT = A_I / (2^c6
    10^c8) (R10c.4 item 2)."""
    g = {}
    for lk in locks:
        if lk.drive > 0.0:
            a = g.setdefault((lk.fi, lk.bias, lk.part, lk.c8, lk.c5, lk.c6), [0.0, 0.0, 0])
            a[0] += lk.av_m / lk.drive
            a[1] += lk.ai_m / lk.drive
            a[2] += 1
    for lk in locks:
        a = g.get((lk.fi, lk.bias, lk.part, lk.c8, lk.c5, lk.c6))
        if lk.drive > 0.0 and a is not None:
            lk.av = lk.drive * a[0] / a[2]
            lk.ai = lk.drive * a[1] / a[2]
        else:
            lk.av, lk.ai = lk.av_m, lk.ai_m
        v = lk.av / 2 ** lk.c5
        i = lk.ai / (2 ** lk.c6 * 10 ** lk.c8)
        lk.lx = (math.log(lk.drive) if lk.drive > 0.0 else 0.0, math.log(v), math.log(i))


def part_fw(locks):
    """f_w per part and component from the part's own within-lock pairs, median-based (R10a.2 item 6,
    R10c.4 item 1): per lock of two or more windows r = s^2 / (mean window formula), s^2 the windows'
    sample variance; f_w = median(r) / (median of chi2_d / d), d the part's median w - 1. Returns
    ({part: {comp: f_w}}, {part: within-lock dof}, [parts given the pooled value: no lock of two
    windows]); with no such lock at all every part gets 1.0."""
    rat, dof, dl = {}, {}, {}
    for lk in locks:
        if lk.w < 2:
            continue
        vbar = sum(lk.wvar) / lk.w
        for comp in COMPS:
            ys = lk.wy[comp]
            m = sum(ys) / lk.w
            rat.setdefault((lk.part, comp), []).append(sum((y - m) ** 2 for y in ys) / (lk.w - 1) / vbar)
        dof[lk.part] = dof.get(lk.part, 0) + lk.w - 1
        dl.setdefault(lk.part, []).append(lk.w - 1)
    out, fallback = {}, []
    pooled = {}
    if dl:
        d_all = int(round(_median([d for v in dl.values() for d in v])))
        for comp in COMPS:
            r = [x for (p, c), v in rat.items() if c == comp for x in v]
            pooled[comp] = _median(r) / (chi2_ppf(0.5, d_all) / d_all)
    for part in sorted({lk.part for lk in locks}):
        if part in dl:
            d = int(round(_median(dl[part])))
            med = chi2_ppf(0.5, d) / d
            out[part] = {comp: _median(rat[(part, comp)]) / med for comp in COMPS}
        else:
            out[part] = {comp: pooled.get(comp, 1.0) for comp in COMPS}
            fallback.append(part)
    return out, dof, fallback


def part_fw_pooled(locks, part):
    """G-P's f_w of one part (R10c.8): the pooled within-lock ratio sum over the part's locks of two or more
    windows of (w - 1) s^2 / (mean window formula), divided by the sum of (w - 1). With the windows normal of
    variance f_w x their formula it is f_w chi2_d / d, d the sum of (w - 1): the F form of G-P's quantile
    holds with d2 = d. (part_fw's median is robust but inefficient: on 24 locks of two windows its
    variance is that of chi2 on 8.3 dof, `scratchpad/q5s/mc1.log`.) Returns ({comp: f_w}, d) or (None, 0)."""
    num, d = {c: 0.0 for c in COMPS}, 0
    for lk in locks:
        if lk.part != part or lk.w < 2:
            continue
        vbar = sum(lk.wvar) / lk.w
        for comp in COMPS:
            ys = lk.wy[comp]
            m = sum(ys) / lk.w
            num[comp] += sum((y - m) ** 2 for y in ys) / vbar
        d += lk.w - 1
    if d == 0:
        return None, 0
    return {c: num[c] / d for c in COMPS}, d


def window_rule(locks, fw):
    """R10a.4 item 5: in a lock of three or more windows a window with |y - the lock's median| above
    WIN_RULE_K sqrt(f_w x its formula variance), in either component, is not kept; the lock's means are
    taken again. Returns the number of windows not kept."""
    out = 0
    for lk in locks:
        if lk.w < 3:
            continue
        f = fw.get(lk.part)
        if f is None:
            continue
        med = {c: _median(lk.wy[c]) for c in COMPS}
        keep = [w for k, w in enumerate(lk.wins)
                if all(abs(lk.wy[c][k] - med[c]) <= WIN_RULE_K * math.sqrt(f[c] * lk.wvar[k]) for c in COMPS)]
        if keep and len(keep) < lk.w:
            out += lk.w - len(keep)
            lk.wins = keep
            av, ai = lk.av, lk.ai
            _lock_means(lk)
            lk.av, lk.ai = av, ai
    return out


class Prep10(object):
    """The locks of one frequency as every revision-10c step reads them: l0 (bias 0 single-part locks,
    drift set left out), ld (the drift set, pass 'D'), l1 (bias 0.5 V single-part locks), sums, caps,
    fw / fw_dof / fw_fallback (bias 0), fw1 (bias 0.5 V, the bias-0 value where a part has no pair),
    rule (windows the window rule did not keep)."""


def prep10(r8, fi):
    """Prep10 of fi, computed once per Run8 (nominal amplitudes, f_w, the window rule, f_w again)."""
    if fi in r8.prep:
        return r8.prep[fi]
    P = Prep10()
    mine = [l for l in r8.locks if l.fi == fi]
    nominal(mine)
    singles = [l for l in mine if l.kind in STAGE1_KINDS]
    b0 = [l for l in singles if l.bias == 0]
    fw, _, _ = part_fw(b0)
    P.rule = window_rule(b0, fw)
    nominal(mine)
    P.fw, P.fw_dof, P.fw_fallback = part_fw(b0)
    P.l0 = [l for l in b0 if l.pas != 'D']
    P.ld = [l for l in b0 if l.pas == 'D']
    pool = {c: (_median([v[c] for v in P.fw.values()]) if P.fw else 1.0) for c in COMPS}
    P.l1 = [l for l in singles if l.bias == 1]
    f1, _, fb1 = part_fw(P.l1)
    P.fw1 = {p: (P.fw.get(p, pool) if p in fb1 else v) for p, v in f1.items()}
    P.sums = [l for l in mine if l.kind == 'sum' and l.bias == 0]
    fs, _, fbs = part_fw(P.sums)
    P.fws = {p: (pool if p in fbs else v) for p, v in fs.items()}
    P.caps = [l for l in mine if l.kind == 'cap']
    r8.prep[fi] = P
    return P


# --- the noise laws (R10c.4 items 2 .. 6; q3f analyse.py fit_law with a floor, blocks, insertions) -----

class NoiseData(object):
    """One frequency's and component's locks for the law fit: y (lock means), wv (window part f_w x the
    window formula), X3 (ln drive, ln V_DUT, ln I_DUT), the fixed effects (one mean per point (part, c8,
    c5, c6, drive)), the random effects (blocks; insertions only when a part has two or more)."""

    def __init__(self, locks, fw, comp, scale=None):
        pts, bls, ins = {}, {}, {}
        self.n = len(locks)
        self.y = np.array([l.y[comp] for l in locks])
        self.wv = np.array([fw[l.part][comp] * l.var * (scale.get(l.part, 1.0) if scale else 1.0) for l in locks])
        self.X3 = np.array([l.lx for l in locks]).reshape(-1, 3)
        self.pt = np.array([pts.setdefault((l.part, l.c8, l.c5, l.c6, round(l.drive, 7)), len(pts)) for l in locks],
                           dtype=int)
        self.bl = np.array([bls.setdefault(l.block, len(bls)) for l in locks], dtype=int)
        self.npt, self.nb = len(pts), len(bls)
        per = {}
        for l in locks:
            per.setdefault(l.part, set()).add(l.ins)
        self.has_ins = any(len(v) >= 2 for v in per.values())
        self.ins = np.array([ins.setdefault((l.part, l.ins), len(ins)) for l in locks], dtype=int)
        self.ni = len(ins) if self.has_ins else 0
        # the block variance is estimable only when some point has locks in two blocks: with every point inside
        # one block the block columns lie in the span of the point means, Hs's block part is diag(1 / gb) and
        # its log det cancels nb log gb in ll, so the REML likelihood does not depend on gb at all
        # The same holds block by block: a block none of whose points has locks in another block (a pure block)
        # has B's column equal to its Z'WZ entry point by point, so its row and column of Hs are 1 / gb and 0
        # elsewhere, its right side is 0 and its log det cancels log gb: ll and its gradient are the same without
        # it. Only the linked blocks (holding a point read in two or more blocks) are carried (round 2's new
        # points read inside one block of their own drop out: 234 blocks of a captured round-2 fit).
        spread = {}
        for p, b in zip(self.pt.tolist(), self.bl.tolist()):
            spread.setdefault(p, set()).add(b)
        linked = sorted({b for s in spread.values() if len(s) >= 2 for b in s})
        self.b_est = bool(linked)
        # the random columns ll carries: the linked blocks, then the insertions; per lock its columns (entries),
        # the non-zeros (point, column) of B = X' W Z (pairs), the lock-level column pairs of Z' W Z and, per
        # point, every ordered pair of its B non-zeros (B' D^-1 B)
        self.nbe = len(linked)
        self.q = q = self.nbe + self.ni
        bcol = np.full(self.nb, -1, dtype=int)
        bcol[linked] = np.arange(self.nbe)
        lb_col = bcol[self.bl]
        hb = np.flatnonzero(lb_col >= 0)                     # the locks in a linked block
        ent = [(hb, lb_col[hb])] if self.nbe else []
        if self.ni:
            ent.append((np.arange(self.n), self.nbe + self.ins))
        e_lock = np.concatenate([a for a, _ in ent]) if ent else np.zeros(0, int)
        e_col = np.concatenate([c for _, c in ent]) if ent else np.zeros(0, int)
        self.e_lock, self.e_col = e_lock, e_col
        pk = self.pt[e_lock] * max(q, 1) + e_col
        upk, self.e_pair = np.unique(pk, return_inverse=True)
        self.e_pair = self.e_pair.reshape(-1)
        self.p_pt, self.p_col = upk // max(q, 1), upk % max(q, 1)
        zl, zi = [], []
        for a1, c1 in ent:
            for a2, c2 in ent:
                both = np.intersect1d(a1, a2, assume_unique=True)      # the locks with both columns
                col1 = np.full(self.n, -1, dtype=int)
                col1[a1] = c1
                col2 = np.full(self.n, -1, dtype=int)
                col2[a2] = c2
                zl.append(both)
                zi.append(col1[both] * q + col2[both])
        self.zz_lock = np.concatenate(zl) if zl else np.zeros(0, int)
        self.zz_ix = np.concatenate(zi) if zi else np.zeros(0, int)
        byp = {}
        for k, p in enumerate(self.p_pt.tolist()):
            byp.setdefault(p, []).append(k)
        mi, mj = [], []
        for ks in byp.values():
            for a in ks:
                for b in ks:
                    mi.append(a)
                    mj.append(b)
        self.m_i, self.m_j = np.array(mi, dtype=int), np.array(mj, dtype=int)
        self.m_pt = self.p_pt[self.m_i] if len(mi) else np.zeros(0, int)
        self.m_ix = self.p_col[self.m_i] * q + self.p_col[self.m_j] if len(mi) else np.zeros(0, int)
        # for ll_grad, per lock the random columns its point's B row holds (they include the lock's own): l_pair
        # the pair index (len(p_pt) for padding, a 0 there), l_col the column, l_z the lock's Z entry (0 / 1)
        m = max([len(v) for v in byp.values()] or [1])
        npair = len(self.p_pt)
        self.l_pair = np.full((self.n, m), npair, dtype=int)
        self.l_col = np.zeros((self.n, m), dtype=int)
        self.l_z = np.zeros((self.n, m))
        zset = {}
        for i, c in zip(e_lock.tolist(), e_col.tolist()):
            zset.setdefault(i, set()).add(c)
        for i, p in enumerate(self.pt.tolist()):
            for a, k in enumerate(byp.get(p, [])):
                c = int(self.p_col[k])
                self.l_pair[i, a], self.l_col[i, a] = k, c
                self.l_z[i, a] = 1.0 if c in zset.get(i, ()) else 0.0
        self.ok = self.n > self.npt
        mult = np.bincount(self.pt, minlength=self.npt)
        r = self.y - np.bincount(self.pt, self.y, minlength=self.npt)[self.pt] / mult[self.pt]
        # ll on the residuals from the point means: REML does not change when y moves inside the span of the
        # point means (P X = 0), and the raw means (|y| up to about 16 against variances near 1e-9) lose about
        # 1e-2 of logL to rounding in y'Wy - beta'X'Wy, which no optimiser tolerance can see through
        self.y = r
        dof = self.n - self.npt
        s0 = (float(np.sum(r * r)) / dof - float(np.mean(self.wv))) if dof > 0 else 0.0
        self.s0 = max(s0, 1e-12)

    def ll_grad(self, dvar, gb, gp):
        """REML log-likelihood ll (up to a constant) with the diagonal dvar and the random variances: -1/2 (log
        det V + log det X'V^-1 X + r'V^-1 r) with V = diag(dvar) + Z G Z', through the mixed-model equations
        with the point means eliminated (B, D = X'WX diagonal, Hs = Z'WZ + G^-1 - B'D^-1 B), in sparse form.
        Without estimable blocks they are left out: their part of Hs is then diag(1 / gb) exactly, its log det
        cancels nb log gb and their part of the right side is 0, so ll is the same without them.
        Returns ll and its gradient: (ll, d ll / d dvar (per lock), d ll / d gb, d ll / d gp); (-inf, None, 0,
        0) when Hs is not positive definite. With P = V^-1 - V^-1 X (X'V^-1 X)^-1 X'V^-1 and e = P y:
        d ll / d dvar_i = -1/2 (P_ii - e_i^2), where e = W (y - X beta - Z u) (beta, u the solution of the
        mixed-model equations C) and P_ii = W_i - W_i^2 t_i'C^-1 t_i, t_i = lock i's row of [X Z]; with the
        point means eliminated t_i'C^-1 t_i = 1 / D_p + (z_i - B_p / D_p)' Hs^-1 (z_i - B_p / D_p). For a
        random variance g over m columns d ll / d g = -1/2 (m / g - (tr Hs^-1 over its columns + u'u) / g^2)."""
        W = 1.0 / dvar
        q, npt, pt = self.q, self.npt, self.pt
        Wy = W * self.y
        Dp = np.bincount(pt, W, minlength=npt)
        by = np.bincount(pt, Wy, minlength=npt)
        ld = float(np.sum(np.log(dvar))) + float(np.sum(np.log(Dp)))
        quad = float(Wy @ self.y)
        dp = by / Dp
        if not q:
            e = W * (self.y - dp[pt])
            Pii = W - W * W / Dp[pt]
            return -0.5 * (ld + quad - float(by @ dp)), -0.5 * (Pii - e * e), 0.0, 0.0
        wp = np.bincount(self.e_pair, W[self.e_lock], minlength=len(self.p_pt))
        Zy = np.bincount(self.e_col, Wy[self.e_lock], minlength=q)
        ZZ = np.bincount(self.zz_ix, W[self.zz_lock], minlength=q * q)
        M = np.bincount(self.m_ix, wp[self.m_i] * wp[self.m_j] / Dp[self.m_pt], minlength=q * q)
        g = np.concatenate([np.full(self.nbe, gb), np.full(self.ni, gp)])
        Hs = (ZZ - M).reshape(q, q) + np.diag(1.0 / g)
        try:
            Lc = np.linalg.cholesky(Hs)
        except np.linalg.LinAlgError:
            return -np.inf, None, 0.0, 0.0
        Hi = np.linalg.inv(Hs)
        rhs = Zy - np.bincount(self.p_col, wp * dp[self.p_pt], minlength=q)
        u = Hi @ rhs
        beta = dp - np.bincount(self.p_pt, wp * u[self.p_col], minlength=npt) / Dp
        quad -= float(beta @ by) + float(u @ Zy)
        ld += self.nbe * math.log(gb) + self.ni * math.log(gp) + 2.0 * float(np.sum(np.log(np.diag(Lc))))
        lc = self.l_col
        e = W * (self.y - beta[pt] - np.sum(self.l_z * u[lc], axis=1))
        dl = self.l_z - np.append(wp, 0.0)[self.l_pair] / Dp[pt][:, None]       # z_i - B_p / D_p, sparse
        hq = np.einsum('ia,iab,ib->i', dl, Hi[lc[:, :, None], lc[:, None, :]], dl)
        Pii = W - W * W * (1.0 / Dp[pt] + hq)
        nb, dgb, dgp = self.nbe, 0.0, 0.0
        if nb:
            dgb = -0.5 * (nb / gb - (float(np.trace(Hi[:nb, :nb])) + float(u[:nb] @ u[:nb])) / gb ** 2)
        if self.ni:
            dgp = -0.5 * (self.ni / gp - (float(np.trace(Hi[nb:, nb:])) + float(u[nb:] @ u[nb:])) / gp ** 2)
        return -0.5 * (ld + quad), -0.5 * (Pii - e * e), dgb, dgp


def _qn_max(fg, x0, lo, hi, it=400, gtol=1e-7):
    """Maximise f on the box [lo, hi] by projected quasi-Newton (BFGS on the free variables, a variable at a
    bound with its gradient pointing out held there; the inverse-Hessian estimate lives on the free variables
    and starts again, scaled by the last s'y / y'y, whenever the free set changes; backtracking line search
    with the Armijo condition). fg(x) returns (f, gradient); f may be -inf (the step is shortened). Stops
    when the projected gradient's largest entry is below gtol or a step no longer changes x. Returns
    (x, f(x))."""
    lo, hi = np.asarray(lo, float), np.asarray(hi, float)
    x = np.clip(np.asarray(x0, float), lo, hi)
    f, g = fg(x)
    if not np.isfinite(f):
        return x, f
    n = len(x)
    H, prev, gam = None, None, 1.0
    for _ in range(it):
        free = ~(((x <= lo) & (g < 0)) | ((x >= hi) & (g > 0)))
        if not np.any(free) or np.max(np.abs(g[free])) < gtol:
            break
        idx = np.flatnonzero(free)
        if prev is None or not np.array_equal(free, prev):
            H, prev = gam * np.eye(len(idx)), free
        d = np.zeros(n)
        d[idx] = H @ g[idx]
        if d @ g <= 0.0:
            H = gam * np.eye(len(idx))
            d[idx] = gam * g[idx]
        m = np.max(np.abs(d))
        if m > 2.0:
            d *= 2.0 / m
        t, ok = 1.0, False
        for _ls in range(50):
            xn = np.clip(x + t * d, lo, hi)
            fn, gn = fg(xn)
            if np.isfinite(fn) and fn >= f + 1e-4 * float(g @ (xn - x)):
                ok = True
                break
            t *= 0.5
        if not ok:
            break
        # the full step still climbing as steeply (curvature condition of Wolfe not met: f nearly linear along
        # d, where BFGS learns no curvature): double the step while f rises
        while t == 1.0 or t > 1.5:
            if float(gn @ d) <= 0.9 * float(g @ d) or 2.0 * t * float(np.max(np.abs(d))) > 64.0:
                break
            x2 = np.clip(x + 2.0 * t * d, lo, hi)
            if np.array_equal(x2, xn):
                break
            f2, g2 = fg(x2)
            if not np.isfinite(f2) or f2 <= fn:
                break
            t, xn, fn, gn = 2.0 * t, x2, f2, g2
        s, yv = (xn - x)[idx], (g - gn)[idx]
        sy = float(s @ yv)
        if sy > 1e-12 * float(np.sqrt((s @ s) * (yv @ yv))) and sy > 0.0:
            r = 1.0 / sy
            A = np.eye(len(idx)) - r * np.outer(s, yv)
            H = A @ H @ A.T + r * np.outer(s, s)
            gam = sy / float(yv @ yv)
        moved = np.max(np.abs(xn - x))
        x, f, g = xn, fn, gn
        if moved < 1e-12:
            break
    return x, f


_LV = (math.log(VAR_LIMS[0]), math.log(VAR_LIMS[1]))


def _clip_lv(v):
    return min(max(v, _LV[0]), _LV[1])


def fit_law(nd, law):
    """REML fit of one law on NoiseData nd (q3f analyse.py fit_law, extended): s^2(x) = c + exp(a + p
    (ln x - centre)), 'const' c alone; besides the law the floor c, the block variance and (when a part
    has two insertions) the insertion variance are free. The exponents are scanned on a grid with the other
    parameters (their logarithms) maximised at each grid point (from the previous point's and a fixed cold
    start), then everything is maximised together from the best grid point (one exponent inside the
    neighbouring grid points) or the JOINT_STARTS best (two exponents, inside EXP_LIMS); all by projected
    quasi-Newton on the analytic gradient (NoiseData.ll_grad). The standard errors are the curvature of
    the profile by differences of step 0.05. Returns {'law', 'p', 'se', 'll', 'c', 'a', 'sb2', 'sp2',
    'centre', 'edge'} or None."""
    if not nd.ok:
        return None
    cols = LAW_COVS[law]
    centre = nd.X3.mean(axis=0)
    ls0 = math.log(nd.s0)
    state = {'th': None}

    def unpack(th):
        th = [_clip_lv(v) for v in th]
        a = th[0] if cols else None
        k = 1 if cols else 0
        lc = th[k]
        k += 1
        lb = _LV[1]                              # not estimable (NoiseData.b_est): the likelihood is flat in it
        if nd.b_est:
            lb = th[k]
            k += 1
        lp = th[k] if nd.ni else _LV[0]
        return a, math.exp(lc), math.exp(lb), math.exp(lp)

    kp = len(cols)
    Xc = [nd.X3[:, c] - centre[c] for c in cols]
    nth = (1 if cols else 0) + 1 + (1 if nd.b_est else 0) + (1 if nd.ni else 0)

    def fg(x):
        """logL and its gradient in x = (exponents, th); th = (a, ln c, ln gb, ln gp) as unpack reads it."""
        ps, th = x[:kp], x[kp:]
        a, c, gb, gp = unpack(th)
        lin = np.zeros(nd.n)
        for xc, p in zip(Xc, ps):
            lin = lin + p * xc
        s = np.exp(np.clip(a + lin, -700.0, 700.0)) if a is not None else 0.0
        f, gd, dgb, dgp = nd.ll_grad(nd.wv + c + s, gb, max(gp, VAR_LIMS[0]))
        if gd is None:
            return f, None
        gs = gd * s if a is not None else None
        gr = [float(gs @ xc) for xc in Xc]
        if a is not None:
            gr.append(float(np.sum(gs)))
        gr.append(float(np.sum(gd)) * c)
        if nd.b_est:
            gr.append(dgb * gb)
        if nd.ni:
            gr.append(dgp * gp)
        return f, np.array(gr)
    th_lo, th_hi = [_LV[0]] * nth, [_LV[1]] * nth

    rest = ([ls0 - math.log(4.0)] if nd.b_est else []) + ([ls0 - math.log(4.0)] if nd.ni else [])
    # cold starts (a, ln c): the law and the floor sharing s0, the law alone, the floor alone
    colds = [[ls0 - math.log(2.0), ls0 - math.log(2.0)] + rest, [ls0, ls0 - 6.0] + rest,
             [ls0 - 6.0, ls0] + rest] if cols else [[ls0 - math.log(2.0)] + rest]

    def inner(ps, start=None, gtol=1e-7):
        """The profile at the exponents ps: th maximised (projected gradient below gtol), (logL, th). Without
        a start: from the previous th (warm), and from each cold start too when there is no previous th or
        the warm fit ends with a or ln c within 0.5 of the lower bound, the highest kept: a variance at its
        lower bound has a vanishing gradient (d logL / d ln v -> 0 as v -> 0), so a fit that lost the law
        term (a at its bound) or the floor (c at its bound) does not find it again from there (captured
        runs: laws V and I where the law and the floor each explain the data, scratchpad/q5q vdbg2.py,
        vdbg3.py)."""
        ps = list(ps)

        def fth(t):
            f, gr = fg(np.concatenate([ps, t]))
            return f, (gr[kp:] if gr is not None else None)
        best = None
        if start is not None or state['th'] is not None:
            th, val = _qn_max(fth, start if start is not None else state['th'], th_lo, th_hi, gtol=gtol)
            best = (val, list(th))
        if start is None and (best is None or min(best[1][:2 if cols else 1]) < _LV[0] + 0.5):
            for st in colds:
                th, val = _qn_max(fth, st, th_lo, th_hi, gtol=gtol)
                if best is None or val > best[0]:
                    best = (val, list(th))
        state['th'] = best[1]
        return best

    def scan(grid):
        """inner at every grid point (warm-started along the grid; the ranking only needs logL to SCAN_GTOL's
        precision, the joint fit then goes to 1e-7): the grid indices best first, and the th."""
        res = [inner(list(g), gtol=SCAN_GTOL) for g in grid]
        order = sorted(range(len(grid)), key=lambda i: -res[i][0])
        return order, [r[1] for r in res]

    def joint(p0, th0, lo, hi):
        """Exponents and th together from a grid point (the exponents inside [lo, hi]): (ps, logL, th). When
        the grid point's fit lost the law term (a at its bound) the law is also started at the floor's
        value at the centre (a = ln c, ln c 6 lower), and when it lost the floor the floor at the law's
        value; the highest kept (the law-only maximum can lie between grid points where the floor alone
        is as good: captured run, scratchpad/q5q vdbg3.py pp12 1 pha V)."""
        th0 = list(th0)
        starts = [th0]
        if th0[0] < _LV[0] + 0.5:
            starts.append([th0[1], th0[1] - 6.0] + th0[2:])
        if th0[1] < _LV[0] + 0.5:
            starts.append([th0[0] - 6.0, th0[0]] + th0[2:])
        best = None
        for st in starts:
            x, val = _qn_max(fg, list(p0) + st, list(lo) + th_lo, list(hi) + th_hi)
            if best is None or val > best[1]:
                best = ([float(v) for v in x[:kp]], val, list(x[kp:]))
        return best
    if not cols:
        ll, th_best = inner([])
        ps = []
    elif len(cols) == 1:
        grid = np.arange(EXP_LIMS[0], EXP_LIMS[1] + 1e-9, 1.0)
        order, ths = scan([[p] for p in grid])
        k = order[0]
        ps, ll, th_best = joint([grid[k]], ths[k], [grid[max(k - 1, 0)]], [grid[min(k + 1, len(grid) - 1)]])
    else:
        # the VI profile can have two maxima within a grid step of each other (captured runs, scratchpad/q5q
        # vidbg.py): the joint fit starts from each of the JOINT_STARTS best grid points, the highest is kept
        grid = [(x, y) for x in np.arange(-4.0, 4.01, 2.0) for y in np.arange(-4.0, 4.01, 2.0)]
        order, ths = scan(grid)
        ll = -np.inf
        for k in order[:JOINT_STARTS]:
            r = joint(grid[k], ths[k], [EXP_LIMS[0]] * 2, [EXP_LIMS[1]] * 2)
            if r[1] > ll:
                ps, ll, th_best = r

    def prof(ps):
        return inner(ps, th_best)[0]
    k = len(ps)
    se = []
    if k:
        h = 0.05
        Hm = np.zeros((k, k))
        for i in range(k):
            for j in range(k):
                def at(di, dj):
                    q = list(ps)
                    q[i] += di
                    q[j] += dj
                    return prof(q)
                if i == j:
                    Hm[i, i] = (at(h, 0) - 2 * ll + at(-h, 0)) / h ** 2
                else:
                    Hm[i, j] = (at(h, h) - at(h, -h) - at(-h, h) + at(-h, -h)) / (4 * h * h)
        try:
            C = np.linalg.inv(-Hm)
            se = [math.sqrt(C[i, i]) if C[i, i] > 0 else float('nan') for i in range(k)]
        except np.linalg.LinAlgError:
            se = [float('nan')] * k
    a, c, gb, gp = unpack(th_best)
    return {'law': law, 'p': [float(p) for p in ps], 'se': se, 'll': float(ll), 'c': c,
            'a': a if a is not None else None, 'sb2': gb, 'sp2': gp if nd.ni else 0.0,
            'centre': [float(v) for v in centre],
            'edge': any(abs(p - EXP_LIMS[0]) < 0.05 or abs(p - EXP_LIMS[1]) < 0.05 for p in ps)}


def _separable(locks):
    """True when two parts of the law fit's locks differ in ln V_DUT / volt and in ln I_DUT / volt by more
    than SEP_MIN each (G1, R10c.4 item 2: on one part the three x are proportional)."""
    per = {}
    for l in locks:
        if l.drive > 0.0:
            per.setdefault(l.part, []).append((l.lx[1] - l.lx[0], l.lx[2] - l.lx[0]))
    m = [(_median([a for a, _ in v]), _median([b for _, b in v])) for v in per.values()]
    return any(abs(a[0] - b[0]) > SEP_MIN and abs(a[1] - b[1]) > SEP_MIN for i, a in enumerate(m) for b in m[i + 1:])


def noise_laws(r8, fi, comp, locks=None, scale=None, fw=None):
    """The noise model of one frequency and component (R10c.4; R10c.12 ocal_fit item 1).

    r8: a Run8 (parse_run8) of everything read so far; fi: 0..5; comp: 'mag' or 'pha'. locks (optional):
    the locks to fit, default every bias-0 single-part lock of fi (the survey at the plan point, every
    round afterwards, the drift set included: its insertion is a new one). scale (optional): {part:
    factor} on the window part (G-P top-ups). fw (optional): {part: {comp: f_w}} in place of Prep10's
    (G-P's leave-one-out f_w, gate_gp). The fixed effects are one mean per point (part, c8, c5,
    c6, drive); the laws const, drive, V, I, VI are fitted by REML, each with the floor c, the block
    variance and the insertion variance.

    Returns a JSON-able dict:
        'fi', 'comp', 'n_locks', 'n_points', 'n_blocks', 'insertions' (True when a part has two or more),
        'block_estimable' (False when every point's locks lie in one block: the likelihood does not depend
            on the block variance, which is then held at the upper end of VAR_LIMS and printed so),
        'fw': {part: f_w}, 'fw_dof': {part: within-lock dof}, 'fw_fallback': [parts given the pooled
            f_w], 'rule': windows the window rule did not keep,
        'laws': {law: {'p': [exponents], 'se': [...], 'll', 'dl' (logL - best), 'c' (floor), 'a', 'sb2',
            'sp2', 'centre': [ln drive, ln V, ln I], 'edge', 'kept'} or None (no repeats)},
        'kept': [laws not rejected: logL within DL_MIN of the best; every fitted law when not separable],
        'separable': bool, 'block_var', 'ins_var' (the largest over the kept laws),
        'xrange': {'drive': [lo, hi], 'V': [lo, hi], 'I': [lo, hi]} of the fitted locks (natural units),
        'lines': the printout of R10c.4 item 6.
    step_var(result, drive, v, i) is the envelope of the step part at a lock's x."""
    P = prep10(r8, fi)
    L = locks if locks is not None else P.l0 + P.ld
    pfw = dict(P.fw, **(fw or {}))
    out = {'fi': fi, 'comp': comp, 'n_locks': len(L), 'fw': {p: pfw[p][comp] for p in pfw},
           'fw_dof': dict(P.fw_dof), 'fw_fallback': list(P.fw_fallback), 'rule': P.rule, 'laws': {}, 'kept': [],
           'separable': False, 'block_var': 0.0, 'ins_var': 0.0, 'xrange': {}, 'lines': []}
    fw = {p: pfw.get(p, {c: 1.0 for c in COMPS}) for p in {l.part for l in L}}
    if not L:
        out['lines'].append('fi %d %s: no locks' % (fi, comp))
        return out
    # the same inputs give the same result (the fit is deterministic): every value the fit reads is in the key
    key = repr((fi, comp, sorted((scale or {}).items()), P.rule, sorted(out['fw'].items()), sorted(out['fw_dof'].items()),
                out['fw_fallback'], [(l.part, l.c8, l.c5, l.c6, l.drive, l.y[comp], l.var, tuple(l.lx), tuple(l.block),
                                      l.ins, fw[l.part][comp]) for l in L]))
    if key in _NL_MEMO:
        return copy.deepcopy(_NL_MEMO[key])
    out = _noise_fit(out, L, fw, comp, scale, fi)
    if len(_NL_MEMO) >= NL_MEMO_N:
        _NL_MEMO.pop(next(iter(_NL_MEMO)))
    _NL_MEMO[key] = copy.deepcopy(out)
    return out


_NL_MEMO = {}
NL_MEMO_N = 64                  # noise_laws results kept (the G-P fits are asked again by the re-plan)


def _noise_fit(out, L, fw, comp, scale, fi):
    """noise_laws' fit on its locks L (out: the dict with the Prep10 entries filled)."""
    nd = NoiseData(L, fw, comp, scale)
    out.update(n_points=nd.npt, n_blocks=nd.nb, insertions=nd.has_ins, block_estimable=nd.b_est)
    X3 = nd.X3
    out['xrange'] = {name: [float(math.exp(X3[:, c].min())), float(math.exp(X3[:, c].max()))]
                     for c, name in enumerate(('drive', 'V', 'I'))}
    multi = [l for l, k in zip(L, nd.pt) if np.sum(nd.pt == k) >= 2]
    out['separable'] = _separable(multi)
    fits = {law: fit_law(nd, law) for law in LAWS}
    done = [f for f in fits.values() if f is not None]
    if not done:
        out['lines'].append('fi %d %s: no point read twice, no law fitted' % (fi, comp))
        return out
    best = max(f['ll'] for f in done)
    for law in LAWS:
        f = fits[law]
        if f is None:
            out['laws'][law] = None
            continue
        f['dl'] = f['ll'] - best
        f['kept'] = (not out['separable']) or f['dl'] >= -DL_MIN
        out['laws'][law] = f
        if f['kept']:
            out['kept'].append(law)
    out['block_var'] = max(out['laws'][l]['sb2'] for l in out['kept'])
    out['ins_var'] = max(out['laws'][l]['sp2'] for l in out['kept'])
    u = 1e6
    sep = '' if out['separable'] else ' (not separable: %s; P takes the envelope over all laws)' % (
        'one part' if len({l.part for l in multi}) < 2 else 'the parts do not differ in V_DUT and I_DUT per volt')
    out['lines'].append('fi %d (%g Hz) %s: %d locks at %d points, %d blocks%s%s' % (
        fi, FREQ_HZ[fi], comp, nd.n, nd.npt, nd.nb, ', insertions' if nd.has_ins else '', sep))
    for law in LAWS:
        f = out['laws'][law]
        if f is None:
            continue
        pp = ', '.join('%+.2f +- %.2f' % (p, s) for p, s in zip(f['p'], f['se'])) or '0 (fixed)'
        out['lines'].append('  %-5s p %s, floor %.1f, logL %+.2f below the best, %s%s' % (
            law, pp, math.sqrt(f['c']) * u, f['dl'], 'kept' if f['kept'] else 'rejected', ' (exponent at the edge)' if f['edge'] else ''))
    out['lines'].append('  block SD %.1f%s, insertion SD %.1f (ppm / urad); f_w %s%s' % (
        math.sqrt(out['block_var']) * u, '' if nd.b_est else ' (not estimable: every point read inside one block; '
        'the upper end of the fit\'s range taken)', math.sqrt(out['ins_var']) * u,
        ', '.join('%s %.3g' % (p, v) for p, v in sorted(out['fw'].items())),
        '; pooled for %s' % ', '.join(out['fw_fallback']) if out['fw_fallback'] else ''))
    return out


def step_var(nl, drive, v, i):
    """The envelope of the step part (R10c.4 item 4): the largest c + exp(a + p (ln x - centre)) over the
    kept laws of noise_laws' result nl at drive (V), V_DUT and I_DUT (counts at code 0); 0 without a law."""
    x = (math.log(drive) if drive > 0.0 else 0.0, math.log(v), math.log(i))
    best = 0.0
    for law in nl['kept']:
        f = nl['laws'][law]
        s = f['c']
        if LAW_COVS[law]:
            s += math.exp(min(f['a'] + sum(p * (x[c] - f['centre'][c]) for c, p in zip(LAW_COVS[law], f['p'])), 700.0))
        best = max(best, s)
    return best


def in_xrange(nl, lx):
    """True when the log covariates lx = (ln drive, ln V, ln I) lie inside the fitted range (R10c.4 item 5)."""
    xr = nl.get('xrange') or {}
    if not xr:
        return False
    for c, name in enumerate(('drive', 'V', 'I')):
        lo, hi = xr[name]
        if not math.log(lo) - 1e-9 <= lx[c] <= math.log(hi) + 1e-9:
            return False
    return True


def lock_dvar(nl, fw, lk, scale=1.0):
    """The diagonal variance of a lock mean: f_w x the window formula / w (lk.var) x scale + the step
    envelope at the lock's x."""
    return fw * lk.var * scale + step_var(nl, lk.drive, math.exp(lk.lx[1]), math.exp(lk.lx[2]))


# --- GLS with random effects (the mixed-model equations) ----------------------------------------

class Gls10(object):
    """GLS of rows (key dicts) with a diagonal variance dvar and independent random effects (block and
    insertion columns, variance per column), solved through the mixed-model equations: the fixed-effect
    estimate and covariance are those of the GLS with V = diag(dvar) + Z G Z'. Priors are rows of one
    unknown. Rank deficiency: the Schur complement S (fixed effects, random ones eliminated) is scaled
    by sqrt(diag S) and decomposed; eigenvalues below EIG_TOL of the largest are null directions, and a
    linear form is estimable when its scaled coefficients have a null-space part at most NULL_TOL of
    their norm (as Chol / wls). Fields: keys {key: column}, beta, cov (pseudo-inverse of S), chi2
    (r' V^-1 r), rank, dof, n; val(u), var(u), est(u), vec(u), cov_forms([u])."""

    def __init__(self, rows, y, dvar, rnd, gvar, priors=()):
        keys = {}
        for r in rows:
            for k in r:
                if k not in keys:
                    keys[k] = len(keys)
        rows = list(rows)
        y = list(y)
        dvar = list(dvar)
        rnd = [list(r) for r in rnd]
        for key, value, sigma in priors:
            if key in keys:
                rows.append({key: 1.0})
                y.append(value)
                dvar.append(sigma * sigma)
                rnd.append([])
        self.keys = keys
        n, p = len(rows), len(keys)
        X = np.zeros((n, p))
        for i, r in enumerate(rows):
            for k, a in r.items():
                X[i, keys[k]] += a
        y = np.array(y, float)
        dv = np.array(dvar, float)
        W = 1.0 / dv
        rk = {}
        for r in rnd:
            for k in r:
                if k not in rk:
                    rk[k] = len(rk)
        q = len(rk)
        self.rkeys = rk
        g = np.array([gvar[k] for k in sorted(rk, key=rk.get)], float) if q else np.zeros(0)
        XtW = X.T * W
        A = XtW @ X
        Xy = XtW @ y
        yWy = float(np.sum(W * y * y))
        if q:
            Z = np.zeros((n, q))
            for i, r in enumerate(rnd):
                for k in r:
                    Z[i, rk[k]] = 1.0
            ZtW = Z.T * W
            H = ZtW @ Z + np.diag(1.0 / g)
            ZX, Zy = ZtW @ X, ZtW @ y
            Hc = np.linalg.cholesky(H)
            HZX = np.linalg.solve(Hc.T, np.linalg.solve(Hc, ZX))
            HZy = np.linalg.solve(Hc.T, np.linalg.solve(Hc, Zy))
            S = A - ZX.T @ HZX
            rf = Xy - ZX.T @ HZy
            yVy = yWy - float(Zy @ HZy)
        else:
            S, rf, yVy = A, Xy, yWy
        S = 0.5 * (S + S.T)
        d = np.sqrt(np.maximum(np.diag(S), 0.0))
        live = d > 0.0
        ds = np.where(live, d, 1.0)
        Ss = S / np.outer(ds, ds)
        lam, U = np.linalg.eigh(Ss)
        top = float(lam.max()) if p else 0.0
        keep = lam > EIG_TOL * top if top > 0.0 else np.zeros(p, bool)
        Uk = U[:, keep]
        self.cov = ((Uk / lam[keep]) @ Uk.T) / np.outer(ds, ds) if p else np.zeros((0, 0))
        self.null = U[:, ~keep]
        self.live, self.ds = live, ds
        self.beta = self.cov @ rf if p else np.zeros(0)
        self.rank = int(keep.sum())
        self.n = n
        self.dof = n - self.rank
        self.chi2 = max(yVy - float(self.beta @ rf), 0.0) if p else yVy
        self.X, self.y, self.dv, self.Z = X, y, dv, (Z if q else None)
        self.g = g

    def vec(self, u):
        """A key dict as a coefficient vector; None when a key with a non-zero coefficient has no column."""
        v = np.zeros(len(self.keys))
        for k, a in u.items():
            if a == 0.0:
                continue
            j = self.keys.get(k)
            if j is None:
                return None
            v[j] += a
        return v

    def est_vec(self, v):
        """True when the coefficient vector v is estimable (see the class docstring)."""
        nz = v != 0.0
        if np.any(nz & ~self.live):
            return False
        vs = v * self.ds
        nv = float(np.linalg.norm(vs))
        if nv == 0.0 or self.null.shape[1] == 0:
            return True
        return float(np.linalg.norm(self.null.T @ vs)) <= NULL_TOL * nv

    def est(self, u):
        v = self.vec(u)
        return v is not None and self.est_vec(v)

    def val(self, u):
        v = self.vec(u)
        return float('nan') if v is None else float(v @ self.beta)

    def var(self, u):
        v = self.vec(u)
        if v is None or not self.est_vec(v):
            return float('inf')
        return max(float(v @ self.cov @ v), 0.0)

    def cov_forms(self, us):
        """Covariance matrix of the forms us (key dicts); a form not estimable gets inf on the diagonal."""
        m = len(us)
        G = np.zeros((m, len(self.keys)))
        bad = []
        for i, u in enumerate(us):
            v = self.vec(u)
            if v is None or not self.est_vec(v):
                bad.append(i)
                continue
            G[i] = v
        C = G @ self.cov @ G.T
        for i in bad:
            C[i, :] = 0.0
            C[:, i] = 0.0
            C[i, i] = float('inf')
        return C

    def ident_key(self, key):
        """(value, SE, identified) of one unknown."""
        u = {key: 1.0}
        if not self.est(u):
            return 0.0, float('inf'), False
        return self.val(u), math.sqrt(self.var(u)), True

    def resid(self):
        """Marginal residuals y - X beta of the data rows (priors included at their end)."""
        return self.y - self.X @ self.beta

    def row_cov(self, idx):
        """V restricted to the rows idx (dense)."""
        idx = list(idx)
        V = np.diag(self.dv[idx])
        if self.Z is not None:
            Zs = self.Z[idx]
            V = V + (Zs * self.g) @ Zs.T
        return V


def dkeys(c5, c6, av, ai, sv=1.0):
    """{('d', ch, code, k): coef} of sv (d_V[c5](av) - d_I[c6](ai)); the gauge node left out."""
    v = dvec('V', c5, av, sv)
    for k, a in dvec('I', c6, ai, -sv).items():
        v[k] = v.get(k, 0.0) + a
    return v


def lock_row(lk, mode, gauge, extra=None):
    """The key dict of a lock: mode 'free' (a constant per (part, c8, c5, c6) + d_V - d_I), 'struct'
    (x[part] - ln zeta - ln nu + d_V - d_I) or 'point' (a mean per (part, c8, c5, c6, drive))."""
    if mode == 'point':
        return {('p', lk.part, lk.c8, lk.c5, lk.c6, round(lk.drive, 7)): 1.0}
    r = dkeys(lk.c5, lk.c6, lk.av, lk.ai)
    if mode == 'free':
        r[('k', lk.part, lk.c8, lk.c5, lk.c6)] = 1.0
    else:
        r[('x', lk.part)] = 1.0
        r[('z', lk.c8, lk.c6)] = -1.0
        if lk.c5 != gauge:
            r[('n', lk.c5)] = -1.0
    if extra:
        for k, a in extra.items():
            r[k] = r.get(k, 0.0) + a
    return r


class Model10(object):
    """The noise model of one frequency, both components: nl {comp: noise_laws result}, fw {part: {comp:
    f_w}} (the parts of the sums and of bias 0.5 V from their own Prep10 dicts), the V-cal scale. fw
    (optional): {part: {comp: f_w}} in place of Prep10's for the part's bias-0 single-part locks (G-P's
    leave-one-out model, gp_model). gps (optional, default the run's r8.gps at fi): {part: {comp: s}} the
    G-P scales (R10c.8, owner 2026-12-03): f_w of the part's bias-0 single-part locks x s, so every V
    formed from this model (dvar, the planner's _pvar) carries the part's measured excess."""

    def __init__(self, r8, fi, nl=None, fw=None, gps=None):
        self.P = prep10(r8, fi)
        self.nl = nl or {c: noise_laws(r8, fi, c) for c in COMPS}
        self.scale = 1.0
        self.fwo = fw or {}
        self.gps = {p: dict(v) for p, v in (gps if gps is not None else getattr(r8, 'gps', {}).get(fi, {})).items()}

    def fw(self, lk, comp):
        if lk.bias == 0 and lk.kind != 'sum':
            f = self.fwo[lk.part][comp] if lk.part in self.fwo else self._fw(lk, comp)
            return f * self.gps.get(lk.part, {}).get(comp, 1.0)
        return self._fw(lk, comp)

    def _fw(self, lk, comp):
        P = self.P
        src = P.fw1 if lk.bias == 1 else (P.fws if lk.kind == 'sum' else P.fw)
        f = src.get(lk.part) or P.fw.get(lk.part)
        if f is None:
            vals = [v[comp] for v in P.fw.values()]
            return _median(vals) if vals else 1.0
        return f[comp]

    def dvar(self, lk, comp, part_scale=None):
        s = part_scale.get(lk.part, 1.0) if part_scale else 1.0
        return lock_dvar(self.nl[comp], self.fw(lk, comp), lk, s)

    def rnd(self, lk, comp):
        """The random-effect keys of a lock with a positive variance."""
        out = []
        if self.nl[comp]['block_var'] > 0.0:
            out.append(('b',) + tuple(lk.block))
        if self.nl[comp]['ins_var'] > 0.0:
            out.append(('i', lk.part, lk.ins))
        return out

    def gvar(self, comp):
        nl = self.nl[comp]

        class G(dict):
            def __missing__(s, k):
                return nl['block_var'] if k[0] == 'b' else nl['ins_var']
        return G()


def fit10(model, locks, comp, mode, gauge, priors=(), extra=None, part_scale=None):
    """Gls10 of the locks under model (one component): mode as lock_row; extra(lk) -> extra key dict."""
    rows = [lock_row(l, mode, gauge, extra(l) if extra else None) for l in locks]
    return Gls10(rows, [l.y[comp] for l in locks], [model.dvar(l, comp, part_scale) for l in locks],
                 [model.rnd(l, comp) for l in locks], model.gvar(comp), priors)


def corr_keys(c8, c6, c5, av, ai, gauge, ext):
    """Key dict of the ln correction a reading gets: ln zeta + ln nu - d_V + d_I, d only when both
    amplitudes lie inside their written extents (ocal_offs test 4); None amplitudes: the gains alone."""
    u = {('z', c8, c6): 1.0}
    if c5 != gauge:
        u[('n', c5)] = 1.0
    ev, ei = ext.get(('V', c5)), ext.get(('I', c6))
    if av is not None and ev and ei and ev[0] <= av <= ev[1] and ei[0] <= ai <= ei[1]:
        for k, a in dkeys(c5, c6, av, ai, -1.0).items():
            u[k] = u.get(k, 0.0) + a
    return u


def mc_quantiles(cov, forms_sets, q=Q99, draws=MC_DRAWS, seed=MC_SEED, scale=1.0):
    """0.99 quantiles (a4 / b1_plan: numpy default_rng(seed), draws of N(0, cov x scale) through the
    Cholesky factor, eigh only for a singular cov) of, per entry of forms_sets [(G rows x p, 'max' | 'rms')], the max |e| or the rms of e over
    the rows. Returns a list of floats (0 for an empty G)."""
    p = cov.shape[0]
    S = 0.5 * (cov + cov.T) * scale
    # The factor A with A A^T = S: Cholesky, which moves continuously with S, so a change of S by rounding
    # moves the draws by rounding (the eigenvectors of eigh can swap or turn on such a change: the quantile
    # then jumps by the Monte Carlo error, 1.6 .. 1.8 % seen in the planner, scratchpad q5p). A singular S
    # (a direction without information) has no Cholesky factor: eigh, with the negative rounding cut to 0.
    try:
        U = np.linalg.cholesky(S)
        w = np.ones(p)
    except np.linalg.LinAlgError:
        w, U = np.linalg.eigh(S)
        w = np.sqrt(np.maximum(w, 0.0))
    rng = np.random.default_rng(seed)
    acc = [[] for _ in forms_sets]
    GU = [(G @ U if G.shape[0] else None) for G, _ in forms_sets]
    done = 0
    while done < draws:
        m = min(MC_CHUNK, draws - done)
        Zd = rng.standard_normal((p, m)) * w[:, None]
        for i, (G, kind) in enumerate(forms_sets):
            if GU[i] is None:
                continue
            E = GU[i] @ Zd
            acc[i].append(np.max(np.abs(E), axis=0) if kind == 'max' else np.sqrt(np.mean(E * E, axis=0)))
        done += m
    return [float(np.quantile(np.concatenate(a), q)) if a else 0.0 for a in acc]


# --- the planner P (R10b.3, R10c.5; the port of scratchpad r10b/b1_plan.py and r10a/a7_abs.py) -------

def _gauge_c5(locks):
    """The nu gauge: the c5 with the most locks, the lowest on a tie (fit_frequency's rule)."""
    count = {}
    for l in locks:
        count[l.c5] = count.get(l.c5, 0) + 1
    return min(count, key=lambda c: (-count[c], c)) if count else 0


def _inband(av, ai):
    return BAND8[0] <= av <= BAND8[1] and BAND8[0] <= ai <= BAND8[1]


def _grid_amps(ext, key):
    """A code-channel's grid (R10b.2): its extent's ends and the nodes strictly inside."""
    lo, hi = ext[key]
    return [hi] + [a for a in NODES8 if lo < a < hi] + [lo]


def grid_forms(ext, gauge, zeta_ok, nu_ok):
    """The grid of R10b.2 over all 256 (c8, c6, c5) (D52): per combination whose zeta and nu are read,
    every pair (A_V, A_I) of the two code-channels' grids (corr_keys inside the extents) and the gains
    alone (a reading outside the extents) [J]; a combination with a channel without an extent: the gains
    alone. Returns ([(combination, key dict)], [combinations left out: zeta or nu not read])."""
    rows, out = [], []
    for c8 in range(4):
        for c6 in range(8):
            for c5 in range(8):
                if not zeta_ok(c8, c6) or not nu_ok(c5):
                    out.append((c8, c6, c5))
                    continue
                rows.append(((c8, c6, c5), corr_keys(c8, c6, c5, None, None, gauge, ext)))
                if ('V', c5) in ext and ('I', c6) in ext:
                    for av in _grid_amps(ext, ('V', c5)):
                        for ai in _grid_amps(ext, ('I', c6)):
                            rows.append(((c8, c6, c5), corr_keys(c8, c6, c5, av, ai, gauge, ext)))
    return rows, out


class _Cand(object):
    """A planner point: part, c8, c5, c6, drive, av, ai (nominal), lx, v1 {comp: one window's window part
    with f_w}, inb, survey (read in round 1), row (key dict of the absolute model)."""


def _plan_points(r8, fi, model, plan, gauge, anchors):
    """The planner's points of fi: every point the run read (bias 0 single parts, drift set left out),
    then the points of plan['cands'][fi] (in band) and plan['below'][fi] (below the band) not read: below
    the band admitted only inside the surveyed x range (R10c.4 item 5), in band only with
    plan['provisional'] (R10c.5: round 2's in-band candidates are the survey points, read already). A
    point not read gets the window formula of plan_var with the run's noise floors (N0_ASSUMED where a
    code was not read) and NACQ_PLAN acquisitions. Returns (points, admitted, refused)."""
    P = model.P
    pts = {}
    for l in P.l0:
        key = (l.part, l.c8, l.c5, l.c6, round(l.drive, 7))
        c = pts.get(key)
        if c is None:
            c = pts[key] = _Cand()
            c.part, c.c8, c.c5, c.c6, c.drive, c.av, c.ai, c.lx = l.part, l.c8, l.c5, l.c6, l.drive, l.av, l.ai, l.lx
            c.wsum, c.nw, c.survey, c.kind = 0.0, 0, False, l.kind
        c.wsum += l.var * l.w * l.w             # sum of the window formulas
        c.nw += l.w
        c.survey = c.survey or l.pas == 'N'
    for c in pts.values():
        c.v1 = {comp: model.fw(_Probe(c.part), comp) * c.wsum / c.nw for comp in COMPS}
    n0 = noise_floors(P.l0)
    admitted, refused = 0, 0
    for inb_list, src in ((True, plan.get('cands')), (False, plan.get('below'))):
        for d in (src or {}).get(fi, []):
            key = (str(d['part']), int(d['c8']), int(d['c5']), int(d['c6']), round(float(d['drive']), 7))
            if key in pts:
                continue
            c = _Cand()
            c.part, c.c8, c.c5, c.c6, c.drive = key[0], key[1], key[2], key[3], float(d['drive'])
            c.av, c.ai, c.kind, c.survey = float(d['av']), float(d['ai']), str(d.get('kind', 'ladder')), False
            c.lx = (math.log(c.drive), math.log(c.av / 2 ** c.c5), math.log(c.ai / (2 ** c.c6 * 10 ** c.c8)))
            w1 = plan_var(c.c5, c.c6, c.av, c.ai, n0)
            c.v1 = {comp: model.fw(_Probe(c.part), comp) * w1 for comp in COMPS}
            inb = _inband(c.av, c.ai)
            ok = all(in_xrange(model.nl[comp], c.lx) for comp in COMPS)
            if (inb and plan.get('provisional')) or (not inb and (ok or plan.get('provisional'))):
                pts[key] = c
                admitted += 1
            else:
                refused += 1
    out = sorted(pts.values(), key=lambda c: (c.part, c.c8, c.c5, c.c6, c.drive))
    for c in out:
        c.inb = _inband(c.av, c.ai)
        r = dkeys(c.c5, c.c6, c.av, c.ai)
        r[('z', c.c8, c.c6)] = 1.0
        if c.c5 != gauge:
            r[('n', c.c5)] = 1.0
        if c.part not in anchors:
            r[('x', c.part)] = 1.0
        c.row = r
    return out, admitted, refused


class _Probe(object):
    """A stand-in lock for Model10.fw (bias 0, a single part)."""

    def __init__(self, part):
        self.part, self.bias, self.kind = part, 0, 'ladder'


def _pvar(model, c, comp, w, scale):
    """Variance of one planned lock of w windows at point c: f_w x formula / w x the part's scale + the
    step envelope (R10c.4)."""
    s = scale.get(c.part, 1.0) if scale else 1.0
    return c.v1[comp] * s / w + step_var(model.nl[comp], c.drive, math.exp(c.lx[1]), math.exp(c.lx[2]))


def _spm(M):
    """The non-zeros of a dense matrix as (row, column, value, rows) for _spmv."""
    r, c = np.nonzero(M)
    return r, c, M[r, c], M.shape[0]


def _spmv(S, v):
    """M @ v for M in _spm form (the grid forms carry about 4 non-zeros, a lock row about 9)."""
    r, c, a, n = S
    return np.bincount(r, a * v[c], minlength=n)


def _plan_bound(C, nf, Gt, Xa, rows_of, bcol, fill, nblk, vmin, gbc, n_tot):
    """Lower bound on the variance every grid form can reach with at most n_tot further locks (the
    information bound of _plan_once). Per part, the locks still to come in its open block give at most
    sum over its rows a of (n_open / vmin_a) x_a x_a' (n_open = min(free places, n_tot), vmin_a the
    smallest variance of a lock at a: each lock of a row adds at most x_a x_a' / vmin_a, no row more
    than n_open locks); each of at most K new blocks (K = ceil((n_tot - n_open) / nblk)) at most the
    same with n_new = min(nblk, n_tot) and its own block effect (prior gbc) integrated out: the Schur
    complement M - m m' / (c + 1 / gbc), a monotone function of the block's information. Without
    blocks (bcol empty) every row gets n_tot / vmin_a. The bound C_B = (C^-1 + A'A)^-1 >= any
    reachable covariance is computed whitened: C = L L', T = L'A'A L = U diag(s) U', g'C_B g =
    sum (U'L'g)^2 / (1 + s) (s below 0 by rounding taken as 0: less information, a larger variance is
    not claimed). Returns the array of bounds over Gt's rows, or None when C is not positive definite
    on its non-zero columns."""
    Pn = C.shape[0]
    sub = np.array([k for k in range(Pn) if C[k, k] > 0.0], dtype=int)
    if len(sub) < nf or np.any(sub[:nf] != np.arange(nf)):
        return None
    try:
        L = np.linalg.cholesky(C[np.ix_(sub, sub)])
    except np.linalg.LinAlgError:
        return None
    blocks = []
    for part, rows in rows_of.items():
        X = Xa[rows]
        if part in bcol:
            n_open = min(nblk - fill[part] % nblk, n_tot)
            blocks.append(X * np.sqrt(n_open / vmin[rows])[:, None])
            k = int(math.ceil(max(0, n_tot - n_open) / float(nblk)))
            if k:
                Xn = np.array(X)
                Xn[:, bcol[part]] = 0.0
                w = min(nblk, n_tot) / vmin[rows]
                c = float(np.sum(w))
                beta = 1.0 - math.sqrt(1.0 / (1.0 + gbc * c)) if gbc > 0.0 else 0.0
                rw = np.sqrt(w)
                A = Xn * rw[:, None]
                A = A - np.outer(rw, rw @ A) * (beta / c)
                blocks.append(A * math.sqrt(k))
        else:
            blocks.append(X * np.sqrt(n_tot / vmin[rows])[:, None])
    AL = np.vstack(blocks)[:, sub] @ L
    s, U = np.linalg.eigh(AL.T @ AL)
    Z = U.T @ (L[:nf, :].T @ Gt.T)
    return np.sum(Z * Z / (1.0 + np.maximum(s, 0.0))[:, None], axis=0)


def _plan_once(model, pts, start, targets, tscale, cap, t_lock, scale, parts, anchors, gauge, max_add=MAX_ADD,
               t_win=T_WIN):
    """One greedy plan (b1_plan.plan): start {point index: [(w, count)]} of locks the run will have before
    any added lock (the survey's, counted), then while some grid form's SE exceeds tscale x LIM_MAX /
    z_S99(grid rows), the lock (point, w in WS) of an allowed part that lowers that form's variance most
    per second. Round 2's new locks fall into new blocks of their part (BLOCK_S / t_lock locks each [J])
    and a new insertion per part. Returns a dict (cnt, cost, added, ok, q99, t, C; 'proof' when the loop
    stopped on the bound below).

    Exact reductions (the decisions are those of the full computation): C keeps only the columns a later
    lock or a target form touches (the fixed effects, each part's open block and its round-2 insertion);
    the survey's and the start's random effects, and a block once full, are marginalised out (for a
    Gaussian: their rows and columns dropped), so a part's new block takes its old column, reset to the
    prior gb. The grid forms and the lock rows enter as sparse products.

    Stop on proof, two lower bounds on what any further locks within the cap can reach, each taken only
    when max_add cannot be reached within the time left (so the full loop would end on the cap): the
    information bound of _plan_bound (at the first step and every BOUND_EVERY locks: some grid form stays
    above the target under every allocation), and this one at every step: with the worst form g
    (variance s = g'Cg under the current C), for any further locks
    k of rows x_k and variances V_k, Cauchy-Schwarz with v = Cg gives g'(C^-1 + sum x_k x_k'/V_k)^-1 g
    >= s^2 / (s + sum (x_k'Cg)^2 / V_k), and sum (x_k'Cg)^2 / V_k <= left x rho, rho the largest
    (x'Cg)^2 / (V cost) over the candidates and windows (a lock in a block not yet opened has 0 in that
    column, so both values of the block term are taken), left = cap - cost. When that bound exceeds
    the target squared and max_add cannot be reached within left (so the full loop would end on the
    cap), no plan within the cap meets the target: the loop stops, 'capped' True, 'ok' False as the
    full loop would end; cnt, cost and q99 are those reached when it stops."""
    P = model.P
    fixed = {}
    for c in pts:
        for k in c.row:
            fixed.setdefault(k, len(fixed))
    gb = {comp: model.nl[comp]['block_var'] for comp in COMPS}
    gp = {comp: model.nl[comp]['ins_var'] for comp in COMPS}
    use_b = max(gb.values()) > 0.0
    use_i = max(gp.values()) > 0.0
    rcols = {}

    def rcol(k):
        if k not in rcols:
            rcols[k] = len(fixed) + len(rcols)
        return rcols[k]
    # the locks read so far (with their own blocks and insertions) and the start's not-yet-read survey points
    obs = []
    idx = {(c.part, c.c8, c.c5, c.c6, round(c.drive, 7)): j for j, c in enumerate(pts)}
    for l in P.l0:
        j = idx.get((l.part, l.c8, l.c5, l.c6, round(l.drive, 7)))
        if j is None:
            continue
        rk = []
        if use_b:
            rk.append(rcol(('b',) + tuple(l.block)))
        if use_i:
            rk.append(rcol(('i', l.part, l.ins)))
        obs.append((j, {comp: model.dvar(l, comp, scale) for comp in COMPS}, rk))
    for j, wl in start.items():
        for w, m in wl:
            for _ in range(m):
                rk = []
                if use_b:
                    rk.append(rcol(('bs', pts[j].part)))
                if use_i:
                    rk.append(rcol(('is', pts[j].part)))
                obs.append((j, {comp: _pvar(model, pts[j], comp, w, scale) for comp in COMPS}, rk))
    allowed = [j for j, c in enumerate(pts) if parts is None or c.part in parts]
    nblk = max(1, int(BLOCK_S // t_lock))
    open_b, fill = {}, {}
    for part in sorted({pts[j].part for j in allowed}):
        if use_b:
            open_b[part] = rcol(('b2', part, 0))
        if use_i:
            rcol(('i2', part))
        fill[part] = 0
    Pn = len(fixed) + len(rcols)
    Xf = np.zeros((len(pts), len(fixed)))
    for j, c in enumerate(pts):
        for k, a in c.row.items():
            Xf[j, fixed[k]] += a
    prior = np.zeros(Pn)
    prior[:len(fixed)] = RIDGE
    Xo = np.zeros((len(obs), Pn))
    for i, (j, v, rk) in enumerate(obs):
        Xo[i, :len(fixed)] = Xf[j]
        for r in rk:
            Xo[i, r] = 1.0
    C = {}
    for comp in COMPS:
        wo = np.array([1.0 / v[comp] for _, v, _ in obs])
        F = Xo.T @ (Xo * wo[:, None])
        pr = prior.copy()
        for k, col in rcols.items():
            g = gb[comp] if k[0] in ('b', 'bs', 'b2') else gp[comp]
            pr[col] = 1.0 / max(g, VAR_LIMS[0])
        C[comp] = np.linalg.inv(F + np.diag(pr))
    # keep the fixed columns and per part its open block and round-2 insertion columns (exact marginalisation)
    nf = len(fixed)
    keep = list(range(nf))
    bcol, icol = {}, {}
    for part in sorted(fill):
        if use_b:
            bcol[part] = len(keep)
            keep.append(open_b[part])
        if use_i:
            icol[part] = len(keep)
            keep.append(rcols[('i2', part)])
    ki = np.array(keep, dtype=int)
    for comp in COMPS:
        C[comp] = np.array(C[comp][np.ix_(ki, ki)])
    Pn = len(keep)
    # targets: the grid over all 256 combinations and the in-band plan points
    ext = {}
    for c in pts:
        if c.inb:
            for key, a in ((('V', c.c5), c.av), (('I', c.c6), c.ai)):
                e = ext.setdefault(key, [a, a])
                e[0], e[1] = min(e[0], a), max(e[1], a)
    zread = {(c.c8, c.c6) for c in pts}
    nread = {c.c5 for c in pts}
    grows, left = grid_forms(ext, gauge, lambda c8, c6: (c8, c6) in zread, lambda c5: c5 in nread)

    def gm(us):
        G = np.zeros((len(us), nf))
        for i, u in enumerate(us):
            for k, a in u.items():
                j = fixed.get(k)
                if j is not None:
                    G[i, j] += a
        return G
    Gt = gm([u for _, u in grows])
    Gp = gm([corr_keys(c.c8, c.c6, c.c5, c.av, c.ai, gauge, ext) for c in pts if c.inb])
    tgt = tscale * targets['max'] / z_sidak(len(Gt), 1.0 - targets['q'])

    def xrow(j):
        x = np.zeros(Pn)
        x[:nf] = Xf[j]
        part = pts[j].part
        if use_b:
            x[bcol[part]] = 1.0
        if use_i:
            x[icol[part]] = 1.0
        return x
    Xa = np.array([xrow(j) for j in allowed]).reshape(len(allowed), Pn)
    Gs, Xs = _spm(Gt), _spm(Xa)
    rows_of = {}
    for k, j in enumerate(allowed):
        rows_of.setdefault(pts[j].part, []).append(k)
    rows_of = {p: np.array(v, dtype=int) for p, v in rows_of.items()}
    ob = np.array([bcol[pts[j].part] for j in allowed], dtype=int) if use_b else None
    se2, q = {}, {}
    for comp in COMPS:
        se2[comp] = np.sum((Gt @ C[comp][:nf, :nf]) * Gt, axis=1)
        q[comp] = np.sum((Xa @ C[comp]) * Xa, axis=1)
    V = {(comp, w): np.array([_pvar(model, pts[j], comp, w, scale) for j in allowed]) for comp in COMPS for w in WS}
    cost_w = {w: t_lock + t_win * (w - 1) for w in WS}
    t_min = min(cost_w.values())
    vmin = {comp: np.min([V[(comp, w)] for w in WS], axis=0) for comp in COMPS}
    cnt = {}
    cost = 0.0
    added = 0
    capped = False
    proof = None
    while added < max_add and allowed:
        worst = None
        for comp in COMPS:
            r = np.sqrt(np.maximum(se2[comp], 0.0)) / tgt
            i = int(np.argmax(r))
            if worst is None or r[i] > worst[0]:
                worst = (r[i], comp, i)
        if worst[0] <= 1.0:
            break
        _, comp, i = worst
        g = Gt[i]
        gi = np.nonzero(g)[0]
        Cg = C[comp][:, gi] @ g[gi]
        u = _spmv(Xs, Cg)                               # x_a' C g for every candidate row
        best = None
        for w in WS:
            red = u * u / (V[(comp, w)] + q[comp]) / cost_w[w]
            a = int(np.argmax(red))
            if best is None or red[a] > best[0]:
                best = (red[a], a, w)
        _, a, w = best
        rem = cap - cost
        if (max_add - added) * t_min > rem and added % BOUND_EVERY == 0:   # the information bound
            for cc in COMPS:
                lbv = _plan_bound(C[cc], nf, Gt, Xa, rows_of, bcol, fill, nblk, vmin[cc], gb[cc], int(rem // t_min))
                if lbv is None:
                    continue
                k = int(np.argmax(lbv))
                if lbv[k] > tgt * tgt * BOUND_MARGIN:
                    proof = {'comp': cc, 'form': k, 'se': math.sqrt(max(float(se2[cc][k]), 0.0)),
                             'se_bound': math.sqrt(float(lbv[k])), 'target': tgt, 'left_s': rem, 'added': added,
                             'bound': 'information'}
                    break
            if proof is not None:
                capped = True
                break
        if (max_add - added) * t_min > rem:             # the full loop would end on the cap: the bound above
            m2 = u * u
            if use_b:
                ua = u - Cg[ob]
                m2 = np.maximum(m2, ua * ua)
            rho = max(float(np.max(m2 / V[(comp, ww)])) / cost_w[ww] for ww in WS)
            s = float(g[gi] @ Cg[gi])
            lb = s * s / (s + rem * rho) if s > 0.0 else 0.0
            if lb > tgt * tgt * BOUND_MARGIN:
                capped = True
                proof = {'comp': comp, 'form': int(i), 'se': math.sqrt(s), 'se_bound': math.sqrt(lb), 'target': tgt,
                         'left_s': rem, 'added': added, 'bound': 'Cauchy-Schwarz'}
                break
        if cost + cost_w[w] > cap:
            capped = True
            break
        x = Xa[a]
        xi = np.nonzero(x)[0]
        for cc in COMPS:
            Cx = C[cc][:, xi] @ x[xi]
            den = V[(cc, w)][a] + x[xi] @ Cx[xi]
            gcx = _spmv(Gs, Cx[:nf])
            xcx = _spmv(Xs, Cx)
            se2[cc] -= gcx * gcx / den
            q[cc] -= xcx * xcx / den
            C[cc] -= np.outer(Cx, Cx) / den
        j = allowed[a]
        cnt[(j, w)] = cnt.get((j, w), 0) + 1
        cost += cost_w[w]
        added += 1
        part = pts[j].part
        fill[part] += 1
        if use_b and fill[part] % nblk == 0:            # the part's block is full: a new block in its column
            col = bcol[part]
            rows = rows_of[part]
            for cc in COMPS:
                C[cc][col, :] = 0.0
                C[cc][:, col] = 0.0
                C[cc][col, col] = gb[cc]
                q[cc][rows] = np.sum((Xa[rows] @ C[cc]) * Xa[rows], axis=1)
    res = {'cnt': cnt, 'cost': cost, 'added': added, 'capped': capped, 'q99': {}, 'grid_rows': len(Gt),
           'left_out': left, 'C': C, 'Gp': Gp, 'Gt': Gt, 'proof': proof}
    tn = []
    for cc in COMPS:
        Cf = C[cc][:nf, :nf]
        qr, qm = mc_quantiles(Cf, [(Gp, 'rms'), (Gt, 'max')])
        res['q99'][cc] = {'rms': qr, 'grid_max': qm}
        tn += [targets['rms'] / qr if qr > 0 else float('inf'), targets['max'] / qm if qm > 0 else float('inf')]
    res['t'] = min(tn) * tscale
    res['ok'] = min(tn) >= 1.0 and not capped
    return res


def _bias_plan(model, pts, res, r8, fi, gauge, t_lock_b, cap, bias_parts=None):
    """The bias pass allocation (R10a.4 item 6, a7 bias_plan): in-band points of the bias pairs (each anchor
    on c8 0 .. its autoranged c8, the coverage part of role 1M on c8 3), one window per B lock, greedily the
    point whose next read lowers the worst combination delta_zeta[c8][c6] + delta_nu[c5] most, until
    every combination's SE meets LIM_MAX / z_S99(combinations). A B lock's variance: the bias-0 lock
    variance of one window at the point [J: the bias noise is read only in round 2] / its count plus the
    point's bias-0 correction variance from the plan. Per component; a point gets the larger count."""
    auto = {}
    for (part, f, b), a in r8.autos.items():
        if f == fi and b == 0:
            auto[part] = int(a['c8'])
    bp = []
    for j, c in enumerate(pts):
        kind = r8.parts.get(c.part, {}).get('kind')
        role = coverage_role(r8.parts[c.part]['value']) if kind == 'coverage' else None
        if bias_parts is not None and c.part not in bias_parts:
            continue
        if c.inb and ((kind == 'anchor' and c.part in auto and c.c8 <= auto[c.part]) or (role == '1M' and c.c8 == 3)):
            bp.append(j)
    if not bp:
        return {'locks': [], 'count': 0, 'time_s': 0.0, 'combos': 0, 'met': True}
    zs = sorted({(pts[j].c8, pts[j].c6) for j in bp})
    ns = sorted({pts[j].c5 for j in bp})
    nsf = [c for c in ns if c != ns[0]]                 # gauge: the lowest bias c5 [J]
    iz = {k: i for i, k in enumerate(zs)}
    inn = {k: len(zs) + i for i, k in enumerate(nsf)}
    Pb = len(zs) + len(nsf)
    Xb = np.zeros((len(bp), Pb))
    for r, j in enumerate(bp):
        Xb[r, iz[(pts[j].c8, pts[j].c6)]] = 1.0
        if pts[j].c5 in inn:
            Xb[r, inn[pts[j].c5]] = 1.0
    Gc = []
    for z in zs:
        for m in ns:
            g = np.zeros(Pb)
            g[iz[z]] = 1.0
            if m in inn:
                g[inn[m]] = 1.0
            Gc.append(g)
    Gc = np.array(Gc)
    tgt = LIM_MAX / z_sidak(len(Gc))
    counts = np.zeros(len(bp), int)
    met = True
    ext = {}
    for c in pts:
        if c.inb:
            for key, a in ((('V', c.c5), c.av), (('I', c.c6), c.ai)):
                e = ext.setdefault(key, [a, a])
                e[0], e[1] = min(e[0], a), max(e[1], a)
    ref = [corr_keys(pts[j].c8, pts[j].c6, pts[j].c5, pts[j].av, pts[j].ai, gauge, ext) for j in bp]
    for comp in COMPS:
        sb = np.array([_pvar(model, pts[j], comp, 1, None) for j in bp])
        refv = _forms_var(res, comp, ref)             # the plan's bias-0 correction variance at the points
        nb = np.ones(len(bp))
        w = 1.0 / (sb / nb + refv)
        F = Xb.T @ (Xb * w[:, None])
        Cb = np.linalg.inv(F + 1e-30 * np.eye(Pb)) if np.linalg.matrix_rank(F) == Pb else np.linalg.pinv(F)
        total = len(bp)
        while total < BIAS_MAX:
            se = np.sqrt(np.maximum(np.sum((Gc @ Cb) * Gc, axis=1), 0.0))
            i = int(np.argmax(se))
            if se[i] <= tgt:
                break
            g = Gc[i]
            CX = Xb @ Cb                                # rows: x_r' Cb
            xcx = np.sum(CX * Xb, axis=1)
            dw = 1.0 / (sb / (nb + 1) + refv) - w
            gcx = CX @ g
            newv = se[i] ** 2 - dw * gcx * gcx / (1.0 + dw * xcx)
            r = int(np.argmin(newv))
            x = Xb[r]
            Cx = Cb @ x
            Cb = Cb - dw[r] * np.outer(Cx, Cx) / (1.0 + dw[r] * (x @ Cx))
            nb[r] += 1
            w[r] += dw[r]
            total += 1
        else:
            met = False
        counts = np.maximum(counts, nb.astype(int))
    locks = [{'part': pts[j].part, 'c8': pts[j].c8, 'c5': pts[j].c5, 'c6': pts[j].c6, 'drive': pts[j].drive,
              'kind': pts[j].kind, 'count': int(counts[r])} for r, j in enumerate(bp)]
    n = int(counts.sum())
    return {'locks': locks, 'count': n, 'time_s': n * t_lock_b, 'combos': len(Gc), 'met': met and n * t_lock_b <= cap}


def _forms_var(res, comp, us):
    """Variances of key-dict forms under a plan's covariance (fixed columns)."""
    fixed = res['fixed']
    nf = len(fixed)
    C = res['C'][comp][:nf, :nf]
    out = []
    for u in us:
        g = np.zeros(nf)
        for k, a in u.items():
            j = fixed.get(k)
            if j is not None:
                g[j] += a
        out.append(max(float(g @ C @ g), 0.0))
    return np.array(out)


def plan_run(r8, plan, targets, cap):
    """The planner P (R10b.3, R10c.5; R10c.12 ocal_fit item 2): per frequency the round-2 level locks that
    bring the 0.99 quantiles of the absolute correction's max over the grid (all 256 combinations, D52)
    and of its rms over the in-band plan points within the targets, starting from the locks read so far
    (the 'survey' start) or from those plus every admitted below-band point once (the 'full' start,
    R10b.3 item 2), the cheaper kept; the scale bisection of R10b.3 item 3; the bias pass allocation
    (R10a.4 item 6); with plan['gp'] first G-P of that part (R10c.8, R10c.6 item 3).

    r8: Run8 of everything read so far. plan (dict, as ocal_run.SweepCollector._plan_args builds it;
    every key optional):
        'fis': frequencies to plan (default r8.fis);
        'parts': names of the parts that may get locks (the round-2 parts still to come; None: all);
        'read': names of the single parts read so far (informational: the locks of r8 are the start);
        'bias_parts': names of the parts that get the bias pass (None: the anchors and the coverage part
            of role 1M);
        'cands': {fi: [{'part', 'c8', 'c5', 'c6', 'drive', 'kind', 'av', 'ai'}]}: in-band points (with
            predicted amplitudes); 'below': {fi: [...]} the same below the band (see _plan_points);
        'cost': {fi: {'lock', 'win', 'lock_bias'}}: seconds per lock with its restart, per further window,
            per bias lock (default T_LOCK_FI / T_LOCK_DEF, T_WIN, T_LOCK_BIAS_FI / T_LOCK_BIAS_DEF);
        'provisional': True for the provisional round-2 time after a round-1 part (R10c.4 item 6);
        'gp': {'part', 'fi', 'topups'}: G-P of that part at that frequency (gate_gp, the leave-one-out
            model of gp_model with the part's G-P scale of the run, r8.gps, the judged scale); when it
            passes nothing is planned there; when it fails each component's scale is multiplied by
            max(chi2 / dof, 1) of that component (R10c.8, owner 2026-12-03) and P plans the part's added
            locks with the model carrying it (only that part when 'parts' names it alone);
        'scale': {part: factor} on a part's window part;
        'noise': {fi: {comp: noise_laws(r8, fi, comp)}} already computed on this r8 (default: computed here).
    targets: {'rms', 'max', 'q'} (None or missing keys: LIM_RMS, LIM_MAX, Q99). cap: meter seconds per
    frequency (FI_CAP_S at the plan point).

    Returns {fi: {...}} for every fi of plan['fis']:
        'ok': the targets met within cap; 'lines': the printout lines of R10c.5 item 2 (no fi prefix);
        'locks': [{'part', 'c8', 'c5', 'c6', 'drive', 'w', 'kind'}] one dict per added level lock;
        'bias': [{'part', 'c8', 'c5', 'c6', 'drive', 'w' (1), 'kind'}] one dict per bias lock;
        'start' ('survey' / 'full'), 'scale' (the target scale), 'time_s' (the added level locks),
        'below_band_start' (locks of the 'full' start, in 'locks'), 'q99_round1', 'q99': {comp: {'rms',
        'grid_max'}} before and after the added locks, 'grid_rows', 'left_out' (combinations whose zeta
        or nu no point reads), 'candidates' {'admitted', 'refused'}, 'capped', 'proof' (only when the chosen
        plan stopped on _plan_once's bound: its dict), 'bias_info' {'count',
        'time_s', 'combos', 'met'}, 'gp' (with plan['gp'] at its fi: gate_gp's dict plus 'ok', 'judged_scale'
        {comp: s}, 'scale' {comp: s} (passing: the judged scale; failing: per component the judged scale x
        max(chi2 / dof, 1)), 'measured' (False when a failing component carries a 'why': no excess
        measured), 'topups', 'lines'); a fi without locks: 'ok' False, 'why'."""
    targets = dict({'rms': LIM_RMS, 'max': LIM_MAX, 'q': Q99}, **(targets or {}))
    fis = plan.get('fis') or r8.fis
    parts = plan.get('parts')
    parts = set(parts) if parts is not None else None
    anchors = {n for n, p in r8.parts.items() if p['kind'] == 'anchor'}
    gp = plan.get('gp')
    out = {}
    for fi in fis:
        P = prep10(r8, fi)
        if not P.l0:
            out[fi] = {'ok': False, 'why': 'no locks read at this frequency', 'locks': [], 'bias': [],
                       'lines': ['no locks read']}
            if gp and gp.get('fi') == fi:
                one = {c: 1.0 for c in COMPS}
                out[fi]['gp'] = {'ok': False, 'lines': ['no locks read'], 'scale': one, 'judged_scale': one,
                                 'measured': False}
            continue
        model = Model10(r8, fi, (plan.get('noise') or {}).get(fi))
        cost = (plan.get('cost') or {}).get(fi) or {}
        t_lock = float(cost.get('lock') or T_LOCK_FI.get(fi, T_LOCK_DEF))
        t_win = float(cost.get('win') or T_WIN)
        t_lock_b = float(cost.get('lock_bias') or T_LOCK_BIAS_FI.get(fi, T_LOCK_BIAS_DEF))
        scale = dict(plan.get('scale') or {})
        gres = None
        if gp and gp.get('fi') == fi:
            part = gp['part']
            gsc = {c: model.gps.get(part, {}).get(c, 1.0) for c in COMPS}
            g = gate_gp(r8, fi, part, model)
            ok = bool(g['pass'])
            nsc = {c: gsc[c] * (1.0 if ok or g[c]['dof'] <= 0 else max(g[c]['chi2'] / g[c]['dof'], 1.0))
                   for c in COMPS}
            gres = dict(g, ok=ok, scale=nsc, judged_scale=gsc, topups=gp.get('topups', 0),
                        measured=all('why' not in g[c] for c in COMPS if not g[c]['pass']))
            lo = g.get('loo') or {}
            gres['lines'] = (['judged without insertion %s (%d locks); f_w mag %.3g, pha %.3g (%s, %d dof); '
                              'window part x mag %.3f, pha %.3f' % (
                                  lo['ins'], lo['n_out'], lo['fw']['mag'], lo['fw']['pha'], lo['fw_from'],
                                  lo['fw_dof'], gsc['mag'], gsc['pha'])]
                             if lo else []) + ['%s chi2 / dof %.4g on %d dof (window share %.3f, d2 %.1f; 0.99 quantile '
                                               'of F %.4g): %s%s' % (
                c, g[c]['chi2'] / max(g[c]['dof'], 1), g[c]['dof'], g[c].get('share_w', 0.0), g[c].get('d2', 0.0),
                g[c].get('f_q99', 0.0), 'pass' if g[c]['pass'] else 'FAIL',
                ' (%s)' % (g[c].get('why') or g[c].get('note')) if ('why' in g[c] or 'note' in g[c]) else '')
                for c in COMPS]
            if gres['ok']:
                out[fi] = {'ok': True, 'locks': [], 'bias': [], 'gp': gres, 'lines': gres['lines'] + ['G-P passes']}
                continue
            model.gps[part] = dict(nsc)
            gres['lines'].append('G-P scale of the part: mag %.3f, pha %.3f (carried into V); P re-plans'
                                 % (nsc['mag'], nsc['pha']))
        gauge = _gauge_c5(P.l0)
        pts, adm, ref = _plan_points(r8, fi, model, plan, gauge, anchors)
        read = {(l.part, l.c8, l.c5, l.c6, round(l.drive, 7)) for l in P.l0}
        st_survey = {}
        st_full = {}
        for j, c in enumerate(pts):
            if not c.inb and (c.part, c.c8, c.c5, c.c6, round(c.drive, 7)) not in read:
                st_full[j] = [(1, 1)]
        best, r1 = None, None
        for name, st in (('survey', st_survey), ('full', st_full)):
            if name == 'full' and not st_full:
                continue
            extra = sum(t_lock for j in st)
            r = _scaled(model, pts, st, targets, cap - extra, t_lock, scale, parts, anchors, gauge, t_win)
            r['start'] = name
            r['start_cost'] = extra
            r['total'] = r['cost'] + extra
            if best is None or (r['ok'], -r['total']) > (best['ok'], -best['total']):
                best = r
            if name == 'survey':
                r1 = _plan_once(model, pts, st, targets, 1.0, 0.0, t_lock, scale, parts, anchors, gauge, max_add=0,
                                t_win=t_win)
        locks = []
        if best['start'] == 'full':
            for j in sorted(st_full):
                c = pts[j]
                locks.append({'part': c.part, 'c8': c.c8, 'c5': c.c5, 'c6': c.c6, 'drive': c.drive, 'w': 1,
                              'kind': c.kind})
        nb = len(locks)
        for (j, w), m in sorted(best['cnt'].items()):
            c = pts[j]
            locks += [{'part': c.part, 'c8': c.c8, 'c5': c.c5, 'c6': c.c6, 'drive': c.drive, 'w': w,
                       'kind': c.kind} for _ in range(m)]
        e = {'ok': bool(best['ok']), 'start': best['start'], 'scale': best['tscale'], 'time_s': best['total'],
             'locks': locks, 'below_band_start': nb, 'q99_round1': r1['q99'], 'q99': best['q99'],
             'grid_rows': best['grid_rows'], 'left_out': [list(c) for c in best['left_out']],
             'candidates': {'admitted': adm, 'refused': ref}, 'capped': best['capped']}
        best['fixed'] = _fixed_of(pts)
        bias = ({'locks': [], 'count': 0, 'time_s': 0.0, 'combos': 0, 'met': True} if gres is not None
                else _bias_plan(model, pts, best, r8, fi, gauge, t_lock_b, cap, plan.get('bias_parts')))
        e['bias'] = []
        for d in bias.pop('locks'):
            e['bias'] += [{'part': d['part'], 'c8': d['c8'], 'c5': d['c5'], 'c6': d['c6'], 'drive': d['drive'],
                           'w': 1, 'kind': d['kind']} for _ in range(d['count'])]
        e['bias_info'] = bias
        u = 1e6
        lines = list(gres['lines']) if gres is not None else []
        lines.append('round 1 alone reaches %s' % '; '.join(
            '%s rms %.1f grid max %.1f' % (c, r1['q99'][c]['rms'] * u, r1['q99'][c]['grid_max'] * u) for c in COMPS))
        lines.append('round 2: %d level locks, %d windows, %.0f s (start %s, scale %.3f)%s; reaches %s' % (
            len(locks), sum(x['w'] for x in locks), e['time_s'], e['start'], e['scale'],
            '' if e['ok'] else ' - NOT REACHABLE within the cap of %.0f s' % cap, '; '.join(
                '%s rms %.1f grid max %.1f' % (c, best['q99'][c]['rms'] * u, best['q99'][c]['grid_max'] * u)
                for c in COMPS)))
        pf = best.get('proof')
        if pf:
            e['proof'] = pf
            lines.append('P stopped after %d added locks with %.0f s of the cap left: the %s bound proves %s grid form '
                         '%d cannot get below SE %.1f within it (target %.1f, ppm / urad)' % (
                             pf['added'], pf['left_s'], pf['bound'], pf['comp'], pf['form'], pf['se_bound'] * u,
                             pf['target'] * u))
        if gres is None:
            lines.append('bias pass: %d locks, %.0f s over %d combinations%s' % (
                bias['count'], bias['time_s'], bias['combos'], '' if bias['met'] else ' (targets not met)'))
        if e['left_out']:
            lines.append('combinations whose zeta or nu no point reads: %d' % len(e['left_out']))
        if adm or ref:
            lines.append('candidates not read: %d admitted, %d refused (outside the surveyed x range or in band)'
                         % (adm, ref))
        e['lines'] = lines
        if gres is not None:
            e['gp'] = gres
        out[fi] = e
    return out


def _fixed_of(pts):
    fixed = {}
    for c in pts:
        for k in c.row:
            fixed.setdefault(k, len(fixed))
    return fixed


def _scaled(model, pts, start, targets, cap, t_lock, scale, parts, anchors, gauge, t_win=T_WIN):
    """R10b.3 item 3 (b1_plan.scaled): x 1, then t1 = min over the components of (rms target / q99 rms,
    max target / q99 grid max); if the t1 plan fails a limit, the largest passing scale in [1, t1] by five
    bisection steps."""
    def run(t):
        r = _plan_once(model, pts, start, targets, t, cap, t_lock, scale, parts, anchors, gauge, t_win=t_win)
        r['tscale'] = t
        return r
    r1 = run(1.0)
    t1 = r1['t']
    if t1 <= 1.0 or not r1['ok']:
        return r1
    r = run(t1)
    if r['ok']:
        return r
    lo, hi, best = 1.0, t1, r1
    for _ in range(5):
        m = math.sqrt(lo * hi)
        rm = run(m)
        if rm['ok']:
            lo, best = m, rm
        else:
            hi = m
    return best


# --- the fit of one frequency (revision 10c) ---------------------------------------------------------

class Freq8(object):
    """Result of one frequency: status ('written', 'written with cuts', 'pending', 'refused', 'not
    calibrated'), gates {name: {...}}, failing, reasons, remeasure [...], cuts [...], tables {comp:
    {(ch, code): [15 (value, se, identified)]}}, extents {(ch, code): [lo, hi]} (written), factors
    (Factors of the struct fit, before the id-9 rule), g9 (the id-9 block dict when written), block6
    (bytes when written), coverage (R10c.9 item 4), info."""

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
        self.g9 = None
        self.block6 = None
        self.masks = (0, 0)
        self.bias_ok = False
        self.coverage = {}
        self.info = {}


# gate roles (R10a.6, R10c.8: every gate refuses): 'fi' = a failing gate makes the frequency pending
# (re-measure first, R8b.4) and, still failing after the re-measurement, refused; 'final' = refused at
# once and listed, the owner decides (G7 the format bound, G10 the coverage (R10c.9 item 3, D46), G-D the
# drift gate (R10c.7 item 2)); 'local' = G4: after the re-measurement the failing combinations' zeta
# items keep no bit and are listed (R10a.6 G4).
GATE_ROLE = {'G0': 'fi', 'G1': 'fi', 'G2': 'fi', 'G3': 'fi', 'G4': 'local', 'G-P': 'fi', 'G-B': 'fi',
             'G6': 'fi', 'G7': 'final', 'G10': 'final', 'G11': 'fi', 'G-D': 'final'}
GATE_ORDER = ('G0', 'G1', 'G2', 'G3', 'G4', 'G-P', 'G-B', 'G6', 'G7', 'G10', 'G11', 'G-D')


def _anchor_rows(fi, parts, zs, yo, dzs):
    """{comp: [anchor dicts]} of the anchor parts by _anchors (coverage parts are never anchors, R8b.2
    item 2; sums are held out, D16)."""
    res = {n: (p['value'], p['uncertainty']) for n, p in parts.items() if p['kind'] == 'anchor'}
    anc = _anchors(fi, res, set(res), zs, yo, dzs)
    return {c: [dict(a) for a in anc[c]] for c in COMPS}


def _struct10(model, locks, comp, gauge, anchors, reject, extra=None, held=False):
    """The joint ('struct') fit with the anchors as priors and the ANCHOR_K rule of _solve_comp (held:
    the anchors at ANCHOR_FIXED, the dropped ones left out as in anchors)."""
    while True:
        act = [a for a in anchors if not a['dropped']]
        pri = [(('x', a['target']), a['value'], ANCHOR_FIXED if held else a['sigma']) for a in act]
        s = fit10(model, locks, comp, 'struct', gauge, pri, extra)
        for a in act:
            j = s.keys.get(('x', a['target']))
            a['resid'] = (a['value'] - float(s.beta[j])) / a['sigma'] if j is not None else None
        if not reject or not act:
            return s
        cand = [a for a in act if a['resid'] is not None]
        if not cand:
            return s
        worst = max(cand, key=lambda a: abs(a['resid']))
        if abs(worst['resid']) <= ANCHOR_K:
            return s
        worst['dropped'] = True


def _point_key(l):
    return (l.part, l.c8, l.c5, l.c6, round(l.drive, 7))


def point_resid(fit, locks):
    """[(point key, [lock indices], residual, z or None)] of a fit's point means (G2): r_p the mean of the
    marginal residuals y - X beta of the point's locks, z = r_p / sqrt(a'Va - xbar C xbar'), None when
    that variance is below LEV_TOL of a'Va (leverage 1) or not finite."""
    r = fit.resid()
    pts = {}
    for i, l in enumerate(locks):
        pts.setdefault(_point_key(l), []).append(i)
    out = []
    for key, idx in sorted(pts.items()):
        n = len(idx)
        rp = float(np.mean(r[idx]))
        va = float(fit.row_cov(idx).sum()) / (n * n)
        xb = fit.X[idx].mean(axis=0)
        vr = va - float(xb @ fit.cov @ xb) if fit.est_vec(xb) else va
        z = rp / math.sqrt(vr) if math.isfinite(vr) and vr > LEV_TOL * va else None
        out.append((key, idx, rp, z))
    return out


def gp_model(r8, fi, part, model=None):
    """G-P's noise model of the part at fi (R10c.8, owner 2026-12-03): fitted without the judged insertion's
    locks (leave-one-out), so a part whose lock means scatter more than its windows show cannot fit its own
    noise away. The judged insertion is the one of the part's last lock at fi (bias 0, by lock id: the
    insertion in hand). Without its locks: the part's f_w from its other within-lock pairs, pooled
    (part_fw_pooled, dof d = the sum of w - 1), or, when none is left, the median f_w of the other parts
    (part_fw, Model10's fallback; dof the smallest within-lock dof among them; G1's 15 survey pairs per part
    and frequency leave the part its own pairs on a run that passed G1); the noise laws (step laws, block and
    insertion variances) refitted by noise_laws on the remaining bias-0 single-part locks with that f_w.
    The window rule stays the one of the whole run (Prep10). One extra fit per part and frequency: the
    top-ups add only locks of the judged insertion, so their re-judging finds the same fit in noise_laws'
    memo. Returns (Model10, {'ins', 'n_out', 'fw', 'fw_dof', 'fw_from'}) or (model, None) when the part has
    no lock at fi."""
    model = model or Model10(r8, fi)
    P = model.P
    b0 = P.l0 + P.ld
    mine = [l for l in b0 if l.part == part]
    if not mine:
        return model, None
    ins = max(mine, key=lambda l: l.lock).ins
    rest = [l for l in b0 if not (l.part == part and l.ins == ins)]
    fwp, dfw = part_fw_pooled(rest, part)
    src = 'own other insertions, pooled'
    if fwp is None:
        f, dof, fb = part_fw(rest)
        oth = [p for p in f if p != part and p not in fb]
        fwp = {c: _median([f[p][c] for p in oth]) if oth else 1.0 for c in COMPS}
        dfw = min(dof[p] for p in oth) if oth else 0
        src = 'median of the other parts' if oth else '1 (no within-lock pair left)'
    fwo = {part: fwp}
    nl = {c: noise_laws(r8, fi, c, locks=rest, fw=fwo) for c in COMPS}
    return Model10(r8, fi, nl, fw=fwo, gps=model.gps), {'ins': ins, 'n_out': len(b0) - len(rest), 'fw': fwp, 'fw_dof': dfw,
                                         'fw_from': src}


GP_LAW_P = max(len(v) for v in LAW_COVS.values()) + 2   # parameters of the largest step law (exponents, a, c)


def _gp_fit(model, L, comp, part_scale):
    """gp_judge's GLS of the locks L: one mean per point plus one offset per block and per insertion (fixed),
    V diagonal (window part x scale plus step envelope). Returns (chi2, dof, E window, E total): E the
    expectations tr(Q V_k) of chi2 under the model (Q the residual projector, diagonal V)."""
    if not L:
        return 0.0, 0, 0.0, 0.0
    rows = []
    for l in L:
        r = lock_row(l, 'point', 0)
        r[('b',) + tuple(l.block)] = 1.0
        r[('i', l.part, l.ins)] = 1.0
        rows.append(r)
    win = np.array([model.fw(l, comp) * l.var * (part_scale.get(l.part, 1.0) if part_scale else 1.0) for l in L])
    s = Gls10(rows, [l.y[comp] for l in L], [model.dvar(l, comp, part_scale) for l in L], [[] for _ in L], {})
    W = 1.0 / s.dv
    q = W * (1.0 - W * np.einsum('ij,jk,ik->i', s.X, s.cov, s.X))
    return s.chi2, s.n - s.rank, float(np.sum(q * win)), float(np.sum(q * s.dv))


def gp_judge(model, L, comp, ins, dw, part_scale=None):
    """G-P's judged statistic of the part's locks L under the leave-one-out model (R10c.8): the increment of
    chi2 that the judged insertion ins adds, chi2(L) - chi2(L without ins), on d1 = dof(L) - dof(L without
    ins), each chi2 that of _gp_fit (point means, block and insertion offsets fixed: the block and insertion
    variances, estimated from few blocks and insertions, do not enter). With V known the increment is
    chi2_d1 and independent of the data the model was fitted on (the judged insertion's own repeats and its
    locks against the point means of the earlier ones). The prediction is estimated: E[increment] splits
    into the window share s_w and the step share 1 - s_w; the window part's estimate is f_w chi2_dw / dw
    (dw: gp_model's fw_dof, the pooled estimate), the step part's is taken as chi2_ds / ds, ds the pure-error
    dof of the law fit (locks - points - blocks - GP_LAW_P). Satterthwaite: 1 / d2 = s_w^2 / dw +
    (1 - s_w)^2 / ds; increment / d1 is judged against the Q99 quantile of F(d1, d2). Returns {'chi2',
    'dof', 'd2', 'share_w', 'f_q99', 'q99' (= d1 f_q99, the chi2 scale), 'pass'}."""
    nl = model.nl[comp]
    ca, da, wa, ta = _gp_fit(model, L, comp, part_scale)
    cr, dr, wr, tr = _gp_fit(model, [l for l in L if l.ins != ins], comp, part_scale)
    chi2, d1 = max(ca - cr, 0.0), da - dr
    if d1 <= 0:
        # nothing to judge (a part read once per point, e.g. the 1M / 10M): not judged, passes; its locks
        # still go through every gate of the final fit
        return {'chi2': 0.0, 'dof': 0, 'd2': 0.0, 'share_w': 0.0, 'f_q99': 0.0, 'q99': 0.0, 'pass': True,
                'note': 'not judged: no repeated point'}
    et = ta - tr
    sw = min(max((wa - wr) / et, 0.0), 1.0) if et > 0.0 else 1.0
    if dw <= 0:
        return {'chi2': chi2, 'dof': d1, 'd2': 0.0, 'share_w': sw, 'f_q99': float('inf'), 'q99': float('inf'),
                'pass': True, 'note': 'not judged: f_w not estimated (no within-lock pair left)'}
    ds = max(nl.get('n_locks', 0) - nl.get('n_points', 0) - nl.get('n_blocks', 0) - GP_LAW_P, 1)
    d2 = 1.0 / (sw * sw / dw + (1.0 - sw) ** 2 / ds)
    fq = f_ppf(Q99, d1, d2)
    return {'chi2': chi2, 'dof': d1, 'd2': d2, 'share_w': sw, 'f_q99': fq, 'q99': d1 * fq,
            'pass': chi2 <= d1 * fq}


def gate_gp(r8, fi, part, model=None, scale=None, loo=True):
    """G-P (R10c.8): per component the chi2 that the judged insertion's locks add to the part's pure-error
    contrasts (the repeats of each point, every round) under V of the leave-one-out model gp_model, judged by
    gp_judge (block and insertion offsets fixed; chi2 / dof against the 0.99 quantile of F(dof, d2), d2 the
    Satterthwaite dof of the estimated prediction). model: the frequency's Model10 (gp_model starts from its
    Prep10 and carries its G-P scales, model.gps: the re-judging after a top-up carries the scale of the
    failing judgement, taken as a fixed factor); scale: {part: factor} on the window part on top of them;
    loo False: V of model itself (the run's G-P scales included), point means fixed, block and insertion
    effects of the noise model, against the 0.99 quantile of chi2_dof (the final fit's per-part check; its
    V is fitted on the judged locks too). Returns {comp: {'chi2', 'dof', 'q99' (the
    critical chi2), 'pass'; with loo also 'd2', 'share_w', 'f_q99'}, 'pass', 'loo': gp_model's dict or
    None}."""
    if loo:
        model, loo = gp_model(r8, fi, part, model)
    else:
        model, loo = model or Model10(r8, fi), None
    P = model.P
    L = [l for l in P.l0 + P.ld if l.part == part]
    out = {'pass': True, 'loo': loo}
    for comp in COMPS:
        if not L:
            out[comp] = {'chi2': 0.0, 'dof': 0, 'q99': 0.0, 'pass': False, 'why': 'no locks'}
            out['pass'] = False
            continue
        if loo:
            e = gp_judge(model, L, comp, loo['ins'], loo['fw_dof'], scale)
            out[comp] = e
            out['pass'] = out['pass'] and e['pass']
            continue
        s = fit10(model, L, comp, 'point', 0, part_scale=scale)
        dof = s.n - s.rank
        q = chi2_ppf(Q99, dof) if dof > 0 else 0.0
        e = {'chi2': s.chi2, 'dof': dof, 'q99': q, 'pass': dof <= 0 or s.chi2 <= q}
        if dof <= 0:
            e['note'] = 'not judged: no repeated point'
        out[comp] = e
        out['pass'] = out['pass'] and e['pass']
    return out


def _cut_extents(ext, refused):
    """G2's cuts (R10a.5 item 5): a refused point's amplitude below the gauge 1141 raises its channel's low
    end to the next amplitude above it that the extent holds, above 1141 lowers the high end."""
    out = {k: list(v) for k, v in ext.items()}
    cuts = []
    for key, amp, others in refused:
        e = out.get(key)
        if e is None or not e[0] <= amp <= e[1]:
            continue
        if amp <= NODES8[GAUGE8]:
            up = [a for a in others if a > amp]
            e[0] = min(up) if up else e[1]
        else:
            dn = [a for a in others if a < amp]
            e[1] = max(dn) if dn else e[0]
        cuts.append('G2 %s%d: point at %.1f counts refused, extent %.1f .. %.1f' % (key[0], key[1], amp, e[0], e[1]))
    return {k: v for k, v in out.items() if v[0] < v[1]}, cuts


def _inband_ext(locks):
    """{(ch, code): [lo, hi]} over the in-band locks' nominal amplitudes (R9a.6's judged extents: the
    lowest and highest in-band amplitude)."""
    ext = {}
    for l in locks:
        if _inband(l.av, l.ai):
            for key, a in ((('V', l.c5), l.av), (('I', l.c6), l.ai)):
                e = ext.setdefault(key, [a, a])
                e[0], e[1] = min(e[0], a), max(e[1], a)
    return ext


def gain2_items(vals, bits, comp):
    """The R10c.10 rule of one component: e = the smallest of 0 .. 3 for which every item with a bit,
    rounded, fits in 32767 (3 when none does), then the integer limits (32767; at e 3 K_ln 21660, K_arg
    32724) on the rounded items. Returns (e, ints, kept bits, [(index, value) left out])."""
    e = GAIN2_E_MAX
    for k in range(GAIN2_E_MAX + 1):
        lsb = GAIN2_LSB * 2 ** k
        if all(abs(int(round(v / lsb))) <= 32767 for v, b in zip(vals, bits) if b):
            e = k
            break
    lsb = GAIN2_LSB * 2 ** e
    lim = 32767 if e < 3 else (GAIN2_K_LN3 if comp == 'mag' else GAIN2_K_ARG3)
    ints, kept, out = [], [], []
    for i, (v, b) in enumerate(zip(vals, bits)):
        n = int(round(v / lsb)) if b else 0
        if b and abs(n) > lim:
            out.append((i, v))
            n, b = 0, False
        ints.append(n)
        kept.append(bool(b))
    return e, ints, kept, out


def bias2_items(vals, bits):
    """The bias block's rule (R10a.8): e = the smallest of 0 .. 7 with every item with a bit, rounded in
    units 2^e x 1e-6, within BIAS2_LIM (7 when none); an item outside keeps no bit. vals: (mag, pha)
    pairs. Returns (e, [(i8, i8)], kept bits, [index left out])."""
    e = BIAS2_E_MAX
    for k in range(BIAS2_E_MAX + 1):
        lsb = BIAS2_LSB * 2 ** k
        if all(abs(int(round(x / lsb))) <= BIAS2_LIM for v, b in zip(vals, bits) if b for x in v):
            e = k
            break
    lsb = BIAS2_LSB * 2 ** e
    ints, kept, out = [], [], []
    for i, (v, b) in enumerate(zip(vals, bits)):
        n = (int(round(v[0] / lsb)), int(round(v[1] / lsb))) if b else (0, 0)
        if b and max(abs(n[0]), abs(n[1])) > BIAS2_LIM:
            out.append(i)
            n, b = (0, 0), False
        ints.append(n)
        kept.append(bool(b))
    return e, ints, kept, out


def _g10_need(fi, key):
    """G10's range of a code-channel (R10c.9 item 3)."""
    lo = G10_LO_100K if fi == 4 else G10_LO
    if key in BOTTOM_CODES:
        lo = BOTTOM_A
    hi = G10_TOP_0 if key[1] == 0 else G10_TOP
    return lo, hi


def _data_cov(model, locks, comp):
    """Data covariance of locks under the model (diagonal + shared random effects), dense."""
    n = len(locks)
    g = model.gvar(comp)
    rk = [model.rnd(l, comp) for l in locks]
    C = np.zeros((n, n))
    for i in range(n):
        C[i, i] = model.dvar(locks[i], comp)
        for j in range(n):
            for k in rk[i]:
                if k in rk[j]:
                    C[i, j] += g[k]
    return C


def _whiten_chi2(delta, S):
    """(chi2, rank, z per entry) of delta under covariance S (eigen pseudo-inverse, EIG_TOL)."""
    S = 0.5 * (S + S.T)
    lam, U = np.linalg.eigh(S)
    top = float(lam.max()) if len(lam) else 0.0
    keep = lam > EIG_TOL * top if top > 0.0 else np.zeros(len(lam), bool)
    y = U[:, keep].T @ delta
    chi = float(np.sum(y * y / lam[keep]))
    z = [float(delta[i] / math.sqrt(S[i, i])) if S[i, i] > 0 else 0.0 for i in range(len(delta))]
    return chi, int(keep.sum()), z


def fit8_frequency(r8, fi, model=None):
    """The fit of one frequency (R10c.12 ocal_fit item 3): nominal amplitudes; V = f_w[part] x the window
    formula + the step envelope + the block and insertion random effects (Model10); G0, G1, G2 with its
    extent cuts, G3, the joint fit with the terminals referred back, G-below, the id-9 rule, V-cal, G4
    over all 256 combinations with the storage bound, G-P, G-B with the bias block, G6, G7, G10, G11,
    G-D; the outcome and the blocks."""
    F = Freq8(fi)
    P = prep10(r8, fi)
    L0, LD, L1 = P.l0, P.ld, P.l1
    terms = [t for t in r8.terms if t['fi'] == fi]
    if not L0:
        F.reasons.append('no single-part locks at this frequency: its gains and id-6 block are carried together or '
                         'written 0 (R10c.12 ocal_fit item 4)')
        return F
    G = F.gates
    model = model or Model10(r8, fi)
    nl = model.nl
    gauge = _gauge_c5(L0)
    F.info['gauge_c5'] = gauge
    F.info['noise'] = {c: {k: nl[c][k] for k in ('laws', 'kept', 'separable', 'block_var', 'ins_var', 'xrange', 'fw',
                                                 'fw_fallback', 'n_locks')} for c in COMPS}
    F.info['noise_lines'] = nl['mag']['lines'] + nl['pha']['lines']
    F.info['window_rule'] = P.rule
    F.info['gp_scale'] = {p: dict(v) for p, v in sorted(model.gps.items())}    # the run's G-P scales in V (R10c.8)
    # G0: every in-band node column of the stage-1 design estimable from the counted locks (b9c_rank's test)
    free = {c: fit10(model, L0, c, 'free', gauge) for c in COMPS}
    bad0 = sorted(k for k in free['mag'].keys if k[0] == 'd' and k[3] <= 4 and not free['mag'].est({k: 1.0}))
    G['G0'] = {'columns': sum(1 for k in free['mag'].keys if k[0] == 'd' and k[3] <= 4),
               'not_estimable': ['%s%d@%g' % (k[1], k[2], NODES8[k[3]]) for k in bad0], 'pass': not bad0}
    # G1: the survey's contrasts and within-lock pairs per part (both components alike); the law separation
    g1 = {}
    for part in sorted({l.part for l in L0}):
        N = [l for l in L0 if l.part == part and l.pas == 'N']
        cnt = {}
        for l in N:
            cnt[_point_key(l)] = cnt.get(_point_key(l), 0) + 1
        con = sum(n - 1 for n in cnt.values())
        pairs = sum(l.w - 1 for l in N)
        g1[part] = {'contrasts': con, 'pairs': pairs, 'pass': con >= G1_MIN and pairs >= G1_MIN}
    G['G1'] = {'parts': g1, 'separable': {c: nl[c]['separable'] for c in COMPS},
               'pass': bool(g1) and all(v['pass'] for v in g1.values())}
    # G2: the form (stage 1) against the point means; refused points cut the extents
    refused, g2 = set(), {}
    for comp in COMPS:
        pr = [t for t in point_resid(free[comp], L0) if t[3] is not None]
        zs = z_sidak(len(pr))
        bad = [t for t in pr if abs(t[3]) > zs]
        refused |= {t[0] for t in bad}
        g2[comp] = {'n': len(pr), 'z_s': zs, 'max_z': max([abs(t[3]) for t in pr] or [0.0]), 'refused': len(bad),
                    'worst': [{'point': list(t[0]), 'z': t[3], 'resid_ppm': t[2] * 1e6}
                              for t in sorted(pr, key=lambda t: -abs(t[3]))[:5]]}
    L0k = [l for l in L0 if _point_key(l) not in refused]
    for comp in COMPS:
        fk = fit10(model, L0k, comp, 'free', gauge)
        pk = fit10(model, L0k, comp, 'point', gauge)
        chi, dof = max(fk.chi2 - pk.chi2, 0.0), fk.dof - pk.dof
        g2[comp].update(lof_chi2=chi, lof_dof=dof, p=chi2_sf(chi, dof), pass_=chi2_sf(chi, dof) >= ALPHA)
        free[comp] = fk
    G['G2'] = dict({c: g2[c] for c in COMPS}, refused=[list(k) for k in sorted(refused)],
                   pass_=all(g2[c]['pass_'] for c in COMPS))
    G['G2']['pass'] = G['G2'].pop('pass_')
    for c in COMPS:
        g2[c]['pass'] = g2[c].pop('pass_')
    ext_in = _inband_ext(L0k)
    rlist = []
    for key in refused:
        ls = [l for l in L0 if _point_key(l) == key]
        l = ls[0]
        for ch, code, amp in (('V', l.c5, l.av), ('I', l.c6, l.ai)):
            others = [x.av if ch == 'V' else x.ai for x in L0k if (x.c5 if ch == 'V' else x.c6) == code
                      and _inband(x.av, x.ai)]
            rlist.append(((ch, code), amp, others))
    ext_in, cuts = _cut_extents(ext_in, rlist)
    F.cuts += cuts
    # G3: per code-channel read on two or more c8, per-c8 deviation tables (F-test)
    G['G3'] = {}
    ok3 = True
    for comp in COMPS:
        tests = []
        for ch in 'VI':
            for c in range(8):
                c8s = sorted({l.c8 for l in L0k if (l.c5 if ch == 'V' else l.c6) == c})
                if len(c8s) < 2:
                    continue

                def dev(l, ch=ch, c=c, ref=c8s[0]):
                    if l.c8 == ref or (l.c5 if ch == 'V' else l.c6) != c:
                        return None
                    a = l.av if ch == 'V' else l.ai
                    return {('e', ch, c, l.c8, k[3]): w for k, w in dvec(ch, c, a, 1.0 if ch == 'V' else -1.0).items()}
                se = fit10(model, L0k, comp, 'free', gauge, extra=dev)
                q = se.rank - free[comp].rank
                if q <= 0 or se.dof <= 0:
                    continue
                fs = ((free[comp].chi2 - se.chi2) / q) / (se.chi2 / se.dof) if se.chi2 > 0 else float('inf')
                tests.append({'code': '%s%d' % (ch, c), 'c8': c8s, 'q': q, 'F': fs, 'p': f_sf(fs, q, se.dof)})
        thr = -math.expm1(math.log1p(-ALPHA) / len(tests)) if tests else ALPHA
        G['G3'][comp] = {'tests': tests, 'p_min': min([t['p'] for t in tests] or [1.0]), 'p_sidak': thr,
                         'pass': all(t['p'] >= thr for t in tests)}
        ok3 = ok3 and G['G3'][comp]['pass']
    G['G3']['pass'] = ok3
    # the joint fit: terminals referred back first (as fit_frequency), then the anchors' ANCHOR_K rule;
    # the bias rows carry delta_zeta, delta_nu (in band only, R10a.3)
    B1 = [l for l in L1 if _inband(l.av, l.ai)]

    def bias_cols(l):
        if l.bias != 1:
            return None
        e = {('dz', l.c8, l.c6): -1.0}
        if l.c5 != gauge:
            e[('dn', l.c5)] = -1.0
        return e
    LJ = L0k + B1
    shorts = [t for t in terms if t['target'] == 'short']
    opens = [t for t in terms if t['target'] == 'open']
    zs_, yo, dzs = complex(0.0, 0.0), complex(0.0, 0.0), 0.0
    if shorts or opens:
        a1 = _anchor_rows(fi, r8.parts, zs_, yo, dzs)
        st1 = {c: _struct10(model, LJ, c, gauge, a1[c], False, bias_cols) for c in COMPS}

        def fac(t):
            lm = st1['mag'].val(corr_keys(t['c8'], t['c6'], t['c5'], t['a_v'], t['a_i'], gauge, ext_in))
            lp = st1['pha'].val(corr_keys(t['c8'], t['c6'], t['c5'], t['a_v'], t['a_i'], gauge, ext_in))
            b = noise_term(t['s2i'], t['a_i']) if t['ref_i'] else noise_term(t['s2v'], t['a_v'])
            b = (b if t['ref_i'] else -b) if math.isfinite(b) and b <= REF_B_MAX else 0.0
            if not (math.isfinite(lm) and math.isfinite(lp)):
                F.reasons.append('%s window cell c8=%d c6=%d c5=%d not referred (factor not identified)'
                                 % (t['target'], t['c8'], t['c6'], t['c5']))
                return complex(1.0, 0.0)
            return _cexp(lm, lp) * (1.0 + b)
        if shorts:
            ref = [(t['ins'], t['z'] * fac(t)) for t in shorts]
            zs_ = sum(v for _, v in ref) / len(ref)
            means = []
            for ins in sorted({i for i, _ in ref}):
                vs = [v for i, v in ref if i == ins]
                means.append(sum(vs) / len(vs))
            dzs = max(abs(x - y) for x in means for y in means) / 2.0
        if opens:
            yo = sum((1.0 / t['z']) / fac(t) for t in opens) / len(opens)
        F.info['terminal'] = {'zs': [zs_.real, zs_.imag], 'yo': [yo.real, yo.imag], 'dzs': dzs}
    anc = _anchor_rows(fi, r8.parts, zs_, yo, dzs)
    sj = {}
    for comp in COMPS:
        sj[comp] = _struct10(model, LJ, comp, gauge, anc[comp], True, bias_cols)
    F.info['anchors'] = {c: [{'target': x['target'], 'value': x['value'], 'sigma': x['sigma'], 'dropped': x['dropped'],
                              'resid_sigma': x['resid']} for x in anc[c]] for c in COMPS}
    sx = {c: _struct10(model, LJ, c, gauge, [dict(a) for a in anc[c]], False, bias_cols, held=True) for c in COMPS}
    # V-cal (R10c.8): round 1 alone against round 2 alone, both components pooled
    R1 = [l for l in L0k if l.pas == 'N' or l.kind in ROUND1_KINDS]
    R2 = [l for l in L0k if l.pas == 'L' and l.kind not in ROUND1_KINDS]
    vcal = {'scale': 1.0}
    if R1 and R2:
        chi, rk = 0.0, 0
        for comp in COMPS:
            fa = _struct10(model, R1, comp, gauge, [dict(a) for a in anc[comp]], False, held=True)
            fb = _struct10(model, R2, comp, gauge, [dict(a) for a in anc[comp]], False, held=True)
            ks = [k for k in fa.keys if k[0] in ('z', 'n', 'd') and k in fb.keys
                  and fa.est({k: 1.0}) and fb.est({k: 1.0})]
            if not ks:
                continue
            ia = [fa.keys[k] for k in ks]
            ib = [fb.keys[k] for k in ks]
            dlt = fa.beta[ia] - fb.beta[ib]
            S = fa.cov[np.ix_(ia, ia)] + fb.cov[np.ix_(ib, ib)]
            c2, r, _ = _whiten_chi2(dlt, S)
            chi += c2
            rk += r
        if rk:
            q = chi2_ppf(Q99, rk)
            vcal.update(chi2=chi, rank=rk, q99=q)
            if chi > q:
                vcal['scale'] = chi / rk
        else:
            vcal['why'] = 'no common estimable item'
    else:
        vcal['why'] = 'no round-1 / round-2 split in the run'
    model.scale = vcal['scale']
    F.info['vcal'] = vcal
    # G-below (R10b.5): below-band extents only where the below-band points pass G2 and their 0.99
    # quantile of the max is within the limit; the below-band class needs BELOW_DOF_MIN pure-error dof
    ext = {k: list(v) for k, v in ext_in.items()}
    below = {}
    for l in L0:
        if not _inband(l.av, l.ai) and min(l.av, l.ai) < BAND8[0]:
            below.setdefault(_point_key(l), []).append(l)
    bdof = sum(len(v) - 1 for v in below.values())
    gbel = {'points': len(below), 'pure_error_dof': bdof, 'written': [], 'refused_codes': []}
    if below and bdof >= BELOW_DOF_MIN:
        written = []
        for key in sorted(ext):
            ch, code = key
            for k in range(NK):
                if NODES8[k] >= ext[key][0] or NODES8[k] >= BAND8[0]:
                    continue
                lo_now = ext[key][0]
                sel = [v[0] for pk, v in below.items() if (v[0].c5 if ch == 'V' else v[0].c6) == code
                       and NODES8[k] <= (v[0].av if ch == 'V' else v[0].ai) < lo_now]
                if not sel or any(_point_key(l) in refused for l in sel):
                    break
                trial = dict(ext)
                trial[key] = [max(NODES8[k], min(l.av if ch == 'V' else l.ai for l in sel)), ext[key][1]]
                forms = [corr_keys(l.c8, l.c6, l.c5, l.av, l.ai, gauge, trial) for l in written + sel]
                ok = True
                for comp in COMPS:
                    Gm = np.array([sx[comp].vec(u) if sx[comp].vec(u) is not None else np.full(len(sx[comp].keys), np.nan)
                                   for u in forms])
                    if np.isnan(Gm).any() or not all(sx[comp].est_vec(g) for g in Gm):
                        ok = False
                        break
                    qm = mc_quantiles(sx[comp].cov, [(Gm, 'max')], scale=model.scale)[0]
                    if qm > LIM_MAX:
                        ok = False
                        break
                if not ok:
                    break
                ext = trial
                written += sel
            if ext[key][0] < ext_in[key][0]:
                gbel['written'].append('%s%d down to %.1f' % (ch, code, ext[key][0]))
    elif below:
        gbel['refused_codes'].append('below-band pure-error dof %d < %d: nothing below the band written' % (bdof, BELOW_DOF_MIN))
    G_below = gbel
    F.info['g_below'] = G_below
    # the written values: zeta, nu (the id-9 rule), the nodes
    vals = {c: [] for c in COMPS}
    bits = {c: [] for c in COMPS}
    for comp in COMPS:
        for i in range(32):
            v, se, ok = sj[comp].ident_key(('z', i // 8, i % 8))
            vals[comp].append(v)
            bits[comp].append(ok)
        for c5 in range(8):
            if c5 == gauge:
                vals[comp].append(0.0)
                bits[comp].append(any(l.c5 == c5 for l in L0k))
                continue
            v, se, ok = sj[comp].ident_key(('n', c5))
            vals[comp].append(v)
            bits[comp].append(ok)
    e9, ints9, kept9 = {}, {}, {}
    for comp in COMPS:
        e9[comp], ints9[comp], kept9[comp], out = gain2_items(vals[comp], bits[comp], comp)
        for i, v in out:
            F.cuts.append('id 9 %s item %s = %.6g outside the integer limit at e %d: no bit' % (
                comp, ('zeta[%d][%d]' % (i // 8, i % 8)) if i < 32 else 'nu[%d]' % (i - 32), v, e9[comp]))
    fac8 = Factors()
    for i in range(32):
        fac8.zeta[i] = _cexp(vals['mag'][i], vals['pha'][i])
        fac8.zmag |= int(kept9['mag'][i]) << i
        fac8.zpha |= int(kept9['pha'][i]) << i
    for c5 in range(8):
        fac8.nu[c5] = _cexp(vals['mag'][32 + c5], vals['pha'][32 + c5])
        fac8.nmag |= int(kept9['mag'][32 + c5]) << c5
        fac8.npha |= int(kept9['pha'][32 + c5]) << c5
    F.factors = fac8
    F.info['e'] = dict(e9)
    # The firmware's ocal_cexp (ocal.s) sums exp(v) to v^7 / 7!; for |v| <= r the left-out tail is at most
    # r^8 / 8! e^r, and relative to |exp(v)| >= e^-r at most r^8 / 8! e^2r, in magnitude and in phase. r
    # bounds every combination's v = ln zeta + ln nu by the largest stored zeta item plus the largest
    # stored nu item; G4 adds the tail to the storage bound so no gain with a large item passes on the
    # storage bound alone.
    def _stored(i):
        z = complex(ints9['mag'][i] * GAIN2_LSB * 2 ** e9['mag'] if kept9['mag'][i] else 0.0,
                    ints9['pha'][i] * GAIN2_LSB * 2 ** e9['pha'] if kept9['pha'][i] else 0.0)
        return abs(z)
    r9 = max(_stored(i) for i in range(32)) + max(_stored(32 + c5) for c5 in range(8))  # + the d terms at G4
    # G-B: the bias form; bias values and bits; G4 under bias
    bias = {'written': False}
    if B1:
        gb = {}
        okb = True
        dvals = {}
        for comp in COMPS:
            def cellcols(l):
                return {('dc', l.c8, l.c6, l.c5): -1.0} if l.bias == 1 else None
            sfree = _struct10(model, LJ, comp, gauge, [dict(a) for a in anc[comp]], False, cellcols)
            chi, dof = max(sj[comp].chi2 - sfree.chi2, 0.0), sj[comp].dof - sfree.dof
            pr = [t for t in point_resid(sj[comp], LJ) if t[3] is not None and any(LJ[i].bias == 1 for i in t[1])]
            zmax = max([abs(t[3]) for t in pr] or [0.0])
            e = {'chi2': chi, 'dof': dof, 'p': chi2_sf(chi, dof), 'n': len(pr), 'max_z': zmax, 'z_s': z_sidak(len(pr))}
            e['pass'] = e['p'] >= ALPHA and zmax <= e['z_s']
            okb = okb and e['pass']
            gb[comp] = e
            dvals[comp] = ([sj[comp].ident_key(('dz', i // 8, i % 8)) for i in range(32)]
                           + [((0.0, 0.0, any(l.c5 == c5 for l in B1)) if c5 == gauge else sj[comp].ident_key(('dn', c5)))
                              for c5 in range(8)])
        bvals = [(dvals['mag'][i][0], dvals['pha'][i][0]) for i in range(40)]
        bb = [dvals['mag'][i][2] and dvals['pha'][i][2] and kept9['mag'][i] and kept9['pha'][i] for i in range(40)]
        be, bints, bkept, bout = bias2_items(bvals, bb)
        for i in bout:
            F.cuts.append('id 9 bias item %d outside the i8 limit at e %d: no bit' % (i, be))
        bias.update(e=be, ints=bints, kept=bkept)
        gb['pass'] = okb
        G['G-B'] = gb
        bias['written'] = okb and any(bkept)
    else:
        G['G-B'] = {'pass': True, 'why': 'no bias 0.5 V locks in band: no bias block (bias readings: flags bit 5)'}
    # G4 (R10c.8): all 256 combinations over the grid, the in-band plan points' rms, the storage bound
    # with id 6 the same ocal_cexp also sums d_I - d_V (ocal_offs): r grows by the largest |d| of an I table
    # plus the largest of a V table (the fitted node values of G7's tables below; interpolation between
    # two nodes stays inside their range)
    dmax = {'V': 0.0, 'I': 0.0}
    for key in ext:
        for k in range(NK):
            if k == GAUGE8:
                continue
            m, p = sj['mag'].ident_key(('d', key[0], key[1], k)), sj['pha'].ident_key(('d', key[0], key[1], k))
            dmax[key[0]] = max(dmax[key[0]], abs(complex(m[0] if m[2] else 0.0, p[0] if p[2] else 0.0)))
    r9 += dmax['V'] + dmax['I']
    cexp_tail = r9 ** 8 / 40320.0 * math.exp(2.0 * r9)
    F.info['cexp_tail'] = cexp_tail
    zeta_ok = {c: (lambda c8, c6, c=c: kept9[c][8 * c8 + c6]) for c in COMPS}
    nu_ok = {c: (lambda c5, c=c: kept9[c][32 + c5]) for c in COMPS}
    ppts = {}
    for l in L0k:
        if _inband(l.av, l.ai):
            ppts.setdefault(_point_key(l), l)
    g4 = {'combinations': 256, 'scale': model.scale}
    ok4 = True
    bad_combos = {c: set() for c in COMPS}
    for comp in COMPS:
        grows, left = grid_forms(ext, gauge, zeta_ok[comp], nu_ok[comp])
        s = sx[comp]
        bound = GAIN2_LSB * 2 ** e9[comp] + cexp_tail
        Gt, combos, nonest = [], [], set()
        for cmb, u in grows:
            v = s.vec(u)
            if v is None or not s.est_vec(v):
                nonest.add(cmb)
                continue
            Gt.append(v)
            combos.append(cmb)
        Gp = [s.vec(corr_keys(l.c8, l.c6, l.c5, l.av, l.ai, gauge, ext)) for l in ppts.values()]
        Gp = np.array([g for g in Gp if g is not None and s.est_vec(g)]).reshape(-1, len(s.keys))
        Gt = np.array(Gt).reshape(-1, len(s.keys))
        qr, qm = mc_quantiles(s.cov, [(Gp, 'rms'), (Gt, 'max')], scale=model.scale)
        zs4 = z_sidak(max(len(Gt), 1))
        if len(Gt):
            se = np.sqrt(np.maximum(np.sum((Gt @ s.cov) * Gt, axis=1), 0.0) * model.scale)
            for cmb, v in zip(combos, se):
                if zs4 * v + bound > LIM_MAX:
                    bad_combos[comp].add(cmb)
        bad_combos[comp] |= nonest
        e = {'grid_rows': len(Gt), 'plan_points': len(Gp), 'q99_rms_ppm': qr * 1e6, 'q99_max_ppm': qm * 1e6,
             'bound_ppm': bound * 1e6, 'not_estimable': sorted(list(c) for c in nonest),
             'left_out': [list(c) for c in left],
             'failing': sorted(list(c) for c in bad_combos[comp])}
        e['pass'] = qm + bound <= LIM_MAX and qr + bound <= LIM_RMS and not nonest
        if e['pass']:
            bad_combos[comp] = set()
            e['failing'] = []
        ok4 = ok4 and e['pass']
        g4[comp] = e
    if bias['written']:
        bb = bias['kept']
        # the bias deltas join v in the same ocal_cexp: r grows by the largest |delta| (both i8 at the limit)
        rb = r9 + math.hypot(BIAS2_LIM, BIAS2_LIM) * BIAS2_LSB * 2 ** bias['e']
        tail_b = rb ** 8 / 40320.0 * math.exp(2.0 * rb)
        bound_b = {c: GAIN2_LSB * 2 ** e9[c] + BIAS2_LSB * 2 ** bias['e'] + tail_b for c in COMPS}
        gbias = {}
        for comp in COMPS:
            s = sx[comp]
            rows = []
            for cmb, u in grid_forms(ext, gauge, lambda c8, c6: bb[8 * c8 + c6], lambda c5: bb[32 + c5])[0]:
                u = dict(u)
                u[('dz', cmb[0], cmb[1])] = u.get(('dz', cmb[0], cmb[1]), 0.0) + 1.0
                if cmb[2] != gauge:
                    u[('dn', cmb[2])] = u.get(('dn', cmb[2]), 0.0) + 1.0
                v = s.vec(u)
                if v is not None and s.est_vec(v):
                    rows.append(v)
            Gb = np.array(rows).reshape(-1, len(s.keys))
            qm = mc_quantiles(s.cov, [(Gb, 'max')], scale=model.scale)[0]
            gbias[comp] = {'rows': len(Gb), 'q99_max_ppm': qm * 1e6, 'bound_ppm': bound_b[comp] * 1e6,
                           'pass': qm + bound_b[comp] <= LIM_MAX}
        G['G-B']['g4_bias'] = gbias
        if not all(gbias[c]['pass'] for c in COMPS):
            G['G-B']['pass'] = False
            bias['written'] = False
    g4['pass'] = ok4
    G['G4'] = g4
    F.info['bad_combos'] = {c: sorted(bad_combos[c]) for c in COMPS}
    # G-P per part (all rounds)
    gp = {}
    for part in sorted({l.part for l in L0}):
        gp[part] = gate_gp(r8, fi, part, model, loo=False)
    G['G-P'] = {'parts': gp, 'pass': all(v['pass'] for v in gp.values())}
    # G-D (R10c.7): the drift set's free offset delta per component
    G['G-D'] = gate_gd(model, L0k, LD, gauge, anc)
    # G6: the held-out sums, absolute and in-cell
    G['G6'] = _g6(r8, P, model, sj, gauge, ext)
    # tables and G7 (the stored integers within 30000)
    viol = []
    for comp in COMPS:
        t = {}
        for key in sorted(ext):
            t[key] = [(0.0, 0.0, True) if k == GAUGE8 else sj[comp].ident_key(('d', key[0], key[1], k)) for k in range(NK)]
            for k in range(NK):
                if t[key][k][2] and abs(int(round(t[key][k][0] / LC.offs_unit(k)))) > LC.OFFS_LIM:
                    viol.append({'comp': comp, 'code': '%s%d' % key, 'node': NODES8[k], 'value': t[key][k][0]})
        F.tables[comp] = t
    G['G7'] = {'violations': viol, 'pass': not viol}
    # G10 (R10c.9 item 3)
    g10, short = {}, []
    for ch in 'VI':
        for c in range(8):
            key = (ch, c)
            lo, hi = _g10_need(fi, key)
            e = ext.get(key)
            st = 'covered'
            if e is None:
                st = 'unread'
            elif e[0] > lo * (1.0 + TOP_TOL) or e[1] < hi * (1.0 - TOP_TOL):
                st = 'short'
            if st != 'covered':
                short.append(key)
            g10['%s%d' % key] = {'need': [lo, hi], 'extent': e, 'state': st}
    G['G10'] = {'codes': g10, 'short': ['%s%d' % k for k in short], 'pass': not short}
    # G11: every zeta and nu with both bits
    miss_z = [(i // 8, i % 8) for i in range(32) if not (kept9['mag'][i] and kept9['pha'][i])]
    miss_n = [c for c in range(8) if not (kept9['mag'][32 + c] and kept9['pha'][32 + c])]
    G['G11'] = {'missing_zeta': miss_z, 'missing_nu': miss_n, 'pass': not miss_z and not miss_n}
    F.extents = {k: list(v) for k, v in ext.items()}
    capl = []
    w = 2.0 * math.pi * FREQ_HZ[fi]
    for l in P.caps:
        lm = sj['mag'].val(corr_keys(l.c8, l.c6, l.c5, l.av, l.ai, gauge, ext))
        lp = sj['pha'].val(corr_keys(l.c8, l.c6, l.c5, l.av, l.ai, gauge, ext))
        if not (math.isfinite(lm) and math.isfinite(lp)):
            continue
        z = _cexp(l.y['mag'] + lm, l.y['pha'] + lp)
        capl.append({'part': l.part, 'drive': l.drive, 'cell': [l.c8, l.c6, l.c5], 'z': [z.real, z.imag],
                     'farad': -1.0 / (w * z.imag) if z.imag else None})
    F.info['capacitor'] = capl
    F._ctx = {'L0': L0, 'L0k': L0k, 'ext': ext, 'ext_in': ext_in, 'gauge': gauge, 'sj': sj, 'sx': sx, 'model': model,
              'ints9': ints9, 'kept9': kept9, 'e9': e9, 'bias': bias, 'bad_combos': bad_combos}
    F.coverage = _coverage(r8, F, sj, gauge)
    _outcome(r8, F)
    return F


def gate_gd(model, locks, drift, gauge, anchors):
    """G-D (R10c.7 item 2): the joint fit of locks plus the drift set (pass 'D') with a free offset delta
    of the drift locks per component, V of the model (window part, step envelope, blocks, insertions);
    refuses when |delta| > z_S99(GD_FAMILY) SE(delta) (3.340). anchors: {comp: [anchor dicts]} (copied).
    Returns {comp: {'delta_ppm', 'se_ppm', 'z_s', 'power90_ppm' (the drift found with power 0.9), 'locks',
    'pass'}, 'pass'}; without a drift set {'pass': False, 'why'}."""
    if not drift:
        return {'pass': False, 'why': 'no drift set (pass D) at this frequency'}
    out = {}
    ok = True
    thr = z_sidak(GD_FAMILY)
    for comp in COMPS:
        s = _struct10(model, list(locks) + list(drift), comp, gauge, [dict(a) for a in anchors[comp]], False,
                      lambda l: {('delta',): 1.0} if l.pas == 'D' else None)
        dv, se, est = s.ident_key(('delta',))
        e = {'delta_ppm': dv * 1e6, 'se_ppm': se * 1e6, 'z_s': thr,
             'power90_ppm': (thr + norm_isf(0.1)) * se * 1e6 if est else None, 'locks': len(drift)}
        e['pass'] = bool(est and abs(dv) <= thr * se)
        ok = ok and e['pass']
        out[comp] = e
    out['pass'] = ok
    return out


def _g6(r8, P, model, sj, gauge, ext):
    """G6 (R8.6, unchanged): the held-out sums. Absolute: y + correction - ln(x_a + x_b) per sum lock inside
    the extents against its covariance (the data's and the fit's), chi2 p >= 0.01, max |z| <= z_S(n),
    in band |r| <= G6_LIM, below the band the larger of G6_LIM and z_S(n) x SE; in-cell: the consecutive
    locks of each sum cell by drive, chi2 p >= 0.01 and max |z| <= z_S."""
    sums = P.sums
    if not sums:
        return {'pass': False, 'why': 'no sum locks at this frequency'}
    out, ok = {}, True
    for comp in COMPS:
        s = sj[comp]
        pts, forms, delta = [], [], []
        for l in sums:
            ev, ei = ext.get(('V', l.c5)), ext.get(('I', l.c6))
            if not (ev and ei and ev[0] <= l.av <= ev[1] and ei[0] <= l.ai <= ei[1]):
                continue
            pa, pb = r8.parts[l.part]['sum_of']
            xa = _cexp(sj['mag'].val({('x', pa): 1.0}), sj['pha'].val({('x', pa): 1.0}))
            xb = _cexp(sj['mag'].val({('x', pb): 1.0}), sj['pha'].val({('x', pb): 1.0}))
            tot = xa + xb
            if not (math.isfinite(tot.real) and math.isfinite(tot.imag)) or tot == 0:
                continue
            wa, wb = (xa / tot).real, (xb / tot).real
            pred = math.log(abs(tot)) if comp == 'mag' else math.atan2(tot.imag, tot.real)
            u = corr_keys(l.c8, l.c6, l.c5, l.av, l.ai, gauge, ext)
            corr = s.val(u)
            u[('x', pa)] = u.get(('x', pa), 0.0) - wa
            u[('x', pb)] = u.get(('x', pb), 0.0) - wb
            if not math.isfinite(corr) or not s.est(u):
                continue
            pts.append(l)
            forms.append(u)
            delta.append(l.y[comp] + corr - pred)
        n = len(pts)
        if not n:
            out[comp] = {'points': 0, 'pass': False, 'why': 'no sum lock inside the extents'}
            ok = False
            continue
        S = _data_cov(model, pts, comp) + s.cov_forms(forms)
        dl = np.array(delta)
        chi, rk, zi = _whiten_chi2(dl, S)
        zl = z_sidak(n)
        lims = [G6_LIM if min(l.av, l.ai) >= BAND8[0] else max(G6_LIM, zl * math.sqrt(S[i, i])) for i, l in enumerate(pts)]
        over = [i for i in range(n) if abs(delta[i]) > lims[i]]
        inb = [abs(delta[i]) for i, l in enumerate(pts) if min(l.av, l.ai) >= BAND8[0]]
        cells = {}
        for i, l in enumerate(pts):
            cells.setdefault((l.part, l.c8, l.c5, l.c6), []).append(i)
        K = []
        for key in sorted(cells):
            ii = sorted(cells[key], key=lambda i: (pts[i].drive, pts[i].lock))
            for a, b in zip(ii[:-1], ii[1:]):
                row = np.zeros(n)
                row[a], row[b] = -1.0, 1.0
                K.append(row)
        if K:
            K = np.array(K)
            cc, nc, zc = _whiten_chi2(K @ dl, K @ S @ K.T)
        else:
            cc, nc, zc = 0.0, 0, []
        e = {'points': n, 'chi2': chi, 'dof': rk, 'p': chi2_sf(chi, rk), 'max_z': max([abs(z) for z in zi] or [0.0]),
             'z_s': zl, 'max_abs_resid_ppm': max(inb or [0.0]) * 1e6, 'over_limit': len(over),
             'incell': {'n': nc, 'chi2': cc, 'p': chi2_sf(cc, nc), 'max_z': max([abs(z) for z in zc] or [0.0]),
                        'z_s': z_sidak(nc)}, 'per_sum': {}}
        for l, dv in zip(pts, delta):
            ps = e['per_sum'].setdefault(l.part, [0, 0.0])
            ps[0] += 1
            ps[1] = max(ps[1], abs(dv) * 1e6)
        e['pass'] = (e['p'] >= ALPHA and e['max_z'] <= e['z_s'] and not over
                     and e['incell']['p'] >= ALPHA and e['incell']['max_z'] <= e['incell']['z_s'])
        ok = ok and e['pass']
        out[comp] = e
    out['pass'] = ok
    return out


def _coverage(r8, F, sj, gauge):
    """The coverage table (R10.6, R10b.6, R10c.9 item 4): per zeta (c8, c6) and nu c5 its values, SEs and
    the (part, c8) pairs that read it; per code-channel its written extent against G10's range, its lowest
    written node, the bottom step's amplitude (V7, I7, I3), 'gains only below A_lo (flags bit 5)'; the
    terminals not steady; per component the laws used, the block SD, G-D; the judged combinations."""
    cx = F._ctx
    L0k, ext = cx['L0k'], cx['ext']
    readers = {}
    for l in L0k:
        readers.setdefault(('z', l.c8, l.c6), set()).add((l.part, l.c8))
        readers.setdefault(('n', l.c5), set()).add((l.part, l.c8))
    gains = {}
    for key in sorted(readers):
        e = {}
        for comp in COMPS:
            if key[0] == 'n' and key[1] == gauge:
                e[comp] = {'value': 0.0, 'se': 0.0}
                continue
            v, se, ok = sj[comp].ident_key(key)
            e[comp] = {'value': v if ok else None, 'se': se if ok else None}
        e['read_by'] = sorted(list(p) for p in readers[key])
        gains['%s%s' % (key[0], ','.join(str(k) for k in key[1:]))] = e
    codes = {}
    for ch in 'VI':
        for c in range(8):
            key = (ch, c)
            e = ext.get(key)
            need = _g10_need(F.fi, key)
            low = None
            if e is not None:
                low = max([a for a in NODES8 if a <= e[0]] or [NODES8[-1]])     # the node bracketing A_lo
            bot = None
            if key in BOTTOM_CODES:
                amps = [(l.av if ch == 'V' else l.ai) for l in L0k if (l.c5 if ch == 'V' else l.c6) == c]
                bot = min(amps) if amps else None
            codes['%s%d' % key] = {'extent': e, 'need': list(need), 'lowest_node': low, 'bottom_step': bot,
                                   'note': ('gains only below %.1f counts (flags bit 5)' % e[0]) if e else 'gains only'}
    return {'gains': gains, 'codes': codes,
            'terminals_not_steady': [t for f, t in r8.not_steady if f == F.fi],
            'laws': {c: cx['model'].nl[c]['kept'] for c in COMPS},
            'block_sd_ppm': {c: math.sqrt(cx['model'].nl[c]['block_var']) * 1e6 for c in COMPS},
            'g_d': {c: F.gates.get('G-D', {}).get(c) for c in COMPS},
            'combinations_judged': 256, 'below_band': F.info.get('g_below')}


def _remeasure_list(r8, F):
    """The re-measure list (R8b.4 table as amended by R10a.6 and R10c.8) of every failing gate of F: per
    gate what to read again and the parts that read it."""
    G, cx = F.gates, F._ctx
    L0 = cx['L0']
    out = []
    if not G['G0']['pass']:
        bad = G['G0']['not_estimable']
        codes = sorted({x.split('@')[0] for x in bad})
        out.append({'gate': 'G0', 'what': 'locks', 'columns': bad,
                    'parts': sorted({l.part for l in L0 if ('V%d' % l.c5) in codes or ('I%d' % l.c6) in codes}),
                    'text': 'node columns without a counted lock: the inward drives of R10a.4 item 4 on the named codes'})
    if not G['G1']['pass']:
        pp = sorted(p for p, v in G['G1']['parts'].items() if not v['pass'])
        out.append({'gate': 'G1', 'what': 'survey', 'parts': pp,
                    'text': 'the survey of the named parts again (contrasts and within-lock pairs >= %d)' % G1_MIN})
    if not G['G2']['pass']:
        pts = G['G2']['refused']
        out.append({'gate': 'G2', 'what': 'points', 'points': pts, 'parts': sorted({p[0] for p in pts}),
                    'text': 'the refused points read again; still failing: their code-channels are cut there '
                            '(R10a.5 item 5) and the cut extents must still cover G10, else the owner decides'})
    if not G['G3']['pass']:
        codes = sorted({t['code'] for c in COMPS for t in G['G3'][c]['tests'] if t['p'] < G['G3'][c]['p_sidak']})
        out.append({'gate': 'G3', 'what': 'locks', 'codes': codes,
                    'parts': sorted({l.part for l in L0 if ('V%d' % l.c5) in codes or ('I%d' % l.c6) in codes}),
                    'text': 'the code on every c8 that reads it; confirmed: no per-c8 table fits the format, the '
                            'owner decides'})
    if not G['G4']['pass']:
        combos = sorted({tuple(c) for comp in COMPS for c in G['G4'][comp]['failing']})
        zs = {(c[0], c[1]) for c in combos}
        out.append({'gate': 'G4', 'what': 'plan', 'combinations': [list(c) for c in combos],
                    'parts': sorted({l.part for l in L0 if (l.c8, l.c6) in zs}),
                    'text': 'P adds the locks for the named combinations; still failing: their zeta items keep no bit '
                            '(R10a.6 G4)'})
    if not G['G-P']['pass']:
        pp = sorted(p for p, v in G['G-P']['parts'].items() if not v['pass'])
        out.append({'gate': 'G-P', 'what': 'top-ups', 'parts': pp,
                    'text': 'the named parts re-read with their noise scaled (R10c.6 item 3)'})
    if not G['G-B']['pass']:
        out.append({'gate': 'G-B', 'what': 'bias', 'parts': sorted({l.part for l in L0 if l.bias == 1} |
                                                                   {l.part for l in cx['model'].P.l1}),
                    'text': 'the bias pass of the named parts again'})
    if not G['G6']['pass']:
        out.append({'gate': 'G6', 'what': 'sum', 'parts': sorted({p for p, v in r8.parts.items() if v['kind'] == 'sum'}),
                    'text': 'the sums re-seated; still failing: the form is refused, the owner decides'})
    if not G['G7']['pass']:
        out.append({'gate': 'G7', 'what': 'none', 'parts': [], 'text': 'no re-measurement: the format bound; the owner decides'})
    if not G['G10']['pass']:
        out.append({'gate': 'G10', 'what': 'none', 'codes': G['G10']['short'], 'parts': [],
                    'text': 'coverage short of R10c.9 item 3: the frequency is not written, the owner decides (D46)'})
    if not G['G11']['pass']:
        mz = set(map(tuple, G['G11']['missing_zeta']))
        out.append({'gate': 'G11', 'what': 'locks', 'zeta': [list(c) for c in sorted(mz)], 'nu': G['G11']['missing_nu'],
                    'parts': sorted({l.part for l in L0 if (l.c8, l.c6) in mz or l.c5 in G['G11']['missing_nu']}),
                    'text': 'the cells without both bits: a pair that reads them'})
    if not G['G-D']['pass']:
        out.append({'gate': 'G-D', 'what': 'none', 'parts': [],
                    'text': 'the drift set differs from the fit (R10c.7 item 2): the frequency is not written and listed'})
    return out


def _outcome(r8, F):
    """Status, the re-measure list, the G4 cuts after a re-measurement and the blocks (R8.6 items 6, 7;
    R8b.4; R10a.6; R10c.8)."""
    G = F.gates
    failing = [g for g in GATE_ORDER if g in G and not G[g]['pass']]
    F.failing = failing
    if r8.caps is not None and not ((r8.caps >> LC.CAP_OCAL_OFFS) & 1 and (r8.caps >> LC.CAP_OCAL_GAIN2) & 1):
        F.status = 'refused'
        F.reasons.append('the run\'s firmware lacks capability bit 29 or 30: no sections 6 and 9 are sent')
        return
    F.remeasure = _remeasure_list(r8, F) if failing else []
    if failing:
        final = [g for g in failing if GATE_ROLE[g] == 'final']
        hard = [g for g in failing if GATE_ROLE[g] == 'fi']
        if final:
            F.status = 'refused'
            F.reasons.append('%s failing: the frequency is not written and listed, the owner decides (R10c.7 item 2, '
                             'R10c.9 item 3, G7)' % ', '.join(final))
            return
        if F.fi not in r8.remeasured:
            F.status = 'pending'
            F.reasons.append('gates failing: %s; re-measure first (R8b.4), then fit again' % ', '.join(failing))
            if hard:
                F.reasons.append('fi-level gates %s: still failing after the re-measurement, the fi is refused' % ', '.join(hard))
            return
        if hard:
            F.status = 'refused'
            F.reasons.append('still failing after the re-measurement: %s (every gate refuses, R10c.8)' % ', '.join(hard))
            return
        F.status = 'written with cuts'
        F.reasons.append('G4 still failing after the re-measurement: the failing combinations\' zeta items keep no bit')
    else:
        F.status = 'written'
    _build_blocks(F, failing)


def _build_blocks(F, failing):
    """The id-9 block (dict for lc1020e.gain2_build) and the id-6 block of a written fi: G4's cuts (zeta
    items of failing combinations keep no bit), the bias block where G-B passed, the cross-mask rule
    (a V entry needs nu's two bits, an I entry some zeta of its c6 with both), every node outside the
    two nodes that bracket the extent 0 (ocal_dlook interpolates only inside [A_lo, A_hi])."""
    cx = F._ctx
    ext, kept, ints, e9, bias = cx['ext'], cx['kept9'], cx['ints9'], cx['e9'], cx['bias']
    kept = {c: list(kept[c]) for c in COMPS}
    ints = {c: list(ints[c]) for c in COMPS}
    if 'G4' in failing:
        for comp in COMPS:
            for c8, c6, c5 in cx['bad_combos'][comp]:
                i = 8 * c8 + c6
                if kept[comp][i]:
                    kept[comp][i] = False
                    ints[comp][i] = 0
                    F.cuts.append('G4 %s (c8 %d, c6 %d, c5 %d): zeta[%d][%d] %s keeps no bit'
                                  % (comp, c8, c6, c5, c8, c6, comp))
    zm = sum(1 << i for i in range(32) if kept['mag'][i])
    zp = sum(1 << i for i in range(32) if kept['pha'][i])
    nm = sum(1 << c for c in range(8) if kept['mag'][32 + c])
    npa = sum(1 << c for c in range(8) if kept['pha'][32 + c])
    g9 = {'zm': zm, 'zp': zp, 'nm': nm, 'np': npa, 'e_mag': e9['mag'], 'e_pha': e9['pha'],
          'items': [(ints['mag'][i] if kept['mag'][i] else 0, ints['pha'][i] if kept['pha'][i] else 0) for i in range(40)]}
    bias_ok = bool(bias.get('written'))
    if bias_ok:
        bk = [bias['kept'][i] and kept['mag'][i] and kept['pha'][i] for i in range(40)]
        g9.update(bv=1, be=bias['e'], bzm=sum(1 << i for i in range(32) if bk[i]),
                  bnm=sum(1 << c for c in range(8) if bk[32 + c]),
                  deltas=[bias['ints'][i] if bk[i] else (0, 0) for i in range(40)])
        bias_ok = any(bk)
        if not bias_ok:
            g9.update(bv=0, be=0, bzm=0, bnm=0, deltas=None)
    entries = {}
    mv = mi = 0
    for key in sorted(ext):
        ch, c = key
        if ch == 'V':
            ok = (nm >> c) & 1 and (npa >> c) & 1
        else:
            ok = any((zm >> (8 * c8 + c)) & 1 and (zp >> (8 * c8 + c)) & 1 for c8 in range(4))
        if not ok:
            F.cuts.append('%s%d: its gains keep no bits (cross-mask rule), no d' % key)
            continue
        e = ext[key]
        lo16 = max(int(math.ceil(16.0 * e[0])), int(math.ceil(16.0 * NODES8[-1])))
        hi16 = min(int(math.floor(16.0 * e[1])), int(16.0 * NODES8[0]))
        if not lo16 < hi16:
            F.cuts.append('%s%d: extent %.3f .. %.3f too short for an entry, no d' % (key[0], key[1], e[0], e[1]))
            continue
        kmin = max([k for k in range(NK) if NODES8[k] >= e[1]] or [0])
        kmax = min([k for k in range(NK) if NODES8[k] <= e[0]] or [NK - 1])
        nodes = []
        for k in range(NK):
            if k == GAUGE8 or not kmin <= k <= kmax:
                nodes.append((0, 0))
                continue
            vm, vp = F.tables['mag'][key][k], F.tables['pha'][key][k]
            u = LC.offs_unit(k)
            nodes.append((int(round(vm[0] / u)) if vm[2] else 0, int(round(vp[0] / u)) if vp[2] else 0))
        entries[key] = (lo16, hi16, nodes)
        if ch == 'V':
            mv |= 1 << c
        else:
            mi |= 1 << c
    F.bias_ok = bias_ok
    F.masks = (mv, mi)
    F.g9 = g9
    F.block6 = LC.offs_block(1 | (2 if bias_ok else 0), mv, mi, entries)


def _g9_from_id1(blk):
    """An id-1 block (332 bytes: masks, pad, 32 + 8 f32 pairs) as an id-9 block dict under R10c.10 (e rule,
    rounding, integer limits; an item outside keeps no bit). Returns (dict, [items left out])."""
    zm, zp, nm, npa, _ = struct.unpack_from('<IIBBH', blk, 0)
    vals = {'mag': [], 'pha': []}
    bits = {'mag': [], 'pha': []}
    for i in range(40):
        re, im = struct.unpack_from('<ff', blk, 12 + 8 * i)
        bm = (zm >> i) & 1 if i < 32 else (nm >> (i - 32)) & 1
        bp = (zp >> i) & 1 if i < 32 else (npa >> (i - 32)) & 1
        ok = math.isfinite(re) and math.isfinite(im) and (re != 0.0 or im != 0.0)
        vals['mag'].append(math.log(math.hypot(re, im)) if ok else 0.0)
        vals['pha'].append(math.atan2(im, re) if ok else 0.0)
        bits['mag'].append(bool(bm) and ok)
        bits['pha'].append(bool(bp) and ok)
    e, ints, kept, lost = {}, {}, {}, []
    for comp in COMPS:
        e[comp], ints[comp], kept[comp], out = gain2_items(vals[comp], bits[comp], comp)
        lost += ['%s item %d' % (comp, i) for i, _ in out]
        lost += ['%s item %d (not finite)' % (comp, i) for i in range(40)
                 if bits[comp][i] is False and ((((zm if comp == 'mag' else zp) >> i) & 1) if i < 32 else
                                                (((nm if comp == 'mag' else npa) >> (i - 32)) & 1))]
    d = {'zm': sum(1 << i for i in range(32) if kept['mag'][i]), 'zp': sum(1 << i for i in range(32) if kept['pha'][i]),
         'nm': sum(1 << c for c in range(8) if kept['mag'][32 + c]),
         'np': sum(1 << c for c in range(8) if kept['pha'][32 + c]), 'e_mag': e['mag'], 'e_pha': e['pha'],
         'items': [(ints['mag'][i], ints['pha'][i]) for i in range(40)]}
    return d, lost


class Run8Fit(object):
    """r8 (Run8), fits {fi: Freq8}, active {id: body} of the active record, body (bytes or None), why,
    carried {fi: text} (what build_body8 did with each frequency not written)."""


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
    rf.body, rf.why, rf.carried = build_body8(r8, rf)
    return rf


def build_body8(r8, rf):
    """(body, None, carried) or (None, why, carried): ids 0, 2 .. 5 (the RUNFILE's sections, else the
    active record's), 6 and 9, never id 1 (R10c.12 ocal_fit item 4). A written frequency: its id-9 and
    id-6 blocks. A frequency not written (pending, refused, not calibrated) carries its gains and its
    id-6 block together, or neither (both blocks 0): together when the active record holds a gain
    section (id 9: the block as is; id 1: the f32 factors converted under R10c.10, and when an item is
    lost in the conversion, neither) and id 6. carried {fi: text}."""
    act = rf.active
    carried = {}
    if r8.caps is not None and not ((r8.caps >> LC.CAP_OCAL_OFFS) & 1 and (r8.caps >> LC.CAP_OCAL_GAIN2) & 1):
        return None, 'the firmware of the run lacks capability bit 29 or 30: nothing is sent', carried
    if not [fi for fi, f in rf.fits.items() if f.status in ('written', 'written with cuts')]:
        return None, 'no frequency is written: OCAL_WRITE is not sent (R8.6 item 6)', carried
    g9_act, g1_act, o_act = act.get(LC.SID_GAIN2), act.get(LC.SID_GAIN), act.get(LC.SID_OFFS)
    if o_act is not None and o_act[:LC.OFFS_HDR] != LC.offs_header():
        raise ValueError('the active record\'s id-6 header differs from this format: its blocks cannot be carried')
    g9p = LC.gain2_parse(g9_act) if g9_act is not None else None
    blocks, offs = [], LC.offs_header()
    zero6 = b'\0' * LC.OFFS_BLOCK
    for fi in range(6):
        f = rf.fits[fi]
        if f.status in ('written', 'written with cuts'):
            blocks.append(f.g9)
            offs += f.block6
            continue
        o6 = o_act[LC.OFFS_HDR + fi * LC.OFFS_BLOCK:LC.OFFS_HDR + (fi + 1) * LC.OFFS_BLOCK] if o_act is not None else None
        if o6 is not None and g9p is not None:
            blocks.append(g9p[fi])
            offs += o6
            carried[fi] = 'gains (id 9) and id 6 carried from the active record'
        elif o6 is not None and g1_act is not None:
            d, lost = _g9_from_id1(g1_act[fi * 332:(fi + 1) * 332])
            if lost:
                blocks.append(None)
                offs += zero6
                carried[fi] = 'neither carried: the id-1 gains lose %s under R10c.10' % ', '.join(lost)
            else:
                blocks.append(d)
                offs += o6
                carried[fi] = 'gains (id 1 converted to id 9, e mag %d, e pha %d) and id 6 carried' % (d['e_mag'], d['e_pha'])
        else:
            blocks.append(None)
            offs += zero6
            carried[fi] = 'both blocks 0 (the active record holds no gain section and id 6 for it)'
    gain2 = LC.gain2_build(blocks)
    kw = {'gain2': gain2, 'offs': offs}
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
    return build_body(**kw), None, carried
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
    """The report as a JSON-able dict per frequency index, and the body line."""
    out = {}
    for fi, f in sorted(rf.fits.items()):
        tab = {}
        for comp, t in f.tables.items():
            tab[comp] = {'%s%d' % k: [{'node': NODES8[i], 'value': v[0], 'se': v[1], 'identified': v[2]}
                                      for i, v in enumerate(vals)] for k, vals in t.items()}
        out[str(fi)] = _clean({'hz': FREQ_HZ[fi], 'status': f.status, 'reasons': f.reasons, 'failing': f.failing,
                               'gates': f.gates, 'remeasure': f.remeasure, 'cuts': f.cuts,
                               'extents': {'%s%d' % k: v for k, v in f.extents.items()}, 'tables': tab,
                               'info': f.info, 'bias_ok': f.bias_ok, 'masks': list(f.masks), 'coverage': f.coverage,
                               'id9': f.g9, 'carried': getattr(rf, 'carried', {}).get(fi)})
    out['body'] = {'bytes': len(rf.body) if rf.body else 0, 'why': rf.why}
    return out


def _gate_text(name, g):
    """One text line of a gate with its values, n and z_S."""
    if 'why' in g and len(g) <= 2:
        return g['why']
    if name == 'G0':
        return '%d in-band node columns, not estimable: %s' % (g['columns'], ', '.join(g['not_estimable']) or 'none')
    if name == 'G1':
        bad = ['%s %d / %d' % (p, v['contrasts'], v['pairs']) for p, v in sorted(g['parts'].items()) if not v['pass']]
        return ('%d parts; below %d contrasts / pairs: %s; laws separable: mag %s, pha %s'
                % (len(g['parts']), G1_MIN, ', '.join(bad) or 'none', g['separable']['mag'], g['separable']['pha']))
    if name == 'G2':
        return '; '.join('%s %d points max z %.3g (z_S %.3g), %d refused, lack of fit chi2 %.4g / %d p %.3g'
                         % (c, g[c]['n'], g[c]['max_z'], g[c]['z_s'], g[c]['refused'], g[c]['lof_chi2'],
                            g[c]['lof_dof'], g[c]['p']) for c in COMPS)
    if name == 'G3':
        return '; '.join('%s %d code-channels, smallest p %.3g (Sidak %.3g)'
                         % (c, len(g[c]['tests']), g[c]['p_min'], g[c]['p_sidak']) for c in COMPS)
    if name == 'G4':
        return 'scale %.3g; %s' % (g['scale'], '; '.join(
            '%s %d grid rows: q99 max %.1f + bound %.0f (<= %.0f), q99 rms over %d points %.1f + bound (<= %.0f); '
            'failing %d, not estimable %d' % (c, g[c]['grid_rows'], g[c]['q99_max_ppm'], g[c]['bound_ppm'], LIM_MAX * 1e6,
                                              g[c]['plan_points'], g[c]['q99_rms_ppm'], LIM_RMS * 1e6,
                                              len(g[c]['failing']), len(g[c]['not_estimable'])) for c in COMPS))
    if name == 'G-P':
        bad = ['%s (%s)' % (p, ', '.join('%s %.4g / %d > %.4g' % (c, v[c]['chi2'], v[c]['dof'], v[c]['q99'])
                                         for c in COMPS if not v[c]['pass']))
               for p, v in sorted(g['parts'].items()) if not v['pass']]
        return '%d parts; failing: %s' % (len(g['parts']), '; '.join(bad) or 'none')
    if name == 'G-B':
        parts = []
        for c in COMPS:
            e = g.get(c)
            if e:
                parts.append('%s chi2 %.4g / %d p %.3g max z %.3g over %d (z_S %.3g)'
                             % (c, e['chi2'], e['dof'], e['p'], e['max_z'], e['n'], e['z_s']))
        for c, e in sorted(g.get('g4_bias', {}).items()):
            parts.append('%s bias q99 max %.1f + bound %.1f' % (c, e['q99_max_ppm'], e['bound_ppm']))
        return '; '.join(parts) or g.get('why', '')
    if name == 'G6':
        return '; '.join(('%s %d points chi2 %.4g / %d p %.3g max z %.3g (z_S %.3g) max |r| in band %.1f ppm (<= %g), '
                          '%d over their limit; in-cell n %d p %.3g max z %.3g'
                          % (c, g[c]['points'], g[c]['chi2'], g[c]['dof'], g[c]['p'], g[c]['max_z'], g[c]['z_s'],
                             g[c]['max_abs_resid_ppm'], G6_LIM * 1e6, g[c]['over_limit'], g[c]['incell']['n'],
                             g[c]['incell']['p'], g[c]['incell']['max_z']))
                         if g[c].get('points') else '%s %s' % (c, g[c].get('why', 'no points')) for c in COMPS)
    if name == 'G7':
        return '%d violations' % len(g['violations'])
    if name == 'G10':
        bad = ['%s %s (need %.1f .. %.1f, extent %s)' % (k, v['state'], v['need'][0], v['need'][1], v['extent'])
               for k, v in sorted(g['codes'].items()) if v['state'] != 'covered']
        return 'not covered: %s' % (' | '.join(bad) if bad else 'none')
    if name == 'G11':
        return 'missing zeta %s, nu %s' % (g['missing_zeta'] or 'none', g['missing_nu'] or 'none')
    if name == 'G-D':
        return '; '.join('%s delta %+.1f SE %.1f ppm (|delta| <= %.3f SE), power 0.9 at %s ppm, %d locks'
                         % (c, g[c]['delta_ppm'], g[c]['se_ppm'], g[c]['z_s'],
                            '%.1f' % g[c]['power90_ppm'] if g[c]['power90_ppm'] is not None else '-', g[c]['locks'])
                         for c in COMPS)
    return str(g)


def _coverage_text(cv):
    """The coverage table's lines (R10c.9 item 4)."""
    lines = []
    for k, v in sorted(cv.get('codes', {}).items()):
        e = v['extent']
        lines.append('  code %s: G10 range %.1f .. %.1f; extent %s; lowest node %s; bottom step %s; %s'
                     % (k, v['need'][0], v['need'][1], '%.1f .. %.1f' % tuple(e) if e else 'none',
                        v['lowest_node'], '%.1f' % v['bottom_step'] if v['bottom_step'] is not None else '-', v['note']))
    for k, v in sorted(cv.get('gains', {}).items()):
        vals = []
        for c in COMPS:
            x = v[c]
            vals.append('%s %s' % (c, '%+.1f +- %.1f ppm' % (x['value'] * 1e6, x['se'] * 1e6)
                                   if x['value'] is not None else 'not identified'))
        lines.append('  %s: %s; read by %s' % (k, ', '.join(vals), ', '.join('%s c8 %d' % tuple(p) for p in v['read_by'])))
    for t in cv.get('terminals_not_steady', []):
        lines.append('  terminal %s: autoranged, not steady' % t)
    if cv:
        lines.append('  laws: mag %s, pha %s; block SD mag %.1f, pha %.1f ppm; combinations judged %d'
                     % ('/'.join(cv['laws']['mag']) or '-', '/'.join(cv['laws']['pha']) or '-',
                        cv['block_sd_ppm']['mag'], cv['block_sd_ppm']['pha'], cv['combinations_judged']))
    return lines


def report_text8(rf):
    """The report as text (R8.6 item 8 with R10c.5's noise lines and R10c.9 item 4's coverage table)."""
    lines = []
    for fi, f in sorted(rf.fits.items()):
        lines.append('fi %d (%g Hz): %s' % (fi, FREQ_HZ[fi], f.status))
        for r in f.reasons:
            lines.append('  ' + r)
        c = getattr(rf, 'carried', {}).get(fi)
        if c:
            lines.append('  ' + c)
        if not f.gates:
            continue
        for line in f.info.get('noise_lines', []):
            lines.append('  noise: ' + line)
        for p, v in sorted(f.info.get('gp_scale', {}).items()):
            lines.append('  G-P scale %s: mag %.3f, pha %.3f (window part of V, R10c.8)' % (p, v['mag'], v['pha']))
        v = f.info.get('vcal', {})
        lines.append('  V-cal: %s' % ('chi2 %.4g on rank %d (0.99 quantile %.4g), V scaled by %.3g'
                                      % (v['chi2'], v['rank'], v['q99'], v['scale']) if 'chi2' in v else v.get('why')))
        for name in GATE_ORDER:
            g = f.gates.get(name)
            if g is not None:
                lines.append('  %-4s %s  %s' % (name, 'pass' if g['pass'] else 'FAIL', _gate_text(name, g)))
        lines.append('  id 9: e mag %d, e pha %d' % (f.info['e']['mag'], f.info['e']['pha']))
        for comp in COMPS:
            for key, vals in sorted(f.tables.get(comp, {}).items()):
                lines.append('  %s %s%d (ppm / urad +- SE): %s' % (comp, key[0], key[1], ' '.join(
                    '%g:%+.1f+-%.1f' % (NODES8[k], v[0] * 1e6, v[1] * 1e6) for k, v in enumerate(vals)
                    if v[2] and k != GAUGE8)))
        lines.append('  coverage:')
        lines += _coverage_text(f.coverage)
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
