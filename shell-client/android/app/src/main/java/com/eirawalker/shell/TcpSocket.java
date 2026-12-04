package com.eirawalker.shell;

import java.io.IOException;
import java.net.InetSocketAddress;
import java.net.Socket;
import java.util.Arrays;

/** One never-reused socket. Close may run concurrently with connect, read or write. */
final class TcpSocket implements AutoCloseable {
    static final int MAX_CHUNK = 4096;
    private static final int CONNECT_MS = 5000;
    private final Socket socket = new Socket();

    void connect(String host, int port) throws IOException {
        socket.connect(new InetSocketAddress(host, port), CONNECT_MS);
        socket.setTcpNoDelay(true);
    }

    // A read returns available bytes, not a BPM1 frame; null maps orderly EOF.
    byte[] read() throws IOException {
        byte[] bytes = new byte[MAX_CHUNK];
        int length = socket.getInputStream().read(bytes);
        return length < 0 ? null : Arrays.copyOf(bytes, length);
    }

    void write(byte[] bytes) throws IOException {
        if (bytes.length == 0 || bytes.length > MAX_CHUNK) throw new IOException("Invalid TCP write size");
        // Socket OutputStream writes the whole array or throws; the kernel
        // handles partial sends and applies backpressure when its buffer fills.
        socket.getOutputStream().write(bytes);
    }

    @Override
    public void close() throws IOException {
        socket.close();
    }
}
