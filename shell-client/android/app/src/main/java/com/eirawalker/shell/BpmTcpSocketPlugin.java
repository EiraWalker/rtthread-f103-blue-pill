package com.eirawalker.shell;

import android.util.Base64;
import com.getcapacitor.JSObject;
import com.getcapacitor.Plugin;
import com.getcapacitor.PluginCall;
import com.getcapacitor.PluginMethod;
import com.getcapacitor.annotation.CapacitorPlugin;
import java.io.IOException;
import java.util.concurrent.ArrayBlockingQueue;
import java.util.concurrent.RejectedExecutionException;
import java.util.concurrent.ThreadPoolExecutor;
import java.util.concurrent.TimeUnit;
import org.json.JSONObject;

@CapacitorPlugin(name = "BpmTcpSocket")
public final class BpmTcpSocketPlugin extends Plugin {
    private static final int MAX_ENCODED_CHUNK = ((TcpSocket.MAX_CHUNK + 2) / 3) * 4;
    // Read and write must not block one another or the bridge's close call.
    // Bound queued work even if the OS is slow to resolve a cancelled hostname.
    private final ThreadPoolExecutor workers = new ThreadPoolExecutor(
        3, 3, 30, TimeUnit.SECONDS, new ArrayBlockingQueue<>(8));
    private Connection active;

    private static final class Connection {
        final String id;
        final TcpSocket socket = new TcpSocket();
        Connection(String id) { this.id = id; }
    }

    @PluginMethod
    public synchronized void open(PluginCall call) {
        String id = call.getString("id");
        String host = call.getString("host");
        Integer port = call.getInt("port");
        if (id == null || id.length() != 36 || host == null || host.isEmpty() || host.length() > 253 ||
            port == null || port < 1 || port > 65535) {
            call.reject("Invalid TCP endpoint");
            return;
        }
        if (active != null) {
            call.reject("A TCP connection is already open or opening");
            return;
        }
        Connection connection = active = new Connection(id);
        if (!dispatch(call, () -> {
            try {
                connection.socket.connect(host, port);
                call.resolve();
            } catch (IOException | RuntimeException ignored) {
                retire(connection);
                call.reject("TCP connection failed");
            }
        })) retire(connection);
    }

    @PluginMethod
    public void read(PluginCall call) {
        Connection connection = find(call);
        if (connection == null) return;
        dispatch(call, () -> {
            try {
                byte[] bytes = connection.socket.read();
                Object data = bytes == null ? JSONObject.NULL : Base64.encodeToString(bytes, Base64.NO_WRAP);
                call.resolve(new JSObject().put("data", data));
            } catch (IOException ignored) {
                call.reject("TCP read failed");
            }
        });
    }

    @PluginMethod
    public void write(PluginCall call) {
        Connection connection = find(call);
        if (connection == null) return;
        String data = call.getString("data");
        if (data == null || data.length() > MAX_ENCODED_CHUNK) {
            call.reject("Invalid TCP write size");
            return;
        }
        dispatch(call, () -> {
            try {
                connection.socket.write(Base64.decode(data, Base64.NO_WRAP));
                call.resolve();
            } catch (IOException | IllegalArgumentException ignored) {
                call.reject("TCP write failed");
            }
        });
    }

    @PluginMethod
    public synchronized void close(PluginCall call) {
        if (active != null && active.id.equals(call.getString("id"))) retire(active);
        call.resolve();
    }

    @Override
    protected synchronized void handleOnDestroy() {
        if (active != null) retire(active);
        workers.shutdownNow();
    }

    private synchronized Connection find(PluginCall call) {
        if (active != null && active.id.equals(call.getString("id"))) return active;
        call.reject("TCP connection is closed");
        return null;
    }

    private synchronized void retire(Connection connection) {
        try { connection.socket.close(); }
        catch (IOException ignored) { /* The connection cannot be reused. */ }
        finally { if (active == connection) active = null; }
    }

    private boolean dispatch(PluginCall call, Runnable operation) {
        try {
            workers.execute(operation);
            return true;
        } catch (RejectedExecutionException ignored) {
            call.reject("TCP worker unavailable");
            return false;
        }
    }
}
