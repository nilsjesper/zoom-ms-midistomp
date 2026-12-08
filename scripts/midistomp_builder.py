"""MIDISTOMP-builder: drop Zoom's official MS-70CDR 2.10 updater on this program
and it writes the MIDISTOMP updater next to it.

Same output as `zoomms build` with the patch set (docs/flashing.md).
Refuses any file that is not the stock updater (sha256 in models/ms70cdr.yaml).
Frozen into MIDISTOMP-builder-Windows.exe and MIDISTOMP-builder-Mac-* by
.github/workflows/builder.yml; neither holds Zoom code, each user brings Zoom's updater.
The MS-50G build is frozen at tag v1.1; v1.2 and v2.0 are built from the MS-70CDR 2.10 OS.

Also takes Zoom's Mac updater (ZOOM MS-70CDR v2.10 Updater.app) and then writes
MIDISTOMP V2.0 Updater.app, same as `zoomms build-mac`. On a Mac it then signs
that app for this Mac (xattr + ad-hoc codesign), so it opens with a double-click.
Started with no file (a double-click on the Mac), it asks for the path: the user
drags the app into the Terminal window.
Zoom's MS-50G 3.10 updater also gets a question: report the MIDISTOMP version or Zoom's
stock one to editors (REPORTS); `--report midistomp|stock` answers it ahead.
"""

from __future__ import annotations

import hashlib
import os
import re
import tempfile
import shlex
import subprocess
import sys
from pathlib import Path

from zoomms import cli, macapp, models

ROOT = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent))
NAME = "MIDISTOMP V2.0.4.2"
BASE = ["version-2.0", "boot-logo", "midi-cc", "midi-clock", "midi-settings", "tempo-hold", "scroll"]   # the v1.2 set
PATCHES = BASE + ["looper", "mixer-m2", "diag", "dsp-limit", "fx-category", "pc-force-reload", "pc-show-name", "sysex-fx-slots", "identity-tag"]   # looper, then mixer-m2, then diag; m0-probe stays test-only
# The MS-50G's own 3.10 OS (this fork): MIDI CC, clock, settings and tempo hold, as v1.1 had, plus main's fixes,
# CC 80-82 and the identity tag. Built from Zoom's MS-50G 3.10 updater, never the MS-70CDR's.
PATCHES_MS50G = ["version-2.0", "midi-cc", "midi-clock", "midi-settings", "tempo-hold", "identity-tag"]
# Its identity tag starts with G, not M: an MS-50G running the MS-70CDR build (--pedal ms50g) also reports 0x58
# and M2xx, and editors must tell the two OSes apart. No overclock build: one MS-50G froze at 360 MHz (#79).
TAG_LETTER_MS50G = "G"
OUT_NAME_MS50G = "MIDISTOMP MS-50G 3.10 Updater.exe"
OUT_NAME_MS50G_MAC = "MIDISTOMP MS-50G Updater.app"   # also the window title: Zoom's MS-50G title is 25 characters
# What the MS-50G build's identity reply says. "midistomp" (the default) applies identity-tag: Modwerk can tell the
# build from stock, but editors that accept only known firmware (sym.bios.is, ToneLib-Zoom) refuse it. "stock"
# leaves Zoom's "3.10": every editor takes it as a stock MS-50G and nothing can tell MIDISTOMP is installed.
# Only for the MS-50G's own OS: the MS-70CDR OS on a 50G or 60B would report "2.10" under that model, which no
# stock pedal does, and an editor could take it for the wrong OS.
REPORTS = [("midistomp", "MIDISTOMP version"), ("stock", "Zoom's stock version (3.10)")]   # first is the default
OUT_SUFFIX_STOCK = " (stock ID)"   # in the file name only, so the two builds can't be mixed up; the Mac title stays
OUT_NAME = "MIDISTOMP V2.0 Updater.exe"
OUT_NAME_MAC = "MIDISTOMP V2.0 Updater.app"
OUT_NAME_OC = "MIDISTOMP V2.0 Updater (360MHz OC).exe"
OUT_NAME_OC_MAC = "MIDISTOMP V2.0 Updater (360MHz OC).app"
TITLE_MAC = "MIDISTOMP V2.0 Updater"        # the Mac title can't be longer than Zoom's 27 characters
TITLE_OC_MAC = "MIDISTOMP V2.0 OC Updater"
PEDALS = [("ms70cdr", "MS-70CDR"), ("ms60b", "MS-60B"), ("ms50g", "MS-50G")]   # first is the default


def identity_tag(name: str = NAME, letter: str = "M") -> str:
    """The identity reply's 4 version bytes: "M" + the version digits ("V2.0.1" -> "M201").
    A 4th fix number (V2.0.4.1) keeps x.y.z's tag: a fix changes nothing editors read."""
    digits = "".join(re.findall(r"\d", name.rsplit("V", 1)[-1]))
    if len(digits) not in (3, 4):
        raise ValueError(f"{name}: the identity tag needs a 3-digit version (x.y.z, one digit each)")
    return letter + digits[:3]


def build(updater: Path, out: Path, mac: bool = False, cpu: str | None = None, pedal: str = "ms70cdr",
          os_build: str = "ms70cdr-2.10", report: str = "midistomp") -> int:
    """cpu: an overclock patch (e.g. "360f" -> patches/cpu-360f.yaml); None keeps stock 300 MHz.
    pedal: whose model byte the pedal will report (models/*.yaml key).
    os_build: "ms50g-3.10" builds PATCHES_MS50G from Zoom's MS-50G updater; the model byte stays the updater's.
    report: "stock" leaves out identity-tag (REPORTS); MS-50G OS only."""
    ms50g = os_build == "ms50g-3.10"
    if report not in dict(REPORTS):
        raise ValueError(f"report must be one of {', '.join(dict(REPORTS))}, not {report!r}")
    if report == "stock" and not ms50g:
        raise ValueError("the stock version report is only for the MS-50G's own 3.10 OS")
    argv = ["build-mac" if mac else "build", str(updater), "--build-id", os_build, "--out", str(out),
            "--stamp", f"version={NAME.split()[-1]}"]   # SYSTEM page shows the full V2.0.3; boot and menu stay V2.0
    if not ms50g:
        argv += ["--pedal", pedal]
    if mac:
        argv += ["--title", OUT_NAME_MS50G_MAC.removesuffix(".app") if ms50g else TITLE_OC_MAC if cpu else TITLE_MAC]
    tag = identity_tag(letter=TAG_LETTER_MS50G if ms50g else "M")
    with tempfile.TemporaryDirectory() as tmp:
        for p in (PATCHES_MS50G if ms50g else PATCHES) + ([f"cpu-{cpu}"] if cpu else []):
            if p == "identity-tag" and report == "stock":
                continue
            path = ROOT / "patches" / f"{p}.yaml"
            if p == "identity-tag":  # the tag follows NAME, so it never goes stale
                text = path.read_text(encoding="utf-8")
                assert 'data: "4d323031"' in text, "identity-tag.yaml data line changed"
                text = text.replace('data: "4d323031"', f'data: "{tag.encode().hex()}"')
                path = Path(tmp) / path.name
                path.write_text(text, encoding="utf-8")
            argv += ["--patch", str(path)]
        return cli.main(argv)


def sign_for_this_mac(app: Path) -> bool:
    """The patched app no longer matches Zoom's signature; sign it ad hoc for this Mac."""
    try:
        subprocess.run(["xattr", "-cr", str(app)], check=True)
        subprocess.run(["codesign", "--force", "--deep", "--sign", "-", str(app)], check=True)
        return True
    except (OSError, subprocess.CalledProcessError):
        return False


def ask_path() -> list[str]:
    """Started without a file (double-click on a Mac): ask for it."""
    print("Drag Zoom's MS-70CDR v2.10 updater (the .app) onto this window, then press Enter:")
    try:
        line = input().strip()
        return shlex.split(line) if line else []  # Terminal pastes the path shell-escaped
    except (EOFError, ValueError):
        return []


def ask_choice(question: str, choices: list[tuple[str, str]], subtitle: str | None = None,
               note: str | None = None) -> str | None:
    """One question in a window, the first choice preselected; None if closed. subtitle: smaller text under the
    question; note: a line under the choices. Falls back to the typed question when no window can open."""
    try:
        import tkinter as tk
        from tkinter import ttk
        root = tk.Tk()
    except Exception:  # no Tk in this build, or no display
        return ask_choice_typed(question, choices, subtitle)
    root.title(f"{NAME} builder")
    root.resizable(False, False)
    choice, picked = tk.StringVar(value=choices[0][0]), []
    def next_():
        picked.append(choice.get())
        root.destroy()
    ttk.Label(root, text=question).pack(padx=24, pady=(18, 2 if subtitle else 8), anchor="w")
    if subtitle:
        from tkinter import font as tkfont
        small = tkfont.nametofont("TkDefaultFont").copy()
        size = small.cget("size")   # negative means pixels
        small.configure(size=size - 2 if size > 0 else size + 2)
        ttk.Label(root, text=subtitle, font=small, foreground="gray", wraplength=420,
                  justify="left").pack(padx=24, pady=(0, 8), anchor="w")
    for key, name in choices:
        ttk.Radiobutton(root, text=name, value=key, variable=choice).pack(padx=36, pady=2, anchor="w")
    if note:
        ttk.Label(root, text=note, foreground="gray").pack(padx=24, pady=(10, 0), anchor="w")
    ttk.Button(root, text="Next", command=next_, default="active").pack(padx=24, pady=18, anchor="e")
    root.bind("<Return>", lambda e: next_())
    test_pick = os.environ.get("MIDISTOMP_TEST_PICK")   # CI: picks this choice (if offered) and presses Next, to test the frozen window
    if test_pick:
        root.after(8000, lambda: (test_pick in dict(choices) and choice.set(test_pick), next_()))
    root.lift()
    root.attributes("-topmost", True)   # in front of the console window that started it
    root.after_idle(root.attributes, "-topmost", False)
    root.focus_force()
    root.mainloop()
    return picked[0] if picked else None


def ask_choice_typed(question: str, choices: list[tuple[str, str]], subtitle: str | None = None) -> str | None:
    """The same question in the console: Enter keeps the first choice."""
    print(f"\n{question}" + (f"\n{subtitle}" if subtitle else ""))
    for i, (_, name) in enumerate(choices, 1):
        print(f"  {i}) {name}" + ("  (press Enter)" if i == 1 else ""))
    try:
        line = input().strip()
    except EOFError:
        line = ""
    numbers = [str(i) for i in range(1, len(choices) + 1)]
    if line in ("", *numbers):
        return choices[int(line or 1) - 1][0]
    print(f"{line!r} is not {', '.join(numbers[:-1])} or {numbers[-1]}. Nothing was written.")
    return None


PEDAL_QUESTION = "Which pedal will you flash?"
PEDAL_NOTE = "Sets the model the pedal reports to editors and Zoom's updaters."
REPORT_QUESTION = "Which firmware version should the pedal report to editors?"
REPORT_SUBTITLE = "Some editors such as sym.bios.is require a stock firmware number to function."


def ask_pedal() -> str | None:
    return ask_choice(PEDAL_QUESTION, PEDALS, note=PEDAL_NOTE)


def ask_pedal_typed() -> str | None:
    return ask_choice_typed(PEDAL_QUESTION, PEDALS)


def ask_report() -> str | None:
    return ask_choice(REPORT_QUESTION, REPORTS, REPORT_SUBTITLE)


def ask_report_typed() -> str | None:
    return ask_choice_typed(REPORT_QUESTION, REPORTS, REPORT_SUBTITLE)


def out_name(name: str, pedal: str) -> str:
    """The pedal goes in the file name, so an updater can't be mixed up later; the MS-70CDR keeps today's names."""
    return name if pedal == PEDALS[0][0] else name.replace(" Updater", f" {dict(PEDALS)[pedal]} Updater")


def run(args: list[str]) -> int:
    report = None
    if "--report" in args:   # skips the question; MS-50G updater only
        i = args.index("--report")
        report = args[i + 1] if i + 1 < len(args) else ""
        args = args[:i] + args[i + 2:]
        if report not in dict(REPORTS):
            print(f"--report takes {' or '.join(dict(REPORTS))}, not {report!r}. Nothing was written.")
            return 1
    if not args and getattr(sys, "frozen", False) and sys.platform == "darwin":
        args = ask_path()
    if len(args) != 1:
        print(f"{NAME} builder\n\nDrag Zoom's official MS-70CDR v2.10 updater "
              "(ZOOM MS-70CDR v2.10 Updater.exe) onto this program.\n"
              "On a Mac, open this program and drag Zoom's Mac updater "
              "(ZOOM MS-70CDR v2.10 Updater.app) into its window instead.")
        return 1
    updater = Path(args[0].rstrip("/"))
    mac = updater.suffix == ".app"
    all_models = models.load_all(ROOT / "models")
    key = "stock_mac_updater_sha256" if mac else "stock_updater_sha256"
    model = all_models["ms70cdr"]
    want = model[key]
    try:
        got = hashlib.sha256((macapp.executable(updater) if mac else updater).read_bytes()).hexdigest()
    except OSError as e:
        print(f"Cannot read {updater}: {e}")
        return 1
    if got == all_models["ms50g"][key]:
        return run_ms50g(updater, mac, report)
    if report is not None:
        print("--report is only for Zoom's MS-50G 3.10 updater. Nothing was written.")
        return 1
    if got != want:
        print(f"{updater.name} is not Zoom's official MS-70CDR v2.10 updater.\n"
              f"sha256 {got}\nexpected {want}\nNothing was written.")
        return 1
    pedal = ask_pedal() if interactive() else PEDALS[0][0]
    if pedal is None:
        print("No pedal chosen. Nothing was written.")
        return 1
    # Two files from one drag: stock 300 MHz, and an opt-in 360 MHz overclock
    # build for pedals that have been tested at that clock (70CDR, 60B). One
    # MS-50G froze on patch changes at 360 MHz (issue #79); still built, but
    # the final message below warns for that pedal.
    builds = [(updater.with_name(out_name(OUT_NAME_MAC if mac else OUT_NAME, pedal)), None),
              (updater.with_name(out_name(OUT_NAME_OC_MAC if mac else OUT_NAME_OC, pedal)), "360f")]
    for out, cpu in builds:
        if mac and out.exists():
            print(f"{out} already exists; move it away first. Nothing was written.")
            return 1
    done = []
    for out, cpu in builds:
        try:
            failed = build(updater, out, mac, cpu, pedal)
        except ValueError as e:
            print(f"error: {e}")
            failed = 1
        if failed:
            print(f"Done: {done[0]}\nThe {out.name} build failed; only the one above was written." if done
                  else "Build failed, nothing usable was written.")
            return 1
        if mac:
            sign = f'  xattr -cr "{out}"\n  codesign --force --deep --sign - "{out}"'
            if sys.platform != "darwin":
                print(f"\nOn the Mac, sign it before opening it:\n{sign}")
            elif sign_for_this_mac(out):
                print(f"\nSigned {out.name} for this Mac.")
            else:
                print(f"\nCould not sign it. In Terminal run:\n{sign}")
        done.append(out)
    oc_note = ("froze on patch changes on a tested MS-50G; stick to the normal build on that pedal until more units are tested"
               if pedal == "ms50g" else "only on a pedal tested at that clock")
    print(f"\nDone: {done[0]} (for the {dict(PEDALS)[pedal]})\nAlso built: {done[1]} (360 MHz overclock, {oc_note})"
          "\nFlash the one you want in update mode (see the MIDISTOMP user guide).")
    return 0


def interactive() -> bool:
    """Frozen, or from source in a terminal; tests and scripts keep the defaults."""
    return getattr(sys, "frozen", False) or (sys.stdin is not None and sys.stdin.isatty())


def ms50g_out_name(mac: bool, report: str) -> str:
    name = OUT_NAME_MS50G_MAC if mac else OUT_NAME_MS50G
    return name.replace(" Updater", f" Updater{OUT_SUFFIX_STOCK}") if report == "stock" else name


def run_ms50g(updater: Path, mac: bool, report: str | None = None) -> int:
    """Zoom's MS-50G 3.10 updater: one build on the MS-50G's own OS (PATCHES_MS50G), no pedal question.
    report: REPORTS key; None asks when interactive, else keeps the default."""
    if report is None:
        report = ask_report() if interactive() else REPORTS[0][0]
        if report is None:
            print("No version report chosen. Nothing was written.")
            return 1
    out = updater.with_name(ms50g_out_name(mac, report))
    if mac and out.exists():
        print(f"{out} already exists; move it away first. Nothing was written.")
        return 1
    try:
        failed = build(updater, out, mac, os_build="ms50g-3.10", report=report)
    except ValueError as e:
        print(f"error: {e}")
        failed = 1
    if failed:
        print("Build failed, nothing usable was written.")
        return 1
    if mac and sys.platform == "darwin" and sign_for_this_mac(out):
        print(f"\nSigned {out.name} for this Mac.")
    patches = [p for p in PATCHES_MS50G if not (p == "identity-tag" and report == "stock")]
    reports = identity_tag(letter=TAG_LETTER_MS50G) if report == "midistomp" else "3.10, as stock"
    print(f"\nDone: {out} (MS-50G 3.10 OS: {', '.join(patches)}; reports version {reports})"
          "\nFlash it in update mode. Zoom's own MS-50G 3.10 updater puts the stock OS back.")
    return 0


if __name__ == "__main__":
    try:
        code = run(sys.argv[1:])
    except Exception:  # e.g. a write fails: show it before the window closes
        import traceback
        traceback.print_exc()
        code = 1
    if getattr(sys, "frozen", False):
        input("\nPress Enter to close.")
    sys.exit(code)
