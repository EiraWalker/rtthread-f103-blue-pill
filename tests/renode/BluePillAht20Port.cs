// Simulation only: STM32F103 GPIOB register path with pull-ups at PB6/PB7.
using Antmicro.Renode.Peripherals.Bus;
using Antmicro.Renode.Peripherals.Miscellaneous;
using Antmicro.Renode.Core;

namespace Antmicro.Renode.Peripherals.GPIOPort
{
    public sealed class BluePillAht20Port : IDoubleWordPeripheral
    {
        public BluePillAht20Port(BluePillRcc rcc)
        {
            this.rcc = rcc;
            Reset();
        }

        public void Reset()
        {
            lowConfig = highConfig = 0x44444444;
            output = 0;
            BleLink.Unset();
            sensor.SetScenario("ready");
        }

        public void SetScenario(string name) => sensor.SetScenario(name);
        public void SetBleLink(bool connected) => BleLink.Set(connected);
        public GPIO BleLink { get; } = new GPIO();
        public void SetScenarioNumber(uint number) => sensor.SetScenarioNumber(number);
        public void ClearObservations() => sensor.ClearObservations();
        public uint ScenarioNumber => sensor.ScenarioNumber;
        public uint Triggers => sensor.Triggers;
        public uint AddressNacks => sensor.AddressNacks;
        public uint StatusReads => sensor.StatusReads;
        public uint FrameReads => sensor.FrameReads;
        public uint BusFlags => sensor.BusFlags;

        public void Observe(string name)
        {
            label = name;
            sensor.ClearObservations();
        }

        public string FixtureReport() =>
            $"AHT20_REPORT {label} CRL={lowConfig:X8} ODR={output:X4} BUS={sensor.Report()}";

        public uint ReadDoubleWord(long offset)
        {
            if (!ClockEnabled)
            {
                sensor.RecordFault("GPIOB_READ_WHILE_GATED");
                return 0;
            }
            switch (offset)
            {
                case 0x00: return lowConfig;
                case 0x04: return highConfig;
                case 0x08: return (output & ~0xd0u) | (BleLink.IsSet ? 0x10u : 0) | (Clock ? 0x40u : 0) | (Data ? 0x80u : 0);
                case 0x0c: return output;
                default: return 0;
            }
        }

        public void WriteDoubleWord(long offset, uint value)
        {
            if (!ClockEnabled)
            {
                sensor.RecordFault("GPIOB_WRITE_WHILE_GATED");
                return;
            }
            var wasClock = Clock;
            var wasData = Data;
            switch (offset)
            {
                case 0x00: lowConfig = value; break;
                case 0x04: highConfig = value; break;
                case 0x0c: output = value & 0xffff; break;
                case 0x10: output = (output & ~(value >> 16)) | (value & 0xffffu); break;
                case 0x14: output &= ~(value & 0xffffu); break;
                default: return;
            }
            if (offset == 0x00 && (!ValidMode(6) || !ValidMode(7)))
                sensor.RecordFault("PB6_PB7_NOT_FLOATING_OR_OPEN_DRAIN");
            if (!wasClock && Clock && sensor.MasterMustReleaseSda && !Released(7))
                sensor.RecordFault("MASTER_HELD_SDA_DURING_SLAVE_BIT");
            sensor.OnLines(wasClock, wasData, Clock, Data);
        }

        // Floating inputs never drive. Each STM32F1 GPIO output open-drain
        // speed (10/2/50 MHz) drives only a zero; an ODR one releases the pad.
        private bool ClockEnabled => (rcc.ReadDoubleWord(0x18) & (1u << 3)) != 0;
        private bool Clock => Released(6) && !sensor.HoldScl;
        private bool Data => Released(7) && !sensor.PullsDataLow && !sensor.HoldSda;
        private bool Released(int pin) => Mode(pin) == 4 || (output & (1u << pin)) != 0;
        private bool ValidMode(int pin) => Mode(pin) >= 4 && Mode(pin) <= 7;
        private uint Mode(int pin) => (lowConfig >> (4 * pin)) & 0xf;
        private readonly BluePillRcc rcc;
        private readonly Aht20Fixture sensor = new Aht20Fixture();
        private uint lowConfig, highConfig, output;
        private string label;
    }
}
