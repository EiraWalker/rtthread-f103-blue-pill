/*
 * Copyright (c) 2026, Blue Pill contributors
 * SPDX-License-Identifier: Apache-2.0
 * Change Logs:
 * Date           Author       Notes
 * 2026-12-03     Hermes Agent Durable BLE key store interface
 */
#ifndef BLUE_PILL_BLE_AUTH_KEY_STORE_H
#define BLUE_PILL_BLE_AUTH_KEY_STORE_H

#include <stdbool.h>
#include <stdint.h>

#define BP_STORE_KEY_BYTES 32u

/* All calls, including local management, must be serialized in thread context.
 * Boot once before use. A blank store boots for provisioning only. A flash or
 * integrity error disables access until storage is revalidated at boot.
 * Initial provisioning is disabled; rotation preserves the enable bit. Erasure
 * disables authentication but preserves the counter. A committed mutation can
 * take effect across a reset even if its caller did not receive success.
 * Status queries return false when the store is unavailable. A failed get does
 * not modify either output. Never log or print a returned key.
 */
int bp_store_boot(void);
int bp_store_set_key(const uint8_t key[32]);
int bp_store_erase_key(void);
int bp_store_set_enabled(bool enabled);
bool bp_store_configured(void);
bool bp_store_enabled(void);
int bp_store_get(uint8_t key[32], uint64_t *boot);

/* Private platform seam. Offsets are from the start of the reserved region.
 * Read is memory mapped and is called only after validating flash geometry.
 * Program one previously erased halfword; erase exactly one whole 1 KiB page.
 * A failed operation may have modified its addressed halfword or page.
 */
#define BP_STORE_PAGE_BYTES 1024u
#define BP_STORE_PAGE_COUNT 4u
#define BP_STORE_FLASH_BYTES (BP_STORE_PAGE_BYTES * BP_STORE_PAGE_COUNT)

bool bp_store_flash_available(void);
uint16_t bp_store_flash_read(unsigned offset);
int bp_store_flash_program(unsigned offset, uint16_t value);
int bp_store_flash_erase(unsigned offset);

#endif
