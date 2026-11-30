// Simulation only: STM32F103 enable/config registers, instantaneous ready flags.
using Antmicro.Renode.Peripherals.Bus;

namespace Antmicro.Renode.Peripherals.Miscellaneous
{
    public sealed class BluePillRcc : IDoubleWordPeripheral
    {
        public BluePillRcc() { Reset(); }

        public void Reset()
        {
            System.Array.Clear(registers, 0, registers.Length);
            registers[0] = 0x83; // HSI enabled, ready; trim reset value.
        }

        public uint ReadDoubleWord(long offset) => registers[offset / 4];

        public void WriteDoubleWord(long offset, uint value)
        {
            switch (offset)
            {
                case 0x00: // CR: ready follows the corresponding oscillator enable.
                    value &= ~0x0a020002u;
                    value |= (value & 0x05010001u) << 1;
                    break;
                case 0x04: // CFGR: SWS immediately follows requested SW.
                    value = (value & ~0x0cu) | ((value & 3u) << 2);
                    break;
            }
            registers[offset / 4] = value;
        }

        private readonly uint[] registers = new uint[10];
    }
}
