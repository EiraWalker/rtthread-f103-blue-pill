"""Focused console and peripheral assertions for the uninstrumented air release."""
import re

TITLE = 'INDOOR ENVIRONMENT'
WIDTH = 56
RULE = '-' * WIDTH
RESET = '\x1b[0m'
RATING_COLORS = {
    'Unavailable': 244,
    'Cold': 75, 'Slightly cool': 117, 'Comfortable': 42, 'Slightly warm': 221, 'Warm': 208, 'Hot': 196,
    'Extremely dry': 202, 'Very dry': 214, 'Slightly dry': 222, 'Slightly humid': 81, 'Humid': 39,
    'Excellent': 48, 'Good': 113, 'Acceptable': 229, 'Poor': 215, 'Very poor': 209, 'Bad': 203, 'Severe': 197,
}
DEFAULT = (('22.64', 'Comfortable'), ('24.51', 'Very dry'), ('522', 'Excellent'))
UNAVAILABLE = ('N/A', 'Unavailable')
SENSOR_TITLE = 'SENSOR READINGS'
SENSOR_RULE = '-' * 50
SENSOR_TABLES = {
    'air-sensor': (('22.64', '24.51', '522'), None),
    'air-sensor-partial': (('N/A', 'N/A', '522'), 'aht20: CRC mismatch'),
    'air-sensor-cold': (('-12.50', '75.00', '522'), None),
}
USAGE = 'Usage: air [sensor | classify | watch | help]'
UNKNOWN = f'air: unknown subcommand\n{USAGE}\n'
DASHBOARDS = {
    'air-default': (DEFAULT, None),
    'air-partial': ((UNAVAILABLE, UNAVAILABLE, DEFAULT[2]), 'aht20: CRC mismatch'),
    'air-co2-timeout': ((*DEFAULT[:2], UNAVAILABLE), 'sc8: response timeout'),
    'air-co2-outside': ((*DEFAULT[:2], ('6000', 'Severe')), 'sc8: outside 400-5000 ppm spec'),
    'air-co2-resync': (DEFAULT, None),
    'air-co2-truncated': ((*DEFAULT[:2], UNAVAILABLE), 'sc8: response timeout'),
    'air-co2-bad-crc': ((*DEFAULT[:2], UNAVAILABLE), 'sc8: bad reply CRC'),
    'air-cold': ((('-12.50', 'Cold'), ('75.00', 'Humid'), DEFAULT[2]), None),
}
TABLES = (
    ('Temperature (C)', (16, 20, 24, 26, 28),
     ('Cold', 'Slightly cool', 'Comfortable', 'Slightly warm', 'Warm', 'Hot')),
    ('Humidity (%RH)', (20, 30, 40, 60, 70),
     ('Extremely dry', 'Very dry', 'Slightly dry', 'Comfortable', 'Slightly humid', 'Humid')),
    ('CO2 (ppm)', (600, 800, 1000, 1500, 2000, 3000),
     ('Excellent', 'Good', 'Acceptable', 'Poor', 'Very poor', 'Bad', 'Severe')),
)
INVALID = {
    'air-unknown': 'air bogus', 'air-extra-arg': 'air sensor extra',
    'air-old-sensor': 'air --sensor', 'air-old-classify': 'air --classify',
    'air-old-help': 'air --help', 'air-old-watch': 'air --watch',
}
COMMANDS = {
    'device-registration': 'list device',
    'air-default': 'air', **dict.fromkeys(SENSOR_TABLES, 'air sensor'), 'air-classify': 'air classify',
    'air-help': 'air help', 'msh-help': 'help', 'retired-aht20': 'aht20',
    'retired-aht20-hw': 'aht20_hw', 'retired-sc8': 'sc8',
    'air-partial': 'air', 'air-co2-timeout': 'air', 'air-co2-outside': 'air', 'air-cold': 'air',
    'air-co2-resync': 'air', 'air-co2-truncated': 'air', 'air-co2-bad-crc': 'air',
    **INVALID, 'watch-first': 'air watch',
}
PROFILES = {'air-sensor-partial': 'bad-crc', 'air-sensor-cold': 'cold',
            'air-classify': 'ready', 'air-partial': 'bad-crc', 'air-co2-timeout': 'co2-silent', 'air-co2-outside': 'co2-outside',
            'air-cold': 'cold', 'watch-first': 'ready', 'air-co2-resync': 'co2-resync',
            'air-co2-truncated': 'co2-truncated', 'air-co2-bad-crc': 'co2-bad-crc'}
SETTLE_LONG = {'air-co2-timeout', 'air-co2-truncated', 'air-co2-bad-crc'}
DEVICES = {'sc8': 'Sensor Device', 'aht20': 'Sensor Device', 'swi2c1': 'I2C Bus',
           'uart1': 'Character Device', 'uart2': 'Character Device', 'pin': 'Pin Device'}


def advance(seconds):
    return f'emulation RunFor "{seconds}"'


WATCH_STEPS = {
    'watch-before-next': (advance('4.500'),),
    'watch-second': (advance('0.600'),),
    'watch-stop': ('sysbus.usart1 WriteChar 0x03', advance('0.250')),
    'watch-idle': (advance('5.000'),),
}
# Try the retired watch spelling last so it cannot swallow later commands on a RED baseline.
CASES = (*(label for label in COMMANDS if label != 'air-old-watch'), *WATCH_STEPS, 'air-old-watch')
BACKGROUND_CASES = (*CASES[:CASES.index('air-cold')], 'background-first', *CASES[CASES.index('air-cold'):])
# Including 2 ms per injected byte, these checkpoints bracket guest t=5
# and t=10 seconds without changing fixtures during a sensor transaction.
BACKGROUND_STEPS = {**WATCH_STEPS, 'background-first': (advance('0.260'),),
                    'watch-before-next': (advance('0.060'),)}


def release_script(sc8, elf, out, fixtures, background=False):
    lines = sc8.machine(elf, 'release') + fixtures('ready')
    lines += sc8.capture(out, 'boot', [advance('0.250')])
    # Capture the full second sample just after the five-second boundary, not before.
    for label in BACKGROUND_CASES if background else CASES:
        if label == 'background-first':
            lines += fixtures('ready')
        if label in PROFILES:
            lines += fixtures(PROFILES[label])
        if label in COMMANDS:
            settle = '1.250' if label in SETTLE_LONG else '0.250'
            steps = [*sc8.base.rx_line(COMMANDS[label]), advance(settle)]
        else:
            steps = (BACKGROUND_STEPS if background else WATCH_STEPS)[label]
        lines += sc8.capture(out, label, steps)
    return lines


def command_body(fail, raw, label, prompt, *, command=None, returns_to_prompt=True):
    prefix = (command + '\r\n').encode('ascii') if command is not None else b''
    suffix = prompt if returns_to_prompt else b''
    fail(raw.startswith(prefix) and raw.endswith(suffix) and raw.count(prompt) == int(returns_to_prompt),
         f'{label}: wrong echo or prompt: {raw!r}')
    body = raw[len(prefix):len(raw) - len(suffix)]
    fail(not re.search(rb'(?<!\r)\n|\r(?!\n)', body), f'{label}: expected CRLF in raw UART: {body!r}')
    return body.decode('ascii').replace('\r\n', '\n')


def styled(text, color, *, bold=False):
    return f'\x1b[{"1;" if bold else ""}38;5;{color}m{text}{RESET}'


def visible_line(fail, line, label):
    # Only an immediately reset, single-field xterm foreground sequence is permitted.
    visible = re.sub(r'\x1b\[(?:1;)?38;5;\d{1,3}m([ -~]*?)\x1b\[0m', r'\1', line)
    fail(re.fullmatch(r'[ -~]*', visible), f'{label}: unexpected CSI or missing same-line reset: {line!r}')
    return visible


def verify_dashboard(fail, body, label, values=DEFAULT, diagnostic=None, *, elapsed=None):
    lines = body.split('\n')
    fail(len(lines) == (9 if diagnostic else 8) and lines[0] == '' and lines[-1] == '',
         f'{label}: expected initial blank line and one dashboard, got {body!r}')
    visible_title = TITLE if elapsed is None else f'{TITLE}{elapsed:>{WIDTH - len(TITLE)}}'
    raw_title = styled(TITLE, 254, bold=True)
    if elapsed is not None:
        raw_title += ' ' * (WIDTH - len(TITLE) - len(elapsed)) + styled(elapsed, 247)
    expected_rows = []
    visible_rows = []
    for (name, units), (value, rating) in zip((('Temperature', 'C'), ('Humidity', '%RH'), ('CO2', 'ppm')),
                                              values, strict=True):
        fields = (f'{name:<12}', f'{value:>8}', f'{units:<5}', f'{rating:>25}')
        visible_rows.append('  '.join(fields))
        expected_rows.append('  '.join((styled(fields[0], 253), styled(fields[1], 255, bold=True),
                                        styled(fields[2], 247), styled(fields[3], RATING_COLORS[rating]))))
    expected_visible = [visible_title, RULE, *visible_rows, RULE]
    expected_raw = [raw_title, styled(RULE, 240), *expected_rows, styled(RULE, 240)]
    for index, (line, expected_text, expected_csi) in enumerate(zip(lines[1:7], expected_visible, expected_raw,
                                                                    strict=True), 1):
        visible = visible_line(fail, line, label)
        fail(visible == expected_text, f'{label}: dashboard line {index}: expected {expected_text!r}, got {visible!r}')
        fail(line == expected_csi, f'{label}: dashboard line {index}: expected ANSI {expected_csi!r}, got {line!r}')
    if diagnostic is not None:
        fail(visible_line(fail, lines[-2], label) == diagnostic,
             f'{label}: expected diagnostic {diagnostic!r} after the dashboard, got {lines[-2]!r}')


def verify_tables(fail, body):
    row_re = re.compile(r'(<\s*\d+|>=\s*\d+|\d+\s*-\s*\d+)\s+(\S.*)')
    headings = [heading + ':' for heading, *_ in TABLES]
    unavailable = 'Sensor read failed: Unavailable'
    convention = 'Ranges include the lower bound and exclude the upper bound.'
    expected = []
    for heading, (_, edges, names) in zip(headings, TABLES, strict=True):
        expected.append(heading)
        ranges = (f'<{edges[0]}', *(f'{a}-{b}' for a, b in zip(edges, edges[1:])), f'>={edges[-1]}')
        expected.extend(zip(ranges, names, strict=True))
    expected.extend((unavailable, convention))
    observed = []
    for raw in body.splitlines():
        line = ' '.join(visible_line(fail, raw, 'air-classify').split())
        if line in headings or line == convention:
            observed.append(line)
        elif line == unavailable:
            observed.append(line)
            fail(raw.endswith(styled('Unavailable', RATING_COLORS['Unavailable'])),
                 f'air-classify: wrong Unavailable color or missing reset: {raw!r}')
        elif match := row_re.fullmatch(line):
            rating = match[2]
            observed.append((match[1].replace(' ', ''), rating))
            fail(rating in RATING_COLORS and raw.endswith(styled(rating, RATING_COLORS[rating])),
                 f'air-classify: missing rating color or reset before newline: {raw!r}')
    fail(observed == expected, f'air-classify: wrong headings/rating bands: expected {expected!r}, got {observed!r}')


def verify_sensor_table(fail, body, label, values, diagnostic):
    lines = body.splitlines()
    expected = [
        '', SENSOR_TITLE, SENSOR_RULE, 'Sensor    Parameter          Value    Unit', SENSOR_RULE,
        f'AHT20     Temperature       {values[0]:>6}    C',
        f'          Humidity          {values[1]:>6}    %RH',
        f'SC8       CO2               {values[2]:>6}    ppm',
        SENSOR_RULE,
    ]
    if diagnostic:
        expected.append(diagnostic)
    fail(body.endswith('\n') and [visible_line(fail, line, label) for line in lines] == expected,
         f'{label}: expected aligned sensor table {expected!r}, got {body!r}')
    fail(lines[1] == styled(SENSOR_TITLE, 254, bold=True)
         and all(lines[i] == styled(SENSOR_RULE, 240) for i in (2, 4, 8)),
         f'{label}: sensor title and rules must match dashboard styling')
    for line, (sensor, param, value, unit) in zip(lines[5:8], (
        ('AHT20', 'Temperature', values[0], 'C'), ('', 'Humidity', values[1], '%RH'),
        ('SC8', 'CO2', values[2], 'ppm'),
    ), strict=True):
        spans = re.findall(r'\x1b\[((?:1;)?38;5;\d+)m([ -~]*?)\x1b\[0m', line)
        observed = [(c, token.strip()) for c, token in spans if token.strip()]
        wanted = [('38;5;51', sensor)] if sensor else []
        wanted += [('38;5;255', param), ('1;38;5;255', value), ('38;5;247', unit)]
        fail(observed == wanted, f'{label}: wrong color, reset, or sensor grouping: {line!r}')


def verify_help(fail, body, label):
    lines = body.splitlines()
    fail(lines and lines[0] == USAGE and all(re.search(r'^\s*air ' + subcommand + r'\b', body, re.M)
                                            for subcommand in ('sensor', 'classify', 'watch', 'help'))
         and 'Ctrl+C' in body and not re.search(r'\bair --(?:sensor|classify|watch|help)\b', body),
         f'{label}: incomplete usage, subcommands or cancellation instructions: {body!r}')


def verify_invalid(fail, body, label):
    fail(body.startswith(UNKNOWN), f'{label}: expected {UNKNOWN!r} at the start, got {body!r}')
    # FinSH may append its standard negative-status line after the optional full help text.
    usage = re.sub(r'air: command failed -[1-9]\d*\.\n\Z', '', body.removeprefix('air: unknown subcommand\n'))
    if usage != USAGE + '\n':
        verify_help(fail, usage, label)


def verify_devices(fail, body):
    lines = body.splitlines()
    fail(len(lines) == len(DEVICES) + 2 and body.endswith('\n')
         and re.fullmatch(r'device +type +ref count *', lines[0])
         and re.fullmatch(r'-+ -{20} -{10} *', lines[1]),
         f'device-registration: missing or unexpected RT-Thread device table: {body!r}')
    rows = {}
    for line in lines[2:]:
        row = re.fullmatch(r'(\w+) +([\w ]+?) +(\d+) *', line)
        fail(row is not None and row[1] not in rows, f'device-registration: invalid or duplicate row: {line!r}')
        rows[row[1]] = {'class': row[2], 'ref_count': int(row[3])}
    fail({name: row['class'] for name, row in rows.items()} == DEVICES,
         f'device-registration: expected exactly {DEVICES!r}, got {rows!r}')
    return rows


def verify_aht_bus(fail, label, observation, events):
    crl, odr, trace = observation
    # Both pins stay configured as GPIO open-drain outputs, never push-pull or
    # an alternate function. The two output latches must both release the bus.
    fail(all((int(crl, 16) >> (4 * pin) & 15) in (5, 6, 7) for pin in (6, 7))
         and (int(odr, 16) & 0xc0) == 0xc0 and trace == ';'.join(events),
         f'{label}: expected released PB6/PB7 open-drain and AHT20 bus {events!r}, got {observation!r}')
    return dict(crl=crl, odr=odr, events=events)


def verify_standard_boot(sc8, out, usart2, gpio):
    uart = (out / 'boot.uart').read_bytes()
    sc8.fail(b'Thread Operating System' in uart and b'Thread Nano Operating System' not in uart
             and uart.endswith(sc8.base.PROMPT) and uart.count(sc8.base.PROMPT) == 1,
             f'Bad standard RT-Thread boot/prompt: {uart!r}')
    return dict(name='boot', uart='boot.uart', sc8=sc8.verify_bus('boot', usart2['boot'], '', '', ()),
                aht20_bus=verify_aht_bus(sc8.fail, 'boot', gpio['boot'], ()))


def check_monitor(sc8, out, padding, *, ble_uart=False):
    monitor = (out / 'monitor.log').read_text(encoding='utf-8', errors='replace')
    sc8.fail('0x00534338' in monitor, 'SC8 peer MMIO preflight missing')
    loading, marker, running = monitor.partition('0x00534338')
    # Renode loads p_memsz (not p_filesz) at the physical address. Its copy of
    # RAM zero-fill beyond 64 KiB is harmless; allow only the preflight warning
    # with the independently derived exact range. Do not change the raw log.
    for area in padding:
        warning = rf'^\[[^\n]+?\] \[WARNING\] sysbus: Tried to access bytes at non-existing peripheral in range {re.escape(area)}\.$\n?'
        loading = re.sub(warning, '', loading, count=1, flags=re.M | re.I)
    # Stock STM32_UART reports ignored bits when the official HAL clears TC
    # by writing ~TC to SR. Match only this hard-coded write on configured
    # modeled UARTs; preserve all other MMIO warnings.
    timestamp = r'\[\d{2}:\d{2}:\d{2}\.\d{4}\]'
    uart_ports = '[123]' if ble_uart else '[12]'
    tc_clear = (timestamp + rf' \[WARNING\] usart{uart_ports}: Unhandled write to offset 0x0\. '
                r'Unhandled bits: \[0-2, 8-31\] when writing value 0xFFFFFFBF\. '
                r'Tags: PE \(0x1\), FE \(0x1\), NF \(0x1\), LBD \(0x1\), CTS \(0x1\), '
                r'RESERVED \(0x3FFFFF\)\.(?: \(\d+\))?\n')
    # Renode can print asynchronous logger text inside a Monitor report.
    # Remove only known complete messages and retain the bytes on both sides.
    machine_transition = timestamp + r' \[INFO\] blue-pill-sc8: Machine (?:paused|resumed)\.\n'
    filtered = loading + marker + re.sub(tc_clear + '|' + machine_transition, '', running)
    error = re.search(sc8.FAULTS.pattern + r'|\bnon[ -]existing peripheral\b', filtered, re.I)
    sc8.fail(error is None, f'Renode monitor/platform/UART error ({error and error[0]}); see monitor.log')
    return filtered


def monitor_reports(sc8, out, labels, padding):
    monitor = check_monitor(sc8, out, padding)
    sc8_rows, aht_rows = sc8.SC8_REPORT.findall(monitor), sc8.AHT_REPORT.findall(monitor)
    for rows, sensor in ((sc8_rows, 'SC8'), (aht_rows, 'AHT20')):
        sc8.fail([r[0] for r in rows] == labels, f'{sensor}: missing or misordered peripheral reports')
    return ({r[0]: r[1:] for r in sc8_rows}, {r[0]: r[1:] for r in aht_rows})


def verify(sc8, out, padding, background=False):
    fail, base = sc8.fail, sc8.base
    cases = BACKGROUND_CASES if background else CASES
    labels = ['boot', *cases]
    usart2, gpio = monitor_reports(sc8, out, labels, padding)
    # Check actual registered objects first: the previous Nano ELF can boot and
    # render the dashboards but cannot satisfy the device framework contract.
    label = 'device-registration'
    body = command_body(fail, (out / (label + '.uart')).read_bytes(), label, base.PROMPT,
                        command=COMMANDS[label])
    devices = verify_devices(fail, body)
    results = [verify_standard_boot(sc8, out, usart2, gpio)]
    sampled = {*DASHBOARDS, *SENSOR_TABLES, 'watch-second'}
    sampled.update(('background-first', 'watch-idle') if background else ('watch-first',))
    modes = {'air-co2-timeout': 3, 'air-co2-outside': 1, 'air-co2-bad-crc': 2,
             'air-co2-resync': 4, 'air-co2-truncated': 7}
    responses = {0: sc8.SAMPLE, 1: sc8.OUTSIDE, 2: sc8.CORRUPT, 3: '',
                 4: sc8.ACTIVE + '-' + sc8.SAMPLE, 7: sc8.TRUNCATED}
    frames = {'air-partial': base.BAD_CRC, 'air-cold': base.COLD,
              'air-sensor-partial': base.BAD_CRC, 'air-sensor-cold': base.COLD}
    for label in cases:
        raw = (out / (label + '.uart')).read_bytes()
        returns = (label in COMMANDS and label != 'watch-first') or label == 'watch-stop'
        body = command_body(fail, raw, label, base.PROMPT, command=COMMANDS.get(label), returns_to_prompt=returns)
        result = {'name': label, 'uart': f'{label}.uart'}
        if label == 'device-registration':
            result['devices'] = devices
        elif label in DASHBOARDS:
            verify_dashboard(fail, body, label, *DASHBOARDS[label])
        elif label in SENSOR_TABLES:
            verify_sensor_table(fail, body, label, *SENSOR_TABLES[label])
        elif label == 'air-classify':
            verify_tables(fail, body)
        elif label == 'air-help':
            verify_help(fail, body, label)
        elif label == 'msh-help':
            listed = set(re.findall(r'^(\S+)\s+-', body, re.M))
            fail('air' in listed and listed.isdisjoint({'aht20', 'aht20_hw', 'sc8', 'sc8_unity', 'aht20_unity'}),
                 f'{label}: wrong registered commands: {sorted(listed)!r}')
        elif label.startswith('retired-'):
            expected = COMMANDS[label] + ': command not found.\n'
            fail(body == expected, f'{label}: expected {expected!r}, got {body!r}')
        elif label in INVALID:
            verify_invalid(fail, body, label)
        elif label in ('watch-first', 'watch-second'):
            seconds = (0 if label == 'watch-first' else 5) + (5 if background else 0)
            verify_dashboard(fail, body, label, elapsed=f'elapsed 00:00:{seconds:02}')
            result['elapsed_seconds'] = seconds
        elif label == 'watch-stop':
            fail(body == 'air: watch stopped\n', f'{label}: expected Ctrl+C stop, got {body!r}')
        else:
            fail(not body, f'{label}: unexpected watch output: {body!r}')
        mode = modes.get(label, 0) if label in sampled else None
        serial = sc8.verify_bus(label, usart2[label], sc8.REQUEST if mode is not None else '',
                                responses[mode] if mode is not None else '', (mode,) if mode is not None else ())
        result['sc8'] = serial
        fail(all(int(s['usart2_cr1'], 16) & 0x20 for s in serial['serial']),
             f'{label}: official serial RXNE interrupt not enabled during the SC8 request')
        frame = frames.get(label, base.WARM)
        bus = (base.STATUS, base.TRIGGER, base.BUSY, frame) if mode is not None else ()
        result['aht20_bus'] = verify_aht_bus(fail, label, gpio[label], bus)
        results.append(result)
    return results
