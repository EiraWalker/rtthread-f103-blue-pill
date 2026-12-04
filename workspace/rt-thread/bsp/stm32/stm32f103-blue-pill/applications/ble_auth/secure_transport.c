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
#ifndef BSP_DX32_SESSION_IDLE_MS
#define BSP_DX32_SESSION_IDLE_MS 300000u
#endif
#define SESSION_IDLE_MS BSP_DX32_SESSION_IDLE_MS
#define RX_CAPACITY 128
#define TX_CAPACITY 256u
#define TX_FLUSH_TIMEOUT_MS 3u
#define TX_FLUSH_TICKS ((RT_TICK_PER_SECOND * TX_FLUSH_TIMEOUT_MS + 999u) / 1000u)
#define TX_STAMP_SLOTS 4u
#define TRANSPORT_POLL_MS 2

/* Track the recent byte ranges instead of storing a timestamp per byte. */
struct tx_stamp
{
    rt_tick_t tick;
    uint32_t first, end;
};

struct bp_tx_queue
{
    uint8_t bytes[TX_CAPACITY];
    struct tx_stamp stamps[TX_STAMP_SLOTS];
    uint32_t tail; /* the FIFO belongs to the single published generation */
    unsigned int count;
    bool in_flight;
};

struct tx_deadline
{
    rt_tick_t start, limit;
};

_Static_assert(TX_FLUSH_TICKS > 0 && TX_FLUSH_TICKS <= TX_STAMP_SLOTS,
               "TX tick slots must cover the aggregation window");

static struct bp_auth auth;
static struct rt_mutex guard;
static struct rt_semaphore work, tx_progress;
static struct bp_tx_queue tx;
static struct rt_thread worker;
/* Leave heap headroom for Serial V1's on-demand SC8 RX allocation. */
static _Alignas(RT_ALIGN_SIZE) rt_uint8_t worker_stack[1408];
static uint8_t incoming[BP_AUTH_MAX_FRAME], uid[BP_AUTH_UID_SIZE], rx[RX_CAPACITY];
static unsigned int used, rx_head, rx_count, failures;
static uint64_t serial;
static rt_tick_t last_activity, frame_start, failed_at;
static rt_uint32_t epoch;
static volatile rt_uint32_t revoked_epoch;
static volatile uint32_t generation;
static bool connected, hold_until_reconnect;
static volatile bool ready, published, revoke_requested, local_input;

static void wake_worker(void)
{
    /* Binary hint: an already-full semaphore represents pending work. */
    (void)rt_sem_release(&work);
}

static void discard_wire(void)
{
    rt_base_t flags = rt_hw_interrupt_disable();
    bluepill_dx32_discard_rx();
    rt_hw_interrupt_enable(flags);
}

/* Caller masks IRQs from this check through any use of the queues. */
static bool secure_live_locked(void)
{
    rt_uint32_t current;
    return published && !local_input && !bluepill_dx32_rx_full() &&
           bluepill_dx32_link(&current) && current == epoch;
}

static bool tx_live_locked(uint32_t owner)
{
    return owner && owner == generation && secure_live_locked() &&
           !bluepill_st_cdc_handoff_pending();
}

static rt_bool_t tx_can_start(rt_uint32_t owner)
{
    /* DX32 calls this under IRQ mask after acquiring its record mutex. */
    return tx_live_locked(owner);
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

void bp_secure_revoke(uint32_t owner)
{
    rt_base_t flags = rt_hw_interrupt_disable();
    rt_uint32_t current;
    bool up = bluepill_dx32_link(&current);
    bool revoke = ready && (!owner || (published && owner == generation && current == epoch));

    if (revoke)
    {
        published = false;
        tx.count = 0;
        if (up)
        {
            revoked_epoch = current;
            revoke_requested = true;
        }
    }
    rt_hw_interrupt_enable(flags);
    if (revoke)
    {
        (void)rt_sem_release(&tx_progress);
        wake_worker();
    }
}

static void clear_session(void)
{
    rt_base_t flags = rt_hw_interrupt_disable();
    published = false;
    rx_count = rx_head = 0;
    tx.count = 0;
    tx.in_flight = false;
    rt_hw_interrupt_enable(flags);
    (void)rt_sem_release(&tx_progress);
    bp_auth_reset(&auth);
    bp_auth_wipe(rx, sizeof(rx));
    bp_auth_wipe(incoming, sizeof(incoming));
    bp_auth_wipe(tx.bytes, sizeof(tx.bytes));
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

static bool handshake(uint8_t type, const uint8_t *body)
{
    uint8_t key[BP_AUTH_KEY_SIZE];
    uint8_t output[BP_AUTH_HEADER_SIZE + BP_AUTH_CHALLENGE_SIZE] = {BP_AUTH_MAGIC, BP_AUTH_VERSION};
    uint8_t ns[BP_AUTH_NONCE_SIZE];
    uint64_t boot;
    unsigned int body_len = 0;
    rt_err_t result;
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
    if (!ok)
        return false;
    result = bluepill_dx32_write_frame(output, BP_AUTH_HEADER_SIZE + body_len, epoch, 0, 0);
    if (result == -RT_EIO)
        hold_until_reconnect = true;
    if (result != RT_EOK)
        return false;
    last_activity = rt_tick_get();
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
    last_activity = rt_tick_get();
    return true;
}

/* True means this RX pass exhausted its budget, not that the FIFO is empty. */
static bool poll_wire(void)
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
    if (revoke || (published && bluepill_st_cdc_handoff_pending()))
    {
        clear_session();
        discard_wire();
        hold_until_reconnect = connected;
    }
    if (bluepill_dx32_disconnect_pending())
        return false; /* Wipe a revoked session promptly, but never parse AT replies. */
    if (!connected || local_input || hold_until_reconnect || !bp_store_enabled())
    {
        /* Do not discard the wire (which clears the sticky full flag) while
         * a partial frame, handshake, or published queue could be resumed. */
        if (used || auth.state == BP_WAIT_CLIENT_PROOF || auth.state == BP_AUTHENTICATED)
            clear_session();
        discard_wire();
        return false;
    }
    if (auth.state == BP_FAILED)
    {
        discard_wire();
        if (elapsed(now, failed_at, failures >= 5 ? 5000 : 1000))
            clear_session();
        return false;
    }
    if ((used && elapsed(now, frame_start, FRAME_MS)) ||
        (auth.state == BP_WAIT_CLIENT_PROOF && elapsed(now, last_activity, HANDSHAKE_MS)) ||
        (SESSION_IDLE_MS != 0u && auth.state == BP_AUTHENTICATED &&
         elapsed(now, last_activity, SESSION_IDLE_MS)))
    {
        reject();
        return false;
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
            return false;
        }
        if (byte < 0)
            return false;
        if (!wire_byte((uint8_t)byte, now))
        {
            reject();
            return false;
        }
    }
    return true;
}

/* Caller holds the IRQ mask with a nonempty queue. A missing recent
 * timestamp means the head is already due. Unsigned subtraction wraps. */
static rt_tick_t tx_delay_locked(rt_tick_t now)
{
    uint32_t first = tx.tail - tx.count;

    if (tx.count >= BP_AUTH_MAX_PAYLOAD)
        return 0;
    for (unsigned int i = 0; i < TX_STAMP_SLOTS; ++i)
    {
        const struct tx_stamp *stamp = &tx.stamps[i];
        rt_tick_t age = now - stamp->tick;

        if (age < TX_FLUSH_TICKS && first - stamp->first < stamp->end - stamp->first)
            return TX_FLUSH_TICKS - age;
    }
    return 0;
}

/* Called with guard held; encoding and completion touch the same session
 * only if its generation is still published after the unlocked UART wait. */
static rt_tick_t flush_one_tx_frame(void)
{
    uint8_t payload[BP_AUTH_MAX_PAYLOAD], frame[BP_AUTH_MAX_FRAME];
    rt_tick_t wait = rt_tick_from_millisecond(TRANSPORT_POLL_MS);
    rt_base_t flags = rt_hw_interrupt_disable();
    uint32_t owner = generation;
    size_t n = 0;

    if (tx.count && tx_live_locked(owner))
    {
        rt_tick_t delay = tx_delay_locked(rt_tick_get());

        if (delay == 0)
        {
            uint32_t first = tx.tail - tx.count;

            n = tx.count >= sizeof(payload) ? sizeof(payload) : tx.count;
            for (size_t i = 0; i < n; ++i)
                payload[i] = tx.bytes[(first + i) % TX_CAPACITY];
            tx.count -= n;
            tx.in_flight = true;
            wait = 0; /* Loop back through RX before sending another frame. */
        }
        else if (delay < wait)
            wait = delay;
    }
    rt_hw_interrupt_enable(flags);

    if (n)
    {
        size_t size;
        rt_err_t result;
        rt_uint32_t wire_epoch = epoch;
        rt_uint32_t current;
        bool same_link, same_session;

        (void)rt_sem_release(&tx_progress);
        size = bp_auth_encode(&auth, payload, n, frame);
        if (size)
        {
            rt_mutex_release(&guard);
            result = bluepill_dx32_write_frame(frame, size, wire_epoch, tx_can_start, owner);
            rt_mutex_take(&guard, RT_WAITING_FOREVER);
        }
        else
            result = -RT_EINVAL;

        flags = rt_hw_interrupt_disable();
        same_link = bluepill_dx32_link(&current) && current == wire_epoch;
        same_session = same_link && published && generation == owner;
        if (!same_session || result == RT_EOK)
            tx.in_flight = false;
        /* Only a completed authenticated record on the still-live session
         * counts, not queued output or independent @AIR telemetry. */
        if (result == RT_EOK && same_session && !revoke_requested && tx_live_locked(owner))
            last_activity = rt_tick_get();
        rt_hw_interrupt_enable(flags);

        if (same_link && result == -RT_EIO)
            hold_until_reconnect = true;
        if (same_session && result == -RT_EPERM)
        {
            clear_session();
            hold_until_reconnect = true;
        }
        else if (same_session && result != RT_EOK)
            reject();
        (void)rt_sem_release(&tx_progress);
    }
    return wait;
}

static rt_int32_t transport_step(void)
{
    rt_tick_t wait;

    rt_mutex_take(&guard, RT_WAITING_FOREVER);
    wait = poll_wire() ? 0 : flush_one_tx_frame();
    rt_mutex_release(&guard);
    return (rt_int32_t)wait;
}

static void transport_worker(void *unused)
{
    RT_UNUSED(unused);
    for (;;)
    {
        rt_int32_t wait = transport_step();

        if (wait > 0)
            (void)rt_sem_take(&work, wait);
    }
}

static struct tx_deadline make_deadline(int32_t timeout_ms)
{
    struct tx_deadline deadline = {rt_tick_get(),
                                   rt_tick_from_millisecond(timeout_ms > 0 ? timeout_ms : 0)};
    return deadline;
}

static rt_tick_t time_remaining(const struct tx_deadline *deadline)
{
    rt_tick_t age = rt_tick_get() - deadline->start;

    return age < deadline->limit ? deadline->limit - age : 0;
}

static void wait_tx_progress(const struct tx_deadline *deadline)
{
    rt_tick_t wait = rt_tick_from_millisecond(TRANSPORT_POLL_MS);

    /* Also recheck link/USB if the worker is still in a UART write. */
    if (deadline)
    {
        rt_tick_t remaining = time_remaining(deadline);

        if (remaining < wait)
            wait = remaining;
    }
    if (wait)
        (void)rt_sem_take(&tx_progress, (rt_int32_t)wait);
}

static bool enqueue_shell(uint32_t owner, const char *text, const struct tx_deadline *deadline)
{
    while (*text)
    {
        uint8_t byte = (uint8_t)*text;
        unsigned int n = byte == '\n' ? 2u : 1u;
        rt_tick_t now;
        struct tx_stamp *stamp;
        rt_base_t flags = rt_hw_interrupt_disable();
        bool wake;

        if (!tx_live_locked(owner) || (deadline && !time_remaining(deadline)))
        {
            rt_hw_interrupt_enable(flags);
            return false;
        }
        if (TX_CAPACITY - tx.count < n)
        {
            rt_hw_interrupt_enable(flags);
            wait_tx_progress(deadline);
            continue;
        }

        now = rt_tick_get();
        stamp = &tx.stamps[now % TX_STAMP_SLOTS];
        if (!tx.count)
            rt_memset(tx.stamps, 0, sizeof(tx.stamps));
        if (stamp->tick != now || stamp->end != tx.tail)
        {
            stamp->tick = now;
            stamp->first = tx.tail;
        }
        /* Reserve both bytes before writing either half of a converted LF. */
        if (n == 2)
            tx.bytes[tx.tail++ % TX_CAPACITY] = '\r';
        tx.bytes[tx.tail++ % TX_CAPACITY] = byte;
        stamp->end = tx.tail;
        wake = !tx.count || (tx.count < BP_AUTH_MAX_PAYLOAD && tx.count + n >= BP_AUTH_MAX_PAYLOAD);
        tx.count += n;
        rt_hw_interrupt_enable(flags);
        ++text;
        if (wake)
            wake_worker();
    }
    return true;
}

void bp_secure_write_shell(uint32_t owner, const char *text)
{
    (void)enqueue_shell(owner, text, RT_NULL);
}

static bool flush_shell(uint32_t owner, const struct tx_deadline *deadline)
{
    for (;;)
    {
        rt_base_t flags = rt_hw_interrupt_disable();
        bool live = tx_live_locked(owner);
        bool drained = !tx.count && !tx.in_flight;

        rt_hw_interrupt_enable(flags);
        if (!live || drained || !time_remaining(deadline))
            return live && drained;
        wait_tx_progress(deadline);
    }
}

bool bp_secure_flush(uint32_t owner, int32_t timeout_ms)
{
    const struct tx_deadline deadline = make_deadline(timeout_ms);

    return flush_shell(owner, &deadline);
}

int bp_secure_close(uint32_t owner, const char *text, int32_t timeout_ms)
{
    const struct tx_deadline deadline = make_deadline(timeout_ms);
    rt_uint32_t closing_epoch;
    rt_base_t flags = rt_hw_interrupt_disable();
    bool admitted = !owner || tx_live_locked(owner);

    (void)bluepill_dx32_link(&closing_epoch);
    rt_hw_interrupt_enable(flags);
    if (!admitted)
        return -RT_EPERM;
    if (owner && enqueue_shell(owner, text, &deadline))
        (void)flush_shell(owner, &deadline);
    bp_secure_revoke(owner);
    return bluepill_dx32_disconnect(closing_epoch);
}

static int change_config(const uint8_t *key, int action)
{
    int result;
    if (!ready || rt_mutex_take(&guard, RT_WAITING_FOREVER) != RT_EOK)
        return -RT_ENOSYS;
    if (action == 3 && bp_store_enabled())
    {
        /* Enabling an already enabled shell must not close its session. */
        rt_mutex_release(&guard);
        return RT_EOK;
    }
    clear_session();
    discard_wire();
    if (action == 0)
        result = bp_store_set_key(key);
    else if (action == 1)
        result = bp_store_erase_key();
    else
        result = bp_store_set_enabled(action == 3);
    rt_mutex_release(&guard);
    wake_worker();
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
    if (ready)
        wake_worker();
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

static rt_err_t init_hint(struct rt_semaphore *hint, const char *name)
{
    rt_err_t result = rt_sem_init(hint, name, 0, RT_IPC_FLAG_PRIO);

    if (result == RT_EOK)
    {
        result = rt_sem_control(hint, RT_IPC_CMD_SET_VLIMIT, (void *)(rt_uintptr_t)1);
        if (result != RT_EOK)
            rt_sem_detach(hint);
    }
    return result;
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
    error = init_hint(&work, "blework");
    if (error != RT_EOK)
        goto detach_guard;
    error = init_hint(&tx_progress, "bletx");
    if (error != RT_EOK)
        goto detach_work;
    bp_auth_reset(&auth);
    error = rt_thread_init(&worker, "bleauth", transport_worker, RT_NULL, worker_stack,
                           sizeof(worker_stack), RT_MAIN_THREAD_PRIORITY + 3, 5);
    if (error != RT_EOK)
        goto detach_progress;
    error = rt_thread_startup(&worker);
    if (error != RT_EOK)
    {
        rt_thread_detach(&worker);
        goto detach_progress;
    }
    ready = true;
    bluepill_dx32_set_wakeup(wake_worker);
    return RT_EOK;

detach_progress:
    rt_sem_detach(&tx_progress);
detach_work:
    rt_sem_detach(&work);
detach_guard:
    rt_mutex_detach(&guard);
    return error;
}
INIT_APP_EXPORT(secure_init);
