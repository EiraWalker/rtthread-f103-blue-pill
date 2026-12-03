# SC8 只读查询：两道 Renode 验证

此目录保存旧 `co2` 命令的验证快照，不是当前运行入口。历史脚本要求当时的 BSP、测试模型及目录布局；当前 [`tests/renode-sc8`](../../../tests/renode-sc8/README.md) 验证的是后来的 `sc8` 命令及旧 `co2` 命令的移除。以下证据路径为原始记录。

- **目标端 Unity：9 项通过**（`co2-aht20/renode-unity-sc8-second/`；构建于 `co2-aht20/renode-unity-build-sc8/`）。隔离交叉编译的 Cortex-M3 ELF 执行真正的 `msh_exec`，在 Cortex-M3 上断言命令状态、输出和传输计数。仅测试 ELF 具有 `sc8_unity`、测试控制寄存器调用和控制台输出观察；测试 ELF 的额外模拟 Flash 不用于发布验证。
- **完整发布 ELF：16 项通过**（`co2-aht20/renode-release-sc8-first/`）。从真实虚拟 USART1 进入 REPL，检查回显、正文、返回提示符以及 USART2 上的单次查询。检查参数错误零发送、正常 522 ppm、重复查询、6000 ppm 警告且成功、坏 CRC、无应答、部分应答、仅主动帧，以及主动帧后正确应答。原 `aht20` 的两个调用各验证 `AC 33 00` 恰好一次以及正确取值；还检查 `help`、`temp`、`flashinfo`、`version`。本套件不执行新增的 `aht20_hw`。
- `Sc8Peer` 监听 Renode 自带 STM32 USART2 的真实发送字节，只有收到完整 `64 69 03 5E 4E` 才按虚拟时间回放传感器帧。正常查询与主动帧取自板载 SC8 V1.4 PDF §8；其他应答为测试替代帧。模型记录每次发送时的 USART2、RCC、GPIOA 和 AFIO 寄存器；脚本验证 PA2/PA3 默认映射、9600 8N1、单次报文。PA2/PA3 初始化为芯片的浮空输入复位状态（Renode 原始 GPIOA CRL 不等价）。模型在字节层交换数据，不证明电气信号、硬件串口时序、实体传感器或 USB CDC 行为。
- `summary.json` 记录实际命令、Renode 构建、ELF/模型/脚本/证据 SHA-256 与用例结果。`monitor.log` 的 `SC8_REPORT` 保存 USART2 双向十六进制字节和配置；`*.uart` 保存未经改写的 USART1 字节。先前 AHT20 用例、模型和证据均未改动。
