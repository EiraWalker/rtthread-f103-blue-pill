"""Exercise halt branch logic from the board adapter with mocked PCD registers."""
import argparse
from pathlib import Path
import re
import subprocess
import tempfile

home = Path(__file__).resolve().parent
bsp = home.parent / 'rt-thread-st-cdc/bsp/stm32/stm32f103-blue-pill'
p = argparse.ArgumentParser()
p.add_argument('--pre-review', action='store_true')
args = p.parse_args()
source = (bsp/'st_usb_cdc/st_cdc_console.c').read_text()
if args.pre_review:
    diff = (home/'review.diff').read_text()
    c = diff.split('+++ b/bsp/stm32/stm32f103-blue-pill/st_usb_cdc/st_cdc_console.c\n', 1)[1].split('\ndiff --git ', 1)[0]
    source = '\n'.join(line[1:] for line in c.splitlines() if line.startswith('+')) + '\n'

def block(name):
    return re.search(r'^[^\n]*\b' + name + r'\([^;\n]*\)\n\{.*?^}\n', source, re.S|re.M).group()

names = ['USBD_LL_StallEP', 'USBD_LL_ClearStallEP']
names = (['status'] if args.pre_review else ['_cdc_hal_status', '_cdc_cancel_in']) + names
fixture = r'''
#include <stdint.h>
#include <stdbool.h>
#include <stdio.h>
#define CDC_IN_EP 0x81u
#define CDC_OUT_EP 0x01u
#define USB_EP_RX_NAK 0x2000u
#define USB_EP_RX_VALID 0x3000u
#define USB_EP_CTR_RX 0x8000u
#define USB_EP_CTR_TX 0x0080u
#define USB_EP_RXS 0x3000u
#define HAL_OK 0u
#define HAL_BUSY 1u
#define USBD_OK 0u
#define USBD_BUSY 1u
#define USBD_FAIL 2u
#define PCD_SET_EP_RX_STATUS(regs, ep, status) ((regs)[ep] = ((regs)[ep] & ~USB_EP_RXS) | (status))
#define PCD_CLEAR_RX_DTOG(regs, ep) ((regs)[ep] &= ~0x4000u)
#define PCD_GET_ENDPOINT(regs, ep) ((regs)[ep])
#define PCD_CLEAR_TX_EP_CTR(regs, ep) ((regs)[ep] &= ~USB_EP_CTR_TX)
typedef uint8_t USBD_StatusTypeDef;
typedef uint8_t HAL_StatusTypeDef;
typedef struct { unsigned is_stall; } endpoint;
typedef struct { unsigned *Instance; endpoint IN_ep[2], OUT_ep[2]; } PCD_HandleTypeDef;
typedef struct { unsigned TxState; } USBD_CDC_HandleTypeDef;
typedef struct { void *pData, *pClassData; struct { unsigned total_length; } ep_in[2]; } USBD_HandleTypeDef;
static unsigned regs[2], arm_calls;
static bool rx_armed, tx_dropped, room;
static PCD_HandleTypeDef pcd;
static USBD_CDC_HandleTypeDef cls;
static USBD_HandleTypeDef dev;
static void _cdc_arm_out_if_room(void) {
    ++arm_calls;
    if (room) { rx_armed = true; PCD_SET_EP_RX_STATUS(regs, 1, USB_EP_RX_VALID); }
}
static HAL_StatusTypeDef HAL_PCD_EP_ClrStall(PCD_HandleTypeDef *p, uint8_t addr) {
    if (addr == CDC_OUT_EP) { p->OUT_ep[1].is_stall = 0; PCD_SET_EP_RX_STATUS(regs, 1, USB_EP_RX_VALID); }
    else { p->IN_ep[1].is_stall = 0; }
    return HAL_OK;
}
static HAL_StatusTypeDef HAL_PCD_EP_SetStall(PCD_HandleTypeDef *p, uint8_t addr) {
    if (addr == CDC_IN_EP) p->IN_ep[1].is_stall = 1;
    return HAL_OK;
}
'''
main = r'''
int main(void) {
    unsigned fails = 0;
    #define CHECK(test, name) do { if (!(test)) {fprintf(stderr, "FAIL %s\n", name); fails++; } } while (0)
    (void)_cdc_arm_out_if_room;
    pcd.Instance = regs; dev.pData = &pcd; dev.pClassData = &cls;
    pcd.OUT_ep[1].is_stall = 1; regs[1] = 0x5000u;
    CHECK(USBD_LL_ClearStallEP(&dev, CDC_OUT_EP) == USBD_OK, "out status");
    CHECK((regs[1] & USB_EP_RXS) == USB_EP_RX_NAK && !(regs[1] & 0x4000u) && !pcd.OUT_ep[1].is_stall && !rx_armed && arm_calls == 1, "clear OUT full keeps NAK and resets data toggle");
    room = true; regs[1] = 0x5000u | USB_EP_CTR_RX; arm_calls = 0; rx_armed = true;
    USBD_LL_ClearStallEP(&dev, CDC_OUT_EP);
    CHECK((regs[1] & USB_EP_RXS) == USB_EP_RX_NAK && (regs[1] & USB_EP_CTR_RX) && rx_armed && !arm_calls, "clear OUT does not clobber a pending packet");
    regs[1] = 0x5000u; arm_calls = 0;
    USBD_LL_ClearStallEP(&dev, CDC_OUT_EP);
    CHECK((regs[1] & USB_EP_RXS) == USB_EP_RX_VALID && rx_armed && arm_calls == 1, "clear OUT re-arms via queue capacity check");
    cls.TxState = 1; dev.ep_in[1].total_length = 39; regs[1] |= USB_EP_CTR_TX;
    USBD_LL_StallEP(&dev, CDC_IN_EP);
    CHECK(pcd.IN_ep[1].is_stall && !cls.TxState && !dev.ep_in[1].total_length && tx_dropped && !(regs[1] & USB_EP_CTR_TX), "halt IN clears pending TX and reports loss");
    USBD_LL_ClearStallEP(&dev, CDC_IN_EP);
    CHECK(!pcd.IN_ep[1].is_stall && !cls.TxState, "clear IN permits next send");
    return fails != 0;
}
'''
with tempfile.TemporaryDirectory(dir=home) as folder:
    src, exe = Path(folder)/'test.c', Path(folder)/'test.exe'
    src.write_text(fixture + '\n'.join(map(block, names)) + main)
    subprocess.run(['gcc', '-std=c11', '-Wall', '-Wextra', '-Werror', str(src), '-o', str(exe)], check=True)
    subprocess.run([str(exe)], check=True)
    print('PASS 5 halt/ClearFeature cases with host PCD fixture; no physical USB coverage')
