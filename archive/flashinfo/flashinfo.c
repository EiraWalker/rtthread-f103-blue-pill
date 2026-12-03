/* SPDX-License-Identifier: Apache-2.0 */

#include <rtthread.h>
#include <finsh.h>
#include <stm32f1xx.h>

static int flashinfo(int argc, char **argv)
{
    const uint16_t size_kib = *(volatile const uint16_t *)FLASHSIZE_BASE;
    uint32_t end;
    (void)argc;
    (void)argv;

    if (size_kib == 0U || size_kib == UINT16_MAX)
    {
        rt_kprintf("flashinfo: invalid flash size register (0x%04X)\n", (unsigned int)size_kib);
        return -RT_ERROR;
    }

    end = FLASH_BASE + (uint32_t)size_kib * 1024U - 1U;
    rt_kprintf("Flash total: %u KiB\n", (unsigned int)size_kib);
    rt_kprintf("Flash base:  0x%08X\n", (unsigned int)FLASH_BASE);
    rt_kprintf("Flash end:   0x%08X\n", (unsigned int)end);
    return RT_EOK;
}
MSH_CMD_EXPORT(flashinfo, Show flash information);
