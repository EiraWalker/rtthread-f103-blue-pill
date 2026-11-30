#!/usr/bin/env python3
"""Run a target-side Unity suite through the emulated Blue Pill's USART1 MSH."""

import argparse
import json
from pathlib import Path
import re
import subprocess
import sys

from run_tests import HERE, MODELS, TOOL, VERSION, capture_uart, close_uart, digest, load_machine, monitor_path, rx_line


def run(renode, elf, out, command, expected_tests):
    elf_sha = digest(elf)
    version = subprocess.check_output([str(renode), "--version"], text=True, timeout=15).strip()
    if not version.startswith(VERSION + "\n"):
        raise ValueError(f"Expected {VERSION}; got {version!r}")
    inputs = {p.name: digest(p) for p in [Path(__file__).resolve(), HERE / "run_tests.py", HERE / "blue-pill.repl",
                                         *(HERE / name for name in MODELS)]}
    uart = out / "unity.uart"
    resc = out / "run.resc"
    resc.write_text("\n".join([*load_machine(elf), capture_uart(uart), 'emulation RunFor "0.250"',
                               *rx_line(command), 'emulation RunFor "3.000"', close_uart(uart),
                               "sysbus.gpioPortB FixtureReport"]) + "\n", encoding="utf-8")
    monitor = out / "monitor.log"
    with monitor.open("wb") as log:
        subprocess.run([str(renode), "--disable-gui", "--console", "--plain", "--hide-analyzers", "--config",
                        str(out / "renode.config"), "-e", f"include {monitor_path(resc)}; quit"],
                       cwd=out, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT, timeout=120, check=True)
    if digest(elf) != elf_sha or any(digest(HERE / name) != sha for name, sha in inputs.items()):
        raise ValueError("ELF or simulator input changed during execution")
    if re.search(r"\[ERROR\]|There was an error|Could not execute|the receiver is not enabled", monitor.read_text(encoding="utf-8", errors="replace")):
        raise ValueError("Renode reported a monitor, platform, or UART error")
    text = uart.read_bytes().decode("utf-8", errors="replace").replace("\r\n", "\n")
    summaries = re.findall(r"^(\d+) Tests (\d+) Failures (\d+) Ignored[ \t]*$", text, re.M)
    passes = re.findall(r"^.+:\d+:([^:\n]+):PASS$", text, re.M)
    if (f"msh >{command}\n" not in text or not text.endswith("msh >") or summaries != [(str(expected_tests), "0", "0")]
            or len(set(passes)) != expected_tests or len(passes) != expected_tests or not re.search(r"^OK$", text, re.M)):
        raise ValueError(f"Missing passing target-side Unity result or returned prompt; summaries={summaries!r}, passes={passes!r}")
    summary = {"renode": version, "test_elf": str(elf), "test_elf_sha256": elf_sha, "msh_command": command,
               "tests_passed": len(passes), "failures": 0, "ignored": 0, "cases": passes, "input_sha256": inputs,
               "evidence_sha256": {p.name: digest(p) for p in (uart, monitor, resc)}}
    (out / "summary.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    print(f"Unity on Renode: {len(passes)} Tests 0 Failures 0 Ignored; evidence: {out}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--elf", type=Path, required=True, help="Separately built Unity-enabled Cortex-M3 ELF")
    parser.add_argument("--out", type=Path, required=True, help="New evidence directory")
    parser.add_argument("--renode", type=Path, default=TOOL)
    parser.add_argument("--command", default="aht20_unity")
    parser.add_argument("--tests", type=int, default=7)
    args = parser.parse_args()
    if args.tests <= 0 or not re.fullmatch(r"[a-zA-Z_]\w*", args.command, re.ASCII):
        parser.error("Provide a positive test count and one MSH command name without arguments")
    out = args.out.resolve()
    try:
        out.mkdir(parents=True, exist_ok=False)
        run(args.renode.resolve(), args.elf.resolve(), out, args.command, args.tests)
    except (OSError, ValueError, subprocess.SubprocessError) as err:
        print(f"FAIL: {err}\nEvidence directory: {out}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
