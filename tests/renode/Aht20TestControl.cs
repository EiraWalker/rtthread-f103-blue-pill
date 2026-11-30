// Simulation only: separate MMIO control plane for tests running on Cortex-M3.
using Antmicro.Renode.Peripherals.Bus;

namespace Antmicro.Renode.Peripherals.GPIOPort
{
    public sealed class Aht20TestControl : IDoubleWordPeripheral
    {
        public Aht20TestControl(BluePillAht20Port port) { this.port = port; }

        public void Reset() { }

        public uint ReadDoubleWord(long offset)
        {
            switch (offset)
            {
                case 0x00: return port.ScenarioNumber;
                case 0x04: return port.Triggers;
                case 0x08: return port.BusFlags;
                case 0x0c: return 0x00414854;
                case 0x10: return port.AddressNacks;
                case 0x14: return port.StatusReads;
                case 0x18: return port.FrameReads;

                default: return 0;
            }
        }

        public void WriteDoubleWord(long offset, uint value)
        {
            if (offset == 0x00)
                port.SetScenarioNumber(value);
            else if ((offset == 0x04 && value == 0) || (offset == 0x1c && (value & 1) != 0))
                port.ClearObservations();
        }

        private readonly BluePillAht20Port port;
    }
}
