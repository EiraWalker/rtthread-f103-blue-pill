# Build and test a fresh checkout (Windows)

The active firmware source is in `workspace/rt-thread/`. The Blue Pill BSP uses the standard RT-Thread kernel with FinSH/MSH, Device Ops, Serial V1, the I²C framework with software I²C, and their required dependencies. STM32Cube USB CDC remains a standalone console transport, not an RT-Thread device. The BSP uses the pinned CMSIS Core, CMSIS Device and STM32F1 HAL packages. Do not build the editor's generated source mirror instead. Refer to [WIRING.md](WIRING.md) for unchanged board and sensor wiring.

## Renode without a firmware toolchain

The [archive](archive/README.md) contains the exact `air` ELF and the prior ELFs required by the focused regression scripts. Install Renode **1.17.1** from the [official Renode releases](https://github.com/renode/renode/releases); either place it at `workspace/renode-tooling/renode_1.17.1-portable/Renode.exe` or supply its absolute path:

```powershell
python .\tests\renode-air\run.py --renode 'C:\Tools\Renode\Renode.exe'
python .\tests\renode-air\run.py --renode 'C:\Tools\Renode\Renode.exe' --interactive
```

See [the Renode guide](tests/renode-air/README.md) for the dashboard checkpoints, interactive controls, and repeatable sensor fixtures. No physical device is needed or accessed by these commands.

## Build the firmware from source

1. Install Python 3.12 and the Windows x86-64 **Arm GNU Toolchain 14.3.Rel1** (`arm-none-eabi`) from [Arm](https://developer.arm.com/downloads/-/arm-gnu-toolchain-downloads). The build helper expects `workspace/toolchain/bin` for the image verifier; the `RTT_EXEC_PATH` environment variable controls SCons.
2. Obtain [STMicroelectronics/STM32CubeF1](https://github.com/STMicroelectronics/STM32CubeF1) **v1.8.6**, commit `42472d601caa457b02d849c7de5f9792629ee324`, separately. The script reads pinned Git objects and copies only the required USB Device source into the local ignored vendor directory. No submodules or checkout changes are needed in STM32CubeF1. The local USB library is not re-vendored here; retained STM32 firmware test images carry [ST SLA0044 notices](LICENSE-ST-SLA0044.txt) and are intended for the STM32 Blue Pill target. The test VID/PID is not a product USB identity.
3. From the repository root run the following, replacing the Cube source directory with your own:

```powershell
python .\restore_st_usb.py --cube-source 'C:\src\STM32CubeF1'
py -3.12 -m venv .\workspace\.venv
& .\workspace\.venv\Scripts\python.exe -m pip install -r .\requirements-build.txt
$workspace = (Resolve-Path .\workspace).Path
$env:RTT_ROOT = Join-Path $workspace 'rt-thread'
$env:RTT_EXEC_PATH = Join-Path $workspace 'toolchain\bin'
$env:SOURCE_DATE_EPOCH = '1789034083'
Push-Location "$env:RTT_ROOT\bsp\stm32\stm32f103-blue-pill"
try {
    & "$workspace\.venv\Scripts\python.exe" -m SCons --pyconfig-silent
    if ($LASTEXITCODE -ne 0) { throw 'Firmware configuration failed' }
    & "$workspace\.venv\Scripts\python.exe" -m SCons -j 8
    if ($LASTEXITCODE -ne 0) { throw 'Firmware build failed' }
} finally { Pop-Location }
```

The first SCons command generates `rtconfig.h` from the checked-in BSP `.config` and Kconfig files; do not edit the generated header directly. The build creates `rt-thread.elf` and `rtthread.bin` in the BSP. To test your rebuilt image without replacing the frozen candidate, pass that ELF with `--elf` to `tests/renode-air/run.py`. The console diagnostics embed a source path, so a different checkout location can change even the BIN. A successful build or Renode PASS is not a flash authorization.

### Optional DX32-PM1AT authenticated MSH build

Use a separate checkout so this opt-in build does not replace the normal 64 KiB image. The standard DX32 wiring uses active-high MCU PB4 with its internal pull-down: high means connected and low means disconnected. This recipe explicitly clears any active-low setting left by a previous build. Set up the same dependencies and environment as above. In the BSP directory:

```powershell
$python = "$workspace\.venv\Scripts\python.exe"
$cfg = Get-Content .config | Where-Object { $_ -notmatch '^(# )?CONFIG_(BSP_USING_DX32_PM1AT|BSP_DX32_LINK_ACTIVE_LOW)(=| is not set$)' }
(@($cfg) + 'CONFIG_BSP_USING_DX32_PM1AT=y' + '# CONFIG_BSP_DX32_LINK_ACTIVE_LOW is not set') | Set-Content -Encoding ascii .config
& $python -m SCons --pyconfig-silent
if ($LASTEXITCODE -ne 0) { throw 'BLE firmware configuration failed' }
& $python -m SCons -j 8 bluepill_flash_kib=128
if ($LASTEXITCODE -ne 0) { throw 'BLE firmware build failed' }
```

Use `BSP_DX32_LINK_ACTIVE_LOW` only for a different board with a physical inverter and verified low-connected/high-disconnected levels. For that custom build, enable the option after applying the recipe's configuration, regenerate `rtconfig.h`, then rebuild. A pin that stays at the same level across connect and disconnect is not evidence of inversion.

To change the authenticated BLE Shell inactivity timer, set `CONFIG_BSP_DX32_SESSION_IDLE_MS` in `.config` before regenerating `rtconfig.h`. It defaults to `300000` ms; `0` disables only this timer. Authenticated RX or completed TX keeps the session active.

The BLE image requires a board with independently verified writable 128 KiB Flash. The linker reserves the last 4 KiB for the credential journal. Do not use mass erase or restore an older journal. See [BLE-AUTH.md](BLE-AUTH.md) for provisioning, the wire contract, and the host and Renode test commands for this image.

## Provenance and historical resources

| Component | Pin / source |
|---|---|
| RT-Thread v5.3.0 base | `RT-Thread/rt-thread` `99428a1e7f7447955aa860f7c969273a12095b8f` |
| CMSIS Core | `ARM-software/CMSIS_5` `39d8e01f0be84b83a8f11d33756e82ce1ef07a84` |
| STM32F1 CMSIS Device | `STMicroelectronics/cmsis-device-f1` `d275cfee1ef7848e3afd3550044a8cf4405f4199` |
| STM32F1 HAL | `STMicroelectronics/stm32f1xx-hal-driver` `33d7e00b88c4e22ca1ac726776fe1242ade5c8b3` |
| Unity / FFF (separate test images) | `ThrowTheSwitch/Unity` `cbcd08fa7de711053a3deec6339ee89cad5d2697`; `meekrosoft/fff` `5111c61e1ef7848e3afd3550044a8cf4405f4199` |
| Historical TinyUSB alternatives | `hathach/tinyusb` `3af1bec1a9161ee8dec29487831f7ac7ade9e189` (0.20.0); `dae3f9a366bfcddbf9dcf1b48d7500286a849539` (0.21.0) |

`workspace/rt-thread-*-local.patch` (and `rt-thread-local.patch`) preserve tracked modifications and project-created CDC files in the existing historical RT-Thread worktrees; apply only to a clean checkout of the stated base. Those worktrees and other external checkouts remain unchanged on the development machine and are not nested Git repositories inside this project history. Historical Unity builders that target removed MSH commands require the corresponding historical sources, not the active `air` BSP. The tests for current `air` are independent of those builders.

Source, configuration, project scripts and selected frozen test/rollback binaries are tracked. SDK installers, Python virtualenvs, generated build caches, raw Flash dumps, physical-board captures and machine-local receipts are not. Some historical scripts accept local tool paths or refer to separately provisioned upstream checkouts. They are retained as source, not a promise of turnkey execution for every retired variant.
