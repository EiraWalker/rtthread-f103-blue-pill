"""Apply small review fixes to the candidate worktree once."""
from pathlib import Path

root = Path(__file__).resolve().parent / 'rt-thread-usb-cdc-candidate'
usb = root/'bsp/stm32/stm32f103-blue-pill/usb_cdc'

def replace(p, old, new):
    s = p.read_text()
    assert s.count(old) == 1, (p, old)
    p.write_text(s.replace(old, new), newline='\n')

s = root/'components/finsh/shell.c'
replace(s, '#include "msh.h"\n', '#include "msh.h"\n\n#ifdef BSP_NANO_USB_CDC\n#include <usb_cdc_console.h>\n#endif\n')
replace(s, '        ch = (int)finsh_getchar();\n        if (ch < 0)', r'''        ch = (int)finsh_getchar();
#ifdef BSP_NANO_USB_CDC
        if (bluepill_usb_cdc_takeover())
        {
            finsh_shell_reset_line(shell);
            shell->stat = WAIT_NORMAL;
#ifdef FINSH_USING_HISTORY
            shell->current_history = shell->history_count;
#endif
            rt_kprintf("\n%s", FINSH_PROMPT);
            continue;
        }
#endif
        if (ch < 0)''')

p = usb/'usb_cdc_console.c'
replace(p, 'usb_tx_buf[1024]', 'usb_tx_buf[2048]')
replace(p, 'static bool usb_active;', '''static bool usb_active;
static bool handoff_pending;
static bool tx_dropped;''')
replace(p, '        usb_active = active;', '''        bluepill_uart_console_discard_rx();
        tx_dropped = false;
        usb_active = active;
        handoff_pending = true;''')
replace(p, '''    bool active = usb_active;
    *ch = active && tu_fifo_read(&usb_rx, &byte) ? byte : -1;
    rt_hw_interrupt_enable(level);
    return active;
}''', '''    bool active = usb_active || handoff_pending;
    *ch = usb_active && !handoff_pending && tu_fifo_read(&usb_rx, &byte) ? byte : -1;
    rt_hw_interrupt_enable(level);
    return active;
}

bool bluepill_usb_cdc_takeover(void)
{
    rt_base_t level = rt_hw_interrupt_disable();
    bool pending = handoff_pending;
    handoff_pending = false;
    rt_hw_interrupt_enable(level);
    return pending;
}''')
replace(p, r'''        if (!usb_active || tu_fifo_remaining(&usb_tx) < (byte == '\n' ? 2 : 1))
        {
            rt_hw_interrupt_enable(level);
            break;
        }''', r'''        if (!usb_active || handoff_pending)
        {
            rt_hw_interrupt_enable(level);
            break;
        }
        if (tx_dropped || tu_fifo_remaining(&usb_tx) < (byte == '\n' ? 2 : 1))
        {
            tx_dropped = true;
            rt_hw_interrupt_enable(level);
            break;
        }''')
replace(p, '    }\n    tud_cdc_write_flush();\n}', r'''    }
    else
    {
        static const char notice[] = "\r\n[USB output truncated]\r\n";
        if (tud_cdc_write_available() >= sizeof(notice) - 1)
        {
            level = rt_hw_interrupt_disable();
            bool send_notice = tx_dropped;
            tx_dropped = false;
            rt_hw_interrupt_enable(level);
            if (send_notice)
            {
                tud_cdc_write(notice, sizeof(notice) - 1);
            }
        }
    }
    tud_cdc_write_flush();
}''')

for name in ('tusb_config.h', 'usb_cdc_console.h', 'usb_descriptors.c', 'usb_cdc_console.c'):
    replace(usb/name, '/* SPDX-License-Identifier: Apache-2.0 */', '''/*
 * Copyright (c) 2026, Blue Pill USB CDC contributors
 * SPDX-License-Identifier: Apache-2.0
 *
 * Change Logs:
 * Date           Author       Notes
 * 2026-11-28     Hermes Agent Blue Pill Nano USB CDC integration
 */''')
