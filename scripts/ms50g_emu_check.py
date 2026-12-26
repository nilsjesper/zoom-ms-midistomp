"""Checks a MIDISTOMP MS-50G 3.10-OS build in the emulator, before it goes on a pedal. About 2 minutes, no pedal.

  python3 scripts/ms50g_emu_check.py "<folder>/MIDISTOMP MS-50G Updater.app"

Takes the built Mac updater app (or a .exe, or a folder already holding 129_main_OS.bin and the other three parts),
boots it in Senty3kat/zoom-ms-emulator (GPL-3.0, used as a tool; EMU=path to c6xboot, default
~/.local/share/zoom-ms-emulator/build/c6xboot), and sends what the pedal check sends over USB:
identity, CC 14 on/off, CC 15 knob, CC 81/80 patch steps, MIDI clock, CC 82 taps. Prints PASS / FAIL per check and
writes boot.png (the boot screen at 2 s), lcd.png (the last screen), emu-stdout.txt and emu-stderr.txt into the run
folder it names.

A pass here is not a pedal run: the emulator is one person's, young, and not checked against hardware by us beyond
the 8 December 2026 run (G204 identity, CC 14, CC 81 and the boot screen matched the pedal). Run it before every
flash; see docs/dev/ms50g-3.10-build.md, "Emulator check".

The session and the edit-buffer decoding (unpack, bits, tempo) mirror pedal-tests/ms50g-os-check.py in the parent
folder, which is outside this repository: change both together.
"""
import os, re, shutil, subprocess, sys, tempfile
from pathlib import Path

EMU = Path(os.environ.get("EMU", Path.home() / ".local/share/zoom-ms-emulator/build/c6xboot"))
EMU_TIMEOUT_S = 600
Z = "F0 52 00 58"
MAC_PARTS = {"Main.bin": "129_main_OS.bin", "Preset.bin": "133_data_133.bin", "boot.bin": "136_bootloader.bin",
             "FS.bin": "137_file_system.bin"}
ACCEPTS = "the updater .app, the updater .exe, or a folder holding " + ", ".join(MAC_PARTS.values())


def identity(version):
    """What a version reply means (midistomp_builder.py REPORTS); None for one the MS-50G build never gives."""
    if version == "3.10":
        return "stock version, a --report stock build"
    return "MIDISTOMP tag" if re.fullmatch(r"G\d{3}", version or "") else None


def parts(source: Path, into: Path):
    if not source.exists():
        sys.exit(f"{source} does not exist. Give {ACCEPTS}.")
    if source.is_dir() and (source / "Contents/Resources/Main.bin").exists():
        for mac, name in MAC_PARTS.items():
            shutil.copy(source / "Contents/Resources" / mac, into / name)
    elif source.is_dir():
        missing = [name for name in MAC_PARTS.values() if not (source / name).exists()]
        if missing:
            sys.exit(f"{source} is a folder without {', '.join(missing)}. Give {ACCEPTS}.")
        for name in MAC_PARTS.values():
            shutil.copy(source / name, into / name)
    elif source.suffix.lower() == ".exe":
        extractor = EMU.parent.parent / "tools/extract_updater.py"
        done = subprocess.run([sys.executable, "-I", str(extractor), str(source), str(into)], capture_output=True, text=True)
        if done.returncode != 0:
            sys.exit(f"{extractor} failed on {source} (exit {done.returncode}):\n{done.stderr or done.stdout}")
    else:
        sys.exit(f"{source} is not an updater. Give {ACCEPTS}.")


# The session, in emulated milliseconds. The OS is on its play screen by about 6 s with -flashfast.
# (label, time, message); a label marks a request whose reply a check reads.
def clock(start_ms):
    """3 s of MIDI clock at 100 BPM (24 a quarter = one every 25 ms), with start and stop around it."""
    return [(None, start_ms, "FA"), *[(None, start_ms + 25 * k, "F8") for k in range(120)], (None, start_ms + 3000, "FC")]


SESSION = [
    ("identity", 6200, "F0 7E 00 06 01 F7"),
    (None, 6400, Z + " 50 F7"),
    ("start", 6600, Z + " 29 F7"),
    (None, 6800, "B0 0E 00"), ("cc14_off", 7000, Z + " 29 F7"),
    (None, 7200, "B0 0E 7F"), ("cc14_on", 7400, Z + " 29 F7"),
    (None, 7600, "B0 0F 00"), ("cc15_low", 7800, Z + " 29 F7"),
    (None, 8000, "B0 0F 7F"), ("cc15_high", 8200, Z + " 29 F7"),
    ("program", 8400, Z + " 33 F7"),
    (None, 8600, "B0 51 7F"), ("after_81", 9000, Z + " 33 F7"),
    (None, 9200, "B0 50 7F"), ("after_80", 9600, Z + " 33 F7"),
    (None, 9800, "B0 51 00"), ("after_81_low", 10200, Z + " 33 F7"),
    # Clock, taps, clock: whatever tempo the patch starts at, the taps then the second clock each have to move it,
    # so neither tempo check can pass or fail on the patch already sitting at its target.
    *clock(10400), ("clocked", 13700, Z + " 29 F7"),
    # Four taps 500 ms apart = 120 BPM.
    (None, 13900, "B0 52 7F"), (None, 14400, "B0 52 7F"), (None, 14900, "B0 52 7F"), (None, 15400, "B0 52 7F"),
    ("tapped", 15800, Z + " 29 F7"),
    *clock(16000), ("reclocked", 19300, Z + " 29 F7"),
]
STOP_S = 19.8


def unpack(body):
    """The edit buffer after F0 52 00 58 28: 7-bit groups, each led by a byte holding the others' top bits."""
    raw = []
    for i in range(0, len(body), 8):
        msb = body[i]
        raw += [body[i + j] | (((msb >> (7 - j)) & 1) << 7) for j in range(1, 8) if i + j < len(body)]
    return raw


def bits(raw, at, width):
    return sum(((raw[(at + k) >> 3] >> ((at + k) & 7)) & 1) << k for k in range(width))


def tempo(raw):
    # Bytes 108-110 hold DSP-off (6 bits), cursor (4), unit count (3) and tempo (8), low bits first
    # (zoom-ms-patchbook/patchbook.py), so tempo is bits 5-7 of byte 109 and bits 0-4 of byte 110.
    return (raw[109] >> 5) | ((raw[110] & 0x1F) << 3)


def run_emulator(run: Path):
    """Boots the OS in fw/ with the session. Exits with the emulator's own output if it fails or hangs."""
    (run / "session.txt").write_text("".join(f"{t} {m}\n" for _, t, m in SESSION))
    command = [str(EMU), str(run / "fw/129_main_OS.bin"), "-s", str(STOP_S), "-q", "-flashfast", "-usb",
               "-midifile", "session.txt", "-snap", "2000:boot.png"]
    try:
        emu = subprocess.run(command, cwd=run, capture_output=True, text=True, timeout=EMU_TIMEOUT_S)
        stdout, stderr, code = emu.stdout, emu.stderr, emu.returncode
    except subprocess.TimeoutExpired as e:
        stdout, stderr, code = e.stdout or "", e.stderr or "", None
        stdout, stderr = (s.decode(errors="replace") if isinstance(s, bytes) else s for s in (stdout, stderr))
    (run / "emu-stdout.txt").write_text(stdout)
    (run / "emu-stderr.txt").write_text(stderr)
    print(f"run folder: {run}  (midi.txt, boot.png, lcd.png, emu-stdout.txt, emu-stderr.txt)")
    if code != 0:
        why = f"did not finish in {EMU_TIMEOUT_S} s" if code is None else f"exited {code}"
        tail = "\n".join((stderr or stdout).splitlines()[-20:])
        sys.exit(f"FAIL  emulator {why}; no checks run. Last output:\n{tail}")
    return (run / "midi.txt").read_text() if (run / "midi.txt").exists() else ""


def main():
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    if not EMU.exists():
        sys.exit(f"no emulator at {EMU}: build Senty3kat/zoom-ms-emulator (sh build.sh, needs zig) or set EMU")
    run = Path(tempfile.mkdtemp(prefix="ms50g-emu-"))
    (run / "fw").mkdir()
    parts(Path(sys.argv[1]), run / "fw")
    log = run_emulator(run)
    replies = [(float(t), [int(b, 16) for b in hexs.split()])
               for t, hexs in re.findall(r"^\s*([\d.]+) ms\s+<-\s+([0-9A-F ]+)$", log, re.M)]

    def reply(label, want):
        at = next(t for name, t, _ in SESSION if name == label)
        return next((m for t, m in replies if at <= t < at + 190 and want(m)), None)

    def patch(label):
        m = reply(label, lambda m: m[:5] == [0xF0, 0x52, 0x00, 0x58, 0x28])
        return unpack(m[5:-1]) if m else None

    def program(label):
        m = reply(label, lambda m: len(m) == 2 and m[0] == 0xC0)
        return m[1] if m else None

    results = []

    def report(ok, what, detail=""):
        results.append(ok)
        print(f"{'PASS' if ok else 'FAIL'}  {what}" + (f": {detail}" if detail else ""))

    m = reply("identity", lambda m: m[:5] == [0xF0, 0x7E, 0x00, 0x06, 0x02])
    version = bytes(m[-5:-1]).decode("ascii", "replace") if m else None
    report(bool(m) and m[6] == 0x58 and identity(version) is not None, "identity",
           f"model {m[6]:#04x}, version {version!r} ({identity(version) or 'unknown'})" if m else "no reply")
    start, off, on, low, high = (patch(x) for x in ("start", "cc14_off", "cc14_on", "cc15_low", "cc15_high"))
    if not start:
        report(False, "edit buffer read in editor mode", "no reply to 29")
    else:
        report(off is not None and on is not None and bits(off, 0, 1) == 0 and bits(on, 0, 1) == 1, "CC 14 turns slot 1 off and on",
               f"{bits(start, 0, 1)} -> {bits(off, 0, 1) if off else '?'} -> {bits(on, 0, 1) if on else '?'}")
        report(low is not None and high is not None and bits(low, 29, 12) < bits(high, 29, 12), "CC 15 moves slot 1 knob 1",
               f"{bits(start, 29, 12)}, CC 0 -> {bits(low, 29, 12) if low else '?'}, CC 127 -> {bits(high, 29, 12) if high else '?'}")
    p0, p1, p2, p3 = (program(x) for x in ("program", "after_81", "after_80", "after_81_low"))
    report(None not in (p0, p1, p2) and p1 == (p0 + 1) % 50 and p2 == p0, "CC 81 then CC 80", f"{p0} -> {p1} -> {p2}")
    report(p3 is not None and p3 == p0, "CC 81 below 64 does nothing", f"program {p3}")
    # The emulator's time runs about 8% off against its MIDI timeline: 120 BPM of taps read 111 and 100 BPM of clock
    # read 91 (8 December 2026), where the pedal read 118 and exactly 100. So these check the tempo followed, within 12%.
    clocked, tapped, reclocked = patch("clocked"), patch("tapped"), patch("reclocked")
    shown = lambda raw: tempo(raw) if raw else "?"
    near = lambda raw, bpm: raw is not None and abs(tempo(raw) - bpm) <= bpm * 0.12
    moved = lambda a, b: a is not None and b is not None and tempo(a) != tempo(b)
    report(near(tapped, 120) and moved(clocked, tapped), "CC 82 taps at 120 BPM set the tempo (within 12%)",
           f"{shown(clocked)} -> {shown(tapped)}")
    report(near(reclocked, 100) and moved(tapped, reclocked), "MIDI clock at 100 BPM sets the tempo (within 12%)",
           f"{shown(start)} -> {shown(clocked)} (first clock), {shown(tapped)} -> {shown(reclocked)} (after the taps)")
    print(f"\n{results.count(True)} passed, {results.count(False)} failed. Look at boot.png for the v2.0 boot screen.")
    sys.exit(0 if all(results) else 1)


if __name__ == "__main__":
    main()
