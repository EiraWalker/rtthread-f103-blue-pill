#!/usr/bin/env python3
"""Boot the pinned ELF in portable Renode and assert byte-exact USART1 replies."""

import argparse
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile


HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
FIRMWARE = ROOT / "aht20-one-shot" / "rtthread-nano-msh-stm32f103c8-st-cdc-aht20-once.elf"
ELF_SHA256 = "08eb2615de71414c14f34b500b971e125428fdf8668ce0b8ec55d96cddd2651a"
TOOL = ROOT / "workspace" / "renode-tooling" / "renode_1.17.1-portable" / "Renode.exe"
MODELS = ("BluePillRcc.cs", "BluePillAdc.cs", "Aht20Fixture.cs", "BluePillAht20Port.cs", "Aht20TestControl.cs")
VERSION = "Renode v1.17.1"
PROMPT = b"msh >"
STATUS = "r:71:18:N"
TRIGGER = "w:70:AC-33-00"
BUSY = "r:71:98-00-00-00-00-00-D9:AAAAAAN"
WARM = "r:71:18-3E-BD-25-CF-BD-E1:AAAAAAN"
BAD_CRC = "r:71:18-3E-BD-25-CF-BD-E0:AAAAAAN"
COLD = "r:71:18-C0-00-03-00-00-8D:AAAAAAN"
SCENARIO_NUMBERS = {name: index for index, name in enumerate((
    "ready", "absent", "bad-crc", "hold-scl", "always-busy", "uncalibrated",
    "cold", "initially-busy", "nack-trigger", "nack-frame", "hold-sda",
))}


@dataclass(frozen=True)
class Case:
    name: str
    scenario: str | None
    command: str
    lines: tuple[str, ...]
    bus: tuple[str, ...] = ()

    @property
    def uart(self):
        return "\r\n".join((self.command, *self.lines, "")).encode("ascii") + PROMPT


def aht20_case(name, scenario, line, bus, *, error=False):
    lines = (line, "aht20: command failed -1.") if error else (line,)
    return Case(name, scenario, "aht20", lines, bus)


CASES = (
    aht20_case("sensor-absent", "absent", "aht20: no ACK at 0x38", ("nack:71",), error=True),
    aht20_case("one-shot", "ready", "Temperature: 22.64 C, Humidity: 24.51 %RH", (STATUS, TRIGGER, BUSY, WARM)),
    aht20_case("repeat-one-shot", None, "Temperature: 22.64 C, Humidity: 24.51 %RH", (STATUS, TRIGGER, BUSY, WARM)),
    aht20_case("crc-rejected", "bad-crc", "aht20: CRC mismatch", (STATUS, TRIGGER, BUSY, BAD_CRC), error=True),
    aht20_case("poll-limit", "always-busy", "aht20: measurement timeout", (STATUS, TRIGGER, *(BUSY,) * 5), error=True),
    aht20_case("clock-held-low", "hold-scl", "aht20: I2C bus held low", (), error=True),
    aht20_case("data-held-low", "hold-sda", "aht20: I2C bus held low", (), error=True),
    aht20_case("uncalibrated", "uncalibrated", "aht20: sensor not calibrated", ("r:71:00:N",), error=True),
    aht20_case("initially-busy", "initially-busy", "aht20: sensor already busy", ("r:71:98:N",), error=True),
    aht20_case("nack-trigger", "nack-trigger", "aht20: I2C measurement command failed", (STATUS, "nack:70"), error=True),
    aht20_case("nack-frame", "nack-frame", "aht20: I2C measurement read failed", (STATUS, TRIGGER, "nack:71"), error=True),
    Case("usage", "cold", "aht20 extra", ("Usage: aht20", "aht20: command failed -10.")),
    aht20_case("recovery-cold", None, "Temperature: -12.50 C, Humidity: 75.00 %RH", (STATUS, TRIGGER, BUSY, COLD)),
    Case("legacy-temp", None, "temp", ("die_est=25 C adc_raw=1775",)),
    Case("legacy-flashinfo", None, "flashinfo", ("Flash total: 64 KiB", "Flash base:  0x08000000", "Flash end:   0x0800FFFF")),
)


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def monitor_path(path):
    text = path.resolve().as_posix()
    if any(c in text for c in '\r\n;"@\\'):
        raise ValueError(f"Unsupported character in Renode Monitor path: {text}")
    return "@" + text.replace(" ", r"\ ")


def rx_line(command):
    for char in (command + "\r").encode("ascii"):
        yield f"sysbus.usart1 WriteChar 0x{char:02x}"
        yield 'emulation RunFor "0.002"'


def capture_uart(path):
    return f"sysbus.usart1 CreateFileBackend {monitor_path(path)} true"


def close_uart(path):
    return f"sysbus.usart1 CloseFileBackend {monitor_path(path)}"


def load_machine(elf):
    return [
        "include " + " ".join(monitor_path(HERE / name) for name in MODELS),
        'mach create "blue-pill"',
        f"machine LoadPlatformDescription {monitor_path(HERE / 'blue-pill.repl')}",
        f"sysbus LoadELF {monitor_path(elf)}",
        "sysbus.cpu VectorTableOffset 0x08000000",
        "sysbus WriteWord 0x1ffff7e0 64",
    ]


def build_script(out):
    boot = out / "boot.uart"
    lines = load_machine(FIRMWARE) + [
        "sysbus ReadDoubleWord 0x6000000c",
        'sysbus.gpioPortB Observe "boot"',
        capture_uart(boot),
        'emulation RunFor "0.250"',
        close_uart(boot),
        "sysbus.gpioPortB FixtureReport",
        "sysbus ReadDoubleWord 0x40021018",
    ]
    for case in CASES:
        path = out / (case.name + ".uart")
        if case.scenario is not None:
            lines.append(f"sysbus WriteDoubleWord 0x60000000 {SCENARIO_NUMBERS[case.scenario]}")
        if case.name == "repeat-one-shot":
            # This time the clock already belongs to another user and the SDA latch is high.
            lines += ["sysbus WriteDoubleWord 0x40021018 0x401d", "sysbus WriteDoubleWord 0x40010c0c 0x80"]
        lines += [f'sysbus.gpioPortB Observe "{case.name}"', capture_uart(path), *rx_line(case.command),
                  'emulation RunFor "0.250"', 'emulation RunFor "0.200"', close_uart(path),
                  "sysbus.gpioPortB FixtureReport", "sysbus ReadDoubleWord 0x40021018",
                  *(f"sysbus ReadDoubleWord 0x600000{offset:02x}" for offset in (0, 4, 8, 0x10, 0x14, 0x18))]
        if case.name == "repeat-one-shot":
            lines += ["sysbus WriteDoubleWord 0x40010c0c 0", "sysbus WriteDoubleWord 0x40021018 0x4015"]
    return "\n".join(lines) + "\n"


def verify_run(out):
    monitor = (out / "monitor.log").read_text(encoding="utf-8", errors="replace")
    if re.search(r"\[ERROR\]|There was an error|Could not execute|Received a character, but the receiver is not enabled", monitor):
        raise ValueError("Renode reported a monitor, platform, or UART reception error; see monitor.log")
    # Register read (RCC APB2ENR), immediately following each GPIO fixture report.
    records = re.findall(r"^AHT20_REPORT (\S+) CRL=([\dA-F]{8}) ODR=([\dA-F]{4}) BUS=([^\n]*)\n+(0x[\dA-Fa-f]{8})$((?:\n+0x[\dA-Fa-f]{8}$)*)", monitor, re.M)
    expected_labels = ["boot", *(case.name for case in CASES)]
    if [record[0] for record in records] != expected_labels or "\n0x00414854\n" not in monitor:
        raise ValueError(f"Missing or extra ordered monitor reports: {[record[0] for record in records]!r}")
    boot = (out / "boot.uart").read_bytes()
    if b"Thread Nano Operating System" not in boot or boot.count(PROMPT) != 1 or not boot.endswith(PROMPT):
        raise ValueError(f"Boot did not produce the one expected MSH prompt: {boot!r}")
    baseline = records[0][1:3] + records[0][4:5]
    if baseline != ("44444444", "0000", "0x00004015") or records[0][3]:
        raise ValueError(f"Unexpected boot GPIOB state or bus activity: {records[0]!r}")
    results = [{"name": "boot", "uart": "boot.uart", "gpio_crl": baseline[0], "gpio_odr": baseline[1],
                "rcc_apb2enr": baseline[2], "bus": []}]
    scenario = 0
    for case, report in zip(CASES, records[1:], strict=True):
        uart = out / (case.name + ".uart")
        actual = uart.read_bytes()
        if actual != case.uart:
            raise ValueError(f"{case.name}: unexpected UART bytes\nexpected {case.uart!r}\nobserved {actual!r}")
        _, crl, odr, bus, rcc, mmio = report
        expected_crl, expected_odr, expected_rcc = (
            ("44444444", "0080", "0x0000401D") if case.name == "repeat-one-shot" else baseline
        )
        observed_bus = bus.split(";") if bus else []
        if (crl, odr, int(rcc, 16)) != (expected_crl, expected_odr, int(expected_rcc, 16)) or tuple(observed_bus) != case.bus:
            raise ValueError(f"{case.name}: incorrect GPIO/RCC restoration or bus transactions: {report!r}")
        if case.scenario is not None:
            scenario = SCENARIO_NUMBERS[case.scenario]
        expected_mmio = (scenario, case.bus.count(TRIGGER), 0,
                         sum(t.startswith("nack:") for t in case.bus),
                         sum(t.startswith("r:") and t.endswith(":N") for t in case.bus),
                         sum(t.startswith("r:") and t.endswith(":AAAAAAN") for t in case.bus))
        if tuple(int(value, 16) for value in mmio.split()) != expected_mmio:
            raise ValueError(f"{case.name}: wrong virtual MMIO mode/trigger/flags/NACKs/status/frame counts: {mmio!r}")
        results.append({"name": case.name, "uart": uart.name, "gpio_crl": crl, "gpio_odr": odr,
                        "rcc_apb2enr": rcc, "bus": observed_bus,
                        "mmio": dict(zip(("mode", "triggers", "flags", "nacks", "status_reads", "frame_reads"), expected_mmio))})
    return results


def verify_receipt(out):
    receipt = json.loads((out / "summary.json").read_text(encoding="utf-8"))
    if receipt.get("elf_sha256") != ELF_SHA256 or receipt.get("tests_passed") != len(CASES) + 1:
        raise ValueError("Evidence receipt does not describe this pinned candidate and suite")
    files = ("run.resc", "monitor.log", "boot.uart", *(case.name + ".uart" for case in CASES))
    actual = {name: digest(out / name) for name in files}
    if receipt.get("evidence_sha256") != actual:
        raise ValueError("Evidence digests do not match summary.json")
    return verify_run(out)


def run_renode(renode, out):
    elf_hash = digest(FIRMWARE)
    if elf_hash != ELF_SHA256:
        raise ValueError(f"Firmware differs from the pinned release candidate: {elf_hash}")
    version = subprocess.check_output([str(renode), "--version"], text=True, timeout=15).strip()
    if version.splitlines()[0] != VERSION:
        raise ValueError(f"This suite was pinned to {VERSION}; found {version!r}")
    inputs = {path.name: digest(path) for path in (Path(__file__), *(HERE / name for name in MODELS), HERE / "blue-pill.repl")}
    (out / "run.resc").write_text(build_script(out), encoding="utf-8")
    cmd = [str(renode), "--disable-gui", "--console", "--plain", "--hide-analyzers",
           "--config", str(out / "renode.config"), "-e", f"include {monitor_path(out / 'run.resc')}; quit"]
    with (out / "monitor.log").open("wb") as monitor:
        subprocess.run(cmd, cwd=out, stdin=subprocess.DEVNULL, stdout=monitor, stderr=subprocess.STDOUT,
                       timeout=120, check=True)
    if digest(FIRMWARE) != elf_hash or any(digest(HERE / name) != sha for name, sha in inputs.items()):
        raise ValueError("Pinned firmware or simulator inputs changed during emulation")
    results = verify_run(out)
    artifact_paths = ("run.resc", "monitor.log", *(result["uart"] for result in results))
    summary = {"renode": version, "elf": FIRMWARE.relative_to(ROOT).as_posix(), "elf_sha256": elf_hash,
               "tests_passed": len(results), "cases": results, "input_sha256": inputs,
               "evidence_sha256": {name: digest(out / name) for name in artifact_paths}}
    (out / "summary.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--renode", type=Path, default=TOOL, help="Path to the Renode 1.17.1 executable")
    out_group = parser.add_mutually_exclusive_group()
    out_group.add_argument("--out", type=Path, help="New evidence directory (default: unique directory under aht20-one-shot/renode)")
    out_group.add_argument("--verify-existing", type=Path, help="Recheck a run's receipt, monitor log and UART transcripts without running Renode")
    args = parser.parse_args()
    if args.verify_existing is not None:
        out = args.verify_existing.resolve()
    elif args.out is not None:
        out = args.out.resolve()
    else:
        base = ROOT / "aht20-one-shot" / "renode"
        base.mkdir(exist_ok=True)
        out = Path(tempfile.mkdtemp(prefix="run-", dir=base))
    try:
        if args.verify_existing is not None:
            results = verify_receipt(out)
        else:
            if args.out is not None:
                out.mkdir(parents=True, exist_ok=False)
            results = run_renode(args.renode.resolve(), out)
        for result in results:
            print(f"PASS {result['name']}")
        print(f"{len(results)}/{len(CASES) + 1} passed; evidence: {out}")
        return 0
    except (OSError, ValueError, subprocess.SubprocessError) as err:
        print(f"FAIL: {err}\nEvidence directory: {out}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
