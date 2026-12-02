#include "key_store.h"

/* Four-page ring, normally with exactly one live page. A successor publishes
 * a full snapshot before its predecessor is retired and erased. No operation
 * exposes the successor until that erase verifies, so a retired key is not
 * left in a second page after success. The physical next/previous page roles
 * are distinct, even across wrap, including after a torn predecessor erase.
 *
 * A snapshot consists of (word, complement) pairs in little-endian word
 * order, a commit halfword, then a retirement halfword. Two halfwords per
 * boot slot represent intent and commit; a torn write spends the slot rather
 * than permitting reuse. Snapshot installation also spends a counter value.
 */
enum
{
    W_MAGIC = 0, W_FLAGS = 1, W_BASE = 2, W_PARENT = 6, W_KEY = 10,
    SNAP_WORDS = W_KEY + BP_STORE_KEY_BYTES / 2u,
    COMMIT_OFF = SNAP_WORDS * 4u, RETIRED_OFF = COMMIT_OFF + 2u,
    LOG_OFF = RETIRED_OFF + 2u, LOG_SLOTS = (BP_STORE_PAGE_BYTES - LOG_OFF) / 4u,
    MAGIC = 0xb172u, SNAP_COMMIT = 0xfffeu,
    CONFIGURED = 1u, ENABLED = 2u
};

struct snapshot
{
    uint64_t base;
    uint64_t parent;
    unsigned page;
    uint16_t flags;
};

static struct snapshot active;
static uint64_t counter;
static unsigned slots_used;
static bool ready;

static unsigned page_off(unsigned page) { return page * BP_STORE_PAGE_BYTES; }
static unsigned next_page(unsigned page) { return (page + 1u) % BP_STORE_PAGE_COUNT; }

static bool blank(unsigned begin, unsigned end)
{
    for (; begin < end; begin += 2u)
        if (bp_store_flash_read(begin) != UINT16_MAX)
            return false;
    return true;
}

static int program(unsigned offset, uint16_t value)
{
    if (bp_store_flash_read(offset) != UINT16_MAX)
        return -1;
    if (value != UINT16_MAX && bp_store_flash_program(offset, value) != 0)
        return -1;
    return bp_store_flash_read(offset) == value ? 0 : -1;
}

static int erase(unsigned page)
{
    unsigned begin = page_off(page);
    return bp_store_flash_erase(begin) == 0 &&
           blank(begin, begin + BP_STORE_PAGE_BYTES) ? 0 : -1;
}

static uint16_t counter_word(uint64_t n, unsigned word)
{
    return (uint16_t)(n >> (word * 16u));
}

static uint16_t magic(unsigned page)
{
    return (uint16_t)(MAGIC + page);
}

static bool valid_flags(uint16_t flags)
{
    return flags == 0 || flags == CONFIGURED || flags == (CONFIGURED | ENABLED);
}

static bool read_snapshot(unsigned page, struct snapshot *s)
{
    unsigned begin = page_off(page);
    s->base = 0;
    s->parent = 0;
    s->page = page;
    s->flags = 0;
    for (unsigned i = 0; i < SNAP_WORDS; ++i)
    {
        uint16_t v = bp_store_flash_read(begin + i * 4u);
        uint16_t inv = bp_store_flash_read(begin + i * 4u + 2u);
        if ((v ^ inv) != UINT16_MAX)
            return false;
        if (i == W_MAGIC && v != magic(page))
            return false;
        if (i == W_FLAGS)
        {
            if (!valid_flags(v))
                return false;
            s->flags = v;
        }
        else if (i >= W_BASE && i < W_PARENT)
            s->base |= (uint64_t)v << ((i - W_BASE) * 16u);
        else if (i >= W_PARENT && i < W_KEY)
            s->parent |= (uint64_t)v << ((i - W_PARENT) * 16u);
        else if (i >= W_KEY && !(s->flags & CONFIGURED) && v != 0)
            return false;
    }
    if (s->parent == 0)
        return s->base == 1 && page == 0 && s->flags == CONFIGURED;
    return s->base > s->parent && s->base - s->parent <= LOG_SLOTS + 1u;
}

static bool snapshot_matches(const struct snapshot *expected)
{
    struct snapshot found;
    return bp_store_flash_read(page_off(expected->page) + COMMIT_OFF) == SNAP_COMMIT &&
           read_snapshot(expected->page, &found) && found.base == expected->base &&
           found.parent == expected->parent && found.flags == expected->flags;
}

static int commit(const struct snapshot *s)
{
    /* One programmed bit minimizes the commit ambiguity. If still erased at
     * restart, a fully checked staged body can be committed, never exposed raw.
     */
    return program(page_off(s->page) + COMMIT_OFF, SNAP_COMMIT) == 0 &&
           snapshot_matches(s) ? 0 : -1;
}

static void read_key(unsigned page, uint8_t key[BP_STORE_KEY_BYTES])
{
    unsigned begin = page_off(page) + W_KEY * 4u;
    for (unsigned i = 0; i < BP_STORE_KEY_BYTES; i += 2u)
    {
        uint16_t v = bp_store_flash_read(begin + i * 2u);
        key[i] = (uint8_t)v;
        key[i + 1u] = (uint8_t)(v >> 8u);
    }
}

static int scan_slots(unsigned page, unsigned *used)
{
    unsigned begin = page_off(page) + LOG_OFF;
    *used = 0;
    for (unsigned i = 0; i < LOG_SLOTS; ++i)
    {
        uint16_t intent = bp_store_flash_read(begin + i * 4u);
        uint16_t mark = bp_store_flash_read(begin + i * 4u + 2u);
        if (intent == UINT16_MAX && mark == UINT16_MAX)
            continue;
        if (*used != i || intent == UINT16_MAX || (intent != 0 && mark != UINT16_MAX))
            return -1;
        ++*used;
    }
    return 0;
}

static bool page_is_live(const struct snapshot *s)
{
    return snapshot_matches(s) && bp_store_flash_read(page_off(s->page) + RETIRED_OFF) == UINT16_MAX;
}

static bool verify_published(void)
{
    unsigned used, last;
    if (!page_is_live(&active) || scan_slots(active.page, &used) != 0 || used != slots_used)
        return false;
    if (used == 0)
        return true; /* Rotation published the snapshot's own counter. */
    last = page_off(active.page) + LOG_OFF + (used - 1u) * 4u;
    return bp_store_flash_read(last) == 0 && bp_store_flash_read(last + 2u) == 0;
}

static int retire(unsigned page)
{
    unsigned off = page_off(page) + RETIRED_OFF;
    /* Any nonblank retirement word means this page cannot stand alone. It
     * may be torn from programming, or from an already-started page erase.
     */
    if (bp_store_flash_read(off) == UINT16_MAX && program(off, 0) != 0)
        return -1;
    return erase(page);
}

static bool pair_fits(uint16_t v, uint16_t inv, uint16_t expected)
{
    return (v & expected) == expected && (inv | expected) == UINT16_MAX;
}

/* Examine a proposed first page or the expected successor with no commit.
 * Only a valid prepared body is rolled forward. Other bodies must be
 * compatible with a torn prepare or interrupted erase of one. Erase can
 * punch holes in a staged prefix, but cannot clear another Flash bit.
 */
static int recover_prepare(unsigned page, uint64_t base, uint64_t parent,
                           struct snapshot *s, bool *promoted)
{
    unsigned begin = page_off(page), end = begin + BP_STORE_PAGE_BYTES;
    uint16_t flags = CONFIGURED;
    bool incomplete = false;
    *promoted = false;
    if (!blank(begin + COMMIT_OFF, end))
        return -1;
    if (read_snapshot(page, s))
    {
        if (s->base != base || s->parent != parent || commit(s) != 0)
            return -1;
        *promoted = true;
        return 0;
    }
    for (unsigned i = 0; i < SNAP_WORDS; ++i)
    {
        unsigned off = begin + i * 4u;
        uint16_t v = bp_store_flash_read(off);
        uint16_t inv = bp_store_flash_read(off + 2u);
        if ((v | inv) != UINT16_MAX)
            return -1;
        if (i == W_MAGIC && !pair_fits(v, inv, magic(page)))
            return -1;
        if (i == W_FLAGS)
        {
            if (!pair_fits(v, inv, CONFIGURED) && (parent == 0 ||
                (!pair_fits(v, inv, 0) && !pair_fits(v, inv, CONFIGURED | ENABLED))))
                return -1;
            if ((v ^ inv) == UINT16_MAX)
                flags = v;
        }
        else if (i >= W_BASE && i < W_PARENT && !pair_fits(v, inv, counter_word(base, i - W_BASE)))
            return -1;
        else if (i >= W_PARENT && i < W_KEY && !pair_fits(v, inv, counter_word(parent, i - W_PARENT)))
            return -1;
        else if (i >= W_KEY && !(flags & CONFIGURED) && !pair_fits(v, inv, 0))
            return -1;
        incomplete |= (v ^ inv) != UINT16_MAX;
    }
    return incomplete ? erase(page) : -1;
}

static int load(bool *found)
{
    struct snapshot committed[2], s;
    unsigned count = 0, dirty = 0;
    bool promoted;
    *found = false;
    for (unsigned p = 0; p < BP_STORE_PAGE_COUNT; ++p)
    {
        unsigned begin = page_off(p);
        if (blank(begin, begin + BP_STORE_PAGE_BYTES))
            continue;
        dirty |= 1u << p;
        if (bp_store_flash_read(begin + COMMIT_OFF) == SNAP_COMMIT && read_snapshot(p, &s))
        {
            if (count == 2)
                return -1;
            committed[count++] = s;
        }
    }
    if (count == 0)
    {
        if (dirty == 0)
            return 0;
        if (dirty != 1u || recover_prepare(0, 1, 0, &s, &promoted) != 0)
            return -1;
        if (!promoted)
            return 0;
        active = s;
    }
    else if (count == 1)
        active = committed[0];
    else
    {
        struct snapshot *newer = &committed[committed[0].base > committed[1].base ? 0 : 1];
        struct snapshot *older = &committed[newer == &committed[0] ? 1 : 0];
        unsigned old_end = page_off(older->page) + BP_STORE_PAGE_BYTES;
        /* A torn predecessor erase may remove some of its counter slots.
         * It cannot create any slot beyond the successor's asserted parent
         * high-water mark, and no other dirty page is expected now.
         */
        if (dirty != ((1u << newer->page) | (1u << older->page)) ||
            next_page(older->page) != newer->page || newer->parent != older->base ||
            !blank(page_off(newer->page) + RETIRED_OFF, page_off(newer->page) + BP_STORE_PAGE_BYTES) ||
            !blank(page_off(older->page) + LOG_OFF + (unsigned)(newer->base - older->base - 1u) * 4u, old_end) ||
            retire(older->page) != 0)
            return -1;
        active = *newer;
        dirty = 1u << active.page;
    }

    if (bp_store_flash_read(page_off(active.page) + RETIRED_OFF) != UINT16_MAX ||
        scan_slots(active.page, &slots_used) != 0 || UINT64_MAX - active.base < slots_used)
        return -1;
    counter = active.base + slots_used;
    dirty &= ~(1u << active.page);
    if (dirty != 0)
    {
        unsigned next = next_page(active.page);
        unsigned prev = (active.page + BP_STORE_PAGE_COUNT - 1u) % BP_STORE_PAGE_COUNT;
        if (dirty == (1u << prev) && active.parent != 0 && slots_used == 0)
        {
            if (erase(prev) != 0)
                return -1;
        }
        else if (dirty == (1u << next) && counter != UINT64_MAX)
        {
            if (recover_prepare(next, counter + 1u, active.base, &s, &promoted) != 0)
                return -1;
            if (promoted)
            {
                if (retire(active.page) != 0)
                    return -1;
                active = s;
                counter = s.base;
                slots_used = 0;
            }
        }
        else
            return -1;
    }
    *found = true;
    return 0;
}

/* Rotate for key/flag changes or when the current counter log is full. A
 * NULL key on configured-to-configured transitions copies the current key
 * directly from validated flash; no retained RAM copy is needed.
 */
static int rotate(uint16_t flags, const uint8_t *key)
{
    struct snapshot s = {0};
    unsigned begin;
    bool valid = active.base == 0 || (ready ? verify_published() : page_is_live(&active));
    ready = false;
    if (!valid || counter == UINT64_MAX)
        return -1;
    s.base = counter + 1u;
    s.parent = active.base;
    s.page = active.base == 0 ? 0 : next_page(active.page);
    s.flags = flags;
    begin = page_off(s.page);
    if (!blank(begin, begin + BP_STORE_PAGE_BYTES))
        return -1;
    for (unsigned i = 0; i < SNAP_WORDS; ++i)
    {
        uint16_t v = 0;
        if (i == W_MAGIC)
            v = magic(s.page);
        else if (i == W_FLAGS)
            v = flags;
        else if (i < W_PARENT)
            v = counter_word(s.base, i - W_BASE);
        else if (i < W_KEY)
            v = counter_word(s.parent, i - W_PARENT);
        else if (flags & CONFIGURED)
        {
            unsigned j = (i - W_KEY) * 2u;
            v = key != 0 ? (uint16_t)(key[j] | ((uint16_t)key[j + 1u] << 8u)) :
                bp_store_flash_read(page_off(active.page) + i * 4u);
        }
        if (program(begin + i * 4u, v) != 0 ||
            program(begin + i * 4u + 2u, (uint16_t)(v ^ UINT16_MAX)) != 0)
            return -1;
    }
    if (commit(&s) != 0 || (active.base != 0 && retire(active.page) != 0))
        return -1;
    active = s;
    counter = s.base;
    slots_used = 0;
    ready = true;
    return 0;
}

int bp_store_boot(void)
{
    bool found;
    unsigned offset;
    ready = false;
    active = (struct snapshot){0};
    counter = 0;
    slots_used = 0;
    if (!bp_store_flash_available() || load(&found) != 0)
        return -1;
    if (found)
    {
        if (counter == UINT64_MAX)
            return -1;
        if (slots_used == LOG_SLOTS)
            return rotate(active.flags, 0);
        offset = page_off(active.page) + LOG_OFF + slots_used * 4u;
        if (program(offset, 0) != 0 || program(offset + 2u, 0) != 0)
            return -1;
        ++slots_used;
        ++counter;
    }
    ready = true;
    return 0;
}

int bp_store_set_key(const uint8_t key[32])
{
    if (!ready || key == 0)
        return -1;
    return rotate(CONFIGURED | (active.flags & ENABLED), key);
}

int bp_store_erase_key(void)
{
    if (!ready)
        return -1;
    return active.flags & CONFIGURED ? rotate(0, 0) : 0;
}

int bp_store_set_enabled(bool enabled)
{
    uint16_t flags;
    if (!ready || (enabled && !(active.flags & CONFIGURED)))
        return -1;
    flags = enabled ? active.flags | ENABLED : active.flags & (uint16_t)~ENABLED;
    return flags == active.flags ? 0 : rotate(flags, 0);
}

bool bp_store_configured(void) { return ready && (active.flags & CONFIGURED); }
bool bp_store_enabled(void) { return ready && (active.flags & ENABLED); }

int bp_store_get(uint8_t key[32], uint64_t *boot)
{
    if (!bp_store_enabled() || key == 0 || boot == 0)
        return -1;
    if (!verify_published())
    {
        ready = false;
        return -1;
    }
    read_key(active.page, key);
    *boot = counter;
    return 0;
}
