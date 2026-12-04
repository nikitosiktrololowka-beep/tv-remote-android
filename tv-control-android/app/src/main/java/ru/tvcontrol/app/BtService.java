package ru.tvcontrol.app;

import android.app.Activity;
import android.bluetooth.BluetoothAdapter;
import android.bluetooth.BluetoothDevice;
import android.bluetooth.BluetoothManager;
import android.bluetooth.BluetoothSocket;
import android.content.Context;
import android.content.pm.PackageManager;
import android.os.Build;
import android.os.Handler;
import android.os.Looper;

import java.io.OutputStream;
import java.util.ArrayList;
import java.util.List;
import java.util.Set;
import java.util.UUID;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

/**
 * BtService — подключение к M5StickC Plus2 (ESP32) по Bluetooth SPP.
 * ESP32 ведёт себя как последовательный Bluetooth-пульт: телефон шлёт ему
 * текстовые команды ("power_on", "volume_up", ...), ESP32 ретранслирует их
 * на ТВ (IR / USB-сериал / GPIO). Никакого сервера на ПК не нужно.
 */
public class BtService {

    public interface Callback {
        void onResult(boolean ok, String message, String payload);
    }

    private static final UUID SPP_UUID =
            UUID.fromString("00001101-0000-1000-8000-00805F9B34FB");

    private final Activity activity;
    private final Handler main = new Handler(Looper.getMainLooper());
    private final ExecutorService pool = Executors.newCachedThreadPool();

    private volatile BluetoothSocket socket = null;
    private volatile OutputStream output = null;
    private volatile String connectedName = null;

    public BtService(Activity activity) {
        this.activity = activity;
    }

    public boolean isConnected() {
        return socket != null && socket.isConnected();
    }

    private BluetoothAdapter adapter() {
        BluetoothManager bm = (BluetoothManager) activity.getSystemService(Context.BLUETOOTH_SERVICE);
        return bm == null ? null : bm.getAdapter();
    }

    private boolean hasBtPermission() {
        if (Build.VERSION.SDK_INT >= 31) {
            return activity.checkSelfPermission("android.permission.BLUETOOTH_CONNECT")
                    == PackageManager.PERMISSION_GRANTED;
        }
        return true;
    }

    /** Список уже сопряжённых устройств (для выбора ESP32). */
    public void scan(final Callback cb) {
        runBg(() -> {
            try {
                BluetoothAdapter a = adapter();
                if (a == null) {
                    postFail(cb, "Bluetooth недоступен на этом устройстве");
                    return;
                }
                if (a.isEnabled() == false) {
                    postFail(cb, "Включи Bluetooth на телефоне");
                    return;
                }
                if (!hasBtPermission()) {
                    postFail(cb, "Нет разрешения BLUETOOTH_CONNECT. Дай разрешение в настройках.");
                    return;
                }
                List<String[]> rows = new ArrayList<>();
                Set<BluetoothDevice> bonded = a.getBondedDevices();
                String json = "[";
                int i = 0;
                if (bonded != null) {
                    for (BluetoothDevice d : bonded) {
                        String name = d.getName() == null ? d.getAddress() : d.getName();
                        if (i > 0) json += ",";
                        json += "{\"address\":\"" + d.getAddress() + "\","
                                + "\"name\":" + AdbService.jsonStr(name) + "}";
                        i++;
                    }
                }
                json += "]";
                postOk(cb, "Сопряжённых устройств: " + i, json);
            } catch (Exception e) {
                postFail(cb, "Ошибка скана: " + e.getMessage());
            }
        });
    }

    /** Подключиться к сопряжённому ESP32 по адресу BT. */
    public void connect(final String address, final Callback cb) {
        runBg(() -> {
            try {
                BluetoothAdapter a = adapter();
                if (a == null || !hasBtPermission()) {
                    postFail(cb, "Нет Bluetooth/разрешения");
                    return;
                }
                if (socket != null && socket.isConnected()) {
                    postOk(cb, "Уже подключено: " + connectedName, null);
                    return;
                }
                BluetoothDevice dev = a.getRemoteDevice(address);
                BluetoothSocket s = dev.createRfcommSocketToServiceRecord(SPP_UUID);
                s.connect();
                socket = s;
                output = s.getOutputStream();
                connectedName = dev.getName() == null ? dev.getAddress() : dev.getName();
                // Отправляем маркер готовности (ESP32 вернёт статус).
                writeLine("PING");
                postOk(cb, "Подключено: " + connectedName, connectedName);
            } catch (Exception e) {
                postFail(cb, "Не удалось подключиться: " + e.getMessage());
                closeQuietly();
            }
        });
    }

    public void status(final Callback cb) {
        if (isConnected()) {
            postOk(cb, "ESP32 подключен: " + connectedName, connectedName);
        } else {
            postFail(cb, "ESP32 не подключен. Нажми «Обновить» и выбери M5StickC.");
        }
    }

    /** Отправить команду на ESP32 (режим пульта по Bluetooth). */
    public void sendAction(final String action, final String value, final Callback cb) {
        runBg(() -> {
            if (!isConnected()) {
                postFail(cb, "ESP32 не подключен");
                return;
            }
            try {
                String cmd = action == null ? "" : action;
                if (value != null && !value.isEmpty()) {
                    cmd = cmd + "=" + value;
                }
                writeLine(cmd);
                postOk(cb, "ESP32: " + cmd, null);
            } catch (Exception e) {
                postFail(cb, "Ошибка отправки: " + e.getMessage());
            }
        });
    }

    private void writeLine(String s) throws Exception {
        if (output != null) {
            output.write((s + "\n").getBytes("UTF-8"));
            output.flush();
        }
    }

    private void closeQuietly() {
        try {
            if (socket != null) socket.close();
        } catch (Exception ignored) {
        }
        socket = null;
        output = null;
        connectedName = null;
    }

    public void disconnect() {
        closeQuietly();
    }

    private void runBg(Runnable r) {
        pool.submit(r);
    }

    private void postOk(final Callback cb, final String msg, final String payload) {
        post(cb, true, msg, payload);
    }

    private void postFail(final Callback cb, final String msg) {
        post(cb, false, msg, null);
    }

    private void post(final Callback cb, final boolean ok, final String msg, final String payload) {
        if (cb == null) return;
        main.post(() -> cb.onResult(ok, msg, payload));
    }
}