import re
from pathlib import Path

import pytest

from zoomms import asm, patcher
from tests.stock import with_stock

ROOT = Path(__file__).resolve().parent.parent
PATCH = patcher.load(ROOT / "patches/tempo-hold.yaml")
OTHERS = [patcher.load(ROOT / f"patches/{n}.yaml") for n in ("midi-cc", "midi-clock", "midi-settings")]
BUILDS = PATCH["builds"]
H, H2 = 0x1181FA80, 0x1181FF20  # the same L2 on both OSes

# (call site, trampoline, vector) per OS: docs/dev/ms70cdr-addresses.md, tempo-hold.
SITES = {
    "ms70cdr-2.10": [
        (0xC00BB050, 0xC00CB62C, H + 0),    # tempo screen draw
        (0xC00ACFE8, 0xC00D1770, H + 8),    # knob turn
        (0xC00AC8D0, 0xC00D1BF0, H + 16),   # knob press tap
        (0xC00AC930, 0xC00D1BF0, H + 16),   # footswitch tap
        (0xC00ACB0C, 0xC00D2F30, H + 24),   # footswitch flip
        (0xC00AD1B8, 0xC00D3AF0, H + 32),   # footswitch release
        (0xC00ACF6C, 0xC00D4090, H + 40),   # type hold 228
        (0xC00ACF40, 0xC00D4090, H + 40),   # type hold 229
        (0xC00ACF10, 0xC00D4090, H + 40),   # cursor hold 230/231
        (0xC00ACFC0, 0xC00D4270, H2 + 0),   # footswitch hold
        (0xC00ACBC4, 0xC00D47B0, H2 + 8),   # AUTO SAVE check
        (0xC00AD0D8, 0xC00D86F0, H2 + 16),  # type release 69
        (0xC00AD088, 0xC00D86F0, H2 + 16),  # type release 71
        (0xC00AD038, 0xC00D86F0, H2 + 16),  # cursor release 73/75
        (0xC00AD170, 0xC00D8D10, 0x1181E7C0),  # middle knob release
    ],
    "ms50g-3.10": [
        (0xC00BA930, 0xC00CBA70, H + 0),
        (0xC00AD10C, 0xC00D1BB0, H + 8),
        (0xC00AC9F0, 0xC00D2030, H + 16),
        (0xC00ACA50, 0xC00D2030, H + 16),
        (0xC00ACC2C, 0xC00D3370, H + 24),
        (0xC00AD2D8, 0xC00D3F30, H + 32),
        (0xC00AD090, 0xC00D44D0, H + 40),
        (0xC00AD064, 0xC00D44D0, H + 40),
        (0xC00AD034, 0xC00D44D0, H + 40),
        (0xC00AD0E4, 0xC00D46B0, H2 + 0),
        (0xC00ACCE4, 0xC00D4BF0, H2 + 8),
        (0xC00AD1F8, 0xC00D8B70, H2 + 16),
        (0xC00AD1A8, 0xC00D8B70, H2 + 16),
        (0xC00AD158, 0xC00D8B70, H2 + 16),
        (0xC00AD290, 0xC00D9190, 0x1181E7C0),
    ],
}
# Per OS: tuner softkey site, its trampoline, the "EXIT" string; HOLD FOR press
# and release sites, the tempo timeout word, the TAP label word and its new
# lo16 ("TEMPO"), the tempo box.
OS = {
    "ms70cdr-2.10": dict(tuner=(0xC00BAD40, 0xC00DAA30, 0xC00E90FC), hold_for=(0xC00ACAB8, 0xC00AC920),
                         timeout=0xC00CCCC8, label=(0xC00CB2A8, 0xB0DC), box=0xC00EB700),
    "ms50g-3.10": dict(tuner=(0xC00BA5E8, 0xC00DAFD0, 0xC00E9597), hold_for=(0xC00ACBD8, 0xC00ACA40),
                       timeout=0xC00CB96C, label=(0xC00CB3C8, 0xB13F), box=0xC00EBB64),
}
SITE_CASES = [(b, *s) for b in BUILDS for s in SITES[b]]


def _word(entry):
    return int.from_bytes(bytes.fromhex(entry["data"]), "little")


def _at(addr, build):
    return next(e for e in PATCH["write"] if e["addr"] == addr and e["model"] == build)


def _sections(build):
    return [e for e in PATCH["section"] if e["model"] == build]


@pytest.mark.skipif(not asm.available(), reason="tic6x binutils not installed")
def test_patch_bytes_match_assembly_source():
    for kind in ("write", "section"):
        for entry in PATCH[kind]:
            if "source" in entry:
                code = asm.assemble(ROOT / entry["source"], entry["addr"], whole_packets=kind == "section",
                                    build=entry["model"])
                assert code == bytes.fromhex(entry["data"]), entry["source"]


@pytest.mark.parametrize("build,site,tramp,vector", SITE_CASES)
def test_call_sites_reach_their_vector(build, site, tramp, vector):
    entry = _at(site, build)
    old, word = int.from_bytes(bytes.fromhex(with_stock(entry)["expect"]), "little"), _word(entry)
    assert word & 0xF000007F == old & 0xF000007F  # only the displacement changes
    disp = (word >> 7) & 0x1FFFFF
    disp = disp - (1 << 21) if disp & (1 << 20) else disp
    assert (site & ~31) + 4 * disp == tramp
    assert word & 0x7E == 0x12 and word >> 28 == 1  # callp .S2
    t = bytes.fromhex(_at(tramp, build)["data"])
    assert len(t) <= 16
    lo = (int.from_bytes(t[0:4], "little") >> 7) & 0xFFFF
    hi = (int.from_bytes(t[4:8], "little") >> 7) & 0xFFFF
    assert (hi << 16 | lo) == vector


@pytest.mark.parametrize("build", BUILDS)
def test_tuner_label_trampoline(build):
    site, tramp, exit_str = OS[build]["tuner"]
    entry = _at(site, build)
    disp = (_word(entry) >> 7) & 0x1FFFFF
    disp = disp - (1 << 21) if disp & (1 << 20) else disp
    assert (site & ~31) + 4 * disp == tramp
    t = bytes.fromhex(_at(tramp, build)["data"])
    lo = (int.from_bytes(t[0:4], "little") >> 7) & 0xFFFF
    hi = (int.from_bytes(t[4:8], "little") >> 7) & 0xFFFF
    assert (hi << 16 | lo) == exit_str  # stock "EXIT"
    b = int.from_bytes(t[8:12], "little")
    d = (b >> 7) & 0x1FFFFF
    d = d - (1 << 21) if d & (1 << 20) else d
    assert b & 0xF000007F == 0x12 and (tramp & ~31) + 4 * d == 0xC009F8F0  # b .S2 softkey


@pytest.mark.parametrize("build", BUILDS)
def test_word_patches(build):
    def cst(addr):  # mvk: register, 16-bit constant, p-bit
        w = _word(_at(addr, build))
        assert w & 0x7C == 0x28
        return (w >> 23) & 31, (w >> 7) & 0xFFFF, w & 1
    press, release = OS[build]["hold_for"]
    label, tempo_lo = OS[build]["label"]
    assert cst(press) == (4, 1, 0)            # a4 = 1: "HOLD FOR is TEMPO"
    assert cst(release) == (4, 1, 0)
    assert cst(OS[build]["timeout"]) == (6, 2000, 1)  # tempo screen closes after 2 s
    assert cst(label) == (4, tempo_lo, 0)     # mvkh 0xC00E: "TEMPO"


@pytest.mark.parametrize("build", BUILDS)
def test_tempo_box_reaches_bottom_row(build):
    box = bytes.fromhex(_at(OS[build]["box"], build)["data"])
    x, y, w, h = (int.from_bytes(box[k:k + 2], "little") for k in range(0, 8, 2))
    assert (x, w) == (4, 120) and y + h - 1 == 63
    assert "TEXT_Y, 53" in (ROOT / "asm/tempo_hold/hold.inc").read_text()  # 7-px font: rows 53-59


def test_shared_addresses():
    inc = (ROOT / "asm/tempo_hold/hold.inc").read_text()
    settings = (ROOT / "asm/midi_settings/settings.S").read_text()
    assert "HV, 0x1181EA24" in inc and "V_HOLDM, 36" in settings  # settings base + 36
    assert "HOLD_WORD, 0xC009D920" in inc and "HOLD_WORD, 0xC009D920" in settings
    # hold.S's variables are settings.S's trailing zero words
    assert re.search(r"V_HOLDM\n\s+\.word\s+0, 0, 0, 0, 0, 0 +; \+40\.\. hold\.S", settings)


@pytest.mark.parametrize("build", BUILDS)
def test_strings(build):
    sec = bytes.fromhex(_sections(build)[0]["data"])
    assert b"TURN OR TAP\0" in sec and b"MIDI CLOCK\0" in sec


@pytest.mark.parametrize("build", BUILDS)
def test_sections_fit_free_l2(build):
    a, b, c, d = _sections(build)
    # knob_accel.S: the end of looper.S's DDR budget, before midi-cc's handler
    assert d["addr"] == 0xC00F2700 and d["addr"] + len(bytes.fromhex(d["data"])) <= 0xC00F2800
    looper, cc = (patcher.load(ROOT / f"patches/{n}.yaml") for n in ("looper", "midi-cc"))
    l2 = next(e for e in looper["section"] if e["addr"] == 0xC00F2200)
    assert l2["addr"] + len(bytes.fromhex(l2["data"])) <= 0xC00F2700
    assert any(e["addr"] == 0xC00F2800 and e["model"] == build for e in cc["section"])
    assert c["addr"] == 0x1181E7C0 and len(bytes.fromhex(c["data"])) <= 64  # clock vars end .. poll.S
    assert a["addr"] == H and H + len(bytes.fromhex(a["data"])) <= 0x1181FF00  # transport block
    assert b["addr"] == H2 and H2 + len(bytes.fromhex(b["data"])) <= 0x11820000  # end of L2
    settings = next(o for o in OTHERS if o["name"] == "midi-settings")["section"][0]
    assert settings["addr"] + len(bytes.fromhex(settings["data"])) <= H


@pytest.mark.parametrize("build", BUILDS)
def test_no_overlap(build):
    def spans(p):
        for e in p.get("write", []) + p.get("section", []):
            if e["model"] == build:
                yield e["addr"], e["addr"] + len(bytes.fromhex(e["data"]))
    ours = list(spans(PATCH))
    theirs = [s for o in OTHERS for s in spans(o)]
    for i, (a, b) in enumerate(ours):
        for c, d in ours[i + 1:] + theirs:
            assert b <= c or d <= a, hex(a)


def _accel(same, steps, iv):
    """knob_accel.S, written out: the mixer's knob_step with range 210."""
    if not same or not steps or iv >= 20:
        return steps
    x = (21 - iv) * steps * 210
    s = abs(x) // 150 * (1 if x > 0 else -1)  # C6x signed divide truncates
    return s or steps


def test_knob_accel_curve():
    src = (ROOT / "asm/tempo_hold/knob_accel.S").read_text()
    assert "mvk     .S1     210, a6" in src and "mvk     .S2     150, b4" in src
    assert "mvk     .S1     20, a0" in src and "mvk     .S1     21, a0" in src
    assert "KNOB_ACCEL, 0xC00F2700" in (ROOT / "asm/tempo_hold/hold.inc").read_text()
    assert [_accel(False, 1, 0), _accel(True, 1, 25), _accel(True, 1, 19),
            _accel(True, 1, 0), _accel(True, -2, 10), _accel(True, 0, 0)] == [1, 1, 2, 29, -30, 0]
