# Blue Pill 接线：ST-LINK、AHT20、SC8、DX32-PM1AT

本页适用于 `air` 固件及此前分开的 `aht20`／`sc8` 版本；RT-Thread 设备框架迁移不改变接线。请按模块和转接器的**引脚标签**接线，不按插头方向或线色猜测。断电接线，确认所有设备共地，只选一个来源给 Blue Pill 供电。

## ST-LINK → STM32F103（烧录与调试）

| ST-LINK | Blue Pill | 说明 |
|---|---|---|
| SWDIO | SWDIO / PA13 | SWD 数据 |
| SWCLK | SWCLK / PA14 | SWD 时钟 |
| GND | GND | 必须共地 |
| VTref（如果探针有独立的电压检测输入） | Blue Pill 3.3 V | 仅电压参考；不要把克隆探针标记的 3.3 V 电源输出误当 VTref。若目标已通过其他方式供电，不并联探针电源输出。 |
| NRST（可选） | RST / NRST | 只在需要硬件复位或 Connect Under Reset 时使用。 |

正常从 Flash 启动时，`BOOT0` 保持为 0。ST-LINK 的 USB 连的是烧录探针，不等于 MSH 串口。

## AHT20 → Blue Pill（I²C）

| AHT20 模块 | Blue Pill |
|---|---|
| VCC / VDD | 3.3 V |
| GND | GND |
| SCL | PB6 |
| SDA | PB7 |

I²C 7 位地址 `0x38`。SCL 和 SDA 应上拉到 3.3 V；先检查模块是否已有上拉，避免把数据线上拉到 5 V。当前 `air` 固件使用软件 I²C，移除旧的 `aht20_hw` 命令不影响接线。

## SC8-CO2-5K → Blue Pill（USART2）

下表只适用于 **SC8-CO2-5K V1.4 数据手册 §5 的模块引脚定义**。若连接的是另一版或载板，应先核实丝印和厂商资料。

| SC8 模块 | 接到 | 方向 |
|---|---|---|
| `RX`（2） | Blue Pill **PA2 / USART2_TX** | MCU → 传感器 |
| `TX`（3） | Blue Pill **PA3 / USART2_RX** | 传感器 → MCU |
| `+5V`（6） | 稳定的 5 V 电源 | 模块供电 4.5–5.5 V，规格峰值 150 mA；不要接 MCU 的 3.3 V 输出 |
| `GND`（7） | Blue Pill GND 和 SC8 电源 GND | 共地 |
| 其余引脚 | 不接 | 本项目不使用 |

UART 是 **3.3 V TTL**（不是 5 V 逻辑或 RS-232），`9600 8N1`。首次主动查询会停止 SC8 的自动串口输出，重新给传感器上电才恢复。新版固件的后台服务启动约 5 秒后即会发出首次查询，不需要先运行 MSH 命令。`air` 和 `air sensor` 仍可主动查询；`air watch` 只显示后台快照。SC8 的 5 V 供电不是 UART 信号电压。

## DX32-PM1AT → Blue Pill（可选，USART3）

| DX32-PM1AT | Blue Pill | 方向 |
|---|---|---|
| UART RX | PB10 / USART3_TX | MCU → 模块 |
| UART TX | PB11 / USART3_RX | 模块 → MCU |
| 第 4 脚 `PB4`，连接状态输出 | PB4，输入；按断开电平选择下拉或上拉 | 模块 → MCU |
| GND | GND | 共地 |

两个 `PB4` 分属模块和 MCU。接状态线之前，先在未连接时走可信本地 UART 配置模块 `AT+LED=2` 并确认返回 `OK`。V1.1 手册第 10 页的直连极性是断开低、连接高，MCU 使用下拉；如果**实测 MCU PB4** 是断开高、连接低，则构建时启用 `BSP_DX32_LINK_ACTIVE_LOW`，MCU 改用上拉。两种配置都把 PB4 保留为状态输入：`pin read` 仍可用，通用 `pin mode` 和 `pin write` 不会改变它的模式或上/下拉。不要驱动或脉冲拉低模块脚。Blue Pill 不修改模块的持久 AT 配置；主动断开只通过 USART3。保持透明 UART，不让模块向数据通道插入文本状态通知。详见 [BLE MSH 配置与验收](BLE-AUTH.md)。

## MSH 控制台与验收

- **板载 USB CDC**：用 Blue Pill 自己的 Micro-USB 数据口连接电脑，识别对应 COM 口后再打开。ST-LINK 连接成功不代表该口已枚举。
- **备用 USART1**：3.3 V 逻辑 USB–TTL 适配器的 RX 接 PA9、TX 接 PA10、GND 共地；目标已有供电时不接适配器 VCC。使用 `115200 8N1`，不启用流控，不要占用 SC8 所在的 PA2/PA3。
- 实板先用 `help` 检查运行固件的命令。对于 `air` 固件，用 `air sensor` 分别核对两颗传感器，`air watch` 每 5 秒输出，发送 Ctrl+C 停止。仪表盘在启用 ANSI 256 色、使用等宽字体的终端中显示配色。
- 不接硬件也可做功能验收：见 [Renode 运行步骤](tests/renode-air/README.md)。模拟不验证供电、实际读数、电气时序或 USB 枚举。

参考：[STM32F103x8/xB 数据手册](https://www.st.com/resource/en/datasheet/stm32f103r8.pdf)、[奥松 AHT20 规格书](https://www.aosong.com/userfiles/files/media/AHT20%20%E8%8B%B1%E6%96%87%E7%89%88%E8%AF%B4%E6%98%8E%E4%B9%A6%20A0%2020201222.pdf)、`SC8-CO2-5KV1.4_datasheets.pdf`（模块手册，§4、§5、§8）。
