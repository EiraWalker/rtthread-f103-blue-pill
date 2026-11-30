"""Focused console and peripheral assertions for the uninstrumented air release."""
import re

DEFAULT = ('Temperature: 22.64 C, Comfortable\nHumidity: 24.51 %RH, Very dry\n'
           'CO2: 522 ppm, Excellent\n')
RAW = 'aht20:\nTemperature: 22.64 C, Humidity: 24.51 %RH\n\nsc8:\nCO2: 522 ppm\n'
PARTIAL = ('Temperature: unavailable (aht20: CRC mismatch)\nHumidity: unavailable\n'
           'CO2: 522 ppm, Excellent\n')
SC8_TIMEOUT = DEFAULT.replace('522 ppm, Excellent', 'unavailable (sc8: response timeout)')
OUTSIDE = DEFAULT.replace('522 ppm, Excellent', '6000 ppm, Severe (outside 400-5000 ppm spec)')
TABLES = (
    ('Temperature (C)', (16, 20, 24, 26, 28),
     ('Cold', 'Slightly cool', 'Comfortable', 'Slightly warm', 'Warm', 'Hot')),
    ('Humidity (%RH)', (20, 30, 40, 60, 70),
     ('Extremely dry', 'Very dry', 'Slightly dry', 'Comfortable', 'Slightly humid', 'Humid')),
    ('CO2 (ppm)', (600, 800, 1000, 1500, 2000, 3000),
     ('Excellent', 'Good', 'Acceptable', 'Poor', 'Very poor', 'Bad', 'Severe')),
)
COMMANDS = {
    'air-default': 'air', 'air-sensor': 'air --sensor', 'air-classify': 'air --classify',
    'air-help': 'air --help', 'msh-help': 'help', 'retired-aht20': 'aht20',
    'retired-sc8': 'sc8', 'air-partial': 'air', 'air-co2-timeout': 'air',
    'air-co2-outside': 'air', 'watch-first': 'air --watch',
}
WATCH = ('watch-before-next', 'watch-second', 'watch-stop', 'watch-idle')


def advance(seconds):
    return f'emulation RunFor "{seconds}"'


def release_script(sc8, elf, out, fixtures):
    lines = sc8.machine(elf, 'release') + fixtures('ready')
    lines += sc8.capture(out, 'boot', [advance('0.250')])
    for label, command in COMMANDS.items():
        profiles = {'air-partial': 'bad-crc', 'air-co2-timeout': 'co2-silent',
                    'air-co2-outside': 'co2-outside', 'watch-first': 'ready'}
        if label in profiles:
            lines += fixtures(profiles[label])
        settle = '1.250' if label == 'air-co2-timeout' else '0.250'
        lines += sc8.capture(out, label, [*sc8.base.rx_line(command), advance(settle)])
    # Check for no samples before five seconds, then exactly one after the boundary.
    for label, steps in zip(WATCH, (
        [advance('4.500')], [advance('0.600')],
        ['sysbus.usart1 WriteChar 0x03', advance('0.250')], [advance('5.000')],
    ), strict=True):
        lines += sc8.capture(out, label, steps)
    return lines


def reply(sc8, out, label):
    raw = (out / (label + '.uart')).read_bytes()
    prefix = (COMMANDS[label] + '\r\n').encode('ascii') if label in COMMANDS else b''
    prompt = (label in COMMANDS and label != 'watch-first') or label == 'watch-stop'
    suffix = sc8.base.PROMPT if prompt else b''
    sc8.fail(raw.startswith(prefix) and raw.endswith(suffix) and raw.count(sc8.base.PROMPT) == int(prompt),
             f'{label}: wrong echo or prompt: {raw!r}')
    return raw[len(prefix):len(raw) - len(suffix)].decode('ascii').replace('\r\n', '\n')


def verify_tables(fail, body):
    lines = [' '.join(line.split()) for line in body.splitlines() if line.strip()]
    headings = [heading + ':' for heading, *_ in TABLES]
    present = [line for line in lines if line in headings]
    fail(present == headings, f'air-classify: expected headings {headings!r}, got {present!r}')
    row_re = re.compile(r'(<\s*\d+|>=\s*\d+|\d+\s*-\s*\d+)\s+(\S.*)')
    for index, (heading, edges, names) in enumerate(TABLES):
        start = lines.index(headings[index]) + 1
        end = lines.index(headings[index + 1]) if index + 1 < len(headings) else len(lines)
        ranges = (f'<{edges[0]}', *(f'{a}-{b}' for a, b in zip(edges, edges[1:])), f'>={edges[-1]}')
        expected = list(zip(ranges, names, strict=True))
        rows = [(match[1].replace(' ', ''), match[2]) for line in lines[start:end]
                if (match := row_re.fullmatch(line))]
        fail(rows == expected, f'air-classify: {heading}: expected {expected!r}, got {rows!r}')
    fail(sum(row_re.fullmatch(line) is not None for line in lines) == sum(len(t[2]) for t in TABLES),
         'air-classify: extra classification rows')


def verify_watch_sample(fail, body, label):
    header = re.fullmatch(r'={11}elapsed (\d{2}):([0-5]\d):([0-5]\d)={11}\n' + re.escape(DEFAULT), body)
    fail(header, f'{label}: expected an elapsed heading and one rated sample, got {body!r}')
    hh, mm, ss = map(int, header.groups())
    return hh * 3600 + mm * 60 + ss


def monitor_reports(sc8, out, labels, padding):
    monitor = (out / 'monitor.log').read_text(encoding='utf-8', errors='replace')
    sc8.fail('0x00534338' in monitor, 'SC8 peer MMIO preflight missing')
    loading, marker, running = monitor.partition('0x00534338')
    # Renode loads p_memsz (not p_filesz) at the physical address. Its copy of
    # RAM zero-fill beyond 64 KiB is harmless; allow only the preflight warning
    # with the independently derived exact range. Do not change the raw log.
    for area in padding:
        warning = rf'^\[[^\n]+?\] \[WARNING\] sysbus: Tried to access bytes at non-existing peripheral in range {re.escape(area)}\.$\n?'
        loading = re.sub(warning, '', loading, count=1, flags=re.M | re.I)
    error = sc8.FAULTS.search(loading + marker + running)
    sc8.fail(error is None, f'Renode monitor/platform/UART error ({error and error[0]}); see monitor.log')
    sc8_rows, aht_rows = sc8.SC8_REPORT.findall(monitor), sc8.AHT_REPORT.findall(monitor)
    for rows, sensor in ((sc8_rows, 'SC8'), (aht_rows, 'AHT20')):
        sc8.fail([r[0] for r in rows] == labels, f'{sensor}: missing or misordered peripheral reports')
    return ({r[0]: r[1:] for r in sc8_rows}, {r[0]: r[1:] for r in aht_rows})


def verify(sc8, out, padding):
    fail, base = sc8.fail, sc8.base
    labels = ['boot', *COMMANDS, *WATCH]
    usart2, gpio = monitor_reports(sc8, out, labels, padding)
    results = [sc8.verify_boot(out, usart2, gpio)]
    mode_by_case = {'air-default': 0, 'air-sensor': 0, 'air-partial': 0, 'air-co2-timeout': 3,
                    'air-co2-outside': 1, 'watch-first': 0, 'watch-second': 0}
    responses = {0: sc8.SAMPLE, 1: sc8.OUTSIDE, 3: ''}
    error_outputs = {'air-partial': PARTIAL, 'air-co2-timeout': SC8_TIMEOUT}
    for label in labels[1:]:
        body = reply(sc8, out, label)
        result = {'name': label, 'uart': f'{label}.uart'}
        if label in ('air-default', 'air-sensor', 'air-co2-outside'):
            expected = {'air-default': DEFAULT, 'air-sensor': RAW, 'air-co2-outside': OUTSIDE}[label]
            # Permit an empty framing line before the first sensor section.
            actual = body.removeprefix('\n') if label == 'air-sensor' else body
            fail(actual == expected, f'{label}: expected {expected!r}, got {body!r}')
        elif label == 'air-classify':
            verify_tables(fail, body)
        elif label == 'air-help':
            fail(re.search(r'^Usage:\s+air\b', body, re.M) and all(
                re.search(r'^\s*air\s+' + flag + r'\b', body, re.M)
                for flag in ('--sensor', '--classify', '--watch', '--help')) and 'Ctrl+C' in body,
                f'{label}: incomplete usage, switches or cancellation instructions: {body!r}')
        elif label == 'msh-help':
            listed = set(re.findall(r'^(\S+)\s+-', body, re.M))
            fail({'air', 'aht20_hw'} <= listed and listed.isdisjoint({'aht20', 'sc8', 'sc8_unity', 'aht20_unity'}),
                 f'{label}: wrong registered commands: {sorted(listed)!r}')
        elif label.startswith('retired-'):
            expected = COMMANDS[label] + ': command not found.\n'
            fail(body == expected, f'{label}: expected {expected!r}, got {body!r}')
        elif label in error_outputs:
            expected = error_outputs[label]
            fail(re.fullmatch(re.escape(expected) + r'(?:air: command failed -[1-9]\d*\.\n)?', body),
                 f'{label}: expected {expected!r}, got {body!r}')
        elif label in ('watch-first', 'watch-second'):
            elapsed = verify_watch_sample(fail, body, label)
            expected = 0 if label == 'watch-first' else 5
            fail(elapsed == expected, f'{label}: expected {expected} s elapsed, got {elapsed} s')
            result['elapsed_seconds'] = elapsed
        elif label == 'watch-stop':
            fail(body == 'air: watch stopped\n', f'{label}: expected Ctrl+C stop, got {body!r}')
        else:
            fail(not body, f'{label}: unexpected watch output: {body!r}')
        mode = mode_by_case.get(label)
        result['sc8'] = sc8.verify_bus(label, usart2[label], sc8.REQUEST if mode is not None else '',
                                      responses.get(mode, ''), (mode,) if mode is not None else ())
        frame = base.BAD_CRC if label == 'air-partial' else base.WARM
        bus = (base.STATUS, base.TRIGGER, base.BUSY, frame) if mode is not None else ()
        fail(gpio[label] == ('44444444', '0000', ';'.join(bus)),
             f'{label}: unexpected AHT20 GPIOB state or bus events: {gpio[label]!r}')
        result['aht20_bus'] = bus
        results.append(result)
    return results
