// Test-only sensor on the Renode I2C1 bus, not a firmware/HAL mock.
using System;
using System.Collections.Generic;
using Antmicro.Renode.Peripherals.Bus;
using Antmicro.Renode.Peripherals.GPIOPort;
using Antmicro.Renode.Peripherals.Miscellaneous;

namespace Antmicro.Renode.Peripherals.I2C
{
    public sealed class Aht20I2cSensor : II2CPeripheral
    {
        public Aht20I2cSensor(BluePillRcc rcc, BluePillAht20Port gpio, STM32F1_I2C controller, IDoubleWordPeripheral afio)
        {
            this.rcc = rcc;
            this.gpio = gpio;
            this.controller = controller;
            this.afio = afio;
        }

        public uint Mode { get; private set; }
        public uint Triggers { get; private set; }
        public uint StatusReads { get; private set; }
        public uint FrameReads { get; private set; }
        public uint Faults { get; private set; }
        public uint Transactions => (uint)bus.Count;

        public void Reset() => SetMode(0);
        public void SetMode(uint mode)
        {
            if (mode > 4) throw new ArgumentOutOfRangeException(nameof(mode));
            // Moving the simulated child off 0x38 lets the stock controller generate AF.
            if ((Mode == 4) != (mode == 4))
            {
                // Stock Renode caches the selected child address across STOP and SWRST.
                // A fixture-side reset makes the next address phase look up the changed bus.
                controller.Reset();
                controller.Unregister(this);
                controller.Register(this, mode == 4 ? 0x39 : 0x38);
            }
            Mode = mode;
            Triggers = StatusReads = FrameReads = Faults = 0;
            writes.Clear();
            reads.Clear();
            bus.Clear();
            pending = false;
            polls = 0;
        }

        public string Report(string label) => $"AHT20_HW_REPORT {label} BUS={string.Join(";", bus)} FAULTS={Faults}";

        public void Write(byte[] data)
        {
            CheckConfiguration();
            writes.AddRange(data);
        }

        public byte[] Read(int count)
        {
            if (reads.Count == 0) CheckConfiguration();
            var frame = !pending ? (Mode == 3 ? NotReady : Ready)
                : (Mode == 2 || polls == 0) ? Busy : (Mode == 1 ? BadCrc : Sample);
            var data = new byte[count];
            for (int i = 0; i < count; i++)
            {
                int index = reads.Count;
                data[i] = index < frame.Length ? frame[index] : (byte)0xff;
                reads.Add(data[i]);
            }
            return data;
        }

        public void FinishTransmission()
        {
            if (writes.Count != 0)
            {
                bus.Add("w:" + BitConverter.ToString(writes.ToArray()));
                if (writes.Count == 3 && writes[0] == 0xac && writes[1] == 0x33 && writes[2] == 0x00 && !pending)
                {
                    if (StatusReads == 0) Faults++;
                    Triggers++;
                    polls = 0;
                    pending = true;
                }
                else Faults++;
                writes.Clear();
            }
            if (reads.Count != 0)
            {
                bus.Add("r:" + BitConverter.ToString(reads.ToArray()));
                if (!pending && reads.Count == 1) StatusReads++;
                else if (pending && reads.Count == 7)
                {
                    FrameReads++;
                    if (Mode != 2 && polls != 0) pending = false;
                    polls++;
                }
                else Faults++;
                reads.Clear();
            }
        }

        private void CheckConfiguration()
        {
            // Assert that firmware configured the original, non-remapped AF open-drain pins and
            // an enabled I2C1 in 100 kHz standard mode. Renode doesn't wire these to the I2C model.
            var modes = gpio.ReadDoubleWord(0) >> 24;
            var mhz = controller.ReadDoubleWord(0x04) & 63;
            if ((rcc.ReadDoubleWord(0x1c) & (1u << 21)) == 0 || (rcc.ReadDoubleWord(0x18) & 8) == 0
                || (afio.ReadDoubleWord(4) & 2) != 0 || (controller.ReadDoubleWord(0) & 1) == 0
                || (modes & 0xcc) != 0xcc || (modes & 3) == 0 || (modes & 0x30) == 0
                || mhz != 36)
                Faults++;
        }

        private static readonly byte[] Ready = { 0x18 };
        private static readonly byte[] NotReady = { 0x00 };
        private static readonly byte[] Sample = { 0x18, 0x3e, 0xbd, 0x25, 0xcf, 0xbd, 0xe1 };
        private static readonly byte[] BadCrc = { 0x18, 0x3e, 0xbd, 0x25, 0xcf, 0xbd, 0xe0 };
        private static readonly byte[] Busy = { 0x98, 0, 0, 0, 0, 0, 0xd9 };
        private readonly BluePillRcc rcc;
        private readonly BluePillAht20Port gpio;
        private readonly STM32F1_I2C controller;
        private readonly IDoubleWordPeripheral afio;
        private readonly List<byte> reads = new List<byte>();
        private readonly List<byte> writes = new List<byte>();
        private readonly List<string> bus = new List<string>();
        private bool pending;
        private int polls;
    }

    public sealed class Aht20I2cControl : IDoubleWordPeripheral
    {
        public Aht20I2cControl(Aht20I2cSensor sensor) { this.sensor = sensor; }
        public void Reset() => sensor.Reset();
        public string Report(string label) => sensor.Report(label);
        public void WriteDoubleWord(long offset, uint value) { if (offset == 0) sensor.SetMode(value); }
        public uint ReadDoubleWord(long offset)
        {
            switch (offset)
            {
                case 0: return sensor.Mode;
                case 4: return sensor.Triggers;
                case 8: return sensor.StatusReads;
                case 12: return sensor.FrameReads;
                case 16: return sensor.Faults;
                case 20: return 0x41485448;
                case 24: return sensor.Transactions;
                default: return 0;
            }
        }
        private readonly Aht20I2cSensor sensor;
    }
}
