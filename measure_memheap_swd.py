"""Read-only STM32/RT-Thread v5.3 Nano SRAM accounting for the pinned BSP."""
import argparse
import json
import re
import struct
import subprocess
from pathlib import Path

SRAM_START = 0x20000000
SRAM_END = 0x20005000


def validate(where, count):
    if not SRAM_START <= where < where + count <= SRAM_END or where % 4 or count % 4:
        raise ValueError(f"Not a word-aligned SRAM range: {where:#x}, {count}")


def measure(elf, nm, cli, serial):
    required = {"system_heap", "_object_container", "__bss_end", "Reset_Handler", "_estack"}
    text = subprocess.check_output([str(nm), "--defined-only", str(elf)], text=True)
    symbols = {s[2]: int(s[0], 16) for row in text.splitlines() if len(s := row.split()) == 3 and s[2] in required}
    if symbols.keys() != required:
        raise RuntimeError("ELF missing expected memheap symbols")

    def read_many(parts, boot_vector=False):
        command = [str(cli), "-c", "port=SWD", f"sn={serial}", "mode=HOTPLUG", "freq=400"]
        for a, n in parts:
            if not (boot_vector and a == 0 and n == 8):
                validate(a, n)
            command.extend(["-r32", f"{a:#010x}", str(n)])
        result = subprocess.run(command, capture_output=True)
        output = result.stdout.decode("ascii", errors="replace")
        if result.returncode or not re.search(r"Device ID\s*:\s*0x410\b", output):
            raise RuntimeError("Could not read the expected STM32F1 over SWD")
        words = {}
        for match in re.finditer(r"(?im)^0x([0-9a-f]{8})\s*:\s*((?:[0-9a-f]{8}[ \t]*)+)", output):
            a = int(match[1], 16)
            words.update({a + 4 * i: int(w, 16) for i, w in enumerate(match[2].split())})
        return [b"".join(struct.pack("<I", words[p]) for p in range(a, a + n, 4)) for a, n in parts]

    heap = symbols["system_heap"] + 24  # rt_memheap struct from matching ELF DWARF
    head = symbols["_object_container"] + 4  # thread object container, first entry
    vector, stats, registry = read_many([(0, 8), (heap, 16), (head, 12)], boot_vector=True)
    if struct.unpack("<II", vector) != (symbols["_estack"], symbols["Reset_Handler"] | 1):
        raise RuntimeError("Running Flash vector does not match selected ELF")
    start, total, available, peak = struct.unpack("<IIII", stats)
    if start != symbols["__bss_end"] or start + total != SRAM_END or not 0 <= available <= total or not total - available <= peak <= total:
        raise RuntimeError("Heap metadata failed range/consistency checks")
    node, _, thread_size = struct.unpack("<III", registry)
    if thread_size != 160:
        raise RuntimeError("Unexpected thread ABI; recheck DWARF offsets")
    stacks = {}
    for _ in range(16):
        if node == head:
            break
        record, = read_many([(node - 16, 44)])
        name = record[:12].split(b"\0", 1)[0].decode("ascii")
        if name in stacks:
            raise RuntimeError("Duplicate thread name while sampling")
        node, = struct.unpack_from("<I", record, 16)
        addr, capacity = struct.unpack_from("<II", record, 36)
        stack, = read_many([(addr, capacity)])
        untouched = capacity - len(stack.lstrip(b"#"))
        stacks[name] = {"capacity": capacity, "high_water_used": capacity - untouched, "untouched": untouched}
    else:
        raise RuntimeError("Thread list walk did not finish")
    if not {"main", "tshell", "tidle0"} <= stacks.keys():
        raise RuntimeError(f"Expected board threads were not all found: {list(stacks)}")
    return {"sram_bytes": SRAM_END - SRAM_START, "linker_reserved_bytes": start - SRAM_START,
            "heap_total": total, "heap_used": total - available, "heap_available": available,
            "heap_peak_used": peak, "threads": stacks}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("elf", type=Path)
    parser.add_argument("--nm", required=True, type=Path)
    parser.add_argument("--cli", required=True, type=Path)
    parser.add_argument("--serial", required=True)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    out = json.dumps(measure(args.elf, args.nm, args.cli, args.serial), indent=2) + "\n"
    if args.out:
        args.out.write_text(out, encoding="utf-8")
    print(out, end="")


if __name__ == "__main__":
    main()
