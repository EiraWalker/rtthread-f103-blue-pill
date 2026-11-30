"""Apply local console integration and generate its Kconfig output."""
import os
import re
import sys
from pathlib import Path

bsp = Path.cwd()
root = bsp.parents[2]
uart = bsp.parent / 'libraries/HAL_Drivers/nano/drv_console.c'
source = uart.read_text()
start = source.index('void rt_hw_console_output(const char *str)')
end = source.index('#else\n    rt_size_t', start)
source = source[:start] + r'''#ifdef BSP_NANO_USB_CDC
static bool uart_console_write_byte(uint8_t byte)
{
    /* Also bounded before the scheduler or HAL tick has started. */
    for (unsigned int polls = 0; polls < 32768; polls++)
    {
        if (console_uart.Instance->SR & USART_SR_TXE)
        {
            console_uart.Instance->DR = byte;
            return true;
        }
    }
    return false;
}
#endif

void rt_hw_console_output(const char *str)
{
#ifdef BSP_NANO_USB_CDC
    if (bluepill_usb_cdc_output(str))
    {
        return;
    }
    for (; *str; str++)
    {
        if ((*str == '\n' && !uart_console_write_byte('\r')) ||
            !uart_console_write_byte((uint8_t)*str))
        {
            return;
        }
    }
''' + source[end:]
uart.write_text(source, newline='\n')

os.environ['RTT_DIR'] = root.as_posix()
sys.path.insert(0, str(root / 'tools'))
from kconfiglib import Kconfig
from env_utility import mk_rtconfig

cfg = Kconfig('Kconfig')
cfg.load_config('.config')
cfg.syms['BSP_NANO_USB_CDC'].set_value(2)
assert cfg.syms['BSP_NANO_USB_CDC'].tri_value == 2
cfg.write_config('.config')
mk_rtconfig('.config')
assert re.search(r'^#define BSP_NANO_USB_CDC$', Path('rtconfig.h').read_text(), re.M)
