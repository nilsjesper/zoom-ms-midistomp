from pathlib import Path

import pytest

from zoomms import asm, patcher

ROOT = Path(__file__).resolve().parent.parent
PATCH = patcher.load(ROOT / "patches/midi-settings.yaml")
OTHERS = [patcher.load(ROOT / f"patches/{n}.yaml") for n in ("midi-cc", "midi-clock")]
BUILDS = PATCH["builds"]
BASE = 0x1181EA00

# Per build: (call site, trampoline, vector offset) for each hook, the switch
# table words for screens 1, 14 and 13, the CC call site midi-cc set up, and
# the stock "TUNER" and "TEMPO" strings HOLD FOR names.
CALLS = {
    "ms70cdr-2.10": [
        (0xC00A8310, 0xC00BEC90, 64),   # menu keys
        (0xC00A9398, 0xC00C1FC4, 72),   # menu draw
        (0xC00BA3D4, 0xC00B9EC8, 128),  # settings pack
        (0xC00BA77C, 0xC00BD9E4, 136),  # settings unpack
        (0xC00AEE6C, 0xC00B2D0C, 144),  # CC
        (0xC00AEE90, 0xC00B2D0C, 144),  # PC
        (0xC00B8B14, 0xC00C492C, 152),  # record 51 load
        (0xC00B8420, 0xC00C6968, 160),  # record 51 save
    ],
    "ms50g-3.10": [
        (0xC00A8360, 0xC00BEDF0, 64),
        (0xC00A9400, 0xC00C2164, 72),
        (0xC00B9CF4, 0xC00B97E8, 128),
        (0xC00BA09C, 0xC00BDB44, 136),
        (0xC00AF088, 0xC00B2FAC, 144),
        (0xC00AF0AC, 0xC00B2FAC, 144),
        (0xC00B8DD4, 0xC00C4AAC, 152),
        (0xC00B86E0, 0xC00C5D88, 160),
    ],
}
TABLES = {  # screen 1 keys, 1 draw, 14 keys, 14 draw, 13 keys, 13 draw
    "ms70cdr-2.10": [0xC00EEFA0, 0xC00EEBB4, 0xC00EEFD4, 0xC00EEBE8, 0xC00EEFD0, 0xC00EEBE4],
    "ms50g-3.10": [0xC00EF300, 0xC00EF2BC, 0xC00EF334, 0xC00EF2F0, 0xC00EF330, 0xC00EF2EC],
}
CC_SITE = {"ms70cdr-2.10": 0xC00AEE6C, "ms50g-3.10": 0xC00AF088}
TUNER_TEMPO = {"ms70cdr-2.10": [0xC00E909F, 0xC00EB0DC], "ms50g-3.10": [0xC00E953F, 0xC00EB13F]}


def entries(kind, build):
    return [e for e in PATCH[kind] if e["model"] == build]


def _sec(build):
    return bytes.fromhex(entries("section", build)[0]["data"])


def _word(entry):
    return int.from_bytes(bytes.fromhex(entry["data"]), "little")


def _at(build, addr):
    return next(e for e in entries("write", build) if e["addr"] == addr)


def _sec_word(sec, addr):
    return int.from_bytes(sec[addr - BASE:addr - BASE + 4], "little")


def _sec_str(sec, addr):
    return sec[addr - BASE:].split(b"\0")[0].decode()


@pytest.mark.skipif(not asm.available(), reason="tic6x binutils not installed")
def test_patch_bytes_match_assembly_source():
    for kind in ("write", "section"):
        for entry in PATCH[kind]:
            if "source" in entry:
                code = asm.assemble(ROOT / entry["source"], entry["addr"], whole_packets=kind == "section",
                                    build=entry["model"])
                assert code == bytes.fromhex(entry["data"]), entry["source"]


@pytest.mark.parametrize("build,site,tramp,vector", [(b, *c) for b in CALLS for c in CALLS[b]])
def test_call_sites_reach_their_vector(build, site, tramp, vector):
    word = _word(_at(build, site))
    disp = (word >> 7) & 0x1FFFFF
    disp = disp - (1 << 21) if disp & (1 << 20) else disp
    assert (site & ~31) + 4 * disp == tramp
    assert word & 0x7E == 0x12 and word >> 28 == 1  # callp .S2
    t = bytes.fromhex(_at(build, tramp)["data"])
    assert len(t) <= 16
    lo = (int.from_bytes(t[0:4], "little") >> 7) & 0xFFFF
    hi = (int.from_bytes(t[4:8], "little") >> 7) & 0xFFFF
    assert (hi << 16 | lo) == BASE + vector


def test_builds_have_the_same_entries():
    assert BUILDS == ["ms70cdr-2.10", "ms50g-3.10"]
    for kind in ("write", "section"):
        shapes = [[(len(e["data"]), e.get("source")) for e in entries(kind, b)] for b in BUILDS]
        assert shapes[0] == shapes[1], kind


@pytest.mark.parametrize("build", BUILDS)
def test_switch_tables(build):
    words = [_word(_at(build, a)) for a in TABLES[build]]
    assert words == [BASE + 80, BASE + 88, BASE + 96, BASE + 104, BASE + 112, BASE + 120]


@pytest.mark.parametrize("build", BUILDS)
def test_vars_and_shared_addresses(build):
    sec = _sec(build)
    assert entries("section", build)[0]["addr"] == BASE
    assert sec[0:32] == bytes(32)  # MIDI word etc. start at 0 = defaults
    assert _sec_word(sec, BASE + 32) == 125  # V_BOOT
    assert "MIDI_FLAGS, 0x1181EA00" in (ROOT / "asm/midi_clock/transport.inc").read_text()
    assert "TEMPO_LOCK, 0x1181EAA8" in (ROOT / "asm/midi_clock/poll.S").read_text()


@pytest.mark.parametrize("build", BUILDS)
def test_settings_table(build):
    sec = _sec(build)
    items = sec.index((0x1181EA00 + 12).to_bytes(4, "little")) - 4  # TEMPO LOCK's word
    first = items - 6 * 24
    rows = []
    for i in range(8):
        d = sec[first + 24 * i:first + 24 * i + 24]
        name, word, choices = (int.from_bytes(d[k:k + 4], "little") for k in (0, 4, 8))
        rows.append((_sec_str(sec, name), word, tuple(d[12:18])))
    assert rows == [
        ("CLOCK RECEIVE", 0x1181EA00, (0, 1, 1, 2, 14, 0)),
        ("TRANSPORT RECEIVE", 0x1181EA00, (1, 1, 1, 2, 14, 1)),
        ("PROG CH RECEIVE", 0x1181EA00, (2, 1, 1, 2, 14, 2)),
        ("PROG CH START NO.", 0x1181EA00, (4, 1, 1, 2, 14, 3)),
        ("CC RECEIVE", 0x1181EA00, (3, 1, 1, 2, 14, 4)),
        ("MIDI CHANNEL", 0x1181EA00, (5, 31, 0, 17, 14, 5)),
        ("TEMPO LOCK", 0x1181EA0C, (0, 1, 0, 2, 1, 7)),
        ("HOLD FOR", 0xC009D920, (0, 0, 0, 3, 1, 0)),
    ]
    hold = int.from_bytes(sec[first + 7 * 24 + 8:first + 7 * 24 + 12], "little")
    assert [_sec_word(sec, hold + 4 * k) for k in range(2)] == TUNER_TEMPO[build]  # stock TUNER, TEMPO
    assert _sec_str(sec, _sec_word(sec, hold + 8)) == "MOMENTARY"


@pytest.mark.parametrize("build", BUILDS)
def test_cc_site_expects_midi_cc(build):
    cc = next(e for e in OTHERS[0]["write"] if e["model"] == build and e["addr"] == CC_SITE[build])
    assert _at(build, CC_SITE[build])["expect"] == cc["data"]


@pytest.mark.parametrize("build", BUILDS)
def test_no_overlap(build):
    def spans(p):
        for e in p.get("write", []) + p.get("section", []):
            if e["model"] == build:
                yield e["addr"], e["addr"] + len(bytes.fromhex(e["data"]))
    ours = list(spans(PATCH))
    for o in OTHERS:
        for a, b in spans(o):
            for c, d in ours:
                if a == c == CC_SITE[build]:  # the CC call site, rerouted on purpose
                    continue
                assert b <= c or d <= a, hex(c)
    for i, (a, b) in enumerate(ours):
        for c, d in ours[i + 1:]:
            assert b <= c or d <= a, hex(c)
    end = BASE + len(_sec(build))
    assert end <= 0x1181FF00  # transport block
