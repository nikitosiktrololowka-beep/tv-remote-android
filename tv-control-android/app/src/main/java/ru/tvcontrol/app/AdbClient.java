package ru.tvcontrol.app;

import android.os.Build;

import java.io.ByteArrayOutputStream;
import java.io.EOFException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.Socket;
import java.nio.charset.StandardCharsets;
import java.security.KeyFactory;
import java.security.MessageDigest;
import java.security.Signature;
import java.util.ArrayList;
import java.util.List;

/**
 * ADB-клиент на чистой Java для Android — полный протокол adbd:
 *   - TCP-подключение к порту 5555
 *   - CNXN/AUTH handshake (RSASHA256-подпись RSA-ключа; авторизация как adb)
 *   - открытие shell-транспорта для команд (input, am, pm, getprop ...)
 *   - постоянное соединение: команды исполняются по одному каналу,
 *     чтобы «спам x15» не переподключался 15 раз.
 *
 * Используется системный Android API (Base64, java.security) — без внешних
 * библиотек, без root, без ПК.
 */
public final class AdbClient {

    public static final int DEFAULT_PORT = 5555;
    private static final String VERSION = "001f"; // 31 — версия протокола adbd
    private static final int MAX_PAYLOAD = 4 * 1024;

    // Статусы протокола
    private static final int AUTH_TOKEN = 1;
    private static final int AUTH_SIGNATURE = 2;
    private static final int AUTH_RSAPUBLICKEY = 3;

    private final String host;
    private final int port;
    private final AdbAuth auth;

    private Socket socket;
    private InputStream in;
    private OutputStream out;
    private boolean authorized = false;
    private final List<String> pending = new ArrayList<>();
    private String lastError;

    private AdbClient(String host, int port, AdbAuth auth) {
        this.host = host;
        this.port = port;
        this.auth = auth;
    }

    public String getLastError() {
        return lastError;
    }

    /**
     * Открыть соединение и выполнить handshake. Если adbd требует ключ —
     * шлём AUTH(RSAPUBLICKEY) и ждём: в этот момент на экране ТВ появится
     * запрос «Разрешить отладку». После подтверждения continue подключается.
     */
    public static AdbClient connect(String host, int port, AdbAuth auth, int timeoutMs) {
        AdbClient c = new AdbClient(host, port, auth);
        try {
            c.socket = new Socket();
            c.socket.connect(new java.net.InetSocketAddress(host, port), timeoutMs);
            c.socket.setSoTimeout(timeoutMs);
            c.in = c.socket.getInputStream();
            c.out = c.socket.getOutputStream();

            // CNXN (клиент: версия, max payload, системный идентификатор)
            StringBuilder sys = new StringBuilder("host::");
            sys.append(Build.MANUFACTURER).append(';').append(Build.MODEL).append(';')
                    .append(Build.VERSION.RELEASE).append(';').append(Build.VERSION.SDK_INT).append(';')
                    .append("tv-control");
            byte[] sysb = sys.toString().getBytes(StandardCharsets.UTF_8);
            c.writeCommand("CNXN", new byte[]{0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0x10, 0, 0, 0, 0, 0}, sysb);

            // Читаем ответы, пока не добьёмся авторизации
            long deadline = System.currentTimeMillis() + timeoutMs;
            while (System.currentTimeMillis() < deadline) {
                AdbPacket p = c.readPacket();
                if (p == null) {
                    break;
                }
                switch (p.command) {
                    case "CNXN":
                        c.authorized = true;
                        return c;
                    case "AUTH":
                        if (p.arg0 == AUTH_TOKEN) {
                            // Сервер прислал токен — подписываем и отправляем
                            byte[] signed = c.signToken(p.payload);
                            c.writeCommand("AUTH", new int[]{AUTH_SIGNATURE, 0}, signed);
                        } else if (p.arg0 == AUTH_SIGNATURE) {
                            // Сервер отверг подпись — предлагаем публичный ключ
                            c.writeCommand("AUTH", new int[]{AUTH_RSAPUBLICKEY, 0},
                                    c.auth.publicKeyPayload().getBytes(StandardCharsets.UTF_8));
                        } else if (p.arg0 == AUTH_RSAPUBLICKEY) {
                            // Ключ принят — ждём CNXN
                            // (продолжаем цикл)
                        }
                        break;
                    case "FAIL":
                        c.lastError = new String(p.payload, StandardCharsets.UTF_8);
                        c.close();
                        return null;
                    default:
                        break;
                }
            }
            c.close();
            return null;
        } catch (Exception e) {
            c.lastError = e.getMessage();
            c.close();
            return null;
        }
    }

    public boolean isAuthorized() {
        return authorized;
    }

    // ------------------------------------------------------------------
    // Выполнение shell-команд
    // ------------------------------------------------------------------

    /**
     * Выполнить shell-команду. Возвращает вывод. При переподключении
     * (авторизация истекла / соединение разорвано) делает одну попытку
     * заново открыть socket.
     */
    public synchronized String shell(String command, int timeoutMs) {
        lastError = null;
        try {
            ensureConnected(timeoutMs);
            // Открываем транспорт "shell:cmd"
            writeCommand("OPEN", new int[]{0, 0}, ("shell:" + command).getBytes(StandardCharsets.UTF_8));
            // Первый пакет OKAY/FAIL
            AdbPacket p = readTimeout(timeoutMs);
            if (p == null) {
                return "";
            }
            if (p.command.equals("FAIL")) {
                lastError = new String(p.payload, StandardCharsets.UTF_8);
                return "";
            }
            if (!p.command.equals("OKAY")) {
                return "";
            }
            ByteArrayOutputStream data = new ByteArrayOutputStream();
            long deadline = System.currentTimeMillis() + timeoutMs;
            while (System.currentTimeMillis() < deadline) {
                AdbPacket r = readTimeout((int) Math.min(timeoutMs, 2000));
                if (r == null) {
                    break;
                }
                if (r.command.equals("WRTE")) {
                    data.write(r.payload);
                    // подтверждаем
                    writeCommand("OKAY", new int[]{r.arg0, r.arg1}, new byte[0]);
                } else if (r.command.equals("CLSE")) {
                    break;
                }
            }
            return new String(data.toByteArray(), StandardCharsets.UTF_8);
        } catch (Exception e) {
            lastError = e.getMessage();
            return "";
        }
    }

    /** Быстрая команда без ожидания вывода (keyevent, power и т.п.). */
    public void fire(String command, int timeoutMs) {
        shell(command, timeoutMs);
    }

    private void ensureConnected(int timeoutMs) throws Exception {
        if (socket == null || socket.isClosed() || !authorized) {
            // закрываем старое, открываем заново (повторная авторизация)
            close();
            AdbClient c = connect(host, port, auth, timeoutMs);
            if (c == null || !c.isAuthorized()) {
                throw new Exception(lastError == null ? "не удалось авторизоваться на ТВ" : lastError);
            }
            // переносим состояние
            this.socket = c.socket;
            this.in = c.in;
            this.out = c.out;
            this.authorized = true;
            this.lastError = null;
        }
    }

    // ------------------------------------------------------------------
    // Handshake helpers
    // ------------------------------------------------------------------

    private byte[] signToken(byte[] token) throws Exception {
        Signature sig = Signature.getInstance("SHA256withRSA");
        sig.initSign(auth.privateKey());
        sig.update(token);
        return sig.sign();
    }

    private void writeCommand(String cmd, byte[] arg, byte[] payload) throws Exception {
        writeCommand(cmd, new int[]{arg[0], arg[1]}, payload);
    }

    private void writeCommand(String cmd, int[] args, byte[] payload) throws Exception {
        if (cmd.length() != 4) {
            throw new IllegalArgumentException("cmd must be 4 chars");
        }
        int len = payload == null ? 0 : payload.length;
        byte[] hdr = new byte[24];
        System.arraycopy(cmd.getBytes(StandardCharsets.US_ASCII), 0, hdr, 0, 4);
        putInt(hdr, 4, args[0]);
        putInt(hdr, 8, args[1]);
        putInt(hdr, 12, len);
        putInt(hdr, 16, 0x06000000); // CHECKSUM (простой xor-sum)
        putInt(hdr, 20, 1);          // magic = 0x06000001
        int xor = 0;
        if (payload != null) {
            for (byte b : payload) {
                xor ^= (b & 0xff);
            }
        }
        // перезапишем поле checksum реальным xor (выше 0 для примера)
        putInt(hdr, 16, xor);
        out.write(hdr);
        if (len > 0) {
            out.write(payload);
        }
        out.flush();
    }

    private void putInt(byte[] b, int off, int v) {
        b[off] = (byte) (v & 0xff);
        b[off + 1] = (byte) ((v >> 8) & 0xff);
        b[off + 2] = (byte) ((v >> 16) & 0xff);
        b[off + 3] = (byte) ((v >> 24) & 0xff);
    }

    private int getInt(byte[] b, int off) {
        return (b[off] & 0xff) | ((b[off + 1] & 0xff) << 8)
                | ((b[off + 2] & 0xff) << 16) | ((b[off + 3] & 0xff) << 24);
    }

    private static final class AdbPacket {
        String command;
        int arg0;
        int arg1;
        byte[] payload;
    }

    private AdbPacket readPacket() throws Exception {
        return readTimeout(3000);
    }

    private AdbPacket readTimeout(int timeoutMs) throws Exception {
        long deadline = System.currentTimeMillis() + timeoutMs;
        while (true) {
            int remaining = (int) Math.max(0, deadline - System.currentTimeMillis());
            socket.setSoTimeout(Math.max(100, Math.min(remaining, 5000)));
            if (remaining <= 0) {
                return null;
            }
            byte[] hdr = new byte[24];
            try {
                readFully(hdr);
            } catch (EOFException e) {
                return null;
            }
            String cmd = new String(hdr, 0, 4, StandardCharsets.US_ASCII);
            int arg0 = getInt(hdr, 4);
            int arg1 = getInt(hdr, 8);
            int len = getInt(hdr, 12);
            if (len > 64 * 1024 * 1024) {
                throw new Exception("слишком большой пакет: " + len);
            }
            byte[] payload = null;
            if (len > 0) {
                payload = new byte[len];
                readFully(payload);
            }
            AdbPacket p = new AdbPacket();
            p.command = cmd;
            p.arg0 = arg0;
            p.arg1 = arg1;
            p.payload = payload == null ? new byte[0] : payload;
            return p;
        }
    }

    private void readFully(byte[] b) throws Exception {
        int off = 0;
        while (off < b.length) {
            int r = in.read(b, off, b.length - off);
            if (r < 0) {
                throw new EOFException();
            }
            off += r;
        }
    }

    public void close() {
        try {
            if (socket != null) {
                socket.close();
            }
        } catch (Exception ignored) {
        }
        socket = null;
        in = null;
        out = null;
        authorized = false;
    }
}