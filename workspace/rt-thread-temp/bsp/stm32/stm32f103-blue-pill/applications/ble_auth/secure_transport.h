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
void bp_secure_revoke(uint32_t generation); /* zero: trusted local request */

/* Single Shell producer; may block for space, but never sends to UART. */
void bp_secure_write_shell(uint32_t generation, const char *text);
/* Wait for both the raw queue and the admitted UART frame, not a peer ACK. */
bool bp_secure_flush(uint32_t generation, int32_t timeout_ms);
/* Close and request radio disconnect for the admitted epoch. Zero owner
 * is only for a trusted local caller. timeout_ms bounds the remote reply. */
int bp_secure_close(uint32_t generation, const char *text, int32_t timeout_ms);
/* Thread context only. */
int bp_secure_set_key(const uint8_t key[BP_AUTH_KEY_SIZE]);
int bp_secure_erase_key(void);
int bp_secure_set_enabled(bool enabled);
void bp_secure_local_input(bool active);
void bp_secure_status(bool *configured, bool *enabled, const char **auth_state);
#endif
