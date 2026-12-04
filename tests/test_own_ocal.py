#!/usr/bin/env python3
"""test_own_ocal.py - the own calibration area of our build (firmware/own/ocal.s), emulator
tests o01..o29 of the area; o30 / o31 the event OCAL_CHANGED of PROTOCOL.md 10 / 16; o32..o35 the
DAC test amplitude OCAL_LEVEL of PROTOCOL.md 16.6 (and o17's OCAL_LEVEL session); o50..o68 the
amplitude correction of section id 6 OFFS (OWN_CAL_DESIGN.md revision 8 with 8a / 8b / 8c:
R8.8, R8b.6 item 4, R8c.8), capability bit 29; o69 the overload record of a locked saturating cell
(MEASUREMENT_FIX_DESIGN.md revision 18a, B4); o70..o77 section id 9 GAIN2 and id-6 valid bit 2
(OWN_CAL_DESIGN.md revision 10a with 10c: R10a.8, R10c.10, R10c.12, R10c.13), capability bit 30, with
the host model G2Model (the same float32 rule as OffsModel) and tools/lc1020e.py's gain2_validate,
gain2_bias_ok, offs_validate, image_caps, OcalInfo.parse and Meter.gain2_guard.

Revision 8 cases: expected values come from the design's rules (record layout R8b.6 item 1, value
rules R8.4 item 3 / R8b.6 item 2, lookup R8b.6 item 3, series R8c.6 item 6, reference term R8c.4,
flags R8.5 item 4 / R8c.6 item 5) through a host model written here (OffsModel): float32 at every
operation in the order of ocal.s (each Python double result rounded to float32 with fr(): for +,
-, *, / and sqrt of float32 operands one rounding of the double result equals the IEEE single
result, since 53 >= 2 x 24 + 2), and a float64 model of the same formulas for the accuracy bounds.
o55, o56 and o66 also need the build of commit 7dd73bd (the firmware on the meter before revision
8): OCAL_OLD=<its firmware/build/own directory> with APP_OWN.bin and app_own.elf; without it those
three fail and say so. o75 needs the build of commit 6098963 (revision 8, before revision 10a):
OCAL_R8=<its firmware/build/own directory> with APP_OWN.bin, app_own.elf and APP_OWN.uf2, and our
firmware/build/own/APP_OWN.uf2; without them it fails and says so.

Usage (from the repository root, after `make -C starter`, `make -C bootloader slot` and
`make -C firmware own`):
    <python with unicorn 2.1.4> tests/test_own_ocal.py [case-name-prefix ...]
o01 also needs the build of the same tree without ocal.s (the commit before the integration, `make
own` there): OCAL_REF=<its firmware/build/own directory> in the environment; without it o01 fails
and says so.

Specification: the rules of the calibration area (the flash layout, the load, the atomic write, the
validation, the commands, the level monitor) with the choices of the integration (capability bit
CAP_OCAL, the MEASURE byte, O_OCAL: read from own.inc / cmd.s below, not assumed), and the interface
comments of firmware/own/ocal.s. Expected values come from those rules (each case's docstring names
the rule), from the slot model below (`model_*`: after every commit the new record is the active
one; rule G1 refuses a write only when it could not outrank the other slot's own record in force
with sequence 0xFFFFFFFE), from an independent reading of the record format in
Python (`ref_eval` / `ref_active`, the load steps 1..3: CRC-valid slots, candidates, the higher sequence), or from the window sums the firmware
used (float64 recomputation). Nothing is taken from the firmware's own answer as its expectation.

Rigs:
  - DRig: our image in tests/meter_model.py flash mode 'app' without starter or slots (the
    test_own_save.py style), system memory with the test UID (test_own_control.OwnMeter), the
    eight area pages added to the pages application code may write (until meter_model.py has them);
    functions and the command handlers called directly with SP =
    0x200163A8, request payloads at 0x20020000, answers at 0x20020401 (odd: the handlers store
    unaligned, as into CT_ANSB + 1; above the 128 KiB the firmware uses, since revision 8 stages
    OCAL_WRITE bodies at 0x2001E000..0x2001FFDF). Every erase / program is logged by the model; a store
    outside the model's gate is a violation and ends the call.
  - Ctl: test_own_control.Ctl (mode 'app' with timing, IWDG, USB, the measurement path), the area
    filled through its `patch` hook before the start.

Watches:
  - m15 (o17): UC_HOOK_MEM_WRITE on the settings / calibration RAM 0x2000057C..0x2000118F and on
    OWN_STAGE, plus every store whose PC lies in ocal.s: it must lie in OWN_OCAL or the stack.
  - flash: every logged operation of every case lies in 0x08062000..0x08065FFF, and the settings
    copies A / B and the record pages are compared before and after the cases that write.
  The model has no read watch (unicorn read hooks are not used, meter_model.py header), so o22
  checks the section pointers and the walk's bound instead of the reads themselves.

RUN LIMIT: the cases are 70 runs of this file at most (one per prefix; o01 is eight cases o01a..o01h,
one per stage-1 input); o21 makes 674 commits in
one DRig (each a small record), o03 / o05 about 150 cut runs; o53 about 400 ocal_gain calls.
"""

import cmath
import math
import os
import re
import struct
import subprocess
import sys
import zlib

from unicorn import UC_HOOK_MEM_WRITE, UC_HOOK_CODE
from unicorn.arm_const import (UC_ARM_REG_SP, UC_ARM_REG_R1, UC_ARM_REG_R4, UC_ARM_REG_R5, UC_ARM_REG_PC,
                               UC_ARM_REG_R0, UC_ARM_REG_R3, UC_ARM_REG_S0, UC_ARM_REG_S1, UC_ARM_REG_S2,
                               UC_ARM_REG_S3)

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import test_own_control as T  # noqa: E402
from test_own_control import Ctl, OwnMeter, check, UID, LSI, PERIOD_MIN, stretch_in  # noqa: E402
from meter_model import (SET_A, SET_B, REC0, REC_END, ERASE_CUTS, WORD_CUTS, REPO, APP, OWN_ELF, nm,  # noqa: E402
                         own_image)
from measure_model import DutSource, RANGE_OHM, GAIN  # noqa: E402
from test_own_measure import func_ranges, settings  # noqa: E402

CASES = []
NOTES = []

# ---- constants of own.inc / cmd.s, read from the sources (the integration may move them) ----
OWN = os.path.join(REPO, 'firmware', 'own')


def _equ(name, path):
    m = re.search(r'^\s*\.equ\s+%s,\s*([^@\n]+)' % name, open(path).read(), re.M)
    if m is None:
        raise AssertionError('%s not defined in %s (integration edits applied?)' % (name, path))
    v = m.group(1).strip()
    s = re.fullmatch(r'1\s*<<\s*(\d+)', v)
    return 1 << int(s.group(1)) if s else int(v, 0)


INC = os.path.join(OWN, 'own.inc')
OCAL_BASE, OCAL_SLOT, OCAL_END = _equ('OCAL_BASE', INC), _equ('OCAL_SLOT', INC), _equ('OCAL_END', INC)
OWN_RAM = 0x20018000
OWN_OCAL = OWN_RAM + _equ('O_OCAL', INC)
OCAL_SIZE = _equ('OCAL_SIZE', INC)
OWN_STAGE = OWN_RAM + _equ('O_STAGE', INC)
OWN_MEAS = OWN_RAM + _equ('O_MEAS', INC)
OWN_CTL = OWN_RAM + _equ('O_CTL', INC)
OWN_SAVE = OWN_RAM + _equ('O_SAVE', INC)
CAP_OCAL = _equ('CAP_OCAL', INC)
MEASURE_SIZE = _equ('MEASURE_SIZE', os.path.join(OWN, 'cmd.s'))
OCAL_BYTE = MEASURE_SIZE - 1
OCAL_PAGES = frozenset(range(OCAL_BASE, OCAL_END, 0x800))

# ocal.s state offsets (ocal.s header)
OCS = dict(FLAGS=0x00, ACT=0x04, ASEQ=0x08, OSEQ=0x0C, PRES=0x1C, REJ=0x20, META=0x24, GAIN=0x28, CLIP=0x2C,
           SETTLE=0x30, MON=0x34, BIAS=0x38, TMAX=0x3C, GFREQ=0x40, MFREQ=0x44, LOCK=0x48, LOCKT=0x4C,
           XNEXT=0x50, XTOT=0x54, XCRC=0x58, XON=0x5C, TST=0x60, TKIND=0x64, TTICK=0x68, TCNT=0x6C,
           GFL=0x70, RFL=0x74, RST=0x78, KIND=0x7C, MZN=0x90, MNU=0x94, RAW=0xA0, TRACE=0xE0,
           DAMP=0x10, DUSED=0x14, DCLAMP=0x18,     # revision 7 (OCAL_LEVEL)
           OFF=0x2E0, OFREQ=0x2E4, OSN=0x300, OIR=0x33C, OEND=0x374,    # revision 8 (R8b.6 item 2, R8c.6 item 7)
           G2=0x2E8, GFMT=0x2EC)                                       # revision 10a (ocal.s OCS_G2, OCS_GFMT)
# the OCAL_WRITE staging buffer of own.inc (R8b.6 item 2, R8c.3 item 1); before revision 8 it was OWN_OCAL + 0x2E0
STG = _equ('OCAL_STG', INC)
STG_SIZE = _equ('OCAL_STG_SIZE', INC)
BOOT_PREV = _equ('BOOT_PREV', INC)
CAP_OCAL_OFFS = _equ('CAP_OCAL_OFFS', INC)
BODY_MAX = 0x1FA0                               # R8b.6 item 2
OF = dict(ACTIVE=1, V0=2, V1=4, NEWER=8, UID=16, SECT=32, RETAKE=64, LOCK=128, XFER=256, TRACE=512)
MAGIC = 0x4C41434F
MAXS = 0xFFFFFFFE
S_OK, S_UNKNOWN, S_BAD, S_NOTNOW, S_BUSY, S_STORAGE, S_SAFETY, S_XCRC = range(8)
FL_OK, FL_GATE, FL_VERIFY = 0, 1, 5
OK2 = struct.pack('<H', 0x4F4B)
FREQS = (100, 120, 1000, 10000, 100000, 60)
LENS = {0: 32, 1: 1992, 2: 64, 3: 84, 4: 28, 5: 4, 6: 5848, 9: 1560}
GE = 332
NAN = 0x7FC00000

# vendor / control words
V_FREQ, V_LEVEL, V_SCREEN, V_RANGE, V_HOLD = 0x20001144, 0x20001138, 0x20001168, 0x2000114C, 0x200011A4
V_CAL_RUN, V_CAL_TYPE, V_TICK, V_Z, V_THETA = 0x200050E4, 0x200050E0, 0x20000480, 0x200050C4, 0x200050CC
V_C5, V_C6, V_C8 = 0x200011C5, 0x200011C6, 0x200011C8
V_MAX1, V_MIN1, V_MAX2, V_MIN2 = 0x200011CA, 0x200011CC, 0x200011D2, 0x200011D4
USR_TAB = 0x20000B20
CT_FLAGS, CT_J_ACTIVE, CT_J_CMD = OWN_CTL + 0x004, OWN_CTL + 0x0B0, OWN_CTL + 0x0B4
SAVE_FLAGS, SVO_OCAL = OWN_SAVE + 0x00, OWN_SAVE + 0x1C
CF_OFF, CF_OFF_WAIT = 0x02, 0x04
SF_REWRITE_A = 0x40
C_CALIBRATE, C_BOOT_BEGIN = 0x27, 0x85
MO = dict(SETL=0x0C, TSET=0x10, FREQ=0x14, LEVEL=0x18, BIAS=0x1C, SPEED=0x20, SCREEN=0x24, CODES=0x28,
          SEQ=0x2C, K=0x54, SUM=0x6C, TARM=0x08, N=0x3C)
SP_TOP = 0x200163A8
PAY, ANS = 0x20020000, 0x20020401              # outside 0x20000000..0x2001FFFF (the staging buffer)
V_BIAS = 0x2000113C                             # own.inc: bias, float volts
V_BLOCK = 0x2000057C

# commands for the Ctl rig (test_own_control's table, extended here when it lacks them)
T.C.update(OCAL_INFO=0x30, OCAL_READ=0x31, OCAL_WRITE=0x32, OCAL_ROLLBACK=0x33, OCAL_LOCK=0x34, OCAL_RAW=0x35,
           OCAL_TRACE=0x36, MONITOR=0x37, OCAL_LEVEL=0x38)
T_COMMIT = 4.0          # tools/lc1020e.py T_SAVE for the last OCAL_WRITE chunk and OCAL_ROLLBACK (4.3)


def case(fn):
    CASES.append(fn)
    return fn


def u32(b, o=0):
    return struct.unpack_from('<I', b, o)[0]


def f2u(x):
    return struct.unpack('<I', struct.pack('<f', x))[0]


def u2f(v):
    return struct.unpack('<f', struct.pack('<I', v & 0xFFFFFFFF))[0]


def f32(x):
    return u2f(f2u(x))


# ---------------------------------------------------------------- records (the record layout)

def section(sid, body):
    return struct.pack('<HH', sid, len(body)) + body


def meta(t=1763769600, note=b'o-test'):
    return section(0, struct.pack('<I', t) + note.ljust(28, b'\0'))


def gain_entry(zm=0, zp=0, nm=0, np_=0, zeta=None, nu=None, pad=0):
    """One frequency of GAIN: masks, pad, zeta[32] (index 8 c8 + c6), nu[8]; factors default 1."""
    zeta = zeta or {}
    nu = nu or {}
    b = struct.pack('<IIBBH', zm, zp, nm, np_, pad)
    for k in range(32):
        z = zeta.get(k, 1 + 0j)
        b += struct.pack('<ff', z.real, z.imag)
    for k in range(8):
        z = nu.get(k, 1 + 0j)
        b += struct.pack('<ff', z.real, z.imag)
    assert len(b) == GE
    return b


def gain(entries):
    """GAIN section from {fi: entry bytes}; absent frequencies all masks 0."""
    return section(1, b''.join(entries.get(fi, gain_entry()) for fi in range(6)))


def clip(table=None):
    """CLIP from {(channel, code): (lo, hi)}, the rest 0 / 4095."""
    table = table or {}
    return section(2, b''.join(struct.pack('<HH', *table.get((ch, c), (0, 4095))) for ch in (0, 1) for c in range(8)))


def settle(table=None):
    """SETTLE from {(kind, fi): ms}, the rest the defaults 26 (kinds 0..4) / 5 (kinds 5, 6)."""
    table = table or {}
    return section(3, b''.join(struct.pack('<H', table.get((k, fi), 26 if k < 5 else 5))
                               for k in range(7) for fi in range(6)))


def monitor(kv):
    """MONITOR from {fi: kV}."""
    mask = sum(1 << fi for fi in kv)
    return section(4, struct.pack('<I', mask) + b''.join(struct.pack('<f', kv.get(fi, 0.0)) for fi in range(6)))


def bias(limit=4, pad=0):
    return section(5, struct.pack('<HH', limit, pad))


def record(body, seq, uid=UID, fmt=1, revoked=False, socrc=0, bad_crc=False):
    """A record as the meter writes it: header 0x38 bytes, revoke word, CRC-32 of bytes
    0x00..0x37 then 0x40..length-1 (zlib.crc32 = the reflected 0xEDB88320 CRC of save.s)."""
    L = 0x40 + len(body)
    h = struct.pack('<IHHII', MAGIC, fmt, 0x40, L, seq) + bytes(uid) + struct.pack('<I', socrc) + bytes(0x18)
    assert len(h) == 0x38
    crc = zlib.crc32(h + body) ^ (1 if bad_crc else 0)
    return h + struct.pack('<II', 0 if revoked else 0xFFFFFFFF, crc) + body


FOREIGN = bytes(range(0x30, 0x3C))


def ref_eval(img):
    """Load step 1 (CRC-valid, own, in force) on the bytes of a slot: None (no CRC-valid record) or the record's fields."""
    magic, fmt, hs, L, seq = struct.unpack_from('<IHHII', img, 0)
    if magic != MAGIC or hs != 0x40 or not 0x40 <= L <= 0x2000 or L % 4 or seq in (0, 0xFFFFFFFF):
        return None
    if zlib.crc32(img[:0x38] + img[0x40:L]) != u32(img, 0x3C):
        return None
    return dict(own=img[0x10:0x1C] == UID, force=u32(img, 0x38) == 0xFFFFFFFF, fmt=fmt, seq=seq, L=L)


def ref_active(s0, s1):
    """Load steps 2..3 (candidates, the higher sequence): (active slot or None, OF_NEWER)."""
    ev = (ref_eval(s0), ref_eval(s1))
    c = [i for i in (0, 1) if ev[i] and ev[i]['own'] and ev[i]['force']]
    if not c:
        return None, False
    n = max(c, key=lambda i: (ev[i]['seq'], -i))
    return (n, False) if ev[n]['fmt'] == 1 else (None, True)


# the slot model (rule G1 as in the module docstring): a slot is None or (own, fmt, seq, revoked)
def model_load(s):
    c = [i for i in (0, 1) if s[i] and s[i][0] and not s[i][3]]
    if not c:
        return None, False
    n = max(c, key=lambda i: (s[i][2], -i))
    return (n, False) if s[n][1] == 1 else (None, True)


def model_target(s):
    a, _ = model_load(s)
    if a is not None:
        return 1 - a
    e = [i for i in (0, 1) if s[i] is None]
    if e:
        return e[0]
    for cls in (lambda r: not r[0], lambda r: r[0] and r[3]):
        m = [i for i in (0, 1) if cls(s[i])]
        if m:
            return min(m, key=lambda i: s[i][2])
    return 1 if s[0][2] >= s[1][2] else 0


def model_seq(s, T):
    v = [s[i][2] for i in (0, 1) if s[i]]
    q = (max(v) if v else 0) + 1
    if q <= MAXS:
        return q
    r = s[1 - T]
    if r and r[0] and not r[3] and r[2] == MAXS:
        return None
    return r[2] + 1 if r and r[2] < MAXS else 1


# ---------------------------------------------------------------- the direct rig

class DRig:
    """Our build in mode 'app' (no starter, no slots), the area as given, not yet loaded; image = a
    build directory with APP_OWN.bin and app_own.elf in place of ours (OCAL_OLD, revision 8 cases)."""

    def __init__(self, s0=None, s1=None, timing=False, image=None):
        m = OwnMeter(slots=(), records=(), starter=False, flash_mode='app')
        if image is None:
            m.load_own()
        else:
            m.load_own(os.path.join(image, 'APP_OWN.bin'), os.path.join(image, 'app_own.elf'))
        m.app_pages = m.app_pages | OCAL_PAGES
        for i, img in enumerate((s0, s1)):
            if img is not None:
                m.put(OCAL_BASE + i * OCAL_SLOT, img)
        if timing:
            m.set_timing(lsi_hz=LSI)
        m.make()
        self.m, self.s = m, m.app_sym

    def put(self, i, img):
        """Slot i := img + 0xFF (flash bytes only; the next load sees them)."""
        self.m.flash[OCAL_BASE + i * OCAL_SLOT - 0x08000000:OCAL_BASE + (i + 1) * OCAL_SLOT - 0x08000000] = \
            img + b'\xff' * (OCAL_SLOT - len(img))

    def slot(self, i):
        return self.m.get(OCAL_BASE + i * OCAL_SLOT, OCAL_SLOT)

    def call(self, name, *args, r4=None, r5=None, expect_return=True):
        m = self.m
        m.uc.reg_write(UC_ARM_REG_SP, SP_TOP)
        if r4 is not None:
            m.uc.reg_write(UC_ARM_REG_R4, r4)
        if r5 is not None:
            m.uc.reg_write(UC_ARM_REG_R5, r5)
        r = m.call(self.s[name], *args)
        if expect_return:
            check(r is not None, '%s did not return: end %r, violations %r' % (name, m.st['end'], m.st['viol']))
            check(not m.st['viol'], '%s: violation %r' % (name, m.st['viol']))
        return r

    def rd(self, addr, n=4):
        data = bytes(self.m.uc.mem_read(addr, n))
        return struct.unpack('<I', data)[0] if n == 4 else data

    def wr(self, addr, v):
        self.m.uc.mem_write(addr, struct.pack('<I', v) if isinstance(v, int) else v)

    def ocs(self, name):
        return self.rd(OWN_OCAL + OCS[name])

    def load(self):
        self.call('ocal_load')

    def handler(self, name, payload=b'', expect_return=True):
        """A command handler with the cmd.s convention: (status, data) or None when cut."""
        self.wr(PAY, payload + b'\0')
        r = self.call(name, PAY, len(payload), ANS, expect_return=expect_return)
        if r is None:
            return None
        n = self.m.uc.reg_read(UC_ARM_REG_R1)
        return r, self.rd(ANS, n) if n else b''

    def write(self, body, chunk=480, crc=None, expect_return=True):
        """OCAL_WRITE in chunks; returns (status, data) of the first refused or the last chunk."""
        crc = zlib.crc32(body) if crc is None else crc
        off = 0
        while True:
            part = body[off:off + chunk]
            r = self.handler('h_ocal_write', OK2 + struct.pack('<HHI', off, len(body), crc) + part,
                             expect_return=expect_return)
            if r is None or r[0] != S_OK:
                return r
            off += len(part)
            if off >= len(body):
                return r
            check(r[1] == struct.pack('<H', off), 'next offset %r, expected %d' % (r[1], off))

    def ops(self):
        return self.m.flash_ops()

    def clear_log(self):
        del self.m.st['log'][:]

    def keep(self):
        """The bytes no ocal path may change: settings copies A / B, the record pages."""
        return self.m.get(SET_A, 0x1000), self.m.get(SET_B, 0x1000), self.m.get(REC0, REC_END - REC0)


def in_area(op):
    return OCAL_BASE <= op[1] < OCAL_END


def check_ops_in_area(rig, what):
    bad = [x for x in rig.m.st['log'] if x[0] in ('erase', 'word', 'erase-cut', 'word-cut') and not in_area(x)]
    check(not bad, '%s: flash operations outside the area: %r' % (what, bad[:4]))


def info(rig):
    """OCAL_INFO of a DRig as a dict (the 64-byte OCAL_INFO record)."""
    st, d = rig.handler('h_ocal_info')
    check(st == S_OK and len(d) == 64, 'OCAL_INFO status %d, %d bytes' % (st, len(d)))
    fl, sl, fm, ln, sq, oq, cr, pr, gf, mf, rj, tm, pad, mt = struct.unpack_from('<IBBHIIIBBBBHHI', d, 0)
    return dict(flags=fl, slot=sl, fmt=fm, len=ln, seq=sq, oseq=oq, crc=cr, pres=pr, gfreq=gf, mfreq=mf, rej=rj,
                tmax=tm, pad=pad, mtime=mt, note=d[32:60], tail=d[60:64])


BODY_META = meta()                              # 36 bytes: the smallest body of these tests
SMALL = BODY_META + clip() + settle()           # 36 + 68 + 88 = 192 bytes, ids 0, 2, 3 ascending (2.4)


def ocal_patch(s0=None, s1=None):
    """Ctl patch: the area pages writable by application code, the slots as given."""
    def p(m):
        m.app_pages = m.app_pages | OCAL_PAGES
        for i, img in enumerate((s0, s1)):
            if img is not None:
                m.put(OCAL_BASE + i * OCAL_SLOT, img)
    return p


def ctl_ocs(rig, name):
    return rig.rd(OWN_OCAL + OCS[name])


def lower_cell(rig):
    """OCAL_LOCK payload of a cell next to the codes now with less gain (one code step down of c5,
    else c6, else c8), so the locked acquisitions do not saturate where the autoranged ones did not."""
    c = rig.rd(V_C5, 5)
    c5, c6, c8 = c[0], c[1], c[3]
    if c5 > 0:
        return bytes((c5 - 1, c6, c8))
    if c6 > 0:
        return bytes((c5, c6 - 1, c8))
    check(c8 > 0, 'no lower cell next to %r' % ((c5, c6, c8),))
    return bytes((c5, c6, c8 - 1))


# ---------------------------------------------------------------- o01

class IndexSource(DutSource):
    """DutSource whose ADC1 / ADC2 samples depend on the item number in the acquisition (path.idx,
    measure_model.py "Signal source"), not on the emulated time: item j of every acquisition is
    mid + k G[c5] Re(g_j) / mid + k G[c6] R[c8] Re(g_j / Z(f)) with g_j = c e^(2 pi i b j / 128), c
    the generator's complex amplitude (the DAC table's bin 1, path.gen) and b = f 128 P (P the TIM1
    period of the conversions: the signal periods in 128 samples, 1 / 4 / 16 with the own TIM1 set-up,
    S1.1). The emulated time is the instruction count (meter_model.py header), so a build with a
    longer code path starts its acquisitions at other times; keyed to j, both builds get the same
    codes for the same acquisition. Noise (noise_lsb > 0): uniform +- noise_lsb from the CRC-32 of
    (window number MO_SEQ, accepted count MO_N, j, channel) read from O_MEAS when the item is made
    (the main loop changes neither while an acquisition is collected: meas_acq feeds the window only
    after the transfers are complete, own_measure step 1), so window n of either build sees the same
    noise and two windows differ (equal windows are one result, ctl.s .Ld_meas). err: the front-end
    errors A5 (V, per c5) and B86 (I, per (c8, c6)) of ErrSource. For a DAT read (path.idx None) and
    ADC3 / ADC4 the DutSource values."""

    def __init__(self, kind='R', value=1000.0, err=False, **kw):
        super().__init__(kind, value, **kw)
        self.err = err

    def item_values(self, path, adc, idx, codes=None):
        """Float values (before noise and rounding) of items idx of ADC adc (1 or 2), or None when the
        generator or the conversion grid is off; codes (c5, c6, c8) default to the front end's."""
        f = path.frequency()
        g = path._adc_grid(adc - 1)
        if not path.gen or g is None or f <= 0:
            return None
        c5, c6, c8 = codes if codes is not None else path.front_end()
        b = f * 128 * g[1]
        gen = [path.gen['c'] * cmath.exp(2j * math.pi * b * j / 128) for j in idx]
        if adc == 1:
            a = A5[c5] if self.err else 1.0
            return [self.mid + self.k * GAIN[c5] * (a * x).real for x in gen]
        bb = B86[(c8, c6)] if self.err else 1.0
        zz = self.z(f) * bb
        return [self.mid + self.k * GAIN[c6] * RANGE_OHM[c8] * (x / zz).real for x in gen]

    def item_noise(self, path, adc, idx):
        if not self.noise:
            return [0.0] * len(idx)
        st = bytes(path.m.uc.mem_read(OWN_MEAS, 0x40))
        seq, n = u32(st, MO['SEQ']), u32(st, MO['N'])
        return [(zlib.crc32(struct.pack('<IIHB', seq, n, j, adc)) / 2.0 ** 31 - 1.0) * self.noise for j in idx]

    def samples(self, path, adc, channel, times):
        if adc not in (1, 2) or path.idx is None:
            return super().samples(path, adc, channel, times)
        vals = self.item_values(path, adc, path.idx)
        if vals is None:
            return int(self.mid)
        return [min(4095, max(0, int(round(v + e)))) for v, e in zip(vals, self.item_noise(path, adc, path.idx))]

    def buffers(self, path, codes):
        """The 128 codes of ADC1 and ADC2 of a noise-free acquisition at codes (c5, c6, c8)."""
        out = []
        for adc in (1, 2):
            vals = self.item_values(path, adc, range(128), codes)
            check(vals is not None, 'IndexSource.buffers: generator or conversions off')
            out.append([min(4095, max(0, int(round(v)))) for v in vals])
        return out


BUF_V, BUF_I = 0x20005A38, 0x20005B38
RES_WORDS = (0x20005098, 0x40)                  # Xs .. D (meas.s VR_XS .. VR_D)


def window_inputs(rig):
    """Hook at meas_win (every acquisition the window rule sees, o12): {MO_SEQ: [(codes, CRC-32 of both
    buffers, MO_N, tick) of each acquisition in order]}, the input of each window."""
    dig = {}

    def hit(uc, a, size, user):
        st = bytes(uc.mem_read(OWN_MEAS, 0x40))
        crc = zlib.crc32(bytes(uc.mem_read(BUF_V, 256)) + bytes(uc.mem_read(BUF_I, 256)))
        dig.setdefault(u32(st, MO['SEQ']), []).append((bytes(uc.mem_read(V_C5, 4)).hex(), crc, u32(st, MO['N']),
                                                        u32(uc.mem_read(V_TICK, 4))))
    a = rig.s['meas_win'] & ~1
    rig.m.uc.hook_add(UC_HOOK_CODE, hit, begin=a, end=a)
    return dig


def ref_patch(path):
    """Ctl patch: the image and symbols of the build without ocal.s from path (OCAL_REF), or ours (None);
    the area pages writable in both."""
    def p(m):
        m.app_pages = m.app_pages | OCAL_PAGES
        if path is not None:
            img, sym = own_image(os.path.join(path, 'APP_OWN.bin'), os.path.join(path, 'app_own.elf'))
            m.put(APP, b'\xff' * (OCAL_BASE - APP))
            m.put(APP, img)
            m.app_sym.clear()
            m.app_sym.update(sym)
    return p


def stream_records(rig, seconds):
    """MEASURE_STREAM mode 0 (a frame at every new result) for seconds: the records in frame order."""
    check(rig.ask('MEASURE_STREAM', b'\x00\x00')[0] == S_OK, 'MEASURE_STREAM')
    fr = [f['payload'] for f in rig.drain(seconds) if f['type'] == T.FR_STREAM and f['cmd'] == T.C['MEASURE']]
    rig.ask('MEASURE_STREAM', b'\xff\xff')
    return fr


def inject_sums(rig):
    """Hook at meas_publish entry: MO_SUM replaced by a function of the window number n and the codes
    only: sum V' = 100 (1 + 1e-5 n) X_V, sum I' = 100 X_I (X the float64 bin of the noise-free buffers
    of the source at the codes, float32 stored), the same in every build; returns the list of hits."""
    hits = []
    path = rig.meas
    src = path.source

    def hit(uc, a, size, user):
        n = u32(uc.mem_read(OWN_MEAS + MO['SEQ'], 4))
        c = bytes(uc.mem_read(V_C5, 4))
        bv, bi = src.buffers(path, (c[0], c[1], c[3]))
        b = int(round(path.frequency() * 128 * path._adc_grid(0)[1]))
        xv, xi = dft_bin(bv, b) * 100 * (1 + 1e-5 * n), dft_bin(bi, b) * 100
        uc.mem_write(OWN_MEAS + MO['SUM'], struct.pack('<4f', xv.real, xv.imag, xi.real, xi.imag))
        hits.append(n)
    a = rig.s['meas_publish'] & ~1
    rig.m.uc.hook_add(UC_HOOK_CODE, hit, begin=a, end=a)
    return hits


def o01_compare(name, make_src, freq, seconds, hold=False, inject=False):
    """Erased or invalid area / o01 (F16) for one stage-1 input: with the area erased, OCAL_INFO reports
    no record (flags 0, slot 0xFF, sequence 0); ours and the build without ocal.s (OCAL_REF) run the
    same settings block (frequency freq) on an IndexSource, so acquisition k of window n has the same
    samples in both. The MEASURE records of the stream (mode 0, one per new result) are taken by
    result number: strictly increasing numbers in both; each record is traced to its window (the
    publish at meas_tail with the record's |Z| / theta bits) and both builds must name the same
    window; where that window had the same inputs in both builds (codes, the CRC of both buffers and
    MO_N of every acquisition at meas_win), both records must be equal in bytes 0..3 and 8..64 (the
    record without the OCAL byte: result number, the value blocks, |Z|, theta, the settings, the
    markers; o01 "bytes 0..63 equal", byte 64 the marker byte of capability bit 24 that the
    build without ocal.s has too), at least four such results. Bytes 4..7, the time (PROTOCOL.md 6.2
    offset 4 "time (tick)"), are not a reading: cmd.s rec_measure stores `bl now` (V_TICK, +10 per
    SysTick, ctl.s) when the record is built in a later main-loop pass, and our longer path can put
    that instant on the other side of a 10-ms tick (Run of 2026-11-24, o01h window 3: record built at
    t 2.913195 with tick 2910 in ours, at t 2.913143 with tick 2900 in the build without ocal.s, the
    readings equal); an erased or invalid area requires the readings to equal those of the stage-1 build. Every
    record MEASURE_SIZE bytes, the
    frequency freq, byte OCAL_BYTE = 0 in ours. A window with other inputs differs in its number of
    acquisitions: emulated time is the instruction count, the window closes at the first
    acquisition T_win after its start tick (meas_add), and our longer path (ocal_clip, ocal_locked,
    meas_ocal_acq per acquisition) can put an acquisition on the other side of a 10-ms tick; such
    windows are listed in the note with both counts. inject (10 kHz and 100 kHz, where the
    acquisition rate is set by the main loop, not by the DAC period, so every window holds fewer
    acquisitions in ours): the window sums are written at every meas_publish entry as a function of
    the window number and the codes (inject_sums), so every window has the same sums in both and
    every common result is compared. hold: then HOLD on: the OCAL_RAW window number keeps rising (a
    record per window close) while the result words 0x20005098..0x200050D7 and the
    MEASURE value fields stay."""
    ref = os.environ.get('OCAL_REF')
    check(ref and os.path.exists(os.path.join(ref, 'APP_OWN.bin')),
          'OCAL_REF (the build directory of the tree without ocal.s) not given or without APP_OWN.bin')
    blk = settings(freq=freq)
    got, inputs, rigs, pubs, hits = [], [], [], [], []
    for path in (None, ref):
        rig = Ctl(a=T.copy_image(blk, 2), b=T.copy_image(blk, 1), source=make_src(), patch=ref_patch(path))
        dig = window_inputs(rig)
        pubs.append(publishes(rig))
        if inject:
            hits.append(inject_sums(rig))
        rig.up()
        if path is None:
            inf = rig.ask_ok('OCAL_INFO', size=64)
            check(u32(inf, 0) == 0 and inf[4] == 0xFF and u32(inf, 8) == 0, 'OCAL_INFO of an erased area: %s'
                  % inf.hex())
        got.append(stream_records(rig, seconds))
        inputs.append(dig)
        rigs.append(rig)
    win_of = []
    for pl in pubs:
        d = {}
        for p in pl:
            check(p['zth'] not in d, '%s: two windows published the same |Z| / theta bits' % name)
            d[p['zth']] = p['seq'] - 1          # meas_publish counts MO_SEQ up before meas_tail
        win_of.append(d)
    nums = []
    for recs in got:
        n = [u32(r, 0) for r in recs]
        check(all(b > a for a, b in zip(n, n[1:])), '%s: result numbers not increasing %r' % (name, n))
        nums.append(dict(zip(n, recs)))
    common = sorted(set(nums[0]) & set(nums[1]))
    compared, other = [], []
    for k in common:
        a, b = nums[0][k], nums[1][k]
        check(len(a) == MEASURE_SIZE and a[OCAL_BYTE] == 0, '%s: OCAL byte %r' % (name, a[OCAL_BYTE:]))
        check(u32(a, 49) == freq and u32(b, 49) == freq, '%s: frequency %d / %d' % (name, u32(a, 49), u32(b, 49)))
        wa, wb = win_of[0].get((u32(a, 41), u32(a, 45))), win_of[1].get((u32(b, 41), u32(b, 45)))
        check(wa is not None and wa == wb, '%s: result %d from window %r / %r' % (name, k, wa, wb))
        ia, ib = inputs[0].get(wa, []), inputs[1].get(wa, [])
        if not inject and [x[:3] for x in ia] != [x[:3] for x in ib]:
            other.append('result %d window %d: %d / %d acquisitions, last at tick %d / %d'
                         % (k, wa, len(ia), len(ib), ia[-1][3] if ia else -1, ib[-1][3] if ib else -1))
            continue
        check(a[:4] + a[8:65] == b[:4] + b[8:65],
              '%s: result %d (window %d) differs from the build without ocal.s (bytes 4..7, the time, '
              'left out):\n%s\n%s'
              % (name, k, wa, a[:65].hex(), b[:65].hex()))
        compared.append(k)
    check(len(compared) >= 4, '%s: %d results compared (%r), other inputs: %r' % (name, len(compared), compared, other))
    if inject:
        check(len(hits[0]) >= len(pubs[0]) and len(hits[1]) >= len(pubs[1]), '%s: sums not written' % name)
    if hold:
        ours = rigs[0]
        st, _ = ours.ask('HOLD', b'\x01')
        check(st == S_OK, 'HOLD on: status %d' % st)
        ours.run(0.5)
        r0 = ours.rd(*RES_WORDS)
        w0 = u32(ours.ask_ok('OCAL_RAW', size=64), 0)
        m0 = ours.ask_ok('MEASURE')
        ours.run(3.0)
        w1 = u32(ours.ask_ok('OCAL_RAW', size=64), 0)
        m1 = ours.ask_ok('MEASURE')
        check(w1 >= w0 + 2, 'hold: OCAL_RAW windows %d -> %d' % (w0, w1))
        check(ours.rd(*RES_WORDS) == r0 and m0[8:64] == m1[8:64], 'hold: published values changed')
        NOTES.append('o01 hold: OCAL_RAW windows %d -> %d' % (w0, w1))
    NOTES.append('o01 %s: results %s equal%s%s' % (name, compared, ' (window sums injected)' if inject else '',
                                                  '; other inputs (not compared): %s' % other if other else ''))
    return True


# The inputs of the stage-1 measurement cases that publish (m01 frequencies, m02 coherence, m04 complex
# estimate, m10 unfolded theta), one case each so that they spread across processes. Noise 2 lsb in
# all of them: with equal windows the result number would not advance (ctl.s .Ld_meas).

@case
def o01a_r1k_1khz_and_hold():
    # 10 s instead of 5 (2026-12-03): with revision 18f's start timing 6 of the 9 windows of 5 s differed from the
    # build without ocal.s by one acquisition at a 10-ms tick (not compared by o01's rule), 3 compared, all equal;
    # the longer run gives the 4 equal-input windows o01 requires, the rule unchanged
    return o01_compare('R 1 kohm 1 kHz', lambda: IndexSource('R', 1000.0, noise_lsb=2.0), 1000, 10.0, hold=True)


@case
def o01b_c10n_100khz():
    return o01_compare('C 10 nF 100 kHz (m02)', lambda: IndexSource('C', 10e-9, noise_lsb=2.0), 100000, 5.0,
                       inject=True)


@case
def o01c_l10m_10khz():
    return o01_compare('L 10 mH 10 kHz (m02)', lambda: IndexSource('L', 10e-3, noise_lsb=2.0), 10000, 5.0,
                       inject=True)


@case
def o01d_r0p1_1khz():
    return o01_compare('0.1 ohm 1 kHz (m04)', lambda: IndexSource('R', 0.1, counts_per_volt=1.5, noise_lsb=2.0),
                       1000, 5.0)


@case
def o01e_open_1khz():
    return o01_compare('open 1 kHz (m04)', lambda: IndexSource('R', 1e12, noise_lsb=2.0), 1000, 6.0)


@case
def o01f_neg_r_1khz():
    return o01_compare('-1 + j 100 ohm 1 kHz (m10)',
                       lambda: IndexSource(z=lambda f: complex(-1.0, 100.0), noise_lsb=2.0), 1000, 5.0)


@case
def o01g_r1k_100hz():
    return o01_compare('R 1 kohm 100 Hz (m01)', lambda: IndexSource('R', 1000.0, noise_lsb=2.0), 100, 7.0)


@case
def o01h_r1k_120hz():
    return o01_compare('R 1 kohm 120 Hz (m01)', lambda: IndexSource('R', 1000.0, noise_lsb=2.0), 120, 7.0)


# ---------------------------------------------------------------- o02

@case
def o02_write_in_chunks_and_the_sequence():
    """Transfer rules of OCAL_WRITE / o02: an out-of-order chunk -> status 2, no data, the transfer as it
    was (OCS_XNEXT unchanged); a chunk at offset 0 restarts it; another total or CRC -> status 2; a
    wrong transfer CRC -> status 7 and 0 flash operations; then the good body three times: target
    write rule step 1 (b) slot 0 (both erased), sequence 1; (a) the other slot 1, sequence 2; (a)
    slot 0, sequence 3 (step 2: highest + 1). Answer: result 0, active slot, sequence (6 bytes)."""
    rig = DRig()
    rig.load()
    body, crc = SMALL, zlib.crc32(SMALL)
    st, d = rig.handler('h_ocal_write', OK2 + struct.pack('<HHI', 0, len(body), crc) + body[:100])
    check(st == S_OK and d == struct.pack('<H', 100), 'first chunk: %d %r' % (st, d))
    r = rig.handler('h_ocal_write', OK2 + struct.pack('<HHI', 50, len(body), crc) + body[50:100])
    check(r == (S_BAD, b'') and rig.ocs('XNEXT') == 100 and rig.ocs('XON') == 1, 'out of order: %r' % (r,))
    r = rig.handler('h_ocal_write', OK2 + struct.pack('<HHI', 100, len(body) + 4, crc) + body[100:])
    check(r == (S_BAD, b''), 'other total: %r' % (r,))
    r = rig.handler('h_ocal_write', OK2 + struct.pack('<HHI', 100, len(body), crc ^ 1) + body[100:])
    check(r == (S_BAD, b''), 'other CRC: %r' % (r,))
    r = rig.handler('h_ocal_write', OK2 + struct.pack('<HHI', 100, len(body), crc) + body[100:] + b'\0\0\0\0')
    check(r == (S_BAD, b''), 'chunk beyond the total: %r' % (r,))
    st, d = rig.handler('h_ocal_write', OK2 + struct.pack('<HHI', 0, len(body), crc) + body[:100])
    check(st == S_OK and d == struct.pack('<H', 100), 'restart at 0: %d %r' % (st, d))
    rig.clear_log()
    r = rig.write(body, chunk=100, crc=crc ^ 0x5A5A5A5A)
    check(r == (S_XCRC, b'') and not rig.ops(), 'transfer CRC wrong: %r, %d operations' % (r, len(rig.ops())))
    check(rig.handler('h_ocal_write', b'\x4b\x4e' + struct.pack('<HHI', 0, 192, crc) + body[:10]) == (S_BAD, b''),
          'wrong confirmation accepted')
    for n, (slot, seq) in enumerate(((0, 1), (1, 2), (0, 3))):
        r = rig.write(body, chunk=100)
        check(r == (S_OK, struct.pack('<BBI', 0, slot, seq)), 'write %d: %r, expected slot %d seq %d' % (n, r, slot, seq))
        check(rig.ocs('XON') == 0, 'transfer still open after the commit')
    check_ops_in_area(rig, 'o02')
    return True


# ---------------------------------------------------------------- o03

def two_records_rig():
    """Slot 0 own seq 1, slot 1 own seq 2 (active), both SMALL."""
    return DRig(record(SMALL, 1), record(SMALL, 2))


@case
def o03_power_cut_after_and_inside_every_flash_operation():
    """Power cut at any point of a write / o03: the third write (target slot 0, sequence 3, previous
    active slot 1) replayed on a fresh flash and cut after every operation n (meter_model
    cut_after) and inside every operation (erase patterns unchanged / ff / mixed / first_half /
    second_half, word patterns unchanged / ff / mixed; the CRC word included). Expected after the
    next load: ref_active of the resulting flash (the load rules in Python), which must be slot 1 (the
    previous record) or slot 0 with sequence 3 (the new one), never none; no operation outside the
    area; copies A / B and the record pages unchanged."""
    ref = two_records_rig()
    ref.load()
    keep = ref.keep()
    ref.clear_log()
    r = ref.write(SMALL)
    check(r == (S_OK, struct.pack('<BBI', 0, 0, 3)), 'reference commit %r' % (r,))
    ops = list(ref.ops())
    crc_op = [k for k, x in enumerate(ops) if x[0] == 'word' and x[1] == OCAL_BASE + 0x3C]
    check(len(crc_op) == 1 and crc_op[0] == len(ops) - 1, 'the CRC word is not the last operation: %r' % ops[-3:])
    runs = 0
    for n in range(1, len(ops) + 1):
        x = ops[n - 1]
        pats = [None] + (list(ERASE_CUTS) if x[0] == 'erase' else list(WORD_CUTS))
        for pat in pats:
            rig = two_records_rig()
            rig.load()
            rig.m.cut_pattern = pat
            rig.m.st['cut_after'] = n
            rig.write(SMALL, expect_return=False)
            check_ops_in_area(rig, 'cut %d %s' % (n, pat))
            s0, s1 = rig.slot(0), rig.slot(1)
            exp, _ = ref_active(s0, s1)
            rig.m.make()
            rig.load()
            got = rig.ocs('ACT')
            check(got == (0xFF if exp is None else exp), 'cut %d/%d %s: active %d, expected %r' % (n, len(ops), pat, got, exp))
            check(exp in (0, 1), 'cut %d %s: no record active' % (n, pat))
            if exp == 0:
                check(ref_eval(s0)['seq'] == 3, 'cut %d %s: slot 0 active with sequence %d' % (n, pat, ref_eval(s0)['seq']))
            new_done = n > crc_op[0]                 # the CRC word (op crc_op + 1) completed
            if pat is None:
                check((exp == 0) == new_done, 'cut after op %d: active %r (CRC word op %d)' % (n, exp, crc_op[0] + 1))
            check(rig.keep() == keep, 'cut %d %s: settings copies or records changed' % (n, pat))
            runs += 1
    NOTES.append('o03: %d operations, %d cut runs' % (len(ops), runs))
    return True


# ---------------------------------------------------------------- o04

@case
def o04_stuck_bit_retry_then_status_5():
    """Stuck bit in the target (write step 8) / o04: a bit of T + 0x40 that stays 1 (meter_model stuck; the META header
    word 0x00200000 has bit 0 clear) makes flash_word fail its read-back (FL_VERIFY 5) in both
    attempts: 2 erases of slot 0 (one per attempt), status 5 with result 5, the active record
    (slot 1, sequence 2) unchanged and still active."""
    rig = two_records_rig()
    rig.load()
    rig.m.stuck[OCAL_BASE + 0x40] = 1
    rig.clear_log()
    r = rig.write(SMALL)
    check(r == (S_STORAGE, struct.pack('<BBI', FL_VERIFY, 1, 2)), 'stuck bit: %r' % (r,))
    er = [x for x in rig.ops() if x[0] == 'erase']
    check(er == [('erase', OCAL_BASE), ('erase', OCAL_BASE)], 'erases %r' % er)
    check(rig.slot(1)[:0x40 + len(SMALL)] == record(SMALL, 2), 'slot 1 changed')
    check(rig.ocs('ACT') == 1 and rig.ocs('ASEQ') == 2 and rig.rd(SVO_OCAL) == 0, 'state after status 5')
    return True


# ---------------------------------------------------------------- o05

@case
def o05_rollback_modes_order_cuts_and_the_next_target():
    """Rollback / o05 (G2, G4): mode 0 programs the active record's revoke word (slot 1 + 0x38 = 0)
    and slot 0 becomes active (answer slot 0, sequence 1); a following write targets the revoked
    slot 1 (write rule (a): slot 0 is active) with sequence 3. Mode 1 on two own format-1 records: the
    older (slot 0, sequence 1) revoked first, then slot 1; none active (answer slot 0xFF). A cut
    after the first revoke of mode 1 leaves slot 1 active (the state before, less its rollback
    copy); cuts inside each revoke word (unchanged / ff / mixed): ref_active of the flash. Mode 0
    with none active and mode 1 with nothing qualifying: status 3, no operation."""
    rig = two_records_rig()
    rig.load()
    rig.clear_log()
    r = rig.handler('h_ocal_rollback', OK2 + b'\x00')
    check(r[0] == S_OK and r[1][:5] == struct.pack('<BI', 0, 1), 'mode 0: %r' % (r,))
    check([x for x in rig.ops()] == [('word', OCAL_BASE + OCAL_SLOT + 0x38, 0)], 'mode 0 ops %r' % rig.ops())
    r = rig.write(SMALL)
    check(r == (S_OK, struct.pack('<BBI', 0, 1, 3)), 'write after rollback: %r' % (r,))
    rig = two_records_rig()
    rig.load()
    rig.clear_log()
    r = rig.handler('h_ocal_rollback', OK2 + b'\x01')
    check(r[0] == S_OK and r[1][0] == 0xFF, 'mode 1: %r' % (r,))
    check(rig.ops() == [('word', OCAL_BASE + 0x38, 0), ('word', OCAL_BASE + OCAL_SLOT + 0x38, 0)],
          'mode 1 order %r' % rig.ops())
    r = rig.handler('h_ocal_rollback', OK2 + b'\x01')
    check(r == (S_NOTNOW, b''), 'mode 1 with nothing qualifying: %r' % (r,))
    r = rig.handler('h_ocal_rollback', OK2 + b'\x00')
    check(r == (S_NOTNOW, b''), 'mode 0 with none active: %r' % (r,))
    runs = 0
    for mode, n_ops in ((0, 1), (1, 2)):
        for n in range(1, n_ops + 1):
            for pat in (None,) + tuple(WORD_CUTS):
                rig = two_records_rig()
                rig.load()
                rig.m.cut_pattern = pat
                rig.m.st['cut_after'] = n
                rig.handler('h_ocal_rollback', OK2 + bytes((mode,)), expect_return=False)
                check_ops_in_area(rig, 'rollback cut')
                exp, _ = ref_active(rig.slot(0), rig.slot(1))
                rig.m.make()
                rig.load()
                got = rig.ocs('ACT')
                check(got == (0xFF if exp is None else exp), 'mode %d cut %d %s: active %d expected %r' % (mode, n, pat, got, exp))
                if mode == 1 and n == 1 and pat is None:
                    check(exp == 1, 'mode 1 cut after the first revoke: active %r, expected slot 1' % exp)
                runs += 1
    NOTES.append('o05: %d rollback cut runs' % runs)
    return True


# ---------------------------------------------------------------- o06 / o07

@case
def o06_foreign_uid_records():
    """Foreign record (load step 2, write rules (b), (a), rollback mode 1; F2, F5): a foreign record alone: no active
    record, OF_UID, the load writes nothing; the next write goes to the empty slot 1 (b) with
    sequence 6 (highest CRC-valid 5 + 1). A newer foreign record (slot 0, sequence 9) next to an own
    older one (slot 1, sequence 2): slot 1 active; the write overwrites slot 0 (a) with sequence 10;
    mode 1 on that state revokes slot 1 only."""
    rig = DRig(record(SMALL, 5, uid=FOREIGN))
    rig.clear_log()
    rig.load()
    i = info(rig)
    check(i['slot'] == 0xFF and i['flags'] & OF['UID'] and not rig.ops(), 'foreign alone: %r' % i)
    check(rig.write(SMALL) == (S_OK, struct.pack('<BBI', 0, 1, 6)), 'write next to a foreign record')
    rig = DRig(record(SMALL, 9, uid=FOREIGN), record(SMALL, 2))
    rig.load()
    check(rig.ocs('ACT') == 1 and rig.ocs('FLAGS') & OF['UID'], 'own record not active next to a foreign one')
    check(rig.write(SMALL) == (S_OK, struct.pack('<BBI', 0, 0, 10)), 'write over the foreign record')
    rig = DRig(record(SMALL, 9, uid=FOREIGN), record(SMALL, 2))
    rig.load()
    rig.clear_log()
    r = rig.handler('h_ocal_rollback', OK2 + b'\x01')
    check(r[0] == S_OK and rig.ops() == [('word', OCAL_BASE + OCAL_SLOT + 0x38, 0)], 'mode 1: %r %r' % (r, rig.ops()))
    check(u32(rig.slot(0), 0x38) == 0xFFFFFFFF, 'the foreign record was revoked')
    return True


@case
def o07_newer_format_2_record():
    """Newer format (load step 3, write rule (d), rollback; o07): own format 2 sequence 5 (slot 0) newer than own
    format 1 sequence 3 (slot 1): none active, OF_NEWER; a write goes to slot 1 by (d) (lower
    sequence) with sequence 6, which is then active (6 > 5); mode 1 on the first state revokes
    slot 1 only (format 1)."""
    rig = DRig(record(SMALL, 5, fmt=2), record(SMALL, 3))
    rig.load()
    i = info(rig)
    check(i['slot'] == 0xFF and i['flags'] & OF['NEWER'], 'format 2 newer: %r' % i)
    check(rig.write(SMALL) == (S_OK, struct.pack('<BBI', 0, 1, 6)), 'write next to format 2')
    rig = DRig(record(SMALL, 5, fmt=2), record(SMALL, 3))
    rig.load()
    rig.clear_log()
    r = rig.handler('h_ocal_rollback', OK2 + b'\x01')
    check(r[0] == S_OK and rig.ops() == [('word', OCAL_BASE + OCAL_SLOT + 0x38, 0)], 'mode 1: %r' % (rig.ops(),))
    return True


# ---------------------------------------------------------------- o08 / o22 / o23

@case
def o08_unknown_id_and_wrong_length():
    """Section walk at load (o08): sections META (0), CLIP (2) with 60 bytes instead of 64, SETTLE (3)
    correct, id 7 (8 bytes, unknown; id 6 is known since revision 8, o50): present bits 0, 2, 3, 7
    (0x8D); rejected bit 2; OF_SECT; the
    CLIP pointer the default ocal_def_clip, SETTLE pointing at slot 0 + 0x40 + 36 + 64 + 4 (META
    36 bytes, the 60-byte CLIP section 64, its header 4); T_max 40 (the table's 40 > 26)."""
    body = meta() + section(2, bytes(60)) + settle({(1, 2): 40}) + section(7, bytes(8))
    rig = DRig(record(body, 1))
    rig.load()
    i = info(rig)
    check(i['pres'] == 0x8D and i['rej'] == 0x04 and i['flags'] & OF['SECT'] and i['slot'] == 0, 'INFO %r' % i)
    check(rig.ocs('CLIP') == rig.s['ocal_def_clip'], 'CLIP pointer 0x%08X' % rig.ocs('CLIP'))
    check(rig.ocs('SETTLE') == OCAL_BASE + 0x40 + 36 + 64 + 4, 'SETTLE pointer 0x%08X' % rig.ocs('SETTLE'))
    check(rig.ocs('TMAX') == 40, 'T_max %d (the 40 of the table)' % rig.ocs('TMAX'))
    return True


@case
def o22_section_walk_bounds():
    """Section walk bounds at load (F3, o22): a section whose length runs past the record, and descending
    ids: the walk stops (OF_SECT), the sections before stay, nothing after is recorded. With a
    record length L that is a multiple of 4 and section lengths that are multiples of 4 a header
    cannot straddle the end (o + 4 <= L holds whenever o < L), so that variant has no record. The
    model has no read watch; checked instead: every section pointer lies in [slot + 0x44, slot + L)."""
    good = meta() + settle({(0, 0): 30})
    runs = [good + struct.pack('<HH', 4, 400) + bytes(8),             # MONITOR 400 bytes: past the end
            good + bias() + clip()]                                    # 5 then 2: descending
    for body in runs:
        rig = DRig(record(body, 1))
        rig.load()
        i = info(rig)
        check(i['flags'] & OF['SECT'] and i['pres'] & 0x09 == 0x09, 'walk: INFO %r' % i)
        check(rig.ocs('SETTLE') == OCAL_BASE + 0x40 + 36 + 4 and rig.ocs('META') == OCAL_BASE + 0x44,
              'sections before the stop not kept')
        L = 0x40 + len(body)
        for k in ('META', 'GAIN', 'CLIP', 'SETTLE', 'MON', 'BIAS'):
            p = rig.ocs(k)
            check(p == 0 or OCAL_BASE + 0x44 <= p < OCAL_BASE + L or p in (rig.s['ocal_def_clip'],
                  rig.s['ocal_def_settle'], rig.s['ocal_def_bias']), '%s pointer 0x%08X' % (k, p))
    # run 0 stops at MONITOR before any BIAS: the default; run 1 records BIAS (id 5) before the stop at CLIP
    for body, exp in ((runs[0], 'default'), (runs[1], OCAL_BASE + 0x40 + 36 + 88 + 4)):
        rig = DRig(record(body, 1))
        rig.load()
        want = rig.s['ocal_def_bias'] if exp == 'default' else exp
        check(rig.ocs('BIAS') == want and rig.ocs('CLIP') == rig.s['ocal_def_clip'],
              'BIAS 0x%08X (expected 0x%08X), CLIP 0x%08X' % (rig.ocs('BIAS'), want, rig.ocs('CLIP')))
    return True


@case
def o23_values_rejected_at_load():
    """Value checks at load (F4, o23): CRC-valid records with SETTLE 65535 and 0, CLIP lo >= hi, a NaN
    and an infinite zeta with its bits set, kV 0 with its bit set: each section rejected (its bit),
    its default in use (CLIP / SETTLE pointers the defaults, GAIN / MONITOR 0), T_max 26. Then the
    record with all of them on the meter (Ctl): a reading of a 1 kohm resistor within 2 s, |Z|
    within 1 ohm (k32's tolerance), and no overload."""
    bad = [(3, settle({(2, 1): 65535})), (3, settle({(6, 0): 0})), (2, clip({(1, 4): (4000, 4000)})),
           (1, gain({2: gain_entry(zm=1, zp=1, zeta={0: complex(float('nan'), 0)})})),
           (1, gain({2: gain_entry(zm=2, zeta={1: complex(float('inf'), 0)})})), (4, monitor({3: 0.0}))]
    for sid, sec in bad:
        body = meta() + sec
        rig = DRig(record(body, 1))
        rig.load()
        i = info(rig)
        check(i['rej'] == 1 << sid and i['flags'] & OF['SECT'], 'section %d: INFO %r' % (sid, i))
        check(rig.ocs('TMAX') == 26 and rig.ocs('GAIN') == 0 and rig.ocs('MON') == 0
              and rig.ocs('CLIP') == rig.s['ocal_def_clip'] and rig.ocs('SETTLE') == rig.s['ocal_def_settle'],
              'section %d: defaults not in use' % sid)
    allbad = meta() + gain({2: gain_entry(zm=1, zp=1, nm=1, np_=1, zeta={0: complex(float('nan'), 0)})}) \
        + clip({(0, 0): (3000, 3000)}) + settle({(1, 2): 0}) + monitor({2: 0.0})
    rig = Ctl(usb=False, source=DutSource('R', 1000.0), patch=ocal_patch(record(allbad, 1))).up()
    t0 = rig.m.now()
    news = []
    rig.m.uc.hook_add(UC_HOOK_MEM_WRITE, lambda uc, a, ad, s, v, u: news.append(rig.m.now()) if v == 1 else None,
                      begin=0x20001200, end=0x20001203)
    rig.run(2.0)
    z = u2f(rig.rd(V_Z))
    check(news and news[0] - t0 <= 2.0 and abs(z - 1000.0) <= 1.0, 'reading %r after %r s' % (z, news[:1]))
    check(ctl_ocs(rig, 'REJ') == 0x1E, 'rejected 0x%X' % ctl_ocs(rig, 'REJ'))
    return True


# ---------------------------------------------------------------- o09

@case
def o09_every_value_rule_once():
    """Validation before a write / o09: each rule violated once through OCAL_WRITE: status 2 with the section id and
    the entry index (3 bytes; index rules of ocal.s ocal_validate_section: GAIN 41 fi + k, CLIP 8 ch +
    code, SETTLE 6 kind + fi, MONITOR fi or 6 for mask bits above 5, BIAS 0 limit / 1 pad, 0xFFFF a
    structure fault), and 0 flash operations."""
    nan = float('nan')
    cases = [
        (gain({2: gain_entry(pad=1)}), 1, 41 * 2 + 40),
        (gain({0: gain_entry(zm=1 << 5, zeta={5: 2.5 + 0j})}), 1, 5),                 # |m| 6.25 > 4
        (gain({0: gain_entry(zp=1 << 7, zeta={7: 0.45 + 0j})}), 1, 7),                # 0.2025 < 0.25
        (gain({1: gain_entry(nm=1 << 3, nu={3: -1 + 0j})}), 1, 41 + 32 + 3),          # re <= 0
        (gain({4: gain_entry(zm=1, zeta={0: complex(1, nan)})}), 1, 41 * 4),          # NaN
        (gain({5: gain_entry(np_=1 << 6, nu={6: 0.5 + 0.9j})}), 1, 41 * 5 + 38),      # arg > 60 deg
        (clip({(0, 3): (0, 4096)}), 2, 3),
        (clip({(1, 1): (4000, 3000)}), 2, 9),
        (clip({(0, 0): (100, 3700)}), 2, 0),                                           # 3600: not > 3600
        (settle({(1, 1): 0}), 3, 7),
        (settle({(6, 5): 501}), 3, 41),
        (section(4, struct.pack('<I', 0x40) + bytes(24)), 4, 6),
        (monitor({2: 0.0}), 4, 2),
        (monitor({1: 2.0}), 4, 1),
        (bias(0), 5, 0),
        (bias(4, 1), 5, 1),
        (clip() + meta(), 0, 0xFFFF),                                                  # 2 then 0
        (section(3, bytes(80)), 3, 0xFFFF),                                            # SETTLE 80 bytes
    ]
    rig = DRig()
    rig.load()
    for body, sid, idx in cases:
        rig.clear_log()
        r = rig.write(body)
        check(r == (S_BAD, struct.pack('<BH', sid, idx)), 'rule %d / %d: %r' % (sid, idx, r))
        check(not rig.ops(), 'flash operations after a rejected body')
    check(rig.handler('h_ocal_write', OK2 + struct.pack('<HHI', 0, 4, 0) + bytes(4)) == (S_BAD, b''),
          'total 4 accepted')
    return True


# ---------------------------------------------------------------- o10 / o29 (gain)

def cell_bit(c8, c6):
    return 8 * c8 + c6


A5 = {c: cmath.rect(1.0 + 0.004 * c, math.radians(0.3 * c - 0.8)) for c in range(8)}
B86 = {(c8, c6): cmath.rect(1.0 + 0.003 * c8 - 0.002 * c6, math.radians(0.2 * c6 - 0.4 * c8)) for c8 in range(4)
       for c6 in range(8)}


class ErrSource(DutSource):
    """DutSource with complex front-end errors: V codes mid + k G[c5] Re(a[c5] v), I codes
    mid + k G[c6] R[c8] Re(v / (Z b[c8, c6])), so the stage-1 quotient is Z a b and zeta nu =
    1 / (a b) corrects it (zeta = 1 / b, nu = 1 / a). z = the terminal impedance, with residuals."""

    def __init__(self, zfun, **kw):
        super().__init__(kind='R', value=1.0, z=zfun, **kw)

    def samples(self, path, adc, channel, times):
        if adc in (3, 4):
            return super().samples(path, adc, channel, times)
        g = path.generator(times)
        c5, c6, c8 = path.front_end()
        f = path.frequency()
        if adc == 1:
            vals = [self.mid + self.k * GAIN[c5] * (A5[c5] * x).real for x in g]
        else:
            if f <= 0:
                return int(self.mid)
            zz = self.z(f)
            vals = [self.mid + self.k * GAIN[c6] * RANGE_OHM[c8] * (x / (zz * B86[(c8, c6)])).real for x in g]
        return [min(4095, max(0, int(round(v)))) for v in vals]


def full_gain(fi, drop_phase=None, drop_all=None):
    """GAIN calibrating every cell of fi with the injected errors; drop_phase = (c8, c6): that
    zeta's phase bit cleared; drop_all = (c8, c6): both its bits cleared."""
    zm = zp = 0xFFFFFFFF
    if drop_phase:
        zp &= ~(1 << cell_bit(*drop_phase))
    if drop_all:
        zm &= ~(1 << cell_bit(*drop_all))
        zp &= ~(1 << cell_bit(*drop_all))
    zeta = {cell_bit(c8, c6): 1 / B86[(c8, c6)] for c8 in range(4) for c6 in range(8)}
    nu = {c: 1 / A5[c] for c in range(8)}
    return gain({fi: gain_entry(zm, zp, 0xFF, 0xFF, zeta, nu)})


def z_terminal(r=1000.0, zs=0.03 + 2j * math.pi * 1000 * 20e-9, yo=2j * math.pi * 1000 * 2e-12):
    return lambda f: zs + 1 / (1 / r + yo)


def publishes(rig):
    """Hook at meas_tail: the window sums, K, the codes, the window number and the result words of every
    publish with |Z| / theta."""
    out = []
    m = rig.m

    def hit(uc, a, size, user):
        b = bytes(uc.mem_read(OWN_MEAS, 0x100))
        out.append(dict(sum=struct.unpack_from('<4f', b, MO['SUM']), k=struct.unpack_from('<f', b, MO['K'])[0],
                        kbits=u32(b, MO['K']), seq=u32(b, MO['SEQ']),
                        codes=bytes(uc.mem_read(V_C5, 4)), z=u2f(u32(uc.mem_read(V_Z, 4))),
                        th=u2f(u32(uc.mem_read(V_THETA, 4))), zth=(u32(uc.mem_read(V_Z, 4)), u32(uc.mem_read(V_THETA, 4))),
                        words=bytes(uc.mem_read(*RES_WORDS)) + bytes(uc.mem_read(V_BLOCK + 0xC70, 4))))
    a = rig.s['meas_tail'] & ~1
    m.uc.hook_add(UC_HOOK_CODE, hit, begin=a, end=a)
    return out


def used_acquisitions(rig):
    """Hook at meas_win: (window number MO_SEQ, codes, ADC1 buffer, ADC2 buffer) of every acquisition the
    window rule sees."""
    out = []

    def hit(uc, a, size, user):
        out.append((u32(uc.mem_read(OWN_MEAS + MO['SEQ'], 4)), bytes(uc.mem_read(V_C5, 4)),
                    list(struct.unpack('<128H', uc.mem_read(BUF_V, 256))),
                    list(struct.unpack('<128H', uc.mem_read(BUF_I, 256)))))
    a = rig.s['meas_win'] & ~1
    rig.m.uc.hook_add(UC_HOOK_CODE, hit, begin=a, end=a)
    return out


def dft_bin(x, b):
    """Bin b of 128 samples in float64: sum x[n] e^(-2 pi i b n / 128) (the mean drops out for b > 0)."""
    return sum(v * cmath.exp(-2j * math.pi * b * n / 128) for n, v in enumerate(x))


def fixed_sums(rig, sums):
    """Hook at meas_publish entry: O_MEAS MO_SUM (sum V'r, V'i, I'r, I'i) replaced by sums (4 floats)
    before meas_publish reads it; returns the list of hits."""
    hits = []
    raw = struct.pack('<4f', *sums)

    def hit(uc, a, size, user):
        uc.mem_write(OWN_MEAS + MO['SUM'], raw)
        hits.append(1)
    a = rig.s['meas_publish'] & ~1
    rig.m.uc.hook_add(UC_HOOK_CODE, hit, begin=a, end=a)
    return hits


@case
def o10_gain_correction_on_the_meter():
    """Gain correction / o10: front-end errors A5 (per c5) / B86 (per (c8, c6)), terminal residuals Zs = 30
    mohm + j w 20 nH, Yo = j w 2 pF at 1 kHz (IndexSource err, no noise: every acquisition at the same
    codes has the same codes on both ADCs, checked at meas_win against the rebuilt buffers) and a GAIN
    for 1 kHz (fi 2) with zeta = 1 / b, nu = 1 / a for every cell and all bits. Each publish: |Z|,
    theta of the terminal impedance as the quantised samples carry it, Zt = K zeta nu X_V / X_I (X
    the float64 bin of the rebuilt 128-sample buffers, K = R[c8] G[c6] / G[c5], zeta / nu the float32
    values of the record), within 1e-5 relative / 0.001 deg (the published value is |Zdut| of S4.1
    with the default short 0 / open 1e12, i.e. Zt); also against the float64 quotient of the firmware's
    own window sums within the same bound; MEASURE byte bit 0 set; meas_interp not called. Then two
    rigs with GAIN records of equal length: (A) fi 2 calibrated except the phase bit of the reached
    cell, (B) fi 3 only; both get the same window sums (the first publish's sums of the first rig
    written into MO_SUM at every meas_publish entry), so the stage-1 instructions (the correction
    is "bit-identical to stage 1" without a gain) must give bit-identical result words 0x20005098..0x200050D7 and
    0x200011EC, the same codes and K, at four publishes; A's MEASURE byte has bit 1, B's none;
    meas_interp called at every publish. Screen 3 with type 0 (the raw value of the store): |Z| =
    |K zeta nu sum V' / sum I'|."""
    zt = z_terminal()
    src = IndexSource('R', 1.0, z=zt, err=True)
    rig = Ctl(source=src, patch=ocal_patch(record(meta() + full_gain(2), 1))).up()
    pubs = publishes(rig)
    acqs = used_acquisitions(rig)
    interp = []
    ia = rig.s['meas_interp'] & ~1
    rig.m.uc.hook_add(UC_HOOK_CODE, lambda uc, a, s, u: interp.append(1), begin=ia, end=ia)
    rig.run(4.0)
    check(len(pubs) >= 3, '%d publishes' % len(pubs))
    f = rig.meas.frequency()
    bb = f * 128 * rig.meas._adc_grid(0)[1]
    b = int(round(bb))
    check(abs(bb - b) < 1e-9 and b == 1, 'not coherent at 1 kHz: f %r, %r periods in 128 samples' % (f, bb))
    zd = zt(1000)
    worst = 0.0
    for p in pubs[1:]:
        c5, c6, c8 = p['codes'][0], p['codes'][1], p['codes'][3]
        bv, bi = src.buffers(rig.meas, (c5, c6, c8))
        # the acquisitions of this window: those with its window number after the last one at other
        # codes (a code change resets the window)
        win = [a for a in acqs if a[0] == p['seq'] - 1]
        while win and any(a[1] != p['codes'] for a in win):
            win = win[[a[1] for a in win].index(next(a[1] for a in win if a[1] != p['codes'])) + 1:]
        check(len(win) >= 3 and all(a[2] == bv and a[3] == bi for a in win),
              'window %d: %d acquisitions at codes %s, not all with the rebuilt buffers'
              % (p['seq'], len(win), p['codes'].hex()))
        zeta = complex(f32((1 / B86[(c8, c6)]).real), f32((1 / B86[(c8, c6)]).imag))
        nu = complex(f32((1 / A5[c5]).real), f32((1 / A5[c5]).imag))
        k = RANGE_OHM[c8] * GAIN[c6] / GAIN[c5]
        ze = k * zeta * nu * dft_bin(bv, b) / dft_bin(bi, b)
        check(abs(p['z'] / abs(ze) - 1) <= 1e-5 and abs(p['th'] - math.degrees(cmath.phase(ze))) <= 1e-3,
              'publish %r vs Zt %r (rebuilt samples)' % ((p['z'], p['th']), ze))
        sv = complex(p['sum'][0], p['sum'][1])
        si = complex(p['sum'][2], p['sum'][3])
        zx = p['k'] * zeta * nu * sv / si
        check(abs(p['z'] / abs(zx) - 1) <= 1e-5 and abs(p['th'] - math.degrees(cmath.phase(zx))) <= 1e-3,
              'publish %r vs Zx %r (window sums)' % ((p['z'], p['th']), zx))
        worst = max(worst, abs(abs(ze) / abs(zd) - 1), abs(cmath.phase(ze) - cmath.phase(zd)))
    check(not interp, 'meas_interp called %d times with the gain applied' % len(interp))
    d = rig.ask_ok('MEASURE')
    check(d[OCAL_BYTE] & 1, 'MEASURE OCAL byte 0x%02X' % d[OCAL_BYTE])
    NOTES.append('o10: %d publishes at codes %s, Zt from the rebuilt samples against the terminal impedance '
                 '%.3g (the quantisation of the samples, not a bound of the case)' % (len(pubs) - 1,
                                                                                      pubs[-1]['codes'].hex(), worst))
    codes = pubs[-1]['codes']
    cell = (codes[3], codes[1])
    sums = pubs[1]['sum']
    words = []
    for rec_body, bit1 in ((meta() + full_gain(2, drop_phase=cell), 2), (meta() + full_gain(3), 0)):
        r2 = Ctl(source=IndexSource('R', 1.0, z=zt, err=True), patch=ocal_patch(record(rec_body, 1))).up()
        p2 = publishes(r2)
        hits = fixed_sums(r2, sums)
        n2 = []
        r2.m.uc.hook_add(UC_HOOK_CODE, lambda uc, a, s, u: n2.append(1), begin=ia, end=ia)
        r2.run(4.0)
        check(len(p2) >= 5 and len(hits) >= len(p2), '%d publishes, %d sums written' % (len(p2), len(hits)))
        words.append([(x['codes'], x['kbits'], x['words']) for x in p2[1:5]])
        m2 = r2.ask_ok('MEASURE')
        check(m2[OCAL_BYTE] & 3 == bit1, 'OCAL byte 0x%02X, expected bits 0..1 = %d' % (m2[OCAL_BYTE], bit1))
        check(len(n2) >= len(p2) >= 3, 'meas_interp %d calls for %d publishes' % (len(n2), len(p2)))
    for i, (a, b_) in enumerate(zip(*words)):
        check(a == b_, 'stage-1 publish %d not bit-identical with the same sums: codes %s / %s, K %08X / %08X,'
              '\nwords %s\n      %s' % (i + 1, a[0].hex(), b_[0].hex(), a[1], b_[1], a[2].hex(), b_[2].hex()))
    rig.wr(V_CAL_TYPE, 0)
    rig.wr(V_SCREEN, 3)
    del pubs[:]
    rig.run(3.0)
    check(pubs, 'no publish on screen 3')
    p = pubs[-1]
    c5, c6, c8 = p['codes'][0], p['codes'][1], p['codes'][3]
    zx = p['k'] / B86[(c8, c6)] / A5[c5] * complex(*p['sum'][:2]) / complex(*p['sum'][2:])
    check(abs(p['z'] / abs(zx) - 1) <= 1e-5, 'screen 3 raw %r vs %r' % (p['z'], abs(zx)))
    return True


@case
def o29_info_masks_and_measure_bit_1():
    """OCAL_INFO record and MEASURE flags (o29): GAIN with fi 0 all bits, fi 1 zeta bits only (nu masks 0), fi 2 zeta
    magnitude bits only, fi 4 one complete cell (8 c8 + c6 = 9, c5 = 2): gain frequencies = fi 0 and 4
    (0x11); with a CLIP failing its rule: sections rejected 0x04, present 0x07. ocal_gain at fi 4
    with the codes c5 2, c6 1, c8 1 (the raw record's): applied (flags 1); with c6 2: present, not
    applied (flags 2, MEASURE byte bit 1 through ocal_meas_flags)."""
    g = gain({0: gain_entry(~0 & 0xFFFFFFFF, 0xFFFFFFFF, 0xFF, 0xFF), 1: gain_entry(0xFFFFFFFF, 0xFFFFFFFF, 0, 0),
              2: gain_entry(0xFFFFFFFF, 0, 0xFF, 0), 4: gain_entry(1 << 9, 1 << 9, 1 << 2, 1 << 2)})
    rig = DRig(record(meta() + g + clip({(0, 0): (0, 100)}), 1))
    rig.load()
    i = info(rig)
    check(i['gfreq'] == 0x11 and i['rej'] == 0x04 and i['pres'] == 0x07, 'INFO %r' % i)
    rig.wr(V_FREQ, 100000)
    for c6, flags in ((1, 1), (2, 2)):
        rig.wr(OWN_OCAL + OCS['RAW'] + 4, bytes((2, c6, 1, 0)))
        r = rig.call('ocal_gain')
        check(r == (flags & 1) and rig.ocs('GFL') == flags, 'c6 %d: r0 %d flags %d' % (c6, r, rig.ocs('GFL')))
    check(rig.call('ocal_meas_flags') & 3 == 2, 'MEASURE flags bit 1')
    return True


# ---------------------------------------------------------------- o11 / o28 (lock)

@case
def o11_lock_forces_codes_and_every_release():
    """Lock / o11: OCAL_LOCK 3 2 1 on screen 1: within 1 s the codes 0x200011C5 / C6 / C8 are 3,
    2, 1 and from then on no call of fn_0800b20c / fn_0800b000 (code breakpoints); a lock to c5 7,
    c6 0, c8 0 on 1 kohm saturates ADC1 (128 x the V amplitude) and publishes the overload set (|Z|
    1e10). Released (lock word 0) by: a physical key, KEY, a screen change (SCREEN 2), DTR clear,
    a calibration start (0x200050E4 = 1), 30 s without OCAL_LOCK / OCAL_RAW."""
    def locked_rig():
        rig = Ctl(source=DutSource('R', 1000.0), patch=ocal_patch()).up()
        rig.run(1.0)
        st, d = rig.ask('OCAL_LOCK', bytes((3, 2, 1)))
        check(st == S_OK and len(d) == 64, 'OCAL_LOCK: %d' % st)
        return rig
    rig = locked_rig()
    calls = []
    for fn in ('fn_0800b20c', 'fn_0800b000'):
        a = rig.s[fn] & ~1
        rig.m.uc.hook_add(UC_HOOK_CODE, lambda uc, ad, s, u, fn=fn: calls.append(fn), begin=a, end=a)
    rig.run(1.0)
    c = rig.rd(V_C5, 5)
    check((c[0], c[1], c[3]) == (3, 2, 1), 'codes %r' % c)
    del calls[:]
    rig.run(1.0)
    check(not calls, 'ranging calls while locked: %r' % calls[:4])
    check(rig.ask('OCAL_LOCK', bytes((7, 0, 0)))[0] == S_OK, 'lock 7 0 0')
    rig.run(2.0)
    check(rig.rd(V_Z) == 0x501502F9, 'no overload set: |Z| %r' % u2f(rig.rd(V_Z)))
    releases = [('physical key', lambda r: r.press(T.KEY_UP)),
                ('KEY', lambda r: r.ask('KEY', b'\x01')),
                ('SCREEN 2', lambda r: r.ask('SCREEN', b'\x02')),
                ('DTR clear', lambda r: (r.host.set_control_line_state(dtr=False), r.run(0.2))),
                ('calibration start', lambda r: (r.wr(V_CAL_RUN, 1), r.run(0.2))),
                ('30 s', lambda r: r.run(31.0))]
    for what, act in releases:
        rig = locked_rig()
        check(ctl_ocs(rig, 'LOCK') != 0, '%s: not locked' % what)
        act(rig)
        rig.run(0.2)
        check(ctl_ocs(rig, 'LOCK') == 0, '%s: lock not released' % what)
    return True


@case
def o28_lock_with_lcr_set_and_hold():
    """Lock with LCR_SET (F14, o28): a record with SETTLE[1][fi 3] = 200 (kind 1 frequency, 10 kHz; the rest the
    defaults, kind 0 restart 26). Locked, LCR_SET frequency (id 2, index 3 = 10 kHz) answers status 0,
    the lock word stays, the frequency word is 10000 and meas_change runs exactly once after it, as
    (200, 1): ds_freq's restart (kind 0, 26 ms) and the frequency change (kind 1, 200 ms) are seen in
    one meas_watch pass and the maximum rule (the largest settle of the changes in the pass) takes the frequency's settle with its kind
    (with the defaults both are 26 and the case could not tell the two apart). LCR_SET range (id 5)
    answers status 3 and 0x2000114C stays; HOLD on: OCAL_LOCK still allowed (status 0) and OCAL_RAW's
    window number rises while |Z| stays."""
    rig = Ctl(source=DutSource('R', 1000.0), patch=ocal_patch(record(meta() + settle({(1, 3): 200}), 1))).up()
    check(ctl_ocs(rig, 'TMAX') == 200, 'T_max %d' % ctl_ocs(rig, 'TMAX'))
    rig.run(1.0)
    # the cell next to the autoranged one (lower_cell), not a fixed (1, 1, 1): with 1 kohm at 10 kHz
    # that cell saturates both ADCs (2026-11-22: max 4095 / min 0 at every acquisition), so no
    # window closes there; since revision 18a (B4, o69) a locked saturating cell gives an overload
    # record every T_win instead, whose rising number would not show that windows close under hold
    cell = lower_cell(rig)
    check(rig.ask('OCAL_LOCK', cell)[0] == S_OK, 'lock')
    rig.run(0.5)                    # the lock's own code change (kind 6) is made before the hook
    c = rig.rd(V_C5, 5)
    check(bytes((c[0], c[1], c[3])) == cell, 'codes %r, lock %r' % (c, cell))
    kinds = []
    a = rig.s['meas_change'] & ~1
    rig.m.uc.hook_add(UC_HOOK_CODE, lambda uc, ad, s, u: kinds.append((uc.reg_read(UC_ARM_REG_R0),
                      uc.reg_read(UC_ARM_REG_R1))), begin=a, end=a)
    lock = ctl_ocs(rig, 'LOCK')
    st, _ = rig.ask('LCR_SET', b'\x02\x03')
    rig.run(0.5)
    check(st == S_OK and ctl_ocs(rig, 'LOCK') == lock and rig.rd(V_FREQ) == 10000 and kinds == [(200, 1)],
          'LCR_SET frequency: status %d, lock %r -> %r, frequency %d, meas_change %r'
          % (st, lock, ctl_ocs(rig, 'LOCK'), rig.rd(V_FREQ), kinds))
    rng = rig.rd(V_RANGE)
    st, _ = rig.ask('LCR_SET', b'\x05\x02')
    check(st == S_NOTNOW and rig.rd(V_RANGE) == rng, 'LCR_SET range while locked: %d' % st)
    check(rig.ask('HOLD', b'\x01')[0] == S_OK, 'HOLD on')
    rig.run(0.5)
    z0 = rig.rd(V_Z)
    check(rig.ask('OCAL_LOCK', cell)[0] == S_OK, 'lock under hold')
    w0 = u32(rig.ask_ok('OCAL_RAW'), 0)
    rig.run(2.5)
    w1 = u32(rig.ask_ok('OCAL_RAW'), 0)
    check(w1 > w0 and rig.rd(V_Z) == z0, 'hold: windows %d -> %d, |Z| changed %r' % (w0, w1, rig.rd(V_Z) != z0))
    return True


def raw_of(rig):
    """The OCAL_RAW fields o69 judges (PROTOCOL.md 16.3 offsets): window, cell (c5, c6, c8), lock, N, flags,
    Z_nom re, A_V, A_I, ADC2 maximum / minimum."""
    d = rig.ask_ok('OCAL_RAW', size=64)
    return dict(win=u32(d, 0), cell=bytes(d[4:7]), lock=d[7], n=struct.unpack_from('<H', d, 20)[0], flags=d[23],
                zr=struct.unpack_from('<f', d, 24)[0], av=struct.unpack_from('<f', d, 32)[0],
                ai=struct.unpack_from('<f', d, 36)[0], max2=struct.unpack_from('<H', d, 54)[0],
                min2=struct.unpack_from('<H', d, 56)[0])


@case
def o69_locked_saturation_closes_overload_records():
    """MEASUREMENT_FIX_DESIGN.md revision 18a B4 (18a.3): under OCAL_LOCK a cell whose acquisitions saturate closes
    no window (meas_acq .Lac_same never reaches meas_win); from the third saturated acquisition in a row taken
    after the settle time an overload record is taken every T_win (speed 0: 1 s): window + 1, the locked codes,
    lock 1, N 0, flags bits 0 and 1, Z_nom, A_V and A_I NaN, the ADC2 extremes of the last acquisition. 1 kohm,
    the autoranged cell, then the lock to (c5, 7, c8) of it. Input checked first: the live ADC2 words 0x200011D2
    / D4 after the lock show maximum 4095 or minimum 0 (saturated). Expected: at least 2 new records in 3 s
    (OCAL_RAW every 0.5 s), consecutive window numbers, each an overload record as above; then the lock to the
    autoranged cell: after 3 s a window with N >= 3 and flags 0 and windows still closing 2 s later; the
    release: after 3 s a record with lock 0 and N >= 3. On 6098963 the record stays the last close's
    (scratchpad b4/o69_current.out)."""
    rig = Ctl(source=DutSource('R', 1000.0), patch=ocal_patch()).up()
    rig.run(1.5)
    c = rig.rd(V_C5, 5)
    check(c[1] < 7, 'autoranged c6 %d: no higher I gain to lock' % c[1])
    sat = bytes((c[0], 7, c[3]))
    st, d = rig.ask('OCAL_LOCK', sat)
    check(st == S_OK, 'lock %r: status %d' % (tuple(sat), st))
    w0 = u32(d, 0)
    rig.run(0.5)
    mx, mn = struct.unpack('<H', rig.rd(V_MAX2, 2))[0], struct.unpack('<H', rig.rd(V_MIN2, 2))[0]
    check(mx >= 4095 or mn == 0, 'input: ADC2 maximum %d, minimum %d at %r: not saturated' % (mx, mn, tuple(sat)))
    seen = [raw_of(rig)]
    for k in range(5):
        rig.run(0.5)
        seen.append(raw_of(rig))
    recs = []
    for r in seen:
        if r['win'] != w0 and (not recs or r['win'] != recs[-1]['win']):
            recs.append(r)
    check(len(recs) >= 2, 'saturated lock: window numbers %r (lock answer %d): fewer than 2 records'
          % ([r['win'] for r in seen], w0))
    check([r['win'] for r in recs] == list(range(recs[0]['win'], recs[0]['win'] + len(recs))) and recs[0]['win'] > w0,
          'record windows %r (lock answer %d): not consecutive' % ([r['win'] for r in recs], w0))
    for r in recs:
        check(r['cell'] == sat and r['lock'] == 1 and r['n'] == 0 and r['flags'] & 3 == 3 and math.isnan(r['zr'])
              and math.isnan(r['av']) and math.isnan(r['ai']) and (r['max2'] >= 4095 or r['min2'] == 0),
              'overload record %r' % r)
    ok = bytes((c[0], c[1], c[3]))
    check(rig.ask('OCAL_LOCK', ok)[0] == S_OK, 'lock %r' % (tuple(ok),))
    rig.run(3.0)
    r = raw_of(rig)
    check(r['cell'] == ok and r['lock'] == 1 and r['n'] >= 3 and r['flags'] == 0, 'in-band lock after it: %r' % r)
    w1 = r['win']
    rig.run(2.0)
    check(raw_of(rig)['win'] > w1, 'in-band lock: windows stopped at %d' % w1)
    check(rig.ask('OCAL_LOCK', b'\xff\xff\xff')[0] == S_OK, 'release')
    rig.run(3.0)
    r = raw_of(rig)
    check(r['lock'] == 0 and r['n'] >= 3, 'after the release: %r' % r)
    NOTES.append('o69: overload records %r of %r, then %r' % ([x['win'] for x in recs], tuple(sat), tuple(ok)))
    return True


# ---------------------------------------------------------------- o12 / o25 / o26 (settle)

@case
def o12_settle_120_ms_for_kind_6_and_the_t_max_bound():
    """Settle times from the area / o12: SETTLE[6][fi] = 120 for every fi. A code change by a lock: the first
    acquisition used afterwards (meas_win entry, MO_TARM) started at least 130 ms (T + 10, the tick
    step) after the change tick. T_max = 120 (OCS_TMAX). meas_change called directly with a
    deadline pending T_max + 10 = 130 ms ahead keeps it (new deadline now + 15 lies earlier); 131
    ahead counts as passed: the new deadline now + 15."""
    body = meta() + settle({(6, fi): 120 for fi in range(6)})
    rig = Ctl(source=DutSource('R', 1000.0), patch=ocal_patch(record(body, 1))).up()
    check(ctl_ocs(rig, 'TMAX') == 120, 'T_max %d' % ctl_ocs(rig, 'TMAX'))
    rig.run(1.0)
    ev = []
    a = rig.s['meas_change'] & ~1
    rig.m.uc.hook_add(UC_HOOK_CODE, lambda uc, ad, s, u: ev.append(('c', u32(uc.mem_read(V_TICK, 4)),
                      uc.reg_read(UC_ARM_REG_R0), uc.reg_read(UC_ARM_REG_R1))), begin=a, end=a)
    w = rig.s['meas_win'] & ~1
    rig.m.uc.hook_add(UC_HOOK_CODE, lambda uc, ad, s, u: ev.append(('w', u32(uc.mem_read(OWN_MEAS + MO['TARM'], 4)))),
                      begin=w, end=w)
    check(rig.ask('OCAL_LOCK', lower_cell(rig))[0] == S_OK, 'lock')
    rig.run(1.5)
    ch = [k for k, e in enumerate(ev) if e[0] == 'c' and e[3] == 6]
    check(ch and ev[ch[0]][2] == 120, 'kind-6 change %r' % [ev[k] for k in ch[:2]])
    used = [e for e in ev[ch[0] + 1:] if e[0] == 'w']
    check(used and used[0][1] - ev[ch[0]][1] >= 130, 'first used acquisition %r after the change at %d'
          % (used[:1], ev[ch[0]][1]))
    d = DRig(record(body, 1))
    d.load()
    for ahead, kept in ((130, True), (131, False)):
        d.wr(V_TICK, 100000)
        d.wr(OWN_MEAS + MO['SETL'], 1)
        d.wr(OWN_MEAS + MO['TSET'], 100000 + ahead)
        d.call('meas_change', 5, 6, r4=OWN_MEAS, r5=V_BLOCK)
        got = d.rd(OWN_MEAS + MO['TSET'])
        check(got == (100000 + ahead if kept else 100015), 'deadline %d ahead: TSET %d' % (ahead, got))
        check(d.rd(OWN_OCAL + OCS['KIND'], 1)[0] == 6, 'OCS_KIND not stored')
    return True


@case
def o25_settle_at_the_kind_6_sites_and_the_maximum_rule():
    """Settle at the kind-6 sites (F7, o25): SETTLE[6][fi] = 120. meas_watch (called directly) with a frequency change
    (kind 1, 26 ms) and a code change (kind 6, 120 ms) in one pass: meas_change(120, 6); with
    SETTLE[1][2] = 200: meas_change(200, 1). On the meter: a resistor change 1 kohm -> 100 kohm makes
    the own ranging change codes: every meas_change of kind 6 has T 120; a short (1 mohm, ADC2
    saturated at every code) then 100 ohm (in band at the overload's codes): after the overload set the overload end is a kind-6 change
    with T 120 and the codes as before it (no code change); 1 s later the codes are still those of the
    overload and |Z| is no longer the overload set 1e10 (a reading was published)."""
    t6 = {(6, fi): 120 for fi in range(6)}
    t61 = dict(t6)
    t61[(1, 2)] = 200
    for table, exp in ((t6, (120, 6)), (t61, (200, 1))):
        d = DRig(record(meta() + settle(table), 1))
        d.load()
        d.wr(V_FREQ, 1000)
        d.wr(0x200011FC, 1)                                   # restart marker: no restart
        for k in ('LEVEL', 'BIAS', 'SPEED', 'SCREEN'):
            d.wr(OWN_MEAS + MO[k], d.rd(V_BLOCK + {'LEVEL': 0xBBC, 'BIAS': 0xBC0, 'SPEED': 0xBD4, 'SCREEN': 0xBEC}[k]))
        d.wr(OWN_MEAS + MO['FREQ'], 100)
        d.wr(OWN_MEAS + MO['CODES'], 0x00010203)
        seen = []
        a = d.s['meas_change'] & ~1
        d.m.uc.hook_add(UC_HOOK_CODE, lambda uc, ad, s, u: seen.append((uc.reg_read(UC_ARM_REG_R0),
                        uc.reg_read(UC_ARM_REG_R1))), begin=a, end=a)
        d.call('meas_watch', r4=OWN_MEAS, r5=V_BLOCK)
        check(seen == [exp], 'meas_watch: %r, expected %r' % (seen, exp))
    val = {'r': 1000.0}
    src = DutSource(z=lambda f: complex(val['r'], 0))
    body = meta() + settle({(6, fi): 120 for fi in range(6)})
    rig = Ctl(usb=False, source=src, patch=ocal_patch(record(body, 1))).up()
    rig.run(1.0)
    calls = []
    a = rig.s['meas_change'] & ~1
    rig.m.uc.hook_add(UC_HOOK_CODE, lambda uc, ad, s, u: calls.append((uc.reg_read(UC_ARM_REG_R0), uc.reg_read(UC_ARM_REG_R1),
                      bytes(uc.mem_read(V_C5, 4)))), begin=a, end=a)
    val['r'] = 100000.0
    rig.run(2.0)
    k6 = [c for c in calls if c[1] == 6]
    check(k6 and all(c[0] == 120 for c in k6), 'own ranging: %r' % calls[:6])
    val['r'] = 0.001
    rig.run(2.0)
    check(rig.rd(V_Z) == 0x501502F9, 'short: no overload set')
    del calls[:]
    before = rig.rd(V_C5, 5)
    # 100 ohm, not 1 kohm: at the overload's codes (all 0) a 1 kohm load is in band but the ranging
    # raises c6 at the first unsaturated acquisition, a kind-6 change with new codes that clears
    # MO_OVL (meas_acq .Lac_ranged), so .Lac_unsat never runs; with 100 ohm the codes stay 0 and
    # the overload end is reached (checked 2026-11-22: one call (120, 6) with codes 00000000)
    val['r'] = 100.0
    rig.run(1.0)
    after = rig.rd(V_C5, 5)
    check(after[:4] == before[:4] and rig.rd(V_Z) != 0x501502F9,
          'after the short at 100 ohm: codes %s (before %s), |Z| %r' % (after[:4].hex(), before[:4].hex(),
                                                                        u2f(rig.rd(V_Z))))
    k6 = [c for c in calls if c[1] == 6]
    check(k6 and all(c[0] == 120 for c in k6), 'after the short: %r' % calls[:4])
    # the overload end (meas_acq .Lac_unsat) changes no code: its call sees the codes of the overload;
    # an own ranging change has stored new codes before its call
    check(any(c[2] == before[:4] for c in k6), 'no kind-6 change with the codes of the overload: %r / %r'
          % (k6[:3], before[:4]))
    return True


@case
def o26_frequency_outside_the_list():
    """Frequency outside the list (F8, o26): with a record whose SETTLE holds 77 everywhere, GAIN for every fi
    and MONITOR kV for every fi, and the frequency word 50 Hz: ocal_freq_index 0xFF, ocal_settle 26
    for kinds 0..4 and 5 for kinds 5, 6, ocal_kv 0, ocal_gain 0 with flags 0."""
    body = meta() + gain({fi: gain_entry(0xFFFFFFFF, 0xFFFFFFFF, 0xFF, 0xFF) for fi in range(6)}) \
        + settle({(k, fi): 77 for k in range(7) for fi in range(6)}) + monitor({fi: 0.001 for fi in range(6)})
    d = DRig(record(body, 1))
    d.load()
    d.wr(V_FREQ, 50)
    check(d.call('ocal_freq_index') == 0xFF, 'freq index')
    check([d.call('ocal_settle', k) for k in range(7)] == [26] * 5 + [5, 5], 'settle defaults')
    check(d.call('ocal_kv', 0xFF) == 0, 'kV outside the list')
    check(d.call('ocal_gain') == 0 and d.ocs('GFL') == 0, 'gain outside the list')
    d.wr(V_FREQ, 1000)
    check(d.call('ocal_settle', 1) == 77 and d.call('ocal_kv', 2) == 1, 'in the list')
    return True


# ---------------------------------------------------------------- o13 (clip)

@case
def o13_clip_limits():
    """Clip limits from the area (S4.5, o13): with CLIP[0][0].hi = 3995 (lo 300) an acquisition with ADC1 max 4000
    counts is saturated (bit 0); with the defaults only max >= 4095 or min <= 0 count (stage 1),
    for both channels (ADC2 with code c6: CLIP[1][c6])."""
    d = DRig(record(meta() + clip({(0, 0): (300, 3995), (1, 2): (200, 3900)}), 1))
    e = DRig()
    for rig in (d, e):
        rig.load()
    rows = [  # (c5, c6, max1, min1, max2, min2, bits with the record, bits with the defaults)
        (0, 2, 4000, 400, 3000, 1000, 1, 0), (0, 2, 3990, 299, 3000, 1000, 1, 0), (0, 2, 3990, 301, 3901, 1000, 2, 0),
        (0, 2, 3990, 301, 3000, 200, 2, 0), (1, 1, 4095, 5, 3000, 1000, 1, 1), (1, 1, 4094, 0, 4095, 0, 3, 3),
        (1, 1, 4094, 1, 4094, 1, 0, 0)]
    for c5, c6, mx1, mn1, mx2, mn2, b_rec, b_def in rows:
        for rig, exp in ((d, b_rec), (e, b_def)):
            rig.wr(V_C5, bytes((c5, c6)))
            rig.wr(V_MAX1, struct.pack('<HH', mx1, mn1))
            rig.wr(V_MAX2, struct.pack('<HH', mx2, mn2))
            got = rig.call('ocal_clip')
            check(got == exp, 'codes %d/%d, %d %d %d %d: bits %d, expected %d' % (c5, c6, mx1, mn1, mx2, mn2, got, exp))
    return True


# ---------------------------------------------------------------- o14 (monitor)

@case
def o14_level_monitor():
    """DUT level monitor (F13, o14): without kV: V and I NaN, A_V,ref = A_V / G[c5] and A_I,ref = A_I /
    (G[c6] R[c8]) (|nu| = |zeta| = 1), flags bit 0 clear. With kV[2] = 1e-3 (1 kHz): V = kV A_V,ref,
    I = kV A_I,ref, and I = V / |Z| of the published reading within 1e-5 relative (|Z| = A_V ref R...
    the identity of the level monitor in float32), without and with the gain applied (o10's source). A
    short (1 mohm): the overload set, all four NaN and flags bit 2."""
    for gain_body, src in ((b'', DutSource('R', 1000.0)), (full_gain(2), ErrSource(z_terminal()))):
        for kv in (None, 1e-3):
            body = meta() + gain_body + (monitor({2: kv}) if kv else b'')
            rig = Ctl(source=src, patch=ocal_patch(record(body, 1))).up()
            rig.run(3.0)
            d = rig.ask_ok('MONITOR', size=25)
            v, i, avr, air, fl, m1, m2, win = struct.unpack('<ffffBHHI', d)
            raw = rig.ask_ok('OCAL_RAW')
            mon = bytes(rig.rd(OWN_OCAL + 0x80, 0x20))
            c5, c6, c8 = mon[4], mon[5], mon[6]
            a_v, a_i, zze, znu = struct.unpack_from('<ffff', mon, 8)     # OCS_MAV, MAI, MZN, MNU
            exp_avr = f32(f32(a_v * znu) / GAIN[c5])
            exp_air = f32(a_i / f32(f32(GAIN[c6] * RANGE_OHM[c8]) * zze))
            check(f2u(avr) == f2u(exp_avr) and abs(air / exp_air - 1) <= 1e-6, 'refs %r %r vs %r %r' % (avr, air, exp_avr, exp_air))
            if kv is None:
                check(f2u(v) == NAN and f2u(i) == NAN and not fl & 1, 'no kV: %r %r flags %d' % (v, i, fl))
            else:
                z = u2f(rig.rd(V_Z))
                check(fl & 1 and abs(v / (kv * avr) - 1) <= 1e-6 and abs(i / (v / z) - 1) <= 1e-5,
                      'kV: V %r I %r |Z| %r' % (v, i, z))
            check(bool(fl & 2) == bool(gain_body), 'flags bit 1: %d' % fl)
            check(win == u32(mon, 0) and 1 <= win <= u32(raw, 0), 'window %d, snapshot %d, raw %d'
                  % (win, u32(mon, 0), u32(raw, 0)))
    rig = Ctl(source=DutSource('R', 0.001), patch=ocal_patch(record(meta() + monitor({2: 1e-3}), 1))).up()
    rig.run(3.0)
    v, i, avr, air, fl = struct.unpack_from('<ffffB', rig.ask_ok('MONITOR', size=25))
    check(rig.rd(V_Z) == 0x501502F9 and all(f2u(x) == NAN for x in (v, i, avr, air)) and fl & 4,
          'overload: %r %r %r %r flags %d' % (v, i, avr, air, fl))
    return True


# ---------------------------------------------------------------- o15 (trace)

@case
def o15_settle_trace():
    """Settle trace / o15: OCAL_TRACE arm (state 1), then a code change (lock) with SETTLE[6] = 40:
    the trace starts at that meas_change (state 2, kind 6, its tick), 32 entries with rising ticks,
    the ones before the deadline marked bit 0 (at least one: 40 ms is several acquisitions), the
    trace full (state 3); read in two answers (start 0: 31 entries, start 31: 1). The window is not
    fed by the marked entries: meas_add is not called between the change and the first unmarked
    entry's tick. SETTLE 40, not 120: at 1 kHz the model makes five acquisitions per 10-ms tick, so
    the 32 entries span 70 ms (2026-11-22: ticks +10..+70) and with 120 every entry was marked."""
    body = meta() + settle({(6, fi): 40 for fi in range(6)})
    rig = Ctl(source=DutSource('R', 1000.0), patch=ocal_patch(record(body, 1))).up()
    rig.run(1.0)
    st, d = rig.ask('OCAL_TRACE', b'\x01')
    check(st == S_OK and d[0] == 1, 'arm: %d %r' % (st, d[:8]))
    adds = []
    a = rig.s['meas_add'] & ~1
    rig.m.uc.hook_add(UC_HOOK_CODE, lambda uc, ad, s, u: adds.append(u32(uc.mem_read(V_TICK, 4))), begin=a, end=a)
    check(rig.ask('OCAL_LOCK', lower_cell(rig))[0] == S_OK, 'lock')
    for _ in range(100):
        rig.run(0.2)
        if ctl_ocs(rig, 'TST') == 3:
            break
    st, d0 = rig.ask('OCAL_TRACE', b'\x02\x00')
    st1, d1 = rig.ask('OCAL_TRACE', b'\x02\x1f')
    check(st == st1 == S_OK and d0[0] == 3 and d0[1] == 6 and d0[6] == 32 and d0[7] == 31 and d1[7] == 1,
          'trace headers %r %r' % (d0[:8], d1[:8]))
    tick0 = u32(d0, 2)
    ent = [struct.unpack_from('<IffBBBB', d0, 8 + 16 * k) for k in range(31)] + [struct.unpack_from('<IffBBBB', d1, 8)]
    ticks = [e[0] for e in ent]
    check(ticks == sorted(ticks) and ticks[0] >= tick0, 'ticks %r' % ticks[:4])
    marked = [e for e in ent if e[3] & 1]
    # a marked acquisition was armed before the deadline (change + 50 ms); its entry is written when
    # it is processed, at most two 10-ms ticks later at 1 kHz (128 samples in one period of 1 ms)
    check(marked and all(e[0] - tick0 < 70 for e in marked), 'marked entries %r' % [(e[0] - tick0, e[3]) for e in ent[:6]])
    check(any(not e[3] for e in ent), 'no unmarked entry: %r' % [(e[0] - tick0, e[3]) for e in ent])
    first_used = next(e[0] for e in ent if not e[3])
    check(not [t for t in adds if tick0 < t < first_used], 'meas_add during the settle: %r' % adds[:4])
    return True


# ---------------------------------------------------------------- o16 (never-brick)

@case
def o16_never_brick_with_the_area_and_a6():
    """Never-brick check with the area (F15, o16): tests/check_never_brick.py --app passes on the real build (the
    extended gate, A6 admitting ocal.s's defaults, OCAL_BASE and OCAL_END) and its planted controls
    report 0x08066004 and 0x08061FFC by A6 and the store to 0x08062000 from ocal.s by A5 (exit 0
    with every control "found")."""
    p = subprocess.run([sys.executable, '-I', os.path.join(HERE, 'check_never_brick.py'), '--app'],
                       capture_output=True, text=True, timeout=600)
    out = p.stdout
    check(p.returncode == 0 and 'APP_OWN  OK' in out, 'check_never_brick --app:\n%s' % out[-2000:])
    for e in ('A6 flash address 0x08066004', 'A6 flash address 0x08061FFC', 'A5 store to flash 0x08062000 in ocal_planted'):
        check(re.search(r'control app %s\s+found' % re.escape(e), out), 'control %r not found' % e)
    return True


# ---------------------------------------------------------------- o17 (RAM write-watch)

OCAL_FUNCS = ('ocal_eval', 'ocal_scan', 'ocal_pick', 'ocal_target', 'ocal_nextseq', 'ocal_walk', 'ocal_load',
              'ocal_factor_ok', 'ocal_validate_section', 'ocal_validate', 'ocal_find', 'ocal_shopen_crc',
              'ocal_retake', 'ocal_flags', 'ocal_meas_flags', 'ocal_freq_index', 'ocal_settle', 'ocal_clip',
              'ocal_bias_limit', 'ocal_locked', 'ocal_gain_on', 'ocal_gain', 'ocal_kv', 'ocal_mon_get', 'ocal_raw',
              'ocal_sat_note', 'ocal_ovl_note', 'ocal_restart_take', 'ocal_trace_change', 'ocal_trace_on',
              'ocal_trace_add', 'ocal_unlock', 'ocal_step', 'ocal_cal_busy', 'ocal_busy', 'ocal_lock_ok',
              'ocal_revoke', 'ocal_write_rec', 'ocal_socrc_new', 'ocal_event', 'ocal_commit', 'h_ocal_info',
              'h_ocal_read', 'h_ocal_write', 'h_ocal_rollback', 'h_ocal_lock', 'h_ocal_raw', 'ocal_raw_copy',
              'h_ocal_trace', 'ocal_damp_now', 'ocal_dac_note', 'h_ocal_level',
              'ocal_onodes', 'ocal_vs_offs', 'ocal_xmask', 'ocal_offs', 'ocal_dlook', 'ocal_cexp',   # revision 8
              'ocal_vs_g2', 'ocal_g2bias', 'ocal_g2only')                                         # revision 10a


@case
def o17_ram_write_watch():
    """What the area code never touches, m15 style (o17): from reset, through a session of every
    OCAL command (INFO, READ, WRITE of a GAIN + CLIP + SETTLE body, ROLLBACK 0, LOCK, RAW, TRACE
    arm / read, MONITOR) and 3 s of measurement: no store by code of ocal.s outside OWN_OCAL, the
    stack (0x20010000..0x200163A7, below the vendor stack top) and (revision 8, R8c.3 item 3) the
    staging buffer 0x2001E000..0x2001FFDF, which only h_ocal_write (the chunks) and ocal_commit (the
    header it stages) may store to; no store at all to OWN_STAGE during the OCAL commands, and no
    store by ocal.s to 0x2000057C..0x2000118F."""
    r = func_ranges(nm(OWN_ELF))
    lo = min(r[f][0] for f in OCAL_FUNCS)
    hi = max(r[f][1] for f in OCAL_FUNCS)
    wr = writer_ranges()
    ansb = OWN_CTL + 0x8A0                           # ctl.inc CT_ANSB: status + 511 answer bytes
    rig = Ctl(source=DutSource('R', 1000.0), patch=ocal_patch())
    bad, stage = [], []

    def any_store(uc, acc, addr, size, value, user):
        pc = uc.reg_read(UC_ARM_REG_PC)
        if lo <= pc < hi and not (OWN_OCAL <= addr < OWN_OCAL + OCAL_SIZE or 0x20010000 <= addr < SP_TOP
                                  or ansb <= addr < ansb + 512
                                  or (STG <= addr and addr + size <= STG + STG_SIZE
                                      and any(a <= pc < b for a, b in wr))):
            bad.append((pc, addr, size))
    rig.m.uc.hook_add(UC_HOOK_MEM_WRITE, any_store, begin=0x20000000, end=0x20023FFF)
    rig.up()
    rig.m.uc.hook_add(UC_HOOK_MEM_WRITE, lambda uc, a, ad, s, v, u: stage.append((uc.reg_read(UC_ARM_REG_PC), ad)),
                      begin=OWN_STAGE, end=OWN_STAGE + 0xC13)
    body = meta() + full_gain(2) + clip() + settle()
    crc = zlib.crc32(body)
    for off in range(0, len(body), 480):
        st, _ = rig.ask('OCAL_WRITE', OK2 + struct.pack('<HHI', off, len(body), crc) + body[off:off + 480], timeout=T_COMMIT)
        check(st == S_OK, 'OCAL_WRITE at %d: %d' % (off, st))
    for name, p in (('OCAL_INFO', b''), ('OCAL_READ', struct.pack('<BHH', 0, 0, 256)), ('OCAL_LOCK', b'\x01\x01\x01'),
                    ('OCAL_RAW', b''), ('OCAL_TRACE', b'\x01'), ('OCAL_TRACE', b'\x02\x00'), ('MONITOR', b''),
                    ('OCAL_LOCK', b'\xff\xff\xff')):
        check(rig.ask(name, p)[0] == S_OK, name)
    check(rig.ask('OCAL_ROLLBACK', OK2 + b'\x00', timeout=T_COMMIT)[0] == S_OK, 'rollback')
    rig.run(3.0)
    # revision 7: an OCAL_LEVEL session (S3 of its critique): by any code, no store to the settings /
    # calibration RAM and no flash operation from the lock to the release and the rebuild after it
    cal_ram, ops0 = [], len(rig.m.flash_ops())
    h = rig.m.uc.hook_add(UC_HOOK_MEM_WRITE, lambda uc, a, ad, s, v, u: cal_ram.append((uc.reg_read(UC_ARM_REG_PC), ad)),
                          begin=0x2000057C, end=0x2000118F)
    for name, p in (('OCAL_LOCK', lower_cell(rig)), ('OCAL_LEVEL', struct.pack('<f', 1.5)), ('OCAL_RAW', b''),
                    ('OCAL_LEVEL', struct.pack('<f', 0.3)), ('OCAL_LEVEL', struct.pack('<f', 0.0)),
                    ('OCAL_LEVEL', struct.pack('<f', 2.0)), ('OCAL_LOCK', b'\xff\xff\xff')):
        check(rig.ask(name, p)[0] == S_OK, '%s %r' % (name, p))
        rig.run(0.3)
    rig.run(1.0)
    rig.m.uc.hook_del(h)
    check(not cal_ram, 'OCAL_LEVEL session: stores to 0x2000057C..0x2000118F: %r'
          % ['0x%08X->0x%08X' % b for b in cal_ram[:6]])
    check(len(rig.m.flash_ops()) == ops0, 'OCAL_LEVEL session: flash operations %r' % rig.m.flash_ops()[ops0:ops0 + 4])
    check(ctl_ocs(rig, 'DUSED') == 0 and ctl_ocs(rig, 'DAMP') == 0, 'after the release: DUSED 0x%X DAMP 0x%X'
          % (ctl_ocs(rig, 'DUSED'), ctl_ocs(rig, 'DAMP')))
    check(not bad, 'ocal.s stores outside OWN_OCAL / the stack: %r' % ['0x%08X->0x%08X/%d' % b for b in bad[:6]])
    check(not stage, 'OWN_STAGE written during the OCAL commands: %r' % stage[:4])
    return True


# ---------------------------------------------------------------- o18 (watchdog)

@case
def o18_watchdog_during_a_commit_with_retry():
    """Watchdog during a commit (o18): a commit of a GAIN + META record (0x40 + 36 + 1996 = 2096 bytes: 2
    pages) whose first body word has a stuck bit (o04), so both attempts erase 2 pages and fail:
    the longest stretch between two IWDG loads overlapping the request .. answer is below 0.67 s
    (the shortest period, LSI 60 kHz), no IWDG reset; status 5."""
    rig = Ctl(source=DutSource('R', 1000.0), patch=ocal_patch()).up()
    rig.m.stuck[OCAL_BASE + 0x40] = 1
    body = meta() + full_gain(2)
    crc = zlib.crc32(body)
    t0 = rig.m.now()
    st = None
    for off in range(0, len(body), 480):
        st, d = rig.ask('OCAL_WRITE', OK2 + struct.pack('<HHI', off, len(body), crc) + body[off:off + 480], timeout=T_COMMIT)
    t1 = rig.m.now()
    gap = stretch_in(rig.m, t0, t1)
    check(st == S_STORAGE and d[0] == FL_VERIFY, 'status %r %r' % (st, d))
    check(gap < PERIOD_MIN and not [e for e in rig.m.iwdg_log if e['kind'] == 'reset'], 'stretch %.3f s' % gap)
    er = [x for x in rig.m.flash_ops() if x[0] == 'erase']
    check(len(er) == 4, '%d erases (2 pages x 2 attempts)' % len(er))
    NOTES.append('o18: longest stretch %.3f s, commit %.3f s' % (gap, t1 - t0))
    return True


# ---------------------------------------------------------------- o19 (retake)

def short_entry(rig, value):
    """The user table's short magnitude of point 0 (100 Hz, level 0) := value (as a new store would)."""
    rig.wr(USR_TAB, struct.pack('<f', value))


@case
def o19_retake_flag():
    """Short / open before or after the gain correction (F20, o19): after a write with GAIN, OF_RETAKE (stored CRC = the current one);
    a new short entry clears it. A write of the same GAIN + CLIP after that retake keeps the active
    record's stored CRC (the old one), so OF_RETAKE stays clear; the same write before a retake keeps
    it set."""
    g = meta() + full_gain(2)
    for retake_first, exp in ((True, 0), (False, OF['RETAKE'])):
        rig = DRig()
        rig.load()
        check(rig.write(g)[0] == S_OK, 'GAIN write')
        check(rig.call('ocal_flags') & OF['RETAKE'], 'OF_RETAKE not set after a GAIN write')
        if retake_first:
            short_entry(rig, 0.25)
            check(not rig.call('ocal_flags') & OF['RETAKE'], 'OF_RETAKE not cleared by a new short')
        check(rig.write(g + clip({(0, 0): (100, 4000)}))[0] == S_OK, 'GAIN + CLIP write')
        check(rig.call('ocal_flags') & OF['RETAKE'] == exp, 'retake_first %r: flags 0x%X' % (retake_first, rig.call('ocal_flags')))
    return True


# ---------------------------------------------------------------- o20 / o24 (refusals)

def open_last_chunk(rig, body):
    """All chunks but the last sent; returns the last chunk's payload."""
    crc = zlib.crc32(body)
    cut = len(body) - 8
    check(rig.handler('h_ocal_write', OK2 + struct.pack('<HHI', 0, len(body), crc) + body[:cut])[0] == S_OK, 'first chunk')
    return OK2 + struct.pack('<HHI', cut, len(body), crc) + body[cut:]


@case
def o20_refused_while_a_calibration_runs():
    """Refusal while a calibration runs (F6 a, o20): the last OCAL_WRITE chunk, OCAL_ROLLBACK and OCAL_LOCK answer
    status 6 while 0x200050E4 != 0, and while the CALIBRATE job is active (CT_J_ACTIVE 1, CT_J_CMD
    0x27) with 0x200050E4 still 0; no flash operation."""
    for setup in ((V_CAL_RUN, 1), (CT_J_ACTIVE, 1)):
        rig = two_records_rig()
        rig.load()
        rig.wr(V_SCREEN, 1)
        last = open_last_chunk(rig, SMALL)
        rig.wr(*setup)
        if setup[0] == CT_J_ACTIVE:
            rig.wr(CT_J_CMD, C_CALIBRATE)
        rig.clear_log()
        r = (rig.handler('h_ocal_write', last), rig.handler('h_ocal_rollback', OK2 + b'\x00'),
             rig.handler('h_ocal_lock', b'\x01\x01\x01'))
        check(all(x == (S_SAFETY, b'') for x in r) and not rig.ops(), '%r: %r' % (setup, r))
    return True


@case
def o24_refused_by_jobs_rewrite_and_power_off():
    """Refusals for another job, a rewrite of copy A, powered-off mode (F6 b, c, o24): a BOOT_BEGIN job active -> 4; SF_REWRITE_A -> 4;
    powered-off mode (CF_OFF) and after the power-off path (CF_OFF_WAIT) -> 3; for the last chunk
    and the rollback; 0 flash operations; the transfer still open at the last chunk's offset."""
    for (addr, val), exp in (((CT_J_ACTIVE, 1), S_BUSY), ((SAVE_FLAGS, SF_REWRITE_A), S_BUSY),
                             ((CT_FLAGS, CF_OFF), S_NOTNOW), ((CT_FLAGS, CF_OFF_WAIT), S_NOTNOW)):
        rig = two_records_rig()
        rig.load()
        last = open_last_chunk(rig, SMALL)
        rig.wr(addr, val)
        if addr == CT_J_ACTIVE:
            rig.wr(CT_J_CMD, C_BOOT_BEGIN)
        rig.clear_log()
        r = (rig.handler('h_ocal_write', last), rig.handler('h_ocal_rollback', OK2 + b'\x01'))
        check(all(x == (exp, b'') for x in r) and not rig.ops(), '0x%08X=%d: %r' % (addr, val, r))
        check(rig.ocs('XON') == 1 and rig.ocs('XNEXT') == len(SMALL) - 8, 'transfer not open at its offset')
    return True


# ---------------------------------------------------------------- o21 (slot matrix)

def kinds():
    out = [None]
    for own in (True, False):
        for fmt in (1, 2):
            for rev in (False, True):
                for q in (1, 5, MAXS):
                    out.append((own, fmt, q, rev))
    return out


def slot_img(k, torn=False):
    if k is None:
        return record(BODY_META, 3, bad_crc=True) if torn else b''
    own, fmt, q, rev = k
    return record(BODY_META, q, uid=UID if own else FOREIGN, fmt=fmt, revoked=rev)


@case
def o21_slot_state_matrix():
    """Write target and sequence for every slot state (F18 a, G6, o21): per slot 25 states (no CRC-valid record, and own / foreign x
    format 1 / 2 x sequence 1 / 5 / 0xFFFFFFFE x in force / revoked), 625 pairs; the pairs with an
    empty slot again with that slot torn (a record with a wrong CRC). Expected per pair from the
    slot model (rule G1; model_*): the active slot and OF_NEWER after the load,
    the write target and sequence (or status 3). Checked: load as the model; a META write answers
    status 0 with slot = target and sequence = the model's, or status 3 with no flash operation;
    after every commit the new record is active (P4); the target is never the active slot or the
    newest own in-force record (P1, P2); status 3 exactly in the pairs where the slot that is not
    the target holds an own in-force record with 0xFFFFFFFE (96 pairs)."""
    K = kinds()
    rig = DRig()
    refused = runs = 0
    for torn in (False, True):
        for k0 in K:
            for k1 in K:
                if torn and k0 is not None and k1 is not None:
                    continue
                s = [k0, k1]
                rig.put(0, slot_img(k0, torn))
                rig.put(1, slot_img(k1, torn))
                rig.wr(OWN_OCAL, bytes(OCAL_SIZE))
                rig.load()
                a, newer = model_load(s)
                got_a = rig.ocs('ACT')
                check(got_a == (0xFF if a is None else a) and bool(rig.ocs('FLAGS') & OF['NEWER']) == newer,
                      '%r: active %d newer %d, model %r %r' % (s, got_a, rig.ocs('FLAGS') & 8, a, newer))
                T_ = model_target(s)
                q = model_seq(s, T_)
                own_if = [i for i in (0, 1) if s[i] and s[i][0] and not s[i][3]]
                N = max(own_if, key=lambda i: (s[i][2], -i)) if own_if else None
                check(T_ != a and T_ != N, '%r: model target %d hits the active / newest' % (s, T_))
                rig.clear_log()
                r = rig.write(BODY_META)
                if q is None:
                    refused += not torn
                    o = s[1 - T_]
                    check(o and o[0] and not o[3] and o[2] == MAXS, '%r: refusal outside the G1 case' % s)
                    check(r == (S_NOTNOW, b'') and not rig.ops(), '%r: %r, expected status 3' % (s, r))
                else:
                    check(r == (S_OK, struct.pack('<BBI', 0, T_, q)), '%r: %r, expected slot %d seq %d' % (s, r, T_, q))
                    check(rig.ocs('ACT') == T_, '%r: not active after the commit' % s)
                check_ops_in_area(rig, 'o21')
                runs += 1
    check(refused == 96, '%d status-3 pairs, expected 96' % refused)
    NOTES.append('o21: %d pairs, %d refused' % (runs, refused))
    return True


# ---------------------------------------------------------------- o27 (65 / 66-byte records)

@case
def o27_measure_records_carry_the_ocal_byte():
    """MEASURE record size (F18 e, o27): MEASURE, LCR_SET and the MEASURE_STREAM frames carry MEASURE_SIZE
    bytes (cmd.s, 66 with the integration); INFO's capability word has CAP_OCAL. Noise 1 lsb: windows
    with equal bits are one result (ctl.s .Ld_meas), so a noiseless source streams no frame in mode 0."""
    rig = Ctl(source=DutSource('R', 1000.0, noise_lsb=1.0), patch=ocal_patch()).up()
    rig.run(1.5)
    check(u32(rig.ask_ok('INFO'), 1) & CAP_OCAL, 'CAP_OCAL not set')
    check(len(rig.ask_ok('MEASURE')) == MEASURE_SIZE, 'MEASURE size')
    st, d = rig.ask('LCR_SET', b'\x02\x02')
    check(st == S_OK and len(d) == MEASURE_SIZE, 'LCR_SET answer %d bytes' % len(d))
    check(rig.ask('MEASURE_STREAM', b'\x00\x00')[0] == S_OK, 'MEASURE_STREAM')
    fr = [f for f in rig.drain(3.0) if f['type'] == T.FR_STREAM and f['cmd'] == T.C['MEASURE']]
    check(fr and all(len(f['payload']) == MEASURE_SIZE for f in fr), 'stream frames %r' % [len(f['payload']) for f in fr])
    rig.ask('MEASURE_STREAM', b'\xff\xff')
    return True


# ---------------------------------------------------------------- o30 / o31 (event OCAL_CHANGED)

E_OCAL = _equ('E_OCAL', INC)                    # own.inc 509: 0x98


def ocal_events(rig, seconds=0.3):
    """OCAL_CHANGED payloads among the frames read while waiting for answers (UsbHost.frames) and in
    the next seconds; the frames read so far are dropped afterwards."""
    fr = list(rig.host.frames) + rig.drain(seconds)
    del rig.host.frames[:]
    return [f['payload'] for f in fr if f['type'] == T.FR_EVENT and f['cmd'] == E_OCAL]


def ref_event(rig):
    """The OCAL_CHANGED payload PROTOCOL.md 793 / 16.2 defines, computed in Python from the area's flash
    bytes (the load rules: ref_eval / ref_active): active slot u8 (0xFF none), its sequence u32 (0 with
    none: ocal_load stores 0, ocal.s 647), flags u32 = bit 0 a record active, bit 1 / 2 slot 0 / 1
    CRC-valid, bit 3 a newer own record of another format, bit 4 a CRC-valid record of another UID.
    Bits 5..9 are 0 in the cases using it: every body passes the section walk (SMALL / BODY_META), no
    GAIN (OF_RETAKE needs one, ocal_retake 1107..1127), no OCAL_LOCK, no trace armed, and the transfer
    is closed before the event (ocal_commit 2141..2150)."""
    s0, s1 = rig.m.get(OCAL_BASE, OCAL_SLOT), rig.m.get(OCAL_BASE + OCAL_SLOT, OCAL_SLOT)
    ev = (ref_eval(s0), ref_eval(s1))
    a, newer = ref_active(s0, s1)
    fl = ((OF['ACTIVE'] if a is not None else 0) | (OF['V0'] if ev[0] else 0) | (OF['V1'] if ev[1] else 0)
          | (OF['NEWER'] if newer else 0) | (OF['UID'] if any(e and not e['own'] for e in ev) else 0))
    return struct.pack('<BII', 0xFF if a is None else a, 0 if a is None else ev[a]['seq'], fl)


def usb_write(rig, body, crc=None):
    """OCAL_WRITE over USB in chunks of 480; (status, data) of the first refused or the last chunk."""
    crc = zlib.crc32(body) if crc is None else crc
    r = None
    for off in range(0, len(body), 480):
        r = rig.ask('OCAL_WRITE', OK2 + struct.pack('<HHI', off, len(body), crc) + body[off:off + 480],
                    timeout=T_COMMIT)
        if r[0] != S_OK or off + 480 >= len(body):
            return r
        check(r[1] == struct.pack('<H', off + 480), 'next offset %r' % r[1])
    return r


def info_event_fields(rig):
    """(active slot, sequence, flags) of OCAL_INFO (PROTOCOL.md 16.2: flags u32 at 0, slot u8 at 4,
    active sequence u32 at 8), packed like the event payload."""
    d = rig.ask_ok('OCAL_INFO', size=64)
    return struct.pack('<BII', d[4], u32(d, 8), u32(d, 0))


@case
def o30_ocal_changed_after_write_and_rollback():
    """Event 0x98 OCAL_CHANGED (PROTOCOL.md 793, FEATURES.md; ocal.s ocal_event 2029..2044: ev_send of 9
    bytes, slot u8, sequence u32, flags u32 from ocal_flags), sent only while DTR is set (ctl.s
    ev_send); the Ctl rig sets DTR at enumeration (UsbHost.enumerate dtr=True). Input: the area erased
    (ocal_patch()), a 1 kohm source. Steps and expected (target and sequence from the slot model of
    the write rules, model_target / model_seq; every payload also equal to ref_event of the flash after the
    step and to the fields of OCAL_INFO read right after it):
    1. after the start: no 0x98 frame ("not at the start", PROTOCOL.md 793), OCAL_INFO slot 0xFF flags 0;
    2. OCAL_WRITE of SMALL: answer (0, result 0, slot 0, sequence 1); one event 00 | 1 | 0x03
       (ocal_commit .Lcm_done 2141..2150 calls ocal_event after ocal_load and the transfer close);
    3. OCAL_WRITE of BODY_META: answer slot 1, sequence 2; one event 01 | 2 | 0x07;
    4. OCAL_ROLLBACK mode 0 (revokes slot 1, ocal.s 2427..2515): answer status 0, data = slot 0,
       sequence 1, flags 0x07 (the revoked record stays CRC-valid: the revoke word 0x38 is outside the
       CRC); one event with exactly the answer's 9 bytes (.Lrb_done 2499..2515);
    5. OCAL_ROLLBACK mode 0 again (revokes slot 0): answer and one event FF | 0 | 0x06;
    6. OCAL_ROLLBACK mode 0 with no active record: status 3, no data, no event (.Lrb_none 2517 skips
       ocal_event);
    7. a refused write, transfer CRC wrong: status 7 (h_ocal_write .Lwt_crc, 2406), no event;
    8. a refused write, value rule: SETTLE kind 1 fi 1 = 0 ms (ocal.s .Lvs_settle 906..911: 0 is
       rejected; index 6 kind + fi = 7, 815): status 2 with data 03 0700, no event;
    9. the area unchanged by 6..8, then a good write of SMALL: both records revoked, so the target is
       the lower sequence, slot 0, sequence 3 (ocal_target 411..455 (c), ocal_nextseq 466); one event
       00 | 3 | 0x07 (events still sent after the refusals)."""
    rig = Ctl(source=DutSource('R', 1000.0), patch=ocal_patch()).up()
    check(not ocal_events(rig), 'OCAL_CHANGED at the start')
    check(info_event_fields(rig) == struct.pack('<BII', 0xFF, 0, 0), 'OCAL_INFO at the start')
    slots = [None, None]
    for n, body in enumerate((SMALL, BODY_META)):
        t = model_target(slots)
        q = model_seq(slots, t)
        check((t, q) == ((0, 1), (1, 2))[n], 'model: write %d target %d sequence %r' % (n, t, q))
        r = usb_write(rig, body)
        check(r == (S_OK, struct.pack('<BBI', 0, t, q)), 'write %d: %r' % (n, r))
        slots[t] = (True, 1, q, False)
        ev = ocal_events(rig)
        exp = struct.pack('<BII', t, q, OF['ACTIVE'] | OF['V0'] | (OF['V1'] if n else 0))
        check(ev == [exp] and exp == ref_event(rig) and exp == info_event_fields(rig),
              'write %d: events %r, expected %s (flash %s)' % (n, [e.hex() for e in ev], exp.hex(), ref_event(rig).hex()))
    for slot, seq, fl in ((0, 1, OF['ACTIVE'] | OF['V0'] | OF['V1']), (0xFF, 0, OF['V0'] | OF['V1'])):
        st, d = rig.ask('OCAL_ROLLBACK', OK2 + b'\x00', timeout=T_COMMIT)
        exp = struct.pack('<BII', slot, seq, fl)
        check(st == S_OK and d == exp, 'rollback to slot 0x%02X: status %d data %s' % (slot, st, d.hex()))
        ev = ocal_events(rig)
        check(ev == [exp] and exp == ref_event(rig) and exp == info_event_fields(rig),
              'rollback to slot 0x%02X: events %r, expected %s' % (slot, [e.hex() for e in ev], exp.hex()))
    area = rig.m.get(OCAL_BASE, OCAL_END - OCAL_BASE)
    r = rig.ask('OCAL_ROLLBACK', OK2 + b'\x00', timeout=T_COMMIT)
    check(r == (S_NOTNOW, b''), 'rollback with none active: %r' % (r,))
    check(not ocal_events(rig), 'OCAL_CHANGED after a refused rollback')
    r = usb_write(rig, SMALL, crc=zlib.crc32(SMALL) ^ 1)
    check(r == (S_XCRC, b''), 'wrong transfer CRC: %r' % (r,))
    check(not ocal_events(rig), 'OCAL_CHANGED after a write refused with status 7')
    r = usb_write(rig, settle({(1, 1): 0}))
    check(r == (S_BAD, struct.pack('<BH', 3, 7)), 'SETTLE 0 ms: %r' % (r,))
    check(not ocal_events(rig), 'OCAL_CHANGED after a write refused with status 2')
    check(rig.m.get(OCAL_BASE, OCAL_END - OCAL_BASE) == area, 'the area changed by a refused command')
    slots = [(True, 1, 1, True), (True, 1, 2, True)]
    t, q = model_target(slots), model_seq(slots, model_target(slots))
    check((t, q) == (0, 3), 'model after both revoked: target %d sequence %r' % (t, q))
    r = usb_write(rig, SMALL)
    check(r == (S_OK, struct.pack('<BBI', 0, 0, 3)), 'write after the refusals: %r' % (r,))
    exp = struct.pack('<BII', 0, 3, OF['ACTIVE'] | OF['V0'] | OF['V1'])
    ev = ocal_events(rig)
    check(ev == [exp] and exp == ref_event(rig) and exp == info_event_fields(rig),
          'write after the refusals: events %r, expected %s' % ([e.hex() for e in ev], exp.hex()))
    return True


def ev_send_calls(rig):
    """Code hook at ctl.s ev_send (r0 = event cmd, r1 = data, r2 = length): the list of (cmd, length,
    data bytes) of every call. A DRig has no USB (ev_send returns at usb_dtr), so the hook sees the
    events the code sends, not frames."""
    from unicorn.arm_const import UC_ARM_REG_R2
    calls = []

    def hit(uc, a, size, user):
        n = uc.reg_read(UC_ARM_REG_R2)
        calls.append((uc.reg_read(UC_ARM_REG_R0), n,
                      bytes(uc.mem_read(uc.reg_read(UC_ARM_REG_R1), n)) if n <= 14 else None))
    a = rig.s['ev_send'] & ~1
    rig.m.uc.hook_add(UC_HOOK_CODE, hit, begin=a, end=a)
    return calls


@case
def o31_no_ocal_changed_from_the_refusals():
    """No OCAL_CHANGED from a write or rollback refused by ocal_busy (ocal.s 1832..1857;
    PROTOCOL.md 16.4: 3 powered-off mode / power-off path, 6 a calibration runs or the CALIBRATE job, 4
    another job or SF_REWRITE_A): h_ocal_write returns at .Lwt_reopen before ocal_commit (2383..2385)
    and h_ocal_rollback at .Lrb_status before ocal_event (2440..2442). Input per refusal, each in its
    own DRig (two_records_rig: slot 0 own seq 1, slot 1 own seq 2 active, both SMALL; the o20 / o24
    setups): V_CAL_RUN 1 -> 6; CT_J_ACTIVE 1 with CT_J_CMD CALIBRATE -> 6; CT_J_ACTIVE 1 with BOOT_BEGIN
    -> 4; SF_REWRITE_A -> 4; CF_OFF -> 3; CF_OFF_WAIT -> 3. Expected: the last chunk and OCAL_ROLLBACK 0
    answer that status with no data and ev_send is not called (hook ev_send_calls). Control in the same
    rig: the setup word(s) set back to the value read before, the same last chunk (the transfer stayed
    open at its offset, 16.4) commits: answer (0, slot 0, sequence 3: the other slot, highest 2 + 1,
    the write rules) and exactly one ev_send call: cmd 0x98, 9 bytes 00 | 3 | 0x07 (= ref_event of the
    flash), so the hook does see the event the refusals did not send."""
    for setup, exp in ((((V_CAL_RUN, 1),), S_SAFETY), (((CT_J_ACTIVE, 1), (CT_J_CMD, C_CALIBRATE)), S_SAFETY),
                       (((CT_J_ACTIVE, 1), (CT_J_CMD, C_BOOT_BEGIN)), S_BUSY), (((SAVE_FLAGS, SF_REWRITE_A),), S_BUSY),
                       (((CT_FLAGS, CF_OFF),), S_NOTNOW), (((CT_FLAGS, CF_OFF_WAIT),), S_NOTNOW)):
        what = ' '.join('0x%08X=%d' % w for w in setup)
        rig = two_records_rig()
        rig.load()
        last = open_last_chunk(rig, SMALL)
        before = [(addr, rig.rd(addr)) for addr, _ in setup]
        for addr, val in setup:
            rig.wr(addr, val)
        calls = ev_send_calls(rig)
        rig.clear_log()
        r = (rig.handler('h_ocal_write', last), rig.handler('h_ocal_rollback', OK2 + b'\x00'))
        check(all(x == (exp, b'') for x in r) and not rig.ops(), '%s: %r, %d flash operations' % (what, r, len(rig.ops())))
        check(not calls, '%s: ev_send called %r' % (what, calls))
        for addr, val in before:
            rig.wr(addr, val)
        r = rig.handler('h_ocal_write', last)
        check(r == (S_OK, struct.pack('<BBI', 0, 0, 3)), '%s, control: %r' % (what, r))
        ev = struct.pack('<BII', 0, 3, OF['ACTIVE'] | OF['V0'] | OF['V1'])
        check(calls == [(E_OCAL, 9, ev)] and ev == ref_event(rig), '%s, control: ev_send calls %r, flash %s'
              % (what, calls, ref_event(rig).hex()))
    return True


# ---------------------------------------------------------------- o32..o35 (OCAL_LEVEL, revision 7)
# Specification: OWN_CAL_DESIGN.md revision 7 / 7a and PROTOCOL.md 16.6. The DAC table rule is the
# one of own_dac_setup's header (entry = (short)(sin x 2047.5 x amplitude / divisor + bias x 620 +
# 2047.5), divisor 2.34 below 100 kHz and 2.1 from it, n = 180, 150 at 60 / 120 Hz, 36 from 100 kHz),
# clamped to 0..4095; expected extremes are computed from that rule here (float64, +-2 counts for
# the firmware's float32 sine at the table's grid points).

DAC_TAB = 0x20005120


def dac_table(rig):
    f = rig.rd(V_FREQ)
    n = 36 if f >= 100000 else 150 if f in (60, 120) else 180
    return list(struct.unpack('<%dH' % n, rig.rd(DAC_TAB, 2 * n))), n, (2.1 if f >= 100000 else 2.34)


def dac_expect(rig, amp):
    """(max, min) of the table by the rule, clamped."""
    _, n, div = dac_table(rig)
    bias = u2f(rig.rd(V_BLOCK + 0xBC0))
    v = [math.sin(2 * math.pi * i / n) * 2047.5 * amp / div + bias * 620.0 + 2047.5 for i in range(n)]
    return min(4095, max(0, int(max(v)))), min(4095, max(0, int(min(v))))


def check_table(rig, amp, what):
    t, n, _ = dac_table(rig)
    hi, lo = dac_expect(rig, amp)
    check(abs(max(t) - hi) <= 2 and abs(min(t) - lo) <= 2 and max(t) <= 4095,
          '%s: DAC table %d..%d, expected %d..%d for %.3g V' % (what, min(t), max(t), lo, hi, amp))


def level_rig():
    rig = Ctl(source=DutSource('R', 1000.0), patch=ocal_patch()).up()
    rig.run(1.0)
    rig.lock_cell = lower_cell(rig)        # kept: after a release at a test amplitude the ranging moves
    check(rig.ask('OCAL_LOCK', rig.lock_cell)[0] == S_OK, 'lock')
    rig.run(0.3)
    return rig


@case
def o32_ocal_level_arguments_and_refusals():
    """OCAL_LEVEL arguments and refusals (16.6): without the lock a non-zero value answers 3 and +0.0
    answers 0; locked: 3 or 5 bytes, 0.04, 2.35, NaN, -0.0, -1, +inf answer 2 and OCS_DAMP stays 0;
    0.05 and 2.34 answer 0 with a 64-byte record; with a calibration running (0x200050E4 = 1) a
    non-zero value answers 6."""
    rig = Ctl(source=DutSource('R', 1000.0), patch=ocal_patch()).up()
    rig.run(1.0)
    check(rig.ask('OCAL_LEVEL', struct.pack('<f', 1.0))[0] == S_NOTNOW, 'unlocked 1.0')
    check(rig.ask('OCAL_LEVEL', struct.pack('<f', 0.0))[0] == S_OK, 'unlocked 0.0')
    check(rig.ask('OCAL_LOCK', lower_cell(rig))[0] == S_OK, 'lock')
    for p in (b'\x00\x00\x80', struct.pack('<f', 1.0) + b'\x00', struct.pack('<f', 0.04), struct.pack('<f', 2.35),
              struct.pack('<I', NAN), struct.pack('<I', 0x80000000), struct.pack('<f', -1.0),
              struct.pack('<I', 0x7F800000)):
        st = rig.ask('OCAL_LEVEL', p)[0]
        check(st == S_BAD and ctl_ocs(rig, 'DAMP') == 0, 'payload %s: status %d, DAMP 0x%X' % (p.hex(), st, ctl_ocs(rig, 'DAMP')))
    for v in (0.05, 2.34):
        st, d = rig.ask('OCAL_LEVEL', struct.pack('<f', v))
        check(st == S_OK and len(d) == 64 and ctl_ocs(rig, 'DAMP') == f2u(v), '%g: status %d, %d bytes' % (v, st, len(d)))
    rig.wr(V_CAL_RUN, 1)
    st = rig.ask('OCAL_LEVEL', struct.pack('<f', 1.0))[0]
    rig.wr(V_CAL_RUN, 0)
    check(st == S_SAFETY, 'calibration running: status %d' % st)
    return True


@case
def o33_ocal_level_table_record_and_clamp():
    """OCAL_LEVEL 1.0 locked on 1 kohm, 1 kHz: the DAC table follows the rule for 1.0 V, OCS_DUSED =
    1.0, no clamped entry; a later OCAL_RAW has a window number above the answer's, bytes 60..63 =
    1.0 and flags bit 2 clear. OCAL_LEVEL 2.34: every entry in 0..4095 by the rule. LCR_SET 100 kHz
    while locked at 2.34 (divisor 2.1): the table is rebuilt with 2.34 (OCS_DUSED), entries are
    clamped (OCS_DCLAMP > 0) and the extremes are 4095 and 0."""
    rig = level_rig()
    d = rig.ask_ok('OCAL_LEVEL', struct.pack('<f', 1.0), size=64)
    w0 = u32(d, 0)
    rig.run(1.5)
    check_table(rig, 1.0, '1.0 V')
    check(ctl_ocs(rig, 'DUSED') == f2u(1.0) and ctl_ocs(rig, 'DCLAMP') == 0,
          'DUSED 0x%X DCLAMP %d' % (ctl_ocs(rig, 'DUSED'), ctl_ocs(rig, 'DCLAMP')))
    r = rig.ask_ok('OCAL_RAW', size=64)
    check(u32(r, 0) > w0 and u32(r, 60) == f2u(1.0) and not r[23] & 4,
          'OCAL_RAW window %d (answer %d), pad 0x%X, flags 0x%X' % (u32(r, 0), w0, u32(r, 60), r[23]))
    rig.ask_ok('OCAL_LEVEL', struct.pack('<f', 2.34), size=64)
    rig.run(0.5)
    check_table(rig, 2.34, '2.34 V')
    check(rig.ask('LCR_SET', b'\x02\x04')[0] == S_OK and rig.rd(V_FREQ) == 100000, 'LCR_SET 100 kHz')
    rig.run(0.5)
    t, n, _ = dac_table(rig)
    check(ctl_ocs(rig, 'DUSED') == f2u(2.34) and ctl_ocs(rig, 'DCLAMP') > 0 and max(t) == 4095 and min(t) == 0,
          '100 kHz at 2.34: DUSED 0x%X DCLAMP %d, table %d..%d (n %d)'
          % (ctl_ocs(rig, 'DUSED'), ctl_ocs(rig, 'DCLAMP'), min(t), max(t), n))
    return True


@case
def o34_ocal_level_ends_with_every_release():
    """Every release ends the test amplitude (7a B1 / S1): locked at 1.5 V, then FF FF FF, a physical
    key, KEY, SCREEN 2, DTR clear, 30 s without OCAL_LOCK / OCAL_RAW / OCAL_LEVEL, powered-off mode
    (CF_OFF), OCAL_LEVEL 0: within 0.3 s OCS_DAMP = 0, OCS_DUSED = 0 and the table follows the rule
    for the level float. A calibration start (0x200050E4 = 1): lock and OCS_DAMP 0, the table left
    to the calibration (OCS_DUSED stays 1.5 while it runs); with 0x200050E4 back at 0 the next passes
    rebuild it with the level."""
    def act_off(r):
        r.wr(CT_FLAGS, r.rd(CT_FLAGS) | CF_OFF)
    releases = [('FF FF FF', lambda r: r.ask('OCAL_LOCK', b'\xff\xff\xff')),
                ('physical key', lambda r: r.press(T.KEY_UP)),
                ('KEY', lambda r: r.ask('KEY', b'\x01')),
                ('SCREEN 2', lambda r: r.ask('SCREEN', b'\x02')),
                ('DTR clear', lambda r: (r.host.set_control_line_state(dtr=False), r.run(0.2))),
                ('30 s', lambda r: r.run(31.0)),
                ('powered-off mode', act_off),
                ('OCAL_LEVEL 0', lambda r: r.ask('OCAL_LEVEL', struct.pack('<f', 0.0)))]
    for what, act in releases:
        rig = level_rig()
        rig.ask_ok('OCAL_LEVEL', struct.pack('<f', 1.5), size=64)
        rig.run(0.5)
        check(ctl_ocs(rig, 'DUSED') == f2u(1.5), '%s: DUSED 0x%X before' % (what, ctl_ocs(rig, 'DUSED')))
        check_table(rig, 1.5, '%s, before' % what)
        act(rig)
        rig.run(0.3)
        check(ctl_ocs(rig, 'DAMP') == 0 and ctl_ocs(rig, 'DUSED') == 0,
              '%s: DAMP 0x%X DUSED 0x%X' % (what, ctl_ocs(rig, 'DAMP'), ctl_ocs(rig, 'DUSED')))
        check_table(rig, u2f(rig.rd(V_LEVEL)), '%s, after' % what)
    rig = level_rig()
    rig.ask_ok('OCAL_LEVEL', struct.pack('<f', 1.5), size=64)
    rig.run(0.5)
    rig.wr(V_CAL_RUN, 1)
    rig.run(0.3)
    check(ctl_ocs(rig, 'LOCK') == 0 and ctl_ocs(rig, 'DAMP') == 0 and ctl_ocs(rig, 'DUSED') == f2u(1.5),
          'calibration: LOCK 0x%X DAMP 0x%X DUSED 0x%X' % (ctl_ocs(rig, 'LOCK'), ctl_ocs(rig, 'DAMP'), ctl_ocs(rig, 'DUSED')))
    rig.wr(V_CAL_RUN, 0)
    rig.run(0.3)
    check(ctl_ocs(rig, 'DUSED') == 0, 'after the calibration: DUSED 0x%X' % ctl_ocs(rig, 'DUSED'))
    check_table(rig, u2f(rig.rd(V_LEVEL)), 'after the calibration')
    return True


@case
def o35_ocal_level_does_not_survive_a_relock():
    """No stale test amplitude in a new lock (7a S1): locked at 1.5 V, FF FF FF: OCS_DAMP is 0 in the
    answer's pass (ocal_unlock); a new OCAL_LOCK, then LCR_SET 10 kHz (a rebuild under the new lock):
    OCS_DUSED 0 and the table follows the level."""
    rig = level_rig()
    rig.ask_ok('OCAL_LEVEL', struct.pack('<f', 1.5), size=64)
    rig.run(0.5)
    rig.ask_ok('OCAL_LOCK', b'\xff\xff\xff')
    check(ctl_ocs(rig, 'DAMP') == 0, 'DAMP 0x%X after the release' % ctl_ocs(rig, 'DAMP'))
    rig.ask_ok('OCAL_LOCK', rig.lock_cell)
    check(rig.ask('LCR_SET', b'\x02\x03')[0] == S_OK, 'LCR_SET 10 kHz')
    rig.run(0.5)
    check(ctl_ocs(rig, 'LOCK') != 0 and ctl_ocs(rig, 'DUSED') == 0,
          'relock: LOCK 0x%X DUSED 0x%X' % (ctl_ocs(rig, 'LOCK'), ctl_ocs(rig, 'DUSED')))
    check_table(rig, u2f(rig.rd(V_LEVEL)), 'relock')
    return True


# ================================================================ revision 8: section id 6 OFFS

def fr(x):
    """x rounded to float32 (round to nearest even; NaN and infinities kept; an overflow gives inf, as
    the FPU does in round-to-nearest)."""
    if x != x or x in (math.inf, -math.inf):
        return x
    try:
        return struct.unpack('<f', struct.pack('<f', x))[0]
    except OverflowError:
        return math.copysign(math.inf, x)


NODE_A = (2047.5, 1968.0, 1141.0, 803.0, 620.0) + tuple(620.0 / 2 ** k for k in range(1, 11))   # R8b.2 item 1
OFFS_LEN = 5848                                 # R8b.6 item 1: 64 + 6 x 964
OE = 60                                         # entry: A_lo, A_hi, 14 x (re, im)
E6, E5 = u2f(0x358637BD), u2f(0x3727C5AC)       # 1e-6, 1e-5 as float32 (R8c.6 item 6)
KB = u2f(0x328637BD)                            # 1e-6 / 64 as float32 (R8c.4 item 2)
BLIM = 0.0625                                   # ocal.s ocal_offs: no reference term for b above 1 / 16
CEXP_C = tuple(fr(1.0 / math.factorial(k)) for k in (7, 6, 5, 4, 3, 2))   # R8c.6 item 6: 1 / k!
BIAS05 = 0x3F000000                             # 0.5 V, entry 1 of ctl.s tab_bias (fact 24)
ZETA8 = {cell_bit(c8, c6): 1 / B86[(c8, c6)] for c8 in range(4) for c6 in range(8)}
NU8 = {c: 1 / A5[c] for c in range(8)}
FULL_EXTRA = clip() + settle() + monitor({2: 1e-3}) + bias()    # 68 + 88 + 32 + 8 (R8b.6 item 1's 232 with META)


def gain_fis(fis, masks=None):
    """GAIN calibrating every cell of each fi in fis (zeta = 1 / B86, nu = 1 / A5, the four bits);
    masks {fi: (zm, zp, nm, np)} replaces the bits of a fi."""
    masks = masks or {}
    return gain({fi: gain_entry(*masks.get(fi, (0xFFFFFFFF, 0xFFFFFFFF, 0xFF, 0xFF)), zeta=ZETA8, nu=NU8)
                 for fi in fis})


def node_vals(fi, e, amp):
    """14 stored (re, im) of entry e at fi: a fixed pattern of integers within -amp..amp."""
    return [((((fi * 31 + e * 17 + k * 7) % 41) - 20) * amp // 20, (((fi * 13 + e * 11 + k * 5) % 37) - 18) * amp // 18)
            for k in range(14)]


def offs_block(fi, valid=1, mv=0xFF, mi=0xFF, ext=None, amp=4000, nodes=None, pad=0):
    """One fi of id 6 (R8b.6 item 1): every entry e with its mask bit (e 0..7 V c5 = e, 8..15 I c6 = e - 8)
    gets the extent ext.get(e, (10, 32760)) (the whole node range: 16 A[14] = 9.6875 <= 10, 16 A[0] =
    32760) and the nodes nodes.get(e), else node_vals(fi, e, amp)."""
    ext, nodes = ext or {}, nodes or {}
    ent = {}
    for e in range(16):
        if (mv >> e if e < 8 else mi >> (e - 8)) & 1:
            lo, hi = ext.get(e, (10, 32760))
            ent[e] = (lo, hi, nodes.get(e) or node_vals(fi, e, amp))
    return dict(valid=valid, mv=mv, mi=mi, pad=pad, ent=ent)


def offs_bytes(blocks, A=NODE_A, kg=(15, 2, 0), raw=None):
    """The id-6 body from its byte layout (R8b.6 item 1): K u8, gauge index u8, u16, A[15] f32; per fi
    valid, mV, mI, pad, then 16 entries {A_lo u16, A_hi u16, 14 x (re i16, im i16)}, an entry without
    data 60 zero bytes; raw {(fi, e): 60 bytes} replaces an entry."""
    raw = raw or {}
    b = struct.pack('<BBH', *kg) + struct.pack('<15f', *A)
    for fi in range(6):
        blk = blocks.get(fi, dict(valid=0, mv=0, mi=0, ent={}))
        b += struct.pack('<BBBB', blk['valid'], blk['mv'], blk['mi'], blk.get('pad', 0))
        for e in range(16):
            if (fi, e) in raw:
                b += raw[(fi, e)]
            elif e in blk['ent']:
                lo, hi, nd = blk['ent'][e]
                b += struct.pack('<HH', lo, hi) + b''.join(struct.pack('<hh', x, y) for x, y in nd)
            else:
                b += bytes(OE)
    check(len(b) == OFFS_LEN, 'id-6 body %d bytes' % len(b))
    return b


def offs(blocks, **kw):
    return section(6, offs_bytes(blocks, **kw))


def r8_blocks(fis=range(6), **kw):
    return {fi: offs_block(fi, **kw) for fi in fis}


def r8_body(blocks=None, extra=b''):
    """META, GAIN of every fi, extra (sections 2..5), OFFS (every fi with every table by default)."""
    return meta() + gain_fis(range(6)) + extra + offs(r8_blocks() if blocks is None else blocks)


def c32(z):
    return complex(fr(z.real), fr(z.imag))


def cmul(ar, ai, br, bi):
    """ocal.s's complex product: re = ar br - ai bi, im = ar bi + ai br, each product rounded, then the sum."""
    return fr(fr(ar * br) - fr(ai * bi)), fr(fr(ar * bi) + fr(ai * br))


class OffsModel:
    """ocal_gain for a record with GAIN = gain_fis(range(6)) and id 6 = blocks (offs_block's dicts; {}
    none), in float32 at every operation in the order of the design (R8.5 item 3 with R8b.6 item 3:
    s, the node search, t, d = (1 - t) n_j + t n_j+1; R8c.6 item 6: the series to v^7; R8.5 item 3
    step 7: F = (zeta g_I)(nu g_V); R8c.4 item 2: the reference term), and in float64 (gain64)."""

    def __init__(self, blocks, A=NODE_A):
        self.blocks = blocks
        self.A = [fr(a) for a in A]
        self.osn = [fr(1000.0 / a) for a in self.A]                                # R8b.6 item 2: OCS_OSN
        self.oir = [fr(1.0 / fr(self.osn[k + 1] - self.osn[k])) for k in range(14)]  # OCS_OIR
        self.ofreq = sum(1 << fi for fi, b in blocks.items() if b['valid'] & 1)

    @staticmethod
    def node32(nodes, k):
        """Node k: 0 for the gauge (k 2), else the stored integer (index k for k < 2, k - 1 above) x 1e-6
        (stored index 0..3, nodes 0..4) or 1e-5 (stored 4..13, nodes 5..14)."""
        if k == 2:
            return 0.0, 0.0
        x, y = nodes[k if k < 2 else k - 1]
        sc = E6 if k < 5 else E5
        return fr(x * sc), fr(y * sc)

    def search(self, s):
        """j by four steps 8, 4, 2, 1 on the float bits (positive floats order as integers), checked
        against the definition: the largest k in 0..13 with s_k <= s."""
        sb, ob = f2u(s), [f2u(x) for x in self.osn]
        j = 8 if ob[8] <= sb else 0
        if ob[j + 4] <= sb:
            j += 4
        if j != 12 and ob[j + 2] <= sb:
            j += 2
        if ob[j + 1] <= sb:
            j += 1
        want = max(k for k in range(14) if self.osn[k] <= s)
        check(j == want, 'model search: j %d, largest k with s_k <= s %d (s %r)' % (j, want, s))
        return j

    def dlook32(self, nodes, a):
        s = fr(1000.0 / a)
        j = self.search(s)
        t = fr(fr(s - self.osn[j]) * self.oir[j])
        u = fr(1.0 - t)
        na, nb = self.node32(nodes, j), self.node32(nodes, j + 1)
        return fr(fr(na[0] * u) + fr(nb[0] * t)), fr(fr(na[1] * u) + fr(nb[1] * t))

    @staticmethod
    def cexp32(vr, vi):
        """1 + v + .. + v^7 / 7! by Horner on c_k = 1 / k!: p = c6 + v c7, then p = c_k + v p for k 5..0."""
        c7, c6, c5, c4, c3, c2 = CEXP_C
        pr, pi = fr(c6 + fr(vr * c7)), fr(vi * c7)
        for ck in (c5, c4, c3, c2, 1.0, 1.0):
            qr = fr(fr(vr * pr) - fr(vi * pi))
            pr, pi = fr(ck + qr), fr(fr(vr * pi) + fr(vi * pr))
        return pr, pi

    def covered(self, fi, c5, c6, c8, av, ai, bias_bits):
        """Tests 1..4 of R8.5 item 3 (bias, c8, masks, extents in 1 / 16 count)."""
        blk = self.blocks[fi]
        v = blk['valid']
        if not (bias_bits == 0 or (bias_bits == BIAS05 and v & 2)):
            return False
        if v >> (4 + c8) & 1 or not blk['mv'] >> c5 & 1 or not blk['mi'] >> c6 & 1:
            return False
        ev, ei = blk['ent'][c5], blk['ent'][8 + c6]
        return ev[0] / 16 <= av <= ev[1] / 16 and ei[0] / 16 <= ai <= ei[1] / 16

    def gain32(self, fi, c5, c6, c8, av, ai, sv, si, cls, bias_bits):
        """(OCS_GFL, F re, F im, OCS_MZN, OCS_MNU) of ocal_gain for a cell GAIN calibrates."""
        z, n = c32(ZETA8[cell_bit(c8, c6)]), c32(NU8[c5])
        zr, zi, nr, ni = z.real, z.imag, n.real, n.imag
        mz = fr(math.sqrt(fr(fr(zr * zr) + fr(zi * zi))))
        mn = fr(math.sqrt(fr(fr(nr * nr) + fr(ni * ni))))
        Fr, Fi = cmul(zr, zi, nr, ni)
        if not self.ofreq >> fi & 1:
            return 1, Fr, Fi, mz, mn
        flags = 0x21
        if self.covered(fi, c5, c6, c8, av, ai, bias_bits):
            blk = self.blocks[fi]
            dvr, dvi = self.dlook32(blk['ent'][c5][2], av)
            gvr, gvi = self.cexp32(-dvr, -dvi)
            nr, ni = cmul(nr, ni, gvr, gvi)
            dir_, dii = self.dlook32(blk['ent'][8 + c6][2], ai)
            gir, gii = self.cexp32(dir_, dii)
            zr, zi = cmul(zr, zi, gir, gii)
            mz = fr(math.sqrt(fr(fr(zr * zr) + fr(zi * zi))))
            mn = fr(math.sqrt(fr(fr(nr * nr) + fr(ni * ni))))
            Fr, Fi = cmul(zr, zi, nr, ni)
            flags = 0x11 | (0x80 if blk['valid'] & 4 else 0)     # bit 7: valid bit 2 (R10a.8 f)
        flags |= (cls & 1) << 6
        aref, sig = (ai, si) if cls & 2 else (av, sv)
        s = math.inf if aref == 0 else fr(1000.0 / aref)
        b = fr(fr(fr(sig * s) * s) * KB)
        if b <= BLIM:
            m = fr(1.0 + b) if cls & 2 else fr(1.0 - b)
            Fr, Fi = fr(Fr * m), fr(Fi * m)
        return flags, Fr, Fi, mz, mn

    def d64(self, nodes, a):
        """d in float64: linear in s = 1000 / A between the header's nodes (the stored A), node values
        integer x 1e-6 / 1e-5, node 2 zero."""
        sk = [1000.0 / x for x in self.A]
        s = 1000.0 / a
        j = max(k for k in range(14) if sk[k] <= s)
        t = (s - sk[j]) / (sk[j + 1] - sk[j])

        def nv(k):
            if k == 2:
                return 0j
            x, y = nodes[k if k < 2 else k - 1]
            sc = 1e-6 if k < 5 else 1e-5
            return complex(x * sc, y * sc)
        return (1 - t) * nv(j) + t * nv(j + 1)

    def gain64(self, fi, c5, c6, c8, av, ai, sv, si, cls):
        """F of a covered reading in float64: zeta nu exp(-d_V + d_I) (1 +- b), b = sigma_ref^2 /
        (64 A_ref^2) (no term above 1 / 16)."""
        blk = self.blocks[fi]
        z, n = c32(ZETA8[cell_bit(c8, c6)]), c32(NU8[c5])
        f = z * n * cmath.exp(-self.d64(blk['ent'][c5][2], av) + self.d64(blk['ent'][8 + c6][2], ai))
        aref, sig = (ai, si) if cls & 2 else (av, sv)
        b = sig / (64.0 * aref * aref)
        if b <= BLIM:
            f *= (1 + b) if cls & 2 else (1 - b)
        return f


def gain_call(rig, fi, codes, av, ai, sv=0.0, si=0.0, cls=1, bias=0):
    """ocal_gain for one window (the raw record as ocal_raw leaves it): V_FREQ of fi, V_BIAS = the
    bits bias, codes (c5, c6, c8), the class byte cls (bit 0 class, bit 1 I the reference), A_V, A_I,
    sigma^2 V / I. Returns (r0, OCS_GFL, s0 bits, s1 bits, OCS_MZN bits, OCS_MNU bits)."""
    c5, c6, c8 = codes
    rig.wr(V_FREQ, FREQS[fi])
    rig.wr(V_BIAS, bias)
    raw = OWN_OCAL + OCS['RAW']
    rig.wr(raw + 4, bytes((c5, c6, c8, 0)))
    rig.wr(raw + 22, bytes((cls,)))
    rig.wr(raw + 32, struct.pack('<4f', av, ai, sv, si))
    r = rig.call('ocal_gain')
    uc = rig.m.uc
    return (r, rig.ocs('GFL'), uc.reg_read(UC_ARM_REG_S0) & 0xFFFFFFFF, uc.reg_read(UC_ARM_REG_S1) & 0xFFFFFFFF,
            rig.ocs('MZN'), rig.ocs('MNU'))


def check_gain(rig, model, fi, codes, av, ai, sv=0.0, si=0.0, cls=1, bias=0, what=''):
    """gain_call against model.gain32, bit for bit (flags, F, |zeta..|, |nu..|); the inputs float32."""
    av, ai, sv, si = fr(av), fr(ai), fr(sv), fr(si)
    got = gain_call(rig, fi, codes, av, ai, sv, si, cls, bias)
    fl, Fr, Fi, mz, mn = model.gain32(fi, *codes, av, ai, sv, si, cls, bias)
    want = (1, fl, f2u(Fr), f2u(Fi), f2u(mz), f2u(mn))
    check(got == want, '%s fi %d codes %r A_V %r A_I %r s2 %r / %r class %d bias 0x%X:\n  firmware %s\n  model    %s'
          % (what, fi, codes, av, ai, sv, si, cls, bias, ['0x%X' % x for x in got], ['0x%X' % x for x in want]))
    return got


def need_old():
    old = os.environ.get('OCAL_OLD')
    check(old and os.path.exists(os.path.join(old, 'APP_OWN.bin')) and os.path.exists(os.path.join(old, 'app_own.elf')),
          'OCAL_OLD (the firmware/build/own directory of commit 7dd73bd) not given or without APP_OWN.bin / app_own.elf')
    return old


def staging_watch(rig):
    """UC_HOOK_MEM_WRITE on 0x2001E000..0x2001FFFF: (pc, address, size) of every store."""
    out = []
    rig.m.uc.hook_add(UC_HOOK_MEM_WRITE, lambda uc, acc, ad, s, v, u: out.append((uc.reg_read(UC_ARM_REG_PC), ad, s)),
                      begin=STG, end=0x2001FFFF)
    return out


def writer_ranges():
    """The code that may store into the staging buffer (R8c.3 items 2, 3): h_ocal_write (the chunks)
    and ocal_commit (the record header it stages before the write)."""
    r = func_ranges(nm(OWN_ELF))
    return [r['h_ocal_write'], r['ocal_commit']]


@case
def o50_sizes_walk_and_the_8080_byte_body():
    """Sizes and the walk (R8b.6 items 1, 4; R8.5 item 2; o50): OCAL_WRITE accepts the 8080-byte body of
    ids 0..6 (META 36, GAIN 1996, CLIP 68, SETTLE 88, MONITOR 32, BIAS 8, OFFS 5852): status 0, slot 0
    sequence 1, 4 page erases, every operation in the area, the record length 0x40 + 8080 and its body
    the bytes sent; after the load: present 0x7F, rejected 0, OCS_OFF = slot 0 + 0x40 + 8080 - 5848 (the
    OFFS body, the last section), OCS_OFREQ 0x3F, OCAL_INFO byte 26 0x3F, byte 27 1 (id 1 in use, revision
    10a); OCS_TMAX, OCS_GFREQ, OCS_MFREQ and
    the six pointers of ids 0..5 equal those of the same record without id 6 (the walk's word 6 stays in
    its table). A first chunk with total 0x1FA4 (BODY_MAX + 4): status 2, no data, no transfer open.
    ocal_lens 6 = 5848: an id-6 section of 5844 bytes is a structure fault at the write (section 6,
    index 0xFFFF, no flash operation) and at load its rejected bit 6 with OF_SECT, OCS_OFF 0, GAIN in use
    (byte 26 0, byte 27 1)."""
    body = r8_body(extra=FULL_EXTRA)
    check(len(body) == 8080, 'body %d bytes' % len(body))
    rig = DRig()
    rig.load()
    rig.clear_log()
    r = rig.write(body)
    check(r == (S_OK, struct.pack('<BBI', 0, 0, 1)), 'write of 8080 bytes: %r' % (r,))
    er = [x for x in rig.ops() if x[0] == 'erase']
    check(er == [('erase', OCAL_BASE + k * 0x800) for k in range(4)], 'erases %r' % er)
    check_ops_in_area(rig, 'o50')
    s0 = rig.slot(0)
    check(u32(s0, 8) == 0x40 + 8080 and s0[0x40:0x40 + 8080] == body, 'slot 0: length %d, body equal %r'
          % (u32(s0, 8), s0[0x40:0x40 + 8080] == body))
    i = info(rig)
    check(i['pres'] == 0x7F and i['rej'] == 0 and i['len'] == 0x40 + 8080 and i['pad'] == 0x013F
          and not i['flags'] & OF['SECT'], 'INFO %r' % i)
    check(rig.ocs('OFF') == OCAL_BASE + 0x40 + 8080 - OFFS_LEN and rig.ocs('OFREQ') == 0x3F,
          'OCS_OFF 0x%08X OCS_OFREQ 0x%X' % (rig.ocs('OFF'), rig.ocs('OFREQ')))
    ref = DRig(record(meta() + gain_fis(range(6)) + FULL_EXTRA, 1))
    ref.load()
    for k in ('TMAX', 'GFREQ', 'MFREQ', 'META', 'GAIN', 'CLIP', 'SETTLE', 'MON', 'BIAS'):
        check(rig.ocs(k) == ref.ocs(k), '%s 0x%X, without id 6 0x%X' % (k, rig.ocs(k), ref.ocs(k)))
    r = rig.handler('h_ocal_write', OK2 + struct.pack('<HHI', 0, BODY_MAX + 4, 0) + bytes(480))
    check(r == (S_BAD, b'') and rig.ocs('XON') == 0, 'total 0x1FA4: %r, XON %d' % (r, rig.ocs('XON')))
    bad6 = meta() + gain_fis(range(6)) + section(6, bytes(OFFS_LEN - 4))
    rig.clear_log()
    r = rig.write(bad6)
    check(r == (S_BAD, struct.pack('<BH', 6, 0xFFFF)) and not rig.ops(), 'id 6 of 5844 bytes: %r' % (r,))
    rig2 = DRig(record(bad6, 1))
    rig2.load()
    i = info(rig2)
    check(i['rej'] == 0x40 and i['pres'] == 0x43 and i['flags'] & OF['SECT'] and rig2.ocs('OFF') == 0
          and rig2.ocs('GAIN') != 0 and i['pad'] == 0x0100, 'id 6 of 5844 bytes at load: INFO %r' % i)
    return True


@case
def o51_pair_and_cross_mask_rules():
    """Pair and cross-mask rules (R8.4 item 2, o51): an id 6 without id 1 -> status 2, section 6, index
    0xFFFC; an mV bit c5 whose nu lacks a bit (fi 2, nu magnitude bit 3 clear) and an mI bit c6 no
    c8 has a zeta cell for (fi 4, c6 5 cleared at every c8) -> index 0xFFFB; mI c6 5 with only c8 3
    holding that zeta cell passes (status 0). Each refusal: no flash operation. The same bodies as
    flash records: rejected bit 6, OF_SECT, OCS_OFF 0, OCS_OFREQ 0; with GAIN present (the cross-mask
    records) ocal_gain at fi 2 / fi 4 applies zeta nu alone: flags 1, the model's id-1 result."""
    c6_5 = sum(1 << cell_bit(c8, 5) for c8 in range(4))
    keep3 = sum(1 << cell_bit(c8, 5) for c8 in range(3))
    no_gain = meta() + offs(r8_blocks())
    nu_gap = meta() + gain_fis(range(6), {2: (0xFFFFFFFF, 0xFFFFFFFF, 0xFF & ~(1 << 3), 0xFF)}) + offs(r8_blocks())
    zeta_gap = meta() + gain_fis(range(6), {4: (0xFFFFFFFF & ~c6_5, 0xFFFFFFFF, 0xFF, 0xFF)}) + offs(r8_blocks())
    one_c8 = meta() + gain_fis(range(6), {4: (0xFFFFFFFF & ~keep3, 0xFFFFFFFF & ~keep3, 0xFF, 0xFF)}) + offs(r8_blocks())
    rig = DRig()
    rig.load()
    for body, idx in ((no_gain, 0xFFFC), (nu_gap, 0xFFFB), (zeta_gap, 0xFFFB)):
        rig.clear_log()
        r = rig.write(body)
        check(r == (S_BAD, struct.pack('<BH', 6, idx)) and not rig.ops(), 'index 0x%X: %r' % (idx, r))
    check(rig.write(one_c8)[0] == S_OK, 'mI c6 5 with the zeta cell at c8 3 only refused')
    base = OffsModel({})
    for body, fi in ((no_gain, None), (nu_gap, 2), (zeta_gap, 4)):
        r2 = DRig(record(body, 1))
        r2.load()
        i = info(r2)
        check(i['rej'] & 0x40 and i['flags'] & OF['SECT'] and r2.ocs('OFF') == 0 and r2.ocs('OFREQ') == 0,
              'load of a rule-breaking id 6: INFO %r OFF 0x%X' % (i, r2.ocs('OFF')))
        if fi is not None:
            check(r2.ocs('GAIN') != 0, 'GAIN not in use')
            check_gain(r2, base, fi, (0, 0, 1), 900.0, 1000.0, what='id 1 alone')
    return True


@case
def o52_every_value_rule_of_id_6_once():
    """Value rules of id 6 (R8.4 item 3, R8b.6 item 2, o52): each rule broken once through OCAL_WRITE ->
    status 2, section 6 and its index (header 0xFFFA; 17 fi + 0 the four bytes; 17 fi + 1 + e entry e),
    no flash operation; the same body as a flash record: rejected bit 6, OCS_OFF 0. Header: K 14,
    gauge index 3, the halfword 1, A[2] 1140, A[0] 2048, A[0] NaN, A[6] = A[5], A[14] 0.4, A[0] one ulp
    above A[1] (equal float32 s = 1000 / A). Fi 3: pad 1,
    valid bit 2 without bit 0, valid bit 3, bit 1 without bit 0, an mV / mI bit without bit 0 (index 51);
    valid 5 (bit 2: phase nodes not written, R10a.8 f) with the im nodes of entry 0 not 0 (index 52). Fi 1 V entry c5 2
    (e 2): A_lo = A_hi, A_lo > A_hi, A_lo 9 < 16 A[14], A_hi 32761 > 16 A[0]; I entry c6 5 (e 13): a
    node re 30001, a node im -30001; V entry c5 7 without its mask bit but one byte 1. The edges pass
    (status 0): nodes +30000 / -30000, A_lo 10, A_hi 32760, A[14] 0.5."""
    def blocks_with(fi, **kw):
        b = r8_blocks()
        b[fi] = offs_block(fi, **kw)
        return b
    A = list(NODE_A)

    def a_with(k, v):
        a = list(A)
        a[k] = v
        return a
    nd = node_vals(1, 13, 4000)
    cases = [(dict(blocks=r8_blocks(), kg=(14, 2, 0)), 0xFFFA), (dict(blocks=r8_blocks(), kg=(15, 3, 0)), 0xFFFA),
             (dict(blocks=r8_blocks(), kg=(15, 2, 1)), 0xFFFA), (dict(blocks=r8_blocks(), A=a_with(2, 1140.0)), 0xFFFA),
             (dict(blocks=r8_blocks(), A=a_with(0, 2048.0)), 0xFFFA),
             (dict(blocks=r8_blocks(), A=a_with(0, float('nan'))), 0xFFFA),
             (dict(blocks=r8_blocks(), A=a_with(6, A[5])), 0xFFFA), (dict(blocks=r8_blocks(), A=a_with(14, 0.4)), 0xFFFA),
             # A[0] one ulp above A[1] = 1968.0 (0x44F60001 / 0x44F60000): strictly decreasing, but 1000 / A
             # rounds to one float32 for both, so the s difference ocal_onodes inverts would be 0
             (dict(blocks=r8_blocks(), A=a_with(0, 1968.0001220703125)), 0xFFFA),
             (dict(blocks=blocks_with(3, pad=1)), 51), (dict(blocks=blocks_with(3, valid=4, mv=0, mi=0)), 51),
             (dict(blocks=blocks_with(3, valid=5)), 17 * 3 + 1 + 0),
             (dict(blocks=blocks_with(3, valid=9)), 51), (dict(blocks=blocks_with(3, valid=2, mv=0, mi=0)), 51),
             (dict(blocks=blocks_with(3, valid=0, mv=1, mi=0)), 51), (dict(blocks=blocks_with(3, valid=0, mv=0, mi=1)), 51),
             (dict(blocks=blocks_with(1, ext={2: (1000, 1000)})), 17 + 1 + 2),
             (dict(blocks=blocks_with(1, ext={2: (2000, 1000)})), 17 + 1 + 2),
             (dict(blocks=blocks_with(1, ext={2: (9, 32760)})), 17 + 1 + 2),
             (dict(blocks=blocks_with(1, ext={2: (10, 32761)})), 17 + 1 + 2),
             (dict(blocks=blocks_with(1, nodes={13: [(30001, 0)] + nd[1:]})), 17 + 1 + 13),
             (dict(blocks=blocks_with(1, nodes={13: nd[:5] + [(0, -30001)] + nd[6:]})), 17 + 1 + 13),
             (dict(blocks=blocks_with(1, mv=0x7F), raw={(1, 7): b'\x01' + bytes(OE - 1)}), 17 + 1 + 7)]
    rig = DRig()
    rig.load()
    for kw, idx in cases:
        body = meta() + gain_fis(range(6)) + offs(**kw)
        rig.clear_log()
        r = rig.write(body)
        check(r == (S_BAD, struct.pack('<BH', 6, idx)) and not rig.ops(), 'rule index %d: %r' % (idx, r))
        r2 = DRig(record(body, 1))
        r2.load()
        check(r2.ocs('REJ') & 0x40 and r2.ocs('OFF') == 0, 'index %d at load: REJ 0x%X OFF 0x%X'
              % (idx, r2.ocs('REJ'), r2.ocs('OFF')))
    edge = blocks_with(2, ext={0: (10, 32760)}, nodes={0: [(30000, -30000)] * 14, 8: [(-30000, 30000)] * 14})
    r = rig.write(meta() + gain_fis(range(6)) + offs(edge, A=a_with(14, 0.5)))
    check(r[0] == S_OK, 'the edges refused: %r' % (r,))
    return True


def a_grid():
    """A values for o53: every node A[0..13] (the extent starts at 10 / 16 = 0.625, above A[14]), the
    middle in s of every interval, one float32 step on either side of every interior node, and 0.625."""
    A = [fr(a) for a in NODE_A]
    out = [0.625]
    for k in range(14):
        out.append(A[k])
        out.append(fr(1000.0 / ((1000.0 / A[k] + 1000.0 / A[k + 1]) / 2)))
        if k:
            out += [u2f(f2u(A[k]) + 1), u2f(f2u(A[k]) - 1)]
    return [a for a in out if 0.625 <= a <= 2047.5]


@case
def o53_lookup_bit_exact_against_the_float32_model():
    """The lookup, bit for bit (R8.8 o53 with R8b.6 items 3, 4; R8c.6 item 6): a record with every
    table of every fi (node_vals within +-4000 units: |d| <= 0.004 at nodes 0..4, <= 0.04 below 620);
    for fi 2 with the codes (0, 0, 0), (3, 4, 1), (7, 7, 3) and fi 5 with (5, 2, 2): A_V over a_grid
    (every node, every interval middle, the float32 neighbours of every interior node, 0.625) with
    A_I the grid reversed, and again with A_I the grid shifted by 7; V the reference (class 1) and I
    the reference (class 3) alternately, sigma^2 20 / 30. Each call: OCS_GFL 0x51 (bits 0, 4, 6), s0 / s1,
    OCS_MZN, OCS_MNU equal to OffsModel.gain32 bit for bit, and F within 1e-6 relative of the float64
    zeta nu exp(-d_V + d_I) (1 +- b) (OffsModel.gain64)."""
    blocks = r8_blocks()
    model = OffsModel(blocks)
    rig = DRig(record(r8_body(blocks), 1))
    rig.load()
    check(rig.ocs('OFREQ') == 0x3F, 'OFREQ 0x%X' % rig.ocs('OFREQ'))
    for k in range(15):
        check(rig.rd(OWN_OCAL + OCS['OSN'] + 4 * k) == f2u(model.osn[k]), 'OCS_OSN[%d]' % k)
    for k in range(14):
        check(rig.rd(OWN_OCAL + OCS['OIR'] + 4 * k) == f2u(model.oir[k]), 'OCS_OIR[%d]' % k)
    g = a_grid()
    runs = worst = 0
    for fi, codes in ((2, (0, 0, 0)), (2, (3, 4, 1)), (2, (7, 7, 3)), (5, (5, 2, 2))):
        for shift in (None, 7):
            ai_list = g[::-1] if shift is None else g[shift:] + g[:shift]
            for n, (av, ai) in enumerate(zip(g, ai_list)):
                cls = 1 if n % 2 else 3
                got = check_gain(rig, model, fi, codes, av, ai, 20.0, 30.0, cls, what='o53')
                check(got[1] == 0x51, 'flags 0x%X' % got[1])
                f64 = model.gain64(fi, *codes, fr(av), fr(ai), fr(20.0), fr(30.0), cls)
                f32_ = complex(u2f(got[2]), u2f(got[3]))
                rel = abs(f32_ - f64) / abs(f64)
                worst = max(worst, rel)
                check(rel <= 1e-6, 'F %r against float64 %r: %.3g relative' % (f32_, f64, rel))
                runs += 1
    NOTES.append('o53: %d calls, largest relative difference to float64 %.3g' % (runs, worst))
    return True


@case
def o54_validity_and_the_one_rule():
    """Validity (R8.5 item 3 tests 1..4, R8b.3 item 4, R8b.6 item 4; o54): fi 2 has valid bit 0 only plus c8 1
    excluded (bit 5), mV without c5 5, mI without c6 6, the V entry c5 3 with the extent 3200 / 24000
    (200 .. 1500 counts); fi 3 valid bits 0 and 1 (bias 0.5 V allowed). Expected from the model and the
    rule of R8b.3: flags 0x21 | class bit 6, F = zeta nu (1 +- b) for A_V one 1 / 16 count below A_lo
    (199.9375) and above A_hi (1500.0625), A_V NaN (N = 0), A_V 0 (with V the reference: b infinite, no
    term), c5 5, c6 6, c8 1, bias 0.5 V at fi 2, bias 0.25 V; flags 0x11 | bit 6 at the edges 200.0 and
    1500.0, at fi 2 with bias 0 and at fi 3 with bias 0.5 V; class 0 clears bit 6. ctl.s tab_bias holds
    0.0 and 0.5 (the constants ocal.s compares with)."""
    blocks = r8_blocks()
    blocks[2] = offs_block(2, valid=1 | 1 << (4 + 1), mv=0xFF & ~(1 << 5), mi=0xFF & ~(1 << 6), ext={3: (3200, 24000)})
    blocks[3] = offs_block(3, valid=3)
    model = OffsModel(blocks)
    rig = DRig(record(r8_body(blocks), 1))
    rig.load()
    tb = rig.rd(rig.s['tab_bias'], 8)
    check(struct.unpack('<II', tb) == (0, BIAS05), 'ctl.s tab_bias %s' % tb.hex())
    nan = float('nan')
    runs = [((3, 2, 0), 199.9375, 900.0, 1, 0, 0x21), ((3, 2, 0), 200.0, 900.0, 1, 0, 0x11),
            ((3, 2, 0), 1500.0625, 900.0, 1, 0, 0x21), ((3, 2, 0), 1500.0, 900.0, 1, 0, 0x11),
            ((3, 2, 0), nan, 900.0, 3, 0, 0x21), ((3, 2, 0), 0.0, 900.0, 1, 0, 0x21),
            ((5, 2, 0), 900.0, 900.0, 1, 0, 0x21), ((3, 6, 0), 900.0, 900.0, 1, 0, 0x21),
            ((3, 2, 1), 900.0, 900.0, 1, 0, 0x21), ((3, 2, 0), 900.0, 900.0, 1, BIAS05, 0x21),
            ((3, 2, 0), 900.0, 900.0, 1, 0x3E800000, 0x21), ((3, 2, 2), 900.0, 900.0, 1, 0, 0x11),
            ((3, 2, 2), 900.0, 900.0, 0, 0, 0x11)]
    for codes, av, ai, cls, bias, fl in runs:
        got = check_gain(rig, model, 2, codes, av, ai, 400.0, 500.0, cls, bias, what='o54')
        check(got[1] == fl | (cls & 1) << 6, 'flags 0x%X, expected 0x%X' % (got[1], fl | (cls & 1) << 6))
    for bias, fl in ((BIAS05, 0x11), (0, 0x11), (0x3E800000, 0x21)):
        got = check_gain(rig, model, 3, (3, 2, 0), 900.0, 900.0, 400.0, 500.0, 1, bias, what='o54 fi 3')
        check(got[1] == fl | 0x40, 'fi 3 bias 0x%X: flags 0x%X' % (bias, got[1]))
    return True


@case
def o55_id_1_record_bit_identical_to_7dd73bd():
    """Id-1 record (R8.4 item 5, o55): with a record of META and GAIN only, ocal_gain of our build and of
    the 7dd73bd build (OCAL_OLD) give the same r0, OCS_GFL, s0 / s1, OCS_MZN and OCS_MNU bits for every
    fi and the codes (0, 0, 0), (3, 4, 1), (7, 7, 3), class bytes 0 .. 3, sigma^2 large and small; our
    OCS_GFL has bits 4..6 clear."""
    old = need_old()
    body = meta() + gain_fis(range(6))
    rigs = [DRig(record(body, 1)), DRig(record(body, 1), image=old)]
    for r in rigs:
        r.load()
    n = 0
    for fi in range(6):
        for codes in ((0, 0, 0), (3, 4, 1), (7, 7, 3)):
            for cls in range(4):
                for sv, si in ((20.0, 30.0), (1e6, 1e7)):
                    a, b = (gain_call(r, fi, codes, 900.0, 1100.0, sv, si, cls) for r in rigs)
                    check(a == b and not a[1] & 0x70, 'fi %d codes %r class %d: ours %r, 7dd73bd %r' % (fi, codes, cls, a, b))
                    n += 1
    NOTES.append('o55: %d calls equal' % n)
    return True


@case
def o56_r8_record_under_the_7dd73bd_build():
    """Downgrade (R8.4 item 5, R8b.6 item 2, o56): an R8 record (META, GAIN of every fi, OFFS) in slot 0
    under the 7dd73bd build (OCAL_OLD): the load returns, the record is active, present 0x43, rejected 0,
    OF_SECT clear, gain frequencies 0x3F; ocal_gain returns at every fi with flags 1 and F = zeta nu
    (OffsModel without id 6) bit for bit."""
    old = need_old()
    rig = DRig(record(r8_body(), 1), image=old)
    rig.load()
    i = info(rig)
    check(i['slot'] == 0 and i['pres'] == 0x43 and i['rej'] == 0 and not i['flags'] & OF['SECT'] and i['gfreq'] == 0x3F,
          '7dd73bd INFO %r' % i)
    base = OffsModel({})
    for fi in range(6):
        for codes in ((0, 0, 0), (3, 4, 1), (7, 7, 3)):
            check_gain(rig, base, fi, codes, 900.0, 1100.0, 20.0, 30.0, 1, what='7dd73bd')
    return True


@case
def o57_info_byte_26_capability_monitor_and_byte_65():
    """OCAL_INFO byte 26, MONITOR values, MEASURE byte 65, capability (R8.5 item 4, o57): an id 6 with valid
    bit 0 at fi 0, 2 and 5 only (fi 1, 3, 4 valid 0, no tables): OCAL_INFO byte 26 0x25, byte 27 1 (the gain
    format, id 1; revision 10a). After a
    covered reading at fi 2, ocal_mon_get gives s2 = OCS_MNU = |nu g_V| and s3 = OCS_MZN = |zeta g_I| (the
    model's float32 bits) and r3 bit 0; ocal_meas_flags has bits 4 and 6 (0x51 & 0x73 of OCS_GFL); after an
    uncovered one (c8 excluded is not used here: A_V above the extent) bits 5 and 6, s2 / s3 = |nu| / |zeta|.
    At fi 1 (valid 0) flags 1 only. On the meter (Ctl): INFO's capability word 0x7FEFFFFF, bit 29 set (bit 30
    revision 10a)."""
    blocks = {fi: offs_block(fi) if fi in (0, 2, 5) else dict(valid=0, mv=0, mi=0, ent={}) for fi in range(6)}
    model = OffsModel(blocks)
    rig = DRig(record(r8_body(blocks), 1))
    rig.load()
    st, d = rig.handler('h_ocal_info')
    check(st == S_OK and d[26] == 0x25 and d[27] == 1, 'OCAL_INFO bytes 26, 27: %s' % d[26:28].hex())
    uc = rig.m.uc
    for av, fl in ((900.0, 0x51), (2048.0, 0x61)):
        got = check_gain(rig, model, 2, (3, 4, 1), av, 1100.0, 20.0, 30.0, 1, what='o57')
        check(got[1] == fl, 'flags 0x%X' % got[1])
        rig.call('ocal_mon_get')
        s2, s3 = uc.reg_read(UC_ARM_REG_S2) & 0xFFFFFFFF, uc.reg_read(UC_ARM_REG_S3) & 0xFFFFFFFF
        r3 = uc.reg_read(UC_ARM_REG_R3)
        check(s2 == got[5] and s3 == got[4] and r3 & 1, 'ocal_mon_get s2 0x%X s3 0x%X r3 %d' % (s2, s3, r3))
        mf = rig.call('ocal_meas_flags')
        check(mf & 0x73 == fl & 0x73, 'ocal_meas_flags 0x%X' % mf)
    got = check_gain(rig, model, 1, (3, 4, 1), 900.0, 1100.0, 20.0, 30.0, 1, what='o57 fi 1')
    check(got[1] == 1, 'fi 1 flags 0x%X' % got[1])
    ctl = Ctl(source=DutSource('R', 1000.0), patch=ocal_patch()).up()
    caps = u32(ctl.ask_ok('INFO'), 1)
    check(caps == 0x7FEFFFFF and caps & CAP_OCAL_OFFS == 1 << 29, 'capabilities 0x%X' % caps)
    return True


def _equ_sum(name, *paths):
    """An .equ that is a sum of numbers and names (ctl.inc CT_END = 0xAA0 + BLK_SIZE)."""
    text = ''.join(open(p).read() for p in paths)
    m = re.search(r'^\s*\.equ\s+%s,\s*([^@\n]+)' % name, text, re.M)
    check(m is not None, '%s not defined' % name)
    total = 0
    for t in m.group(1).split('+'):
        t = t.strip()
        total += int(t, 0) if re.fullmatch(r'0x[0-9A-Fa-f]+|\d+', t) else _equ_sum(t, *paths)
    return total


@case
def o58_layout_and_what_a_session_never_touches():
    """Layout (R8b.6 item 2, R8c.3 items 1, 5; o58): own.inc O_OCAL 0x4F00 and OCAL_SIZE 0xCE0 (7dd73bd's
    layout), OCAL_STG 0x2001E000, OCAL_STG_SIZE 0x1FE0 (header 0x40 + BODY_MAX 0x1FA0), the buffer at or
    above OWN_RAM + OWN_RAM_SIZE and ending at or below BOOT_PREV 0x2001FFE8; ctl.inc CT_END <= CTL_SIZE;
    ocal.s's id-6 words end at 0x374 <= OCAL_SIZE. A DRig session (the 8080-byte write, OCAL_INFO,
    OCAL_READ of the whole record, a rollback, a load): no store by any code to 0x2000057C..0x2000118F, every
    flash operation in the OCAL slots, no store at 0x2001FFE0..0x2001FFFF, every store to the staging buffer
    by h_ocal_write or ocal_commit, and the vendor calibration RAM, the settings copies and the record
    pages unchanged."""
    ctl_inc = os.path.join(OWN, 'ctl.inc')
    check(_equ('O_OCAL', INC) == 0x4F00 and OCAL_SIZE == 0xCE0, 'O_OCAL / OCAL_SIZE moved')
    check(STG == 0x2001E000 and STG_SIZE == 0x40 + BODY_MAX, 'OCAL_STG 0x%X size 0x%X' % (STG, STG_SIZE))
    check(STG >= OWN_RAM + _equ('OWN_RAM_SIZE', INC) and STG + STG_SIZE <= BOOT_PREV == 0x2001FFE8,
          'the staging buffer overlaps our RAM or BOOT_PREV')
    check(_equ_sum('CT_END', ctl_inc, INC) <= _equ('CTL_SIZE', INC), 'CT_END above CTL_SIZE')
    check(_equ('OCS_OEND', os.path.join(OWN, 'ocal.s')) == 0x374 <= OCAL_SIZE, 'OCS_OEND')
    rig = DRig()
    rig.load()
    keep = rig.keep()
    cal0 = rig.rd(0x2000057C, 0x1190 - 0x57C)
    cal_st, stg = [], staging_watch(rig)
    rig.m.uc.hook_add(UC_HOOK_MEM_WRITE, lambda uc, acc, ad, s, v, u: cal_st.append((uc.reg_read(UC_ARM_REG_PC), ad)),
                      begin=0x2000057C, end=0x2000118F)
    rig.clear_log()
    check(rig.write(r8_body(extra=FULL_EXTRA))[0] == S_OK, 'write')
    info(rig)
    for off in range(0, 0x40 + 8080, 256):
        check(rig.handler('h_ocal_read', struct.pack('<BHH', 0, off, 256))[0] == S_OK, 'OCAL_READ at %d' % off)
    check(rig.handler('h_ocal_rollback', OK2 + b'\x00')[0] == S_OK, 'rollback')
    rig.load()
    wr = writer_ranges()
    check(not cal_st and rig.rd(0x2000057C, 0x1190 - 0x57C) == cal0, 'stores to the vendor calibration RAM: %r'
          % ['0x%08X->0x%08X' % x for x in cal_st[:4]])
    check_ops_in_area(rig, 'o58')
    check(stg and not [x for x in stg if x[1] + x[2] > STG + STG_SIZE], 'stores at 0x2001FFE0..: %r'
          % [x for x in stg if x[1] + x[2] > STG + STG_SIZE][:4])
    check(not [x for x in stg if not any(lo <= x[0] < hi for lo, hi in wr)], 'staging stores by other code: %r'
          % ['0x%08X->0x%08X' % x[:2] for x in stg if not any(lo <= x[0] < hi for lo, hi in wr)][:4])
    k2 = rig.keep()
    check(k2[0] == keep[0] and k2[1] == keep[1] and k2[2] == keep[2], 'settings copies or record pages changed')
    return True


@case
def o59_instructions_of_ocal_gain_with_id_6():
    """Cost (R8.8 o59, R8b.6 item 3): instructions executed by one ocal_gain call (with its callees) on a
    covered reading of fi 2 with id 6 in use, counted by a code hook over the image: at most 500 (the
    design's bound, R8.8 o59 as raised for R3: about 3.5 us per published window at 144 MHz). The counts of an uncovered (bit 5) and of an id-1-only reading are noted."""
    blocks = r8_blocks()
    model = OffsModel(blocks)
    rig = DRig(record(r8_body(blocks), 1))
    rig.load()
    counts = {}
    for what, av in (('covered', 900.0), ('bit 5', 2048.0)):
        n = [0]
        h = rig.m.uc.hook_add(UC_HOOK_CODE, lambda uc, a, s, u: n.__setitem__(0, n[0] + 1), begin=APP, end=OCAL_BASE - 1)
        got = check_gain(rig, model, 2, (3, 4, 1), av, 1100.0, 20.0, 30.0, 3, what='o59')
        rig.m.uc.hook_del(h)
        counts[what] = (n[0], got[1])
    ref = DRig(record(meta() + gain_fis(range(6)), 1))
    ref.load()
    n = [0]
    h = ref.m.uc.hook_add(UC_HOOK_CODE, lambda uc, a, s, u: n.__setitem__(0, n[0] + 1), begin=APP, end=OCAL_BASE - 1)
    gain_call(ref, 2, (3, 4, 1), 900.0, 1100.0, 20.0, 30.0, 3)
    ref.m.uc.hook_del(h)
    counts['id 1 only'] = (n[0], ref.ocs('GFL'))
    NOTES.append('o59: instructions per ocal_gain call %r' % counts)
    check(counts['covered'][1] == 0x51 and counts['covered'][0] <= 500, 'covered reading: %d instructions (bound 500)'
          % counts['covered'][0])
    return True


@case
def o60_rollback_to_an_id_1_record_and_to_none():
    """Rollback (R8.5 item 2, R8a S13, o60): slot 0 an id-1 record (sequence 1), slot 1 an R8 record
    (sequence 2, active, OCS_OFF set). OCAL_ROLLBACK mode 0: slot 0 active, the words 0x2E0..0x373 those of
    a rig with only the id-1 record: all 0 except OCS_GFMT 1 (OCS_OFF, OCS_OFREQ, OCS_G2, the reserved
    words, OCS_OSN, OCS_OIR 0; revision 10a), OCS_TMAX and OCS_GFREQ as with the id-1
    record alone, and ocal_gain bit-identical to a rig with only that record (o55's quantities, every
    fi); mode 0 again: no record active, the words 0, ocal_gain flags 0."""
    id1 = meta() + gain_fis(range(6))
    rig = DRig(record(id1, 1), record(r8_body(), 2))
    rig.load()
    check(rig.ocs('ACT') == 1 and rig.ocs('OFF') != 0 and rig.ocs('OFREQ') == 0x3F, 'R8 record not in use')
    alone = DRig(record(id1, 1))
    alone.load()

    def words(r):
        return r.rd(OWN_OCAL + OCS['OFF'], OCS['OEND'] - OCS['OFF'])
    check(rig.handler('h_ocal_rollback', OK2 + b'\x00')[0] == S_OK, 'rollback 1')
    want = bytearray(OCS['OEND'] - OCS['OFF'])
    want[OCS['GFMT'] - OCS['OFF']] = 1
    check(rig.ocs('ACT') == 0 and words(rig) == bytes(want) == words(alone), 'after rollback 1: ACT %d, words %s'
          % (rig.ocs('ACT'), words(rig).hex()))
    for k in ('TMAX', 'GFREQ'):
        check(rig.ocs(k) == alone.ocs(k), '%s 0x%X, id-1 record alone 0x%X' % (k, rig.ocs(k), alone.ocs(k)))
    for fi in range(6):
        for codes in ((0, 0, 0), (3, 4, 1), (7, 7, 3)):
            a, b = gain_call(rig, fi, codes, 900.0, 1100.0, 20.0, 30.0, 3), gain_call(alone, fi, codes, 900.0, 1100.0,
                                                                                     20.0, 30.0, 3)
            check(a == b, 'fi %d %r: %r, id-1 record alone %r' % (fi, codes, a, b))
    check(rig.handler('h_ocal_rollback', OK2 + b'\x00')[0] == S_OK, 'rollback 2')
    check(rig.ocs('ACT') == 0xFF and words(rig) == bytes(OCS['OEND'] - OCS['OFF']), 'after rollback 2')
    check(gain_call(rig, 2, (3, 4, 1), 900.0, 1100.0)[:2] == (0, 0), 'gain with no record')
    return True


@case
def o61_short_open_crc_with_id_6():
    """Short / open CRC (R8.5 item 5, o61): after a write of an R8 body OF_RETAKE is set (stored CRC = the
    current one); a new short entry clears it. A write with the same GAIN and OFFS and a CLIP added keeps
    the stored CRC (OF_RETAKE stays clear); one node of OFFS changed: the CRC of now (OF_RETAKE set); after
    another new short, the OFFS removed (GAIN the same): the CRC of now (set again)."""
    rig = DRig()
    rig.load()
    check(rig.write(r8_body())[0] == S_OK, 'R8 write')
    check(rig.call('ocal_flags') & OF['RETAKE'], 'OF_RETAKE not set after the write')
    short_entry(rig, 0.25)
    check(not rig.call('ocal_flags') & OF['RETAKE'], 'OF_RETAKE not cleared by a new short')
    cl = clip({(0, 0): (100, 4000)})
    check(rig.write(meta() + gain_fis(range(6)) + cl + offs(r8_blocks()))[0] == S_OK, 'same GAIN / OFFS + CLIP')
    check(not rig.call('ocal_flags') & OF['RETAKE'], 'the stored CRC was not kept')
    blocks = r8_blocks()
    lo, hi, nd = blocks[2]['ent'][0]
    blocks[2]['ent'][0] = (lo, hi, [(nd[0][0] + 1, nd[0][1])] + nd[1:])
    check(rig.write(meta() + gain_fis(range(6)) + cl + offs(blocks))[0] == S_OK, 'OFFS changed')
    check(rig.call('ocal_flags') & OF['RETAKE'], 'a changed OFFS kept the old CRC')
    short_entry(rig, 0.5)
    check(rig.write(meta() + gain_fis(range(6)) + cl)[0] == S_OK, 'OFFS removed')
    check(rig.call('ocal_flags') & OF['RETAKE'], 'a removed OFFS kept the old CRC')
    return True


@case
def o62_stale_staging_bytes_after_a_reset():
    """Stale staging bytes (R8b.6 items 2, 4; o62): the buffer is not cleared at a start. With an R8 body
    and a header left in it (written into the model's RAM at 0x2001E000; OCS_XON 0 as after own_start):
    a chunk at offset 480 -> status 2; the last chunk alone -> status 2; a transfer of SMALL carrying the
    stale body's CRC -> status 7; no flash operation in any of them; then SMALL with its CRC -> status 0,
    and the active record is SMALL (length 0x40 + 192, body equal)."""
    stale = r8_body()
    rig = DRig()
    rig.load()
    rig.wr(STG, record(stale, 7)[:0x40] + stale)
    check(rig.ocs('XON') == 0, 'XON after the load')
    rig.clear_log()
    crc = zlib.crc32(stale)
    r = rig.handler('h_ocal_write', OK2 + struct.pack('<HHI', 480, len(stale), crc) + stale[480:960])
    check(r == (S_BAD, b''), 'chunk at 480 without chunk 0: %r' % (r,))
    r = rig.handler('h_ocal_write', OK2 + struct.pack('<HHI', len(stale) - 8, len(stale), crc) + stale[-8:])
    check(r == (S_BAD, b''), 'last chunk alone: %r' % (r,))
    r = rig.write(SMALL, crc=crc)
    check(r == (S_XCRC, b'') and not rig.ops(), 'SMALL with the stale CRC: %r, %d operations' % (r, len(rig.ops())))
    check(rig.write(SMALL) == (S_OK, struct.pack('<BBI', 0, 0, 1)), 'SMALL')
    s0 = rig.slot(0)
    check(u32(s0, 8) == 0x40 + len(SMALL) and s0[0x40:0x40 + len(SMALL)] == SMALL and rig.ocs('OFF') == 0,
          'record after the stale bytes: length %d' % u32(s0, 8))
    return True


@case
def o63_reference_term():
    """Reference-channel term (R8c.4 item 2, o63; b = sigma_ref^2 (1000 / A_ref)^2 1e-6 / 64): bit for bit
    against the model with V the reference (class 1) and I the reference (class 3), sigma^2 5e4 / 5e5 (b
    about 1e-3 / 7e-3), on a covered reading (flags 0x51) and an uncovered one (bias 0.25 V, flags 0x61);
    b above 1 / 16 (sigma^2 1e7 on the reference): no term, F equal to the call with sigma^2 0 (b = 0)
    bit for bit; a fi without id 6 (fi 4, valid 0): flags 1 and F equal for every class and sigma^2 (the
    id-1 path is unchanged)."""
    blocks = r8_blocks()
    blocks[4] = dict(valid=0, mv=0, mi=0, ent={})
    model = OffsModel(blocks)
    rig = DRig(record(r8_body(blocks), 1))
    rig.load()
    for bias, fl in ((0, 0x51), (0x3E800000, 0x61)):
        for cls in (1, 3):
            check_gain(rig, model, 2, (3, 4, 1), 900.0, 1100.0, 5e4, 5e5, cls, bias, what='o63')
            big = check_gain(rig, model, 2, (3, 4, 1), 900.0, 1100.0, 1e7, 1e7, cls, bias, what='o63 b > 1/16')
            zero = gain_call(rig, 2, (3, 4, 1), 900.0, 1100.0, 0.0, 0.0, cls, bias)
            check(big[1] == fl and big[2:4] == zero[2:4], 'b > 1/16: %r, sigma^2 0: %r' % (big, zero))
    first = None
    for cls in range(4):
        for sv, si in ((0.0, 0.0), (5e4, 5e5)):
            got = check_gain(rig, model, 4, (3, 4, 1), 900.0, 1100.0, sv, si, cls, what='o63 fi 4')
            first = first or got
            check(got == first and got[1] == 1, 'fi 4 class %d: %r, first %r' % (cls, got, first))
    return True


@case
def o64_staging_write_watch_on_the_meter():
    """Staging write watch (R8c.3 item 4, o64; in this suite; meter_model.py has no such watch yet): Ctl from
    reset (start, 2 s of measurement on a 1 kohm resistor), then OCAL_WRITE of an R8 body over USB, OCAL_INFO,
    OCAL_ROLLBACK 0, 1 s more: every store to the staging buffer 0x2001E000..0x2001FFDF comes from h_ocal_write
    or ocal_commit, at least one store (the write was staged); no function of ocal.s stores at 0x2001FFE0 or
    above (the no-init words there, BOOT_PREV / BOOT_PROG / FAULT_FLAG .. RESULT_WORD, belong to the start
    chain: own_reset and the progress stores write them at every start, own.inc 163-171); OCAL_INFO byte 26
    0x3F after the write."""
    wr = writer_ranges()
    fr = func_ranges(nm(OWN_ELF))
    ocal_fns = [fr[n] for n in fr if n.startswith('ocal_') or n.startswith('h_ocal_')]
    rig = Ctl(source=DutSource('R', 1000.0), patch=ocal_patch())
    allw = staging_watch(rig)
    rig.up()
    rig.run(2.0)
    stg = [x for x in allw if x[1] < STG + STG_SIZE]
    check(not stg, 'staging stores before any OCAL_WRITE: %r' % ['0x%08X->0x%08X' % x[:2] for x in stg[:4]])
    body = r8_body()
    crc = zlib.crc32(body)
    for off in range(0, len(body), 480):
        st, _ = rig.ask('OCAL_WRITE', OK2 + struct.pack('<HHI', off, len(body), crc) + body[off:off + 480], timeout=T_COMMIT)
        check(st == S_OK, 'OCAL_WRITE at %d: %d' % (off, st))
    d = rig.ask_ok('OCAL_INFO', size=64)
    check(d[26] == 0x3F, 'OCAL_INFO byte 26 0x%02X' % d[26])
    check(rig.ask('OCAL_ROLLBACK', OK2 + b'\x00', timeout=T_COMMIT)[0] == S_OK, 'rollback')
    rig.run(1.0)
    stg = [x for x in allw if x[1] < STG + STG_SIZE]
    bad = [x for x in stg if not any(lo <= x[0] < hi for lo, hi in wr) or x[1] + x[2] > STG + STG_SIZE]
    check(stg and not bad, '%d staging stores, outside the rule: %r' % (len(stg), ['0x%08X->0x%08X' % x[:2] for x in bad[:4]]))
    above = [x for x in allw if x[1] >= STG + STG_SIZE and any(lo <= x[0] < hi for lo, hi in ocal_fns)]
    check(not above, 'ocal.s stores at 0x2001FFE0 or above: %r' % ['0x%08X->0x%08X' % x[:2] for x in above[:4]])
    return True


@case
def o65_body_max_edge():
    """BODY_MAX edge (R8c.3 item 2, o65): a write of total BODY_MAX 0x1FA0 (META and an unknown id 7 filling
    it) in chunks of 480: status 0, the highest byte stored is 0x2001FFDF, nothing at 0x2001FFE0..0x2001FFFF,
    the record 0x1FE0 bytes; total BODY_MAX + 4: status 2 and no store to the buffer; a chunk with offset +
    chunk beyond its total: status 2 and no store."""
    body = meta() + section(7, bytes(BODY_MAX - 36 - 4))
    check(len(body) == BODY_MAX, 'body %d' % len(body))
    rig = DRig()
    rig.load()
    stg = staging_watch(rig)
    check(rig.write(body) == (S_OK, struct.pack('<BBI', 0, 0, 1)), 'BODY_MAX write')
    top = max(a + s - 1 for _, a, s in stg)
    check(top == 0x2001FFDF, 'highest staged byte 0x%08X' % top)
    check(u32(rig.slot(0), 8) == 0x1FE0, 'record length %d' % u32(rig.slot(0), 8))
    del stg[:]
    r = rig.handler('h_ocal_write', OK2 + struct.pack('<HHI', 0, BODY_MAX + 4, 0) + bytes(480))
    check(r == (S_BAD, b'') and not stg, 'total BODY_MAX + 4: %r, %d stores' % (r, len(stg)))
    check(rig.handler('h_ocal_write', OK2 + struct.pack('<HHI', 0, 960, 0) + bytes(480))[0] == S_OK, 'chunk 0 of 960')
    del stg[:]
    r = rig.handler('h_ocal_write', OK2 + struct.pack('<HHI', 480, 960, 0) + bytes(484))
    check(r == (S_BAD, b'') and not stg, 'offset + chunk > total: %r, %d stores' % (r, len(stg)))
    return True


@case
def o66_the_7dd73bd_build_refuses_the_large_body():
    """Downgrade write (R8b.6 item 2, R8c.8 o66): the 7dd73bd build (OCAL_OLD) with an id-1 record active:
    the 8080-byte R8 body's first chunk -> status 2 with no data (total above its 0x9C0), no flash
    operation, the active record (slot 0, sequence 1) unchanged."""
    old = need_old()
    rig = DRig(record(meta() + gain_fis(range(6)), 1), image=old)
    rig.load()
    rig.clear_log()
    r = rig.write(r8_body(extra=FULL_EXTRA))
    check(r == (S_BAD, b'') and not rig.ops(), '7dd73bd: %r, %d operations' % (r, len(rig.ops())))
    check(rig.ocs('ACT') == 0 and rig.ocs('ASEQ') == 1, 'active record changed')
    return True


@case
def o67_byte_65_bit_6_class_and_the_class_byte():
    """Byte 65 bit 6 (R8c.6 item 5, o67): the class of the published window, copied by ocal_gain: class 1 ->
    bit 6; a window closing under hold changes the raw record's class byte but runs no ocal_gain (meas.s
    meas_publish), modelled by writing class 0 there: ocal_meas_flags keeps bit 6; the next publish with
    class 0 clears it; class 2 / 3 (I the reference) as class 0 / 1; a fi without id 6 never has it. On
    the meter (Ctl, 1 kohm, 3 s): at every window close the raw record's class byte is MO_CLS | 2 when
    MO_REF is 8 (I), checked at the next close."""
    blocks = r8_blocks()
    blocks[4] = dict(valid=0, mv=0, mi=0, ent={})
    model = OffsModel(blocks)
    rig = DRig(record(r8_body(blocks), 1))
    rig.load()
    check(check_gain(rig, model, 2, (3, 4, 1), 900.0, 1100.0, cls=1)[1] & 0x40, 'class 1: bit 6 clear')
    rig.wr(OWN_OCAL + OCS['RAW'] + 22, bytes((0,)))
    check(rig.call('ocal_meas_flags') & 0x40, 'bit 6 lost across a held close')
    check(not check_gain(rig, model, 2, (3, 4, 1), 900.0, 1100.0, cls=0)[1] & 0x40, 'class 0: bit 6 set')
    check(not rig.call('ocal_meas_flags') & 0x40, 'byte 65 bit 6 after class 0')
    for cls, b6 in ((2, 0), (3, 0x40)):
        check(check_gain(rig, model, 2, (3, 4, 1), 900.0, 1100.0, cls=cls)[1] & 0x40 == b6, 'class %d' % cls)
    check(not check_gain(rig, model, 4, (3, 4, 1), 900.0, 1100.0, cls=1)[1] & 0x40, 'fi without id 6: bit 6')
    ctl = Ctl(source=DutSource('R', 1000.0), patch=ocal_patch())
    seen, bad = [], []

    def at_raw(uc, a, size, user):
        b = bytes(uc.mem_read(OWN_MEAS + 0x30, 0x1C))
        cls, ref = u32(b, 0), u32(b, 0x18)
        if seen:
            got = bytes(uc.mem_read(OWN_OCAL + OCS['RAW'] + 22, 1))[0]
            if got != seen[-1]:
                bad.append((got, seen[-1]))
        seen.append(cls | (2 if ref == 8 else 0))
    a = ctl.s['meas_publish'] & ~1
    ctl.m.uc.hook_add(UC_HOOK_CODE, at_raw, begin=a, end=a)
    ctl.up()
    ctl.run(3.0)
    check(len(seen) >= 3 and not bad, '%d closes, class bytes against MO_CLS / MO_REF: %r' % (len(seen), bad[:4]))
    return True


@case
def o68_node_scales_and_the_v7_series():
    """Node scales and the series (R8c.6 item 6, R8c.8 o68): V entry c5 0 with stored index 4 (node 5, A 310,
    1e-5 units) at re 30000 and stored index 3 (node 4, A 620, 1e-6 units) at re 30000; I entry c6 0 with
    stored index 4 at re -30000, im 30000; every other node 0. A_V 310 -> d_V 0.3, A_V 620 -> d_V 0.03,
    A_I 310 -> d_I -0.3 + 0.3i: F bit for bit against the model, and F within 1e-6 relative of zeta nu
    exp(-d_V + d_I) with the exact exponential. The design's "within 1e-8 of double" cannot hold for a
    float32 result (one float32 rounding is 5.96e-8 relative), so it is checked on the series itself in
    float64: 1 + v + .. + v^7 / 7! within 1e-8 relative of exp(v) at v = +0.3 and -0.3 (R8c.6 item 6's
    real arguments; at the complex -0.3 + 0.3i the truncation |v|^8 / 8! is 2.6e-8, inside the 1e-6
    bound of F only)."""
    z14 = [(0, 0)] * 14
    nv = list(z14)
    nv[4], nv[3] = (30000, 0), (30000, 0)
    ni = list(z14)
    ni[4] = (-30000, 30000)
    blocks = r8_blocks()
    blocks[2] = offs_block(2, mv=1, mi=1, nodes={0: nv, 8: ni})
    model = OffsModel(blocks)
    rig = DRig(record(r8_body(blocks), 1))
    rig.load()
    z, n = c32(ZETA8[cell_bit(0, 0)]), c32(NU8[0])
    for av, ai, dv, di in ((310.0, 1141.0, 0.3, 0j), (620.0, 1141.0, 0.03, 0j), (1141.0, 310.0, 0.0, -0.3 + 0.3j)):
        got = check_gain(rig, model, 2, (0, 0, 0), av, ai, 0.0, 0.0, 1, what='o68')
        f = complex(u2f(got[2]), u2f(got[3]))
        exact = z * n * cmath.exp(-dv + di)
        check(abs(f / exact - 1) <= 1e-6, 'A_V %r A_I %r: F %r, exact %r (%.3g)' % (av, ai, f, exact, abs(f / exact - 1)))
    for v in (0.3, -0.3):
        ser = sum(v ** k / math.factorial(k) for k in range(8))
        check(abs(ser / math.exp(v) - 1) <= 1e-8, 'series at %r: %.3g' % (v, abs(ser / math.exp(v) - 1)))
    return True


# ---------------------------------------------------------------- revision 10a / 10c: id 9 GAIN2

LC = T._HOST                                     # tools/lc1020e.py, loaded by test_own_control
G2LEN, G2BODY = 260, 1560                        # R10c.10: the block of one fi, the body
U4 = u2f(0x368637BD)                             # 4e-6 as float32, the item unit at e 0 (ocal.s F_4EM6)
FULLZ = 0xFFFFFFFF
KI16, KLN3, KARG3 = 32767, 21660, 32724          # R10c.10: |item| limits at e 0..2, |ln| / |arg| at e 3
G2_KEXP, G2_KBH, G2_KBD = 40, 41, 42             # index 82 fi + k: the exponents, the bias head, delta j at 42 + j
OX_BOTH = 0xFFF9                                 # ocal.s: id 9 with id 1 in one body (write)


def g2_cal_items(em, ep):
    """The 40 (ln, arg) items of the gains gain_fis uses (zeta = 1 / B86, nu = 1 / A5) at the exponents:
    round(ln / (4e-6 2^e)); |ln| <= 0.016, |arg| <= 0.026 rad here, inside every limit."""
    out = []
    for z in [ZETA8[k] for k in range(32)] + [NU8[c] for c in range(8)]:
        lz = cmath.log(z)
        out.append((round(lz.real / (4e-6 * 2 ** em)), round(lz.imag / (4e-6 * 2 ** ep))))
    return out


def g2_block(zm=FULLZ, zp=FULLZ, nm=0xFF, np_=0xFF, em=0, ep=0, items=None, bv=0, bnm=0, be=0, pad=0, bzm=0,
             deltas=None):
    """One fi of id 9 as a dict (R10c.10). items None: g2_cal_items(em, ep) with every item whose mask
    bit is clear 0 (ln: magnitude bit, arg: phase bit; zeta k at bit k, nu c5 at bit c5)."""
    if items is None:
        items = []
        for k, (ln, ag) in enumerate(g2_cal_items(em, ep)):
            mm, mp, b = (zm, zp, k) if k < 32 else (nm, np_, k - 32)
            items.append((ln if mm >> b & 1 else 0, ag if mp >> b & 1 else 0))
    return dict(zm=zm, zp=zp, nm=nm, np=np_, em=em, ep=ep, items=list(items), bv=bv, bnm=bnm, be=be, pad=pad,
                bzm=bzm, deltas=list(deltas or [(0, 0)] * 40))


def g2_deltas(fi, bzm, bnm):
    """40 bias deltas (ln, arg) of fi: a fixed pattern over -128..127 where the bias bit is set, 0 elsewhere."""
    return [((fi * 7 + j * 5) % 255 - 127, (fi * 3 + j * 11) % 255 - 128)
            if (bzm >> j if j < 32 else bnm >> (j - 32)) & 1 else (0, 0) for j in range(40)]


def g2_bytes(blocks):
    """The id-9 body from its byte layout (R10c.10): per fi u32 zeta magnitude mask, u32 zeta phase mask,
    u8 nu magnitude mask, u8 nu phase mask, u8 e_mag, u8 e_pha, 40 x (i16 ln, i16 arg) (zeta 8 c8 + c6,
    then nu c5), u8 bias valid, u8 nu bias mask, u8 e, u8 pad, u32 zeta bias mask, 40 x (i8 ln, i8 arg);
    a fi not in blocks all 0."""
    b = b''
    for fi in range(6):
        k = blocks.get(fi)
        if k is None:
            b += bytes(G2LEN)
            continue
        b += struct.pack('<IIBBBB', k['zm'], k['zp'], k['nm'], k['np'], k['em'], k['ep'])
        b += b''.join(struct.pack('<hh', *it) for it in k['items'])
        b += struct.pack('<BBBBI', k['bv'], k['bnm'], k['be'], k['pad'], k['bzm'])
        b += b''.join(struct.pack('<bb', *d) for d in k['deltas'])
    check(len(b) == G2BODY, 'id-9 body %d bytes' % len(b))
    return b


def g2_full(fis=range(6), **kw):
    return {fi: g2_block(**kw) for fi in fis}


def g2sec(blocks):
    return section(9, g2_bytes(blocks))


class G2Model:
    """ocal_gain with id 9 in use (R10a.8 with R10c.10) in float32 in the order of ocal.s: ln zeta =
    (i16 << e_mag) x 4e-6 + j (i16 << e_pha) x 4e-6, ln nu likewise (the shifted integer exact, one
    rounding by the product); without id 6 for fi: |zeta| = Re cexp(Re ln zeta + 0 j), |nu| = Re cexp(Re
    ln nu + 0 j), F = cexp(ln zeta + ln nu) (each sum one rounding), flags 1, no reference term; with id
    6 for fi (OffsModel's tests 1..4, plus at 0.5 V the bias block's valid bit 0, the zeta bias bit 8 c8
    + c6 and the nu bias bit c5): z = ln zeta [+ (i8 << e) x 1e-6] + d_I, n = ln nu [+ delta] - d_V (in that
    order, each one rounding), |zeta| = Re cexp(Re z), |nu| = Re cexp(Re n), F = cexp(z + n), flags 0x11
    (| 0x80 with id-6 valid bit 2); a failing test: the gains alone, flags 0x21; both then the
    reference term of OffsModel and flags bit 6 the class."""

    def __init__(self, blocks, offs_blocks=None):
        self.g = blocks
        self.o = OffsModel(offs_blocks or {})

    def ln32(self, fi, c5, c6, c8):
        b = self.g[fi]
        (zl, za), (nl, na) = b['items'][cell_bit(c8, c6)], b['items'][32 + c5]
        return (fr((zl << b['em']) * U4), fr((za << b['ep']) * U4), fr((nl << b['em']) * U4),
                fr((na << b['ep']) * U4))

    @staticmethod
    def g2only(zr, zi, nr, ni):
        mz = OffsModel.cexp32(zr, 0.0)[0]
        mn = OffsModel.cexp32(nr, 0.0)[0]
        Fr, Fi = OffsModel.cexp32(fr(zr + nr), fr(zi + ni))
        return Fr, Fi, mz, mn

    def gain32(self, fi, c5, c6, c8, av, ai, sv, si, cls, bias_bits):
        zr, zi, nr, ni = self.ln32(fi, c5, c6, c8)
        if not self.o.ofreq >> fi & 1:
            return (1,) + self.g2only(zr, zi, nr, ni)
        b, blk = self.g[fi], self.o.blocks[fi]
        k = cell_bit(c8, c6)
        cov = self.o.covered(fi, c5, c6, c8, av, ai, bias_bits)
        bias = bias_bits == BIAS05
        if cov and bias and not (b['bv'] & 1 and b['bzm'] >> k & 1 and b['bnm'] >> c5 & 1):
            cov = False
        if cov:
            if bias:
                (dzl, dza), (dnl, dna) = b['deltas'][k], b['deltas'][32 + c5]
                zr, zi = fr(zr + fr((dzl << b['be']) * E6)), fr(zi + fr((dza << b['be']) * E6))
                nr, ni = fr(nr + fr((dnl << b['be']) * E6)), fr(ni + fr((dna << b['be']) * E6))
            dvr, dvi = self.o.dlook32(blk['ent'][c5][2], av)
            nr, ni = fr(nr - dvr), fr(ni - dvi)
            dir_, dii = self.o.dlook32(blk['ent'][8 + c6][2], ai)
            zr, zi = fr(zr + dir_), fr(zi + dii)
            mz = OffsModel.cexp32(zr, 0.0)[0]
            mn = OffsModel.cexp32(nr, 0.0)[0]
            Fr, Fi = OffsModel.cexp32(fr(zr + nr), fr(zi + ni))
            flags = 0x11 | (0x80 if blk['valid'] & 4 else 0)
        else:
            Fr, Fi, mz, mn = self.g2only(zr, zi, nr, ni)
            flags = 0x21
        flags |= (cls & 1) << 6
        aref, sig = (ai, si) if cls & 2 else (av, sv)
        s = math.inf if aref == 0 else fr(1000.0 / aref)
        bb = fr(fr(fr(sig * s) * s) * KB)
        if bb <= BLIM:
            m = fr(1.0 + bb) if cls & 2 else fr(1.0 - bb)
            Fr, Fi = fr(Fr * m), fr(Fi * m)
        return flags, Fr, Fi, mz, mn

    def gain64(self, fi, c5, c6, c8, av, ai, sv, si, cls):
        """F of a covered reading without bias in float64: exp(ln zeta + ln nu - d_V + d_I) (1 +- b)."""
        b, blk = self.g[fi], self.o.blocks[fi]
        (zl, za), (nl, na) = b['items'][cell_bit(c8, c6)], b['items'][32 + c5]
        v = complex((zl + nl) * 4e-6 * 2 ** b['em'], (za + na) * 4e-6 * 2 ** b['ep'])
        f = cmath.exp(v - self.o.d64(blk['ent'][c5][2], av) + self.o.d64(blk['ent'][8 + c6][2], ai))
        aref, sig = (ai, si) if cls & 2 else (av, sv)
        bb = sig / (64.0 * aref * aref)
        if bb <= BLIM:
            f *= (1 + bb) if cls & 2 else (1 - bb)
        return f


def need_r8():
    """The build of commit 6098963 (revision 8, the meter's firmware before revision 10a): OCAL_R8=<its
    firmware/build/own directory> with APP_OWN.bin, app_own.elf and APP_OWN.uf2."""
    d = os.environ.get('OCAL_R8')
    check(d and all(os.path.exists(os.path.join(d, f)) for f in ('APP_OWN.bin', 'app_own.elf', 'APP_OWN.uf2')),
          'OCAL_R8 (the firmware/build/own directory of commit 6098963) not given or without APP_OWN.bin / '
          'app_own.elf / APP_OWN.uf2')
    return d


def g2_item(fi, k, ln=None, arg=None, **kw):
    """g2_full with fi = g2_block(**kw) and its item k's ln and / or arg replaced."""
    b = g2_full()
    blk = g2_block(**kw)
    old = blk['items'][k]
    blk['items'][k] = (old[0] if ln is None else ln, old[1] if arg is None else arg)
    b[fi] = blk
    return b


def g2_with(fi, **kw):
    b = g2_full()
    b[fi] = g2_block(**kw)
    return b


@case
def o70_id_9_size_and_every_value_rule_once():
    """Id 9 at the write (R10a.8 with R10c.10, R10c.13 o70): META + id 9 of every fi (1600 bytes) is
    accepted; after the load present 0x201, rejected 0, OCS_GFMT 9, OCS_G2 = slot 0 + 0x40 + 36 + 4,
    OCS_GAIN 0, OCS_GFREQ 0x3F. Refused, each with status 2, section 9 and the index 82 fi + k of ocal.s
    ocal_vs_g2 and no flash operation: e_mag 4, e_pha 4 (k 40); ln -32768 and arg -32768 at e 0 (k = the
    item); ln 21661 at e_mag 3, arg -32725 at e_pha 3; an ln item without its magnitude bit, an arg item
    without its phase bit; the bias head (k 41): valid 3, e 8, pad 1, a nu bias bit without valid bit 0,
    a zeta bias bit without the cell's phase bit, a nu bias bit without nu's magnitude bit; a zeta delta
    and a nu delta without their bias bits (k 42 + j). Id 9 of 1556 bytes: index 0xFFFF. Id 1 with id 9:
    index 0xFFF9. The bias rule: bias valid at fi 4 without id 6, and with an id 6 whose fi 4 lacks
    valid bit 1: index 82 x 4 + 41; with valid bit 1 at fi 4 accepted. The edges are accepted: +-32767 at
    e 0, +-21660 / +-32724 at e 3, deltas -128 / 127 at bias e 7. tools/lc1020e.py gain2_validate gives
    every index above (None for the accepted bodies), gain2_bias_ok the bias rule's fi, and
    gain2_build(gain2_parse(body)) == body."""
    rig = DRig()
    rig.load()
    body = meta() + g2sec(g2_full())
    check(len(body) == 1600, 'body %d bytes' % len(body))
    rig.clear_log()
    r = rig.write(body)
    check(r == (S_OK, struct.pack('<BBI', 0, 0, 1)), 'write of META + id 9: %r' % (r,))
    check_ops_in_area(rig, 'o70')
    i = info(rig)
    check(i['pres'] == 0x01 and i['tail'][0] == 0x02 and i['rej'] == 0 and i['tail'][1] == 0
          and not i['flags'] & OF['SECT'], 'INFO %r' % i)
    check(rig.ocs('GFMT') == 9 and rig.ocs('G2') == OCAL_BASE + 0x40 + 36 + 4 and rig.ocs('GAIN') == 0
          and rig.ocs('GFREQ') == 0x3F, 'GFMT %d G2 0x%X GAIN 0x%X GFREQ 0x%X'
          % (rig.ocs('GFMT'), rig.ocs('G2'), rig.ocs('GAIN'), rig.ocs('GFREQ')))
    g = g2_bytes(g2_full())
    check(LC.gain2_validate(g) is None and LC.gain2_build(LC.gain2_parse(g)) == g, 'host: valid body')
    d = g2_deltas(3, 0, 0)
    d6, d35 = list(d), list(d)
    d6[6], d35[35] = (1, 0), (0, -1)
    cases = [(g2_with(1, em=4), 82 + G2_KEXP), (g2_with(2, ep=4), 164 + G2_KEXP),
             (g2_item(0, 5, ln=-32768), 5), (g2_item(0, 5, arg=-32768), 5),
             (g2_item(3, 33, ln=KLN3 + 1, em=3, ep=3), 246 + 33), (g2_item(4, 7, arg=-KARG3 - 1, em=3, ep=3), 328 + 7),
             (g2_item(5, 10, ln=1, zm=FULLZ & ~(1 << 10)), 410 + 10), (g2_item(0, 39, arg=-1, np_=0x7F), 39),
             (g2_with(1, bv=3), 82 + G2_KBH), (g2_with(1, bv=1, be=8), 82 + G2_KBH), (g2_with(1, pad=1), 82 + G2_KBH),
             (g2_with(1, bnm=1), 82 + G2_KBH), (g2_with(2, bv=1, bzm=1 << 4, zp=FULLZ & ~(1 << 4)), 164 + G2_KBH),
             (g2_with(2, bv=1, bnm=1 << 3, nm=0xF7), 164 + G2_KBH),
             (g2_with(3, bv=1, deltas=d6), 246 + G2_KBD + 6), (g2_with(3, bv=1, deltas=d35), 246 + G2_KBD + 35)]
    for blocks, idx in cases:
        gb = g2_bytes(blocks)
        rig.clear_log()
        r = rig.write(meta() + section(9, gb))
        check(r == (S_BAD, struct.pack('<BH', 9, idx)) and not rig.ops(), 'rule index %d: %r' % (idx, r))
        check(LC.gain2_validate(gb) == idx, 'host gain2_validate %r, firmware %d' % (LC.gain2_validate(gb), idx))
    for bad, idx in ((meta() + section(9, bytes(G2BODY - 4)), 0xFFFF), (meta() + gain_fis(range(6)) + g2sec(g2_full()),
                                                                         OX_BOTH)):
        rig.clear_log()
        r = rig.write(bad)
        check(r == (S_BAD, struct.pack('<BH', 9, idx)) and not rig.ops(), 'index 0x%X: %r' % (idx, r))
    bias4 = g2_with(4, bv=1, be=3, bzm=FULLZ, bnm=0xFF, deltas=g2_deltas(4, FULLZ, 0xFF))
    ob = r8_blocks()
    ob4 = r8_blocks()
    ob4[4] = offs_block(4, valid=3)
    for body, ok in ((meta() + g2sec(bias4), False), (meta() + offs(ob) + g2sec(bias4), False),
                     (meta() + offs(ob4) + g2sec(bias4), True)):
        rig.clear_log()
        r = rig.write(body)
        if ok:
            check(r[0] == S_OK, 'bias at fi 4 with id-6 valid bit 1 refused: %r' % (r,))
        else:
            check(r == (S_BAD, struct.pack('<BH', 9, 82 * 4 + G2_KBH)) and not rig.ops(), 'bias rule: %r' % (r,))
    gb4 = g2_bytes(bias4)
    check(LC.gain2_validate(gb4) is None and LC.gain2_bias_ok(gb4) == 4
          and LC.gain2_bias_ok(gb4, offs_bytes(ob)) == 4 and LC.gain2_bias_ok(gb4, offs_bytes(ob4)) is None,
          'host gain2_bias_ok')
    edge = g2_full()
    edge[0] = g2_block(items=[(KI16 if k % 2 else -KI16, -KI16 if k % 3 else KI16) for k in range(40)])
    edge[3] = g2_block(em=3, ep=3, items=[(KLN3 if k % 2 else -KLN3, -KARG3 if k % 3 else KARG3) for k in range(40)])
    edge[4] = g2_block(bv=1, be=7, bzm=FULLZ, bnm=0xFF, deltas=[(-128, 127) if j % 2 else (127, -128) for j in range(40)])
    ge = g2_bytes(edge)
    rig.clear_log()
    r = rig.write(meta() + offs(ob4) + section(9, ge))
    check(r[0] == S_OK, 'the edges refused: %r' % (r,))
    check(LC.gain2_validate(ge) is None and LC.gain2_build(LC.gain2_parse(ge)) == ge, 'host: the edges')
    return True


@case
def o71_id_9_load_of_every_malformed_body():
    """Id 9 at load (R10a.8 b, e; R10c.13 o71), each body as a CRC-valid flash record: (1) id 1 and id 9:
    neither in use (OCS_GAIN 0, OCS_G2 0, OCS_GFMT 0, OCS_GFREQ 0), rejected 0x202, OF_SECT, ocal_gain r0 0
    and flags 0; (2) the same with id 6, id 1 of 4 bytes (a full id 1, id 6 and id 9 are 9448 bytes,
    above BODY_MAX 8096 and the slot): rejected 0x242, OCS_OFF 0; (3) id 1 of 1988 bytes and id 9:
    both present, so both rejected 0x202; (4) id 9 of 1556 bytes with id 6: present bit 9, rejected
    0x240 (id 6 by the pair rule), GFMT 0, OFF 0, flags 0; (5) id 9 breaking a value rule (an ln item
    without its bit at fi 3) with id 6: rejected 0x240, GFMT 0, flags 0; (6) id 6 whose mV bit 2 at fi
    4 lacks id 9's nu phase bit 2 (cross mask): rejected 0x40, OCS_OFF 0, id 9 in use (GFMT 9), at fi 4
    the cell with c5 2 flags 2, at fi 2 flags 1 and G2Model's gains alone bit for bit; (7) the write's
    bias rule broken (bias valid at fi 2, id-6 fi 2 valid 1): loads (rejected 0, OCS_OFF set) and a
    reading at fi 2 under 0.5 V fails ocal_offs test 1: flags 0x21 | bit 6, the gains alone with the
    reference term (G2Model)."""
    g = g2sec(g2_full())
    o6 = offs(r8_blocks())
    nup = g2_full()
    nup[4] = g2_block(np_=0xFB)
    bias2 = g2_with(2, bv=1, bzm=FULLZ, bnm=0xFF, deltas=g2_deltas(2, FULLZ, 0xFF))
    runs = [(meta() + gain_fis(range(6)) + g, 0x203, 0x202), (meta() + section(1, bytes(4)) + o6 + g, 0x243, 0x242),
            (meta() + section(1, bytes(1988)) + g, 0x203, 0x202), (meta() + o6 + section(9, bytes(G2BODY - 4)), 0x241, 0x240),
            (meta() + o6 + section(9, g2_bytes(g2_item(3, 9, ln=1, zm=FULLZ & ~(1 << 9)))), 0x241, 0x240)]
    for n, (body, pres, rej) in enumerate(runs):
        rig = DRig(record(body, 1))
        rig.load()
        st, d = rig.handler('h_ocal_info')
        p16, r16 = d[20] | d[60] << 8, d[23] | d[61] << 8
        check(p16 == pres and r16 == rej and u32(d, 0) & OF['SECT'], 'run %d: present 0x%X rejected 0x%X flags 0x%X'
              % (n + 1, p16, r16, u32(d, 0)))
        check(rig.ocs('GAIN') == 0 and rig.ocs('G2') == 0 and rig.ocs('GFMT') == 0 and rig.ocs('GFREQ') == 0
              and rig.ocs('OFF') == 0, 'run %d: a gain or id 6 in use' % (n + 1))
        for fi in range(6):
            check(gain_call(rig, fi, (3, 4, 1), 900.0, 1100.0)[:2] == (0, 0), 'run %d fi %d: gain applied' % (n + 1, fi))
    rig = DRig(record(meta() + o6 + g2sec(nup), 1))
    rig.load()
    check(rig.ocs('REJ') == 0x40 and rig.ocs('OFF') == 0 and rig.ocs('GFMT') == 9 and rig.ocs('G2') != 0,
          'cross mask: REJ 0x%X OFF 0x%X GFMT %d' % (rig.ocs('REJ'), rig.ocs('OFF'), rig.ocs('GFMT')))
    check(gain_call(rig, 4, (2, 4, 1), 900.0, 1100.0)[:2] == (0, 2), 'fi 4 c5 2: flags 0x%X' % rig.ocs('GFL'))
    model = G2Model(nup)
    for codes in ((0, 0, 0), (3, 4, 1), (7, 7, 3)):
        got = check_gain(rig, model, 2, codes, 900.0, 1100.0, 20.0, 30.0, 1, what='o71 cross mask')
        check(got[1] == 1, 'flags 0x%X' % got[1])
    ob = r8_blocks()
    rig = DRig(record(meta() + offs(ob) + g2sec(bias2), 1))
    rig.load()
    check(rig.ocs('REJ') == 0 and rig.ocs('OFF') != 0 and rig.ocs('GFMT') == 9, 'bias rule body at load: REJ 0x%X'
          % rig.ocs('REJ'))
    model = G2Model(bias2, ob)
    for bias in (BIAS05, 0):
        got = check_gain(rig, model, 2, (3, 4, 1), 900.0, 1100.0, 20.0, 30.0, 1, bias, what='o71 bias')
        check(got[1] == (0x61 if bias else 0x51), 'bias 0x%X: flags 0x%X' % (bias, got[1]))
    return True


G2_EXP = {0: (0, 0), 1: (1, 0), 2: (0, 2), 3: (2, 1), 4: (3, 3), 5: (1, 1)}     # o72: (e_mag, e_pha) per fi


@case
def o72_id_9_application_bit_exact_without_bias():
    """Application without bias (R10a.8 c, R10c.10; R10c.13 o72): META, id 9 of every fi (the gains of
    gain_fis as items, e_mag / e_pha per fi G2_EXP: 0..3 each), id 6 at fi 0..4 (every table; fi 5
    valid 0). For every fi and the codes (0, 0, 0), (3, 4, 1), (7, 7, 3): A_V over every fourth value of
    a_grid with A_I the grid reversed, class 1 / 3 alternately, sigma^2 20 / 30: OCS_GFL, s0 / s1,
    OCS_MZN, OCS_MNU equal to G2Model bit for bit, flags 0x51 / 0x11 at fi 0..4 and 1 at fi 5; at fi 0..4
    F within 4e-6 relative of the float64 exp(ln zeta + ln nu - d_V + d_I) (1 +- b) (about 30 float32
    roundings of at most 2^-24 each: 1.8e-6). A_V above the extent (2048) at fi 2: flags 0x61, the gains
    alone with the reference term."""
    blocks = {fi: g2_block(em=G2_EXP[fi][0], ep=G2_EXP[fi][1]) for fi in range(6)}
    ob = r8_blocks(range(5))
    model = G2Model(blocks, ob)
    rig = DRig(record(meta() + offs(ob) + g2sec(blocks), 1))
    rig.load()
    check(rig.ocs('GFMT') == 9 and rig.ocs('OFREQ') == 0x1F and rig.ocs('REJ') == 0, 'GFMT %d OFREQ 0x%X REJ 0x%X'
          % (rig.ocs('GFMT'), rig.ocs('OFREQ'), rig.ocs('REJ')))
    grid = a_grid()[::4]
    runs = worst = 0
    for fi in range(6):
        for codes in ((0, 0, 0), (3, 4, 1), (7, 7, 3)):
            for n, (av, ai) in enumerate(zip(grid, grid[::-1])):
                cls = 1 if n % 2 else 3
                got = check_gain(rig, model, fi, codes, av, ai, 20.0, 30.0, cls, what='o72')
                runs += 1
                if fi == 5:
                    check(got[1] == 1, 'fi 5 flags 0x%X' % got[1])
                    continue
                check(got[1] == 0x11 | (cls & 1) << 6, 'flags 0x%X' % got[1])
                f64 = model.gain64(fi, *codes, fr(av), fr(ai), fr(20.0), fr(30.0), cls)
                rel = abs(complex(u2f(got[2]), u2f(got[3])) - f64) / abs(f64)
                worst = max(worst, rel)
                check(rel <= 4e-6, 'fi %d %r: F against float64 %.3g relative' % (fi, codes, rel))
    got = check_gain(rig, model, 2, (3, 4, 1), 2048.0, 1100.0, 20.0, 30.0, 1, what='o72 uncovered')
    check(got[1] == 0x61, 'uncovered flags 0x%X' % got[1])
    NOTES.append('o72: %d calls, largest relative difference to float64 %.3g' % (runs, worst))
    return True


@case
def o73_id_9_bias_deltas_under_0_5_v():
    """Bias (R10a.8 c, R10b.6; R10c.13 o73): id 9 with every gain; fi 2 bias valid, e 2, every zeta bias
    bit except cell (c8 2, c6 4) and every nu bias bit except c5 6, the deltas g2_deltas; id 6 at every
    fi, fi 2 and fi 4 valid 3 (0.5 V allowed), fi 4 without id-9 bias. The body passes OCAL_WRITE. Bit for
    bit against G2Model, three A pairs, class 1 / 3: fi 2 under 0.5 V on (3, 4, 1) and (5, 2, 2) flags
    0x11 with the deltas (F differs from the same reading at 0 V, whose flags are 0x11 too); (2, 4, 2)
    (no zeta bias bit) and (6, 2, 2) (no nu bias bit) flags 0x21; bias 0.25 V flags 0x21; fi 3 (id-6
    valid 1) under 0.5 V flags 0x21, at 0 V 0x11; fi 4 under 0.5 V flags 0x21. The input is checked
    first: the deltas of (3, 4, 1) and (5, 2, 2) are not 0."""
    bzm = FULLZ & ~(1 << cell_bit(2, 4))
    bnm = 0xFF & ~(1 << 6)
    blocks = g2_full()
    blocks[2] = g2_block(em=1, ep=1, bv=1, be=2, bzm=bzm, bnm=bnm, deltas=g2_deltas(2, bzm, bnm))
    ob = r8_blocks()
    ob[2], ob[4] = offs_block(2, valid=3), offs_block(4, valid=3)
    for codes in ((3, 4, 1), (5, 2, 2)):
        dz, dn = blocks[2]['deltas'][cell_bit(codes[2], codes[1])], blocks[2]['deltas'][32 + codes[0]]
        check(dz != (0, 0) and dn != (0, 0), 'input: the deltas of %r are 0 (%r, %r)' % (codes, dz, dn))
    rig = DRig()
    rig.load()
    r = rig.write(meta() + offs(ob) + g2sec(blocks))
    check(r[0] == S_OK, 'the bias body refused: %r' % (r,))
    check(rig.ocs('GFMT') == 9 and rig.ocs('OFREQ') == 0x3F, 'GFMT %d OFREQ 0x%X' % (rig.ocs('GFMT'), rig.ocs('OFREQ')))
    model = G2Model(blocks, ob)
    pairs = ((900.0, 1100.0, 1), (640.0, 1500.0, 3), (1900.0, 300.0, 1))
    runs = [(2, (3, 4, 1), BIAS05, 0x11), (2, (5, 2, 2), BIAS05, 0x11), (2, (3, 4, 1), 0, 0x11), (2, (5, 2, 2), 0, 0x11),
            (2, (2, 4, 2), BIAS05, 0x21), (2, (6, 2, 2), BIAS05, 0x21), (2, (3, 4, 1), 0x3E800000, 0x21),
            (3, (3, 4, 1), BIAS05, 0x21), (3, (3, 4, 1), 0, 0x11), (4, (3, 4, 1), BIAS05, 0x21)]
    seen = {}
    for fi, codes, bias, fl in runs:
        for av, ai, cls in pairs:
            got = check_gain(rig, model, fi, codes, av, ai, 20.0, 30.0, cls, bias, what='o73')
            check(got[1] == fl | (cls & 1) << 6, 'fi %d %r bias 0x%X: flags 0x%X' % (fi, codes, bias, got[1]))
            seen[(fi, codes, bias, av)] = got[2:4]
    for codes in ((3, 4, 1), (5, 2, 2)):
        check(seen[(2, codes, BIAS05, 900.0)] != seen[(2, codes, 0, 900.0)], '%r: the deltas changed nothing' % (codes,))
    n = [0]
    h = rig.m.uc.hook_add(UC_HOOK_CODE, lambda uc, a, s, u: n.__setitem__(0, n[0] + 1), begin=APP, end=OCAL_BASE - 1)
    gain_call(rig, 2, (3, 4, 1), 900.0, 1100.0, 20.0, 30.0, 3, BIAS05)
    rig.m.uc.hook_del(h)
    NOTES.append('o73: instructions of one ocal_gain call, id 9 with id 6 and the bias deltas: %d' % n[0])
    return True


@case
def o74_valid_bit_2_and_measure_bit_7():
    """Id-6 valid bit 2 (R10a.8 f; R10c.13 o74): fi 1 valid 5 (bits 0 and 2) with every im node 0. Under id
    9 and under id 1: a covered reading at fi 1 has flags 0xD1 (bits 0, 4, 6, 7) and the model's F (the
    magnitude part of d), ocal_meas_flags 0xD1 (mask 0xF3); an uncovered one (A_V 2048) 0x61 without bit
    7; fi 0 (valid 1) 0x51. The write: valid 7 with every im 0 accepted; valid 5 with one im node of I
    entry c6 2 not 0: status 2, section 6, index 17 + 1 + 10; valid 4 (without bit 0): index 17; no flash
    operation; tools/lc1020e.py offs_validate gives the same."""
    def no_im(fi, valid, bad=None):
        nodes = {e: [(re, 0) for re, _ in node_vals(fi, e, 4000)] for e in range(16)}
        if bad is not None:
            nodes[bad][3] = (nodes[bad][3][0], 7)
        return offs_block(fi, valid=valid, nodes=nodes)
    ob = r8_blocks()
    ob[1] = no_im(1, 5)
    check(all(im == 0 for e in range(16) for _, im in ob[1]['ent'][e][2]), 'input: an im node of fi 1 is not 0')
    for body, model in ((meta() + offs(ob) + g2sec(g2_full()), G2Model(g2_full(), ob)),
                        (meta() + gain_fis(range(6)) + offs(ob), OffsModel(ob))):
        rig = DRig(record(body, 1))
        rig.load()
        check(rig.ocs('REJ') == 0 and rig.ocs('OFREQ') == 0x3F, 'REJ 0x%X OFREQ 0x%X' % (rig.ocs('REJ'), rig.ocs('OFREQ')))
        for fi, av, fl in ((1, 900.0, 0xD1), (1, 2048.0, 0x61), (0, 900.0, 0x51)):
            got = check_gain(rig, model, fi, (3, 4, 1), av, 1100.0, 20.0, 30.0, 1, what='o74')
            mf = rig.call('ocal_meas_flags')
            check(got[1] == fl and mf & 0xF3 == fl, 'fi %d A_V %r: flags 0x%X, meas flags 0x%X' % (fi, av, got[1], mf))
    rig = DRig()
    rig.load()
    for blk, idx in ((no_im(1, 7), None), (no_im(1, 5, bad=10), 17 + 1 + 10), (dict(valid=4, mv=0, mi=0, ent={}), 17)):
        b6 = dict(ob)
        b6[1] = blk
        body6 = offs_bytes(b6)
        rig.clear_log()
        r = rig.write(meta() + section(6, body6) + g2sec(g2_full()))
        if idx is None:
            check(r[0] == S_OK, 'valid 7 with im 0 refused: %r' % (r,))
        else:
            check(r == (S_BAD, struct.pack('<BH', 6, idx)) and not rig.ops(), 'index %d: %r' % (idx, r))
        check(LC.offs_validate(body6) == idx, 'host offs_validate %r, firmware %r' % (LC.offs_validate(body6), idx))
    return True


class _GuardMeter(LC.Meter):
    """tools/lc1020e.py Meter whose OCAL_INFO / OCAL_READ / OCAL_WRITE / CAL_READ are a DRig's handlers
    (no port): for gain2_guard."""

    def __init__(self, rig):                     # noqa: the port of Meter.__init__ is not opened
        self.rig = rig

    def ocal_info(self):
        st, d = self.rig.handler('h_ocal_info')
        check(st == S_OK, 'OCAL_INFO status %d' % st)
        return LC.OcalInfo.parse(d)

    def ocal_slots(self):
        return self.rig.slot(0) + self.rig.slot(1)

    def ocal_write(self, body, chunk=500):
        st, d = self.rig.write(body)
        check(st == S_OK, 'OCAL_WRITE status %d %r' % (st, d))
        return struct.unpack_from('<BBI', d, 0)

    def read_copy(self, copy):
        return self.rig.m.get((SET_A, SET_B)[copy], 0x1000)


@case
def o75_r8_build_with_an_id_9_record_and_the_update_rule():
    """Downgrade (R10a.8 g; R10c.13 o75), with the 6098963 build (OCAL_R8): a record of META, id 6 and id 9
    (ids ascending) under that build loads (active), present 0x41 (its walk sets bits for ids below 8
    only), rejected 0x40 (id 6 by the pair rule), OCS_GAIN 0, OCS_OFF 0, and ocal_gain gives r0 0 and flags 0 at every fi
    (readings without the area). CAPS_ALL of ctl.inc is 0x7FEFFFFF (bit 30); tools/lc1020e.py image_caps
    reads 0x7FEFFFFF from our APP_OWN.uf2 and 0x3FEFFFFF from 6098963's. gain2_guard on a DRig of our build
    with an id-9 record: our image passes without a flash operation; 6098963's image is refused (MeterError)
    without --downgrade and with a downgrade body holding id 9, no flash operation; with an id-1 body it
    writes the backups (both settings copies, both slots, as they were) next to the body, then the body
    (slot 1 active, GFMT 1, present bit 9 clear) and returns; again afterwards it passes without a write."""
    import tempfile
    import types
    r8 = need_r8()
    body = meta() + offs(r8_blocks()) + g2sec(g2_full())
    old = DRig(record(body, 1), image=r8)
    old.load()
    i = info(old)
    check(i['slot'] == 0 and i['pres'] == 0x41 and i['rej'] == 0x40 and old.ocs('GAIN') == 0 and old.ocs('OFF') == 0,
          '6098963 INFO %r' % i)
    for fi in range(6):
        check(gain_call(old, fi, (3, 4, 1), 900.0, 1100.0)[:2] == (0, 0), '6098963 fi %d: gain applied' % fi)
    caps = _equ('CAPS_ALL', os.path.join(OWN, 'ctl.inc'))
    ours = open(os.path.join(REPO, 'firmware', 'build', 'own', 'APP_OWN.uf2'), 'rb').read()
    theirs = open(os.path.join(r8, 'APP_OWN.uf2'), 'rb').read()
    check(caps == 0x7FEFFFFF and LC.image_caps(ours) == caps and LC.image_caps(theirs) == 0x3FEFFFFF,
          'CAPS_ALL 0x%X, image_caps ours %r, 6098963 %r' % (caps, LC.image_caps(ours), LC.image_caps(theirs)))
    rig = DRig(record(meta() + g2sec(g2_full()), 1))
    rig.load()
    gm = _GuardMeter(rig)
    before = types.SimpleNamespace(has=lambda b: caps >> b & 1, uid=UID)
    log = []
    with tempfile.TemporaryDirectory() as tmp:
        p9, p1 = os.path.join(tmp, 'id9.body'), os.path.join(tmp, 'id1.body')
        with open(p9, 'wb') as f:
            f.write(meta() + g2sec(g2_full()))
        with open(p1, 'wb') as f:
            f.write(meta() + gain_fis(range(6)))
        rig.clear_log()
        gm.gain2_guard(ours, before, None, log.append)
        for dg in (None, p9):
            try:
                gm.gain2_guard(theirs, before, dg, log.append)
                check(False, 'the 6098963 image passed with downgrade %r' % dg)
            except LC.MeterError:
                pass
        check(not rig.ops(), 'flash operations before the downgrade body: %r' % rig.ops()[:4])
        slots = gm.ocal_slots()
        sets = rig.m.get(SET_A, 0x1000) + rig.m.get(SET_B, 0x1000)
        gm.gain2_guard(theirs, before, p1, log.append)
        files = sorted(os.listdir(tmp))
        ocal = [f for f in files if f.endswith('.ocal')]
        sett = [f for f in files if f.endswith('.settings')]
        check(len(ocal) == 1 and len(sett) == 1, 'backups %r' % files)
        check(open(os.path.join(tmp, ocal[0]), 'rb').read() == slots
              and open(os.path.join(tmp, sett[0]), 'rb').read() == sets, 'the backups differ from the area / copies')
        check(rig.ocs('ACT') == 1 and rig.ocs('GFMT') == 1 and not rig.ocs('PRES') >> 9 & 1,
              'after the downgrade body: ACT %d GFMT %d PRES 0x%X' % (rig.ocs('ACT'), rig.ocs('GFMT'), rig.ocs('PRES')))
        check_ops_in_area(rig, 'o75')
        rig.clear_log()
        gm.gain2_guard(theirs, before, None, log.append)
        check(not rig.ops(), 'a write after the downgrade')
    return True


@case
def o76_exponents_at_the_limits_and_e_4():
    """Exponents (R10c.10; R10c.13 o76): id 9 at fi 0..3 with (e_mag, e_pha) = (fi, 3 - fi), so 0..3 in each
    component, every item at its limit (+-32767 at e 0..2, +-21660 ln / +-32724 arg at e 3; signs
    alternating); id 6 at fi 0 and 1. Bit for bit against G2Model at fi 0..3 with the codes (0, 0, 0),
    (3, 4, 1), (7, 7, 3), two A pairs: flags 0x51 / 0x11 at fi 0, 1 and 1 at fi 2, 3. The same record with
    e_mag 4 at fi 1: id 9 rejected (OCAL_INFO byte 61 bit 1, OF_SECT), id 6 rejected by the pair rule
    (byte 23 bit 6), OCS_GFMT 0, and ocal_gain r0 0, flags 0 at every fi."""
    def lim(e, ln):
        return (KLN3 if ln else KARG3) if e == 3 else KI16
    blocks = {}
    for fi in range(4):
        em, ep = fi, 3 - fi
        blocks[fi] = g2_block(em=em, ep=ep, items=[(lim(em, 1) * (1 if k % 2 else -1), lim(ep, 0) * (-1 if k % 3 else 1))
                                                   for k in range(40)])
    ob = r8_blocks((0, 1))
    model = G2Model(blocks, ob)
    rig = DRig(record(meta() + offs(ob) + g2sec(blocks), 1))
    rig.load()
    check(rig.ocs('REJ') == 0 and rig.ocs('GFMT') == 9 and rig.ocs('GFREQ') == 0x0F, 'REJ 0x%X GFMT %d GFREQ 0x%X'
          % (rig.ocs('REJ'), rig.ocs('GFMT'), rig.ocs('GFREQ')))
    for fi in range(4):
        for codes in ((0, 0, 0), (3, 4, 1), (7, 7, 3)):
            for av, ai, cls in ((900.0, 1100.0, 1), (1900.0, 300.0, 3)):
                got = check_gain(rig, model, fi, codes, av, ai, 20.0, 30.0, cls, what='o76')
                check(got[1] == (0x11 | (cls & 1) << 6 if fi < 2 else 1), 'fi %d flags 0x%X' % (fi, got[1]))
    blocks[1] = g2_block(em=4, ep=2)
    rig = DRig(record(meta() + offs(ob) + g2sec(blocks), 1))
    rig.load()
    st, d = rig.handler('h_ocal_info')
    check(d[61] == 0x02 and d[23] == 0x40 and u32(d, 0) & OF['SECT'] and d[27] == 0 and rig.ocs('GFMT') == 0,
          'e_mag 4: byte 61 0x%X byte 23 0x%X byte 27 %d' % (d[61], d[23], d[27]))
    for fi in range(6):
        check(gain_call(rig, fi, (3, 4, 1), 900.0, 1100.0)[:2] == (0, 0), 'e_mag 4 fi %d: gain applied' % fi)
    return True


@case
def o77_ocal_info_bytes_27_60_61():
    """OCAL_INFO bytes 27, 60, 61 (R10a.8 d; R10c.12 tools item 1; R10c.13 o77), read by tools/lc1020e.py
    OcalInfo.parse: (a) ids 0, 8 (8 bytes), 9, 12 (4 bytes): byte 27 9, byte 60 0x13 (ids 8, 9, 12), byte 61
    0, present16 0x1301; (b) ids 0, 1, 9: byte 27 0, byte 20 0x03, byte 60 0x02, byte 23 0x02, byte 61 0x02
    (both rejected), present16 0x203, rejected16 0x202; (c) ids 0, 1: byte 27 1, bytes 60, 61 0. In each
    the META time and note parse as written and bytes 62, 63 are 0."""
    runs = [(meta() + section(8, bytes(8)) + g2sec(g2_full()) + section(12, bytes(4)), 9, 0x1301, 0),
            (meta() + gain_fis(range(6)) + g2sec(g2_full()), 0, 0x203, 0x202),
            (meta() + gain_fis(range(6)), 1, 0x03, 0)]
    for body, fmt, pres, rej in runs:
        rig = DRig(record(body, 1))
        rig.load()
        st, d = rig.handler('h_ocal_info')
        oi = LC.OcalInfo.parse(d)
        check(st == S_OK and d[27] == fmt and d[20] | d[60] << 8 == pres and d[23] | d[61] << 8 == rej
              and d[62:64] == b'\0\0', 'bytes 20 %02X 23 %02X 27 %02X 60..63 %s' % (d[20], d[23], d[27], d[60:64].hex()))
        check(oi.gfmt == fmt and oi.present16 == pres and oi.rejected16 == rej and oi.present_hi == d[60]
              and oi.rejected_hi == d[61] and oi.meta_time == 1763769600 and oi.meta_note.rstrip('\0') == 'o-test',
              'OcalInfo %r' % oi)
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
