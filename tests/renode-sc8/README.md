# SC8 只读查询：两道 Renode 验证

从项目根目录运行。命令只在 Renode 内运行，不访问 ST-Link、串口或实物板。证据目录必须全新；已有运行不覆盖。

```bash
python tests/renode-sc8/build_unity.py --out tests/renode-sc8/out/renode-unity-build-rerun
python tests/renode-sc8/run.py unity --elf tests/renode-sc8/out/renode-unity-build-rerun/rtthread-blue-pill-sc8-unity-renode.elf --out tests/renode-sc8/out/renode-unity-rerun
python tests/renode-sc8/run.py release --expect-sha256 4038ffa52a2a2689a5100d1a8f802968916d1edf6db6e9ba81eaab7e44b1d3b8 --out tests/renode-sc8/out/renode-release-rerun
```

- **目标端 Unity：9 项通过**（`archive/sc8-aht20/renode-unity-relocated/`；构建于 `archive/sc8-aht20/renode-unity-build-relocated/`）。隔离交叉编译的 Cortex-M3 ELF 执行真正的 `msh_exec`，在 Cortex-M3 上断言命令状态、输出和传输计数。仅测试 ELF 具有 `sc8_unity`、测试控制寄存器调用和控制台输出观察；测试 ELF 的额外模拟 Flash 不用于发布验证。
- **完整发布 ELF：17 项通过**（`archive/sc8-aht20/renode-release-relocated/`）。从虚拟 USART1 进入 MSH，验证 `sc8` 的回显、正文、返回提示符和 USART2 单次查询，以及旧名 `co2` 不存在且零发送。覆盖参数错误零发送、正常 522 ppm、重复查询、6000 ppm 警告、坏 CRC、无应答、部分应答、仅主动帧、主动帧后正确应答。原 `aht20` 两次各触发 `AC 33 00` 一次；`help`、`temp`、`flashinfo`、`version` 也通过。本套件不执行 `aht20_hw`。
- `Sc8Peer` 监听 Renode 自带 STM32 USART2 的真实发送字节，只有收到完整 `64 69 03 5E 4E` 才按虚拟时间回放传感器帧。正常查询与主动帧取自板载 SC8 V1.4 PDF §8；其他应答为测试替代帧。模型记录每次发送时的 USART2、RCC、GPIOA 和 AFIO 寄存器；脚本验证 PA2/PA3 默认映射、9600 8N1、单次报文。PA2/PA3 初始化为芯片的浮空输入复位状态（Renode 原始 GPIOA CRL 不等价）。模型在字节层交换数据，不证明电气信号、硬件串口时序、实体传感器或 USB CDC 行为。
- `summary.json` 记录实际命令、Renode 构建、ELF/模型/脚本/证据 SHA-256 与用例结果。`monitor.log` 的 `SC8_REPORT` 保存 USART2 双向十六进制字节和配置；`*.uart` 保存未经改写的 USART1 字节。先前 AHT20 用例、模型和证据均未改动。
