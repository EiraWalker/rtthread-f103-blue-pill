package com.capacitorusbserial.plugin;

import android.content.Context;
import android.hardware.usb.UsbDevice;
import android.hardware.usb.UsbDeviceConnection;
import android.hardware.usb.UsbEndpoint;
import android.hardware.usb.UsbManager;
import com.hoho.android.usbserial.driver.UsbSerialPort;
import java.io.IOException;
import java.lang.reflect.Field;
import java.util.List;
import java.util.HashMap;
import java.util.concurrent.CopyOnWriteArrayList;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.Executors;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicReference;
import kotlin.Unit;
import org.junit.Test;

import static org.junit.Assert.*;
import static org.mockito.ArgumentMatchers.*;
import static org.mockito.Mockito.*;

public class UsbSerialLifecycleTest {
    private static final String DEVICE_PATH = "/dev/bus/usb/001/002";
    private static final long WAIT_SECONDS = 5;

    @Test
    public void closingAnIdleReaderLeavesReopenedPortAndAttachmentIntact() throws Exception {
        Fixture fixture = new Fixture();
        UsbSerialPort oldPort = fixture.port();
        UsbSerialPort nextPort = fixture.port();
        CountDownLatch readEntered = new CountDownLatch(1);
        CountDownLatch releaseRead = new CountDownLatch(1);
        AtomicReference<Thread> reader = new AtomicReference<>();
        // Simulate a blocking read returning on a normal port close. Control scheduling
        // without polling or delays, but run the real plugin and driver I/O manager.
        doAnswer(call -> {
            reader.set(Thread.currentThread());
            readEntered.countDown();
            if (!releaseRead.await(WAIT_SECONDS, TimeUnit.SECONDS)) {
                throw new AssertionError("read was not released by fixture");
            }
            throw new IOException("Connection closed");
        }).when(oldPort).read(any(byte[].class), eq(0));
        PortHandle oldHandle = fixture.add(oldPort);
        try {
            fixture.impl.startReading(oldHandle.getPortId(), 0, 3000, null, null, null, 0);
            assertTrue("blocking reader entered", readEntered.await(WAIT_SECONDS, TimeUnit.SECONDS));
            fixture.impl.close(oldHandle.getPortId());
            verify(oldPort).close();
            PortHandle nextHandle = fixture.add(nextPort);
            releaseRead.countDown();
            reader.get().join(TimeUnit.SECONDS.toMillis(WAIT_SECONDS));
            assertFalse("old reader exited", reader.get().isAlive());
            assertSame("reopened port must survive the old reader's exit", nextHandle,
                fixture.store.getPortOrNull(nextHandle.getPortId()));
            assertTrue("ordinary close did not invalidate the attachment", fixture.store.hasDevice(fixture.deviceId));
            assertTrue("ordinary close did not report an error or detach", fixture.events.isEmpty());
            verify(nextPort, never()).close();
        } finally {
            releaseRead.countDown();
            fixture.impl.teardown();
            if (reader.get() != null) reader.get().join(TimeUnit.SECONDS.toMillis(WAIT_SECONDS));
        }
    }

    @Test
    public void aLiveReaderStillReportsPortErrors() throws Exception {
        Fixture fixture = new Fixture();
        UsbSerialPort port = fixture.port();
        CountDownLatch reported = new CountDownLatch(1);
        fixture.onError = reported::countDown;
        when(port.read(any(byte[].class), eq(0))).thenThrow(new IOException("read error"));
        PortHandle handle = fixture.add(port);
        try {
            fixture.impl.startReading(handle.getPortId(), 0, 3000, null, null, null, 0);
            assertTrue("the first read failure is reported", reported.await(WAIT_SECONDS, TimeUnit.SECONDS));
            assertEquals(List.of("error"), fixture.events);
            assertTrue(fixture.store.hasDevice(fixture.deviceId));
        } finally {
            fixture.impl.teardown();
        }
    }

    @Test
    public void androidDetachStillInvalidatesTheAttachmentAndClosesItsPort() throws Exception {
        Fixture fixture = new Fixture();
        UsbSerialPort port = fixture.port();
        PortHandle handle = fixture.add(port);
        try {
            fixture.impl.onDeviceDetached(fixture.device);
            assertNull(fixture.store.getPortOrNull(handle.getPortId()));
            assertFalse(fixture.store.hasDevice(fixture.deviceId));
            assertEquals(List.of("detached"), fixture.events);
            verify(port).close();
        } finally {
            fixture.impl.teardown();
        }
    }

    private static final class Fixture {
        final List<String> events = new CopyOnWriteArrayList<>();
        Runnable onError = () -> {};
        final UsbDevice device = mock(UsbDevice.class);
        final UsbSerialImpl impl;
        final HandleStore store;
        final String deviceId;

        Fixture() throws Exception {
            Context context = mock(Context.class);
            UsbManager manager = mock(UsbManager.class);
            when(context.getSystemService(Context.USB_SERVICE)).thenReturn(manager);
            when(device.getDeviceName()).thenReturn(DEVICE_PATH);
            when(manager.getDeviceList()).thenReturn(new HashMap<>(java.util.Map.of(DEVICE_PATH, device)));
            impl = new UsbSerialImpl(context, (event, payload) -> {
                events.add(event);
                if (event.equals("error")) onError.run();
                return Unit.INSTANCE;
            }, (id, granted, coalesced) -> Unit.INSTANCE, (id, code, message) -> Unit.INSTANCE);
            // Inject ports below USB discovery; Android platform objects above are only test doubles.
            Field field = UsbSerialImpl.class.getDeclaredField("store");
            field.setAccessible(true);
            store = (HandleStore) field.get(impl);
            deviceId = store.registerDevice(device);
        }

        UsbSerialPort port() throws Exception {
            UsbSerialPort port = mock(UsbSerialPort.class);
            UsbEndpoint endpoint = mock(UsbEndpoint.class);
            when(endpoint.getMaxPacketSize()).thenReturn(64);
            when(port.getReadEndpoint()).thenReturn(endpoint);
            when(port.getDevice()).thenReturn(device);
            when(port.isOpen()).thenReturn(true);
            doAnswer(call -> { when(port.isOpen()).thenReturn(false); return null; }).when(port).close();
            return port;
        }

        PortHandle add(UsbSerialPort port) {
            return store.addPort(deviceId, port, mock(UsbDeviceConnection.class), Executors.newSingleThreadExecutor());
        }
    }
}
