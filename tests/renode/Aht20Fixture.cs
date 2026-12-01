// Test-only digital I2C slave driven by the modeled GPIO lines (not the shell).
using System;
using System.Collections.Generic;

namespace Antmicro.Renode.Peripherals.GPIOPort
{
    public sealed class Aht20Fixture
    {
        public readonly List<string> Trace = new List<string>();
        public bool PullsDataLow { get; private set; }
        public bool HoldScl => ScenarioNumber == 3;
        public bool HoldSda => ScenarioNumber == 10;
        public uint ScenarioNumber { get; private set; }
        public uint Triggers { get; private set; }
        public uint AddressNacks { get; private set; }
        public uint StatusReads { get; private set; }
        public uint FrameReads { get; private set; }
        public uint BusFlags => (active ? 1u : 0u) | (fault ? 2u : 0u);
        public bool MasterMustReleaseSda => active && !awaitStop && (Sending ? bit < 8 : bit == 8);

        public string Report() => active ? "UNFINISHED;" + string.Join(";", Trace) : string.Join(";", Trace);

        public void ClearObservations()
        {
            Trace.Clear();
            Triggers = AddressNacks = StatusReads = FrameReads = 0;
            fault = false;
        }

        public void RecordFault(string message)
        {
            fault = true;
            Trace.Add(message);
        }

        public void SetScenario(string name)
        {
            var index = Array.IndexOf(Scenarios, name);
            if (index < 0)
                throw new ArgumentException("Unknown simulated AHT20 scenario: " + name);
            SetScenarioNumber((uint)index);
        }

        public void SetScenarioNumber(uint index)
        {
            if (index >= Scenarios.Length)
            {
                RecordFault("INVALID_SCENARIO");
                return;
            }
            ScenarioNumber = index;
            active = triggered = false;
            PullsDataLow = false;
            ClearObservations();
        }

        public void OnLines(bool wasClock, bool wasData, bool clock, bool data)
        {
            if (wasClock && clock && wasData != data)
            {
                if (!data)
                    Begin();
                else if (active)
                    End();
            }
            else if (active && wasClock != clock)
            {
                if (awaitStop)
                {
                    // One rising edge is required to generate STOP; another is a stray pulse.
                    if (clock && ++stopRises > 1)
                        RecordFault("EXTRA_CLOCK_AFTER_NACK");
                }
                else if (clock)
                    Rising(data);
                else
                    Falling();
            }
        }

        private void Begin()
        {
            if (active)
                RecordFault("UNEXPECTED_RESTART");
            active = true;
            addressed = accepted = read = awaitStop = false;
            frameRead = triggered;
            PullsDataLow = false;
            bit = -1; // START is followed by a falling edge before the first data bit.
            incoming = address = readIndex = stopRises = 0;
            received.Clear();
            masterAcks.Clear();
        }

        private void End()
        {
            if (!accepted)
            {
                AddressNacks++;
                Trace.Add($"nack:{address:X2}");
            }
            else if (read)
            {
                if (frameRead)
                    FrameReads++;
                else
                    StatusReads++;
                var sent = BitConverter.ToString(response, 0, Math.Min(readIndex, response.Length));
                Trace.Add($"r:{address:X2}:{sent}:{new string(masterAcks.ToArray())}");
                if (triggered && readIndex == response.Length && (response[0] & 0x80) == 0)
                    triggered = false;
            }
            else
            {
                Trace.Add($"w:{address:X2}:{BitConverter.ToString(received.ToArray())}");
                if (received.Count == 3 && received[0] == 0xac && received[1] == 0x33 && received[2] == 0)
                {
                    triggered = true;
                    polls = 0;
                    Triggers++;
                }
            }
            active = PullsDataLow = false;
        }

        private bool Sending => addressed && read;

        private void Rising(bool data)
        {
            if (bit == 8)
            {
                if (Sending)
                {
                    masterAcks.Add(data ? 'N' : 'A');
                    readIndex++;
                    awaitStop = data;
                }
                return;
            }
            if (!Sending)
                incoming = (incoming << 1) | (data ? 1 : 0);
        }

        private void Falling()
        {
            // The slave changes its open-drain output only while SCL is low.
            bit++;
            if (bit == 9)
            {
                bit = 0;
                if (!addressed)
                {
                    addressed = true;
                    address = incoming;
                    read = (address & 1) != 0;
                    if (!accepted)
                        awaitStop = true;
                    else if (read)
                        response = NextPacket();
                }
                else if (!read)
                    received.Add((byte)incoming);
                incoming = 0;
            }
            if (awaitStop)
                PullsDataLow = false;
            else if (Sending)
                PullsDataLow = bit < 8 && readIndex < response.Length && (response[readIndex] & (0x80 >> bit)) == 0;
            else if (bit == 8)
            {
                if (!addressed)
                    accepted = (incoming >> 1) == 0x38 && ScenarioNumber != 1
                        && !(ScenarioNumber == 8 && (incoming & 1) == 0)
                        && !(ScenarioNumber == 9 && (incoming & 1) != 0 && triggered);
                PullsDataLow = accepted;
            }
            else
                PullsDataLow = false;
        }

        private byte[] NextPacket()
        {
            if (!triggered)
                return ScenarioNumber == 5 ? UncalibratedStatus : ScenarioNumber == 7 ? BusyStatus : ReadyStatus;
            if (ScenarioNumber == 4 || polls++ == 0)
                return BusyFrame;
            if (ScenarioNumber == 2)
                return BadCrcFrame;
            return ScenarioNumber == 6 ? ColdFrame : WarmFrame;
        }

        // Hard-coded fixture vectors, not values calculated from firmware output.
        private static readonly byte[] ReadyStatus = { 0x18 };
        private static readonly byte[] UncalibratedStatus = { 0x00 };
        private static readonly byte[] BusyStatus = { 0x98 };
        private static readonly byte[] BusyFrame = { 0x98, 0, 0, 0, 0, 0, 0xd9 };
        private static readonly byte[] WarmFrame = { 0x18, 0x3e, 0xbd, 0x25, 0xcf, 0xbd, 0xe1 };
        private static readonly byte[] BadCrcFrame = { 0x18, 0x3e, 0xbd, 0x25, 0xcf, 0xbd, 0xe0 };
        private static readonly byte[] ColdFrame = { 0x18, 0xc0, 0, 0x03, 0, 0, 0x8d };
        private static readonly string[] Scenarios = { "ready", "absent", "bad-crc", "hold-scl", "always-busy",
            "uncalibrated", "cold", "initially-busy", "nack-trigger", "nack-frame", "hold-sda" };
        private readonly List<byte> received = new List<byte>();
        private readonly List<char> masterAcks = new List<char>();
        private bool active, addressed, accepted, read, awaitStop, triggered, frameRead, fault;
        private int bit, incoming, address, readIndex, polls, stopRises;
        private byte[] response;
    }
}
