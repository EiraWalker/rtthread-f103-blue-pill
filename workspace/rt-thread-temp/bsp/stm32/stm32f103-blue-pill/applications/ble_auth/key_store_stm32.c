#include "key_store.h"

#include "stm32f1xx_hal.h"

/* Linker symbols are addresses, not data stored in Flash. This backend is
 * for the independently verified 128 KiB medium-density Blue Pill only.
 * The nominal chip marking / size register is not proof of usable capacity.
 */
extern const uint8_t __bluepill_psk_start[];
extern const uint8_t __bluepill_psk_end[];

#if FLASH_PAGE_SIZE != BP_STORE_PAGE_BYTES
#error "The Blue Pill PSK store requires STM32F1 1 KiB flash pages"
#endif

bool bp_store_flash_available(void)
{
    uintptr_t start = (uintptr_t)__bluepill_psk_start;
    uintptr_t end = (uintptr_t)__bluepill_psk_end;
    if (start != UINT32_C(0x0801f000) || end != UINT32_C(0x08020000) ||
        end - start != BP_STORE_FLASH_BYTES)
        return false;
#ifdef USE_FULL_ASSERT
    /* The ST full-assert HAL uses the size register for these checks. Return
     * an error instead of entering its assert handler on a mismatched part.
     */
    if (!IS_FLASH_PROGRAM_ADDRESS(end - 2u) || !IS_FLASH_NB_PAGES(end - BP_STORE_PAGE_BYTES, 1u))
        return false;
#endif
    return true;
}

uint16_t bp_store_flash_read(unsigned offset)
{
    return *(const volatile uint16_t *)((uintptr_t)__bluepill_psk_start + offset);
}

int bp_store_flash_program(unsigned offset, uint16_t value)
{
    HAL_StatusTypeDef status, lock;
    if (!bp_store_flash_available() || offset >= BP_STORE_FLASH_BYTES || (offset & 1u) != 0 ||
        bp_store_flash_read(offset) != UINT16_MAX || value == UINT16_MAX)
        return -1;
    if (HAL_FLASH_Unlock() != HAL_OK)
        return -1;
    status = HAL_FLASH_Program(FLASH_TYPEPROGRAM_HALFWORD,
                               (uint32_t)((uintptr_t)__bluepill_psk_start + offset), value);
    lock = HAL_FLASH_Lock();
    return status == HAL_OK && lock == HAL_OK ? 0 : -1;
}

int bp_store_flash_erase(unsigned offset)
{
    FLASH_EraseInitTypeDef request = {0};
    HAL_StatusTypeDef status, lock;
    uint32_t page_error = 0;
    if (!bp_store_flash_available() || offset >= BP_STORE_FLASH_BYTES || offset % BP_STORE_PAGE_BYTES != 0)
        return -1;
    request.TypeErase = FLASH_TYPEERASE_PAGES;
    request.Banks = FLASH_BANK_1;
    request.PageAddress = (uint32_t)((uintptr_t)__bluepill_psk_start + offset);
    request.NbPages = 1;
    if (HAL_FLASH_Unlock() != HAL_OK)
        return -1;
    status = HAL_FLASHEx_Erase(&request, &page_error);
    lock = HAL_FLASH_Lock();
    return status == HAL_OK && page_error == UINT32_MAX && lock == HAL_OK ? 0 : -1;
}
