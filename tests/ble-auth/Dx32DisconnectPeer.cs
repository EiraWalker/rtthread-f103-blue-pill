// Renode-only DX32-PM1AT transparent-UART disconnect and PB4 seam.
using System;
using System.Text;
using Antmicro.Renode.Core;
using Antmicro.Renode.Peripherals.Bus;
using Antmicro.Renode.Peripherals.GPIOPort;
using Antmicro.Renode.Time;

namespace Antmicro.Renode.Peripherals.UART
{
    public sealed class Dx32DisconnectPeer : IDoubleWordPeripheral
    {
        public Dx32DisconnectPeer(IMachine machine, STM32_UART usart, BluePillAht20Port port)
        {
            this.machine = machine;
            this.usart = usart;
            this.port = port;
            usart.CharReceived += OnTransmit;
        }

        public void Reset()
        {
            armed = false;
            seen = false;
            position = 0;
            replyBytes = 0;
            command = DisconnectCommand;
            reply = DisconnectReply;
            edgeAfter = 0;
            ++generation;
        }

        public void Arm(string label, bool dropLink)
        {
            Reset();
            this.label = label;
            this.dropLink = dropLink;
            initialHigh = port.BleLink.IsSet;
            armed = true;
        }

        public void ArmManufacturer(string payload, bool linkDuringReply, int edgeAfter, bool finishLine)
        {
            Arm("manufacturer", linkDuringReply);
            command = Encoding.ASCII.GetBytes("AT+ADVDATA\r\n");
            reply = Encoding.ASCII.GetBytes("\r\n+ADVDATA=" + payload + (finishLine ? "\r\n" : "\r"));
            this.edgeAfter = edgeAfter;
        }

        public void Report()
        {
            Console.WriteLine("DX32_REPORT {0} command={1} pb4_start={2} pb4_end={3} reply_bytes={4}",
                label, seen ? 1 : 0, initialHigh ? 1 : 0, port.BleLink.IsSet ? 1 : 0, replyBytes);
        }

        // Only for sysbus registration; no firmware interface.
        public uint ReadDoubleWord(long offset) => 0;
        public void WriteDoubleWord(long offset, uint value) { }

        private void OnTransmit(byte value)
        {
            if (!armed)
                return;
            position = value == command[position] ? position + 1 : (value == command[0] ? 1 : 0);
            if (edgeAfter > 0 && position == edgeAfter)
            {
                armed = false;
                port.SetBleLink(!initialHigh);
                return;
            }
            if (position != command.Length)
                return;

            // One-shot. The Python gate independently verifies the exact slot
            // boundary against the preceding authenticated S2C records.
            armed = false;
            seen = true;
            var ticket = generation;
            for (int i = 0; i < reply.Length; ++i)
            {
                byte replyByte = reply[i];
                machine.ScheduleAction(TimeInterval.FromMicroseconds(3000 + (ulong)i * 1042), _ =>
                {
                    if (ticket != generation)
                        return;
                    usart.WriteChar(replyByte);
                    ++replyBytes;
                }, "DX32 AT reply to USART3");
            }
            // ACK alone is not a disconnect. Only the success case drives PB4.
            if (dropLink)
                machine.ScheduleAction(TimeInterval.FromMicroseconds(12000), _ =>
                {
                    if (ticket == generation)
                        port.SetBleLink(!initialHigh);
                }, "DX32 PB4 disconnected");
        }

        private static readonly byte[] DisconnectCommand = Encoding.ASCII.GetBytes("AT+DSCET=1\r\n");
        private static readonly byte[] DisconnectReply = Encoding.ASCII.GetBytes("OK\r\n");
        private readonly IMachine machine;
        private readonly STM32_UART usart;
        private readonly BluePillAht20Port port;
        private string label = "unarmed";
        private bool armed, seen, dropLink, initialHigh;
        private int generation, position, replyBytes, edgeAfter;
        private byte[] command, reply;
    }
}
