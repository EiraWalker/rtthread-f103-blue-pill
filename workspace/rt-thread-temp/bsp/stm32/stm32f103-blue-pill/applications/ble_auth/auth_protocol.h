/*
 * Copyright (c) 2026, Blue Pill BLE project contributors
 *
 * SPDX-License-Identifier: Apache-2.0
 *
 * Change Logs:
 * Date           Author                     Notes
 * 2026-12-03     Blue Pill BLE contributors Document the BPM1 codec interface.
 */

#ifndef BP_AUTH_PROTOCOL_H
#define BP_AUTH_PROTOCOL_H

#include <stddef.h>
#include <stdint.h>

#define BP_AUTH_MAGIC          0xB7u
#define BP_AUTH_VERSION        0x01u
#define BP_AUTH_HEADER_SIZE    5u
#define BP_AUTH_KEY_SIZE       32u
#define BP_AUTH_UID_SIZE       12u
#define BP_AUTH_NONCE_SIZE     16u
#define BP_AUTH_PROOF_SIZE     32u
#define BP_AUTH_CHALLENGE_SIZE (BP_AUTH_UID_SIZE + BP_AUTH_NONCE_SIZE + BP_AUTH_PROOF_SIZE)
#define BP_AUTH_TAG_SIZE       16u
#define BP_AUTH_SEQUENCE_SIZE  8u
#define BP_AUTH_MAX_PAYLOAD    64u
#define BP_AUTH_MAX_FRAME      (BP_AUTH_HEADER_SIZE + BP_AUTH_SEQUENCE_SIZE + BP_AUTH_MAX_PAYLOAD + BP_AUTH_TAG_SIZE)

#define BP_AUTH_TYPE_HELLO     0x01u
#define BP_AUTH_TYPE_CHALLENGE 0x02u
#define BP_AUTH_TYPE_PROOF     0x03u
#define BP_AUTH_TYPE_DONE      0x04u
#define BP_AUTH_TYPE_DATA_C2S  0x10u
#define BP_AUTH_TYPE_DATA_S2C  0x11u

enum bp_auth_state
{
    BP_UNAUTHENTICATED = 0,
    BP_WAIT_CLIENT_PROOF,
    BP_AUTHENTICATED,
    BP_FAILED
};

/* One context per session; serialize calls. Only state is public to callers. */
struct bp_auth
{
    enum bp_auth_state state;
    uint8_t transcript[5u + BP_AUTH_UID_SIZE + 2u * BP_AUTH_NONCE_SIZE];
    uint8_t expected_proof[BP_AUTH_PROOF_SIZE];
    uint8_t c2s_key[BP_AUTH_KEY_SIZE];
    uint8_t s2c_key[BP_AUTH_KEY_SIZE];
    uint64_t rx_sequence;
    uint64_t tx_sequence;
};

void bp_auth_wipe(void *data, size_t len);
/* Reset before starting a new session and on teardown to erase session keys. */
void bp_auth_reset(struct bp_auth *auth);
/* Handshake outputs are bodies only. The caller supplies a fresh server nonce
 * and a high-entropy PSK; input/output buffers must not overlap. */
int bp_auth_begin(struct bp_auth *auth, const uint8_t key[BP_AUTH_KEY_SIZE],
                  const uint8_t uid[BP_AUTH_UID_SIZE],
                  const uint8_t nc[BP_AUTH_NONCE_SIZE],
                  const uint8_t ns[BP_AUTH_NONCE_SIZE],
                  uint8_t response[BP_AUTH_CHALLENGE_SIZE]);
int bp_auth_finish(struct bp_auth *auth, const uint8_t key[BP_AUTH_KEY_SIZE],
                   const uint8_t proof[BP_AUTH_PROOF_SIZE],
                   uint8_t done[BP_AUTH_PROOF_SIZE]);

/* 0 on success; otherwise no payload is returned and the session fails closed.
 * The successful payload view aliases frame, which the caller must keep valid.
 * These frames provide integrity/authentication, not confidentiality. */
int bp_auth_verify(struct bp_auth *auth, const uint8_t *frame, size_t frame_len,
                   const uint8_t **payload, size_t *payload_len);
/* frame must hold BP_AUTH_MAX_FRAME bytes and not overlap payload. Returns the
 * wire length, or 0. Invalid local arguments do not consume a sequence. */
size_t bp_auth_encode(struct bp_auth *auth, const uint8_t *payload,
                      size_t payload_len, uint8_t *frame);

#endif
