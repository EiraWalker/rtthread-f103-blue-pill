/* Test-only Renode AHT20 fixture control. Never include in production firmware. */
#ifndef BLUE_PILL_RENODE_AHT20_CONTROL_H
#define BLUE_PILL_RENODE_AHT20_CONTROL_H

#include <stdint.h>

#define RENODE_AHT20_BASE UINT32_C(0x60000000)
#define RENODE_AHT20_ID UINT32_C(0x00414854)
#define RENODE_AHT20_REG(offset) (*(volatile uint32_t *)(uintptr_t)(RENODE_AHT20_BASE + (offset)))

#define RENODE_AHT20_SCENARIO       RENODE_AHT20_REG(0x00) /* RW: resets sensor state and observations on write */
#define RENODE_AHT20_TRIGGER_COUNT  RENODE_AHT20_REG(0x04) /* R: accepted AC 33 00 writes; W: 0 clears observations */
#define RENODE_AHT20_BUS_FLAGS      RENODE_AHT20_REG(0x08) /* RO: active and protocol/configuration fault bits */
#define RENODE_AHT20_ID_REG         RENODE_AHT20_REG(0x0c) /* RO: fixture identity */
#define RENODE_AHT20_ADDRESS_NACKS  RENODE_AHT20_REG(0x10) /* RO: rejected address transactions */
#define RENODE_AHT20_STATUS_READS   RENODE_AHT20_REG(0x14) /* RO: read transactions before a trigger */
#define RENODE_AHT20_FRAME_READS    RENODE_AHT20_REG(0x18) /* RO: read transactions after a trigger */
#define RENODE_AHT20_CLEAR          RENODE_AHT20_REG(0x1c) /* WO: write 1 to clear observations only */
#define RENODE_AHT20_BUS_ACTIVE UINT32_C(0x01)
#define RENODE_AHT20_BUS_FAULT UINT32_C(0x02)

enum renode_aht20_scenario
{
    RENODE_AHT20_READY = 0,       /* 22.64 C / 24.51 %RH; first poll busy */
    RENODE_AHT20_ABSENT = 1,      /* no ACK */
    RENODE_AHT20_BAD_CRC = 2,     /* corrupted measurement CRC */
    RENODE_AHT20_HOLD_SCL = 3,
    RENODE_AHT20_ALWAYS_BUSY = 4, /* all post-trigger polls busy */
    RENODE_AHT20_UNCALIBRATED = 5,
    RENODE_AHT20_COLD = 6,        /* -12.50 C / 75.00 %RH; first poll busy */
    RENODE_AHT20_INITIALLY_BUSY = 7,
    RENODE_AHT20_NACK_TRIGGER = 8,
    RENODE_AHT20_NACK_FRAME = 9,
    RENODE_AHT20_HOLD_SDA = 10
};

#endif
