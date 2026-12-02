#include "key_store.h"

#include <assert.h>
#include <setjmp.h>
#include <stdio.h>
#include <string.h>

static uint16_t media[BP_STORE_FLASH_BYTES / 2], saved[BP_STORE_FLASH_BYTES / 2];
static uint8_t key_a[BP_STORE_KEY_BYTES], key_b[BP_STORE_KEY_BYTES];
static bool available = true;
static unsigned calls, cuts, cutoff, erases;
static jmp_buf reset_point;
enum fault { BEFORE, PARTIAL_A, PARTIAL_B, PARTIAL_C, AFTER, ERROR, LIE, MODES };
static enum fault mode;

bool bp_store_flash_available(void) { return available; }
uint16_t bp_store_flash_read(unsigned off)
{
    assert(available && off < sizeof media && off % 2u == 0);
    return media[off / 2u];
}

int bp_store_flash_program(unsigned off, uint16_t value)
{
    assert(bp_store_flash_read(off) == UINT16_MAX && value != UINT16_MAX);
    if (++calls != cutoff)
    {
        media[off / 2u] &= value;
        return 0;
    }
    if (mode == ERROR || mode == LIE)
        return mode == ERROR ? -1 : 0;
    if (mode >= PARTIAL_A && mode <= PARTIAL_C)
    {
        static const uint16_t masks[] = {0x5555u, 0xaaaau, 0x0ff0u};
        media[off / 2u] &= value | masks[mode - PARTIAL_A];
    }
    if (mode == AFTER)
        media[off / 2u] &= value;
    longjmp(reset_point, 1);
}

int bp_store_flash_erase(unsigned off)
{
    unsigned count = BP_STORE_PAGE_BYTES / 2u;
    uint16_t *page = media + off / 2u;
    assert(available && off < sizeof media && off % BP_STORE_PAGE_BYTES == 0);
    ++erases;
    if (++calls != cutoff)
    {
        memset(page, 0xff, BP_STORE_PAGE_BYTES);
        return 0;
    }
    if (mode == ERROR || mode == LIE)
        return mode == ERROR ? -1 : 0;
    for (unsigned i = 0; i < count; ++i)
    {
        /* Start with header; start with retirement/log; or scatter bit erasure. */
        if (mode == AFTER || (mode == PARTIAL_A && i < count / 3u) ||
            (mode == PARTIAL_B && i >= 53u) || (mode == PARTIAL_C && i % 3u == 1u))
            page[i] = UINT16_MAX;
        else if (mode == PARTIAL_C && i % 3u == 2u)
            page[i] |= 0x5555u;
    }
    longjmp(reset_point, 1);
}

static void fresh(void)
{
    cutoff = 0;
    available = true;
    memset(media, 0xff, sizeof media);
    assert(bp_store_boot() == 0);
}

static int provision(void) { return bp_store_set_key(key_a); }
static int rotate(void) { return bp_store_set_key(key_b); }
static int disable(void) { return bp_store_set_enabled(false); }

static void deny(void)
{
    uint8_t got[BP_STORE_KEY_BYTES];
    uint64_t counter = 101;
    memset(got, 0x39, sizeof got);
    assert(bp_store_get(got, &counter) != 0 && counter == 101);
    for (unsigned i = 0; i < sizeof got; ++i)
        assert(got[i] == 0x39);
}

static uint64_t expect_key(const uint8_t key[BP_STORE_KEY_BYTES], uint64_t after)
{
    uint8_t got[BP_STORE_KEY_BYTES];
    uint64_t counter;
    assert(bp_store_enabled() && bp_store_configured());
    assert(bp_store_get(got, &counter) == 0 && counter > after);
    assert(memcmp(got, key, sizeof got) == 0);
    return counter;
}

static unsigned dirty_pages(void)
{
    unsigned dirty = 0;
    for (unsigned p = 0; p < BP_STORE_FLASH_BYTES; p += BP_STORE_PAGE_BYTES)
        for (unsigned j = p; j < p + BP_STORE_PAGE_BYTES; j += 2u)
            if (bp_store_flash_read(j) != UINT16_MAX)
            {
                ++dirty;
                break;
            }
    return dirty;
}

static void inject(int (*action)(void), unsigned index, enum fault f)
{
    calls = 0;
    cutoff = index;
    mode = f;
    if (setjmp(reset_point) == 0)
    {
        assert(action() != 0);
        assert(f == ERROR || f == LIE);
        assert(!bp_store_enabled() && !bp_store_configured());
        deny();
    }
    else
        assert(f < ERROR);
    assert(calls == index);
    cutoff = 0;
    ++cuts;
}

enum scenario { FIRST, BOOT, ROTATE, DISABLE, ERASE, ROLLOVER };

static void restore(enum scenario scenario, uint64_t *prior)
{
    memcpy(media, saved, sizeof media);
    if (scenario != ROLLOVER)
    {
        assert(bp_store_boot() == 0);
        if (scenario != FIRST)
            *prior = expect_key(key_a, 0);
    }
    calls = 0;
}

static void sweep(enum scenario scenario, int (*action)(void), uint64_t prior)
{
    unsigned operations;
    restore(scenario, &prior);
    assert(action() == 0);
    operations = calls;
    assert(operations > 0);
    for (unsigned op = 1; op <= operations; ++op)
        for (enum fault f = BEFORE; f < MODES; ++f)
        {
            uint8_t got[BP_STORE_KEY_BYTES];
            uint64_t counter;
            /* The final two operations retire and erase the predecessor.
             * From its retirement attempt onwards the old state must not return. */
            bool committed = (scenario == ROTATE || scenario == DISABLE || scenario == ERASE) &&
                (op >= operations - 1u || (op == operations - 2u && f == AFTER));
            restore(scenario, &prior);
            inject(action, op, f);
            assert(bp_store_boot() == 0);
            assert(dirty_pages() <= 1);
            if (scenario == FIRST)
            {
                deny();
                if (bp_store_configured())
                {
                    assert(bp_store_set_enabled(true) == 0);
                    expect_key(key_a, 0);
                }
            }
            else if (scenario == DISABLE || scenario == ERASE)
            {
                if (bp_store_enabled())
                {
                    assert(!committed);
                    expect_key(key_a, prior);
                }
                else
                {
                    assert(bp_store_configured() == (scenario == DISABLE));
                    deny();
                    if (scenario == ERASE)
                        assert(provision() == 0);
                    assert(bp_store_set_enabled(true) == 0);
                    expect_key(key_a, prior);
                }
            }
            else
            {
                assert(bp_store_get(got, &counter) == 0 && counter > prior);
                if (committed || (scenario == ROTATE && memcmp(got, key_a, sizeof got) != 0))
                    assert(memcmp(got, key_b, sizeof got) == 0);
                else
                    assert(memcmp(got, key_a, sizeof got) == 0);
            }
        }
    printf("scenario %u: %u faults across %u flash operations\n", (unsigned)scenario, operations * MODES, operations);
}

static void test_sweeps(void)
{
    unsigned rolls = 0, last_erase;
    uint64_t prior, previous = 0;
    fresh();
    memcpy(saved, media, sizeof media);
    sweep(FIRST, provision, 0);
    fresh();
    assert(provision() == 0 && bp_store_set_enabled(true) == 0);
    memcpy(saved, media, sizeof media);
    sweep(BOOT, bp_store_boot, 0);
    sweep(ROTATE, rotate, 0);
    sweep(DISABLE, disable, 0);
    sweep(ERASE, bp_store_erase_key, 0);

    memcpy(media, saved, sizeof media);
    assert(bp_store_boot() == 0);
    prior = expect_key(key_a, 0);
    last_erase = erases;
    /* Detect rollover via the media seam; exercise a full physical ring wrap. */
    for (unsigned i = 0; i < 2000 && rolls < BP_STORE_PAGE_COUNT; ++i)
    {
        previous = prior;
        memcpy(saved, media, sizeof media);
        assert(bp_store_boot() == 0);
        prior = expect_key(key_a, previous);
        if (erases != last_erase)
        {
            assert(dirty_pages() == 1);
            last_erase = erases;
            ++rolls;
        }
    }
    assert(rolls == BP_STORE_PAGE_COUNT);
    sweep(ROLLOVER, bp_store_boot, previous);
}

static void test_recovery_after_second_cut(void)
{
    for (unsigned first = 0; first <= 1; ++first)
    {
        uint64_t prior = 0;
        fresh();
        if (!first)
        {
            assert(provision() == 0 && bp_store_set_enabled(true) == 0);
            prior = expect_key(key_a, 0);
        }
        inject(first ? provision : rotate, 16, PARTIAL_A);
        inject(bp_store_boot, 1, PARTIAL_C); /* Erasing interrupted prepare. */
        assert(bp_store_boot() == 0 && dirty_pages() == (first ? 0u : 1u));
        if (first)
            deny();
        else
            expect_key(key_a, prior);
    }
}

/* Raw offsets are only for malformed media fixtures, not success assertions. */
enum { PAGE_WORDS = BP_STORE_PAGE_BYTES / 2u, COMMIT = 52, RETIRE = 53, LOG = 54 };

static void unavailable(void)
{
    unsigned before = calls;
    assert(bp_store_boot() != 0);
    assert(!bp_store_enabled() && !bp_store_configured());
    assert(provision() != 0 && bp_store_erase_key() != 0);
    assert(bp_store_set_enabled(true) != 0 && disable() != 0);
    deny();
    assert(calls == before);
}

static void test_integrity(void)
{
    uint64_t prior;
    uint16_t *active = media + PAGE_WORDS;
    fresh();
    available = false;
    unavailable();
    fresh();
    media[3u * PAGE_WORDS] = 0;
    unavailable();
    fresh();
    assert(provision() == 0 && bp_store_set_enabled(true) == 0);
    memcpy(saved, media, sizeof media);
    active[20] ^= 1u; /* PSK complement mismatch. */
    deny();
    unavailable();
    memcpy(media, saved, sizeof media);
    active[4] ^= 0x80u; /* Counter base complement mismatch. */
    unavailable();
    memcpy(media, saved, sizeof media);
    active[COMMIT] = UINT16_MAX;
    unavailable();
    memcpy(media, saved, sizeof media);
    active[RETIRE] = 0x7fffu;
    unavailable();
    memcpy(media, saved, sizeof media);
    active[LOG + 1] = 0; /* Commit without intent. */
    unavailable();
    memcpy(media, saved, sizeof media);
    active[LOG + 2] = 0; /* Hole in the spent prefix. */
    unavailable();
    memcpy(media, saved, sizeof media);
    media[3u * PAGE_WORDS] = 0; /* Neither neighbor of page 1. */
    unavailable();
    memcpy(media, saved, sizeof media);
    assert(bp_store_boot() == 0);
    prior = expect_key(key_a, 0);
    active[LOG + 1] = UINT16_MAX; /* Missing commit alone never reuses a spent slot. */
    deny(); /* The running instance detects loss of its published marker. */
    assert(!bp_store_enabled());
    assert(bp_store_boot() == 0);
    expect_key(key_a, prior);
    memcpy(media, saved, sizeof media);
    for (unsigned i = 0; i < 4; ++i)
    {
        active[(2u + i) * 2u] = UINT16_MAX;
        active[(2u + i) * 2u + 1u] = 0;
        active[(6u + i) * 2u] = i == 0 ? UINT16_MAX - 1u : UINT16_MAX;
        active[(6u + i) * 2u + 1u] = i == 0 ? 1u : 0;
    }
    unavailable(); /* An intact UINT64_MAX snapshot cannot advance safely. */
}

static void test_invalid_successor_never_revives_old_key(void)
{
    unsigned operations;
    fresh();
    assert(provision() == 0 && bp_store_set_enabled(true) == 0);
    memcpy(saved, media, sizeof media);
    calls = 0;
    assert(bp_store_erase_key() == 0);
    operations = calls;

    for (unsigned damage = 0; damage < 2; ++damage)
    {
        memcpy(media, saved, sizeof media);
        assert(bp_store_boot() == 0);
        /* The tombstone has committed at both boundaries; the old key is
         * still in Flash, before retire on the first pass. */
        inject(bp_store_erase_key, operations - 1u + damage, BEFORE);
        assert(dirty_pages() == 2);
        if (damage == 0)
            media[2u * PAGE_WORDS + 20] ^= 1u;
        else
            media[2u * PAGE_WORDS + COMMIT] = UINT16_MAX;
        unavailable();
    }
}

int main(void)
{
    for (unsigned i = 0; i < BP_STORE_KEY_BYTES; ++i)
    {
        key_a[i] = (uint8_t)(i * 7u + 3u);
        key_b[i] = (uint8_t)(i * 11u + 23u);
    }
    test_integrity();
    test_recovery_after_second_cut();
    test_invalid_successor_never_revives_old_key();
    test_sweeps();
    printf("store passed: %u injected faults\n", cuts);
    return 0;
}
