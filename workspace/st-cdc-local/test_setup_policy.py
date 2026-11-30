"""Native test of the byte-exact setup validator, without USB hardware."""
from pathlib import Path
import re
import subprocess
import tempfile

home = Path(__file__).resolve().parent
bsp = home.parent / 'rt-thread-st-cdc/bsp/stm32/stm32f103-blue-pill'
source = (bsp / 'st_usb_cdc/st_cdc_console.c').read_text()
cube = bsp / 'packages/stm32cube_legacy_usb'
header = '\n'.join((cube / s).read_text() for s in ['Core/Inc/usbd_def.h', 'Class/CDC/Inc/usbd_cdc.h'])
defines = '\n'.join(re.findall(r'^#define\s+(?:USB_REQ_\w+|USB_FEATURE_\w+|USB_DESC_TYPE_\w+|CDC_(?:OUT_EP|IN_EP|CMD_EP|[A-Z_]*LINE[A-Z_]*|SEND_BREAK))\s+[^\r\n]+', header, re.M))
validator = re.search(r'bool st_cdc_setup_allowed\(.*?\n}\n', source, re.S).group()
cases = {
    'SetLineCoding': ('2120000000000700', True, True),
    'GetLineCoding': ('a121000000000700', True, True),
    'ControlLineStateZero': ('2122000000000000', True, True),
    'BeforeConfiguration': ('2120000000000700', False, False),
    'InvalidLargeCdcRequest': ('212000000000ffff', True, False),
    'SetDeviceRemoteWake': ('0003010000000000', True, False),
    'TestModeNotSupported': ('0003020000010000', True, False),
    'UnsupportedAlternate': ('010b010001000000', True, False),
    'ValidAlternateZero': ('010b000001000000', True, True),
    'SetBulkHalt': ('0203000001000000', True, True),
    'ClearBulkHalt': ('0201000081000000', True, True),
    'NonExistingEndpoint': ('0201000089000000', True, False),
    'BulkEndpointBeforeConfigured': ('0201000081000000', False, False),
    'UnexpectedEndpointFeature': ('0201010081000000', True, False),
    'NormalConfigDescriptor': ('800600020000ff00', False, True),
}
lines = []
for name, (request, ready, expected) in cases.items():
    data = ', '.join(hex(x) for x in bytes.fromhex(request))
    lines.append('  if (st_cdc_setup_allowed((uint8_t[]){' + data + '}, ' + str(ready).lower() + ') != ' + str(expected).lower() + ') { fprintf(stderr, "FAIL ' + name + '\\n"); errors++; }')
with tempfile.TemporaryDirectory(dir=home) as folder:
    src, exe = Path(folder)/'test.c', Path(folder)/'test.exe'
    src.write_text('#include <stdint.h>\n#include <stdbool.h>\n#include <stdio.h>\n' + defines + '\n' + validator + '\nint main(void) { int errors = 0;\n' + '\n'.join(lines) + '\nreturn errors != 0; }\n')
    subprocess.run(['gcc', '-std=c11', '-Wall', '-Wextra', '-Werror', str(src), '-o', str(exe)], check=True)
    subprocess.run([str(exe)], check=True)
    print(f'PASS {len(cases)} setup request cases compiled from product code (host only)')
