"""Scope changes to the isolated ST fallback worktree and stage pinned upstream USB files."""
from pathlib import Path
import shutil
import subprocess

local = Path(__file__).parent
worktree = local.parent / 'rt-thread-st-cdc'
bsp = worktree / 'bsp/stm32/stm32f103-blue-pill'
upstream = local / 'cubef1'
cube = upstream / 'Middlewares/ST/STM32_USB_Device_Library'
pkg = bsp / 'packages/stm32cube_legacy_usb'
assert subprocess.check_output(['git', '-C', str(upstream), 'rev-parse', 'HEAD'], text=True).strip() == '42472d601caa457b02d849c7de5f9792629ee324'
assert subprocess.check_output(['git', '-C', str(worktree), 'branch', '--show-current'], text=True).strip() == 'fallback/stm32cube-f103-cdc'
for part, names in {
    'Core/Inc': ['usbd_core.h', 'usbd_ctlreq.h', 'usbd_def.h', 'usbd_ioreq.h'],
    'Core/Src': ['usbd_core.c', 'usbd_ctlreq.c', 'usbd_ioreq.c'],
    'Class/CDC/Inc': ['usbd_cdc.h'],
    'Class/CDC/Src': ['usbd_cdc.c'],
    '.': ['Release_Notes.html'],
}.items():
    (pkg / part).mkdir(parents=True, exist_ok=True)
    for name in names:
        shutil.copyfile(cube / part / name, pkg / part / name)
(pkg / 'LICENSE-CubeF1.md').write_bytes(subprocess.check_output(['git', '-C', str(upstream), 'show', 'HEAD:LICENSE.md']))

def edits(path, pairs):
    raw = path.read_bytes()
    newline = b'\r\n' if b'\r\n' in raw else b'\n'
    data = raw.replace(b'\r\n', b'\n').decode()
    for before, after in pairs:
        assert data.count(before) == 1, (path, before)
        data = data.replace(before, after)
    path.write_bytes(data.encode().replace(b'\n', newline))

edits(bsp / 'rtconfig.h', [('#define BSP_NANO_USART1_RX_IRQ', '#define BSP_NANO_USART1_RX_IRQ\n#define BSP_NANO_ST_USB_CDC')])
edits(bsp / '.config', [('CONFIG_BSP_NANO_USART1_RX_IRQ=y', 'CONFIG_BSP_NANO_USART1_RX_IRQ=y\nCONFIG_BSP_NANO_ST_USB_CDC=y')])
edits(bsp / 'Kconfig', [('rsource "packages/Kconfig"', 'rsource "packages/Kconfig"\n\nconfig BSP_NANO_ST_USB_CDC\n    bool "STM32Cube USB CDC Nano shell console (local candidate)"\n    depends on RT_USING_NANO && RT_USING_MSH && BSP_NANO_USART1_RX_IRQ\n    default n')])
edits(bsp / 'SConstruct', [("env.PrependENVPath('PATH', rtconfig.EXEC_PATH)", "env.PrependENVPath('PATH', rtconfig.EXEC_PATH)\nif os.getenv('SOURCE_DATE_EPOCH'):\n    env['ENV']['SOURCE_DATE_EPOCH'] = os.environ['SOURCE_DATE_EPOCH']")])
edits(bsp / 'board/linker_scripts/link.lds', [('    .stack :\n    {\n        . = ALIGN(4);\n        _sstack = .;\n        . = . + _system_stack_size;\n        . = ALIGN(4);', '    .stack :\n    {\n        . = ALIGN(8);\n        _sstack = .;\n        . = . + _system_stack_size;\n        . = ALIGN(8);')])
console = bsp.parent / 'libraries/HAL_Drivers/nano/drv_console.c'
edits(console, [('#include <drv_common.h>', '#include <drv_common.h>\n#ifdef BSP_NANO_ST_USB_CDC\n#include <st_cdc_console.h>\n#endif'),
    ('void USART1_IRQHandler(void)', '#ifdef BSP_NANO_ST_USB_CDC\n/* Called with interrupts masked at the shell transport boundary. */\nvoid bluepill_st_uart_discard_rx(void)\n{\n    console_rx_read = console_rx_write;\n}\n#endif\n\nvoid USART1_IRQHandler(void)'),
    ('    __HAL_UNLOCK(&console_uart);', '#ifdef BSP_NANO_ST_USB_CDC\n    if (bluepill_st_cdc_console_output(str))\n        return;\n#endif\n\n    __HAL_UNLOCK(&console_uart);'),
    ('signed char rt_hw_console_getchar(void)\n{', 'signed char rt_hw_console_getchar(void)\n{\n#ifdef BSP_NANO_ST_USB_CDC\n    int usb = bluepill_st_cdc_console_poll();\n    if (usb != -2)\n    {\n        if (usb < 0)\n            rt_thread_mdelay(1);\n        return (signed char)usb;\n    }\n#endif')])
shell = worktree / 'components/finsh/shell.c'
edits(shell, [('int finsh_getchar(void)', '#ifdef BSP_NANO_ST_USB_CDC\n#include <st_cdc_console.h>\n#endif\n\nint finsh_getchar(void)'),
    ('        ch = (int)finsh_getchar();\n        if (ch < 0)', '''        ch = (int)finsh_getchar();
#ifdef BSP_NANO_ST_USB_CDC
        if (bluepill_st_cdc_takeover())
        {
            finsh_shell_reset_line(shell);
            shell->stat = WAIT_NORMAL;
#ifdef FINSH_USING_HISTORY
            shell->current_history = shell->history_count;
#endif
            rt_kprintf("\\n%s", FINSH_PROMPT);
            continue;
        }
#endif
        if (ch < 0)''')])
edits(bsp / 'st_usb_cdc/st_cdc_console.c', [('        rx_queue_unused_label: ;\n', ''),
    ('bool bluepill_st_cdc_takeover(void)', 'extern void bluepill_st_uart_discard_rx(void);\n\nbool bluepill_st_cdc_takeover(void)'),
    ('    bool pending = handoff;\n    handoff = false;', '    bool pending = handoff;\n    if (pending)\n        bluepill_st_uart_discard_rx();\n    handoff = false;')])
