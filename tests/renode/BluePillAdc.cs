// SPDX-License-Identifier: MIT
// Test-only ADC1 path for the legacy `temp` smoke test, no analog timing.
using Antmicro.Renode.Peripherals.Bus;

namespace Antmicro.Renode.Peripherals.Miscellaneous
{
    public sealed class BluePillAdc : IDoubleWordPeripheral
    {
        public void Reset() => System.Array.Clear(registers, 0, registers.Length);

        public uint ReadDoubleWord(long offset)
        {
            if (offset != 0x4c)
                return registers[offset / 4];
            registers[0] &= ~EndOfConversion;
            return DieTemperatureRaw;
        }

        public void WriteDoubleWord(long offset, uint value)
        {
            if (offset == 0x08)
            {
                if ((value & StartPrerequisites) == StartPrerequisites && (registers[0x34 / 4] & 0x1fu) == 16)
                    registers[0] |= EndOfConversion;
                value &= ~(SoftwareStart | ResetCalibration | Calibrate);
            }
            registers[offset / 4] = value;
        }

        private const uint EndOfConversion = 1u << 1;
        private const uint Calibrate = 1u << 2;
        private const uint ResetCalibration = 1u << 3;
        private const uint SoftwareStart = 1u << 22;
        private const uint StartPrerequisites = SoftwareStart | (1u << 23) | (1u << 20) | (7u << 17) | 1u;
        private const uint DieTemperatureRaw = 1775;
        private readonly uint[] registers = new uint[0x50 / 4];
    }
}
