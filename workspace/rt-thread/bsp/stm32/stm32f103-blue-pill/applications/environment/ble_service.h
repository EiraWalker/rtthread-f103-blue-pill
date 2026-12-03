/* SPDX-License-Identifier: Apache-2.0 */
#ifndef BLUEPILL_BLE_SERVICE_H
#define BLUEPILL_BLE_SERVICE_H

#include <rtthread.h>

struct env_snapshot;
/* Encode and write one complete snapshot. UART success is not BLE delivery. */
rt_err_t ble_service_send_snapshot(const struct env_snapshot *snapshot);

#endif
