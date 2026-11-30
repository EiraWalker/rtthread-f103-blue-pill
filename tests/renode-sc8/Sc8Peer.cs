// Renode-only external SC8 UART peer. Never supplies a measurement to MSH directly.
using System;
using System.Collections.Generic;
using Antmicro.Renode.Core;
using Antmicro.Renode.Time;
using Antmicro.Renode.Peripherals.Bus;

namespace Antmicro.Renode.Peripherals.UART
{
    public sealed class Sc8Peer : IDoubleWordPeripheral
    {
        public Sc8Peer(IMachine machine, STM32_UART usart)
        {
            this.machine = machine;
            this.usart = usart;
            usart.CharReceived += OnTransmit;
        }

        public void Reset()
        {
            mode = 0;
            Observe("reset");
        }

        public void Observe(string label)
        {
            this.label = label;
            tx.Clear();
            rx.Clear();
            transactions.Clear();
            framePosition = 0;
            unexpected = 0;
        }

        public void Report()
        {
            Console.WriteLine("SC8_REPORT {0} TX={1} RX={2} REQ={3} BAD={4} SERIAL={5}",
                label, Hex(tx), Hex(rx), transactions.Count, unexpected, string.Join(";", transactions));
        }

        // Test coordination/observation only. The release image never accesses this block.
        public uint ReadDoubleWord(long offset)
        {
            switch(offset)
            {
                case 0: return mode;
                case 4: return (uint)transactions.Count;
                case 8: return (uint)tx.Count;
                case 12: return (uint)unexpected;
                case 16: return 0x00534338; // "SC8"
                case 20: return (uint)rx.Count;
                default: return 0;
            }
        }

        public void WriteDoubleWord(long offset, uint value)
        {
            if(offset == 0)
                mode = value;
        }

        private void OnTransmit(byte value)
        {
            tx.Add(value);
            if(value != Request[framePosition])
            {
                ++unexpected;
                framePosition = 0;
                return; // Never reply to malformed or state-changing commands.
            }
            if(++framePosition != Request.Length)
                return;
            framePosition = 0;
            // The native Renode USART model is not gated by RCC or connected to GPIO pads.
            // Capture those registers separately at each request for host-side assertions.
            var bus = machine.SystemBus;
            var apb1 = bus.ReadDoubleWord(0x4002101c);
            var apb2 = bus.ReadDoubleWord(0x40021018);
            var crl = bus.ReadDoubleWord(0x40010800);
            var mapr = bus.ReadDoubleWord(0x40010004);
            var cr1 = usart.ReadDoubleWord(0x0c);
            var cr2 = usart.ReadDoubleWord(0x10);
            var cr3 = usart.ReadDoubleWord(0x14);
            transactions.Add($"{mode}/{usart.BaudRate}/{usart.CharacterLength}/{usart.ParityBit}/{usart.StopBits}/{apb1:X8}/{apb2:X8}/{crl:X8}/{mapr:X8}/{cr1:X8}/{cr2:X8}/{cr3:X8}");
            switch(mode)
            {
                case 0: Replay(Sample, 3_000); break;
                case 1: Replay(OutsideSpec, 3_000); break;
                case 2: Replay(Corrupt, 3_000); break;
                case 3: break;
                case 4:
                    Replay(Active, 3_000);
                    Replay(Sample, 23_000);
                    break;
                case 5: Replay(Active, 3_000); break;
                case 6:
                    // Replay a complete bad-CRC query response then a valid one.
                    Replay(Corrupt, 3_000);
                    Replay(Sample, 20_000);
                    break;
                case 7: Replay(Truncated, 3_000); break;
                default: ++unexpected; break;
            }
        }

        private void Replay(byte[] frame, ulong startUs)
        {
            for(int index = 0; index < frame.Length; ++index)
            {
                byte value = frame[index];
                // 8N1 at 9600 bps = ~1042 us per byte. Use virtual time, not host sleeps.
                machine.ScheduleAction(TimeInterval.FromMicroseconds(startUs + (ulong)index * 1042), _ =>
                {
                    rx.Add(value);
                    usart.WriteChar(value);
                }, "SC8 to USART2");
            }
        }

        private static string Hex(List<byte> data) => BitConverter.ToString(data.ToArray());

        private static readonly byte[] Request = {0x64, 0x69, 0x03, 0x5e, 0x4e};
        // Both protocols use literal examples from SC8-CO2-5KV1.4 section 8.
        private static readonly byte[] Sample = {0x64, 0x69, 0x03, 0x01, 0x0a, 0x02, 0, 0, 0, 0, 0, 0, 0x9b, 0xf0};
        private static readonly byte[] Active = {0x42, 0x4d, 0x0c, 0x51, 0x09, 0xa2, 0x07, 0x2b, 0x01, 0x35, 0x05, 0x81, 0x20, 0x08, 0x00, 0xad};
        // Synthetic: 6000 = 0x1770 with recomputed CRC; bad CRC differs in bit 0 of byte 13.
        private static readonly byte[] OutsideSpec = {0x64, 0x69, 0x03, 0x01, 0x70, 0x17, 0, 0, 0, 0, 0, 0, 0x58, 0x6a};
        private static readonly byte[] Corrupt = {0x64, 0x69, 0x03, 0x01, 0x0a, 0x02, 0, 0, 0, 0, 0, 0, 0x9b, 0xf1};
        private static readonly byte[] Truncated = {0x64, 0x69, 0x03, 0x01, 0x0a, 0x02};
        private readonly IMachine machine;
        private readonly STM32_UART usart;
        private readonly List<byte> tx = new List<byte>();
        private readonly List<byte> rx = new List<byte>();
        private readonly List<string> transactions = new List<string>();
        private uint mode;
        private string label = "initial";
        private int framePosition;
        private int unexpected;
    }
}
