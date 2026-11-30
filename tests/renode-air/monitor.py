# Renode Monitor helpers: only the emulated USART1 is touched.
from System import Byte
from time import sleep


def mc_air_send(command):
    """Send one MSH line through the board UART, with per-byte pacing."""
    if any(ord(c) < 32 or ord(c) > 126 for c in command):
        raise ValueError('Use printable ASCII for an MSH line.')
    uart = monitor.Machine['sysbus.usart1']
    for char in command + '\r':
        uart.WriteChar(Byte(ord(char)))
        # The BSP polls the console. Do not paste a burst of UART bytes.
        sleep(0.025)


def mc_air_stop():
    """Send Ctrl+C as one real USART1 byte, not a host interrupt."""
    monitor.Machine['sysbus.usart1'].WriteChar(Byte(3))
