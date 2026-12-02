/*
 * Copyright (c) 2026, Blue Pill contributors
 * SPDX-License-Identifier: Apache-2.0
 * Change Logs:
 * Date           Author       Notes
 * 2026-12-03     Hermes Agent Authenticated BLE console transport
 */
#ifndef BP_SECURE_TRANSPORT_H
#define BP_SECURE_TRANSPORT_H
#include <stdbool.h>
#include <stdint.h>

#include "auth_protocol.h"

/* The console uses these without blocking, including with IRQs masked. */
uint32_t bp_secure_generation(void); /* zero means no authenticated route */
int bp_secure_read(void);
void bp_secure_revoke(void);

/* Thread context only. */
void bp_secure_write_shell(uint32_t generation, const char *text);
int bp_secure_set_key(const uint8_t key[BP_AUTH_KEY_SIZE]);
int bp_secure_erase_key(void);
int bp_secure_set_enabled(bool enabled);
void bp_secure_local_input(bool active);
void bp_secure_status(bool *configured, bool *enabled, const char **auth_state);
#endif
