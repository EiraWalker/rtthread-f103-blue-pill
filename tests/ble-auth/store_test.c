#include "key_store.h"

#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

static uint16_t flash[BP_STORE_FLASH_BYTES / 2];

bool bp_store_flash_available(void) { return true; }
uint16_t bp_store_flash_read(unsigned offset)
{
    assert(offset < sizeof flash && offset % 2 == 0);
    return flash[offset / 2];
}
int bp_store_flash_program(unsigned offset, uint16_t value)
{
    assert(bp_store_flash_read(offset) == UINT16_MAX);
    flash[offset / 2] &= value;
    return 0;
}
int bp_store_flash_erase(unsigned offset)
{
    assert(offset < sizeof flash && offset % BP_STORE_PAGE_BYTES == 0);
    memset(flash + offset / 2, 0xff, BP_STORE_PAGE_BYTES);
    return 0;
}

static void test_lifecycle(void)
{
    uint8_t key[BP_STORE_KEY_BYTES], got[BP_STORE_KEY_BYTES];
    uint64_t count, prior;

    memset(flash, 0xff, sizeof flash);
    memset(key, 0xa5, sizeof key);
    assert(bp_store_boot() == 0);
    assert(!bp_store_configured() && !bp_store_enabled());
    assert(bp_store_get(got, &count) != 0);
    assert(bp_store_set_enabled(true) != 0);
    assert(bp_store_set_key(key) == 0);
    assert(bp_store_configured() && !bp_store_enabled());
    assert(bp_store_get(got, &count) != 0);
    assert(bp_store_set_enabled(true) == 0);
    assert(bp_store_get(got, &prior) == 0 && prior > 0);
    assert(memcmp(got, key, sizeof key) == 0);
    assert(bp_store_boot() == 0);
    assert(bp_store_get(got, &count) == 0 && count > prior);
    prior = count;
    assert(bp_store_erase_key() == 0);
    assert(bp_store_boot() == 0);
    assert(!bp_store_configured() && !bp_store_enabled());
    assert(bp_store_set_key(key) == 0);
    assert(bp_store_set_enabled(true) == 0);
    assert(bp_store_get(got, &count) == 0 && count > prior);
}

int main(void)
{
    test_lifecycle();
    puts("store lifecycle passed");
    return 0;
}
