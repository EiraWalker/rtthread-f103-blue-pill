#include "auth_protocol.h"

#include <string.h>
#include <sb_hmac_sha256.h>
#include <tinycrypt/utils.h>

enum
{
    UID_OFFSET = 5,
    NONCE_OFFSET = UID_OFFSET + BP_AUTH_UID_SIZE,

    DATA_OVERHEAD = BP_AUTH_SEQUENCE_SIZE + BP_AUTH_TAG_SIZE,
    PAYLOAD_OFFSET = BP_AUTH_HEADER_SIZE + BP_AUTH_SEQUENCE_SIZE
};

static const uint8_t transcript_prefix[] = {'B', 'P', 'M', '1', BP_AUTH_VERSION};

#if BP_AUTH_KEY_SIZE != SB_SHA256_SIZE || BP_AUTH_PROOF_SIZE != SB_SHA256_SIZE || \
    2u * BP_AUTH_NONCE_SIZE != SB_SHA256_SIZE
#error "BPM1 requires SHA-256-sized keys, handshake proofs, and HKDF salt"
#endif
static const uint8_t hkdf_c2s[] = {'c', '2', 's', 1};
static const uint8_t hkdf_s2c[] = {'s', '2', 'c', 1};

void bp_auth_wipe(void *data, size_t len)
{
    volatile uint8_t *p = data;
    while (len != 0u)
    {
        *p++ = 0u;
        --len;
    }
}

void bp_auth_reset(struct bp_auth *auth)
{
    if (auth != NULL)
    {
        bp_auth_wipe(auth, sizeof(*auth));
        auth->state = BP_UNAUTHENTICATED;
    }
}

static int fail(struct bp_auth *auth)
{
    if (auth != NULL)
    {
        bp_auth_reset(auth);
        auth->state = BP_FAILED;
    }
    return -1;
}

/* All inputs here are bounded, and the key length is always public and fixed. */
static void mac(const uint8_t key[BP_AUTH_KEY_SIZE],
                const void *first, size_t first_len,
                const void *second, size_t second_len,
                uint8_t digest[SB_SHA256_SIZE])
{
    sb_hmac_sha256_state_t ctx;
    sb_hmac_sha256_init(&ctx, key, BP_AUTH_KEY_SIZE);
    sb_hmac_sha256_update(&ctx, first, first_len);
    if (second_len != 0u)
        sb_hmac_sha256_update(&ctx, second, second_len);
    sb_hmac_sha256_finish(&ctx, digest);
    bp_auth_wipe(&ctx, sizeof(ctx));
}

int bp_auth_begin(struct bp_auth *auth, const uint8_t key[BP_AUTH_KEY_SIZE],
                  const uint8_t uid[BP_AUTH_UID_SIZE],
                  const uint8_t nc[BP_AUTH_NONCE_SIZE],
                  const uint8_t ns[BP_AUTH_NONCE_SIZE],
                  uint8_t response[BP_AUTH_CHALLENGE_SIZE])
{
    if (auth == NULL || auth->state != BP_UNAUTHENTICATED || key == NULL ||
        uid == NULL || nc == NULL || ns == NULL || response == NULL)
        return fail(auth);

    memcpy(auth->transcript, transcript_prefix, sizeof(transcript_prefix));
    memcpy(auth->transcript + UID_OFFSET, uid, BP_AUTH_UID_SIZE);
    memcpy(auth->transcript + NONCE_OFFSET, nc, BP_AUTH_NONCE_SIZE);
    memcpy(auth->transcript + NONCE_OFFSET + BP_AUTH_NONCE_SIZE, ns, BP_AUTH_NONCE_SIZE);

    mac(key, "client", sizeof("client") - 1u, auth->transcript,
        sizeof(auth->transcript), auth->expected_proof);
    mac(key, "server", sizeof("server") - 1u, auth->transcript,
        sizeof(auth->transcript), response + BP_AUTH_UID_SIZE + BP_AUTH_NONCE_SIZE);
    memcpy(response, uid, BP_AUTH_UID_SIZE);
    memcpy(response + BP_AUTH_UID_SIZE, ns, BP_AUTH_NONCE_SIZE);
    auth->state = BP_WAIT_CLIENT_PROOF;
    return 0;
}

static void derive_keys(struct bp_auth *auth, const uint8_t key[BP_AUTH_KEY_SIZE])
{
    uint8_t prk[SB_SHA256_SIZE];
    /* RFC 5869 Extract and one Expand block per direction; 0x01 is the block index. */
    mac(auth->transcript + NONCE_OFFSET, key, BP_AUTH_KEY_SIZE, NULL, 0u, prk);
    mac(prk, auth->transcript, sizeof(auth->transcript), hkdf_c2s, sizeof(hkdf_c2s), auth->c2s_key);
    mac(prk, auth->transcript, sizeof(auth->transcript), hkdf_s2c, sizeof(hkdf_s2c), auth->s2c_key);
    bp_auth_wipe(prk, sizeof(prk));
}

int bp_auth_finish(struct bp_auth *auth, const uint8_t key[BP_AUTH_KEY_SIZE],
                   const uint8_t proof[BP_AUTH_PROOF_SIZE],
                   uint8_t done[BP_AUTH_PROOF_SIZE])
{
    uint8_t calculated[SB_SHA256_SIZE];
    int mismatch;

    if (auth == NULL || auth->state != BP_WAIT_CLIENT_PROOF || key == NULL ||
        proof == NULL || done == NULL)
        return fail(auth);

    mac(key, "client", sizeof("client") - 1u, auth->transcript,
        sizeof(auth->transcript), calculated);
    /* Reject both wrong proofs and a PSK change during this handshake. */
    mismatch = _compare(auth->expected_proof, calculated, BP_AUTH_PROOF_SIZE) |
               _compare(proof, calculated, BP_AUTH_PROOF_SIZE);
    bp_auth_wipe(calculated, sizeof(calculated));
    if (mismatch != 0)
    {
        bp_auth_wipe(done, BP_AUTH_PROOF_SIZE);
        return fail(auth);
    }

    derive_keys(auth, key);
    mac(auth->s2c_key, "finished", sizeof("finished") - 1u,
        auth->transcript, sizeof(auth->transcript), done);
    bp_auth_wipe(auth->expected_proof, sizeof(auth->expected_proof));
    bp_auth_wipe(auth->transcript, sizeof(auth->transcript));
    auth->rx_sequence = 0u;
    auth->tx_sequence = 0u;
    auth->state = BP_AUTHENTICATED;
    return 0;
}

static uint64_t read_sequence(const uint8_t field[BP_AUTH_SEQUENCE_SIZE])
{
    uint64_t sequence = 0u;
    size_t i;
    for (i = 0; i < BP_AUTH_SEQUENCE_SIZE; ++i)
        sequence = (sequence << 8) | field[i];
    return sequence;
}

static void write_sequence(uint8_t field[BP_AUTH_SEQUENCE_SIZE], uint64_t sequence)
{
    size_t i;
    for (i = BP_AUTH_SEQUENCE_SIZE; i != 0u; --i)
    {
        field[i - 1u] = (uint8_t)sequence;
        sequence >>= 8;
    }
}

int bp_auth_verify(struct bp_auth *auth, const uint8_t *frame, size_t frame_len,
                   const uint8_t **payload, size_t *payload_len)
{
    uint8_t digest[SB_SHA256_SIZE];
    size_t body_len, tag_offset;
    uint64_t sequence;
    int mismatch;

    if (payload != NULL)
        *payload = NULL;
    if (payload_len != NULL)
        *payload_len = 0u;
    if (auth == NULL || auth->state != BP_AUTHENTICATED || frame == NULL ||
        payload == NULL || payload_len == NULL ||
        frame_len < BP_AUTH_HEADER_SIZE + DATA_OVERHEAD + 1u || frame_len > BP_AUTH_MAX_FRAME ||
        frame[0] != BP_AUTH_MAGIC || frame[1] != BP_AUTH_VERSION ||
        frame[2] != BP_AUTH_TYPE_DATA_C2S)
        return fail(auth);

    body_len = ((size_t)frame[3] << 8) | frame[4];
    sequence = read_sequence(frame + BP_AUTH_HEADER_SIZE);
    if (body_len != frame_len - BP_AUTH_HEADER_SIZE || auth->rx_sequence == UINT64_MAX ||
        sequence != auth->rx_sequence + 1u)
        return fail(auth);

    tag_offset = frame_len - BP_AUTH_TAG_SIZE;
    mac(auth->c2s_key, frame, tag_offset, NULL, 0u, digest);
    mismatch = _compare(digest, frame + tag_offset, BP_AUTH_TAG_SIZE);
    bp_auth_wipe(digest, sizeof(digest));
    if (mismatch != 0)
        return fail(auth);

    auth->rx_sequence = sequence;
    *payload = frame + PAYLOAD_OFFSET;
    *payload_len = body_len - DATA_OVERHEAD;
    return 0;
}

size_t bp_auth_encode(struct bp_auth *auth, const uint8_t *payload,
                      size_t payload_len, uint8_t *frame)
{
    uint8_t digest[SB_SHA256_SIZE];
    size_t body_len, tag_offset;
    uint64_t sequence;

    if (auth == NULL || auth->state != BP_AUTHENTICATED || payload == NULL ||
        frame == NULL || payload_len == 0u || payload_len > BP_AUTH_MAX_PAYLOAD)
        return 0u;
    if (auth->tx_sequence == UINT64_MAX)
    {
        (void)fail(auth);
        return 0u;
    }

    sequence = auth->tx_sequence + 1u;
    body_len = DATA_OVERHEAD + payload_len;
    tag_offset = PAYLOAD_OFFSET + payload_len;
    frame[0] = BP_AUTH_MAGIC;
    frame[1] = BP_AUTH_VERSION;
    frame[2] = BP_AUTH_TYPE_DATA_S2C;
    frame[3] = (uint8_t)(body_len >> 8);
    frame[4] = (uint8_t)body_len;
    write_sequence(frame + BP_AUTH_HEADER_SIZE, sequence);
    memcpy(frame + PAYLOAD_OFFSET, payload, payload_len);
    mac(auth->s2c_key, frame, tag_offset, NULL, 0u, digest);
    memcpy(frame + tag_offset, digest, BP_AUTH_TAG_SIZE);
    bp_auth_wipe(digest, sizeof(digest));

    auth->tx_sequence = sequence;
    return BP_AUTH_HEADER_SIZE + body_len;
}
