package ru.tvcontrol.app;

import android.app.Activity;
import android.content.Context;
import android.net.wifi.WifiManager;
import android.os.Handler;
import android.os.Looper;

import java.net.InetAddress;
import java.util.ArrayList;
import java.util.Collections;
import java.util.List;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.Future;

/**
 * AdbService — ядро автономного пульта.
 * Содержит всю логику управления ТВ (как tv_control.py), работает внутри APK:
 *   - поиск устройств (быстрый «Сканировать сеть» по порту 5555)
 *   - подключение (AdbClient.connect)
 *   - команды: питание, каналы, громкость, домой, приложения, статус.
 *
 * Любая команда выполняется в фоновом потоке; результат отдаётся в JS через
 * callback (идентификатор вызывающей функции передаётся строкой).
 */
public class AdbService {

    public interface Callback {
        void onResult(boolean ok, String message, String payload);
    }

    private final Activity activity;
    private final AdbAuth auth;
    private final Handler main = new Handler(Looper.getMainLooper());
    private final ExecutorService pool = Executors.newCachedThreadPool();

    // Выбранное устройство.
    private volatile String currentSerial = null;
    private volatile String currentName = "Неизвестное устройство";

    // Постоянный клиент для выбранного устройства.
    private volatile AdbClient currentClient = null;

    // Кэш найденных устройств (serial -> Device).
    private final java.util.Map<String, Device> devices = Collections.synchronizedMap(new java.util.LinkedHashMap<>());
    private volatile Future<?> scanTask = null;
    private volatile boolean scanning = false;

    public AdbService(Activity activity) {
        this.activity = activity;
        this.auth = AdbAuth.loadOrCreate(activity.getApplicationContext());
    }

    public String getCurrentSerial() {
        return currentSerial;
    }

    public String getCurrentName() {
        return currentName;
    }

    public void setCurrent(String serial, String name) {
        this.currentSerial = serial;
        if (name != null && !name.isEmpty()) {
            this.currentName = name;
        }
    }

    // ------------------------------------------------------------------
    // Мост для JS (вызывается с UI-потока)
    // ------------------------------------------------------------------

    public void jsDiscover(boolean scan, final Callback cb) {
        if (scan) {
            scanNetwork(cb);
        } else {
            // «Найти устройства»: показать уже известные (быстро, без скана).
            runBg(() -> {
                List<Device> list = new ArrayList<>(devices.values());
                String json = devicesJson(list);
                postOk(cb, "Найдено: " + list.size(), json);
            });
        }
    }

    public void jsAddDevice(String spec, final Callback cb) {
        runBg(() -> {
            String[] hp = parseHostPort(spec);
            if (hp == null) {
                postFail(cb, "Неверный адрес. Нужно IP или IP:PORT");
                return;
            }
            String host = hp[0];
            int port = Integer.parseInt(hp[1]);
            AdbClient c = AdbClient.connect(host, port, auth, 4000);
            if (c == null || !c.isAuthorized()) {
                postFail(cb, "Не удалось подключиться: " + (c == null ? "нет ответа" : c.getLastError()));
                return;
            }
            String name = c.shell("getprop ro.product.model", 4000).trim();
            if (name.isEmpty()) {
                name = c.shell("getprop ro.product.device", 4000).trim();
            }
            if (name.isEmpty()) {
                name = host;
            }
            if (currentClient != null) {
                currentClient.close();
            }
            currentClient = c;
            Device d = new Device(host, port, name);
            devices.put(d.serial(), d);
            setCurrent(d.serial(), d.name);
            postOk(cb, "Подключено: " + name, d.serial());
        });
    }

    public void jsSelect(String serial, final Callback cb) {
        Device d = devices.get(serial);
        if (d == null) {
            postFail(cb, "Устройство не найдено в списке");
            return;
        }
        setCurrent(d.serial(), d.name);
        postOk(cb, "Выбрано: " + d.name, d.serial());
    }

    /** Выполнить команду пульта. action: power_on/off/toggle/reboot/spam/home/
     * channel/volume_down/volume_up/volume_max/open/uninstall/list/status/add/scan/select. */
    public void jsCommand(final String action, final String value, final Callback cb) {
        runBg(() -> {
            if (currentSerial == null) {
                postFail(cb, "Сначала выбери устройство");
                return;
            }
            String[] hp = parseHostPort(currentSerial);
            if (hp == null) {
                postFail(cb, "Неверный адрес устройства");
                return;
            }
            try {
                switch (action == null ? "" : action) {
                    case "power_on": {
                        key(hp, 224);
                        Thread.sleep(300);
                        key(hp, 26);
                        postOk(cb, "ТВ включён", null);
                        break;
                    }
                    case "power_off": {
                        key(hp, 26);
                        postOk(cb, "ТВ выключен", null);
                        break;
                    }
                    case "power_toggle": {
                        key(hp, 26);
                        postOk(cb, "Питание переключено", null);
                        break;
                    }
                    case "reboot": {
                        shell(hp, "reboot", 8000);
                        postOk(cb, "ТВ перезагружается", null);
                        break;
                    }
                    case "spam": {
                        for (int i = 0; i < 15; i++) {
                            key(hp, 26);
                            Thread.sleep(600);
                        }
                        postOk(cb, "Спам x15 выполнен", null);
                        break;
                    }
                    case "home": {
                        key(hp, 3);
                        postOk(cb, "Домой", null);
                        break;
                    }
                    case "channel": {
                        if (value == null) {
                            postFail(cb, "Нужен номер канала");
                            return;
                        }
                        String digits = value.trim();
                        for (int i = 0; i < digits.length(); i++) {
                            char c = digits.charAt(i);
                            if (c < '0' || c > '9') {
                                postFail(cb, "Канал должен быть числом");
                                return;
                            }
                            key(hp, 7 + (c - '0'));
                        }
                        postOk(cb, "Канал " + digits, null);
                        break;
                    }
                    case "volume_down": {
                        for (int i = 0; i < 5; i++) {
                            key(hp, 25);
                        }
                        postOk(cb, "Громкость -", null);
                        break;
                    }
                    case "volume_up": {
                        for (int i = 0; i < 5; i++) {
                            key(hp, 24);
                        }
                        postOk(cb, "Громкость +", null);
                        break;
                    }
                    case "volume_max": {
                        for (int i = 0; i < 40; i++) {
                            key(hp, 24);
                        }
                        postOk(cb, "Громкость максимум", null);
                        break;
                    }
                    case "open": {
                        String out = openApp(hp, value);
                        postOk(cb, out, null);
                        break;
                    }
                    case "uninstall": {
                        String out = shell(hp, "pm uninstall " + quote(value), 30000);
                        if (out != null && (out.contains("Success") || out.contains("success"))) {
                            postOk(cb, "Приложение удалено", null);
                        } else {
                            postFail(cb, "Не удалось удалить: " + lastLine(out));
                        }
                        break;
                    }
                    case "list": {
                        String out = shell(hp, "pm list packages -3", 30000);
                        List<String> pkgs = new ArrayList<>();
                        if (out != null) {
                            for (String line : out.split("\n")) {
                                line = line.trim();
                                if (line.startsWith("package:")) {
                                    pkgs.add(line.substring("package:".length()).trim());
                                }
                            }
                        }
                        postOk(cb, "Приложений: " + pkgs.size(), jsonList(pkgs));
                        break;
                    }
                    case "status": {
                        String state = shell(hp, "getprop ro.product.model", 5000).trim();
                        String bat = shell(hp, "dumpsys battery | grep level", 5000);
                        postOk(cb, "Устройство: " + (state.isEmpty() ? currentName : state), null);
                        break;
                    }
                    case "add": {
                        jsAddDevice(value, cb);
                        return;
                    }
                    case "select": {
                        jsSelect(value, cb);
                        return;
                    }
                    default:
                        postFail(cb, "Неизвестная команда: " + action);
                }
            } catch (Exception e) {
                postFail(cb, "Ошибка: " + e.getMessage());
            }
        });
    }

    // ------------------------------------------------------------------
    // Поиск сети
    // ------------------------------------------------------------------

    /** Скан: сначала mDNS/DNS-SD (только настоящие ТВ — как в Clean Your TV),
     *  затем дополнительно TCP-порт 5555 по подсети (для ТВ без mDNS-анонса).
     *  Каждый найденный реально проверяется ADB-рукомплектом, если это возможно. */
    public void scanNetwork(final Callback cb) {
        if (scanning) {
            postFail(cb, "Сканирование уже идёт");
            return;
        }
        scanning = true;
        runBg(() -> {
            try {
                List<Device> list = new ArrayList<>();
                List<MdnsDiscoverer.Tv> mdns = new MdnsDiscoverer(activity).discoverSyncOrEmpty();

                // 1. mDNS-устройства — это настоящие ТВ, добавляем.
                for (MdnsDiscoverer.Tv t : mdns) {
                    String serial = t.host + ":" + 5555;
                    Device d = devices.get(serial);
                    if (d == null) {
                        d = new Device(t.host, 5555, t.displayName());
                        devices.put(d.serial(), d);
                    } else {
                        d = new Device(t.host, 5555, t.displayName());
                        devices.put(d.serial(), d);
                    }
                    if (!list.contains(d)) {
                        list.add(d);
                    }
                }

                // 2. Дополнительно TCP-порт 5555 по подсети (быстрый скан).
                String base = localSubnetBase();
                if (base != null) {
                    List<String> found = new ArrayList<>();
                    List<java.util.concurrent.Future<?>> futures = new ArrayList<>();
                    for (int i = 1; i < 255; i++) {
                        final String ip = base + i;
                        futures.add(pool.submit(() -> {
                            if (isTcpReachable(ip, AdbClient.DEFAULT_PORT, 250)) {
                                synchronized (found) {
                                    found.add(ip);
                                }
                            }
                        }));
                    }
                    for (java.util.concurrent.Future<?> f : futures) {
                        try {
                            f.get();
                        } catch (Exception ignored) {
                        }
                    }
                    List<String> sorted = new ArrayList<>(found);
                    Collections.sort(sorted);
                    for (String ip : sorted) {
                        String serial = ip + ":5555";
                        Device d = devices.get(serial);
                        if (d == null) {
                            // Только проверка ADB: подключение + имя (если есть).
                            AdbClient c = AdbClient.connect(ip, 5555, auth, 2500);
                            if (c != null && c.isAuthorized()) {
                                String name = c.shell("getprop ro.product.model", 3000).trim();
                                if (name.isEmpty()) {
                                    name = ip;
                                }
                                d = new Device(ip, 5555, name);
                                devices.put(d.serial(), d);
                                c.close();
                            }
                        }
                        if (d != null && !list.contains(d)) {
                            list.add(d);
                        }
                    }
                }

                // 3. Выбранное — первым.
                if (currentSerial != null) {
                    for (int i = 0; i < list.size(); i++) {
                        if (list.get(i).serial().equals(currentSerial)) {
                            Device cur = list.remove(i);
                            list.add(0, cur);
                            break;
                        }
                    }
                }

                postOk(cb, "Найдено устройств: " + list.size(), devicesJson(list));
            } finally {
                scanning = false;
            }
        });
    }

    private boolean isTcpReachable(String host, int port, int timeoutMs) {
        try {
            java.net.Socket s = new java.net.Socket();
            try {
                s.connect(new java.net.InetSocketAddress(host, port), timeoutMs);
                return true;
            } finally {
                s.close();
            }
        } catch (Exception e) {
            return false;
        }
    }

    private String localSubnetBase() {
        try {
            WifiManager wm = (WifiManager) activity.getApplicationContext()
                    .getSystemService(Context.WIFI_SERVICE);
            if (wm != null) {
                int ip = wm.getConnectionInfo().getIpAddress();
                if (ip != 0) {
                    return String.format(LocaleUs(), "%d.%d.%d.",
                            (ip & 0xff), ((ip >> 8) & 0xff), ((ip >> 16) & 0xff));
                }
            }
        } catch (Exception ignored) {
        }
        // Fallback: перебор сетевых интерфейсов.
        try {
            java.util.Enumeration<java.net.NetworkInterface> nets = java.net.NetworkInterface.getNetworkInterfaces();
            while (nets != null && nets.hasMoreElements()) {
                java.net.NetworkInterface ni = nets.nextElement();
                java.util.Enumeration<InetAddress> addrs = ni.getInetAddresses();
                while (addrs != null && addrs.hasMoreElements()) {
                    InetAddress a = addrs.nextElement();
                    if (a.isSiteLocalAddress() && !a.isLoopbackAddress()) {
                        byte[] b = a.getAddress();
                        if (b.length == 4) {
                            return (b[0] & 0xff) + "." + (b[1] & 0xff) + "." + (b[2] & 0xff) + ".";
                        }
                    }
                }
            }
        } catch (Exception ignored) {
        }
        return null;
    }

    // ------------------------------------------------------------------
    // Команды ADB
    // ------------------------------------------------------------------

    private void key(String[] hp, int keycode) {
        shell(hp, "input keyevent " + keycode, 5000);
    }

    /** Выполнить команду через постоянный клиент (или временный, если клиента нет). */
    private String shell(String[] hp, String cmd, int timeoutMs) {
        AdbClient c = currentClient;
        if (c != null) {
            String out = c.shell(cmd, timeoutMs);
            if (c.getLastError() == null || c.getLastError().isEmpty()) {
                return out;
            }
            // Соединение упало — пере-подключимся
            currentClient = null;
        }
        AdbClient fresh = AdbClient.connect(hp[0], Integer.parseInt(hp[1]), auth, 4000);
        if (fresh != null && fresh.isAuthorized()) {
            currentClient = fresh;
            return fresh.shell(cmd, timeoutMs);
        }
        if (fresh != null) {
            fresh.close();
        }
        return "";
    }

    private String openApp(String[] hp, String pkg) {
        pkg = (pkg == null ? "" : pkg.trim());
        if (pkg.isEmpty()) {
            return "Нужен пакет, напр. com.google.android.youtube";
        }
        // resolve-activity --brief даёт строку вида "package/activity"
        String out = shell(hp, "cmd package resolve-activity --brief " + quote(pkg), 20000);
        String activity = null;
        if (out != null) {
            for (String line : out.split("\n")) {
                line = line.trim();
                if (!line.isEmpty() && !line.toLowerCase().startsWith("priority") && line.contains("/")) {
                    activity = line;
                    break;
                }
            }
        }
        if (activity != null) {
            String r = shell(hp, "am start -n " + activity, 20000);
            if (r == null || r.contains("Error") || r.contains("java.lang")) {
                return "Не открылось: " + lastLine(r);
            }
            return "Открыто: " + activity;
        }
        String m = shell(hp, "monkey -p " + quote(pkg) + " 1", 40000);
        if (m != null && (m.contains("Events injected") || !m.contains("No activities found"))) {
            return "Открыто (monkey): " + pkg;
        }
        return "Не удалось найти " + pkg;
    }

    private static String quote(String s) {
        if (s == null) {
            return "";
        }
        return "'" + s.replace("'", "'\\''") + "'";
    }

    private static String lastLine(String s) {
        if (s == null || s.isEmpty()) {
            return "нет данных";
        }
        String[] lines = s.trim().split("\n");
        return lines[lines.length - 1].trim();
    }

    // ------------------------------------------------------------------
    // Вспомогательное
    // ------------------------------------------------------------------

    private String[] parseHostPort(String serial) {
        if (serial == null) {
            return null;
        }
        String s = serial.trim().replace("http://", "").replace("https://", "").trim();
        if (s.isEmpty()) {
            return null;
        }
        String host;
        int port = AdbClient.DEFAULT_PORT;
        if (s.startsWith("[")) {
            // IPv6
            int idx = s.indexOf(']');
            if (idx < 0) {
                return null;
            }
            host = s.substring(1, idx);
            if (idx + 1 < s.length() && s.charAt(idx + 1) == ':') {
                try {
                    port = Integer.parseInt(s.substring(idx + 2));
                } catch (Exception e) {
                    return null;
                }
            }
        } else if (s.contains(":")) {
            int idx = s.lastIndexOf(':');
            String p = s.substring(idx + 1);
            if (p.isEmpty() || !isDigits(p)) {
                return null;
            }
            host = s.substring(0, idx);
            port = Integer.parseInt(p);
        } else {
            host = s;
        }
        if (port < 1 || port > 65535 || host.isEmpty()) {
            return null;
        }
        return new String[]{host, String.valueOf(port)};
    }

    private static boolean isDigits(String s) {
        for (int i = 0; i < s.length(); i++) {
            if (!Character.isDigit(s.charAt(i))) {
                return false;
            }
        }
        return true;
    }

    private static java.util.Locale LocaleUs() {
        return java.util.Locale.US;
    }

    // JSON (маленький встроенный генератор без зависимостей)
    static String devicesJson(List<Device> list) {
        StringBuilder sb = new StringBuilder("[");
        for (int i = 0; i < list.size(); i++) {
            if (i > 0) {
                sb.append(',');
            }
            Device d = list.get(i);
            sb.append("{")
                    .append("\"serial\":").append(jsonStr(d.serial()))
                    .append(",\"name\":").append(jsonStr(d.name))
                    .append(",\"type\":\"СЕТЬ\"}")
            ;
        }
        sb.append("]");
        return sb.toString();
    }

    static String jsonList(List<String> items) {
        StringBuilder sb = new StringBuilder("[");
        for (int i = 0; i < items.size(); i++) {
            if (i > 0) {
                sb.append(',');
            }
            sb.append(jsonStr(items.get(i)));
        }
        sb.append("]");
        return sb.toString();
    }

    static String jsonStr(String s) {
        if (s == null) {
            return "\"\"";
        }
        StringBuilder sb = new StringBuilder("\"");
        for (int i = 0; i < s.length(); i++) {
            char c = s.charAt(i);
            switch (c) {
                case '"':
                    sb.append("\\\"");
                    break;
                case '\\':
                    sb.append("\\\\");
                    break;
                case '\n':
                    sb.append("\\n");
                    break;
                case '\r':
                    sb.append("\\r");
                    break;
                case '\t':
                    sb.append("\\t");
                    break;
                default:
                    if (c < 0x20) {
                        sb.append(String.format(LocaleUs(), "\\u%04x", (int) c));
                    } else {
                        sb.append(c);
                    }
            }
        }
        sb.append("\"");
        return sb.toString();
    }

    // ------------------------------------------------------------------
    // Потоки + callback
    // ------------------------------------------------------------------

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
        if (cb == null) {
            return;
        }
        main.post(() -> cb.onResult(ok, msg, payload));
    }
}