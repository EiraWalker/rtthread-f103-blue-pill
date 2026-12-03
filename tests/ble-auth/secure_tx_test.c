/* SPDX-License-Identifier: Apache-2.0 */
#include "secure_tx_fake.h"
#include "dx32_ble.h"
#include "key_store.h"
#include "secure_transport.h"
#include "st_cdc_console.h"
#include "secure_tx_vectors.h"

#include <setjmp.h>
#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>

/* Drive the unmodified scheduler one iteration at a time; never seed its state. */
#include "secure_tx_source.h"

#define CHECK(expr) do { if (!(expr)) { \
    fprintf(stderr, "%s:%d: %s\n", __func__, __LINE__, #expr); \
    exit(EXIT_FAILURE); \
} } while (0)

enum {
    AGGREGATION_TICKS = 3, POLL_TICKS = 2, SHELL_FIFO_BYTES = 256,
    RX_WINDOW_BYTES = 128, RX_REFILL_BYTES = 32,
};

struct record {
    uint8_t data[BP_AUTH_MAX_FRAME];
    size_t size;
};
static struct record records[24];
static size_t recorded, checked;
static const uint8_t *input;
static size_t unread, rx_refill_remaining;
static unsigned rx_refills, rx_window_reads;
static bool link_up, in_worker, usb_pending, track_rx_window;
static rt_uint32_t link_epoch;
static rt_tick_t fixture_tick;
static rt_base_t irq_depth;
static rt_thread_t worker_thread;
static struct rt_thread application;
static bool fail_thread_startup;
static unsigned mutexes_held;
static void (*wake_callback)(void);
static jmp_buf startup_wait;
static rt_sem_t worker_wait_sem;
static bool probing_worker, worker_suspended;
static rt_int32_t worker_wait_ticks;
static void (*wait_hook)(void);
static void (*before_record_start)(void);
static void (*after_record_start)(void);
static size_t short_prefix;
static unsigned cancelled_starts, app_waits;
static uint32_t request_owner;

rt_err_t rt_mutex_init(rt_mutex_t mutex, const char *name, rt_uint8_t flags)
{
    CHECK(name && (flags == RT_IPC_FLAG_PRIO || flags == RT_IPC_FLAG_FIFO));
    CHECK(!mutex->initialized && !mutex->held);
    *mutex = (struct rt_mutex){1, 0};
    return RT_EOK;
}

rt_err_t rt_mutex_detach(rt_mutex_t mutex)
{
    CHECK(mutex->initialized && !mutex->held);
    mutex->initialized = 0;
    return RT_EOK;
}

rt_err_t rt_mutex_take(rt_mutex_t mutex, rt_int32_t timeout)
{
    CHECK(mutex->initialized && !mutex->held && !irq_depth);
    CHECK(timeout == RT_WAITING_FOREVER);
    mutex->held = 1;
    ++mutexes_held;
    return RT_EOK;
}

rt_err_t rt_mutex_release(rt_mutex_t mutex)
{
    CHECK(mutex->initialized && mutex->held && !irq_depth && mutexes_held);
    mutex->held = 0;
    --mutexes_held;
    return RT_EOK;
}

rt_err_t rt_sem_init(rt_sem_t sem, const char *name, rt_uint32_t value, rt_uint8_t flags)
{
    CHECK(name && (flags == RT_IPC_FLAG_PRIO || flags == RT_IPC_FLAG_FIFO));
    CHECK(!sem->max && value <= UINT16_MAX);
    *sem = (struct rt_semaphore){value, UINT16_MAX};
    return RT_EOK;
}

rt_err_t rt_sem_detach(rt_sem_t sem)
{
    CHECK(sem->max);
    *sem = (struct rt_semaphore){0};
    return RT_EOK;
}

rt_err_t rt_sem_control(rt_sem_t sem, int command, void *arg)
{
    CHECK(sem->max);
    uintptr_t value = (uintptr_t)arg;
    CHECK(command == RT_IPC_CMD_SET_VLIMIT && value >= 1 && value <= UINT16_MAX);
    sem->max = (unsigned)value;
    return RT_EOK;
}

rt_err_t rt_sem_take(rt_sem_t sem, rt_int32_t timeout)
{
    CHECK(sem->max && timeout >= RT_WAITING_FOREVER);
    if (probing_worker && timeout != RT_WAITING_NO)
    {
        CHECK(in_worker && !irq_depth && !mutexes_held);
        worker_wait_sem = sem;
        worker_wait_ticks = timeout;
        longjmp(startup_wait, 1);
    }
    if (sem->value)
    {
        --sem->value;
        return RT_EOK;
    }
    if (timeout != RT_WAITING_NO)
    {
        CHECK(!in_worker && !irq_depth && (!mutexes_held || worker_suspended) && sem != worker_wait_sem);
        CHECK(++app_waits <= 32u && "producer/waiter stalled");
        if (wait_hook)
        {
            void (*hook)(void) = wait_hook;
            wait_hook = NULL;
            hook();
        }
        if (sem->value)
        {
            --sem->value;
            return RT_EOK;
        }
        CHECK(timeout > 0 && "unscripted infinite wait");
        fixture_tick += (rt_tick_t)timeout;
    }
    return -RT_ETIMEOUT;
}

rt_err_t rt_sem_trytake(rt_sem_t sem) { return rt_sem_take(sem, RT_WAITING_NO); }

rt_err_t rt_sem_release(rt_sem_t sem)
{
    CHECK(sem->max);
    if (sem->value >= sem->max)
        return -RT_EFULL;
    ++sem->value;
    return RT_EOK;
}

rt_err_t rt_thread_init(rt_thread_t thread, const char *name, void (*entry)(void *), void *arg,
                        void *stack, rt_uint32_t size, rt_uint8_t priority, rt_uint32_t quantum)
{
    CHECK(name && entry && stack && size && priority && quantum && !worker_thread);
    *thread = (struct rt_thread){entry, arg};
    worker_thread = thread;
    return RT_EOK;
}

rt_err_t rt_thread_startup(rt_thread_t thread)
{
    CHECK(thread == worker_thread);
    return fail_thread_startup ? -RT_EIO : RT_EOK;
}
rt_err_t rt_thread_detach(rt_thread_t thread)
{
    CHECK(thread && thread == worker_thread && fail_thread_startup);
    *thread = (struct rt_thread){0};
    worker_thread = NULL;
    return RT_EOK;
}
rt_thread_t rt_thread_self(void) { return in_worker ? worker_thread : &application; }
rt_err_t rt_thread_mdelay(rt_int32_t ms) { (void)ms; abort(); }
rt_tick_t rt_tick_get(void) { return fixture_tick; }
rt_tick_t rt_tick_from_millisecond(rt_int32_t ms)
{
    CHECK(ms >= 0);
    return (rt_tick_t)ms; /* 1 kHz, the board's actual clock rate */
}
rt_base_t rt_hw_interrupt_disable(void) { return irq_depth++; }
void rt_hw_interrupt_enable(rt_base_t saved)
{
    CHECK(irq_depth == saved + 1);
    irq_depth = saved;
    /* Simulate a FIFO refill between reads, never while IRQs are masked. */
    if (!irq_depth && !unread && rx_refill_remaining)
    {
        unread = rx_refill_remaining < RX_REFILL_BYTES ? rx_refill_remaining : RX_REFILL_BYTES;
        rx_refill_remaining -= unread;
        ++rx_refills;
    }
}
uint32_t HAL_GetUIDw0(void) { return UINT32_C(0x13121110); }
uint32_t HAL_GetUIDw1(void) { return UINT32_C(0x17161514); }
uint32_t HAL_GetUIDw2(void) { return UINT32_C(0x1b1a1918); }

int bp_store_boot(void) { return 0; }
bool bp_store_configured(void) { return true; }
bool bp_store_enabled(void) { return true; }
int bp_store_set_key(const uint8_t key[32]) { (void)key; abort(); }
int bp_store_erase_key(void) { abort(); }
int bp_store_set_enabled(bool enabled) { (void)enabled; abort(); }
int bp_store_get(uint8_t key[32], uint64_t *boot)
{
    memcpy(key, v_key, sizeof(v_key));
    *boot = UINT64_C(0x3031323334353637);
    return 0;
}

bool bluepill_st_cdc_handoff_pending(void) { return usb_pending; }
rt_bool_t bluepill_dx32_ready(void) { return RT_TRUE; }
rt_bool_t bluepill_dx32_link(rt_uint32_t *current) { *current = link_epoch; return link_up; }
rt_bool_t bluepill_dx32_disconnect_pending(void) { return RT_FALSE; }
rt_err_t bluepill_dx32_disconnect(rt_uint32_t expected_epoch)
{
    CHECK(!irq_depth && !in_worker && expected_epoch == link_epoch);
    CHECK(bp_secure_generation() == 0);
    return RT_EOK;
}
rt_bool_t bluepill_dx32_rx_full(void) { CHECK(irq_depth); return RT_FALSE; }
int bluepill_dx32_read_byte(void)
{
    CHECK(irq_depth);
    if (track_rx_window)
        CHECK(++rx_window_reads <= RX_WINDOW_BYTES);
    if (unread == 0)
        return -1;
    --unread;
    return *input++;
}
void bluepill_dx32_discard_rx(void) { CHECK(irq_depth); unread = rx_refill_remaining = 0; }
void bluepill_dx32_set_wakeup(void (*notify)(void)) { wake_callback = notify; }
rt_err_t bluepill_dx32_write_frame(const void *bytes, rt_size_t size, rt_uint32_t expected_epoch,
                                  rt_bool_t (*can_start)(rt_uint32_t), rt_uint32_t owner)
{
    CHECK(in_worker && "producer must not call the UART");
    CHECK(!irq_depth && link_up && expected_epoch == link_epoch);
    const uint8_t *packet = bytes;
    CHECK(size >= BP_AUTH_HEADER_SIZE);
    CHECK((can_start != NULL) == (packet[2] == BP_AUTH_TYPE_DATA_S2C));
    if (before_record_start)
    {
        void (*hook)(void) = before_record_start;
        before_record_start = NULL;
        hook();
    }
    rt_base_t flags = rt_hw_interrupt_disable();
    bool allowed = !can_start || can_start(owner);
    rt_hw_interrupt_enable(flags);
    if (!allowed)
    {
        ++cancelled_starts;
        return -RT_EPERM;
    }
    CHECK(size <= sizeof(records[0].data) && recorded < sizeof(records) / sizeof(records[0]));
    size_t written = short_prefix ? short_prefix : size;
    short_prefix = 0;
    CHECK(written <= size);
    memcpy(records[recorded].data, bytes, written);
    records[recorded++].size = written;
    if (after_record_start)
    {
        void (*hook)(void) = after_record_start;
        after_record_start = NULL;
        hook();
    }
    return written == size ? RT_EOK : -RT_EIO;
}

static void notify_worker(void)
{
    CHECK(wake_callback);
    rt_base_t flags = rt_hw_interrupt_disable();
    wake_callback();
    rt_hw_interrupt_enable(flags);
}

static void set_link(bool up)
{
    CHECK(up != link_up);
    link_up = up;
    ++link_epoch;
    notify_worker();
}

static void receive(const uint8_t *bytes, size_t size)
{
    CHECK(!unread && !rx_refill_remaining);
    input = bytes;
    unread = size;
    notify_worker();
}

/* Check the registered worker can park on a bounded wait, then drive the
 * same iteration directly rather than emulating RT-Thread scheduling. */
static void probe_worker_wait(void)
{
    CHECK(worker_thread && wake_callback && !in_worker && !irq_depth && !mutexes_held);
    probing_worker = true;
    in_worker = true;
    if (!setjmp(startup_wait))
    {
        worker_thread->entry(worker_thread->arg);
        CHECK(false && "worker unexpectedly returned");
    }
    in_worker = false;
    probing_worker = false;
    CHECK(worker_wait_sem && worker_wait_ticks == POLL_TICKS);
    (void)rt_sem_trytake(worker_wait_sem);
    notify_worker();
    notify_worker();
    CHECK(worker_wait_sem->value == 1);
    CHECK(rt_sem_trytake(worker_wait_sem) == RT_EOK);
    CHECK(rt_sem_trytake(worker_wait_sem) == -RT_ETIMEOUT);
}

static rt_int32_t step(void)
{
    CHECK(!in_worker && !irq_depth && !mutexes_held);
    rx_window_reads = 0;
    in_worker = true;
    rt_int32_t wait = transport_step();
    in_worker = false;
    CHECK(!irq_depth && !mutexes_held);
    return wait;
}

static void expect_record(const uint8_t *expected, size_t size)
{
    CHECK(checked < recorded);
    CHECK(records[checked].size == size);
    CHECK(memcmp(records[checked].data, expected, size) == 0);
    ++checked;
}
#define EXPECT_RECORD(name) expect_record(v_##name, sizeof(v_##name))
#define RECEIVE(name) receive(v_##name, sizeof(v_##name))

static uint32_t open_session(bool first)
{
    set_link(true);
    step();
    if (first)
        RECEIVE(hello1);
    else
        RECEIVE(hello2);
    step();
    if (first)
        EXPECT_RECORD(challenge1);
    else
        EXPECT_RECORD(challenge2);
    CHECK(bp_secure_generation() == 0);
    if (first)
        RECEIVE(proof1);
    else
        RECEIVE(proof2);
    step();
    if (first)
        EXPECT_RECORD(done1);
    else
        EXPECT_RECORD(done2);
    CHECK(bp_secure_generation() != 0);
    return bp_secure_generation();
}

static void aggregate(uint32_t owner)
{
    (void)rt_sem_trytake(worker_wait_sem);
    bp_secure_write_shell(owner, "one");
    CHECK(rt_sem_trytake(worker_wait_sem) == RT_EOK);
    CHECK(step() == POLL_TICKS && recorded == checked);
    ++fixture_tick;
    bp_secure_write_shell(owner, "\n");
    bp_secure_write_shell(owner, "two");
    CHECK(step() == POLL_TICKS && recorded == checked);
    ++fixture_tick;
    CHECK(step() == 1 && recorded == checked);
    ++fixture_tick;
    CHECK(step() == 0);
    EXPECT_RECORD(aggregate);
}

#ifndef EXPECTED_IDLE_MS
#define EXPECTED_IDLE_MS 300000u
#endif

static void idle_tx(uint32_t owner)
{
    const rt_tick_t start = fixture_tick;

    /* A foreground command can keep writing without any new inbound DATA. */
    fixture_tick += EXPECTED_IDLE_MS - 10u;
    bp_secure_write_shell(owner, "one\ntwo");
    fixture_tick += AGGREGATION_TICKS;
    CHECK(step() == 0);
    EXPECT_RECORD(aggregate);
    fixture_tick = start + EXPECTED_IDLE_MS;
    step();
    CHECK(bp_secure_generation() == owner && "completed TX must renew session inactivity");
    fixture_tick += EXPECTED_IDLE_MS - 8u;
    step();
    CHECK(bp_secure_generation() == owner);
    ++fixture_tick;
    step();
    CHECK(bp_secure_generation() == 0 && "silence after TX must still close the session");
}

static void idle_rx(uint32_t owner)
{
    fixture_tick += EXPECTED_IDLE_MS - 1u;
    RECEIVE(c2s_command);
    step();
    CHECK(recorded == checked);
    fixture_tick += EXPECTED_IDLE_MS - 1u;
    step();
    CHECK(bp_secure_generation() == owner && "valid RX must renew without any TX");
    /* Enqueue only: the next pass is at the deadline, before any TX. */
    bp_secure_write_shell(owner, "queued");
    ++fixture_tick;
    step();
    CHECK(bp_secure_generation() == 0 && recorded == checked);
}

static void idle_disabled(uint32_t owner)
{
    fixture_tick += 300001u;
    step();
    CHECK(bp_secure_generation() == owner && "zero must disable only session inactivity");
    receive(v_c2s_command, 1);
    step();
    fixture_tick += 2000u;
    step();
    CHECK(bp_secure_generation() == 0 && "frame-assembly deadline must still apply");
}

static void fill(uint32_t owner, size_t count)
{
    char text[SHELL_FIFO_BYTES + 1];
    CHECK(count <= SHELL_FIFO_BYTES);
    for (size_t i = 0; i < count; ++i)
        text[i] = (char)('A' + i % 26);
    text[count] = '\0';
    bp_secure_write_shell(owner, text);
}

static void deadline_wrap(uint32_t owner)
{
    /* The oldest six bytes survive a full-frame send, then share their
     * original deadline with a newer byte enqueued across tick wrap. */
    fill(owner, 70);
    CHECK(step() == 0);
    EXPECT_RECORD(pattern1);
    CHECK(step() == POLL_TICKS && recorded == checked);
    fixture_tick += AGGREGATION_TICKS - 1;
    CHECK(fixture_tick == 0);
    bp_secure_write_shell(owner, "!");
    CHECK(step() == 1 && recorded == checked);
    ++fixture_tick;
    CHECK(step() == 0);
    EXPECT_RECORD(wrap_remainder);

    /* If every old byte was sent, the newer remainder gets its own window. */
    fill(owner, BP_AUTH_MAX_PAYLOAD);
    ++fixture_tick;
    bp_secure_write_shell(owner, "new");
    CHECK(step() == 0);
    EXPECT_RECORD(new_head_full);
    fixture_tick += AGGREGATION_TICKS - 1;
    CHECK(step() == 1 && recorded == checked);
    ++fixture_tick;
    CHECK(step() == 0);
    EXPECT_RECORD(new_head_remainder);
}

static void full_queue(uint32_t owner)
{
    fill(owner, SHELL_FIFO_BYTES);
    CHECK(!app_waits && recorded == checked);
    CHECK(step() == 0);
    EXPECT_RECORD(pattern1);
    CHECK(step() == 0);
    EXPECT_RECORD(pattern2);
    CHECK(step() == 0);
    EXPECT_RECORD(pattern3);
    CHECK(step() == 0);
    EXPECT_RECORD(pattern4);
    CHECK(step() == POLL_TICKS && bp_secure_flush(owner, 0));
}

static void drain_three_for_space(void)
{
    CHECK(step() == 0);
    EXPECT_RECORD(pattern1);
    CHECK(step() == 0);
    EXPECT_RECORD(pattern2);
    CHECK(step() == 0);
    EXPECT_RECORD(pattern3);
    /* An incorrectly admitted bare CR would fill and send the fourth frame. */
    CHECK(step() == POLL_TICKS && recorded == checked);
}

static void fill_across_wrap(uint32_t owner)
{
    fill(owner, SHELL_FIFO_BYTES - 1);
    CHECK(!app_waits && recorded == checked);
    wait_hook = drain_three_for_space;
    bp_secure_write_shell(owner, "\nZ");
    CHECK(app_waits == 1 && !wait_hook && recorded == checked);
}

static void fifo_backpressure(uint32_t owner)
{
    fill_across_wrap(owner);
    CHECK(step() == 0);
    EXPECT_RECORD(fifo_fourth);
    CHECK(step() == POLL_TICKS && recorded == checked);
    fixture_tick += AGGREGATION_TICKS;
    CHECK(step() == 0);
    EXPECT_RECORD(fifo_fifth);
    CHECK(bp_secure_flush(owner, 0));
}

static void assert_rx_delivered(void)
{
    CHECK(bp_secure_read() == 'K');
    CHECK(bp_secure_read() == '\r');
    CHECK(bp_secure_read() == -1);
}

static void inject_rx_between_records(void)
{
    RECEIVE(c2s_command);
    before_record_start = assert_rx_delivered;
}

static void rx_priority(uint32_t owner)
{
    fill(owner, 128);
    after_record_start = inject_rx_between_records;
    CHECK(step() == 0);
    EXPECT_RECORD(pattern1);
    CHECK(before_record_start && unread == sizeof(v_c2s_command));
    CHECK(step() == 0);
    EXPECT_RECORD(pattern2);
    CHECK(!before_record_start && !unread);
}

static void expect_rx_payload(int byte)
{
    for (size_t i = 0; i < BP_AUTH_MAX_PAYLOAD; ++i)
        CHECK(bp_secure_read() == byte);
}

static void expect_final_rx_before_tx(void)
{
    CHECK(!unread && !rx_refill_remaining && rx_refills > 2);
    expect_rx_payload('c');
    expect_rx_payload('d');
    CHECK(bp_secure_read() == -1);
}

static void rx_budget(uint32_t owner)
{
    fill(owner, BP_AUTH_MAX_PAYLOAD); /* TX is immediately due. */
    CHECK(sizeof(v_rx_burst) > 2u * RX_WINDOW_BYTES && !unread && !rx_refill_remaining);
    input = v_rx_burst;
    unread = RX_REFILL_BYTES;
    rx_refill_remaining = sizeof(v_rx_burst) - unread;
    track_rx_window = true;
    notify_worker();
    for (int byte = 'a'; byte <= 'b'; ++byte)
    {
        CHECK(step() == 0 && rx_window_reads == RX_WINDOW_BYTES && unread);
        CHECK(recorded == checked && bp_secure_generation() == owner);
        expect_rx_payload(byte);
        CHECK(bp_secure_read() == -1);
    }
    before_record_start = expect_final_rx_before_tx;
    CHECK(step() == 0 && !before_record_start);
    EXPECT_RECORD(pattern1);
    CHECK(bp_secure_generation() == owner);
}

static void observe_in_flight(void)
{
    /* The UART call is still on the worker stack while the caller observes
     * it and runs out of its own wait budget. */
    CHECK(in_worker);
    in_worker = false;
    worker_suspended = true;
    CHECK(!bp_secure_flush(request_owner, 0));
    const rt_tick_t start = fixture_tick;
    CHECK(!bp_secure_flush(request_owner, 1));
    CHECK(fixture_tick - start == 1);
    worker_suspended = false;
    in_worker = true;
}

static void complete_pending_write(void)
{
    ++fixture_tick;
    after_record_start = observe_in_flight;
    CHECK(step() == 0);
}

static void flush_wait(uint32_t owner)
{
    CHECK(bp_secure_flush(owner, 0));
    bp_secure_write_shell(owner, "pending");
    CHECK(!bp_secure_flush(owner, 0));
    const rt_tick_t start = fixture_tick;
    CHECK(!bp_secure_flush(owner, 2));
    CHECK(fixture_tick - start == 2 && fixture_tick == 0 && recorded == checked);
    CHECK(bp_secure_generation() == owner);
    request_owner = owner;
    wait_hook = complete_pending_write;
    CHECK(bp_secure_flush(owner, 20));
    CHECK(!wait_hook && !after_record_start && fixture_tick == 2);
    EXPECT_RECORD(flush_output);
    CHECK(bp_secure_flush(owner, 0));
}

static void revoke_request_owner(void) { bp_secure_revoke(request_owner); }

static void recover_and_reject_stale(uint32_t old_owner)
{
    set_link(false);
    step();
    fixture_tick += 1001; /* physical short TX also imposes an auth cooldown */
    uint32_t fresh_owner = open_session(false);
    CHECK(fresh_owner != old_owner);
    bp_secure_write_shell(fresh_owner, "fresh");
    const rt_tick_t start = fixture_tick;
    const unsigned waits_before_stale = app_waits;
    bp_secure_write_shell(old_owner, "stale");
    CHECK(!bp_secure_flush(old_owner, 12));
    bp_secure_revoke(old_owner);
    CHECK(fixture_tick == start && app_waits == waits_before_stale);
    CHECK(bp_secure_generation() == fresh_owner && !bp_secure_flush(fresh_owner, 0));
    fixture_tick += AGGREGATION_TICKS;
    CHECK(step() == 0);
    EXPECT_RECORD(fresh_output);
    CHECK(bp_secure_flush(fresh_owner, 0));
}

static void revoke_before_start(uint32_t owner)
{
    fill_across_wrap(owner);
    request_owner = owner;
    before_record_start = revoke_request_owner;
    CHECK(step() == 0);
    CHECK(cancelled_starts == 1 && recorded == checked);
    CHECK(bp_secure_generation() == 0 && !bp_secure_flush(owner, 0));
    CHECK(step() == POLL_TICKS && recorded == checked);
    recover_and_reject_stale(owner);
}

static void start_usb_handoff(void) { CHECK(!usb_pending); usb_pending = true; }

static void finish_usb_handoff(uint32_t owner)
{
    CHECK(usb_pending && recorded == checked);
    usb_pending = false;
    fixture_tick += AGGREGATION_TICKS;
    bp_secure_write_shell(owner, "stale USB owner");
    CHECK(step() == POLL_TICKS && recorded == checked && bp_secure_generation() == 0);
    recover_and_reject_stale(owner);
}

static void usb_queued(uint32_t owner)
{
    fill(owner, 2u * BP_AUTH_MAX_PAYLOAD);
    CHECK(!bp_secure_flush(owner, 0) && recorded == checked);
    start_usb_handoff();
    CHECK(step() == POLL_TICKS && !cancelled_starts && bp_secure_generation() == 0);
    finish_usb_handoff(owner);
}

static void usb_before_start(uint32_t owner)
{
    fill(owner, 2u * BP_AUTH_MAX_PAYLOAD);
    before_record_start = start_usb_handoff;
    CHECK(step() == 0 && !before_record_start && cancelled_starts == 1);
    CHECK(bp_secure_generation() == 0);
    finish_usb_handoff(owner);
}

static void observe_status_during_data_write(void)
{
    bool configured, enabled;
    const char *state;
    CHECK(in_worker && !mutexes_held);
    in_worker = false; /* Run a status caller while the worker is in the UART. */
    bp_secure_status(&configured, &enabled, &state);
    CHECK(configured && enabled && strcmp(state, "authenticated") == 0);
    in_worker = true;
}

static void data_write_unlocked(uint32_t owner)
{
    fill(owner, BP_AUTH_MAX_PAYLOAD);
    after_record_start = observe_status_during_data_write;
    CHECK(step() == 0 && !after_record_start);
    EXPECT_RECORD(pattern1);
}

enum { CLOSE_TICKS = 5 };

static void expect_closed(uint32_t owner)
{
    CHECK(bp_secure_generation() == 0 && !bp_secure_flush(owner, 0));
    CHECK(step() == POLL_TICKS && recorded == checked);
}

static void close_full_queue(uint32_t owner)
{
    fill(owner, SHELL_FIFO_BYTES);
    const rt_tick_t start = fixture_tick;
    bp_secure_close(owner, "not admitted\n", CLOSE_TICKS);
    CHECK(fixture_tick - start == CLOSE_TICKS && app_waits > 0);
    expect_closed(owner);
    recover_and_reject_stale(owner);
}

static void free_one_frame_for_close(void)
{
    ++fixture_tick; /* Enqueuing the close text consumes one tick. */
    CHECK(step() == 0);
    EXPECT_RECORD(pattern1);
}

static void close_shared_budget(uint32_t owner)
{
    fill(owner, SHELL_FIFO_BYTES);
    wait_hook = free_one_frame_for_close;
    const rt_tick_t start = fixture_tick;
    bp_secure_close(owner, "not drained\n", CLOSE_TICKS);
    CHECK(!wait_hook && app_waits > 1);
    CHECK(fixture_tick - start == CLOSE_TICKS); /* Not one budget for each phase. */
    expect_closed(owner);
    recover_and_reject_stale(owner);
}

static void send_close_output(void)
{
    CHECK(step() == 0);
    EXPECT_RECORD(close_output);
    CHECK(bp_secure_generation() == request_owner);
}

static void close_drained(uint32_t owner)
{
    fill(owner, 60);
    request_owner = owner;
    wait_hook = send_close_output;
    const rt_tick_t start = fixture_tick;
    bp_secure_close(owner, "OK\n", CLOSE_TICKS);
    CHECK(!wait_hook && app_waits > 0 && fixture_tick == start);
    expect_closed(owner);
    recover_and_reject_stale(owner);

    const uint32_t fresh_owner = bp_secure_generation();
    const unsigned waits_before_stale = app_waits;
    bp_secure_close(owner, "stale close", CLOSE_TICKS);
    CHECK(fresh_owner && bp_secure_generation() == fresh_owner && app_waits == waits_before_stale);
    CHECK(step() == POLL_TICKS && recorded == checked);
}

static void revoke_during_flush(uint32_t owner)
{
    bp_secure_write_shell(owner, "not transmitted");
    request_owner = owner;
    wait_hook = revoke_request_owner;
    const rt_tick_t start = fixture_tick;
    CHECK(!bp_secure_flush(owner, 10));
    CHECK(!wait_hook && fixture_tick == start);
    CHECK(bp_secure_generation() == 0 && step() == POLL_TICKS && recorded == checked);
    recover_and_reject_stale(owner);
}

static void revoke_during_backpressure(uint32_t owner)
{
    fill(owner, SHELL_FIFO_BYTES);
    request_owner = owner;
    wait_hook = revoke_request_owner;
    const rt_tick_t start = fixture_tick;
    bp_secure_write_shell(owner, "not admitted");
    CHECK(!wait_hook && app_waits == 1 && fixture_tick == start);
    CHECK(bp_secure_generation() == 0 && step() == POLL_TICKS && recorded == checked);
    recover_and_reject_stale(owner);
}

static void short_uart(uint32_t owner)
{
    fill(owner, 128);
    short_prefix = sizeof(v_short_prefix);
    CHECK(step() == 0);
    EXPECT_RECORD(short_prefix);
    CHECK(bp_secure_generation() == 0 && !bp_secure_flush(owner, 10));
    CHECK(step() == POLL_TICKS && recorded == checked);
    fixture_tick += 1001;
    CHECK(step() == POLL_TICKS && recorded == checked);
    RECEIVE(blocked_hello); /* Cooldown elapsed, but a partial frame still needs a new link. */
    CHECK(step() == POLL_TICKS && recorded == checked && !unread);
    recover_and_reject_stale(owner);
}

static void probe_init_unwind(void)
{
    fail_thread_startup = true;
    CHECK(secure_tx_init() == -RT_EIO);
    CHECK(!worker_thread && !wake_callback && bp_secure_generation() == 0);
    fail_thread_startup = false;
    /* The following successful init checks that the guard and both hints
     * were detached, since the fakes reject reinitializing live objects. */
}

int main(int argc, char **argv)
{
    static const struct { const char *name; void (*run)(uint32_t); } cases[] = {
        {"aggregate", aggregate}, {"deadline-wrap", deadline_wrap}, {"full-queue", full_queue},
        {"fifo-backpressure", fifo_backpressure}, {"rx-priority", rx_priority},
        {"flush-wait", flush_wait}, {"revoke-before-start", revoke_before_start},
        {"revoke-during-flush", revoke_during_flush},
        {"revoke-during-backpressure", revoke_during_backpressure}, {"short-uart", short_uart},
        {"rx-budget", rx_budget}, {"usb-queued", usb_queued},
        {"usb-before-start", usb_before_start}, {"data-write-unlocked", data_write_unlocked},
        {"close-full-queue", close_full_queue}, {"close-shared-budget", close_shared_budget},
        {"close-drained", close_drained}, {"idle-tx", idle_tx}, {"idle-rx", idle_rx},
        {"idle-disabled", idle_disabled}, {"init-unwind", aggregate},
    };
    CHECK(argc == 2);
    for (size_t i = 0; i < sizeof(cases) / sizeof(cases[0]); ++i)
    {
        if (strcmp(argv[1], cases[i].name) != 0)
            continue;
        if (strcmp(argv[1], "init-unwind") == 0)
            probe_init_unwind();
        if (cases[i].run == deadline_wrap || cases[i].run == flush_wait ||
            cases[i].run == close_full_queue || cases[i].run == idle_tx)
            fixture_tick = UINT32_MAX - 1;
        CHECK(secure_tx_init() == RT_EOK);
        probe_worker_wait();
        cases[i].run(open_session(true));
        CHECK(recorded == checked && !irq_depth && !mutexes_held);
        printf("PASS %s\n", argv[1]);
        return 0;
    }
    fprintf(stderr, "unknown case: %s\n", argv[1]);
    return EXIT_FAILURE;
}
