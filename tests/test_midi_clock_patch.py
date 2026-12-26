from pathlib import Path

import pytest

from zoomms import ais, asm, patcher
from tests.stock import with_stock
from tests.test_ais import make_ais

ROOT = Path(__file__).resolve().parent.parent
PATCH = patcher.load(ROOT / "patches/midi-clock.yaml")
CC = patcher.load(ROOT / "patches/midi-cc.yaml")
BUILDS = PATCH["builds"]
# Per OS: the stock Clock_getTicks the poll call site calls, the stock word
# the Task_MIDI hook replaces (ldw *+b14(read index),b0), and the end of the
# OS's own L2 variables (the 70CDR's; the MS-50G uses less).
CLOCK_GETTICKS = {"ms70cdr-2.10": 0xC00DEE20, "ms50g-3.10": 0xC00DF360}
HOOK_LOAD = {"ms70cdr-2.10": "6e360000", "ms50g-3.10": "6e380000"}
L2_FREE = 0x1181DF08


def entries(kind, build):
    return [e for e in PATCH[kind] if e["model"] == build]


def callp_target(word, addr):
    packet = addr & ~31  # callp is relative to its fetch packet
    disp = (word >> 7) & 0x1FFFFF
    disp = disp - (1 << 21) if disp & (1 << 20) else disp
    return packet + 4 * disp


@pytest.mark.skipif(not asm.available(), reason="tic6x binutils not installed")
def test_patch_bytes_match_assembly_source():
    for kind in ("write", "section"):
        for entry in PATCH[kind]:
            if "source" not in entry:
                continue
            code = asm.assemble(ROOT / entry["source"], entry["addr"], whole_packets=kind == "section", build=entry["model"])
            assert code == bytes.fromhex(entry["data"]), (entry["model"], entry["source"])


@pytest.mark.parametrize("build", BUILDS)
@pytest.mark.parametrize("pair", [0, 2])
def test_hook_calls_trampoline(build, pair):
    site, tramp = entries("write", build)[pair:pair + 2]
    word = int.from_bytes(bytes.fromhex(site["data"]), "little")
    assert callp_target(word, site["addr"]) == tramp["addr"]
    assert word & 0x7F == 0x12 and word >> 28 == 1  # callp .S2, p-bit clear
    assert len(bytes.fromhex(tramp["data"])) <= 16  # the free gap
    assert with_stock(tramp)["expect"] == "00" * 16


@pytest.mark.parametrize("build", BUILDS)
def test_stock_words_replaced(build):
    hook, _, poll, _ = entries("write", build)
    assert with_stock(hook)["expect"] == HOOK_LOAD[build]
    old = int.from_bytes(bytes.fromhex(with_stock(poll)["expect"]), "little")
    new = int.from_bytes(bytes.fromhex(poll["data"]), "little")
    assert callp_target(old, poll["addr"]) == CLOCK_GETTICKS[build]  # stock callp Clock_getTicks
    assert new & ~(0x1FFFFF << 7) == old & ~(0x1FFFFF << 7)          # only the target changes


def test_same_l2_code_on_both_builds():
    # The L2 sections sit at the same addresses on both OSes (the effects pack
    # reads the transport block at a fixed address).
    addrs = {b: [e["addr"] for e in entries("section", b)] for b in BUILDS}
    assert all(a == addrs[BUILDS[0]] for a in addrs.values())


@pytest.mark.parametrize("build", BUILDS)
def test_no_overlap_with_midi_cc_patch(build):
    def spans(p):
        for e in p.get("write", []) + p.get("section", []):
            if e["model"] == build:
                yield e["addr"], e["addr"] + len(bytes.fromhex(e["data"]))
    ours = list(spans(PATCH))
    for a, b in spans(CC):
        for c, d in ours:
            assert b <= c or d <= a
    secs = sorted(entries("section", build), key=lambda e: e["addr"])
    for a, b in zip(secs, secs[1:]):
        assert a["addr"] + len(bytes.fromhex(a["data"])) <= b["addr"]
    assert secs[0]["addr"] >= L2_FREE  # past the 70CDR OS variables (end 0x1181DF04)
    assert secs[-1]["addr"] + len(bytes.fromhex(secs[-1]["data"])) <= 0x11820000  # end of L2


@pytest.mark.parametrize("build", BUILDS)
def test_transport_block(build):
    last = entries("section", build)[-1]
    block = bytes.fromhex(last["data"])
    assert last["addr"] == 0x1181FF00  # published to the effects pack
    assert int.from_bytes(block[:4], "little") == 0x5A4D5401
    assert int.from_bytes(block[20:24], "little") == 12000


def test_other_builds_refused():
    img = ais.parse(make_ais())
    with pytest.raises(patcher.PatchError, match="only written for"):
        patcher.apply(img, PATCH, "ms60b-2.10")
