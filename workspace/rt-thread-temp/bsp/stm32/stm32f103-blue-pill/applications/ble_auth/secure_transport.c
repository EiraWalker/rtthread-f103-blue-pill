/* SPDX-License-Identifier: Apache-2.0 */
#include <rtthread.h>
#include <rthw.h>
#include <board.h>
#include <st_cdc_console.h>
#include "dx32_ble.h"
#include "auth_protocol.h"
#include "key_store.h"
#include "secure_transport.h"

#define HANDSHAKE_MS 5000
#define FRAME_MS 2000
#define SESSION_IDLE_MS 300000
#define RX_CAPACITY 128

static struct bp_auth auth;
static struct rt_mutex guard;
static struct rt_thread worker;
static _Alignas(RT_ALIGN_SIZE) rt_uint8_t worker_stack[1792];
static uint8_t incoming[BP_AUTH_MAX_FRAME], uid[BP_AUTH_UID_SIZE], rx[RX_CAPACITY];
static unsigned int used, rx_head, rx_count, failures;
static uint64_t serial;
static rt_tick_t last_auth, frame_start, failed_at;
static rt_uint32_t epoch;
static volatile rt_uint32_t revoked_epoch;
static volatile uint32_t generation;
static bool connected, hold_until_reconnect;
static volatile bool ready, published, revoke_requested, local_input;

static void discard_wire(void)
{
    rt_base_t flags = rt_hw_interrupt_disable();
    bluepill_dx32_discard_rx();
    rt_hw_interrupt_enable(flags);
}

/* Caller masks IRQs from this check through any use of the RX queue. */
static bool secure_live_locked(void)
{
    rt_uint32_t current;
    return published && !local_input && !bluepill_dx32_rx_full() &&
           bluepill_dx32_link(&current) && current == epoch;
}

uint32_t bp_secure_generation(void)
{
    rt_base_t flags = rt_hw_interrupt_disable();
    uint32_t value = secure_live_locked() ? generation : 0;
    rt_hw_interrupt_enable(flags);
    return value;
}

int bp_secure_read(void)
{
    rt_base_t flags = rt_hw_interrupt_disable();
    int byte = -1;
    if (secure_live_locked() && rx_count)
    {
        byte = rx[rx_head];
        rx_head = (rx_head + 1) % RX_CAPACITY;
        --rx_count;
    }
    rt_hw_interrupt_enable(flags);
    return byte;
}

void bp_secure_revoke(void)
{
    rt_base_t flags = rt_hw_interrupt_disable();
    rt_uint32_t current;
    published = false;
    if (bluepill_dx32_link(&current))
    {
        revoked_epoch = current;
        revoke_requested = true;
    }
    rt_hw_interrupt_enable(flags);
}

static void clear_session(void)
{
    rt_base_t flags = rt_hw_interrupt_disable();
    published = false;
    rx_count = rx_head = 0;
    rt_hw_interrupt_enable(flags);
    bp_auth_reset(&auth);
    bp_auth_wipe(rx, sizeof(rx));
    bp_auth_wipe(incoming, sizeof(incoming));
    used = 0;
}

static void reject(void)
{
    clear_session();
    auth.state = BP_FAILED;
    failed_at = rt_tick_get();
    if (failures < 5)
        ++failures;
    discard_wire();
}

static bool elapsed(rt_tick_t now, rt_tick_t start, rt_int32_t ms)
{
    return (rt_tick_t)(now - start) >= rt_tick_from_millisecond(ms);
}

static void u64be(uint8_t *p, uint64_t n)
{
    for (int i = 7; i >= 0; --i)
    {
        p[i] = (uint8_t)n;
        n >>= 8;
    }
}

static bool enqueue(const uint8_t *p, size_t n)
{
    rt_base_t flags = rt_hw_interrupt_disable();
    bool ok = secure_live_locked() && n <= RX_CAPACITY - rx_count;
    if (ok)
    {
        for (size_t i = 0; i < n; ++i)
            rx[(rx_head + rx_count + i) % RX_CAPACITY] = p[i];
        rx_count += n;
    }
    rt_hw_interrupt_enable(flags);
    return ok;
}

static bool write_wire_frame(const uint8_t *frame, size_t size)
{
    rt_err_t result = bluepill_dx32_write_frame(frame, size, epoch);

    /* A full RX FIFO revokes the session without truncating an outgoing
     * record on the live link. A physical TX failure requires a new link. */
    if (result == -RT_EIO)
        hold_until_reconnect = true;
    return result == RT_EOK;
}

static bool handshake(uint8_t type, const uint8_t *body)
{
    uint8_t key[BP_AUTH_KEY_SIZE];
    uint8_t output[BP_AUTH_HEADER_SIZE + BP_AUTH_CHALLENGE_SIZE] = {BP_AUTH_MAGIC, BP_AUTH_VERSION};
    uint8_t ns[BP_AUTH_NONCE_SIZE];
    uint64_t boot;
    unsigned int body_len = 0;
    bool ok = false;

    _Static_assert(sizeof(ns) == sizeof(boot) + sizeof(serial), "protocol nonce holds two counters");
    if (bp_store_get(key, &boot) == 0)
    {
        if (type == BP_AUTH_TYPE_HELLO && serial != UINT64_MAX)
        {
            u64be(ns, boot);
            u64be(ns + sizeof(boot), ++serial);
            output[2] = BP_AUTH_TYPE_CHALLENGE;
            body_len = BP_AUTH_CHALLENGE_SIZE;
            ok = bp_auth_begin(&auth, key, uid, body, ns, output + BP_AUTH_HEADER_SIZE) == 0;
        }
        else if (type == BP_AUTH_TYPE_PROOF)
        {
            output[2] = BP_AUTH_TYPE_DONE;
            body_len = BP_AUTH_PROOF_SIZE;
            ok = bp_auth_finish(&auth, key, body, output + BP_AUTH_HEADER_SIZE) == 0;
        }
    }
    bp_auth_wipe(key, sizeof(key));
    bp_auth_wipe(ns, sizeof(ns));
    output[3] = (uint8_t)(body_len >> 8);
    output[4] = (uint8_t)body_len;
    if (!ok || !write_wire_frame(output, BP_AUTH_HEADER_SIZE + body_len))
        return false;
    last_auth = rt_tick_get();
    if (type == BP_AUTH_TYPE_PROOF)
    {
        rt_base_t flags = rt_hw_interrupt_disable();
        rt_uint32_t current;
        ok = generation != UINT32_MAX && !revoke_requested && !local_input &&
             !bluepill_dx32_rx_full() && bluepill_dx32_link(&current) && current == epoch;
        if (ok)
        {
            ++generation;
            published = true;
        }
        rt_hw_interrupt_enable(flags);
        if (ok)
            failures = 0;
    }
    return ok;
}

static bool valid_header(uint8_t type, unsigned int size)
{
    const unsigned int data_overhead = BP_AUTH_SEQUENCE_SIZE + BP_AUTH_TAG_SIZE;

    return (auth.state == BP_UNAUTHENTICATED && type == BP_AUTH_TYPE_HELLO && size == BP_AUTH_NONCE_SIZE) ||
           (auth.state == BP_WAIT_CLIENT_PROOF && type == BP_AUTH_TYPE_PROOF && size == BP_AUTH_PROOF_SIZE) ||
           (auth.state == BP_AUTHENTICATED && type == BP_AUTH_TYPE_DATA_C2S &&
            size > data_overhead && size <= data_overhead + BP_AUTH_MAX_PAYLOAD);
}

static bool wire_byte(uint8_t byte, rt_tick_t now)
{
    const uint8_t *payload;
    size_t payload_len;
    unsigned int body_len;

    if (used == 0)
    {
        if (byte != BP_AUTH_MAGIC)
            return auth.state == BP_UNAUTHENTICATED; /* Status text and old Ctrl+] never reach MSH. */
        frame_start = now;
    }
    if (used >= sizeof(incoming))
        return false;
    incoming[used++] = byte;
    if (used < BP_AUTH_HEADER_SIZE)
        return true;
    body_len = (unsigned int)incoming[3] * 256U + incoming[4];
    if (incoming[1] != BP_AUTH_VERSION || !valid_header(incoming[2], body_len))
        return false;
    if (used < BP_AUTH_HEADER_SIZE + body_len)
        return true;
    used = 0;
    if (incoming[2] != BP_AUTH_TYPE_DATA_C2S)
        return handshake(incoming[2], incoming + BP_AUTH_HEADER_SIZE);
    if (bp_auth_verify(&auth, incoming, BP_AUTH_HEADER_SIZE + body_len, &payload, &payload_len) != 0 ||
        !enqueue(payload, payload_len))
        return false;
    last_auth = now;
    return true;
}

static void poll_wire(void)
{
    rt_uint32_t current;
    bool up = bluepill_dx32_link(&current);
    rt_tick_t now = rt_tick_get();
    rt_base_t flags;
    bool revoke;

    if (up != connected || current != epoch)
    {
        clear_session();
        discard_wire();
        epoch = current;
        connected = up;
        hold_until_reconnect = false;
        /* Preserve the failure throttle across link cycling. */
        if (failures != 0 && !elapsed(now, failed_at, failures >= 5 ? 5000 : 1000))
            auth.state = BP_FAILED;
    }
    flags = rt_hw_interrupt_disable();
    revoke = revoke_requested && revoked_epoch == epoch;
    revoke_requested = false;
    rt_hw_interrupt_enable(flags);
    if (revoke)
    {
        clear_session();
        discard_wire();
        hold_until_reconnect = connected;
    }
    if (!connected || local_input || hold_until_reconnect || !bp_store_enabled())
    {
        /* Do not discard the wire (which clears the sticky full flag) while
         * a partial frame, handshake, or published queue could be resumed. */
        if (used || auth.state == BP_WAIT_CLIENT_PROOF || auth.state == BP_AUTHENTICATED)
            clear_session();
        discard_wire();
        return;
    }
    if (auth.state == BP_FAILED)
    {
        discard_wire();
        if (elapsed(now, failed_at, failures >= 5 ? 5000 : 1000))
            clear_session();
        return;
    }
    if ((used && elapsed(now, frame_start, FRAME_MS)) ||
        (auth.state == BP_WAIT_CLIENT_PROOF && elapsed(now, last_auth, HANDSHAKE_MS)) ||
        (auth.state == BP_AUTHENTICATED && elapsed(now, last_auth, SESSION_IDLE_MS)))
    {
        reject();
        return;
    }
    for (unsigned int i = 0; i < RX_CAPACITY; ++i)
    {
        int byte = -1;

        flags = rt_hw_interrupt_disable();
        if (!revoke_requested && !local_input && bluepill_dx32_link(&current) && current == epoch)
            byte = bluepill_dx32_read_byte();
        rt_hw_interrupt_enable(flags);
        if (byte == -RT_EFULL)
        {
            reject();
            break;
        }
        if (byte < 0)
            break;
        if (!wire_byte((uint8_t)byte, now))
        {
            reject();
            break;
        }
    }
}

static void receive_worker(void *unused)
{
    RT_UNUSED(unused);
    for (;;)
    {
        rt_mutex_take(&guard, RT_WAITING_FOREVER);
        poll_wire();
        rt_mutex_release(&guard);
        rt_thread_mdelay(2);
    }
}

void bp_secure_write_shell(uint32_t owner, const char *text)
{
    uint8_t payload[BP_AUTH_MAX_PAYLOAD], frame[BP_AUTH_MAX_FRAME];

    if (!owner || bp_secure_generation() != owner || rt_mutex_take(&guard, RT_WAITING_FOREVER) != RT_EOK)
        return;
    while (*text && bp_secure_generation() == owner && !bluepill_st_cdc_handoff_pending())
    {
        size_t n = 0, size;
        while (*text && n < sizeof(payload) - 1)
        {
            if (*text == '\n')
                payload[n++] = '\r';
            payload[n++] = (uint8_t)*text++;
        }
        size = bp_auth_encode(&auth, payload, n, frame);
        if (!size || !write_wire_frame(frame, size))
        {
            reject();
            break;
        }
    }
    rt_mutex_release(&guard);
}

static int change_config(const uint8_t *key, int action)
{
    int result;
    if (!ready || rt_mutex_take(&guard, RT_WAITING_FOREVER) != RT_EOK)
        return -RT_ENOSYS;
    clear_session();
    discard_wire();
    if (action == 0)
        result = bp_store_set_key(key);
    else if (action == 1)
        result = bp_store_erase_key();
    else
        result = bp_store_set_enabled(action == 3);
    rt_mutex_release(&guard);
    return result;
}

int bp_secure_set_key(const uint8_t key[BP_AUTH_KEY_SIZE]) { return change_config(key, 0); }
int bp_secure_erase_key(void) { return change_config(RT_NULL, 1); }
int bp_secure_set_enabled(bool enabled) { return change_config(RT_NULL, enabled ? 3 : 2); }

void bp_secure_local_input(bool active)
{
    rt_base_t flags = rt_hw_interrupt_disable();
    local_input = active;
    rt_hw_interrupt_enable(flags);
}

void bp_secure_status(bool *configured, bool *enabled, const char **state)
{
    static const char *const states[] = {"unauthenticated", "waiting-client-proof", "authenticated", "failed"};
    *configured = *enabled = false;
    *state = "unavailable";
    if (!ready || rt_mutex_take(&guard, RT_WAITING_FOREVER) != RT_EOK)
        return;
    *configured = bp_store_configured();
    *enabled = bp_store_enabled();
    *state = auth.state == BP_AUTHENTICATED && !bp_secure_generation() ? states[0] : states[auth.state];
    rt_mutex_release(&guard);
}

static int secure_init(void)
{
    const uint32_t words[] = {HAL_GetUIDw0(), HAL_GetUIDw1(), HAL_GetUIDw2()};
    rt_err_t error;
    _Static_assert(sizeof(words) == BP_AUTH_UID_SIZE, "STM32 UID must match the protocol UID");
    for (unsigned int i = 0; i < sizeof(uid); ++i)
        uid[i] = (uint8_t)(words[i / sizeof(words[0])] >> ((i % sizeof(words[0])) * 8));
    if (!bluepill_dx32_ready() || bp_store_boot() != 0)
        return -RT_EIO;
    error = rt_mutex_init(&guard, "bleauth", RT_IPC_FLAG_PRIO);
    if (error != RT_EOK)
        return error;
    bp_auth_reset(&auth);
    error = rt_thread_init(&worker, "bleauth", receive_worker, RT_NULL, worker_stack,
                           sizeof(worker_stack), RT_MAIN_THREAD_PRIORITY + 3, 5);
    if (error == RT_EOK)
        error = rt_thread_startup(&worker);
    ready = error == RT_EOK;
    return error;
}
INIT_APP_EXPORT(secure_init);
