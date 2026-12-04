@ ocal.s - the own calibration area 0x08062000..0x08065FFF: load, atomic write, rollback, value
@ checks, the gain correction lookup (S4.3), the clip limits (S4.5), the settle times (S4.6),
@ the code lock, the raw window record, the settle trace and the level-monitor values (S4.8),
@ the commands OCAL_INFO .. OCAL_TRACE (0x30..0x36), and OCAL_LEVEL (0x38, revision 7: a DAC
@ test amplitude while the lock holds; ocal_damp_now / ocal_dac_note for meas.s own_dac_setup), and
@ (revision 8, capability bit 29) the amplitude correction of section id 6 OFFS: per frequency and
@ gain code a 15-node table d(A) piecewise linear in s = 1000 / A, applied on top of zeta nu as
@ exp(-d_V(A_V)) exp(+d_I(A_I)), and the reference-channel term of the window estimator; and
@ (revision 10a / 10c, capability bit 30) section id 9 GAIN2: the gains as i16 logarithms with a
@ per-frequency exponent and the 0.5 V bias correction, applied as one complex exponential
@ exp(ln zeta + ln nu + d_I - d_V [+ the bias deltas]) (OWN_CAL_DESIGN.md R10a.8, R10c.10).
@ Part of the FNIRSI LC1020E firmware rewrite (Thumb-2 assembly).
@
@ Revision 3, integrated with these choices: capability bit 26 (CAP_OCAL), the MEASURE flags
@ byte 65, the state of OWN_OCAL 0xA0 bytes (the level-monitor snapshot added after OCS_KIND).
@
@ Flash (never-brick): the area is two slots of 0x2000 bytes (slot 0 0x08062000, slot 1
@ 0x08064000). Every erase and every program goes through save.s flash_erase_page /
@ flash_word, inside save.s gate_ok, which admits [OCAL_BASE, OCAL_END) only while
@ flash_ocal_gate has stored OCAL_BASE in SVO_OCAL. Every function here that opens the gate
@ closes it before it returns. This file holds no flash-controller address, no store to a
@ flash address, no literal of a vendor table or vendor function, and as flash
@ addresses only OCAL_BASE, OCAL_BASE + OCAL_SLOT and its own symbols (check_never_brick A6).
@ The serial (chip UID 0x1FFFF7F0..0x1FFFF7FB) is only read; the option bytes, the settings
@ copies, the calibration tables in RAM 0x2000057C..0x2000118F and OWN_STAGE are never written.
@
@ RAM: OWN_OCAL (offsets below; own_start clears it to 0 at every start, which leaves the
@ gate word SVO_OCAL of save.s at 0, closed) and the staging buffer OCAL_STG 0x2001E000..
@ 0x2001FFDF of own.inc (the staged record of OCAL_WRITE: stored only by h_ocal_write, the
@ chunks, and ocal_commit, the header; not cleared at a start, see h_ocal_write). Vendor words are only read: the frequency, level,
@ bias, screen, calibration-run words, the code bytes 0x200011C5 / C6 / C8, the ADC extremes
@ 0x200011CA..0x200011D9, the user table's short / open entries, the tick 0x20000480; meas.s's
@ state OWN_MEAS (window number, N, class, K, sums, the acquisition MO_X, noise powers) and
@ ctl.s's state (CT_FLAGS, the job words) are only read.
@
@ Record: header 0x40 bytes: magic 0x4C41434F, format u16 1, header size u16
@ 0x40, length u32 (0x40..0x2000, multiple of 4), sequence u32 (1..0xFFFFFFFE), chip UID 3
@ words, short / open CRC u32 (2.5), 0x20..0x37 zero, revoke word +0x38 (0xFFFFFFFF in force),
@ CRC-32 +0x3C over bytes 0x00..0x37 then 0x40..length-1 (the commit word, programmed last).
@ Body: sections {id u16, length u16, body}, ids strictly ascending: 0 META (32), 1 GAIN (6 x
@ 332), 2 CLIP (64), 3 SETTLE (84), 4 MONITOR (28), 5 BIAS (4), 6 OFFS (5848, revision 8),
@ 9 GAIN2 (6 x 260, revision 10a); ids 7, 8 and 10..15 set their present bit and are skipped,
@ other ids are skipped. A body holds id 1 or id 9, never both. Id 6 needs a gain section (id 1
@ or id 9) in the same body (the pair rule).
@ Id 9 GAIN2 (R10a.8 with R10c.10), per fi 260 bytes: u32 zeta magnitude mask, u32 zeta phase
@ mask (bit 8 c8 + c6), u8 nu magnitude mask, u8 nu phase mask (bit c5), u8 e_mag, u8 e_pha (0..3);
@ 32 zeta items (index 8 c8 + c6) then 8 nu items (c5), each {i16 ln |x|, i16 arg x}, the ln item in
@ units of 4e-6 x 2^e_mag, the arg item in 4e-6 x 2^e_pha (radians); the bias block: u8 valid (bit
@ 0), u8 nu bias mask, u8 e (0..7), u8 0, u32 zeta bias mask, 40 x {i8 ln, i8 arg} deltas in units
@ of 1e-6 x 2^e (32 zeta, 8 nu), applied under 0.5 V only.
@ Id 6 OFFS (OWN_CAL_DESIGN.md R8b.6 item 1, R8c.6 item 6): header 64 bytes: u8 K = 15, u8
@ gauge index 2, u16 0, f32 node amplitudes A[0..14] (counts, strictly decreasing, A[2] = 1141,
@ A[0] <= 2047.5, A[14] >= 0.5); then per fi 964 bytes: u8 valid (bit 0 fi written, bit 1 bias
@ 0.5 V allowed, bits 2, 3 zero, bits 4..7 c8 0..3 excluded), u8 mV (bit c5), u8 mI (bit c6), u8
@ 0; 16 entries of 60 bytes, V c5 0..7 then I c6 0..7: u16 A_lo, u16 A_hi (the amplitude range
@ of the code the host's run covered, in 1 / 16 count), 14 stored nodes (re i16, im i16): node k
@ at stored index k for k < 2 and k - 1 for k > 2, node 2 (the gauge, A 1141) is 0 and not
@ stored; stored index 0..3 in units of 1e-6, 4..13 (A 310 .. 0.605) in 1e-5. re is the
@ ln-magnitude part, im the phase part (radians).
@ Frequency index fi: 100, 120, 1000, 10000, 100000, 60 Hz -> 0..5 (word 0x20001144).
@
@ Calling convention of every exported function: AAPCS; r0..r3, r12, the flags and s0..s15
@ clobbered unless the function says less; r4..r11 and s16..s31 kept. The handlers h_ocal_*
@ follow cmd.s: r0 = request payload, r1 = its length, r2 = answer data (room for 511 bytes);
@ they return r0 = status (S_*) and r1 = data length.

	.syntax unified
	.arch armv7e-m
	.fpu fpv4-sp-d16
	.thumb

	.include "own/own.inc"
	.include "own/ctl.inc"

@ ---- offsets in OWN_OCAL (OCS_KIND and OCS_TMAX are in own.inc: meas.s reads them) ----
	.equ	OCS_FLAGS,	0x00		@ load flags: OF_ACTIVE, OF_SLOT0_VALID, OF_SLOT1_VALID,
						@ OF_NEWER, OF_UID, OF_SECT
	.equ	OCS_ACT,	0x04		@ active slot 0 / 1, 0xFF none
	.equ	OCS_ASEQ,	0x08		@ sequence of the active record, 0 none
	.equ	OCS_OSEQ,	0x0C		@ other slot's sequence (0 when CRC-invalid); with no
						@ active record the higher CRC-valid sequence of both
	.equ	OCS_DAMP,	0x10		@ OCAL_LEVEL: the requested DAC test amplitude (f32 bits,
						@ 0 none); used only through ocal_damp_now
	.equ	OCS_DUSED,	0x14		@ the amplitude the DAC table was built with (f32 bits,
						@ 0 = the level float; ocal_dac_note)
	.equ	OCS_DCLAMP,	0x18		@ entries of that table clamped to 0..4095 (ocal_dac_note)
	.equ	OCS_PRES,	0x1C		@ sections present: bit = id (ids 0..15) of the active
	.equ	OCS_REJ,	0x20		@ sections rejected at load: bit = id (ids 0..15)
	.equ	OCS_PTR,	0x24		@ 6 section pointers, id 0..5 at +4 id:
	.equ	OCS_META,	0x24		@   META body or 0
	.equ	OCS_GAIN,	0x28		@   GAIN body or 0 (0 also when id 9 is in the body)
	.equ	OCS_CLIP,	0x2C		@   CLIP body (default ocal_def_clip)
	.equ	OCS_SETTLE,	0x30		@   SETTLE body (default ocal_def_settle)
	.equ	OCS_MON,	0x34		@   MONITOR body or 0
	.equ	OCS_BIAS,	0x38		@   BIAS body (default ocal_def_bias)
						@ 0x3C OCS_TMAX (own.inc): largest settle value in use
	.equ	OCS_GFREQ,	0x40		@ bit fi: some cell of fi has all four bits in the gain
						@ section in use (id 1 or id 9)
	.equ	OCS_MFREQ,	0x44		@ bit fi: MONITOR kV calibrated
	.equ	OCS_LOCK,	0x48		@ 0, or c5 | c6 << 8 | c8 << 16 | 1 << 24 while locked
	.equ	OCS_LOCKT,	0x4C		@ tick of the last OCAL_LOCK / OCAL_RAW while locked
	.equ	OCS_XNEXT,	0x50		@ OCAL_WRITE: next expected offset
	.equ	OCS_XTOT,	0x54		@ OCAL_WRITE: body length of the transfer
	.equ	OCS_XCRC,	0x58		@ OCAL_WRITE: CRC-32 of the body the chunks carry
	.equ	OCS_XON,	0x5C		@ 1 while a transfer is open
	.equ	OCS_TST,	0x60		@ trace: 0 idle, 1 armed, 2 recording, 3 full
	.equ	OCS_TKIND,	0x64		@ trace: kind of the change
	.equ	OCS_TTICK,	0x68		@ trace: tick of the change
	.equ	OCS_TCNT,	0x6C		@ trace: entries recorded
	.equ	OCS_GFL,	0x70		@ MEASURE flags bits 0, 1, 4..7 of the last publish
	.equ	OCS_RFL,	0x74		@ raw flags since the last close: bit 0 saturated, bit 1
						@ overload published
	.equ	OCS_RST,	0x78		@ 1: a record was loaded, meas_watch restarts the settle
						@ 0x7C OCS_KIND (own.inc): byte, kind of the last meas_change
	.equ	OCS_MSEQ,	0x80		@ monitor snapshot of the last published window: number
	.equ	OCS_MCODES,	0x84		@   codes c5 | c6 << 8 | c8 << 16
	.equ	OCS_MAV,	0x88		@   A_V (float)
	.equ	OCS_MAI,	0x8C		@   A_I (float)
	.equ	OCS_MZN,	0x90		@   |zeta g_I| applied, |zeta| without id 6 (1.0 when the
						@   gain was not applied)
	.equ	OCS_MNU,	0x94		@   |nu g_V| applied, |nu| without id 6 (1.0 likewise)
	.equ	OCS_MOK,	0x98		@   1 once a window was published since the start
	.equ	OCS_MFI,	0x9C		@   its frequency index, 0xFF none
	.equ	OCS_RAW,	0xA0		@ the OCAL_RAW record, 64 bytes
	.equ	OCS_TRACE,	0xE0		@ the trace, 32 entries of 16 bytes
	@ revision 8 (id 6 OFFS), set by ocal_load only (0 before every walk):
	.equ	OCS_OFF,	0x2E0		@ the id-6 body in use, or 0
	.equ	OCS_OFREQ,	0x2E4		@ bit fi: id-6 valid bit 0 of fi (OCAL_INFO byte 26)
	@ revision 10a (id 9 GAIN2), set by ocal_load only (0 before every walk):
	.equ	OCS_G2,		0x2E8		@ the id-9 body in use, or 0
	.equ	OCS_GFMT,	0x2EC		@ gain format in use: 0 none, 1 (OCS_GAIN), 9 (OCS_G2);
						@ OCAL_INFO byte 27
						@ 0x2F0..0x2FF reserved, 0
	.equ	OCS_OSN,	0x300		@ 15 f32 s_k = 1000 / A[k] of the id-6 header
	.equ	OCS_OIR,	0x33C		@ 14 f32 1 / (s_k+1 - s_k)
	.equ	OCS_OEND,	0x374		@ end of the words ocal_load clears; 0x374..0xCDF unused
	.equ	OCS_END,	OCS_OEND
	.if	OCS_END > OCAL_SIZE
	.error	"ocal.s: the state does not fit O_OCAL"
	.endif
	.if	OCS_OIR != OCS_OSN + 60 || OCS_OEND != OCS_OIR + 56
	.error	"ocal.s: OCS_OSN / OCS_OIR do not hold 15 / 14 words back to back"
	.endif
	.if	OCS_G2 <= OCS_OFREQ || OCS_GFMT + 4 > OCS_OSN
	.error	"ocal.s: OCS_G2 / OCS_GFMT are not inside the words ocal_load clears before OCS_OSN"
	.endif
	.if	OCS_KIND != 0x7C || OCS_TMAX != 0x3C
	.error	"ocal.s: OCS_KIND / OCS_TMAX of own.inc do not match this layout"
	.endif

@ ---- the record ----
	.equ	REC_MAGIC,	0x4C41434F	@ "OCAL" little-endian
	.equ	RH_FMT,		0x04		@ u16 format; u16 header size at +0x06
	.equ	RH_HSIZE,	0x06
	.equ	RH_LEN,		0x08
	.equ	RH_SEQ,		0x0C
	.equ	RH_UID,		0x10
	.equ	RH_SOCRC,	0x1C
	.equ	RH_RES,		0x20		@ 0x20..0x37 reserved, 0
	.equ	RH_REVOKE,	0x38
	.equ	RH_CRC,		0x3C
	.equ	RH_SIZE,	0x40
	.equ	RH_FMTWORD,	0x00400001	@ format 1, header size 0x40
	.equ	BODY_MIN,	8
	.equ	BODY_MAX,	0x1FA0		@ staging OCAL_STG_SIZE 0x1FE0 - header (R8b.6 item 2)
	.equ	CHUNK_MAX,	502		@ 512-byte payload - 10 header bytes
	.if	BODY_MAX != 0x1FA0 || RH_SIZE + BODY_MAX != OCAL_STG_SIZE
	.error	"ocal.s: BODY_MAX and the staging header do not fill OCAL_STG_SIZE"
	.endif
	.if	RH_SIZE + BODY_MAX > OCAL_SLOT
	.error	"ocal.s: the largest record does not fit a slot"
	.endif

@ slot classes of ocal_eval
	.equ	CL_VALID,	1		@ magic, sizes, sequence, CRC
	.equ	CL_OWN,		2		@ and this chip's UID
	.equ	CL_FORCE,	4		@ revoke word 0xFFFFFFFF
	.equ	CL_ALL,		7
@ scan table: per slot cls, seq, format, length
	.equ	SC_CLS,		0
	.equ	SC_SEQ,		4
	.equ	SC_FMT,		8
	.equ	SC_LEN,		12
	.equ	SC_SIZE,	16

@ OCAL_INFO flags
	.equ	OF_ACTIVE,	1 << 0
	.equ	OF_V0,		1 << 1		@ OF_SLOT0_VALID
	.equ	OF_V1,		1 << 2		@ OF_SLOT1_VALID
	.equ	OF_NEWER,	1 << 3
	.equ	OF_UID,		1 << 4
	.equ	OF_SECT,	1 << 5
	.equ	OF_RETAKE,	1 << 6
	.equ	OF_LOCK,	1 << 7
	.equ	OF_XFER,	1 << 8
	.equ	OF_TRACE,	1 << 9

@ section ids
	.equ	SID_META,	0
	.equ	SID_GAIN,	1
	.equ	SID_CLIP,	2
	.equ	SID_SETTLE,	3
	.equ	SID_MON,	4
	.equ	SID_BIAS,	5
	.equ	SID_LAST,	5		@ the ids of the pointer table OCS_PTR (0..5)
	.equ	SID_OFFS,	6		@ revision 8: the amplitude correction (OCS_OFF)
	.equ	SID_GAIN2,	9		@ revision 10a: the gains as logarithms (OCS_G2)
	.equ	SID_WALK,	9		@ the highest id the walk and the write check know (ids 7,
						@ 8: length 0 in ocal_lens = not known, present only)
	.equ	SID_PRES,	16		@ ids below it set their present / rejected bit (16 bits)
@ GAIN2 (id 9) block of one frequency (260 bytes; R10c.10)
	.equ	G2_ZM,		0		@ zeta magnitude mask u32, bit 8 c8 + c6 (as GE_ZM)
	.equ	G2_ZP,		4		@ zeta phase mask u32 (as GE_ZP)
	.equ	G2_NM,		8		@ nu magnitude mask u8, bit c5 (as GE_NM)
	.equ	G2_NP,		9		@ nu phase mask u8 (as GE_NP)
	.equ	G2_EM,		10		@ u8 e_mag 0..3: ln items in 4e-6 x 2^e_mag
	.equ	G2_EP,		11		@ u8 e_pha 0..3: arg items in 4e-6 x 2^e_pha
	.equ	G2_IT,		12		@ 40 x {i16 ln, i16 arg}: zeta 8 c8 + c6, then nu c5
	.equ	G2_NUIT,	G2_IT + 4 * 32	@ nu item c5 at G2_NUIT + 4 c5
	.equ	G2_BV,		172		@ bias block: u8 valid (bit 0 only)
	.equ	G2_BNM,		173		@ u8 nu bias mask, bit c5
	.equ	G2_BE,		174		@ u8 e 0..7: deltas in 1e-6 x 2^e
	.equ	G2_BPAD,	175		@ u8 0
	.equ	G2_BZM,		176		@ u32 zeta bias mask, bit 8 c8 + c6
	.equ	G2_BD,		180		@ 40 x {i8 ln, i8 arg}: zeta 8 c8 + c6, then nu c5
	.equ	G2_BDNU,	G2_BD + 2 * 32	@ nu delta c5 at G2_BDNU + 2 c5
	.equ	G2_LEN,		260
	.equ	G2_IDX,		82		@ entry index of a GAIN2 error: 82 fi + k (k 0..31 zeta
						@ item, 32..39 nu item, 40 the exponents, 41 the bias head,
						@ 42..73 zeta delta k - 42, 74..81 nu delta k - 74)
	.equ	G2_KEXP,	40
	.equ	G2_KBH,		41
	.equ	G2_KBD,		42
	.equ	G2_EMAX,	3		@ e_mag, e_pha 0..3
	.equ	G2_BEMAX,	7		@ the bias block's e 0..7
	.equ	G2_KI16,	32767		@ |item| limit at e 0..2 (-32768 refused)
	.equ	G2_KLN3,	21660		@ |ln| limit at e 3: floor(ln 2 / 32e-6) (R10c.10)
	.equ	G2_KARG3,	32724		@ |arg| limit at e 3: floor((pi / 3) / 32e-6)
	.equ	F_4EM6,		0x368637BD	@ 4e-6, the item unit at e 0 (nearest float)
	.if	G2_BD + 2 * 40 != G2_LEN || G2_IT + 4 * 40 != G2_BV || G2_BZM != G2_BV + 4
	.error	"ocal.s: the GAIN2 block is not 260 bytes as R10c.10 lays it out"
	.endif
@ OFFS (id 6) layout
	.equ	OH_KG,		0		@ u8 K, u8 gauge index, u16 0 as one word
	.equ	OH_KGWORD,	0x0000020F	@ K = 15, gauge index 2, 0
	.equ	OH_A,		4		@ f32 A[0..14]
	.equ	OH_SIZE,	64
	.equ	ON_NODES,	15
	.equ	ON_GAUGE,	2
	.equ	F_1141,		0x448EA000	@ 1141.0, the gauge node's amplitude
	.equ	F_1000,		0x447A0000	@ 1000.0, the numerator of s = 1000 / A
	.equ	OB_VALID,	0		@ per fi block: u8 valid, mV, mI, 0
	.equ	OB_MV,		1
	.equ	OB_MI,		2
	.equ	OB_PAD,		3
	.equ	OB_ENT,		4		@ entries: V c5 0..7, then I c6 0..7
	.equ	OB_SIZE,	964
	.equ	OE_LO,		0		@ entry: u16 A_lo, u16 A_hi (1 / 16 count)
	.equ	OE_HI,		2
	.equ	OE_NODE,	4		@ 14 x (re i16, im i16)
	.equ	OE_SIZE,	60
	.equ	OV_BIAS,	1 << 1		@ valid bit 1: bias 0.5 V allowed
	.equ	OV_NOPH,	1 << 2		@ valid bit 2 (revision 10a, R10a.8 f): phase nodes not
						@ written (every im node 0), MEASURE flags bit 7
	.equ	OV_XC8,		4		@ valid bit 4 + c8: c8 excluded
	.equ	OF_IDX,		17		@ entry index of an id-6 error: 17 fi + k (k 0 the four
						@ bytes, 1 + c V entry c, 9 + c I entry c)
	.equ	OX_HEAD,	0xFFFA		@ id-6 header rule broken
	.equ	OX_XMASK,	0xFFFB		@ cross-mask rule broken (write)
	.equ	OX_PAIR,	0xFFFC		@ id 6 without a gain section, id 1 or id 9 (write)
	.equ	OX_BOTH,	0xFFF9		@ id 9 with id 1 in the same body (write, section 9)
	.equ	NODE_MAX,	30000		@ |re|, |im| bound of a stored node
	.equ	F_BIAS05,	0x3F000000	@ 0.5 V: entry 1 of ctl.s tab_bias (entry 0 is 0.0); the
						@ constants, not tab_bias's address, so that ocal.s names no
						@ flash address outside the area (check_never_brick A6)
	.if	OH_SIZE + 6 * OB_SIZE != 5848 || OB_ENT + 16 * OE_SIZE != OB_SIZE
	.error	"ocal.s: the OFFS layout is not 5848 bytes"
	.endif
	.if	OE_NODE + 4 * (ON_NODES - 1) != OE_SIZE || OH_A + 4 * ON_NODES != OH_SIZE
	.error	"ocal.s: the OFFS entry or header size does not match the node count"
	.endif
@ GAIN entry of one frequency (332 bytes)
	.equ	GE_ZM,		0		@ zeta magnitude mask u32, bit 8 c8 + c6
	.equ	GE_ZP,		4		@ zeta phase mask u32
	.equ	GE_NM,		8		@ nu magnitude mask u8, bit c5
	.equ	GE_NP,		9		@ nu phase mask u8
	.equ	GE_PAD,		10		@ u16, 0
	.equ	GE_ZETA,	12		@ zeta[8 c8 + c6] (re, im), 32 entries
	.equ	GE_NU,		268		@ nu[c5] (re, im), 8 entries
	.equ	GE_SIZE,	332
	.equ	GE_IDX,		41		@ entry index of a GAIN error: 41 fi + k (k 0..31 zeta,
						@ 32..39 nu, 40 the pad halfword)
	.equ	NFREQ,		6
	.if	G2_ZM != GE_ZM || G2_ZP != GE_ZP || G2_NM != GE_NM || G2_NP != GE_NP
	.error	"ocal.s: the GAIN2 masks are not at the GAIN offsets (ocal_gain, ocal_load, ocal_xmask share them)"
	.endif

@ OCAL_RAW record
	.equ	RW_WIN,		0
	.equ	RW_C5,		4
	.equ	RW_C6,		5
	.equ	RW_C8,		6
	.equ	RW_LOCK,	7
	.equ	RW_FREQ,	8
	.equ	RW_LEVEL,	12
	.equ	RW_BIAS,	16
	.equ	RW_N,		20
	.equ	RW_CLS,		22		@ bit 0 the class, bit 1 (revision 8) the reference is I
	.equ	RW_FL,		23
	.equ	RW_ZR,		24
	.equ	RW_ZI,		28
	.equ	RW_AV,		32
	.equ	RW_AI,		36
	.equ	RW_SV,		40
	.equ	RW_SI,		44
	.equ	RW_MAX1,	48
	.equ	RW_MIN1,	50
	.equ	RW_MID1,	52
	.equ	RW_MAX2,	54
	.equ	RW_MIN2,	56
	.equ	RW_MID2,	58
	.equ	RW_TAMP,	60		@ f32: OCS_DUSED, the DAC test amplitude in use (0 = the level)
	.equ	RFL_DCLAMP,	4		@ flags bit 2: the DAC table in use has clamped entries
	.equ	RAW_SIZE,	64
@ trace entry (the OCAL_TRACE answer layout)
	.equ	TE_TICK,	0
	.equ	TE_ZR,		4
	.equ	TE_ZI,		8
	.equ	TE_FL,		12
	.equ	TE_C5,		13
	.equ	TE_C6,		14
	.equ	TE_C8,		15
	.equ	TE_SIZE,	16
	.equ	TRACE_N,	32
	.equ	TRACE_PER,	31		@ entries per OCAL_TRACE answer (8 + 31 x 16 = 504)
	.equ	INFO_LEN,	64
	.equ	LOCK_MS,	30000		@ lock released 30 s after the last OCAL_LOCK / OCAL_RAW
	.equ	LOCK_ON,	0x01000000

@ meas.s state words read here (meas.s header, offsets in OWN_MEAS)
	.equ	OM_SEQ,		0x2C		@ windows closed
	.equ	OM_CLS,		0x30		@ class 0 noise-limited, 1 resolved
	.equ	OM_N,		0x3C		@ accepted acquisitions of the window
	.equ	OM_K,		0x54		@ K of the window (float)
	.equ	OM_SUM,		0x6C		@ sum V'r, V'i, I'r, I'i
	.equ	OM_REF,		0x48		@ reference channel of the window: 0 V, 8 I
	.equ	OM_X,		0xD4		@ the acquisition: Vr, Vi, Ir, Ii
	.equ	OM_SIG,		0xEC		@ noise power of V and I

@ vendor RAM read here (meas.s VB_* / own.inc)
	.equ	V_C5B,		0x200011C5	@ byte: V gain code c5
	.equ	V_C6B,		0x200011C6	@ byte: I gain code c6
	.equ	V_C8B,		0x200011C8	@ byte: range code c8
	.equ	V_MAX1,		0x200011CA	@ halfwords: ADC1 max, min (+2), mid (+6); ADC2 max (+8),
						@ min (+10), mid (+14) (fn_08007fd4 / fn_08007f38)
	.equ	V_USER_TAB,	0x20000B20	@ user table: entry of point p (3 fi + li) at + 0x30 p,
						@ type t at + 4 t, its phase at + 0x2D0
	.equ	UT_OPEN,	0x2C		@ type 11 (open)
	.equ	UT_PHASE,	0x2D0

@ floats
	.equ	F_NAN,		0x7FC00000	@ quiet NaN
	.equ	F_ONE,		0x3F800000
	.equ	F_64,		0x42800000	@ 64.0
	.equ	F_1EM6,		0x358637BD	@ 1e-6
	.equ	EXP_BITS,	0x7F800000	@ exponent field: all ones = Inf or NaN

	.section .rodata.own.ocal,"a",%progbits
	.p2align 2
@ ocal_freqs - the frequency of each index fi (the host list order)
ocal_freqs:
	.word	100, 120, 1000, 10000, 100000, 60
@ ocal_defaults - the section pointers (no record, or the section absent /
@   rejected): META, GAIN, MONITOR none; CLIP, SETTLE, BIAS the stage-1 values below
ocal_defaults:
	.word	0, 0, ocal_def_clip, ocal_def_settle, 0, ocal_def_bias
@ ocal_def_clip - CLIP default: lo 0, hi 4095 for both channels and every gain code, which is
@   the stage-1 saturation test (a sample at 0 or 4095, meas.s meas_acq)
ocal_def_clip:
	.rept	16
	.short	0, 4095
	.endr
@ ocal_def_settle - SETTLE default [kind][fi]: kinds 0..4 (restart, frequency, level, bias,
@   speed) 26 ms, kinds 5, 6 (screen, codes) 5 ms (meas.s meas_watch, stage 1)
ocal_def_settle:
	.rept	30
	.short	26
	.endr
	.rept	12
	.short	5
	.endr
@ ocal_def_bias - BIAS default: the S4.4 constant BIAS_LIM of meas.s (4 counts), pad 0
ocal_def_bias:
	.short	4, 0
@ ocal_lens - the body length of each id 0..9 (6: OFFS, revision 8; 9: GAIN2, revision 10a);
@   0 = not known to this firmware (ids 7, 8: present only, skipped)
ocal_lens:
	.short	32, 1992, 64, 84, 28, 4, 5848, 0, 0, 1560
	.if	6 * G2_LEN != 1560
	.error	"ocal.s: ocal_lens id 9 is not 6 x G2_LEN"
	.endif
	.p2align 2
@ ocal_zero - the gauge node's stored value (re 0, im 0) for the lookup of ocal_dlook
ocal_zero:
	.word	0

	.section .text.own.ocal,"ax",%progbits
	.p2align 2

@ ============================================================================
@ Slots: evaluation, choice of the active record, write target and sequence
@ ============================================================================

@ ----------------------------------------------------------------------------
@ ocal_eval - r0 = slot base. Step 1 of the load, from flash: CRC-valid = magic, header size
@   0x40, length 0x40..0x2000 and a multiple of 4, sequence neither 0 nor 0xFFFFFFFF, CRC-32 of
@   bytes 0..0x37 and 0x40..length-1 equal to +0x3C; own = CRC-valid and UID equal to the
@   chip's three words; in force = revoke word 0xFFFFFFFF (only examined when CRC-valid).
@   Returns r0 = CL_* bits, r1 = sequence, r2 = format, r3 = length (the raw header words).
@   Reads flash only. Changes r12.
@ ----------------------------------------------------------------------------
	.thumb_func
	.type	ocal_eval, %function
ocal_eval:
	push	{r4, r5, r6, r7, r8, lr}
	mov	r4, r0			@ r4 = slot base
	movs	r5, #0			@ r5 = class
	ldr	r6, [r4, #RH_SEQ]	@ r6 = sequence
	ldrh	r7, [r4, #RH_FMT]	@ r7 = format
	ldr	r8, [r4, #RH_LEN]	@ r8 = length
	ldr	r0, [r4, #0]
	ldr	r1, =REC_MAGIC
	cmp	r0, r1
	bne	.Lev_out
	ldrh	r0, [r4, #RH_HSIZE]
	cmp	r0, #RH_SIZE
	bne	.Lev_out
	cmp	r8, #RH_SIZE
	blo	.Lev_out
	cmp	r8, #OCAL_SLOT
	bhi	.Lev_out
	tst	r8, #3
	bne	.Lev_out
	cmp	r6, #0
	beq	.Lev_out
	adds	r0, r6, #1
	beq	.Lev_out		@ 0xFFFFFFFF
	mvn	r0, #0
	mov	r1, r4
	movs	r2, #RH_REVOKE		@ bytes 0x00..0x37
	bl	own_crc32_update
	add	r1, r4, #RH_SIZE
	sub	r2, r8, #RH_SIZE	@ bytes 0x40..length-1 (0 allowed)
	bl	own_crc32_update
	mvns	r0, r0
	ldr	r1, [r4, #RH_CRC]
	cmp	r0, r1
	bne	.Lev_out
	movs	r5, #CL_VALID
	ldr	r2, =CHIP_UID
	ldr	r0, [r4, #RH_UID]
	ldr	r1, [r2, #0]
	cmp	r0, r1
	bne	.Lev_force
	ldr	r0, [r4, #RH_UID + 4]
	ldr	r1, [r2, #4]
	cmp	r0, r1
	bne	.Lev_force
	ldr	r0, [r4, #RH_UID + 8]
	ldr	r1, [r2, #8]
	cmp	r0, r1
	it	eq
	orreq	r5, r5, #CL_OWN
.Lev_force:
	ldr	r0, [r4, #RH_REVOKE]
	adds	r0, r0, #1		@ zero only for exactly 0xFFFFFFFF
	it	eq
	orreq	r5, r5, #CL_FORCE
.Lev_out:
	mov	r0, r5
	mov	r1, r6
	mov	r2, r7
	mov	r3, r8
	pop	{r4, r5, r6, r7, r8, pc}

@ ----------------------------------------------------------------------------
@ ocal_scan - r0 = scan table (2 x SC_SIZE bytes): both slots evaluated by ocal_eval, slot 0
@   at +0, slot 1 at +SC_SIZE. Reads flash only. Changes r0..r3, r12.
@ ----------------------------------------------------------------------------
	.thumb_func
	.type	ocal_scan, %function
ocal_scan:
	push	{r4, lr}
	mov	r4, r0
	ldr	r0, =OCAL_BASE
	bl	ocal_eval
	stm	r4, {r0, r1, r2, r3}	@ cls, seq, format, length of slot 0
	ldr	r0, =OCAL_BASE + OCAL_SLOT
	bl	ocal_eval
	add	r12, r4, #SC_SIZE
	stm	r12, {r0, r1, r2, r3}	@ slot 1
	pop	{r4, pc}

@ ----------------------------------------------------------------------------
@ ocal_pick - r0 = scan table. Steps 2..3 of the load: candidates = own records in force; N =
@   the candidate with the higher sequence (slot 0 on equal sequences); N of format 1 is the
@   active record, another format gives none and OF_NEWER. Returns r0 = active slot 0 / 1 or
@   0xFF, r1 = 1 when N exists with another format, else 0. Changes r2, r3, r12.
@ ----------------------------------------------------------------------------
	.thumb_func
	.type	ocal_pick, %function
ocal_pick:
	ldr	r1, [r0, #SC_CLS]
	ldr	r2, [r0, #SC_SIZE + SC_CLS]
	cmp	r1, #CL_ALL
	bne	.Lpk_one
	movs	r3, #0			@ r3 = N: slot 0 is a candidate
	cmp	r2, #CL_ALL
	bne	.Lpk_fmt
	ldr	r1, [r0, #SC_SEQ]
	ldr	r2, [r0, #SC_SIZE + SC_SEQ]
	cmp	r2, r1
	it	hi
	movhi	r3, #1			@ slot 1 only with the higher sequence
	b	.Lpk_fmt
.Lpk_one:
	cmp	r2, #CL_ALL
	bne	.Lpk_none
	movs	r3, #1
.Lpk_fmt:
	add	r12, r0, r3, lsl #4	@ the scan entry of N (SC_SIZE 16)
	ldr	r1, [r12, #SC_FMT]
	cmp	r1, #1
	bne	.Lpk_newer
	mov	r0, r3
	movs	r1, #0
	bx	lr
.Lpk_newer:
	movs	r0, #0xFF		@ a newer own record this firmware cannot read
	movs	r1, #1
	bx	lr
.Lpk_none:
	movs	r0, #0xFF
	movs	r1, #0
	bx	lr

@ ----------------------------------------------------------------------------
@ ocal_target - r0 = scan table -> r0 = write target T (step 1 of the write):
@   (a) a record is active: the other slot; (b) a slot with
@   no CRC-valid record, slot 0 when both; (c) a slot whose record has another UID, then one
@   whose own record is revoked; both slots of the same class: the lower sequence, slot 0 on
@   equal sequences; (d) the lower sequence, slot 1 on equal sequences. Changes r1..r3, r12.
@ ----------------------------------------------------------------------------
	.thumb_func
	.type	ocal_target, %function
ocal_target:
	push	{r4, lr}
	mov	r4, r0
	bl	ocal_pick
	cmp	r0, #0xFF
	beq	.Ltg_b
	rsb	r0, r0, #1		@ (a) the other slot
	pop	{r4, pc}
.Ltg_b:
	ldr	r1, [r4, #SC_CLS]
	ldr	r2, [r4, #SC_SIZE + SC_CLS]
	tst	r1, #CL_VALID
	beq	.Ltg_0			@ (b) slot 0 holds no CRC-valid record
	tst	r2, #CL_VALID
	beq	.Ltg_1			@ (b) slot 1
	ldr	r12, [r4, #SC_SEQ]	@ r12 = sequence of slot 0
	ldr	r3, [r4, #SC_SIZE + SC_SEQ]	@ r3 = sequence of slot 1
	tst	r1, #CL_OWN
	bne	.Ltg_own0
	tst	r2, #CL_OWN
	bne	.Ltg_0			@ (c) only slot 0 foreign
	b	.Ltg_low0		@ (c) both foreign
.Ltg_own0:
	tst	r2, #CL_OWN
	beq	.Ltg_1			@ (c) only slot 1 foreign
	tst	r1, #CL_FORCE
	bne	.Ltg_force0
	tst	r2, #CL_FORCE
	bne	.Ltg_0			@ (c) only slot 0 revoked
	b	.Ltg_low0		@ (c) both revoked
.Ltg_force0:
	tst	r2, #CL_FORCE
	beq	.Ltg_1			@ (c) only slot 1 revoked
	cmp	r12, r3			@ (d) the lower sequence, slot 1 on equal sequences
	bhs	.Ltg_1
	b	.Ltg_0
.Ltg_low0:
	cmp	r3, r12			@ same class: slot 1 only with the lower sequence
	blo	.Ltg_1
.Ltg_0:
	movs	r0, #0
	pop	{r4, pc}
.Ltg_1:
	movs	r0, #1
	pop	{r4, pc}

@ ----------------------------------------------------------------------------
@ ocal_nextseq - r0 = scan table, r1 = target T -> r0 = the sequence of the new record, or 0
@   when the write is refused (status 3). Step 2 of the write with G1: highest sequence of a
@   CRC-valid record in either slot + 1, 1 when none; when that would be 0xFFFFFFFF, O = the
@   record in the slot that is not T: O own and in force with 0xFFFFFFFE refuses; otherwise
@   O's sequence + 1 when O is CRC-valid and below 0xFFFFFFFE, else 1. Changes r1..r3, r12.
@ ----------------------------------------------------------------------------
	.thumb_func
	.type	ocal_nextseq, %function
ocal_nextseq:
	movs	r3, #0			@ r3 = highest CRC-valid sequence
	ldr	r2, [r0, #SC_CLS]
	tst	r2, #CL_VALID
	beq	.Lns_s1
	ldr	r3, [r0, #SC_SEQ]
.Lns_s1:
	ldr	r2, [r0, #SC_SIZE + SC_CLS]
	tst	r2, #CL_VALID
	beq	.Lns_q
	ldr	r2, [r0, #SC_SIZE + SC_SEQ]
	cmp	r2, r3
	it	hi
	movhi	r3, r2
.Lns_q:
	adds	r3, r3, #1		@ r3 = highest + 1
	adds	r2, r3, #1		@ zero when r3 = 0xFFFFFFFF
	bne	.Lns_ok
	rsb	r1, r1, #1		@ O = the slot that is not T
	add	r12, r0, r1, lsl #4
	ldr	r2, [r12, #SC_CLS]
	ldr	r3, [r12, #SC_SEQ]
	cmp	r2, #CL_ALL
	bne	.Lns_fb
	adds	r1, r3, #2		@ zero when O's sequence is 0xFFFFFFFE
	beq	.Lns_refuse		@ own, in force, 0xFFFFFFFE: a new record could not win
.Lns_fb:
	tst	r2, #CL_VALID
	beq	.Lns_one
	adds	r1, r3, #2
	beq	.Lns_one		@ 0xFFFFFFFE held by a foreign or revoked record
	adds	r0, r3, #1
	bx	lr
.Lns_one:
	movs	r0, #1
	bx	lr
.Lns_refuse:
	movs	r0, #0
	bx	lr
.Lns_ok:
	mov	r0, r3
	bx	lr

	.ltorg

@ ============================================================================
@ Load
@ ============================================================================

@ ----------------------------------------------------------------------------
@ ocal_walk - r0 = record base, r1 = record length L, r2 = table of 10 words (ids 0..9, cleared
@   by the caller). Step 4 of the load: from o = 0x40 while o + 4 <= L: id and length s; stop with
@   OF_SECT when s is not a multiple of 4, o + 4 + s > L, or id is not above the previous id;
@   a known id (0..6 and 9: ocal_lens not 0, up to SID_WALK) with exactly its length: table[id] =
@   base + o + 4; a known id with another length: ignored, OF_SECT and its rejected bit; any id
@   below 16 (SID_PRES, revision 10a; 8 before) sets its present bit, ids 7, 8 and 10..15 only
@   that; then o += 4 + s. Every pointer lies in [base + 0x44, base + L). Reads only [base + 0x40,
@   base + L). Returns r0 = OF_SECT or 0, r1 = present bits, r2 = rejected bits. Changes r3,
@   r12.
@ ----------------------------------------------------------------------------
	.thumb_func
	.type	ocal_walk, %function
ocal_walk:
	push	{r4, r5, r6, r7, r8, r9, r10, lr}
	mov	r4, r0			@ r4 = base
	mov	r5, r1			@ r5 = L
	mov	r6, r2			@ r6 = pointer table
	movs	r7, #RH_SIZE		@ r7 = o
	mvn	r8, #0			@ r8 = previous id, -1 before the first
	movs	r9, #0			@ r9 = present bits
	movs	r10, #0			@ r10 = rejected bits
	movs	r12, #0			@ r12 = OF_SECT when a rule stopped or rejected
.Lwk_next:
	adds	r0, r7, #4
	cmp	r0, r5
	bhi	.Lwk_end		@ o + 4 > L: the walk is complete
	ldrh	r1, [r4, r7]		@ r1 = id
	add	r2, r4, r7
	ldrh	r2, [r2, #2]		@ r2 = s
	tst	r2, #3
	bne	.Lwk_stop
	add	r0, r0, r2		@ r0 = o + 4 + s
	cmp	r0, r5
	bhi	.Lwk_stop		@ the body runs past the record
	cmp	r1, r8
	ble	.Lwk_stop		@ not strictly ascending (r8 signed: -1 first)
	mov	r8, r1
	cmp	r1, #SID_PRES
	bhs	.Lwk_skip		@ ids 16 and above: no bit
	movs	r3, #1
	lsls	r3, r3, r1
	orr	r9, r9, r3		@ present
	cmp	r1, #SID_WALK
	bhi	.Lwk_skip		@ ids 10..15: not known to this firmware
	ldr	r3, =ocal_lens
	ldrh	r3, [r3, r1, lsl #1]	@ r3 = the length of the id, 0 not known
	cmp	r3, #0
	beq	.Lwk_skip		@ ids 7, 8: not known to this firmware
	cmp	r2, r3
	beq	.Lwk_rec
	movs	r3, #1
	lsls	r3, r3, r1
	orr	r10, r10, r3		@ a known id with another length: rejected
	orr	r12, r12, #OF_SECT
	b	.Lwk_skip
.Lwk_rec:
	add	r3, r4, r7
	adds	r3, r3, #4
	str	r3, [r6, r1, lsl #2]	@ the body of this id
.Lwk_skip:
	mov	r7, r0			@ o = o + 4 + s
	b	.Lwk_next
.Lwk_stop:
	orr	r12, r12, #OF_SECT
.Lwk_end:
	mov	r0, r12
	mov	r1, r9
	mov	r2, r10
	pop	{r4, r5, r6, r7, r8, r9, r10, pc}

@ ----------------------------------------------------------------------------
@ ocal_load - called by own_start after the clear of our RAM, and after every
@   commit and rollback. Both slots evaluated, the active record chosen (ocal_pick), the
@   section walk of the active record (ocal_walk), every recorded section checked by
@   ocal_validate_section (a failing one keeps its default, OF_SECT and its rejected bit), then
@   T_max (the largest SETTLE value in use, at least 26, the largest default), the GAIN and
@   MONITOR frequency bits, the flags. With no active record every pointer is its default.
@   Revision 8: OCS_OFF .. OCS_OIR (0x2E0..0x373) are 0 first, on every path; an id-6 section
@   of the walk is used only when it passes ocal_validate_section, a gain section is in use
@   (the pair rule) and ocal_xmask holds: then OCS_OFF = its body and ocal_onodes sets
@   OCS_OFREQ, OCS_OSN, OCS_OIR; else its rejected bit 6 and OF_SECT (the gains still apply).
@   Revision 10a: ids 1 and 9 both present (present bits): neither is used, both rejected bits,
@   OF_SECT; else an id-9 section of the walk that passes ocal_validate_section is in use
@   (OCS_G2), a failing one gets its rejected bit 9 and OF_SECT. OCS_GFMT = 9 with OCS_G2, 1
@   with OCS_GAIN, else 0; id 6's pair rule needs OCS_GFMT not 0 and ocal_xmask runs on the gain
@   section in use; OCS_GFREQ from the gain section in use. With no gain in use id 6 is refused
@   and every reading is the one without the area (R10a.8 e). The write's bias rule (id 9 bias
@   valid only with id-6 valid bit 1, ocal_g2bias) is not repeated here: ocal_offs applies the
@   deltas only under test 1, which requires that valid bit 1.
@   Reads flash, writes only OWN_OCAL words 0x00..0x0C, 0x1C..0x47 and 0x2E0..0x373 (the
@   OCAL_LEVEL words 0x10..0x18, the lock, the transfer, the trace, the raw record and the
@   snapshot are kept). Nothing is erased or programmed.
@ ----------------------------------------------------------------------------
	.global	ocal_load
	.thumb_func
	.type	ocal_load, %function
ocal_load:
	push	{r4, r5, r6, r7, r8, r9, r10, lr}
	sub	sp, #80			@ scan table at sp + 0 (32), walk table at sp + 32 (10 words,
					@ ids 0..9), 8 bytes pad
	mov	r0, sp
	bl	ocal_scan
	ldr	r4, =OWN_OCAL
	@ the id-6 words 0x2E0..0x373 to 0: no stale pointer after a rollback or with no record
	add	r1, r4, #OCS_OFF
	movs	r2, #(OCS_OEND - OCS_OFF) / 4
	movs	r0, #0
.Lld_oclr:
	str	r0, [r1], #4
	subs	r2, r2, #1
	bne	.Lld_oclr
	mov	r0, sp
	bl	ocal_pick
	mov	r5, r0			@ r5 = active slot or 0xFF
	movs	r6, #0			@ r6 = flags
	cmp	r1, #0
	it	ne
	orrne	r6, r6, #OF_NEWER
	ldr	r0, [sp, #SC_CLS]
	ldr	r1, [sp, #SC_SIZE + SC_CLS]
	tst	r0, #CL_VALID
	it	ne
	orrne	r6, r6, #OF_V0
	tst	r1, #CL_VALID
	it	ne
	orrne	r6, r6, #OF_V1
	and	r2, r0, #CL_VALID | CL_OWN
	cmp	r2, #CL_VALID
	it	eq
	orreq	r6, r6, #OF_UID		@ slot 0: CRC-valid with another UID
	and	r2, r1, #CL_VALID | CL_OWN
	cmp	r2, #CL_VALID
	it	eq
	orreq	r6, r6, #OF_UID
	@ every pointer to its default; walk table (sp + 32 .. sp + 71) cleared
	ldr	r1, =ocal_defaults
	add	r2, r4, #OCS_PTR
	movs	r3, #6
.Lld_def:
	ldr	r0, [r1], #4
	str	r0, [r2], #4
	subs	r3, r3, #1
	bne	.Lld_def
	movs	r0, #0
	add	r1, sp, #32		@ r1 = walk word 0
	movs	r2, #SID_WALK + 1	@ 10 words, ids 0..9
.Lld_wclr:
	str	r0, [r1], #4
	subs	r2, r2, #1
	bne	.Lld_wclr		@ r0 stays 0
	str	r0, [r4, #OCS_PRES]
	str	r0, [r4, #OCS_REJ]
	str	r5, [r4, #OCS_ACT]
	cmp	r5, #0xFF
	bne	.Lld_act
	@ no active record: sequence 0, "other" = the higher CRC-valid sequence of both slots
	str	r0, [r4, #OCS_ASEQ]
	movs	r3, #0
	ldr	r1, [sp, #SC_CLS]
	tst	r1, #CL_VALID
	it	ne
	ldrne	r3, [sp, #SC_SEQ]
	ldr	r1, [sp, #SC_SIZE + SC_CLS]
	ldr	r2, [sp, #SC_SIZE + SC_SEQ]
	tst	r1, #CL_VALID
	beq	.Lld_os
	cmp	r2, r3
	it	hi
	movhi	r3, r2
.Lld_os:
	str	r3, [r4, #OCS_OSEQ]
	b	.Lld_tail
.Lld_act:
	orr	r6, r6, #OF_ACTIVE
	add	r0, sp, r5, lsl #4
	ldr	r1, [r0, #SC_SEQ]
	str	r1, [r4, #OCS_ASEQ]
	ldr	r8, [r0, #SC_LEN]	@ r8 = L
	rsb	r2, r5, #1
	add	r0, sp, r2, lsl #4
	ldr	r1, [r0, #SC_CLS]
	ldr	r3, [r0, #SC_SEQ]
	tst	r1, #CL_VALID
	it	eq
	moveq	r3, #0
	str	r3, [r4, #OCS_OSEQ]
	ldr	r7, =OCAL_BASE
	add	r7, r7, r5, lsl #13	@ r7 = base of the active slot (OCAL_SLOT = 1 << 13)
	mov	r0, r7
	mov	r1, r8
	add	r2, sp, #32
	bl	ocal_walk
	orr	r6, r6, r0
	str	r1, [r4, #OCS_PRES]
	mov	r10, r2			@ r10 = rejected bits
	@ value checks of every recorded section (F4)
	movs	r9, #0			@ r9 = id
.Lld_chk:
	add	r0, sp, #32
	ldr	r1, [r0, r9, lsl #2]	@ r1 = recorded body or 0
	cmp	r1, #0
	beq	.Lld_nxt
	mov	r8, r1
	mov	r0, r9
	bl	ocal_validate_section
	cmp	r0, #0
	bne	.Lld_rej
	add	r0, r4, #OCS_PTR
	str	r8, [r0, r9, lsl #2]	@ in use
	b	.Lld_nxt
.Lld_rej:
	movs	r0, #1
	lsls	r0, r0, r9
	orr	r10, r10, r0
	orr	r6, r6, #OF_SECT	@ the default stays
.Lld_nxt:
	adds	r9, r9, #1
	cmp	r9, #SID_LAST
	bls	.Lld_chk		@ ids 0..5 only: the stores stay inside OCS_PTR
	@ id 9 GAIN2 (revision 10a): ids 1 and 9 both present -> neither in use, both rejected
	ldr	r0, [r4, #OCS_PRES]
	tst	r0, #1 << SID_GAIN
	beq	.Lld_g2
	tst	r0, #1 << SID_GAIN2
	beq	.Lld_g2
	movs	r0, #0
	str	r0, [r4, #OCS_GAIN]	@ id 1 not in use either
	orr	r10, r10, #1 << SID_GAIN
	b	.Lld_g2rej
.Lld_g2:
	ldr	r8, [sp, #32 + 4 * SID_GAIN2]	@ r8 = recorded GAIN2 body or 0
	cmp	r8, #0
	beq	.Lld_g2done		@ none (absent, or rejected by the walk)
	movs	r0, #SID_GAIN2
	mov	r1, r8
	bl	ocal_validate_section
	cmp	r0, #0
	bne	.Lld_g2rej
	str	r8, [r4, #OCS_G2]	@ in use
	movs	r0, #SID_GAIN2
	str	r0, [r4, #OCS_GFMT]	@ gain format 9
	b	.Lld_g2done
.Lld_g2rej:
	orr	r10, r10, #1 << SID_GAIN2
	orr	r6, r6, #OF_SECT	@ OCS_G2 stays 0
.Lld_g2done:
	ldr	r0, [r4, #OCS_GAIN]
	cmp	r0, #0
	itt	ne
	movne	r0, #SID_GAIN
	strne	r0, [r4, #OCS_GFMT]	@ gain format 1 (never together with 9: see above)
	@ id 6 OFFS (revision 8): its value rules, the pair rule (a gain section in use), the cross
	@ masks against that gain section
	ldr	r8, [sp, #32 + 4 * SID_OFFS]	@ r8 = recorded OFFS body or 0
	cmp	r8, #0
	beq	.Lld_odone
	movs	r0, #SID_OFFS
	mov	r1, r8
	bl	ocal_validate_section
	cmp	r0, #0
	bne	.Lld_orej
	ldr	r2, [r4, #OCS_GFMT]	@ r2 = gain format in use
	cmp	r2, #0
	beq	.Lld_orej		@ id 6 without a valid id 1 or id 9
	ldr	r1, [r4, #OCS_GAIN]
	cmp	r2, #SID_GAIN2
	it	eq
	ldreq	r1, [r4, #OCS_G2]	@ r1 = the gain body in use
	mov	r0, r8
	bl	ocal_xmask
	cmp	r0, #0
	bne	.Lld_orej
	str	r8, [r4, #OCS_OFF]
	mov	r0, r8
	bl	ocal_onodes		@ OCS_OFREQ, OCS_OSN, OCS_OIR
	b	.Lld_odone
.Lld_orej:
	orr	r10, r10, #1 << SID_OFFS
	orr	r6, r6, #OF_SECT	@ OCS_OFF stays 0
.Lld_odone:
	str	r10, [r4, #OCS_REJ]
.Lld_tail:
	str	r6, [r4, #OCS_FLAGS]
	@ T_max: the largest SETTLE value in use, at least 26
	ldr	r1, [r4, #OCS_SETTLE]
	movs	r0, #26
	movs	r2, #42
.Lld_tmax:
	ldrh	r3, [r1], #2
	cmp	r3, r0
	it	hi
	movhi	r0, r3
	subs	r2, r2, #1
	bne	.Lld_tmax
	str	r0, [r4, #OCS_TMAX]
	@ gain frequencies: some zeta with both bits and some nu with both bits, in the gain section
	@ in use (the masks lie at the same offsets in id 1 and id 9; the block sizes differ)
	movs	r0, #0			@ r0 = bits
	ldr	r1, [r4, #OCS_GAIN]	@ r1 = id-1 body (0 with format 0 or 9)
	movw	r5, #GE_SIZE		@ r5 = block size of the format
	ldr	r2, [r4, #OCS_GFMT]
	cmp	r2, #SID_GAIN2
	itt	eq
	ldreq	r1, [r4, #OCS_G2]	@ format 9: the id-9 body
	movweq	r5, #G2_LEN
	cmp	r1, #0
	beq	.Lld_gdone
	movs	r2, #0			@ r2 = fi
.Lld_gfi:
	ldr	r3, [r1, #GE_ZM]
	ldr	r12, [r1, #GE_ZP]
	ands	r3, r3, r12
	beq	.Lld_gnext
	ldrb	r3, [r1, #GE_NM]
	ldrb	r12, [r1, #GE_NP]
	ands	r3, r3, r12
	beq	.Lld_gnext
	movs	r3, #1
	lsls	r3, r3, r2
	orrs	r0, r0, r3
.Lld_gnext:
	add	r1, r1, r5		@ the next block
	adds	r2, r2, #1
	cmp	r2, #NFREQ
	blo	.Lld_gfi
.Lld_gdone:
	str	r0, [r4, #OCS_GFREQ]
	movs	r0, #0
	ldr	r1, [r4, #OCS_MON]
	cmp	r1, #0
	beq	.Lld_mdone
	ldr	r0, [r1]
	and	r0, r0, #0x3F		@ the validated mask: bits 0..5
.Lld_mdone:
	str	r0, [r4, #OCS_MFREQ]
	add	sp, #80
	pop	{r4, r5, r6, r7, r8, r9, r10, pc}

@ ----------------------------------------------------------------------------
@ ocal_onodes - r0 = an id-6 body that passed ocal_validate_section. OCS_OFREQ = bit fi for
@   every fi whose valid byte has bit 0; OCS_OSN[k] = 1000 / A[k] (k 0..14, one vdiv each),
@   OCS_OIR[k] = 1 / (OCS_OSN[k + 1] - OCS_OSN[k]) (k 0..13). 0.5 <= A <= 2047.5 makes every
@   s_k finite and positive; A strictly decreasing alone does not make s strictly increasing
@   (adjacent A one ulp apart can round to one s), so ocal_vs_offs computes the same s_k with
@   the same vdiv and refuses a body where s_k+1 <= s_k: no difference here is 0. Writes only
@   those OWN_OCAL words. Changes r1..r3, r12, s0..s3.
@ ----------------------------------------------------------------------------
	.thumb_func
	.type	ocal_onodes, %function
ocal_onodes:
	movs	r2, #0			@ r2 = OCS_OFREQ bits
	movs	r3, #0			@ r3 = fi
	add	r12, r0, #OH_SIZE	@ r12 = the block of fi
.Lon_fi:
	ldrb	r1, [r12, #OB_VALID]
	and	r1, r1, #1		@ valid bit 0: fi written
	lsls	r1, r1, r3
	orrs	r2, r2, r1
	addw	r12, r12, #OB_SIZE
	adds	r3, r3, #1
	cmp	r3, #NFREQ
	blo	.Lon_fi
	ldr	r1, =OWN_OCAL
	str	r2, [r1, #OCS_OFREQ]
	vldr	s1, .Lon_k1000
	add	r2, r0, #OH_A		@ r2 = A[0]
	add	r3, r1, #OCS_OSN	@ r3 = s_0
	movs	r12, #ON_NODES
.Lon_s:
	vldmia	r2!, {s0}
	vdiv.f32	s0, s1, s0	@ s_k = 1000 / A[k]
	vstmia	r3!, {s0}
	subs	r12, r12, #1
	bne	.Lon_s
	add	r2, r1, #OCS_OSN	@ r2 = s_0
	add	r3, r1, #OCS_OIR	@ r3 = OIR[0]
	movs	r12, #ON_NODES - 1
	vmov.f32	s3, #1.0
.Lon_i:
	vldr	s0, [r2]
	vldr	s1, [r2, #4]
	vsub.f32	s2, s1, s0	@ s_k+1 - s_k
	vdiv.f32	s2, s3, s2
	vstmia	r3!, {s2}
	adds	r2, r2, #4
	subs	r12, r12, #1
	bne	.Lon_i
	bx	lr
	.p2align 2
.Lon_k1000:
	.word	0x447A0000		@ 1000.0

	.ltorg

@ ============================================================================
@ Value checks, shared by the write and the load
@ ============================================================================

@ ----------------------------------------------------------------------------
@ ocal_factor_ok - r0 = address of a factor (re f32, im f32) -> r0 = 1 when re and im are
@   finite, 0.25 <= re^2 + im^2 <= 4, re > 0 and 4 re^2 >= re^2 + im^2 (|arg| <= 60 degrees),
@   else 0. Unordered compares count as failures. Changes r1..r3, r12, s0..s4.
@ ----------------------------------------------------------------------------
	.thumb_func
	.type	ocal_factor_ok, %function
ocal_factor_ok:
	ldr	r1, [r0, #0]
	ldr	r2, [r0, #4]
	ldr	r3, =EXP_BITS
	and	r12, r1, r3
	cmp	r12, r3
	beq	.Lfo_no			@ re not finite
	and	r12, r2, r3
	cmp	r12, r3
	beq	.Lfo_no			@ im not finite
	vmov	s0, r1
	vmov	s1, r2
	vcmp.f32	s0, #0
	vmrs	APSR_nzcv, fpscr
	ble	.Lfo_no			@ re <= 0
	vmul.f32	s2, s0, s0	@ re^2
	vmul.f32	s3, s1, s1
	vadd.f32	s3, s3, s2	@ m = re^2 + im^2
	vmov.f32	s4, #0.25
	vcmpe.f32	s3, s4
	vmrs	APSR_nzcv, fpscr
	blt	.Lfo_no			@ m < 0.25
	vmov.f32	s4, #4.0
	vcmpe.f32	s3, s4
	vmrs	APSR_nzcv, fpscr
	bhi	.Lfo_no			@ m > 4 (or unordered)
	vmul.f32	s2, s2, s4	@ 4 re^2
	vcmpe.f32	s2, s3
	vmrs	APSR_nzcv, fpscr
	blt	.Lfo_no			@ |arg| > 60 degrees
	movs	r0, #1
	bx	lr
.Lfo_no:
	movs	r0, #0
	bx	lr

@ ----------------------------------------------------------------------------
@ ocal_validate_section - r0 = id, r1 = body (of the known length). The value rules of
@   that section. Returns r0 = 0 when the body passes (META and unknown ids always), else r0 = 1
@   and r1 = the entry index: GAIN 41 fi + k (k 0..31 zeta[k], 32..39 nu[k - 32], 40 the pad
@   halfword), CLIP 8 channel + code, SETTLE 6 kind + fi, MONITOR fi (6: mask bits above 5),
@   BIAS 0 the limit, 1 the pad, OFFS 0xFFFA the header or 17 fi + k (ocal_vs_offs), GAIN2
@   82 fi + k (ocal_vs_g2). Changes r2, r3, r12, s0..s4.
@ ----------------------------------------------------------------------------
	.global	ocal_validate_section
	.thumb_func
	.type	ocal_validate_section, %function
ocal_validate_section:
	push	{r4, r5, r6, r7, r8, lr}
	mov	r4, r1			@ r4 = body
	cmp	r0, #SID_GAIN2
	beq	.Lvs_g2
	cmp	r0, #SID_OFFS
	beq	.Lvs_offs
	cmp	r0, #SID_GAIN
	beq	.Lvs_gain
	cmp	r0, #SID_CLIP
	beq	.Lvs_clip
	cmp	r0, #SID_SETTLE
	beq	.Lvs_settle
	cmp	r0, #SID_MON
	beq	.Lvs_mon
	cmp	r0, #SID_BIAS
	beq	.Lvs_bias
	b	.Lvs_ok			@ META, unknown ids: no value rule
.Lvs_g2:
	mov	r0, r4
	bl	ocal_vs_g2		@ r0 = 0 passes, else r1 = the index
	cmp	r0, #0
	bne	.Lvs_bad
	b	.Lvs_ok
.Lvs_offs:
	mov	r0, r4
	bl	ocal_vs_offs		@ r0 = 0 passes, else r1 = the index
	cmp	r0, #0
	bne	.Lvs_bad
	b	.Lvs_ok
.Lvs_gain:
	movs	r5, #0			@ r5 = fi
.Lvg_fi:
	movs	r7, #GE_IDX - 1		@ k = 40: the pad halfword
	ldrh	r0, [r4, #GE_PAD]
	cmp	r0, #0
	bne	.Lvg_bad
	ldr	r6, [r4, #GE_ZM]
	ldr	r0, [r4, #GE_ZP]
	orr	r6, r6, r0		@ r6 = zeta factors with a bit set
	movs	r7, #0			@ r7 = k
.Lvg_z:
	lsr	r0, r6, r7
	tst	r0, #1
	beq	.Lvg_zn
	add	r0, r4, #GE_ZETA
	add	r0, r0, r7, lsl #3
	bl	ocal_factor_ok
	cmp	r0, #0
	beq	.Lvg_bad
.Lvg_zn:
	adds	r7, r7, #1
	cmp	r7, #32
	blo	.Lvg_z
	ldrb	r6, [r4, #GE_NM]
	ldrb	r0, [r4, #GE_NP]
	orr	r6, r6, r0		@ r6 = nu factors with a bit set
	movs	r8, #0			@ r8 = c5
.Lvg_n:
	lsr	r0, r6, r8
	tst	r0, #1
	beq	.Lvg_nn
	add	r0, r4, #GE_NU
	add	r0, r0, r8, lsl #3
	bl	ocal_factor_ok
	cmp	r0, #0
	bne	.Lvg_nn
	add	r7, r8, #32		@ k = 32 + c5
	b	.Lvg_bad
.Lvg_nn:
	adds	r8, r8, #1
	cmp	r8, #8
	blo	.Lvg_n
	add	r4, r4, #GE_SIZE
	adds	r5, r5, #1
	cmp	r5, #NFREQ
	blo	.Lvg_fi
	b	.Lvs_ok
.Lvg_bad:
	movs	r1, #GE_IDX
	mul	r1, r5, r1
	add	r1, r1, r7		@ index 41 fi + k
	b	.Lvs_bad
.Lvs_clip:
	movs	r1, #0			@ r1 = 8 channel + code
.Lvc_next:
	ldrh	r2, [r4, r1, lsl #2]	@ lo
	add	r3, r4, r1, lsl #2
	ldrh	r3, [r3, #2]		@ hi
	movw	r12, #4095
	cmp	r3, r12
	bhi	.Lvs_bad		@ hi > 4095
	cmp	r2, r3
	bhs	.Lvs_bad		@ lo >= hi
	subs	r3, r3, r2
	movw	r12, #3600
	cmp	r3, r12
	bls	.Lvs_bad		@ hi - lo <= 3600
	adds	r1, r1, #1
	cmp	r1, #16
	blo	.Lvc_next
	b	.Lvs_ok
.Lvs_settle:
	movs	r1, #0			@ r1 = 6 kind + fi
.Lvt_next:
	ldrh	r2, [r4, r1, lsl #1]
	cmp	r2, #0
	beq	.Lvs_bad		@ 0 would skip the window reset (meas_watch cbz r7)
	cmp	r2, #500
	bhi	.Lvs_bad
	adds	r1, r1, #1
	cmp	r1, #42
	blo	.Lvt_next
	b	.Lvs_ok
.Lvs_mon:
	ldr	r5, [r4]		@ r5 = mask
	movs	r1, #NFREQ
	bics	r0, r5, #0x3F
	bne	.Lvs_bad		@ mask bits above 5: index 6
	movs	r1, #0			@ r1 = fi
.Lvm_next:
	lsr	r0, r5, r1
	tst	r0, #1
	beq	.Lvm_nn
	add	r0, r4, r1, lsl #2
	ldr	r0, [r0, #4]		@ kV[fi] bits
	ldr	r3, =EXP_BITS
	and	r12, r0, r3
	cmp	r12, r3
	beq	.Lvs_bad		@ not finite
	vmov	s0, r0
	ldr	r0, =F_1EM6
	vmov	s1, r0
	vcmpe.f32	s0, s1
	vmrs	APSR_nzcv, fpscr
	blt	.Lvs_bad		@ below 1e-6
	vmov.f32	s1, #1.0
	vcmpe.f32	s0, s1
	vmrs	APSR_nzcv, fpscr
	bhi	.Lvs_bad		@ above 1
.Lvm_nn:
	adds	r1, r1, #1
	cmp	r1, #NFREQ
	blo	.Lvm_next
	b	.Lvs_ok
.Lvs_bias:
	movs	r1, #0
	ldrh	r2, [r4, #0]
	cmp	r2, #0
	beq	.Lvs_bad		@ limit 0
	movw	r12, #4095
	cmp	r2, r12
	bhi	.Lvs_bad
	movs	r1, #1
	ldrh	r2, [r4, #2]
	cmp	r2, #0
	bne	.Lvs_bad		@ pad not 0
.Lvs_ok:
	movs	r0, #0
	pop	{r4, r5, r6, r7, r8, pc}
.Lvs_bad:
	movs	r0, #1
	pop	{r4, r5, r6, r7, r8, pc}

@ ----------------------------------------------------------------------------
@ ocal_vs_offs - r0 = an OFFS (id 6) body of 5848 bytes. The value rules of R8b.6 item 2 (with
@   R8.4 item 3): header word K = 15, gauge index 2, u16 0; A[2] the bits of 1141.0; A[0] <=
@   2047.5; A[k] > A[k + 1] for k 0..13; A[14] >= 0.5; 1000 / A[k] < 1000 / A[k + 1] in
@   float32 for k 0..13 (the s of ocal_onodes, same vdiv) (all index 0xFFFA). Per fi (index 17 fi):
@   pad byte 0, valid bit 3 clear, without valid bit 0 neither bit 1, bit 2 (revision 10a) nor a
@   mask bit. Per entry e 0..15 (V c5 = e, I c6 = e - 8; index 17 fi + 1 + e): with its mask bit
@   A_lo < A_hi, 16 A[14] <= A_lo and A_hi <= 16 A[0] (compared as A_lo / 16, A_hi / 16, exact),
@   every one of the 28 node halfwords within -30000..30000, and with valid bit 2 (phase nodes
@   not written, R10a.8 f) every im halfword 0; without its mask bit all 60 bytes 0.
@   Every float compare rejects an unordered result (blt / ble with the operands in the reject
@   order, R6.0.3 item 2). Returns r0 = 0 when it passes, else r0 = 1 and r1 = the index.
@   Changes r2, r3, r12, s0..s4.
@ ----------------------------------------------------------------------------
	.thumb_func
	.type	ocal_vs_offs, %function
ocal_vs_offs:
	push	{r4, r5, r6, r7, r8, r9, r10, lr}
	mov	r4, r0			@ r4 = body
	movw	r1, #OX_HEAD		@ index of a header fault
	ldr	r0, [r4, #OH_KG]
	movw	r2, #OH_KGWORD
	cmp	r0, r2
	bne	.Lvo_bad		@ K, gauge index or the halfword
	ldr	r0, [r4, #OH_A + 4 * ON_GAUGE]
	ldr	r2, =F_1141
	cmp	r0, r2
	bne	.Lvo_bad		@ A[2] is not 1141.0
	vldr	s0, [r4, #OH_A]		@ A[0]
	vldr	s1, .Lvo_amax
	vcmpe.f32	s1, s0
	vmrs	APSR_nzcv, fpscr
	blt	.Lvo_bad		@ 2047.5 < A[0], or A[0] NaN
	add	r2, r4, #OH_A
	movs	r3, #ON_NODES - 1
.Lvo_dec:
	vldr	s0, [r2]		@ A[k]
	vldr	s1, [r2, #4]		@ A[k + 1]
	vcmpe.f32	s0, s1
	vmrs	APSR_nzcv, fpscr
	ble	.Lvo_bad		@ A[k] <= A[k + 1], or unordered
	adds	r2, r2, #4
	subs	r3, r3, #1
	bne	.Lvo_dec
	vmov.f32	s2, #0.5
	vcmpe.f32	s1, s2
	vmrs	APSR_nzcv, fpscr
	blt	.Lvo_bad		@ A[14] < 0.5
	@ s_k = 1000 / A[k] with the vdiv ocal_onodes uses: every s_k strictly below s_k+1, so
	@ that no difference ocal_onodes inverts is 0 (adjacent A one ulp apart can round to one s)
	ldr	r0, =F_1000
	vmov	s4, r0			@ s4 = 1000.0
	add	r2, r4, #OH_A
	movs	r3, #ON_NODES - 1
	vldr	s0, [r2]
	vdiv.f32	s2, s4, s0	@ s2 = s_0
.Lvo_sinc:
	vldr	s0, [r2, #4]		@ A[k + 1]
	vdiv.f32	s3, s4, s0	@ s3 = s_k+1
	vcmpe.f32	s3, s2
	vmrs	APSR_nzcv, fpscr
	ble	.Lvo_bad		@ s_k+1 <= s_k, or unordered
	vmov.f32	s2, s3
	adds	r2, r2, #4
	subs	r3, r3, #1
	bne	.Lvo_sinc
	vmov.f32	s2, #16.0
	vmul.f32	s3, s1, s2	@ s3 = 16 A[14] (exact: a power of 2)
	vldr	s0, [r4, #OH_A]
	vmul.f32	s4, s0, s2	@ s4 = 16 A[0]
	movs	r5, #0			@ r5 = fi
	add	r6, r4, #OH_SIZE	@ r6 = the block of fi
.Lvo_fi:
	movs	r1, #OF_IDX
	mul	r7, r5, r1		@ r7 = 17 fi
	mov	r1, r7			@ k = 0: the four bytes
	ldrb	r0, [r6, #OB_VALID]
	ldrb	r8, [r6, #OB_MV]
	ldrb	r9, [r6, #OB_MI]
	ldrb	r2, [r6, #OB_PAD]
	cmp	r2, #0
	bne	.Lvo_bad		@ the pad byte
	tst	r0, #0x08
	bne	.Lvo_bad		@ valid bit 3
	tst	r0, #1
	bne	.Lvo_on
	tst	r0, #OV_BIAS | OV_NOPH
	bne	.Lvo_bad		@ bit 1 or bit 2 without bit 0
	orrs	r2, r8, r9
	bne	.Lvo_bad		@ a mask bit without bit 0
.Lvo_on:
	orr	r8, r8, r9, lsl #8	@ r8 = the mask of entry e at bit e
	tst	r0, #OV_NOPH
	it	ne
	orrne	r8, r8, #0x10000	@ r8 bit 16: valid bit 2, every im node must be 0
	movs	r9, #0			@ r9 = e
	add	r10, r6, #OB_ENT	@ r10 = entry e
.Lvo_ent:
	adds	r1, r7, #1
	add	r1, r1, r9		@ index 17 fi + 1 + e
	lsr	r0, r8, r9
	tst	r0, #1
	beq	.Lvo_zero
	ldrh	r0, [r10, #OE_LO]
	ldrh	r2, [r10, #OE_HI]
	cmp	r0, r2
	bhs	.Lvo_bad		@ A_lo >= A_hi
	vmov	s0, r0
	vcvt.f32.u32	s0, s0
	vcmpe.f32	s0, s3
	vmrs	APSR_nzcv, fpscr
	blt	.Lvo_bad		@ A_lo < 16 A[14]
	vmov	s0, r2
	vcvt.f32.u32	s0, s0
	vcmpe.f32	s4, s0
	vmrs	APSR_nzcv, fpscr
	blt	.Lvo_bad		@ 16 A[0] < A_hi
	movw	r12, #NODE_MAX
	add	r2, r10, #OE_NODE
	movs	r3, #2 * (ON_NODES - 1)
.Lvo_node:
	ldrsh	r0, [r2], #2
	cmp	r0, r12
	bgt	.Lvo_bad		@ above 30000
	cmn	r0, r12
	blt	.Lvo_bad		@ below -30000
	tst	r3, #1
	beq	.Lvo_nre		@ r3 even: a re halfword (28 first, re and im alternate)
	tst	r8, #0x10000
	beq	.Lvo_nre		@ valid bit 2 clear: any im
	cmp	r0, #0
	bne	.Lvo_bad		@ valid bit 2: a phase node not 0
.Lvo_nre:
	subs	r3, r3, #1
	bne	.Lvo_node
	b	.Lvo_next
.Lvo_zero:
	mov	r2, r10
	movs	r3, #OE_SIZE / 4
.Lvo_z:
	ldr	r0, [r2], #4
	cmp	r0, #0
	bne	.Lvo_bad		@ an entry without its mask bit is all 0
	subs	r3, r3, #1
	bne	.Lvo_z
.Lvo_next:
	add	r10, r10, #OE_SIZE
	adds	r9, r9, #1
	cmp	r9, #16
	blo	.Lvo_ent
	addw	r6, r6, #OB_SIZE
	adds	r5, r5, #1
	cmp	r5, #NFREQ
	blo	.Lvo_fi
	movs	r0, #0
	pop	{r4, r5, r6, r7, r8, r9, r10, pc}
.Lvo_bad:
	movs	r0, #1
	pop	{r4, r5, r6, r7, r8, r9, r10, pc}
	.p2align 2
.Lvo_amax:
	.word	0x44FFF000		@ 2047.5

@ ----------------------------------------------------------------------------
@ ocal_vs_g2 - r0 = a GAIN2 (id 9) body of 1560 bytes. The value rules of R10a.8 with R10c.10,
@   per fi (index 82 fi + k):
@     k 40: e_mag and e_pha 0..3;
@     k 0..39 (zeta item k, nu item k - 32): an ln item with its magnitude bit within
@       -K_ln(e_mag)..K_ln(e_mag), without it 0; an arg item with its phase bit within
@       -K_arg(e_pha)..K_arg(e_pha), without it 0; K = 32767 for e 0..2 (so -32768 is refused),
@       K_ln(3) = 21660, K_arg(3) = 32724 (factors within id 1's bounds |ln| <= ln 2, |arg| <=
@       pi / 3 after quantisation);
@     k 41 the bias head: valid bits 1..7 clear, e 0..7, pad byte 0, without valid bit 0 no bias
@       mask bit, a zeta bias bit only where the cell has both gain bits, a nu bias bit only
@       where nu has both gain bits;
@     k 42..81 (zeta delta k - 42, nu delta k - 74): without its bias bit both bytes 0.
@   The masks themselves are free (as id 1's). Returns r0 = 0 when it passes, else r0 = 1 and
@   r1 = the index. Changes r2, r3, r12.
@ ----------------------------------------------------------------------------
	.thumb_func
	.type	ocal_vs_g2, %function
ocal_vs_g2:
	push	{r4, r5, r6, r7, r8, r9, r10, lr}
	mov	r4, r0			@ r4 = the block of fi
	movs	r5, #0			@ r5 = fi
.Lv2_fi:
	movs	r1, #G2_IDX
	mul	r9, r5, r1		@ r9 = 82 fi
	@ k 40: the exponents and the limits K_ln (r6), K_arg (r10) they give
	add	r1, r9, #G2_KEXP	@ index 82 fi + 40
	movw	r6, #G2_KI16		@ r6 = K_ln
	ldrb	r0, [r4, #G2_EM]	@ e_mag
	cmp	r0, #G2_EMAX
	bhi	.Lv2_bad		@ e_mag above 3
	it	eq
	movweq	r6, #G2_KLN3		@ e_mag 3: |ln| <= 21660
	movw	r10, #G2_KI16		@ r10 = K_arg
	ldrb	r0, [r4, #G2_EP]	@ e_pha
	cmp	r0, #G2_EMAX
	bhi	.Lv2_bad		@ e_pha above 3
	it	eq
	movweq	r10, #G2_KARG3		@ e_pha 3: |arg| <= 32724
	@ k 0..39: the items
	movs	r7, #0			@ r7 = k
.Lv2_it:
	cmp	r7, #32
	ittee	lo
	ldrlo	r2, [r4, #G2_ZM]	@ zeta: the u32 masks
	ldrlo	r3, [r4, #G2_ZP]
	ldrbhs	r2, [r4, #G2_NM]	@ nu: the u8 masks
	ldrbhs	r3, [r4, #G2_NP]
	and	r0, r7, #31		@ the bit: k (zeta) or k - 32 (nu)
	lsrs	r2, r2, r0		@ r2 bit 0: the magnitude bit of item k
	lsrs	r3, r3, r0		@ r3 bit 0: the phase bit of item k
	add	r0, r4, r7, lsl #2	@ r0 = block + 4 k
	ldrsh	r12, [r0, #G2_IT]	@ r12 = ln item
	ldrsh	r0, [r0, #G2_IT + 2]	@ r0 = arg item
	add	r1, r9, r7		@ index 82 fi + k
	tst	r2, #1
	bne	.Lv2_lnb
	cmp	r12, #0
	bne	.Lv2_bad		@ an ln item without its magnitude bit
	b	.Lv2_arg
.Lv2_lnb:
	cmp	r12, r6
	bgt	.Lv2_bad		@ above K_ln
	cmn	r12, r6
	blt	.Lv2_bad		@ below -K_ln
.Lv2_arg:
	tst	r3, #1
	bne	.Lv2_argb
	cmp	r0, #0
	bne	.Lv2_bad		@ an arg item without its phase bit
	b	.Lv2_inx
.Lv2_argb:
	cmp	r0, r10
	bgt	.Lv2_bad		@ above K_arg
	cmn	r0, r10
	blt	.Lv2_bad		@ below -K_arg
.Lv2_inx:
	adds	r7, r7, #1
	cmp	r7, #40
	blo	.Lv2_it
	@ k 41: the bias head
	add	r1, r9, #G2_KBH		@ index 82 fi + 41
	ldrb	r0, [r4, #G2_BV]	@ r0 = valid byte
	bics	r2, r0, #1
	bne	.Lv2_bad		@ valid bits 1..7
	ldrb	r2, [r4, #G2_BE]
	cmp	r2, #G2_BEMAX
	bhi	.Lv2_bad		@ e above 7
	ldrb	r2, [r4, #G2_BPAD]
	cmp	r2, #0
	bne	.Lv2_bad		@ the pad byte
	ldrb	r7, [r4, #G2_BNM]	@ r7 = nu bias mask
	ldr	r8, [r4, #G2_BZM]	@ r8 = zeta bias mask
	tst	r0, #1
	bne	.Lv2_bon
	orrs	r2, r7, r8
	bne	.Lv2_bad		@ a bias bit without valid bit 0
.Lv2_bon:
	ldr	r2, [r4, #G2_ZM]
	ldr	r3, [r4, #G2_ZP]
	ands	r2, r2, r3		@ zeta cells with both gain bits
	bics	r2, r8, r2
	bne	.Lv2_bad		@ a zeta bias bit without both gain bits
	ldrb	r2, [r4, #G2_NM]
	ldrb	r3, [r4, #G2_NP]
	ands	r2, r2, r3		@ nu with both gain bits
	bics	r2, r7, r2
	bne	.Lv2_bad		@ a nu bias bit without both gain bits
	@ k 42..81: a delta without its bias bit is 0
	movs	r6, #0			@ r6 = j (the limits are no longer needed for this fi)
.Lv2_bi:
	add	r1, r9, #G2_KBD
	add	r1, r1, r6		@ index 82 fi + 42 + j
	cmp	r6, #32
	ite	lo
	movlo	r2, r8			@ zeta delta j: the zeta bias mask
	movhs	r2, r7			@ nu delta j - 32: the nu bias mask
	and	r0, r6, #31
	lsrs	r2, r2, r0
	tst	r2, #1
	bne	.Lv2_bn			@ with its bit: any i8 pair
	add	r0, r4, r6, lsl #1
	ldrh	r0, [r0, #G2_BD]	@ both bytes of delta j
	cmp	r0, #0
	bne	.Lv2_bad		@ a delta without its bias bit
.Lv2_bn:
	adds	r6, r6, #1
	cmp	r6, #40
	blo	.Lv2_bi
	addw	r4, r4, #G2_LEN
	adds	r5, r5, #1
	cmp	r5, #NFREQ
	blo	.Lv2_fi
	movs	r0, #0
	pop	{r4, r5, r6, r7, r8, r9, r10, pc}
.Lv2_bad:
	movs	r0, #1
	pop	{r4, r5, r6, r7, r8, r9, r10, pc}

@ ----------------------------------------------------------------------------
@ ocal_g2bias - r0 = a GAIN2 body that passed ocal_vs_g2, r1 = the OFFS body of the same body or
@   0. The write's bias rule (R10a.8): a fi whose bias valid bit 0 is set needs an id 6 with valid
@   bit 1 (0.5 V allowed) at fi. Returns r0 = 0 when it holds, else r0 = 1 and r1 = the first fi
@   that breaks it. Changes r2, r3.
@ ----------------------------------------------------------------------------
	.thumb_func
	.type	ocal_g2bias, %function
ocal_g2bias:
	movs	r2, #0			@ r2 = fi
.Lgb_fi:
	ldrb	r3, [r0, #G2_BV]
	tst	r3, #1
	beq	.Lgb_next		@ no bias correction at fi
	cmp	r1, #0
	beq	.Lgb_no			@ no id 6 in the body
	movw	r3, #OB_SIZE
	mla	r3, r2, r3, r1		@ r3 = OFFS body + 964 fi
	ldrb	r3, [r3, #OH_SIZE + OB_VALID]	@ the id-6 valid byte of fi
	tst	r3, #OV_BIAS
	beq	.Lgb_no			@ id 6 does not allow 0.5 V at fi
.Lgb_next:
	addw	r0, r0, #G2_LEN
	adds	r2, r2, #1
	cmp	r2, #NFREQ
	blo	.Lgb_fi
	movs	r0, #0
	bx	lr
.Lgb_no:
	mov	r1, r2
	movs	r0, #1
	bx	lr

@ ----------------------------------------------------------------------------
@ ocal_xmask - r0 = an OFFS body, r1 = a gain body, r2 = its format (SID_GAIN: 332-byte id-1
@   blocks, SID_GAIN2: 260-byte id-9 blocks; the masks lie at the same offsets in both), both
@   passed their value rules. The cross-mask rule (R8.4 item 2): for every fi, every mV bit c5
@   needs both nu bits of c5 in the gain section at fi, and every mI bit c6 needs some c8 0..3
@   whose zeta[c8][c6] has both bits. Returns r0 = 0 when it holds, else 1. Changes r1..r3, r12.
@ ----------------------------------------------------------------------------
	.thumb_func
	.type	ocal_xmask, %function
ocal_xmask:
	push	{r4, r5, r6, lr}
	movw	r5, #GE_SIZE		@ r5 = the block size of the format
	cmp	r2, #SID_GAIN2
	it	eq
	movweq	r5, #G2_LEN
	add	r0, r0, #OH_SIZE	@ r0 = the OFFS block of fi
	movs	r2, #NFREQ
.Lxm_fi:
	ldr	r3, [r1, #GE_ZM]
	ldr	r12, [r1, #GE_ZP]
	and	r3, r3, r12		@ zeta cells with both bits, bit 8 c8 + c6
	orr	r3, r3, r3, lsr #16
	orr	r3, r3, r3, lsr #8
	and	r3, r3, #0xFF		@ bit c6: some c8 has the cell
	ldrb	r12, [r0, #OB_MI]
	bics	r12, r12, r3
	bne	.Lxm_no			@ an mI bit without a zeta cell
	ldrb	r3, [r1, #GE_NM]
	ldrb	r12, [r1, #GE_NP]
	and	r3, r3, r12		@ nu with both bits, bit c5
	ldrb	r4, [r0, #OB_MV]
	bics	r4, r4, r3
	bne	.Lxm_no			@ an mV bit without its nu
	addw	r0, r0, #OB_SIZE
	add	r1, r1, r5		@ the gain block of the next fi
	subs	r2, r2, #1
	bne	.Lxm_fi
	movs	r0, #0
	pop	{r4, r5, r6, pc}
.Lxm_no:
	movs	r0, #1
	pop	{r4, r5, r6, pc}		@ (r6 pushed for an 8-byte aligned frame)

@ ----------------------------------------------------------------------------
@ ocal_validate - r0 = staged body, r1 = its length (8..0x1FA0, multiple of 4). The value rules for a
@   write: the sections cover the body exactly, ids strictly ascending, each length a multiple
@   of 4, a known id (0..6, 9) with exactly its length (ids 7, 8 and above 9 are kept as they
@   are), then the value rules of every known section; an id 9 after an id 1 (revision 10a: a
@   body holds one gain format): id 9, index 0xFFF9; after the walk (revision 10a) the bias rule
@   of ocal_g2bias (id 9, index 82 fi + 41), then (revision 8) the pair rule (an id-6 section
@   needs an id-1 or id-9 section: id 6, index 0xFFFC) and the cross-mask rule of ocal_xmask
@   against that gain section (id 6, index 0xFFFB).
@   Returns r0 = 0 when it passes; else r0 = 1, r1 = section id (0xFF: a header that crosses
@   the end), r2 = entry index (0xFFFF for a structure fault, else as ocal_validate_section).
@   Changes r3, r12, s0..s4.
@ ----------------------------------------------------------------------------
	.global	ocal_validate
	.thumb_func
	.type	ocal_validate, %function
ocal_validate:
	push	{r4, r5, r6, r7, r8, r9, r10, lr}
	mov	r4, r0			@ r4 = body
	mov	r5, r1			@ r5 = length
	movs	r6, #0			@ r6 = o
	mvn	r7, #0			@ r7 = previous id
	movs	r9, #0			@ r9 = the gain body (id 1 or id 9), 0 none; its id is the
					@ halfword at r9 - 4
	movs	r10, #0			@ r10 = the OFFS body, 0 none
.Lva_next:
	cmp	r6, r5
	bhs	.Lva_walked		@ every byte covered
	movs	r1, #0xFF
	adds	r0, r6, #4
	cmp	r0, r5
	bhi	.Lva_struct		@ a header that crosses the end
	ldrh	r1, [r4, r6]		@ r1 = id
	add	r2, r4, r6
	ldrh	r8, [r2, #2]		@ r8 = s
	tst	r8, #3
	bne	.Lva_struct
	add	r0, r0, r8		@ o + 4 + s
	cmp	r0, r5
	bhi	.Lva_struct
	cmp	r1, r7
	ble	.Lva_struct		@ not strictly ascending
	mov	r7, r1
	cmp	r1, #SID_WALK
	bhi	.Lva_skip		@ unknown id: kept as it is
	ldr	r3, =ocal_lens
	ldrh	r3, [r3, r1, lsl #1]	@ r3 = the length of the id, 0 not known
	cmp	r3, #0
	beq	.Lva_skip		@ ids 7, 8: unknown, kept as they are
	cmp	r8, r3
	bne	.Lva_struct
	mov	r0, r1
	add	r1, r4, r6
	adds	r1, r1, #4		@ r1 = the section body
	cmp	r0, #SID_OFFS
	it	eq
	moveq	r10, r1
	cmp	r0, #SID_GAIN
	beq	.Lva_gain
	cmp	r0, #SID_GAIN2
	bne	.Lva_val
.Lva_gain:
	cmp	r9, #0
	bne	.Lva_both		@ id 9 after id 1 (ascending ids: only this order)
	mov	r9, r1
.Lva_val:
	bl	ocal_validate_section
	cmp	r0, #0
	bne	.Lva_value
.Lva_skip:
	add	r6, r6, r8
	adds	r6, r6, #4
	b	.Lva_next
.Lva_walked:
	@ id 9's bias rule: bias valid at fi needs id 6 with valid bit 1 at fi
	cmp	r9, #0
	beq	.Lva_offs		@ no gain section
	ldrh	r0, [r9, #-4]		@ r0 = the gain section's id
	cmp	r0, #SID_GAIN2
	bne	.Lva_offs		@ id 1: no bias block
	mov	r0, r9
	mov	r1, r10
	bl	ocal_g2bias		@ r0 = 0 holds, else r1 = fi
	cmp	r0, #0
	beq	.Lva_offs
	movs	r2, #G2_IDX
	mul	r2, r1, r2
	adds	r2, r2, #G2_KBH		@ index 82 fi + 41: the bias head of fi
	movs	r1, #SID_GAIN2
	b	.Lva_bad
.Lva_offs:
	cmp	r10, #0
	beq	.Lva_ok			@ no OFFS section
	movs	r1, #SID_OFFS
	movw	r2, #OX_PAIR
	cmp	r9, #0
	beq	.Lva_bad		@ id 6 without id 1 or id 9
	mov	r0, r10
	mov	r1, r9
	ldrh	r2, [r9, #-4]		@ r2 = the gain format (1 or 9)
	bl	ocal_xmask
	movs	r1, #SID_OFFS
	movw	r2, #OX_XMASK
	cmp	r0, #0
	bne	.Lva_bad		@ a mask bit of id 6 without its gain bits
	b	.Lva_ok
.Lva_both:
	movs	r1, #SID_GAIN2		@ the section: id 9
	movw	r2, #OX_BOTH
	b	.Lva_bad
.Lva_value:
	mov	r2, r1			@ the entry index
	and	r1, r7, #0xFF		@ the section id
	b	.Lva_bad
.Lva_struct:
	and	r1, r1, #0xFF
	movw	r2, #0xFFFF
.Lva_bad:
	movs	r0, #1
	pop	{r4, r5, r6, r7, r8, r9, r10, pc}
.Lva_ok:
	movs	r0, #0
	pop	{r4, r5, r6, r7, r8, r9, r10, pc}

@ ----------------------------------------------------------------------------
@ ocal_find - r0 = a body that passed ocal_validate, r1 = its length, r2 = id -> r0 = the
@   section body of that id, or 0. Changes r1..r3, r12.
@ ----------------------------------------------------------------------------
	.thumb_func
	.type	ocal_find, %function
ocal_find:
	add	r1, r1, r0		@ r1 = end
.Lfd_next:
	adds	r3, r0, #4
	cmp	r3, r1
	bhi	.Lfd_none
	ldrh	r12, [r0, #0]
	cmp	r12, r2
	beq	.Lfd_hit
	ldrh	r12, [r0, #2]
	add	r0, r3, r12		@ the next header
	b	.Lfd_next
.Lfd_hit:
	mov	r0, r3
	bx	lr
.Lfd_none:
	movs	r0, #0
	bx	lr

	.ltorg

@ ============================================================================
@ Short / open CRC and OF_RETAKE
@ ============================================================================

@ ----------------------------------------------------------------------------
@ ocal_shopen_crc - r0 = CRC-32 of the user table's short (type 0) and open (type 11) entries:
@   for each point p = 3 fi + li (0..14, entry at 0x20000B20 + 0x30 p, which is the
@   0x2000057C + 0x5A4 + 0x90 fi + 0x30 li) the four words magnitude t0,
@   magnitude t11, phase t0, phase t11 (+0, +0x2C, +0x2D0, +0x2FC), 60 words in that order.
@   Reads RAM only. Changes r1..r3, r12.
@ ----------------------------------------------------------------------------
	.global	ocal_shopen_crc
	.thumb_func
	.type	ocal_shopen_crc, %function
ocal_shopen_crc:
	push	{r4, r5, r6, lr}
	mvn	r6, #0			@ r6 = CRC register
	ldr	r4, =V_USER_TAB
	movs	r5, #15
.Lso_pt:
	mov	r0, r6
	mov	r1, r4
	movs	r2, #4
	bl	own_crc32_update
	add	r1, r4, #UT_OPEN
	movs	r2, #4
	bl	own_crc32_update
	add	r1, r4, #UT_PHASE
	movs	r2, #4
	bl	own_crc32_update
	add	r1, r4, #UT_PHASE + UT_OPEN
	movs	r2, #4
	bl	own_crc32_update
	mov	r6, r0
	adds	r4, r4, #0x30
	subs	r5, r5, #1
	bne	.Lso_pt
	mvns	r0, r6
	pop	{r4, r5, r6, pc}

@ ----------------------------------------------------------------------------
@ ocal_retake - r0 = 1 when OF_RETAKE holds: the active record has a gain section in use (id 1
@   or, revision 10a, id 9: OCS_GFMT not 0) and its stored short / open CRC (+0x1C) equals
@   ocal_shopen_crc now; else 0. Changes r1..r3, r12.
@ ----------------------------------------------------------------------------
	.thumb_func
	.type	ocal_retake, %function
ocal_retake:
	push	{r4, lr}
	ldr	r4, =OWN_OCAL
	ldr	r0, [r4, #OCS_GFMT]	@ 0: no gain section in use
	cmp	r0, #0
	beq	.Lrt_no
	ldr	r0, [r4, #OCS_ACT]
	cmp	r0, #1
	bhi	.Lrt_no
	bl	ocal_shopen_crc
	ldr	r1, [r4, #OCS_ACT]
	ldr	r2, =OCAL_BASE
	add	r2, r2, r1, lsl #13
	ldr	r2, [r2, #RH_SOCRC]
	cmp	r0, r2
	bne	.Lrt_no
	movs	r0, #1
	pop	{r4, pc}
.Lrt_no:
	movs	r0, #0
	pop	{r4, pc}

@ ----------------------------------------------------------------------------
@ ocal_flags - r0 = the OCAL_INFO flags: the load flags plus OF_RETAKE (ocal_retake), OF_LOCK,
@   OF_XFER and OF_TRACE (trace not idle). Changes r1..r3, r12.
@ ----------------------------------------------------------------------------
	.global	ocal_flags
	.thumb_func
	.type	ocal_flags, %function
ocal_flags:
	push	{r4, lr}
	ldr	r4, =OWN_OCAL
	bl	ocal_retake
	ldr	r1, [r4, #OCS_FLAGS]
	cmp	r0, #0
	it	ne
	orrne	r1, r1, #OF_RETAKE
	ldr	r0, [r4, #OCS_LOCK]
	cmp	r0, #0
	it	ne
	orrne	r1, r1, #OF_LOCK
	ldr	r0, [r4, #OCS_XON]
	cmp	r0, #0
	it	ne
	orrne	r1, r1, #OF_XFER
	ldr	r0, [r4, #OCS_TST]
	cmp	r0, #0
	it	ne
	orrne	r1, r1, #OF_TRACE
	mov	r0, r1
	pop	{r4, pc}

@ ----------------------------------------------------------------------------
@ ocal_meas_flags - r0 = MEASURE byte 65: bit 0 the gain was applied at the last
@   publish, bit 1 GAIN present for its frequency but not applied at its cell, bit 2 lock
@   active, bit 3 OF_RETAKE; revision 8 (OCS_GFL bits 4..6 of the last publish, ocal_gain):
@   bit 4 the amplitude correction of id 6 applied, bit 5 id 6 covers the frequency but not
@   this reading (zeta nu with the reference term, no amplitude correction), bit 6 the class
@   of the published window (1 resolved), set only where the gain is applied at the cell and
@   id 6 covers the frequency (ocal_offs runs only after the GAIN masks passed; elsewhere
@   bits 4..7 are 0); revision 10a: bit 7 with bit 4 when id 6's valid byte of the frequency
@   has bit 2 (phase nodes not written: the magnitude part of d applied, R10a.8 f).
@   Changes r1..r3, r12.
@ ----------------------------------------------------------------------------
	.global	ocal_meas_flags
	.thumb_func
	.type	ocal_meas_flags, %function
ocal_meas_flags:
	push	{r4, lr}
	ldr	r4, =OWN_OCAL
	bl	ocal_retake
	lsls	r0, r0, #3		@ bit 3
	ldr	r1, [r4, #OCS_GFL]
	and	r1, r1, #0xF3		@ bits 0, 1, 4, 5, 6, 7
	orrs	r0, r0, r1
	ldr	r1, [r4, #OCS_LOCK]
	cmp	r1, #0
	it	ne
	orrne	r0, r0, #4
	pop	{r4, pc}

	.ltorg

@ ============================================================================
@ Values for meas.s and cmd.s
@ ============================================================================

@ ----------------------------------------------------------------------------
@ ocal_freq_index - r0 = the index fi 0..5 of the frequency word 0x20001144, 0xFF when it is
@   none of the six. Changes r1, r2, r12 (keeps r3).
@ ----------------------------------------------------------------------------
	.global	ocal_freq_index
	.thumb_func
	.type	ocal_freq_index, %function
ocal_freq_index:
	ldr	r1, =V_FREQ
	ldr	r1, [r1]
	ldr	r2, =ocal_freqs
	movs	r0, #0
.Lfi_next:
	ldr	r12, [r2, r0, lsl #2]
	cmp	r12, r1
	beq	.Lfi_out
	adds	r0, r0, #1
	cmp	r0, #NFREQ
	blo	.Lfi_next
	movs	r0, #0xFF
.Lfi_out:
	bx	lr

@ ----------------------------------------------------------------------------
@ ocal_settle - r0 = change kind 0..6 (0 restart, 1 frequency, 2 level, 3 bias, 4 speed,
@   5 screen, 6 range or gain code) -> r0 = its settle time in ms: SETTLE[kind][fi] of the
@   frequency set now; the defaults 26 (kinds 0..4) / 5 (kinds 5, 6) when the frequency is
@   none of the six (F8). Values are 1..500 (2.4). Changes r1, r2, r12 (keeps r3).
@ ----------------------------------------------------------------------------
	.global	ocal_settle
	.thumb_func
	.type	ocal_settle, %function
ocal_settle:
	push	{r4, lr}
	mov	r4, r0			@ r4 = kind
	bl	ocal_freq_index
	cmp	r0, #NFREQ
	bhs	.Lse_def
	movs	r1, #NFREQ
	mla	r0, r4, r1, r0		@ 6 kind + fi
	ldr	r1, =OWN_OCAL
	ldr	r1, [r1, #OCS_SETTLE]
	ldrh	r0, [r1, r0, lsl #1]
	pop	{r4, pc}
.Lse_def:
	movs	r0, #26
	cmp	r4, #5
	it	hs
	movhs	r0, #5
	pop	{r4, pc}

@ ----------------------------------------------------------------------------
@ ocal_clip - S4.5: r0 = bit 0 when ADC1 (V) is saturated, bit 1 ADC2 (I): max
@   >= CLIP[channel][code].hi or min <= .lo, with code c5 (0x200011C5) for V and c6
@   (0x200011C6) for I and the extremes of the last peak scans (0x200011CA / CC, 0x200011D2 /
@   D4). A code above 7 takes 0 / 4095. With the default table this is the stage-1 test. Reads
@   RAM only. Changes r1..r3, r12.
@ ----------------------------------------------------------------------------
	.global	ocal_clip
	.thumb_func
	.type	ocal_clip, %function
ocal_clip:
	push	{r4, r5, r6, lr}
	ldr	r4, =OWN_OCAL
	ldr	r4, [r4, #OCS_CLIP]	@ r4 = table [channel][code] {lo, hi}
	ldr	r5, =V_C5B
	movs	r6, #0			@ r6 = result
	ldrb	r0, [r5, #0]		@ c5
	ldrh	r1, [r5, #V_MAX1 - V_C5B]	@ 0x200011CA ADC1 max
	ldrh	r2, [r5, #V_MAX1 + 2 - V_C5B]	@ 0x200011CC ADC1 min
	ldr	r3, =4095 << 16		@ lo 0, hi 4095
	cmp	r0, #8
	it	lo
	ldrlo	r3, [r4, r0, lsl #2]
	uxth	r0, r3			@ lo
	lsrs	r3, r3, #16		@ hi
	cmp	r1, r3
	it	hs
	orrhs	r6, r6, #1
	cmp	r2, r0
	it	ls
	orrls	r6, r6, #1
	ldrb	r0, [r5, #V_C6B - V_C5B]	@ c6
	ldrh	r1, [r5, #V_MAX1 + 8 - V_C5B]	@ 0x200011D2 ADC2 max
	ldrh	r2, [r5, #V_MAX1 + 10 - V_C5B]	@ 0x200011D4 ADC2 min
	ldr	r3, =4095 << 16
	cmp	r0, #8
	itt	lo
	addlo	r0, r0, #8		@ channel 1 entries follow the 8 of channel 0
	ldrlo	r3, [r4, r0, lsl #2]
	uxth	r0, r3
	lsrs	r3, r3, #16
	cmp	r1, r3
	it	hs
	orrhs	r6, r6, #2
	cmp	r2, r0
	it	ls
	orrls	r6, r6, #2
	mov	r0, r6
	pop	{r4, r5, r6, pc}

@ ----------------------------------------------------------------------------
@ ocal_bias_limit - r0 = the S4.4 DC-midpoint limit in counts (BIAS section, default 4).
@   Changes r1.
@ ----------------------------------------------------------------------------
	.global	ocal_bias_limit
	.thumb_func
	.type	ocal_bias_limit, %function
ocal_bias_limit:
	ldr	r1, =OWN_OCAL
	ldr	r1, [r1, #OCS_BIAS]
	ldrh	r0, [r1]
	bx	lr

@ ----------------------------------------------------------------------------
@ ocal_locked - r0 = the lock word (c5 | c6 << 8 | c8 << 16 | 1 << 24), 0 when not locked.
@ ocal_gain_on - r0 = 1 when the last publish applied the gain (MEASURE flags bit 0), else 0.
@ Both change r1 only.
@ ----------------------------------------------------------------------------
	.global	ocal_locked
	.thumb_func
	.type	ocal_locked, %function
ocal_locked:
	ldr	r1, =OWN_OCAL
	ldr	r0, [r1, #OCS_LOCK]
	bx	lr

	.global	ocal_gain_on
	.thumb_func
	.type	ocal_gain_on, %function
ocal_gain_on:
	ldr	r1, =OWN_OCAL
	ldr	r0, [r1, #OCS_GFL]
	and	r0, r0, #1
	bx	lr

@ ----------------------------------------------------------------------------
@ ocal_gain - S4.3 at meas_publish, after the quotient, on the path that publishes
@   (not under hold, not during the S4.4 wait). First the monitor snapshot of section 5 from
@   the raw record of this window (window number, codes, A_V, A_I, |zeta| = |nu| = 1, the
@   frequency index, OCS_MOK = 1). Then, when the GAIN pointer is set, fi is one of the six,
@   GAIN holds some cell of fi with all four bits (OCS_GFREQ) and the cell (c8, c6, c5) of the
@   codes 0x200011C8 / C6 / C5 has its zeta magnitude and phase bits and its nu magnitude and
@   phase bits: s0 / s1 = zeta nu (complex product), the snapshot's |zeta| / |nu| set, flags
@   bit 0 (applied), r0 = 1. GAIN present for fi but not this cell: flags bit 1, r0 = 0.
@   Otherwise flags 0, r0 = 0. Revision 8: with the gain applied and an id-6 section in use
@   that covers fi (OCS_OFF, OCS_OFREQ bit fi), ocal_offs: s0 / s1 = (zeta g_I)(nu g_V) with
@   flags bit 4, or zeta nu with flags bit 5 when a test of the reading fails, in both cases
@   times the reference-channel term, and flags bit 6 = the window's class; OCS_MZN / OCS_MNU
@   then |zeta g_I| / |nu g_V| (bit 4). Without id 6 for fi every result is the one above,
@   bit-identical, bits 4..6 clear.
@   Revision 10a (R10a.8, R10c.10): with id 9 in use (OCS_GFMT 9) the masks are the same and
@   the cell's items are read as ln zeta = (i16 << e_mag) x 4e-6 + j (i16 << e_pha) x 4e-6 and ln
@   nu likewise (each shifted integer exact in float32, one rounding by the product); without id 6
@   for fi ocal_g2only gives F = exp(ln zeta + ln nu) and |zeta| = exp(Re ln zeta), |nu| =
@   exp(Re ln nu) (ocal_cexp); with id 6 for fi ocal_offs applies the same tests and, inside,
@   F = exp(ln zeta + ln nu + d_I - d_V [+ the bias deltas]) in one ocal_cexp. Flags as above.
@   Changes r1..r3, r12, s0..s3, s8..s15; keeps s4..s7 (meas.s holds the quotient there) and
@   s16..s31.
@ ----------------------------------------------------------------------------
	.global	ocal_gain
	.thumb_func
	.type	ocal_gain, %function
ocal_gain:
	push	{r4, r5, r6, lr}
	ldr	r4, =OWN_OCAL
	ldr	r0, [r4, #OCS_RAW + RW_WIN]
	str	r0, [r4, #OCS_MSEQ]
	ldr	r0, [r4, #OCS_RAW + RW_C5]	@ c5, c6, c8, lock bytes
	bic	r0, r0, #0xFF000000
	str	r0, [r4, #OCS_MCODES]
	ldr	r0, [r4, #OCS_RAW + RW_AV]
	str	r0, [r4, #OCS_MAV]
	ldr	r0, [r4, #OCS_RAW + RW_AI]
	str	r0, [r4, #OCS_MAI]
	ldr	r0, =F_ONE
	str	r0, [r4, #OCS_MZN]
	str	r0, [r4, #OCS_MNU]
	movs	r0, #1
	str	r0, [r4, #OCS_MOK]
	bl	ocal_freq_index
	str	r0, [r4, #OCS_MFI]
	mov	r6, r0			@ r6 = fi
	movs	r5, #0			@ r5 = flags bits 0 / 1 (4..7: ocal_offs)
	cmp	r0, #NFREQ
	bhs	.Lgn_out		@ F8: no gain outside the list
	ldr	r2, [r4, #OCS_GFREQ]
	lsrs	r2, r2, r0
	tst	r2, #1
	beq	.Lgn_out		@ no calibrated cell at fi (OCS_GFREQ 0: no gain in use)
	ldr	r1, [r4, #OCS_GAIN]	@ r1 = the id-1 body (format 1)
	movw	r2, #GE_SIZE		@ r2 = its block size
	ldr	r3, [r4, #OCS_GFMT]
	cmp	r3, #SID_GAIN2
	itt	eq
	ldreq	r1, [r4, #OCS_G2]	@ format 9: the id-9 body
	movweq	r2, #G2_LEN		@ and its block size
	mla	r1, r0, r2, r1		@ r1 = the entry of fi
	movs	r5, #2			@ present, not (yet) applied
	ldr	r3, [r4, #OCS_RAW + RW_C5]
	uxtb	r0, r3			@ r0 = c5
	ubfx	r2, r3, #8, #8		@ r2 = c6
	ubfx	r3, r3, #16, #8		@ r3 = c8
	cmp	r0, #8
	bhs	.Lgn_out
	cmp	r2, #8
	bhs	.Lgn_out
	cmp	r3, #4
	bhs	.Lgn_out
	add	r2, r2, r3, lsl #3	@ r2 = 8 c8 + c6
	ldr	r3, [r1, #GE_ZM]
	ldr	r12, [r1, #GE_ZP]
	and	r3, r3, r12
	lsrs	r3, r3, r2
	tst	r3, #1
	beq	.Lgn_out		@ zeta not identified in both parts
	ldrb	r3, [r1, #GE_NM]
	ldrb	r12, [r1, #GE_NP]
	and	r3, r3, r12
	lsrs	r3, r3, r0
	tst	r3, #1
	beq	.Lgn_out		@ nu not identified in both parts
	ldr	r3, [r4, #OCS_GFMT]
	cmp	r3, #SID_GAIN2
	beq	.Lgn_g2			@ id 9: the logarithms
	add	r2, r1, r2, lsl #3
	vldr	s0, [r2, #GE_ZETA]	@ zeta re
	vldr	s1, [r2, #GE_ZETA + 4]	@ zeta im
	add	r0, r1, r0, lsl #3
	vldr	s2, [r0, #GE_NU]	@ nu re
	vldr	s3, [r0, #GE_NU + 4]	@ nu im
	vmul.f32	s8, s0, s0
	vmla.f32	s8, s1, s1
	vsqrt.f32	s8, s8
	vstr	s8, [r4, #OCS_MZN]	@ |zeta|
	vmul.f32	s9, s2, s2
	vmla.f32	s9, s3, s3
	vsqrt.f32	s9, s9
	vstr	s9, [r4, #OCS_MNU]	@ |nu|
	vmul.f32	s10, s0, s2
	vmls.f32	s10, s1, s3	@ Re zeta nu
	vmul.f32	s11, s0, s3
	vmla.f32	s11, s1, s2	@ Im zeta nu
	movs	r5, #1			@ applied
	ldr	r0, [r4, #OCS_OFF]
	cmp	r0, #0
	beq	.Lgn_f			@ no id 6 in use: zeta nu as before revision 8
	ldr	r1, [r4, #OCS_OFREQ]
	lsrs	r1, r1, r6
	tst	r1, #1
	beq	.Lgn_f			@ id 6 does not cover fi
	mov	r1, r6
	movs	r2, #0			@ format 1: no id-9 block
	bl	ocal_offs		@ s10 / s11 = F, r0 = flags bits 4..7
	orrs	r5, r5, r0
.Lgn_f:
	vmov.f32	s0, s10
	vmov.f32	s1, s11
.Lgn_out:
	str	r5, [r4, #OCS_GFL]
	and	r0, r5, #1
	pop	{r4, r5, r6, pc}
	@ id 9 (r0 = c5, r1 = the block of fi, r2 = k = 8 c8 + c6, r6 = fi): the cell's logarithms
.Lgn_g2:
	add	r3, r1, r2, lsl #2	@ r3 = block + 4 k: zeta item k at + G2_IT
	add	r0, r1, r0, lsl #2	@ r0 = block + 4 c5: nu item c5 at + G2_NUIT
	ldrb	r12, [r1, #G2_EM]	@ r12 = e_mag (0..3)
	ldrsh	r2, [r3, #G2_IT]	@ ln |zeta| item
	lsl	r2, r2, r12		@ x 2^e_mag (|item| <= 32767: fits 18 bits)
	vmov	s0, r2
	ldrsh	r2, [r0, #G2_NUIT]	@ ln |nu| item
	lsl	r2, r2, r12
	vmov	s2, r2
	ldrb	r12, [r1, #G2_EP]	@ r12 = e_pha (0..3)
	ldrsh	r2, [r3, #G2_IT + 2]	@ arg zeta item
	lsl	r2, r2, r12		@ x 2^e_pha
	vmov	s1, r2
	ldrsh	r2, [r0, #G2_NUIT + 2]	@ arg nu item
	lsl	r2, r2, r12
	vmov	s3, r2
	vcvt.f32.s32	s0, s0		@ exact (below 2^24)
	vcvt.f32.s32	s1, s1
	vcvt.f32.s32	s2, s2
	vcvt.f32.s32	s3, s3
	vldr	s8, .Lgn_k4e6		@ 4e-6
	vmul.f32	s0, s0, s8	@ Re ln zeta
	vmul.f32	s1, s1, s8	@ Im ln zeta
	vmul.f32	s2, s2, s8	@ Re ln nu
	vmul.f32	s3, s3, s8	@ Im ln nu
	movs	r5, #1			@ applied
	mov	r2, r1			@ r2 = the id-9 block of fi (ocal_offs: the bias block)
	ldr	r0, [r4, #OCS_OFF]
	cmp	r0, #0
	beq	.Lgn_g2o		@ no id 6 in use
	ldr	r1, [r4, #OCS_OFREQ]
	lsrs	r1, r1, r6
	tst	r1, #1
	beq	.Lgn_g2o		@ id 6 does not cover fi
	mov	r1, r6
	bl	ocal_offs		@ s10 / s11 = F, the monitors, r0 = flags bits 4..7
	orrs	r5, r5, r0
	b	.Lgn_f
.Lgn_g2o:
	bl	ocal_g2only		@ s10 / s11 = exp(ln zeta + ln nu), the monitors
	b	.Lgn_f
	.p2align 2
.Lgn_k4e6:
	.word	F_4EM6			@ 4e-6 (nearest float)

@ ----------------------------------------------------------------------------
@ ocal_g2only - the id-9 gains alone (no id 6 for fi, or a test of ocal_offs failed): s0 / s1 =
@   ln zeta, s2 / s3 = ln nu. OCS_MZN = Re exp(Re ln zeta + 0 j), OCS_MNU = Re exp(Re ln nu + 0 j)
@   (= |zeta|, |nu|), s10 / s11 = F = exp(ln zeta + ln nu) (re and im each one vadd, then
@   ocal_cexp). Changes r0, r1, s0..s3, s8, s9, s12..s15.
@ ----------------------------------------------------------------------------
	.thumb_func
	.type	ocal_g2only, %function
ocal_g2only:
	push	{r4, lr}
	ldr	r4, =OWN_OCAL
	vadd.f32	s8, s0, s2	@ Re v = Re ln zeta + Re ln nu
	vadd.f32	s9, s1, s3	@ Im v
	vmov.f32	s10, s2		@ keep Re ln nu (ocal_cexp writes s2 / s3)
	movs	r0, #0
	vmov	s1, r0			@ +0.0: the real exponential
	bl	ocal_cexp		@ s2 = exp(Re ln zeta)
	vstr	s2, [r4, #OCS_MZN]	@ |zeta|
	vmov.f32	s0, s10		@ Re ln nu (s1 still +0.0)
	bl	ocal_cexp
	vstr	s2, [r4, #OCS_MNU]	@ |nu|
	vmov.f32	s0, s8
	vmov.f32	s1, s9
	bl	ocal_cexp		@ s2 / s3 = exp(v)
	vmov.f32	s10, s2
	vmov.f32	s11, s3		@ F
	pop	{r4, pc}

@ ----------------------------------------------------------------------------
@ ocal_offs - the amplitude correction of id 6 (OWN_CAL_DESIGN.md R8.5 item 3 with R8b.6
@   item 3, R8c.4, R8c.6 items 5, 6) for the window of the raw record OCS_RAW, called by
@   ocal_gain with the gain applied: r0 = the OFFS body in use, r1 = fi (OCS_OFREQ bit fi set),
@   r2 = 0 with id 1 in use: s0 / s1 = zeta, s2 / s3 = nu, s10 / s11 = zeta nu; r2 = the id-9
@   block of fi with id 9 in use (revision 10a): s0 / s1 = ln zeta, s2 / s3 = ln nu. The tests,
@   in this order; the first that fails leaves F = zeta nu (id 9: ocal_g2only) and flags bit 5:
@     1. the bias word V_BIAS is 0.0 (tab_bias entry 0), or 0.5 (entry 1) with valid bit 1;
@        with id 9 at 0.5 V also the bias block's valid bit 0, the cell's zeta bias bit (8 c8 +
@        c6) and nu bias bit (c5): then the deltas (i8 << e) x 1e-6 of both are kept for the
@        correction (on the stack);
@     2. valid bit 4 + c8 clear (c8 not excluded);
@     3. mV bit c5 and mI bit c6 set;
@     4. A_lo / 16 <= A_V <= A_hi / 16 of the V entry c5 and the same for A_I with the I entry
@        c6 (RW_AV / RW_AI; unordered compares fail, so N = 0 (NaN) fails here, before any vdiv).
@   All pass: d_V = ocal_dlook(V entry, A_V), g_V = ocal_cexp(-d_V), nu g_V; then d_I, g_I =
@   ocal_cexp(+d_I), zeta g_I; OCS_MZN = |zeta g_I|, OCS_MNU = |nu g_V|; F = (zeta g_I)(nu g_V);
@   flags bit 4. With id 9 (R10a.8, R10b.6): z = (ln zeta [+ delta zeta]) + d_I, n = (ln nu
@   [+ delta nu]) - d_V (re and im each, one rounding per vadd / vsub, in that order), OCS_MZN =
@   Re ocal_cexp(Re z + 0 j), OCS_MNU = Re ocal_cexp(Re n + 0 j), F = ocal_cexp(z + n); flags
@   bit 4. Both formats: bit 7 with bit 4 when the valid byte has bit 2 (phase nodes not
@   written; the im nodes are 0, so d is the magnitude part). Then, on both paths, the reference
@   term of R8c.4 item 2: the reference
@   channel (RW_CLS bit 1: I, else V) with its A_ref and sigma_ref^2 (RW_AI / RW_SI or RW_AV /
@   RW_SV), s_ref = 1000 / A_ref, b = ((sigma_ref^2 s_ref) s_ref) x 1.5625e-8 (1e-6 / 64),
@   F times (1 + b) with I the reference, (1 - b) with V; only when b <= 1 / 16, i.e. the
@   reference's S/N 8 A / sigma of meas.s is at least 4 (a choice of this code, not of the
@   design: the term is a first-order one and 1 - b must stay positive; NaN or infinite b
@   gets no term). Flags bit 6 = RW_CLS bit 0 (the window's class). Every complex product is
@   re = ar br - ai bi, im = ar bi + ai br, each product rounded, then the sum.
@   Returns r0 = flags bits 4..7, s10 / s11 = F. Changes r1..r3, r12, s0..s3, s8..s15; with id
@   9 also OCS_MZN, OCS_MNU.
@ ----------------------------------------------------------------------------
	.thumb_func
	.type	ocal_offs, %function
ocal_offs:
	push	{r4, r5, r6, r7, r8, r9, r10, lr}
	sub	sp, #16			@ the four bias deltas (f32) of id 9 at sp + 0..15
	mov	r9, r2			@ r9 = the id-9 block of fi, 0 with id 1
	movs	r10, #0			@ r10: bit 0 the deltas are on the stack, bit 1 valid bit 2
	ldr	r4, =OWN_OCAL
	movw	r2, #OB_SIZE
	mla	r5, r1, r2, r0
	add	r5, r5, #OH_SIZE	@ r5 = the block of fi
	ldrb	r6, [r5, #OB_VALID]	@ r6 = valid byte
	tst	r6, #OV_NOPH
	it	ne
	orrne	r10, r10, #2		@ phase nodes not written: bit 7 if the correction applies
	ldr	r7, [r4, #OCS_RAW + RW_C5]	@ r7 = c5 | c6 << 8 | c8 << 16 | lock << 24
	movs	r8, #0x20		@ r8 = result: bit 5 until every test passes
	@ 1. bias
	ldr	r0, =V_BIAS
	ldr	r0, [r0]
	cmp	r0, #0
	beq	.Lof_c8			@ 0.0 V
	cmp	r0, #F_BIAS05
	bne	.Lof_out		@ neither entry of tab_bias
	tst	r6, #OV_BIAS
	beq	.Lof_out		@ 0.5 V not allowed
	cmp	r9, #0
	beq	.Lof_c8			@ id 1: 0.5 V with valid bit 1, as revision 8
	@ id 9 under 0.5 V: the bias block's valid bit 0 and both bias bits of the cell
	ldrb	r0, [r9, #G2_BV]
	tst	r0, #1
	beq	.Lof_out		@ no bias correction at fi
	ubfx	r1, r7, #8, #8		@ c6
	ubfx	r2, r7, #16, #8		@ c8
	add	r1, r1, r2, lsl #3	@ r1 = k = 8 c8 + c6
	ldr	r0, [r9, #G2_BZM]
	lsrs	r0, r0, r1
	tst	r0, #1
	beq	.Lof_out		@ no zeta bias bit for the cell
	uxtb	r2, r7			@ r2 = c5
	ldrb	r0, [r9, #G2_BNM]
	lsrs	r0, r0, r2
	tst	r0, #1
	beq	.Lof_out		@ no nu bias bit for c5
	ldrb	r12, [r9, #G2_BE]	@ r12 = e of the bias block (0..7)
	add	r3, r9, r1, lsl #1	@ zeta delta k at + G2_BD + 2 k
	ldrsb	r0, [r3, #G2_BD]	@ ln part
	lsl	r0, r0, r12		@ x 2^e (|i8| << 7 fits 15 bits)
	vmov	s12, r0
	ldrsb	r0, [r3, #G2_BD + 1]	@ arg part
	lsl	r0, r0, r12
	vmov	s13, r0
	add	r3, r9, r2, lsl #1	@ nu delta c5 at + G2_BDNU + 2 c5
	ldrsb	r0, [r3, #G2_BDNU]
	lsl	r0, r0, r12
	vmov	s14, r0
	ldrsb	r0, [r3, #G2_BDNU + 1]
	lsl	r0, r0, r12
	vmov	s15, r0
	vcvt.f32.s32	s12, s12	@ exact
	vcvt.f32.s32	s13, s13
	vcvt.f32.s32	s14, s14
	vcvt.f32.s32	s15, s15
	vldr	s8, .Lof_k1e6		@ 1e-6
	vmul.f32	s12, s12, s8	@ delta zeta re
	vmul.f32	s13, s13, s8	@ delta zeta im
	vmul.f32	s14, s14, s8	@ delta nu re
	vmul.f32	s15, s15, s8	@ delta nu im
	vstr	s12, [sp, #0]
	vstr	s13, [sp, #4]
	vstr	s14, [sp, #8]
	vstr	s15, [sp, #12]
	orr	r10, r10, #1		@ the deltas apply if tests 2..4 pass
.Lof_c8:
	@ 2. c8 not excluded
	ubfx	r0, r7, #16, #8		@ c8
	adds	r0, r0, #OV_XC8
	lsr	r1, r6, r0
	tst	r1, #1
	bne	.Lof_out
	@ 3. both mask bits
	uxtb	r0, r7			@ c5
	ldrb	r1, [r5, #OB_MV]
	lsrs	r1, r1, r0
	tst	r1, #1
	beq	.Lof_out
	ubfx	r2, r7, #8, #8		@ c6
	ldrb	r1, [r5, #OB_MI]
	lsrs	r1, r1, r2
	tst	r1, #1
	beq	.Lof_out
	movs	r3, #OE_SIZE
	adds	r1, r5, #OB_ENT
	mla	r7, r0, r3, r1		@ r7 = V entry c5
	adds	r2, r2, #8
	mla	r6, r2, r3, r1		@ r6 = I entry c6
	@ 4. the extents (A_lo, A_hi as u16 fixed point with 4 fraction bits: exact)
	vldr	s12, [r4, #OCS_RAW + RW_AV]
	vldr	s13, [r7, #OE_LO]	@ low halfword A_lo
	vcvt.f32.u16	s13, s13, #4	@ A_lo / 16
	vcmpe.f32	s12, s13
	vmrs	APSR_nzcv, fpscr
	blt	.Lof_out		@ A_V < A_lo / 16, or NaN
	ldrh	r0, [r7, #OE_HI]
	vmov	s13, r0
	vcvt.f32.u16	s13, s13, #4	@ A_hi / 16
	vcmpe.f32	s13, s12
	vmrs	APSR_nzcv, fpscr
	blt	.Lof_out		@ A_hi / 16 < A_V
	vldr	s14, [r4, #OCS_RAW + RW_AI]
	vldr	s13, [r6, #OE_LO]
	vcvt.f32.u16	s13, s13, #4
	vcmpe.f32	s14, s13
	vmrs	APSR_nzcv, fpscr
	blt	.Lof_out		@ A_I < A_lo / 16, or NaN
	ldrh	r0, [r6, #OE_HI]
	vmov	s13, r0
	vcvt.f32.u16	s13, s13, #4
	vcmpe.f32	s13, s14
	vmrs	APSR_nzcv, fpscr
	blt	.Lof_out		@ A_hi / 16 < A_I
	cmp	r9, #0
	bne	.Lof_g2			@ id 9: the logarithmic form
	@ the correction (id 1): zeta to s8 / s9, nu to s10 / s11
	vmov.f32	s8, s0
	vmov.f32	s9, s1
	vmov.f32	s10, s2
	vmov.f32	s11, s3
	@ V: g_V = exp(-d_V), nu g_V into s10 / s11
	mov	r0, r7
	vmov.f32	s0, s12		@ A_V
	bl	ocal_dlook		@ s0 / s1 = d_V
	vneg.f32	s0, s0
	vneg.f32	s1, s1
	bl	ocal_cexp		@ s2 / s3 = g_V
	vmul.f32	s12, s10, s2
	vmul.f32	s13, s11, s3
	vsub.f32	s12, s12, s13	@ Re nu g_V
	vmul.f32	s13, s10, s3
	vmul.f32	s14, s11, s2
	vadd.f32	s11, s13, s14	@ Im nu g_V
	vmov.f32	s10, s12
	@ I: g_I = exp(+d_I), zeta g_I into s8 / s9
	mov	r0, r6
	vldr	s0, [r4, #OCS_RAW + RW_AI]
	bl	ocal_dlook		@ s0 / s1 = d_I
	bl	ocal_cexp		@ s2 / s3 = g_I
	vmul.f32	s12, s8, s2
	vmul.f32	s13, s9, s3
	vsub.f32	s12, s12, s13	@ Re zeta g_I
	vmul.f32	s13, s8, s3
	vmul.f32	s14, s9, s2
	vadd.f32	s9, s13, s14	@ Im zeta g_I
	vmov.f32	s8, s12
	@ the monitor magnitudes
	vmul.f32	s12, s8, s8
	vmul.f32	s13, s9, s9
	vadd.f32	s12, s12, s13
	vsqrt.f32	s12, s12
	vstr	s12, [r4, #OCS_MZN]	@ |zeta g_I|
	vmul.f32	s12, s10, s10
	vmul.f32	s13, s11, s11
	vadd.f32	s12, s12, s13
	vsqrt.f32	s12, s12
	vstr	s12, [r4, #OCS_MNU]	@ |nu g_V|
	@ F = (zeta g_I)(nu g_V)
	vmul.f32	s12, s8, s10
	vmul.f32	s13, s9, s11
	vsub.f32	s12, s12, s13
	vmul.f32	s13, s8, s11
	vmul.f32	s14, s9, s10
	vadd.f32	s11, s13, s14
	vmov.f32	s10, s12
	movs	r8, #0x10		@ bit 4: the correction applied
	b	.Lof_b7
	@ the correction (id 9): z = ln zeta (+ delta) + d_I to s8 / s9, n = ln nu (+ delta) - d_V
	@ to s10 / s11, F = exp(z + n)
.Lof_g2:
	vmov.f32	s8, s0
	vmov.f32	s9, s1
	vmov.f32	s10, s2
	vmov.f32	s11, s3
	tst	r10, #1
	beq	.Lof_g2d		@ no bias deltas
	vldr	s12, [sp, #0]
	vadd.f32	s8, s8, s12	@ Re ln zeta + Re delta zeta
	vldr	s12, [sp, #4]
	vadd.f32	s9, s9, s12
	vldr	s12, [sp, #8]
	vadd.f32	s10, s10, s12	@ Re ln nu + Re delta nu
	vldr	s12, [sp, #12]
	vadd.f32	s11, s11, s12
.Lof_g2d:
	mov	r0, r7
	vldr	s0, [r4, #OCS_RAW + RW_AV]
	bl	ocal_dlook		@ s0 / s1 = d_V
	vsub.f32	s10, s10, s0
	vsub.f32	s11, s11, s1	@ n = ln nu - d_V
	mov	r0, r6
	vldr	s0, [r4, #OCS_RAW + RW_AI]
	bl	ocal_dlook		@ s0 / s1 = d_I
	vadd.f32	s8, s8, s0
	vadd.f32	s9, s9, s1	@ z = ln zeta + d_I
	vmov.f32	s0, s8
	movs	r0, #0
	vmov	s1, r0			@ +0.0: the real exponential
	bl	ocal_cexp		@ s2 = exp(Re z)
	vstr	s2, [r4, #OCS_MZN]	@ |zeta g_I|
	vmov.f32	s0, s10		@ Re n (s1 still +0.0)
	bl	ocal_cexp
	vstr	s2, [r4, #OCS_MNU]	@ |nu g_V|
	vadd.f32	s0, s8, s10	@ Re (z + n)
	vadd.f32	s1, s9, s11	@ Im (z + n)
	bl	ocal_cexp		@ s2 / s3 = F
	vmov.f32	s10, s2
	vmov.f32	s11, s3
	movs	r8, #0x10		@ bit 4: the correction applied
.Lof_b7:
	tst	r10, #2
	it	ne
	orrne	r8, r8, #0x80		@ bit 7: id 6 valid bit 2 (phase nodes not written)
	b	.Lof_ref
.Lof_out:
	@ a test failed: F = the gains alone, flags bit 5 (r8 0x20)
	cmp	r9, #0
	beq	.Lof_ref		@ id 1: s10 / s11 = zeta nu as the caller left them
	bl	ocal_g2only		@ id 9: s10 / s11 = exp(ln zeta + ln nu), the monitors
.Lof_ref:
	@ flags bit 6: the class; the reference term on F (s10 / s11)
	ldrb	r0, [r4, #OCS_RAW + RW_CLS]
	and	r1, r0, #1
	orr	r8, r8, r1, lsl #6
	vldr	s0, [r4, #OCS_RAW + RW_AV]
	vldr	s1, [r4, #OCS_RAW + RW_SV]
	tst	r0, #2
	beq	.Lof_rv
	vldr	s0, [r4, #OCS_RAW + RW_AI]	@ I is the reference
	vldr	s1, [r4, #OCS_RAW + RW_SI]
.Lof_rv:
	vldr	s2, .Lof_k1000
	vdiv.f32	s0, s2, s0	@ s_ref = 1000 / A_ref
	vmul.f32	s1, s1, s0
	vmul.f32	s1, s1, s0	@ sigma_ref^2 s_ref^2
	vldr	s2, .Lof_kb
	vmul.f32	s1, s1, s2	@ b
	vldr	s2, .Lof_blim
	vcmpe.f32	s2, s1
	vmrs	APSR_nzcv, fpscr
	blt	.Lof_end		@ b above 1 / 16, or NaN: no term
	vmov.f32	s2, #1.0
	tst	r0, #2
	ite	ne
	vaddne.f32	s1, s2, s1	@ 1 + b (I the reference)
	vsubeq.f32	s1, s2, s1	@ 1 - b (V the reference)
	vmul.f32	s10, s10, s1
	vmul.f32	s11, s11, s1
.Lof_end:
	mov	r0, r8
	add	sp, #16
	pop	{r4, r5, r6, r7, r8, r9, r10, pc}
	.p2align 2
.Lof_k1e6:
	.word	F_1EM6			@ 1e-6, the unit of a bias delta at e 0
.Lof_k1000:
	.word	0x447A0000		@ 1000.0
.Lof_kb:
	.word	0x328637BD		@ 1.5625e-8 = 1e-6 / 64 (nearest float)
.Lof_blim:
	.word	0x3D800000		@ 0.0625 = 1 / 16

@ ----------------------------------------------------------------------------
@ ocal_dlook - r0 = an OFFS entry (A_lo, A_hi, 14 stored nodes), s0 = A with A_lo / 16 <= A <=
@   A_hi / 16 (so A[14] <= A <= A[0], A > 0 and finite). s = 1000 / A (vdiv: the same operation
@   as OCS_OSN, so s_0 <= s <= s_14); j = the largest k in 0..13 with s_k <= s, by a binary
@   search of four steps (8, 4, 2, 1) on the bits of OCS_OSN (positive floats order as unsigned
@   integers), the step 2 skipped at j = 12; t = (s - s_j) x OCS_OIR[j], u = 1 - t; nodes a = j,
@   b = j + 1, each re / im = (float) stored integer x scale (1e-6 for node 0..4, 1e-5 for node
@   5..14; node 2 is 0: ocal_zero); d = u n_a + t n_b (re and im: the two products rounded,
@   then the sum). Returns s0 / s1 = d (re, im). Changes r1..r3, r12, s0..s3, s12..s15.
@ ----------------------------------------------------------------------------
	.thumb_func
	.type	ocal_dlook, %function
ocal_dlook:
	vldr	s1, .Ldl_k1000
	vdiv.f32	s0, s1, s0	@ s = 1000 / A
	ldr	r1, =OWN_OCAL + OCS_OSN
	vmov	r2, s0			@ r2 = the bits of s
	movs	r3, #0			@ r3 = j
	ldr	r12, [r1, #4 * 8]
	cmp	r12, r2
	it	ls
	movls	r3, #8			@ s_8 <= s
	adds	r12, r3, #4
	ldr	r12, [r1, r12, lsl #2]
	cmp	r12, r2
	it	ls
	addls	r3, r3, #4		@ s_j+4 <= s
	cmp	r3, #12
	beq	.Ldl_s1			@ j + 2 = 14 is beyond the last interval
	adds	r12, r3, #2
	ldr	r12, [r1, r12, lsl #2]
	cmp	r12, r2
	it	ls
	addls	r3, r3, #2		@ s_j+2 <= s
.Ldl_s1:
	adds	r12, r3, #1
	ldr	r12, [r1, r12, lsl #2]
	cmp	r12, r2
	it	ls
	addls	r3, r3, #1		@ s_j+1 <= s
	add	r1, r1, r3, lsl #2	@ r1 = &s_j
	vldr	s1, [r1]
	vsub.f32	s1, s0, s1	@ s - s_j
	vldr	s2, [r1, #OCS_OIR - OCS_OSN]
	vmul.f32	s1, s1, s2	@ t
	vmov.f32	s2, #1.0
	vsub.f32	s2, s2, s1	@ u = 1 - t
	@ the addresses of the two nodes: node k at entry + OE_NODE + 4 k for k < 2 and at
	@ entry + OE_NODE + 4 (k - 1) = entry + 4 k for k > 2 (OE_NODE = 4), the gauge at ocal_zero
	add	r1, r0, r3, lsl #2	@ r1 = entry + 4 j: node a = j for j >= 3
	adds	r2, r1, #4		@ r2 = entry + 4 (j + 1): node b = j + 1 for j >= 2
	cmp	r3, #2
	bhs	.Ldl_hi
	mov	r1, r2			@ j < 2: a at entry + 4 + 4 j
	adds	r2, r2, #4		@ j = 0: b (node 1) at entry + 8
	cmp	r3, #1
	it	eq
	ldreq	r2, =ocal_zero		@ j = 1: b is the gauge node
	b	.Ldl_ld
.Ldl_hi:
	it	eq
	ldreq	r1, =ocal_zero		@ j = 2: a is the gauge node
.Ldl_ld:
	ldrsh	r12, [r1, #0]		@ Re n_a
	vmov	s12, r12
	ldrsh	r12, [r1, #2]		@ Im n_a
	vmov	s13, r12
	ldrsh	r12, [r2, #0]		@ Re n_b
	vmov	s14, r12
	ldrsh	r12, [r2, #2]		@ Im n_b
	vmov	s15, r12
	vcvt.f32.s32	s12, s12
	vcvt.f32.s32	s13, s13
	vcvt.f32.s32	s14, s14
	vcvt.f32.s32	s15, s15
	vldr	s3, .Ldl_e6
	cmp	r3, #5
	it	hs
	vldrhs	s3, .Ldl_e5		@ node a = j >= 5: 1e-5
	vmul.f32	s12, s12, s3
	vmul.f32	s13, s13, s3
	vldr	s3, .Ldl_e6
	cmp	r3, #4
	it	hs
	vldrhs	s3, .Ldl_e5		@ node b = j + 1 >= 5: 1e-5
	vmul.f32	s14, s14, s3
	vmul.f32	s15, s15, s3
	vmul.f32	s12, s12, s2	@ u Re n_a
	vmul.f32	s14, s14, s1	@ t Re n_b
	vadd.f32	s0, s12, s14	@ Re d
	vmul.f32	s13, s13, s2	@ u Im n_a
	vmul.f32	s15, s15, s1	@ t Im n_b
	vadd.f32	s1, s13, s15	@ Im d
	bx	lr
	.p2align 2
.Ldl_k1000:
	.word	0x447A0000		@ 1000.0
.Ldl_e6:
	.word	0x358637BD		@ 1e-6
.Ldl_e5:
	.word	0x3727C5AC		@ 1e-5

@ ----------------------------------------------------------------------------
@ ocal_cexp - s0 / s1 = v (complex) -> s2 / s3 = g = 1 + v + v^2 / 2 + .. + v^7 / 5040 (R8c.6
@   item 6), by Horner on c_k = 1 / k! (float): p = c_6 + v c_7 (real c_7, so re = c_6 +
@   vr c_7, im = vi c_7); then for k = 5..0: q = v p (re = vr pr - vi pi, im = vr pi + vi pr,
@   each product rounded, then the sum), p = (c_k + Re q, Im q). The six steps are written
@   out (CEXP_STEP), in the order c5, c4, c3, c2, c1 = 1, c0 = 1. Changes s12..s15.
@ ----------------------------------------------------------------------------
	.macro	CEXP_STEP		@ p = c_k + v p with c_k in s15 (p in s2 / s3, v in s0 / s1)
	vmul.f32	s12, s0, s2	@ vr pr
	vmul.f32	s13, s1, s3	@ vi pi
	vsub.f32	s12, s12, s13	@ Re q
	vmul.f32	s13, s0, s3	@ vr pi
	vmul.f32	s14, s1, s2	@ vi pr
	vadd.f32	s3, s13, s14	@ pi = Im q
	vadd.f32	s2, s15, s12	@ pr = c_k + Re q
	.endm

	.thumb_func
	.type	ocal_cexp, %function
ocal_cexp:
	vldr	s14, .Lce_c7
	vldr	s15, .Lce_c6
	vmul.f32	s12, s0, s14
	vadd.f32	s2, s15, s12	@ pr = c6 + vr c7
	vmul.f32	s3, s1, s14	@ pi = vi c7
	vldr	s15, .Lce_c5
	CEXP_STEP
	vldr	s15, .Lce_c4
	CEXP_STEP
	vldr	s15, .Lce_c3
	CEXP_STEP
	vldr	s15, .Lce_c2
	CEXP_STEP
	vmov.f32	s15, #1.0	@ c1
	CEXP_STEP
	vmov.f32	s15, #1.0	@ c0
	CEXP_STEP
	bx	lr
	.p2align 2
.Lce_c7:
	.word	0x39500D01		@ 1 / 5040
.Lce_c6:
	.word	0x3AB60B61		@ 1 / 720
.Lce_c5:
	.word	0x3C088889		@ 1 / 120
.Lce_c4:
	.word	0x3D2AAAAB		@ 1 / 24
.Lce_c3:
	.word	0x3E2AAAAB		@ 1 / 6
.Lce_c2:
	.word	0x3F000000		@ 1 / 2

@ ----------------------------------------------------------------------------
@ ocal_kv - r0 = fi -> r0 = 1 and s0 = kV[fi] when the MONITOR section calibrates fi, else
@   r0 = 0 (section 5). Changes r1, r2.
@ ocal_mon_get - the monitor snapshot of the last published window for the MONITOR handler of
@   cmd.s: r0 = codes c5 | c6 << 8 | c8 << 16, r1 = fi (0xFF none), r2 = window number,
@   r3 = bit 0 the gain was applied, bit 1 a window was published since the start; s0 = A_V,
@   s1 = A_I, s2 = |nu|, s3 = |zeta| (1 where the gain was not applied). Changes r12.
@ ----------------------------------------------------------------------------
	.global	ocal_kv
	.thumb_func
	.type	ocal_kv, %function
ocal_kv:
	cmp	r0, #NFREQ
	bhs	.Lkv_no
	ldr	r1, =OWN_OCAL
	ldr	r1, [r1, #OCS_MON]
	cmp	r1, #0
	beq	.Lkv_no
	ldr	r2, [r1]
	lsrs	r2, r2, r0
	tst	r2, #1
	beq	.Lkv_no
	add	r1, r1, r0, lsl #2
	vldr	s0, [r1, #4]
	movs	r0, #1
	bx	lr
.Lkv_no:
	movs	r0, #0
	bx	lr

	.global	ocal_mon_get
	.thumb_func
	.type	ocal_mon_get, %function
ocal_mon_get:
	ldr	r12, =OWN_OCAL
	vldr	s0, [r12, #OCS_MAV]
	vldr	s1, [r12, #OCS_MAI]
	vldr	s2, [r12, #OCS_MNU]
	vldr	s3, [r12, #OCS_MZN]
	ldr	r3, [r12, #OCS_GFL]
	and	r3, r3, #1
	ldr	r0, [r12, #OCS_MOK]
	cmp	r0, #0
	it	ne
	orrne	r3, r3, #2
	ldr	r0, [r12, #OCS_MCODES]
	ldr	r1, [r12, #OCS_MFI]
	ldr	r2, [r12, #OCS_MSEQ]
	bx	lr

	.ltorg

@ ============================================================================
@ Raw record, settle trace, notes from meas.s
@ ============================================================================

@ ----------------------------------------------------------------------------
@ ocal_raw - at every window close (meas_publish entry, before the hold test), and for the
@   overload record of a locked saturating cell every T_win (meas_acq, revision 18a B4: N 0, so
@   A_V, A_I and Z_nom NaN): the OCAL_RAW record: window number MO_SEQ, codes, lock 0 / 1, frequency, level, bias, N, class (bit 0;
@   bit 1 revision 8: the reference channel of meas_start is I), flags
@   (bit 0 a saturated acquisition since the previous close, bit 1 the overload set published
@   since then; both then cleared), Z_nom = K sum V' / sum I' (NaN when sum I' = 0),
@   A_V = |sum V'| / (64 N), A_I = |sum I'| / (64 N) (NaN for N = 0), the noise powers MO_SIG,
@   the ADC1 / ADC2 max, min, midpoint halfwords of the last acquisition, flags bit 2 when the
@   DAC table in use has clamped entries, and at 60 OCS_DUSED (the OCAL_LEVEL amplitude of
@   that table, 0 = the level float). Changes r1..r3, r12,
@   s0..s10 (meas_publish loads its registers after the call).
@ ----------------------------------------------------------------------------
	.global	ocal_raw
	.thumb_func
	.type	ocal_raw, %function
ocal_raw:
	push	{r4, r5, r6, lr}
	ldr	r4, =OWN_OCAL
	add	r5, r4, #OCS_RAW	@ r5 = record
	ldr	r6, =OWN_MEAS		@ r6 = meas.s state (read only)
	ldr	r0, [r6, #OM_SEQ]
	str	r0, [r5, #RW_WIN]
	ldr	r1, =V_C5B
	ldrb	r0, [r1, #0]
	strb	r0, [r5, #RW_C5]
	ldrb	r0, [r1, #V_C6B - V_C5B]
	strb	r0, [r5, #RW_C6]
	ldrb	r0, [r1, #V_C8B - V_C5B]
	strb	r0, [r5, #RW_C8]
	ldr	r0, [r4, #OCS_LOCK]
	cmp	r0, #0
	it	ne
	movne	r0, #1
	strb	r0, [r5, #RW_LOCK]
	ldr	r1, =V_FREQ
	ldr	r0, [r1]
	str	r0, [r5, #RW_FREQ]
	ldr	r1, =V_LEVEL
	ldr	r0, [r1]
	str	r0, [r5, #RW_LEVEL]
	ldr	r1, =V_BIAS
	ldr	r0, [r1]
	str	r0, [r5, #RW_BIAS]
	ldr	r0, [r6, #OM_N]
	strh	r0, [r5, #RW_N]
	ldr	r0, [r6, #OM_CLS]	@ class 0 / 1: bit 0
	ldr	r1, [r6, #OM_REF]
	cmp	r1, #0
	it	ne
	orrne	r0, r0, #2		@ bit 1: the window's reference channel is I (MO_REF 8)
	strb	r0, [r5, #RW_CLS]
	ldr	r0, [r4, #OCS_RFL]
	ldr	r1, [r4, #OCS_DCLAMP]	@ entries of the DAC table in use clamped (OCAL_LEVEL)
	cmp	r1, #0
	it	ne
	orrne	r0, r0, #RFL_DCLAMP	@ flags bit 2
	strb	r0, [r5, #RW_FL]
	movs	r0, #0
	str	r0, [r4, #OCS_RFL]
	ldr	r0, [r4, #OCS_DUSED]	@ the test amplitude of the DAC table in use, 0 = the level
	str	r0, [r5, #RW_TAMP]
	vldr	s0, [r6, #OM_SUM]	@ V'r
	vldr	s1, [r6, #OM_SUM + 4]	@ V'i
	vldr	s2, [r6, #OM_SUM + 8]	@ I'r
	vldr	s3, [r6, #OM_SUM + 12]	@ I'i
	vmul.f32	s4, s2, s2
	vmla.f32	s4, s3, s3	@ |I'|^2
	vcmp.f32	s4, #0
	vmrs	APSR_nzcv, fpscr
	bne	.Lrw_div
	ldr	r0, =F_NAN
	str	r0, [r5, #RW_ZR]
	str	r0, [r5, #RW_ZI]
	b	.Lrw_amp
.Lrw_div:
	vmul.f32	s5, s0, s2
	vmla.f32	s5, s1, s3	@ Re V' conj I'
	vmul.f32	s6, s1, s2
	vmls.f32	s6, s0, s3	@ Im V' conj I'
	vldr	s7, [r6, #OM_K]
	vdiv.f32	s5, s5, s4
	vdiv.f32	s6, s6, s4
	vmul.f32	s5, s5, s7
	vmul.f32	s6, s6, s7
	vstr	s5, [r5, #RW_ZR]
	vstr	s6, [r5, #RW_ZI]
.Lrw_amp:
	ldr	r0, [r6, #OM_N]
	cmp	r0, #0
	bne	.Lrw_n
	ldr	r0, =F_NAN
	str	r0, [r5, #RW_AV]
	str	r0, [r5, #RW_AI]
	b	.Lrw_sig
.Lrw_n:
	vmov	s8, r0
	vcvt.f32.u32	s8, s8
	ldr	r0, =F_64
	vmov	s9, r0
	vmul.f32	s8, s8, s9	@ 64 N
	vmul.f32	s9, s0, s0
	vmla.f32	s9, s1, s1
	vsqrt.f32	s9, s9		@ |sum V'|
	vsqrt.f32	s10, s4		@ |sum I'|
	vdiv.f32	s9, s9, s8
	vdiv.f32	s10, s10, s8
	vstr	s9, [r5, #RW_AV]
	vstr	s10, [r5, #RW_AI]
.Lrw_sig:
	ldr	r0, [r6, #OM_SIG]
	str	r0, [r5, #RW_SV]
	ldr	r0, [r6, #OM_SIG + 4]
	str	r0, [r5, #RW_SI]
	ldr	r1, =V_MAX1
	ldrh	r0, [r1, #0]		@ 0x200011CA
	strh	r0, [r5, #RW_MAX1]
	ldrh	r0, [r1, #2]		@ 0x200011CC
	strh	r0, [r5, #RW_MIN1]
	ldrh	r0, [r1, #6]		@ 0x200011D0
	strh	r0, [r5, #RW_MID1]
	ldrh	r0, [r1, #8]		@ 0x200011D2
	strh	r0, [r5, #RW_MAX2]
	ldrh	r0, [r1, #10]		@ 0x200011D4
	strh	r0, [r5, #RW_MIN2]
	ldrh	r0, [r1, #14]		@ 0x200011D8
	strh	r0, [r5, #RW_MID2]
	pop	{r4, r5, r6, pc}

@ ----------------------------------------------------------------------------
@ ocal_sat_note - r0 = the saturation bits of an acquisition whose codes did not change
@   (meas_acq): any bit set marks the next raw record (flags bit 0). Changes r1.
@ ocal_ovl_note - the overload set was published, or a locked overload record follows (meas_acq):
@   the next raw record's flags bit 1. Changes r0, r1.
@ ocal_restart_take - r0 = 1 once after a commit or rollback loaded a record (meas_watch then
@   restarts the settle, kind 0), else 0; clears it. Changes r1.
@ ----------------------------------------------------------------------------
	.global	ocal_sat_note
	.thumb_func
	.type	ocal_sat_note, %function
ocal_sat_note:
	cmp	r0, #0
	beq	.Lsn_out
	ldr	r1, =OWN_OCAL
	ldr	r0, [r1, #OCS_RFL]
	orr	r0, r0, #1
	str	r0, [r1, #OCS_RFL]
.Lsn_out:
	bx	lr

	.global	ocal_ovl_note
	.thumb_func
	.type	ocal_ovl_note, %function
ocal_ovl_note:
	ldr	r1, =OWN_OCAL
	ldr	r0, [r1, #OCS_RFL]
	orr	r0, r0, #2
	str	r0, [r1, #OCS_RFL]
	bx	lr

	.global	ocal_restart_take
	.thumb_func
	.type	ocal_restart_take, %function
ocal_restart_take:
	push	{r2, lr}
	ldr	r1, =OWN_OCAL
	ldr	r0, [r1, #OCS_RST]
	movs	r2, #0
	str	r2, [r1, #OCS_RST]
	pop	{r2, pc}

@ ----------------------------------------------------------------------------
@ ocal_trace_change - at every meas_change (after its kind is stored in OCS_KIND): an armed
@   trace (state 1) starts recording: state 2, the change tick, the kind, 0 entries. Changes
@   r0..r3.
@ ocal_trace_on - r0 = 1 while the trace records and is not full, else 0. Changes r1.
@ ocal_trace_add - r0 = entry flags (bit 0 the settle rule discards it, bit 1 saturated, bit 2
@   the S1.6 band rule of meas.s meas_acq discards it), s0 = K of the codes now: while recording, one entry: tick, Zm = K V conj(I) / |I|^2 of
@   MO_X (NaN when |I|^2 = 0), flags, c5, c6, c8; the 32nd makes the trace full (state 3).
@   Changes r1..r3, s1..s7.
@ ----------------------------------------------------------------------------
	.global	ocal_trace_change
	.thumb_func
	.type	ocal_trace_change, %function
ocal_trace_change:
	ldr	r3, =OWN_OCAL
	ldr	r0, [r3, #OCS_TST]
	cmp	r0, #1
	bne	.Ltc_out
	movs	r0, #2
	str	r0, [r3, #OCS_TST]
	ldr	r0, =V_TICK
	ldr	r0, [r0]
	str	r0, [r3, #OCS_TTICK]
	ldrb	r0, [r3, #OCS_KIND]
	str	r0, [r3, #OCS_TKIND]
	movs	r0, #0
	str	r0, [r3, #OCS_TCNT]
.Ltc_out:
	bx	lr

	.global	ocal_trace_on
	.thumb_func
	.type	ocal_trace_on, %function
ocal_trace_on:
	ldr	r1, =OWN_OCAL
	ldr	r0, [r1, #OCS_TST]
	cmp	r0, #2
	bne	.Lto_no
	ldr	r0, [r1, #OCS_TCNT]
	cmp	r0, #TRACE_N
	bhs	.Lto_no
	movs	r0, #1
	bx	lr
.Lto_no:
	movs	r0, #0
	bx	lr

	.global	ocal_trace_add
	.thumb_func
	.type	ocal_trace_add, %function
ocal_trace_add:
	push	{r4, r5, r6, lr}
	ldr	r4, =OWN_OCAL
	ldr	r1, [r4, #OCS_TST]
	cmp	r1, #2
	bne	.Lta_out
	ldr	r5, [r4, #OCS_TCNT]
	cmp	r5, #TRACE_N
	bhs	.Lta_out
	add	r6, r4, #OCS_TRACE
	add	r6, r6, r5, lsl #4	@ r6 = the entry (TE_SIZE 16)
	strb	r0, [r6, #TE_FL]
	ldr	r1, =V_TICK
	ldr	r1, [r1]
	str	r1, [r6, #TE_TICK]
	ldr	r1, =V_C5B
	ldrb	r2, [r1, #0]
	strb	r2, [r6, #TE_C5]
	ldrb	r2, [r1, #V_C6B - V_C5B]
	strb	r2, [r6, #TE_C6]
	ldrb	r2, [r1, #V_C8B - V_C5B]
	strb	r2, [r6, #TE_C8]
	ldr	r1, =OWN_MEAS
	vldr	s1, [r1, #OM_X]		@ Vr
	vldr	s2, [r1, #OM_X + 4]	@ Vi
	vldr	s3, [r1, #OM_X + 8]	@ Ir
	vldr	s4, [r1, #OM_X + 12]	@ Ii
	vmul.f32	s5, s3, s3
	vmla.f32	s5, s4, s4	@ |I|^2
	vcmp.f32	s5, #0
	vmrs	APSR_nzcv, fpscr
	beq	.Lta_nan
	vmul.f32	s6, s1, s3
	vmla.f32	s6, s2, s4	@ Re V conj I
	vmul.f32	s7, s2, s3
	vmls.f32	s7, s1, s4	@ Im V conj I
	vdiv.f32	s6, s6, s5
	vdiv.f32	s7, s7, s5
	vmul.f32	s6, s6, s0
	vmul.f32	s7, s7, s0
	vstr	s6, [r6, #TE_ZR]
	vstr	s7, [r6, #TE_ZI]
	b	.Lta_cnt
.Lta_nan:
	ldr	r1, =F_NAN
	str	r1, [r6, #TE_ZR]
	str	r1, [r6, #TE_ZI]
.Lta_cnt:
	adds	r5, r5, #1
	str	r5, [r4, #OCS_TCNT]
	cmp	r5, #TRACE_N
	itt	eq
	moveq	r1, #3
	streq	r1, [r4, #OCS_TST]	@ full
.Lta_out:
	pop	{r4, r5, r6, pc}

	.ltorg

@ ============================================================================
@ Lock release and refusals
@ ============================================================================

@ ----------------------------------------------------------------------------
@ ocal_unlock - the lock is released (ctl.s key_step at every key event that reaches the
@   meter's key handler: physical, injected by KEY or by a job step), and with it the OCAL_LEVEL
@   test amplitude (OCS_DAMP = 0). Changes r0, r1.
@ ocal_step - once per ctl_loop pass: a lock is released when the screen is not 1 (any screen
@   change, also by SCREEN), a calibration runs (0x200050E4 != 0), the power-off path ran or
@   powered-off mode (CF_OFF_WAIT / CF_OFF), DTR is clear (also after a USB reset), or 30 s
@   passed since the last OCAL_LOCK / OCAL_RAW / OCAL_LEVEL. While unlocked: OCS_DAMP = 0, and a
@   DAC table built with a test amplitude (OCS_DUSED != 0) is rebuilt at once with the level
@   (meas_restart_dac), powered-off mode included; only while a calibration runs it is left to
@   the calibration's own restarts, which build the normal table (ocal_damp_now gives 0).
@ ----------------------------------------------------------------------------
	.global	ocal_unlock
	.thumb_func
	.type	ocal_unlock, %function
ocal_unlock:
	ldr	r1, =OWN_OCAL
	movs	r0, #0
	str	r0, [r1, #OCS_LOCK]
	str	r0, [r1, #OCS_DAMP]	@ no test amplitude without the lock
	bx	lr

	.global	ocal_step
	.thumb_func
	.type	ocal_step, %function
ocal_step:
	push	{r4, lr}
	ldr	r4, =OWN_OCAL
	ldr	r0, [r4, #OCS_LOCK]
	cmp	r0, #0
	beq	.Lsp_unl
	ldr	r0, =V_SCREEN
	ldr	r0, [r0]
	cmp	r0, #1
	bne	.Lsp_rel
	ldr	r0, =V_CAL_RUN
	ldr	r0, [r0]
	cmp	r0, #0
	bne	.Lsp_rel
	ldr	r0, =OWN_CTL
	ldr	r0, [r0, #CT_FLAGS]
	tst	r0, #CF_OFF | CF_OFF_WAIT
	bne	.Lsp_rel
	bl	usb_dtr
	cmp	r0, #0
	beq	.Lsp_rel
	ldr	r0, [r4, #OCS_LOCKT]
	bl	since
	movw	r1, #LOCK_MS
	cmp	r0, r1
	blo	.Lsp_out
.Lsp_rel:
	movs	r0, #0
	str	r0, [r4, #OCS_LOCK]
.Lsp_unl:
	movs	r0, #0
	str	r0, [r4, #OCS_DAMP]	@ no test amplitude without the lock
	ldr	r0, [r4, #OCS_DUSED]
	cmp	r0, #0
	beq	.Lsp_out		@ the DAC table holds the level
	bl	ocal_cal_busy
	cmp	r0, #0
	bne	.Lsp_out		@ a calibration: its own restarts build the normal table
	bl	meas_restart_dac	@ the normal table now (OCS_DUSED becomes 0)
.Lsp_out:
	pop	{r4, pc}

@ ----------------------------------------------------------------------------
@ ocal_damp_now - for own_dac_setup (meas.s): r0 = OCS_DAMP (f32 bits) when OCAL_LOCK holds, the
@   screen is 1, no calibration runs (ocal_cal_busy) and neither the power-off path nor
@   powered-off mode (CF_OFF / CF_OFF_WAIT); else 0. So no caller of fn_08009f10 in any order
@   builds a test table outside a lock on screen 1. Changes r0..r2; no FP register.
@ ocal_dac_note - own_dac_setup after its table: r0 = the amplitude used (f32 bits, 0 = the level
@   float), r1 = entries clamped to 0..4095 -> OCS_DUSED, OCS_DCLAMP. Changes r2.
@ ----------------------------------------------------------------------------
	.global	ocal_damp_now
	.thumb_func
	.type	ocal_damp_now, %function
ocal_damp_now:
	push	{r4, lr}
	ldr	r4, =OWN_OCAL
	ldr	r0, [r4, #OCS_LOCK]
	cmp	r0, #0
	beq	.Ldn_zero
	ldr	r0, [r4, #OCS_DAMP]
	cmp	r0, #0
	beq	.Ldn_zero
	ldr	r1, =V_SCREEN
	ldr	r1, [r1]
	cmp	r1, #1
	bne	.Ldn_zero
	ldr	r1, =OWN_CTL
	ldr	r1, [r1, #CT_FLAGS]
	tst	r1, #CF_OFF | CF_OFF_WAIT
	bne	.Ldn_zero
	bl	ocal_cal_busy		@ changes r0, r1
	cmp	r0, #0
	bne	.Ldn_zero
	ldr	r0, [r4, #OCS_DAMP]
	pop	{r4, pc}
.Ldn_zero:
	movs	r0, #0
	pop	{r4, pc}

	.global	ocal_dac_note
	.thumb_func
	.type	ocal_dac_note, %function
ocal_dac_note:
	ldr	r2, =OWN_OCAL
	str	r0, [r2, #OCS_DUSED]
	str	r1, [r2, #OCS_DCLAMP]
	bx	lr

@ ----------------------------------------------------------------------------
@ h_ocal_level - OCAL_LEVEL: f32 (exactly 4 bytes), the DAC test amplitude in volts, the same
@   scale as the level float (own_dac_setup: peak 2047.5 x amplitude / divisor counts); +0.0
@   ends it. Another length, or a value neither +0.0 nor in 0.05 .. 2.34 (NaN included):
@   status 2. A non-zero value: ocal_lock_ok (6 while a calibration runs; 3 powered off, after the
@   power-off path or off screen 1), then status 3 without OCAL_LOCK; else OCS_DAMP = value, the
@   lock tick renewed, meas_restart_dac (the table rebuilt, the ADCs re-initialised, the
@   measurement restarted: a settle of kind 0). +0.0: OCS_DAMP = 0, and when the table holds a
@   test amplitude and ocal_lock_ok gives 0, meas_restart_dac (otherwise ocal_step rebuilds it
@   once the lock is gone). Answer: the OCAL_RAW record of the last window (from before the
@   change; the host waits for a window with a higher number and pad = the value).
@ ----------------------------------------------------------------------------
	.global	h_ocal_level
	.thumb_func
	.type	h_ocal_level, %function
h_ocal_level:
	push	{r4, r5, r6, r7, r8, lr}
	mov	r7, r2			@ r7 = answer
	cmp	r1, #4
	bne	.Llv_bad
	ldr	r5, [r0]		@ r5 = the value bits
	ldr	r4, =OWN_OCAL
	cbz	r5, .Llv_off		@ +0.0: the test amplitude ends
	vmov	s0, r5
	vldr	s1, .Llv_min
	vcmp.f32	s0, s1
	vmrs	APSR_nzcv, fpscr
	blt	.Llv_bad		@ below 0.05, negative, -0.0 or NaN (unordered)
	vldr	s1, .Llv_max
	vcmp.f32	s0, s1
	vmrs	APSR_nzcv, fpscr
	bgt	.Llv_bad		@ above 2.34 (+inf included)
	bl	ocal_lock_ok
	cmp	r0, #0
	bne	.Llv_refused		@ 6 or 3
	ldr	r0, [r4, #OCS_LOCK]
	cmp	r0, #0
	beq	.Llv_notnow		@ only while OCAL_LOCK holds
	str	r5, [r4, #OCS_DAMP]
	bl	now
	str	r0, [r4, #OCS_LOCKT]	@ the lock timeout starts again
	bl	meas_restart_dac
	b	.Llv_ans
.Llv_off:
	str	r5, [r4, #OCS_DAMP]	@ 0
	ldr	r0, [r4, #OCS_DUSED]
	cmp	r0, #0
	beq	.Llv_ans		@ the table holds the level already
	bl	ocal_lock_ok
	cmp	r0, #0
	bne	.Llv_ans		@ ocal_step rebuilds it once the lock is gone
	bl	meas_restart_dac
.Llv_ans:
	mov	r0, r7
	bl	ocal_raw_copy
	movs	r0, #S_OK
	movs	r1, #RAW_SIZE
	pop	{r4, r5, r6, r7, r8, pc}
.Llv_notnow:
	movs	r0, #S_NOT_NOW
.Llv_refused:
	movs	r1, #0
	pop	{r4, r5, r6, r7, r8, pc}
.Llv_bad:
	movs	r0, #S_BAD_ARG
	movs	r1, #0
	pop	{r4, r5, r6, r7, r8, pc}
	.p2align 2
.Llv_min:
	.word	0x3D4CCCCD		@ 0.05
.Llv_max:
	.word	0x4015C28F		@ 2.34
	.ltorg

@ ----------------------------------------------------------------------------
@ ocal_cal_busy - r0 = 1 while a calibration runs: 0x200050E4 != 0, or the CALIBRATE job is
@   active (the test of ctl.s key_refused), else 0. Changes r1.
@ ocal_busy - the refusals in their order: r0 = S_NOT_NOW in powered-off mode
@   or after the power-off path ran, S_SAFETY while a calibration runs, S_BUSY while another
@   job runs or a rewrite of copy A is pending (SF_REWRITE_A), else 0. Changes r1.
@ ocal_lock_ok - the refusals of OCAL_LOCK: r0 = S_SAFETY while a calibration
@   runs, S_NOT_NOW in powered-off mode, after the power-off path ran or off screen 1, else 0.
@   Changes r1.
@ ----------------------------------------------------------------------------
	.thumb_func
	.type	ocal_cal_busy, %function
ocal_cal_busy:
	ldr	r1, =V_CAL_RUN
	ldr	r0, [r1]
	cmp	r0, #0
	bne	.Lcb_yes
	ldr	r1, =OWN_CTL
	ldr	r0, [r1, #CT_J_ACTIVE]
	cmp	r0, #0
	beq	.Lcb_no
	ldr	r0, [r1, #CT_J_CMD]
	cmp	r0, #C_CALIBRATE
	beq	.Lcb_yes
.Lcb_no:
	movs	r0, #0
	bx	lr
.Lcb_yes:
	movs	r0, #1
	bx	lr

	.global	ocal_busy
	.thumb_func
	.type	ocal_busy, %function
ocal_busy:
	push	{r4, lr}
	ldr	r4, =OWN_CTL
	ldr	r0, [r4, #CT_FLAGS]
	tst	r0, #CF_OFF | CF_OFF_WAIT
	bne	.Lbz_3
	bl	ocal_cal_busy
	cmp	r0, #0
	bne	.Lbz_6
	ldr	r0, [r4, #CT_J_ACTIVE]
	cmp	r0, #0
	bne	.Lbz_4
	ldr	r0, =own_save_flags
	ldr	r0, [r0]
	tst	r0, #SF_REWRITE_A
	bne	.Lbz_4
	movs	r0, #0
	pop	{r4, pc}
.Lbz_3:
	movs	r0, #S_NOT_NOW
	pop	{r4, pc}
.Lbz_4:
	movs	r0, #S_BUSY
	pop	{r4, pc}
.Lbz_6:
	movs	r0, #S_SAFETY
	pop	{r4, pc}

	.thumb_func
	.type	ocal_lock_ok, %function
ocal_lock_ok:
	push	{r4, lr}
	bl	ocal_cal_busy
	cmp	r0, #0
	bne	.Llo_6
	ldr	r1, =OWN_CTL
	ldr	r0, [r1, #CT_FLAGS]
	tst	r0, #CF_OFF | CF_OFF_WAIT
	bne	.Llo_3
	ldr	r1, =V_SCREEN
	ldr	r0, [r1]
	cmp	r0, #1
	bne	.Llo_3
	movs	r0, #0
	pop	{r4, pc}
.Llo_3:
	movs	r0, #S_NOT_NOW
	pop	{r4, pc}
.Llo_6:
	movs	r0, #S_SAFETY
	pop	{r4, pc}

	.ltorg

@ ============================================================================
@ Write and rollback
@ ============================================================================

@ ----------------------------------------------------------------------------
@ ocal_revoke - r0 = slot base: the revoke word base + 0x38 programmed 0 (one flash_word with
@   the gate opened before and closed after, whatever the result). Returns r0 = the flash
@   result (FL_*).
@ ----------------------------------------------------------------------------
	.thumb_func
	.type	ocal_revoke, %function
ocal_revoke:
	push	{r4, r5, r6, lr}
	mov	r4, r0
	ldr	r0, =OCAL_BASE
	bl	flash_ocal_gate		@ open
	add	r0, r4, #RH_REVOKE
	movs	r1, #0
	bl	flash_word
	mov	r5, r0
	movs	r0, #0
	bl	flash_ocal_gate		@ closed
	mov	r0, r5
	pop	{r4, r5, r6, pc}

@ ----------------------------------------------------------------------------
@ ocal_write_rec - r0 = slot base T, r1 = staged record, r2 = its length L (gate open). Steps
@   4..7 of the write: every page of T the record spans erased (flash_erase_page feeds before and
@   after each), the words ascending from T + 0 to T + L - 4 except T + 0x38 (left 0xFFFFFFFF)
@   and T + 0x3C, own_feed after every 256 programmed words, then T + 0x3C (the commit word),
@   then the read-back: T CRC-valid, own and in force with the staged sequence, and every word
@   equal to the staged record. Returns r0 = FL_OK or the first failure (FL_VERIFY for the
@   read-back).
@ ----------------------------------------------------------------------------
	.thumb_func
	.type	ocal_write_rec, %function
ocal_write_rec:
	push	{r4, r5, r6, r7, r8, lr}
	mov	r4, r0			@ r4 = T
	mov	r5, r1			@ r5 = staged record
	mov	r6, r2			@ r6 = L
	movs	r7, #0			@ r7 = page offset
.Lwr_erase:
	add	r0, r4, r7
	bl	flash_erase_page
	cmp	r0, #FL_OK
	bne	.Lwr_out
	add	r7, r7, #FLASH_PAGE
	cmp	r7, r6
	blo	.Lwr_erase
	movs	r7, #0			@ r7 = word offset
	movs	r8, #0			@ r8 = words since the last feed
.Lwr_word:
	cmp	r7, #RH_REVOKE
	beq	.Lwr_next		@ left erased: in force
	cmp	r7, #RH_CRC
	beq	.Lwr_next		@ programmed last
	add	r0, r4, r7
	ldr	r1, [r5, r7]
	bl	flash_word
	cmp	r0, #FL_OK
	bne	.Lwr_out
	adds	r8, r8, #1
	cmp	r8, #256
	bne	.Lwr_next
	bl	own_feed
	movs	r8, #0
.Lwr_next:
	adds	r7, r7, #4
	cmp	r7, r6
	blo	.Lwr_word
	add	r0, r4, #RH_CRC
	ldr	r1, [r5, #RH_CRC]
	bl	flash_word		@ the commit word
	cmp	r0, #FL_OK
	bne	.Lwr_out
	bl	own_feed
	mov	r0, r4
	bl	ocal_eval
	cmp	r0, #CL_ALL
	bne	.Lwr_verify
	ldr	r2, [r5, #RH_SEQ]
	cmp	r1, r2
	bne	.Lwr_verify
	movs	r7, #0
.Lwr_cmp:
	ldr	r0, [r4, r7]
	ldr	r1, [r5, r7]
	cmp	r0, r1
	bne	.Lwr_verify
	adds	r7, r7, #4
	cmp	r7, r6
	blo	.Lwr_cmp
	movs	r0, #FL_OK
	b	.Lwr_out
.Lwr_verify:
	movs	r0, #FL_VERIFY
.Lwr_out:
	pop	{r4, r5, r6, r7, r8, pc}

@ ----------------------------------------------------------------------------
@ ocal_socrc_new - the short / open CRC of a new record (F20): the active record's
@   +0x1C when its GAIN section is in use and the staged body (OCS_XTOT bytes at OCAL_STG +
@   0x40, validated) holds a GAIN body byte-identical to it, and (revision 8) the id-6 OFFS
@   body is unchanged too: none in the staged body with OCS_OFF 0, or one byte-identical to
@   the OCS_OFF body; else (a new, added or removed OFFS) ocal_shopen_crc now. Revision 10a: the
@   gain section compared is the one in use (OCS_GFMT): id 1 (1992 bytes) or id 9 (1560 bytes)
@   against the staged section of the same id; a staged body of the other gain format holds none
@   of that id, so the CRC of now. Returns r0. Changes r1..r3, r12.
@ ----------------------------------------------------------------------------
	.thumb_func
	.type	ocal_socrc_new, %function
ocal_socrc_new:
	push	{r4, r5, r6, lr}
	ldr	r4, =OWN_OCAL
	ldr	r5, [r4, #OCS_GAIN]	@ r5 = the active GAIN body or 0
	movs	r2, #SID_GAIN		@ r2 = its id
	movw	r6, #GE_SIZE * NFREQ	@ r6 = its length, 1992 bytes
	ldr	r0, [r4, #OCS_GFMT]
	cmp	r0, #SID_GAIN2
	bne	.Lsw_g
	ldr	r5, [r4, #OCS_G2]	@ format 9: the active GAIN2 body
	movs	r2, #SID_GAIN2
	movw	r6, #G2_LEN * NFREQ	@ 1560 bytes
.Lsw_g:
	cmp	r5, #0
	beq	.Lsw_cur
	ldr	r0, =OCAL_STG + RH_SIZE
	ldr	r1, [r4, #OCS_XTOT]
	bl	ocal_find		@ r0 = the staged section of that id or 0 (keeps r5, r6)
	cmp	r0, #0
	beq	.Lsw_cur
.Lsw_cmp:
	ldr	r1, [r0], #4
	ldr	r2, [r5], #4
	cmp	r1, r2
	bne	.Lsw_cur		@ a new GAIN: the CRC of now
	subs	r6, r6, #4
	bne	.Lsw_cmp
	ldr	r0, =OCAL_STG + RH_SIZE
	ldr	r1, [r4, #OCS_XTOT]
	movs	r2, #SID_OFFS
	bl	ocal_find		@ r0 = the staged OFFS body or 0
	ldr	r5, [r4, #OCS_OFF]	@ r5 = the OFFS body in use or 0
	cmp	r0, #0
	beq	.Lsw_onone
	cmp	r5, #0
	beq	.Lsw_cur		@ an OFFS added
	movw	r6, #OH_SIZE + 6 * OB_SIZE	@ 5848 bytes
.Lsw_ocmp:
	ldr	r1, [r0], #4
	ldr	r2, [r5], #4
	cmp	r1, r2
	bne	.Lsw_cur		@ a new OFFS: the CRC of now
	subs	r6, r6, #4
	bne	.Lsw_ocmp
	b	.Lsw_keep
.Lsw_onone:
	cmp	r5, #0
	bne	.Lsw_cur		@ the OFFS in use is removed
.Lsw_keep:
	ldr	r1, [r4, #OCS_ACT]
	ldr	r0, =OCAL_BASE
	add	r0, r0, r1, lsl #13
	ldr	r0, [r0, #RH_SOCRC]	@ the GAIN and the OFFS are unchanged: the CRC is kept
	pop	{r4, r5, r6, pc}
.Lsw_cur:
	bl	ocal_shopen_crc
	pop	{r4, r5, r6, pc}

@ ----------------------------------------------------------------------------
@ ocal_event - event 0x98 OCAL_CHANGED: active slot u8, sequence u32, flags u32 (ctl.s
@   ev_send, sent only while DTR is set).
@ ----------------------------------------------------------------------------
	.thumb_func
	.type	ocal_event, %function
ocal_event:
	push	{r4, lr}
	sub	sp, #16
	ldr	r4, =OWN_OCAL
	bl	ocal_flags
	str	r0, [sp, #5]
	ldr	r0, [r4, #OCS_ACT]
	strb	r0, [sp, #0]
	ldr	r0, [r4, #OCS_ASEQ]
	str	r0, [sp, #1]
	movs	r0, #E_OCAL
	mov	r1, sp
	movs	r2, #9
	bl	ev_send
	add	sp, #16
	pop	{r4, pc}

@ ----------------------------------------------------------------------------
@ ocal_commit - r0 = answer data. The staged body (OCAL_STG + 0x40, OCS_XTOT bytes) passed
@   ocal_validate and the refusals. The write: target T and sequence from flash (ocal_scan,
@   ocal_target, ocal_nextseq: 0 = status 3, nothing erased); the header staged (magic,
@   format 1, header size, length, sequence, UID, short / open CRC, reserved 0, revoke word
@   0xFFFFFFFF, CRC-32); the slots evaluated again and T compared with the active slot (equal:
@   status 5, result 1); flash_ocal_gate(OCAL_BASE); ocal_write_rec, once more on a failure;
@   flash_ocal_gate(0); ocal_load; on success the measurement restart (OCS_RST), the transfer
@   closed, event 0x98, and the active slot compared with T (differs: status 5, result 1).
@   Answer: result u8, active slot u8, sequence u32 (6 bytes) with status 0 or 5; status 3
@   without data. Returns r0 = status, r1 = data length.
@ ----------------------------------------------------------------------------
	.global	ocal_commit
	.thumb_func
	.type	ocal_commit, %function
ocal_commit:
	push	{r4, r5, r6, r7, r8, r9, r10, r11, lr}
	sub	sp, #36			@ scan table at sp + 0
	mov	r11, r0			@ r11 = answer data
	ldr	r4, =OWN_OCAL
	ldr	r5, =OCAL_STG		@ r5 = staged record (own.inc OCAL_STG)
	ldr	r6, [r4, #OCS_XTOT]
	adds	r6, r6, #RH_SIZE	@ r6 = L
	mov	r0, sp
	bl	ocal_scan
	mov	r0, sp
	bl	ocal_target
	mov	r7, r0			@ r7 = T
	mov	r0, sp
	mov	r1, r7
	bl	ocal_nextseq
	cmp	r0, #0
	beq	.Lcm_seq3
	mov	r8, r0			@ r8 = sequence
	ldr	r0, =REC_MAGIC
	str	r0, [r5, #0]
	ldr	r0, =RH_FMTWORD
	str	r0, [r5, #RH_FMT]
	str	r6, [r5, #RH_LEN]
	str	r8, [r5, #RH_SEQ]
	ldr	r1, =CHIP_UID
	ldr	r0, [r1, #0]
	str	r0, [r5, #RH_UID]
	ldr	r0, [r1, #4]
	str	r0, [r5, #RH_UID + 4]
	ldr	r0, [r1, #8]
	str	r0, [r5, #RH_UID + 8]
	bl	ocal_socrc_new
	str	r0, [r5, #RH_SOCRC]
	movs	r0, #0
	add	r1, r5, #RH_RES
	movs	r2, #6
.Lcm_res:
	str	r0, [r1], #4		@ 0x20..0x37 reserved, 0
	subs	r2, r2, #1
	bne	.Lcm_res
	mvn	r0, #0
	str	r0, [r5, #RH_REVOKE]	@ in force
	mvn	r0, #0
	mov	r1, r5
	movs	r2, #RH_REVOKE
	bl	own_crc32_update
	add	r1, r5, #RH_SIZE
	sub	r2, r6, #RH_SIZE
	bl	own_crc32_update
	mvns	r0, r0
	str	r0, [r5, #RH_CRC]
	mov	r0, sp			@ the second check, right before the first erase
	bl	ocal_scan
	mov	r0, sp
	bl	ocal_pick
	cmp	r0, r7
	beq	.Lcm_def
	ldr	r9, =OCAL_BASE
	add	r9, r9, r7, lsl #13	@ r9 = base of T
	ldr	r0, =OCAL_BASE
	bl	flash_ocal_gate		@ open the gate
	movs	r10, #2			@ r10 = attempts
.Lcm_try:
	mov	r0, r9
	mov	r1, r5
	mov	r2, r6
	bl	ocal_write_rec
	cmp	r0, #FL_OK
	beq	.Lcm_done
	subs	r10, r10, #1
	bne	.Lcm_try
	mov	r10, r0			@ r10 = the flash result of the second attempt
	movs	r0, #0
	bl	flash_ocal_gate		@ closed before the answer
	movs	r0, #0
	str	r0, [r4, #OCS_XON]
	bl	ocal_load
	strb	r10, [r11, #0]
	b	.Lcm_ans5
.Lcm_done:
	movs	r0, #0
	bl	flash_ocal_gate		@ closed before the load
	bl	ocal_load
	movs	r0, #1
	str	r0, [r4, #OCS_RST]	@ the measurement restarts its settle (2.3)
	movs	r0, #0
	str	r0, [r4, #OCS_XON]
	bl	ocal_event
	ldr	r0, [r4, #OCS_ACT]
	cmp	r0, r7
	bne	.Lcm_lost		@ G1: a commit that cannot take effect
	movs	r0, #FL_OK
	strb	r0, [r11, #0]
	ldr	r0, [r4, #OCS_ACT]
	strb	r0, [r11, #1]
	ldr	r0, [r4, #OCS_ASEQ]
	str	r0, [r11, #2]
	movs	r0, #S_OK
	movs	r1, #6
	b	.Lcm_ret
.Lcm_def:
	movs	r0, #0
	bl	flash_ocal_gate		@ closed (it was not opened)
.Lcm_lost:
	movs	r0, #FL_GATE
	strb	r0, [r11, #0]
.Lcm_ans5:
	ldr	r0, [r4, #OCS_ACT]
	strb	r0, [r11, #1]
	ldr	r0, [r4, #OCS_ASEQ]
	str	r0, [r11, #2]
	movs	r0, #S_STORAGE
	movs	r1, #6
	b	.Lcm_ret
.Lcm_seq3:
	movs	r0, #S_NOT_NOW
	movs	r1, #0
.Lcm_ret:
	add	sp, #36
	pop	{r4, r5, r6, r7, r8, r9, r10, r11, pc}

	.ltorg

@ ============================================================================
@ Command handlers 0x30..0x36 (cmd.s convention; MONITOR 0x37 is in cmd.s)
@ ============================================================================

@ ----------------------------------------------------------------------------
@ h_ocal_info - OCAL_INFO, 64 bytes: flags u32, active slot u8, format u8,
@   active length u16, active sequence u32, other sequence u32, active CRC u32, sections
@   present u8 (ids 0..7), gain frequencies u8, monitor frequencies u8, sections rejected u8
@   (ids 0..7), T_max u16, OFFS frequencies u8 (OCS_OFREQ: bit fi, id-6 valid bit 0 of the
@   section in use; 0 before revision 8), gain format u8 (revision 10a, OCS_GFMT: 0 none, 1, 9;
@   the pad 0 before), META time u32, META note 28 bytes, present u8 (ids 8..15, revision 10a),
@   rejected u8 (ids 8..15), pad 2 (0).
@ ----------------------------------------------------------------------------
	.global	h_ocal_info
	.thumb_func
	.type	h_ocal_info, %function
h_ocal_info:
	push	{r4, r5, r6, r7, r8, lr}
	mov	r6, r2			@ r6 = answer
	ldr	r4, =OWN_OCAL
	bl	ocal_flags
	str	r0, [r6, #0]
	ldr	r5, [r4, #OCS_ACT]
	strb	r5, [r6, #4]
	movs	r0, #0			@ format
	movs	r1, #0			@ length
	movs	r2, #0			@ CRC
	cmp	r5, #1
	bhi	.Lin_store
	ldr	r3, =OCAL_BASE
	add	r3, r3, r5, lsl #13
	ldrh	r0, [r3, #RH_FMT]
	ldr	r1, [r3, #RH_LEN]
	ldr	r2, [r3, #RH_CRC]
.Lin_store:
	strb	r0, [r6, #5]
	strh	r1, [r6, #6]
	str	r2, [r6, #16]
	ldr	r0, [r4, #OCS_ASEQ]
	str	r0, [r6, #8]
	ldr	r0, [r4, #OCS_OSEQ]
	str	r0, [r6, #12]
	ldr	r0, [r4, #OCS_PRES]
	strb	r0, [r6, #20]
	ldr	r0, [r4, #OCS_GFREQ]
	strb	r0, [r6, #21]
	ldr	r0, [r4, #OCS_MFREQ]
	strb	r0, [r6, #22]
	ldr	r0, [r4, #OCS_REJ]
	strb	r0, [r6, #23]
	ldr	r0, [r4, #OCS_TMAX]
	strh	r0, [r6, #24]
	ldr	r0, [r4, #OCS_OFREQ]
	strb	r0, [r6, #26]		@ OFFS frequencies
	ldr	r0, [r4, #OCS_GFMT]
	strb	r0, [r6, #27]		@ gain format in use
	movs	r0, #0
	str	r0, [r6, #60]		@ bytes 60..63 0, then 60 / 61 below
	ldr	r0, [r4, #OCS_PRES]
	lsrs	r0, r0, #8
	strb	r0, [r6, #60]		@ present bits of ids 8..15
	ldr	r0, [r4, #OCS_REJ]
	lsrs	r0, r0, #8
	strb	r0, [r6, #61]		@ rejected bits of ids 8..15
	ldr	r1, [r4, #OCS_META]	@ META body: time u32, note 28 bytes
	add	r2, r6, #28
	movs	r3, #8
.Lin_meta:
	movs	r0, #0
	cmp	r1, #0
	it	ne
	ldrne	r0, [r1], #4
	str	r0, [r2], #4
	subs	r3, r3, #1
	bne	.Lin_meta
	movs	r0, #S_OK
	movs	r1, #INFO_LEN
	pop	{r4, r5, r6, r7, r8, pc}

@ ----------------------------------------------------------------------------
@ h_ocal_read - OCAL_READ: slot u8 (0, 1), offset u16, length u16 (1..256), offset + length
@   <= 0x2000, exactly 5 bytes; else status 2. Answer: those bytes of the slot as in flash.
@ ----------------------------------------------------------------------------
	.global	h_ocal_read
	.thumb_func
	.type	h_ocal_read, %function
h_ocal_read:
	push	{r4, r5, r6, r7, r8, lr}
	cmp	r1, #5
	bne	.Lrd_bad
	ldrb	r4, [r0, #0]		@ slot
	ldrh	r5, [r0, #1]		@ offset
	ldrh	r6, [r0, #3]		@ length
	cmp	r4, #1
	bhi	.Lrd_bad
	cmp	r6, #0
	beq	.Lrd_bad
	cmp	r6, #256
	bhi	.Lrd_bad
	add	r3, r5, r6
	cmp	r3, #OCAL_SLOT
	bhi	.Lrd_bad
	ldr	r1, =OCAL_BASE
	add	r1, r1, r4, lsl #13
	add	r1, r1, r5		@ r1 = first byte
	mov	r7, r6
.Lrd_copy:
	ldrb	r3, [r1], #1
	strb	r3, [r2], #1
	subs	r7, r7, #1
	bne	.Lrd_copy
	movs	r0, #S_OK
	mov	r1, r6
	pop	{r4, r5, r6, r7, r8, pc}
.Lrd_bad:
	movs	r0, #S_BAD_ARG
	movs	r1, #0
	pop	{r4, r5, r6, r7, r8, pc}

@ ----------------------------------------------------------------------------
@ h_ocal_write - OCAL_WRITE: confirmation u16 0x4F4B, offset u16, total u16
@   (8..0x1FA0, multiple of 4), CRC-32 u32 of the whole body, chunk = the bytes after byte 10
@   (1..502). The chunks are staged at OCAL_STG + 0x40 + offset; total <= BODY_MAX and
@   offset + chunk <= total are tested before any store, so every store lies in OCAL_STG + 0x40
@   .. 0x2001FFDF. The staging buffer is not cleared at a start: stale bytes cannot pass, since a
@   transfer starts only at offset 0 (OCS_XON, cleared at every start) and the last chunk
@   passes only with the CRC-32 of the whole body. A chunk at offset 0 starts a new transfer; another chunk must start at the
@   offset the previous answer named with the same total and CRC; a chunk ending beyond the
@   total: status 2 (no data), the transfer as it was. A chunk that does not complete the body:
@   answer the next offset u16. The last chunk: transfer CRC (status 7), ocal_validate (status
@   2 with section id u8 and entry index u16), ocal_busy (3 / 6 / 4), ocal_commit (0 / 5 with
@   result, slot, sequence; 3 when the sequence cannot win). A refused last chunk leaves the
@   transfer open at its offset.
@ ----------------------------------------------------------------------------
	.global	h_ocal_write
	.thumb_func
	.type	h_ocal_write, %function
h_ocal_write:
	push	{r4, r5, r6, r7, r8, lr}
	mov	r7, r2			@ r7 = answer
	cmp	r1, #11
	blo	.Lwt_bad
	mov	r8, r0			@ r8 = payload
	sub	r6, r1, #10		@ r6 = chunk length
	cmp	r6, #CHUNK_MAX
	bhi	.Lwt_bad
	ldrh	r0, [r8, #0]
	movw	r1, #CONFIRM_OK
	cmp	r0, r1
	bne	.Lwt_bad
	ldrh	r5, [r8, #4]		@ r5 = total
	cmp	r5, #BODY_MIN
	blo	.Lwt_bad
	cmp	r5, #BODY_MAX
	bhi	.Lwt_bad
	tst	r5, #3
	bne	.Lwt_bad
	ldrh	r4, [r8, #2]		@ r4 = offset
	add	r0, r4, r6
	cmp	r0, r5
	bhi	.Lwt_bad		@ beyond the total
	ldr	r3, =OWN_OCAL
	ldr	r2, [r8, #6]		@ r2 = body CRC
	cmp	r4, #0
	beq	.Lwt_new
	ldr	r0, [r3, #OCS_XON]
	cmp	r0, #0
	beq	.Lwt_bad
	ldr	r0, [r3, #OCS_XNEXT]
	cmp	r0, r4
	bne	.Lwt_bad
	ldr	r0, [r3, #OCS_XTOT]
	cmp	r0, r5
	bne	.Lwt_bad
	ldr	r0, [r3, #OCS_XCRC]
	cmp	r0, r2
	bne	.Lwt_bad
	b	.Lwt_copy
.Lwt_new:
	movs	r0, #1
	str	r0, [r3, #OCS_XON]	@ a new transfer: the staged bytes start again
	str	r5, [r3, #OCS_XTOT]
	str	r2, [r3, #OCS_XCRC]
.Lwt_copy:
	ldr	r0, =OCAL_STG + RH_SIZE
	add	r0, r0, r4
	add	r1, r8, #10
	mov	r2, r6
.Lwt_byte:
	ldrb	r12, [r1], #1
	strb	r12, [r0], #1
	subs	r2, r2, #1
	bne	.Lwt_byte
	add	r0, r4, r6
	str	r0, [r3, #OCS_XNEXT]
	cmp	r0, r5
	beq	.Lwt_last
	strh	r0, [r7, #0]		@ the next expected offset
	movs	r0, #S_OK
	movs	r1, #2
	pop	{r4, r5, r6, r7, r8, pc}
.Lwt_last:
	ldr	r0, =OCAL_STG + RH_SIZE
	mov	r1, r5
	bl	own_crc32
	ldr	r3, =OWN_OCAL
	ldr	r1, [r3, #OCS_XCRC]
	cmp	r0, r1
	bne	.Lwt_crc
	ldr	r0, =OCAL_STG + RH_SIZE
	mov	r1, r5
	bl	ocal_validate
	cmp	r0, #0
	bne	.Lwt_inval
	bl	ocal_busy
	cmp	r0, #0
	bne	.Lwt_reopen
	mov	r0, r7
	bl	ocal_commit
	cmp	r0, #S_NOT_NOW
	beq	.Lwt_reopen
	pop	{r4, r5, r6, r7, r8, pc}	@ status 0 or 5, 6 bytes
.Lwt_reopen:
	ldr	r3, =OWN_OCAL
	str	r4, [r3, #OCS_XNEXT]	@ open at the offset of this chunk
	movs	r1, #0
	pop	{r4, r5, r6, r7, r8, pc}
.Lwt_inval:
	strb	r1, [r7, #0]		@ section id
	strh	r2, [r7, #1]		@ entry index
	ldr	r3, =OWN_OCAL
	str	r4, [r3, #OCS_XNEXT]
	movs	r0, #S_BAD_ARG
	movs	r1, #3
	pop	{r4, r5, r6, r7, r8, pc}
.Lwt_crc:
	str	r4, [r3, #OCS_XNEXT]
	movs	r0, #S_XFER_CRC
	movs	r1, #0
	pop	{r4, r5, r6, r7, r8, pc}
.Lwt_bad:
	movs	r0, #S_BAD_ARG
	movs	r1, #0
	pop	{r4, r5, r6, r7, r8, pc}

	.ltorg

@ ----------------------------------------------------------------------------
@ h_ocal_rollback - OCAL_ROLLBACK: confirmation u16 0x4F4B, mode u8, exactly 3
@   bytes (else status 2); the refusals of ocal_busy. Mode 0: the active record's revoke word
@   (status 3 when none is active). Mode 1: every own, in-force, format-1 record, the older
@   first (slot 1 first on equal sequences; status 3 when none qualifies). Then ocal_load, the
@   measurement restart, event 0x98. Answer: active slot u8, sequence u32, flags u32 with
@   status 0, or 5 when a revoke failed (the remaining one is not tried).
@ ----------------------------------------------------------------------------
	.global	h_ocal_rollback
	.thumb_func
	.type	h_ocal_rollback, %function
h_ocal_rollback:
	push	{r4, r5, r6, r7, r8, lr}
	sub	sp, #32			@ scan table
	mov	r7, r2			@ r7 = answer
	cmp	r1, #3
	bne	.Lrb_bad
	ldrh	r1, [r0, #0]
	movw	r2, #CONFIRM_OK
	cmp	r1, r2
	bne	.Lrb_bad
	ldrb	r4, [r0, #2]		@ r4 = mode
	cmp	r4, #1
	bhi	.Lrb_bad
	bl	ocal_busy
	cmp	r0, #0
	bne	.Lrb_status
	mov	r0, sp
	bl	ocal_scan
	ldr	r6, =OCAL_BASE		@ r6 = slot 0 base
	cmp	r4, #0
	bne	.Lrb_m1
	mov	r0, sp
	bl	ocal_pick
	cmp	r0, #0xFF
	beq	.Lrb_none
	add	r0, r6, r0, lsl #13
	bl	ocal_revoke
	mov	r5, r0			@ r5 = result
	b	.Lrb_done
.Lrb_m1:
	movs	r8, #0			@ r8 = bit 0 slot 0 qualifies, bit 1 slot 1
	ldr	r0, [sp, #SC_CLS]
	ldr	r1, [sp, #SC_FMT]
	cmp	r0, #CL_ALL
	bne	.Lrb_q1
	cmp	r1, #1
	it	eq
	orreq	r8, r8, #1
.Lrb_q1:
	ldr	r0, [sp, #SC_SIZE + SC_CLS]
	ldr	r1, [sp, #SC_SIZE + SC_FMT]
	cmp	r0, #CL_ALL
	bne	.Lrb_q2
	cmp	r1, #1
	it	eq
	orreq	r8, r8, #2
.Lrb_q2:
	cmp	r8, #0
	beq	.Lrb_none
	cmp	r8, #3
	beq	.Lrb_two
	subs	r0, r8, #1		@ the one slot: 0 or 1
	add	r0, r6, r0, lsl #13
	bl	ocal_revoke
	mov	r5, r0
	b	.Lrb_done
.Lrb_two:
	movs	r8, #1			@ r8 = first slot: slot 1 unless slot 0 is older
	ldr	r0, [sp, #SC_SEQ]
	ldr	r1, [sp, #SC_SIZE + SC_SEQ]
	cmp	r0, r1
	it	lo
	movlo	r8, #0
	add	r0, r6, r8, lsl #13
	bl	ocal_revoke		@ the older record first (G2)
	mov	r5, r0
	cmp	r5, #FL_OK
	bne	.Lrb_done
	rsb	r8, r8, #1
	add	r0, r6, r8, lsl #13
	bl	ocal_revoke
	mov	r5, r0
.Lrb_done:
	bl	ocal_load
	ldr	r4, =OWN_OCAL
	movs	r0, #1
	str	r0, [r4, #OCS_RST]
	bl	ocal_event
	ldr	r0, [r4, #OCS_ACT]
	strb	r0, [r7, #0]
	ldr	r0, [r4, #OCS_ASEQ]
	str	r0, [r7, #1]
	bl	ocal_flags
	str	r0, [r7, #5]
	movs	r0, #S_OK
	cmp	r5, #FL_OK
	it	ne
	movne	r0, #S_STORAGE
	movs	r1, #9
	b	.Lrb_ret
.Lrb_none:
	movs	r0, #S_NOT_NOW
	movs	r1, #0
	b	.Lrb_ret
.Lrb_bad:
	movs	r0, #S_BAD_ARG
.Lrb_status:
	movs	r1, #0
.Lrb_ret:
	add	sp, #32
	pop	{r4, r5, r6, r7, r8, pc}

@ ----------------------------------------------------------------------------
@ h_ocal_lock - OCAL_LOCK: c5 u8 (0..7), c6 u8 (0..7), c8 u8 (0..3), exactly 3
@   bytes, or 0xFF 0xFF 0xFF to release (always allowed). A code out of range or another
@   length: status 2; then ocal_lock_ok (6 while a calibration runs; 3 powered off, after the
@   power-off path or off screen 1). The lock word stored and its tick noted (meas.s applies
@   the codes at the next acquisition). Answer: the OCAL_RAW record of the last window.
@ h_ocal_raw - OCAL_RAW: the raw record, 64 bytes (the request payload is not read); while
@   locked the 30 s lock timeout starts again.
@ ----------------------------------------------------------------------------
	.global	h_ocal_lock
	.thumb_func
	.type	h_ocal_lock, %function
h_ocal_lock:
	push	{r4, r5, r6, r7, r8, lr}
	mov	r7, r2
	cmp	r1, #3
	bne	.Llk_bad
	ldrb	r4, [r0, #0]
	ldrb	r5, [r0, #1]
	ldrb	r6, [r0, #2]
	and	r1, r4, r5
	and	r1, r1, r6
	cmp	r1, #0xFF
	beq	.Llk_rel		@ 0xFF 0xFF 0xFF
	cmp	r4, #7
	bhi	.Llk_bad
	cmp	r5, #7
	bhi	.Llk_bad
	cmp	r6, #3
	bhi	.Llk_bad
	bl	ocal_lock_ok
	cmp	r0, #0
	bne	.Llk_refused
	orr	r0, r4, r5, lsl #8
	orr	r0, r0, r6, lsl #16
	orr	r0, r0, #LOCK_ON
	ldr	r4, =OWN_OCAL
	str	r0, [r4, #OCS_LOCK]
	bl	now
	str	r0, [r4, #OCS_LOCKT]
	b	.Llk_ans
.Llk_rel:
	bl	ocal_unlock
.Llk_ans:
	mov	r0, r7
	bl	ocal_raw_copy
	movs	r0, #S_OK
	movs	r1, #RAW_SIZE
	pop	{r4, r5, r6, r7, r8, pc}
.Llk_refused:
	movs	r1, #0
	pop	{r4, r5, r6, r7, r8, pc}
.Llk_bad:
	movs	r0, #S_BAD_ARG
	movs	r1, #0
	pop	{r4, r5, r6, r7, r8, pc}

	.global	h_ocal_raw
	.thumb_func
	.type	h_ocal_raw, %function
h_ocal_raw:
	push	{r4, r5, r6, r7, r8, lr}
	mov	r7, r2
	ldr	r4, =OWN_OCAL
	ldr	r0, [r4, #OCS_LOCK]
	cmp	r0, #0
	beq	.Lrr_copy
	bl	now
	str	r0, [r4, #OCS_LOCKT]	@ the lock timeout starts again
.Lrr_copy:
	mov	r0, r7
	bl	ocal_raw_copy
	movs	r0, #S_OK
	movs	r1, #RAW_SIZE
	pop	{r4, r5, r6, r7, r8, pc}

@ ----------------------------------------------------------------------------
@ ocal_raw_copy - r0 = destination (any alignment): the 64 raw-record bytes. Changes r1..r3.
@ ----------------------------------------------------------------------------
	.thumb_func
	.type	ocal_raw_copy, %function
ocal_raw_copy:
	ldr	r1, =OWN_OCAL + OCS_RAW
	movs	r2, #RAW_SIZE / 4
.Lrc_word:
	ldr	r3, [r1], #4
	str	r3, [r0], #4
	subs	r2, r2, #1
	bne	.Lrc_word
	bx	lr

@ ----------------------------------------------------------------------------
@ h_ocal_trace - OCAL_TRACE: op u8 (0 disarm, 1 arm, 2 read), start u8 (read
@   only, 0..31; absent = 0). Op 0: idle; op 1: armed, 0 entries. Every op answers state u8,
@   kind u8, change tick u32, count u8, n u8 (entries from start, at most 31) and the n
@   entries of 16 bytes. Op above 2 or start above 31: status 2.
@ ----------------------------------------------------------------------------
	.global	h_ocal_trace
	.thumb_func
	.type	h_ocal_trace, %function
h_ocal_trace:
	push	{r4, r5, r6, r7, r8, lr}
	mov	r7, r2
	cmp	r1, #1
	blo	.Ltr_bad
	ldrb	r4, [r0, #0]		@ r4 = op
	movs	r5, #0			@ r5 = start
	cmp	r1, #2
	it	hs
	ldrbhs	r5, [r0, #1]
	cmp	r4, #2
	bhi	.Ltr_bad
	cmp	r5, #TRACE_N - 1
	bhi	.Ltr_bad
	ldr	r6, =OWN_OCAL
	cmp	r4, #2
	beq	.Ltr_ans
	str	r4, [r6, #OCS_TST]	@ 0 idle or 1 armed
	movs	r0, #0
	str	r0, [r6, #OCS_TCNT]
	movs	r5, #0
.Ltr_ans:
	ldr	r0, [r6, #OCS_TST]
	strb	r0, [r7, #0]
	ldr	r0, [r6, #OCS_TKIND]
	strb	r0, [r7, #1]
	ldr	r0, [r6, #OCS_TTICK]
	str	r0, [r7, #2]
	ldr	r1, [r6, #OCS_TCNT]
	strb	r1, [r7, #6]
	subs	r1, r1, r5		@ r1 = entries from start
	it	lt
	movlt	r1, #0
	cmp	r1, #TRACE_PER
	it	hi
	movhi	r1, #TRACE_PER
	strb	r1, [r7, #7]
	mov	r8, r1			@ r8 = n
	add	r0, r7, #8
	add	r2, r6, #OCS_TRACE
	add	r2, r2, r5, lsl #4
	lsls	r3, r1, #2		@ words to copy
	cmp	r3, #0
	beq	.Ltr_done
.Ltr_copy:
	ldr	r1, [r2], #4
	str	r1, [r0], #4
	subs	r3, r3, #1
	bne	.Ltr_copy
.Ltr_done:
	movs	r0, #S_OK
	lsls	r1, r8, #4
	adds	r1, r1, #8
	pop	{r4, r5, r6, r7, r8, pc}
.Ltr_bad:
	movs	r0, #S_BAD_ARG
	movs	r1, #0
	pop	{r4, r5, r6, r7, r8, pc}

	.ltorg
