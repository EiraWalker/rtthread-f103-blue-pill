// Simulation only. The HAL programs a halfword through mapped Flash. This
// fixture supplies the STM32F1 KEYR/CR/AR/SR page erase path without timing.
using Antmicro.Renode.Core;
using Antmicro.Renode.Peripherals.Bus;

namespace Antmicro.Renode.Peripherals.Miscellaneous
{
    public sealed class BluePillAuthFlash : IDoubleWordPeripheral
    {
        public BluePillAuthFlash(IMachine machine)
        {
            this.machine = machine;
            Reset();
        }
        public void Reset()
        {
            acr = address = status = 0;
            control = 0x80;
            firstKey = false;
        }
        public void BlankJournal()
        {
            for (uint a = 0x0801f000; a < 0x08020000; a += 2)
                machine.SystemBus.WriteWord(a, 0xffff);
        }
        public uint ReadDoubleWord(long offset)
        {
            switch (offset)
            {
                case 0: return acr;
                case 12: return status;
                case 16: return control;
                case 20: return address;
                default: return 0;
            }
        }
        public void WriteDoubleWord(long offset, uint value)
        {
            switch (offset)
            {
                case 0: acr = value; break;
                case 4:
                    if (firstKey && value == 0xcdef89ab)
                        control &= ~0x80u;
                    firstKey = value == 0x45670123;
                    break;
                case 12: status &= ~value; break;
                case 16:
                    if ((control & 0x80) != 0)
                        break;
                    control = value & ~0x40u;
                    if ((value & 0x42) == 0x42)
                    {
                        if (address >= 0x0801f000 && address < 0x08020000 && (address & 0x3ff) == 0)
                        {
                            for (uint a = address; a < address + 1024; a += 2)
                                machine.SystemBus.WriteWord(a, 0xffff);
                            status |= 0x20;
                        }
                        else status |= 0x10;
                    }
                    break;
                case 20: address = value; break;
            }
        }
        private readonly IMachine machine;
        private uint acr, address, status, control;
        private bool firstKey;
    }
}
