import { readFileSync, writeFileSync } from 'node:fs';

// Local bridge fix for 0.2.0. Keep exact preimages so dependency upgrades fail
// closed until this patch is reviewed; npm ci reinstalls and patches from scratch.
const dependency = new URL('../node_modules/@leeskies/capacitor-usb-serial/', import.meta.url);
const pkg = JSON.parse(readFileSync(new URL('package.json', dependency), 'utf8'));
if (pkg.version !== '0.2.0') throw new Error(`Unexpected USB Serial bridge version: ${pkg.version}`);
const sources = new URL('android/src/main/java/com/capacitorusbserial/plugin/', dependency);
const changes = {
  'HandleStore.kt': [[
    '        runCatching { handle.stream.get()?.stop() }',
    `        // Invalidate callbacks before cancelling the blocking read. stop() is not a join.
        synchronized(handle) {
            runCatching { handle.stream.getAndSet(null)?.stop() }
        }`,
  ]],
  'UsbSerialImpl.kt': [[
    `        if (handle.stream.get()?.isRunning() == true) {
            throw UsbSerialError(UsbSerialErrorCode.INVALID_STATE, "Stream already running on port $portId")
        }
        lateinit var manager: SerialStreamManager
        manager =
            SerialStreamManager(
                portId = portId,
                port = handle.port,
                onData = { bytes ->
                    emitter("data", JSObject().put("portId", portId).put("data", Base64Util.encode(bytes)))
                },
                // Capture the manager so the error path can identity-guard its clear: a
                // late onRunError from this (dying) manager must not clobber a newer one.
                onError = { e -> onStreamError(handle, manager, e) },
            )
        manager.applyTuning(
            readTimeout,
            writeTimeout,
            readBufferSize,
            writeBufferSize,
            readQueueBufferCount,
            threadPriority,
        )
        manager.start()
        handle.stream.set(manager)
    }

    fun stopReading(portId: String) {
        val handle = store.getPort(portId)
        handle.stream.get()?.stop()
        handle.stream.set(null)
    }`,
    `        synchronized(handle) {
            // Check again under the same lock as stream retirement in closeHandle.
            store.getPort(portId)
            if (handle.stream.get()?.isRunning() == true) {
                throw UsbSerialError(UsbSerialErrorCode.INVALID_STATE, "Stream already running on port $portId")
            }
            lateinit var manager: SerialStreamManager
            manager =
                SerialStreamManager(
                    portId = portId,
                    port = handle.port,
                    onData = { bytes ->
                        emitter("data", JSObject().put("portId", portId).put("data", Base64Util.encode(bytes)))
                    },
                    onError = { e -> onStreamError(handle, manager, e) },
                )
            manager.applyTuning(
                readTimeout,
                writeTimeout,
                readBufferSize,
                writeBufferSize,
                readQueueBufferCount,
                threadPriority,
            )
            // Publish before starting: even the first read can fail immediately.
            handle.stream.set(manager)
            try {
                manager.start()
            } catch (e: Throwable) {
                handle.stream.compareAndSet(manager, null)
                throw e
            }
        }
    }

    fun stopReading(portId: String) {
        val handle = store.getPort(portId)
        synchronized(handle) {
            handle.stream.getAndSet(null)?.stop()
        }
    }`,
  ], [
    `        emitter("error", JSObject().put("portId", handle.portId).put("message", e.message ?: "stream error"))
        if (isDisconnect(handle, e)) {
            // Device is gone: perform detach cleanup and notify.
            val deviceId = handle.deviceId
            store.reapDevice(deviceId)
            emitter("detached", JSObject().put("deviceId", deviceId))
        } else {
            // Port stays usable: detach the dead manager so one-shot I/O resumes.
            // compareAndSet only — a new stream may already have replaced it.
            handle.stream.compareAndSet(dying, null)
        }`,
    `        synchronized(handle) {
            if (store.getPortOrNull(handle.portId) !== handle || !handle.stream.compareAndSet(dying, null)) return
            // An I/O failure describes this port, not the attachment. Only Android's
            // detach broadcast can invalidate a device ID and reap its other ports.
            emitter("error", JSObject().put("portId", handle.portId).put("message", e.message ?: "stream error"))
        }`,
  ], [
    '                store.reapDevice(handle.deviceId)',
    '                store.reapPort(handle.portId)',
  ]],
};

const edits = Object.entries(changes).map(([name, hunks]) => {
  const file = new URL(name, sources);
  const original = readFileSync(file, 'utf8');
  let patched = original;
  for (const [before, after] of hunks) {
    const first = patched.indexOf(before);
    if (first === -1 && patched.includes(after)) continue;
    if (first === -1 || first !== patched.lastIndexOf(before)) {
      throw new Error(`Cannot apply USB Serial lifecycle fix: unexpected source in ${name}`);
    }
    patched = patched.replace(before, () => after);
  }
  return { file, original, patched };
});
for (const { file, original, patched } of edits) {
  if (original !== patched) writeFileSync(file, patched);
}
