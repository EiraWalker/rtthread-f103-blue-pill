# Register the BSP's three official ENV packages in the standalone build.
Import('RTT_ROOT')
objs = []
for name in ('CMSIS-Core-latest', 'stm32f1_cmsis_driver-latest', 'stm32f1_hal_driver-latest'):
    objs += SConscript(name + '/SConscript')
Return('objs')
