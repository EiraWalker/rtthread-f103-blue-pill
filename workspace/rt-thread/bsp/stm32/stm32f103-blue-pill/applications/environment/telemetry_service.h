/* SPDX-License-Identifier: Apache-2.0 */
#ifndef BLUEPILL_TELEMETRY_SERVICE_H
#define BLUEPILL_TELEMETRY_SERVICE_H

#include <rtthread.h>

/* Thread-only. After disable returns, no further send can start until enabled. */
rt_err_t telemetry_service_set_enabled(rt_bool_t enabled);
rt_bool_t telemetry_service_is_enabled(void);

#endif
