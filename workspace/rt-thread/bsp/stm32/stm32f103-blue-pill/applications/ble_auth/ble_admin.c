/* SPDX-License-Identifier: Apache-2.0 */
#include <rtthread.h>
#include <finsh.h>
#include "auth_protocol.h"
#include "dx32_ble.h"
#include "local_console.h"
#include "secure_transport.h"

#define DISCONNECT_FLUSH_MS 100
#define KEY_INPUT_MS 60000

static const char key_input_prompt[] = "ble: enter 64 hex digits, then Enter (hidden); Ctrl+C cancels\n";

static int hex_nibble(int c)
{
    if (c >= '0' && c <= '9')
        return c - '0';
    if (c >= 'a' && c <= 'f')
        return c - 'a' + 10;
    if (c >= 'A' && c <= 'F')
        return c - 'A' + 10;
    return -1;
}

static int report_config_result(int result)
{
    if (result == RT_EOK)
        rt_kprintf("ble: configuration saved\n");
    else
        rt_kprintf("ble: rejected; configuration not saved\n");
    return result;
}

static int read_key(bool confirm)
{
    uint8_t key[32] = {0};
    unsigned int count = 0;
    bool valid = true, skip_lf = false, declined = false;
    int answer = -1;
    rt_tick_t started = rt_tick_get();
    int result = -RT_EINVAL;
    int delimiter = -1;

    bp_secure_local_input(true);
    if (confirm)
        rt_kprintf("ble: replace existing key? (y/n)\n");
    else
        rt_kprintf("ble: enter 64 hex digits for initial PSK, then Enter (hidden); Ctrl+C cancels\n");
    while ((rt_tick_t)(rt_tick_get() - started) < rt_tick_from_millisecond(KEY_INPUT_MS))
    {
        int c = bp_console_secret_byte();
        int nibble;
        if (c == -2 || c == 3)
            break;
        if (c < 0)
        {
            rt_thread_mdelay(1);
            continue;
        }
        if (skip_lf)
        {
            skip_lf = false;
            if (c == '\n')
                continue;
        }
        if (c == '\r' || c == '\n')
        {
            if (confirm && valid && (answer == 'y' || answer == 'Y') && bp_console_is_local())
            {
                confirm = false;
                skip_lf = c == '\r';
                started = rt_tick_get();
                rt_kprintf("%s", key_input_prompt);
                continue;
            }
            delimiter = c;
            if (confirm)
                declined = true;
            else if (valid && count == 64 && bp_console_is_local())
                result = bp_secure_set_key(key);
            break;
        }
        if (confirm)
        {
            if (answer != -1)
                valid = false;
            answer = c;
            continue;
        }
        nibble = hex_nibble(c);
        if (nibble < 0 || count >= 64)
            valid = false;
        else
        {
            key[count / 2] |= (uint8_t)(nibble << (count % 2 ? 0 : 4));
            ++count;
        }
    }
    bp_auth_wipe(key, sizeof(key));
    bp_console_secret_end(delimiter, skip_lf);
    bp_secure_local_input(false);
    if (delimiter < 0)
        rt_kprintf("ble: hidden input canceled; press Enter on the original console to resync\n");
    if (declined)
    {
        rt_kprintf("ble: key replacement canceled\n");
        return RT_EOK;
    }
    return report_config_result(result);
}

enum ble_command
{
    BLE_INVALID = -1,
    BLE_HELP,
    BLE_PROFILE,
    BLE_KEY_SET,
    BLE_KEY_ERASE,
    BLE_KEY_STATUS,
    BLE_MSH_ENABLE,
    BLE_MSH_DISABLE,
    BLE_AUTH_STATUS,
    BLE_DISCONNECT,
};

/* Keep command matching and help in one table. */
static const struct
{
    const char *name;
    const char *description;
} ble_commands[] =
{
    [BLE_HELP]          = {"help",          "Show BLE command help"},
    [BLE_PROFILE]       = {"profile",       "Read manufacturer data (local only)"},
    [BLE_KEY_SET]       = {"key set",       "Set or replace PSK (local only)"},
    [BLE_KEY_ERASE]     = {"key erase",     "Erase PSK"},
    [BLE_KEY_STATUS]    = {"key status",    "Show PSK status"},
    [BLE_MSH_ENABLE]    = {"msh enable",    "Enable BLE MSH"},
    [BLE_MSH_DISABLE]   = {"msh disable",   "Disable BLE MSH"},
    [BLE_AUTH_STATUS]   = {"auth status",   "Show BLE authentication status"},
    [BLE_DISCONNECT]    = {"disconnect",    "Disconnect BLE session"},
};

static void ble_help(void)
{
    rt_kprintf("BLE shell commands:\n");
    for (rt_size_t i = 0; i < sizeof(ble_commands) / sizeof(ble_commands[0]); ++i)
        rt_kprintf("ble %-14s - %s\n", ble_commands[i].name, ble_commands[i].description);
}

static enum ble_command ble_parse_command(int argc, char **argv)
{
    rt_size_t length;

    if (argc == 1)
        return BLE_HELP;
    if (argc != 2 && argc != 3)
        return BLE_INVALID;

    length = rt_strlen(argv[1]);
    for (rt_size_t i = 0; i < sizeof(ble_commands) / sizeof(ble_commands[0]); ++i)
    {
        const char *name = ble_commands[i].name;
        if (rt_strncmp(name, argv[1], length) != 0)
            continue;
        if ((argc == 2 && name[length] == '\0') ||
            (argc == 3 && name[length] == ' ' && rt_strcmp(name + length + 1, argv[2]) == 0))
            return (enum ble_command)i;
    }
    return BLE_INVALID;
}

static int ble(int argc, char **argv)
{
    bool configured, enabled;
    const char *state;
    int result;
    enum ble_command command = ble_parse_command(argc, argv);

    if (command == BLE_HELP || command == BLE_INVALID)
    {
        ble_help();
        return command == BLE_HELP ? RT_EOK : -RT_EINVAL;
    }

    if (command == BLE_AUTH_STATUS)
    {
        bp_secure_status(&configured, &enabled, &state);
        rt_kprintf("ble: MSH %s; auth %s\n", enabled ? "enabled" : "disabled", state);
        return RT_EOK;
    }
    if (command == BLE_DISCONNECT)
    {
        uint32_t owner = bp_console_ble_owner();

        if (!owner && !bp_console_is_local())
            return -RT_EPERM;
        result = bp_secure_close(owner, "ble: session closed\n", DISCONNECT_FLUSH_MS);
        if (!owner)
        {
            if (result == RT_EOK)
                rt_kprintf("ble: radio disconnected\n");
            else if (result == -RT_ETIMEOUT)
                rt_kprintf("ble: disconnect timed out\n");
            else
                rt_kprintf("ble: disconnect failed\n");
        }
        return result;
    }
    switch (command)
    {
    case BLE_PROFILE:
    {
        char hex[BLUEPILL_DX32_MANUFACTURER_HEX_SIZE];
        if (!bp_console_is_local())
        {
            rt_kprintf("ble: profile unavailable while BLE is connected\n");
            return -RT_EPERM;
        }
        result = bluepill_dx32_read_manufacturer(hex);
        if (!bp_console_is_local())
            return -RT_EPERM;
        if (result == RT_EOK)
            rt_kprintf("@PROFILE1 MFG %s\n", hex[0] ? hex : "none");
        else
            rt_kprintf("@PROFILE1 MFG %s\n", result == -RT_EBUSY ? "busy" : "error");
        return result;
    }
    case BLE_KEY_STATUS:
        bp_secure_status(&configured, &enabled, &state);
        rt_kprintf("ble: key %s\n", configured ? "configured" : "not configured");
        return RT_EOK;
    case BLE_KEY_SET:
        if (!bp_console_is_local())
        {
            rt_kprintf("ble: key set requires USB/UART for secure provisioning\n");
            return -RT_EPERM;
        }
        bp_secure_status(&configured, &enabled, &state);
        return read_key(configured);
    case BLE_KEY_ERASE:
        result = bp_secure_erase_key();
        break;
    case BLE_MSH_ENABLE:
        result = bp_secure_set_enabled(true);
        break;
    case BLE_MSH_DISABLE:
        result = bp_secure_set_enabled(false);
        break;
    default:
        return -RT_EINVAL;
    }

    return report_config_result(result);
}
MSH_CMD_EXPORT(ble, Manage authenticated BLE MSH);
