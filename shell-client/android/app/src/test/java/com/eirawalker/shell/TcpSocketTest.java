package com.eirawalker.shell;

import static org.junit.Assert.*;

import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.net.InetAddress;
import java.net.ServerSocket;
import java.net.Socket;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.FutureTask;
import java.util.concurrent.TimeUnit;
import org.junit.Test;

public class TcpSocketTest {
    @Test(timeout = 5000)
    public void exchangesRawBinaryAndDrainsDataBeforeEof() throws IOException {
        try (ServerSocket server = loopback(); TcpSocket client = new TcpSocket()) {
            client.connect("127.0.0.1", server.getLocalPort());
            try (Socket peer = server.accept()) {
                peer.setSoTimeout(2000);
                byte[] fromClient = {(byte) 0xb7, 0, (byte) 0xff, 0x0a};
                client.write(fromClient);
                byte[] accepted = new byte[fromClient.length];
                new java.io.DataInputStream(peer.getInputStream()).readFully(accepted);
                assertArrayEquals(fromClient, accepted);

                byte[] fromPeer = new byte[9001];
                new java.util.Random(7).nextBytes(fromPeer);
                peer.getOutputStream().write(fromPeer, 0, 2);
                assertArrayEquals(java.util.Arrays.copyOf(fromPeer, 2), readExactly(client, 2));
                peer.getOutputStream().write(fromPeer, 2, fromPeer.length - 2);
                peer.shutdownOutput();
                assertArrayEquals(java.util.Arrays.copyOfRange(fromPeer, 2, fromPeer.length),
                    readExactly(client, fromPeer.length - 2));
                assertNull(client.read());
            }
        }
    }

    @Test(timeout = 5000)
    public void closeCancelsPendingReadAndCannotReopenOldSocket() throws Exception {
        try (ServerSocket server = loopback(); TcpSocket client = new TcpSocket()) {
            client.connect("127.0.0.1", server.getLocalPort());
            try (Socket peer = server.accept()) {
                CountDownLatch started = new CountDownLatch(1);
                FutureTask<Boolean> reading = new FutureTask<>(() -> {
                    started.countDown();
                    try { client.read(); return false; }
                    catch (IOException expected) { return true; }
                });
                Thread reader = new Thread(reading);
                reader.setDaemon(true);
                reader.start();
                assertTrue(started.await(2, TimeUnit.SECONDS));
                client.close();
                assertTrue(reading.get(2, TimeUnit.SECONDS));
                assertThrows(IOException.class, () -> client.connect("127.0.0.1", server.getLocalPort()));
                assertThrows(IOException.class, () -> client.write(new byte[] {1}));
            }
            try (TcpSocket next = new TcpSocket()) {
                next.connect("127.0.0.1", server.getLocalPort());
                try (Socket peer = server.accept()) {
                    peer.setSoTimeout(2000);
                    next.write(new byte[] {7});
                    assertEquals(7, peer.getInputStream().read());
                }
            }
        }
    }

    private static ServerSocket loopback() throws IOException {
        return new ServerSocket(0, 1, InetAddress.getByName("127.0.0.1"));
    }

    private static byte[] readExactly(TcpSocket socket, int size) throws IOException {
        ByteArrayOutputStream result = new ByteArrayOutputStream();
        while (result.size() < size) {
            byte[] part = socket.read();
            assertNotNull(part);
            assertTrue(part.length > 0 && part.length <= 4096);
            result.write(part);
        }
        return result.toByteArray();
    }
}
