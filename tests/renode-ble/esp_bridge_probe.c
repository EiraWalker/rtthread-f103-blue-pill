/* SPDX-License-Identifier: Apache-2.0 */
/* Host-side NimBLE boundary for the real ESP-IDF DX32 bridge. The fixture
 * provides only SDK stubs; dx32_bridge.c is separately linked by the build. */
#define main esp_fixture_main
#include "dx32_contract.c"
#undef main
#include <stdlib.h>
#ifdef _WIN32
#include <fcntl.h>
#include <io.h>
#endif

static void connect_and_subscribe(void)
{
    const struct ble_gatt_error ok = {.status = 0};
    const struct ble_gatt_error end = {.status = BLE_HS_EDONE};
    const struct ble_gatt_svc service = {10, 19, BLE_UUID16_INIT(0xffe0)};
    const struct ble_gatt_chr tx = {11, 12, BLE_GATT_CHR_PROP_WRITE, BLE_UUID16_INIT(0xffe1)};
    const struct ble_gatt_chr rx = {13, 14, BLE_GATT_CHR_PROP_NOTIFY, BLE_UUID16_INIT(0xffe2)};
    const struct ble_gatt_chr next = {17, 18, 0, BLE_UUID16_INIT(0x2a00)};
    const struct ble_gatt_dsc cccd = {15, BLE_UUID16_INIT(0x2902)};
    struct ble_gatt_attr attr = {.handle = 15};
    struct ble_gap_event connection = {.type = BLE_GAP_EVENT_CONNECT,
                                       .connect = {.status = 0, .conn_handle = 7}};


    /* The physical operator can explicitly opt into the unencrypted bench path.
     * Fake GAP values deliberately never look authenticated. */
    assert(dx32_bridge_start("C2:12:AB:00:01:FE", true, true) == 0);
    drain();
    assert(leased && dialing && !connected && !dx32_bridge_ready());
    dialing = false;
    connected = true;
    gap.fn(&connection, gap.arg);
    drain();
    assert(svc.fn);
    svc.fn(link, &ok, &service, svc.arg);
    svc.fn(link, &end, NULL, svc.arg);
    drain();
    assert(chr.fn);
    chr.fn(link, &ok, &tx, chr.arg);
    chr.fn(link, &ok, &rx, chr.arg);
    chr.fn(link, &ok, &next, chr.arg);
    chr.fn(link, &end, NULL, chr.arg);
    drain();
    assert(dsc.fn);
    dsc.fn(link, &ok, 14, &cccd, dsc.arg);
    dsc.fn(link, &end, 14, NULL, dsc.arg);
    drain();
    assert(!dx32_bridge_ready() && wr.fn && wr.handle == 15);
    ble_gatt_attr_fn *sub = wr.fn;
    wr.fn = NULL;
    sub(link, &ok, &attr, wr.arg);
    drain();
    assert(dx32_bridge_ready());
}

static void disconnect(void)
{
    struct ble_gap_event event = {.type = BLE_GAP_EVENT_DISCONNECT};
    event.disconnect.conn.conn_handle = link;
    event.disconnect.conn.peer_ota_addr = actual;
    connected = false;
    gap.fn(&event, gap.arg);
    drain();
    assert(!dx32_bridge_ready() && !dx32_bridge_active());
}

static void transmit(const char *text)
{
    const size_t len = strlen(text);
    for (size_t pos = 0; pos < len;) {
        const int sent = dx32_bridge_write((const uint8_t *)text + pos, len - pos, 100);
        assert(sent > 0 && (size_t)sent <= len - pos);
        pos += (size_t)sent;
    }
}

static void interop_notify(const uint8_t *data, size_t length)
{
    struct os_mbuf om = {.bytes = data, .len = length};
    struct ble_gap_event event = {.type = BLE_GAP_EVENT_NOTIFY_RX,
                                  .notify_rx = {.conn_handle = 7, .attr_handle = 14, .om = &om}};
    gap.fn(&event, gap.arg);
    drain();
}

static void receive(FILE *source)
{
    uint8_t data[20], output_data[7];
    for (int n = fgetc(source); n != EOF; n = fgetc(source)) {
        if (n == 0) {
            disconnect();
            assert(dx32_bridge_read(output_data, sizeof(output_data), 0) <= 0);
            connect_and_subscribe();
        } else {
            int length = n & 0x7f;
            assert(length > 0 && length <= (int)sizeof(data) &&
                   fread(data, 1, (size_t)length, source) == (size_t)length);
            interop_notify(data, (size_t)length);
            if (n & 0x80)
                continue; /* Leave a fragment pending to prove disconnect clears it. */
            int count;
            while ((count = dx32_bridge_read(output_data, sizeof(output_data), 0)) > 0)
                assert(fwrite(output_data, 1, (size_t)count, stdout) == (size_t)count);
            assert(count == 0);
        }
    }
    assert(!ferror(source));
}

int main(int argc, char **argv)
{
#ifdef _WIN32
    assert(_setmode(_fileno(stdout), _O_BINARY) >= 0);
#endif
    assert(argc == 2 || argc == 3);
    /* Exercise the fixture's startup path first; newer versions deliberately
     * fail the first timer allocation before enabling successful connects. */
    address_lease_cancel();
    connect_and_subscribe();
    if (!strcmp(argv[1], "request")) {
        auto_respond = true;
        transmit(argc == 3 ? argv[2] : "air ble status\r");
        assert(write_count > 0);
        assert(fwrite(output, 1, output_len, stdout) == output_len);
    } else {
        assert(!strcmp(argv[1], "notifications") && argc == 3);
        FILE *source = fopen(argv[2], "rb");
        assert(source);
        receive(source);
        assert(fclose(source) == 0);
    }
    disconnect();
    return fflush(stdout) == 0 ? 0 : EXIT_FAILURE;
}
