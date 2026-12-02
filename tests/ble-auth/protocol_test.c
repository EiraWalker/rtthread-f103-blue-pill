#include "auth_protocol.h"

#include <assert.h>
#include <stdio.h>
#include <string.h>
#include <sb_hmac_sha256.h>

#include "vectors.h"

static void standards_mac(const uint8_t *key, size_t key_len, const void *msg,
                          size_t len, uint8_t tag[32])
{
    sb_hmac_sha256_state_t ctx;
    sb_hmac_sha256(&ctx, tag, key, key_len, msg, len);
    bp_auth_wipe(&ctx, sizeof(ctx));
}

static void standards(void)
{
    uint8_t key[22], salt[13], msg[11], tag[32], prk[32];
    unsigned int i;
    memset(key, 0x0b, sizeof(key));
    standards_mac(key, 20, "Hi There", 8, tag);
    assert(memcmp(tag, v_rfc_hmac, 32) == 0);
    for (i = 0; i < sizeof(salt); ++i)
        salt[i] = (uint8_t)i;
    standards_mac(salt, sizeof(salt), key, sizeof(key), prk);
    assert(memcmp(prk, v_rfc_prk, 32) == 0);
    for (i = 0; i < sizeof(msg) - 1; ++i)
        msg[i] = (uint8_t)(0xf0u + i);
    msg[sizeof(msg) - 1] = 1;
    standards_mac(prk, sizeof(prk), msg, sizeof(msg), tag);
    assert(memcmp(tag, v_rfc_okm_first_block, 32) == 0);
    puts("PASS: RFC 4231 HMAC and RFC 5869 HKDF known answers");
}

static void begin(struct bp_auth *auth)
{
    uint8_t response[BP_AUTH_CHALLENGE_SIZE];
    bp_auth_reset(auth);
    assert(auth->state == BP_UNAUTHENTICATED);
    assert(bp_auth_begin(auth, v_key, v_uid, v_nc, v_ns, response) == 0);
    assert(auth->state == BP_WAIT_CLIENT_PROOF);
    assert(sizeof(response) == sizeof(v_challenge));
    assert(memcmp(response, v_challenge, sizeof(response)) == 0);
}

static void open_session(struct bp_auth *auth)
{
    uint8_t done[32];
    begin(auth);
    assert(bp_auth_finish(auth, v_key, v_proof, done) == 0);
    assert(auth->state == BP_AUTHENTICATED);
    assert(memcmp(done, v_done, sizeof(done)) == 0);
}

static void receive(struct bp_auth *auth, const uint8_t *frame, size_t len,
                    const uint8_t *expected, size_t expected_len)
{
    const uint8_t *payload = NULL;
    size_t size = 0;
    assert(bp_auth_verify(auth, frame, len, &payload, &size) == 0);
    assert(auth->state == BP_AUTHENTICATED);
    assert(payload != NULL && size == expected_len && memcmp(payload, expected, size) == 0);
}

static void reject(struct bp_auth *auth, const uint8_t *frame, size_t len)
{
    const uint8_t *payload = v_incoming1;
    size_t size = 99;
    assert(bp_auth_verify(auth, frame, len, &payload, &size) != 0);
    assert(auth->state == BP_FAILED && payload == NULL && size == 0);
}

static void send(struct bp_auth *auth, const uint8_t *payload, size_t len,
                 const uint8_t *expected, size_t expected_len)
{
    uint8_t frame[BP_AUTH_MAX_FRAME + 1];
    memset(frame, 0xa5, sizeof(frame));
    assert(bp_auth_encode(auth, payload, len, frame) == expected_len);
    assert(memcmp(frame, expected, expected_len) == 0 && frame[expected_len] == 0xa5);
}

static void interop(void)
{
    struct bp_auth auth;
    uint8_t frame[BP_AUTH_MAX_FRAME];
    assert(BP_AUTH_MAX_PAYLOAD == 64 && BP_AUTH_MAX_FRAME == 93);
    open_session(&auth);
    assert(bp_auth_encode(&auth, v_max_payload, 0, frame) == 0);
    assert(bp_auth_encode(&auth, v_max_payload, BP_AUTH_MAX_PAYLOAD + 1, frame) == 0);
    receive(&auth, v_incoming1, sizeof(v_incoming1), (const uint8_t *)"X", 1);
    send(&auth, v_max_payload, 64, v_outgoing1, sizeof(v_outgoing1));
    receive(&auth, v_incoming2, sizeof(v_incoming2), v_max_payload, 64);
    send(&auth, (const uint8_t *)"Y", 1, v_outgoing2, sizeof(v_outgoing2));
    bp_auth_reset(&auth);
    assert(auth.state == BP_UNAUTHENTICATED);
    assert(bp_auth_encode(&auth, v_max_payload, 64, frame) == 0);
    open_session(&auth);
    receive(&auth, v_incoming1, sizeof(v_incoming1), (const uint8_t *)"X", 1);
    puts("PASS: Python-peer challenge, proof, DONE, both directions, 1/64-byte payloads, reset");
}

static void handshake_rejections(void)
{
    struct bp_auth auth;
    uint8_t wrong[32], done[32], challenge[BP_AUTH_CHALLENGE_SIZE];

    bp_auth_reset(&auth);
    assert(bp_auth_finish(&auth, v_key, v_proof, done) != 0);
    assert(auth.state == BP_FAILED);
    assert(bp_auth_begin(&auth, v_key, v_uid, v_nc, v_ns, challenge) != 0);

    begin(&auth);
    memcpy(wrong, v_key, sizeof(wrong));
    wrong[31] ^= 1;
    assert(bp_auth_finish(&auth, wrong, v_proof, done) != 0);
    assert(auth.state == BP_FAILED);
    assert(bp_auth_finish(&auth, v_key, v_proof, done) != 0);

    begin(&auth);
    assert(bp_auth_finish(&auth, wrong, v_wrong_key_proof, done) != 0);
    assert(auth.state == BP_FAILED); /* Updating both key and proof cannot swap the PSK. */

    begin(&auth);
    memcpy(wrong, v_proof, sizeof(wrong));
    wrong[0] ^= 1;
    assert(bp_auth_finish(&auth, v_key, wrong, done) != 0);
    assert(auth.state == BP_FAILED);

    begin(&auth);
    assert(bp_auth_finish(&auth, v_key, v_challenge + 28, done) != 0);
    assert(auth.state == BP_FAILED); /* Reflected server proof. */

    begin(&auth);
    assert(bp_auth_begin(&auth, v_key, v_uid, v_nc, v_ns, challenge) != 0);
    assert(auth.state == BP_FAILED);

    bp_auth_reset(&auth);
    assert(bp_auth_begin(&auth, v_key, v_uid, v_nc, v_second_ns, challenge) == 0);
    assert(bp_auth_finish(&auth, v_key, v_proof, done) != 0);
    assert(auth.state == BP_FAILED); /* Proof from an earlier transcript. */
    puts("PASS: wrong PSK, wrong proof, proof reflection/replay, invalid handshake state");
}

static void frame_rejections(void)
{
    struct bp_auth auth;
    uint8_t changed[BP_AUTH_MAX_FRAME + 1] = {0};
    size_t i;

    bp_auth_reset(&auth);
    reject(&auth, v_incoming1, sizeof(v_incoming1));
    begin(&auth);
    reject(&auth, v_incoming1, sizeof(v_incoming1));

    /* Check every byte is enforced: header, sequence, payload and full tag. */
    for (i = 0; i < sizeof(v_incoming1); ++i)
    {
        open_session(&auth);
        memcpy(changed, v_incoming1, sizeof(v_incoming1));
        changed[i] ^= 1;
        reject(&auth, changed, sizeof(v_incoming1));
    }
    for (i = 0; i < sizeof(v_incoming1); ++i)
    {
        open_session(&auth);
        reject(&auth, v_incoming1, i);
    }
    open_session(&auth);
    reject(&auth, changed, sizeof(changed));
    open_session(&auth);
    reject(&auth, v_incoming0, sizeof(v_incoming0));
    open_session(&auth);
    reject(&auth, v_incoming2, sizeof(v_incoming2)); /* Skipped seq 1. */
    open_session(&auth);
    reject(&auth, v_outgoing1, sizeof(v_outgoing1)); /* Reflected TX. */
    open_session(&auth);
    reject(&auth, v_incoming_wrong_dir_key, sizeof(v_incoming_wrong_dir_key));
    open_session(&auth);
    reject(&auth, (const uint8_t *)"status\r", 7); /* No plaintext bypass. */
    open_session(&auth);
    receive(&auth, v_incoming1, sizeof(v_incoming1), (const uint8_t *)"X", 1);
    reject(&auth, v_incoming1, sizeof(v_incoming1)); /* Duplicate seq 1. */
    assert(bp_auth_encode(&auth, v_max_payload, 64, changed) == 0);
    puts("PASS: bad tags/lengths/header/sequence, wrong direction, pre-auth/plaintext rejection");
}

static void overflow(void)
{
    struct bp_auth auth;
    uint8_t frame[BP_AUTH_MAX_FRAME];
    /* Seed only the counter under test; reaching 2^64 over the API is not practical. */
    open_session(&auth);
    auth.rx_sequence = UINT64_MAX - 1;
    receive(&auth, v_incoming_final, sizeof(v_incoming_final), (const uint8_t *)"X", 1);
    reject(&auth, v_incoming0, sizeof(v_incoming0));
    open_session(&auth);
    auth.tx_sequence = UINT64_MAX - 1;
    send(&auth, (const uint8_t *)"Y", 1, v_outgoing_final, sizeof(v_outgoing_final));
    assert(bp_auth_encode(&auth, (const uint8_t *)"Y", 1, frame) == 0);
    assert(auth.state == BP_FAILED);
    puts("PASS: final uint64 sequence accepted once; overflow fails closed in either direction");
}

int main(void)
{
    standards();
    interop();
    handshake_rejections();
    frame_rejections();
    overflow();
    return 0;
}
