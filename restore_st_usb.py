"""Restore only the pinned ST USB Device source files to the local Blue Pill BSP."""
from argparse import ArgumentParser
from hashlib import sha256
from pathlib import Path
import subprocess

TOP = Path(__file__).resolve().parent
CUBE_REF = '42472d601caa457b02d849c7de5f9792629ee324'  # STM32CubeF1 v1.8.6
LIB = 'Middlewares/ST/STM32_USB_Device_Library/'
DEST = TOP / 'workspace/rt-thread-temp/bsp/stm32/stm32f103-blue-pill/packages/stm32cube_legacy_usb'
SOURCES = {
    'Class/CDC/Inc/usbd_cdc.h': 'fd6aa54104746bb525dcbd2ff6883bbbdf8bbe5312dccfb01cb53be720c61b87',
    'Class/CDC/Src/usbd_cdc.c': 'a62db8e4092ae29de005da5aa6ac84f2db8eff715b8f6bbe782baa7c929c5551',
    'Core/Inc/usbd_core.h': '414668f32e26209fbad7186a3699d66b078c4f3b2dea74cbc45178eab9c064f1',
    'Core/Inc/usbd_ctlreq.h': '846df05bf1db85431c9009c41ebccd448da2d5ddb060c6036db11751f918f301',
    'Core/Inc/usbd_def.h': '069774f3ca8bd2e39afb07c65542c74ee40635294312e2465383794e28764aad',
    'Core/Inc/usbd_ioreq.h': '40be9e1b9ca9431f91b2ad066277a63ae50cc531493fbfa5e489ac923406088b',
    'Core/Src/usbd_core.c': '7cfe78e921567d81d1b142108175433ccd1cb5f609419189dfdc70ce7312aaa3',
    'Core/Src/usbd_ctlreq.c': 'b5e6fa278e9a615f53ca651e154e25a3b938d4e9b3378feb984f1fcbb90b14d9',
    'Core/Src/usbd_ioreq.c': 'cc3f35a61073e161f323af15624fc1e6ef6d169de3b9a6841855af628a7471cf',
    'Release_Notes.html': 'bd48b3ab246c64f85d9a758cd6f03cc243fa51e9be078db3ab06317038f598cf',
    'LICENSE-CubeF1.md': '4e3d5dab7f35d16f73f29bb96616626cbc7e64a07bcea7f4fcc6dde218cc380f',
}


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument('--cube-source', type=Path, required=True,
                        help='your local Git checkout of STMicroelectronics/STM32CubeF1')
    args = parser.parse_args()
    git = ['git', '-C', str(args.cube_source.resolve())]
    pending = {}
    for name, expected in SOURCES.items():
        license_file = name == 'LICENSE-CubeF1.md'
        entry = 'LICENSE.md' if license_file else LIB + name
        payload = subprocess.check_output([*git, 'show', f'{CUBE_REF}:{entry}'])
        if sha256(payload).hexdigest() != expected:
            parser.error(f'Pinned content mismatch: {entry}')
        target = DEST / name
        normalize = lambda data: data.replace(b'\r\n', b'\n')
        if target.exists():
            if normalize(target.read_bytes()) != normalize(payload):
                parser.error(f'Existing file differs from the pinned source; not overwriting: {target}')
        else:
            # The Windows reference build uses CRLF for middleware, LF for the license.
            pending[target] = payload if license_file else normalize(payload).replace(b'\n', b'\r\n')
    for target, payload in pending.items():
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open('xb') as stream:
            stream.write(payload)
        if target.read_bytes() != payload:
            raise OSError(f'Local dependency readback failed: {target}')
    print(f'STM32CubeF1 {CUBE_REF}: verified {len(SOURCES)} files; restored {len(pending)} to {DEST}')


if __name__ == '__main__':
    main()
