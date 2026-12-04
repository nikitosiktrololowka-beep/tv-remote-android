package ru.tvcontrol.app;

import android.content.Context;
import android.net.nsd.NsdManager;
import android.net.nsd.NsdServiceInfo;
import android.os.Handler;
import android.os.Looper;

import java.net.Inet4Address;
import java.net.InetAddress;
import java.util.ArrayList;
import java.util.Collections;
import java.util.LinkedHashMap;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.TimeUnit;

/**
 * MdnsDiscoverer — поиск настоящих ТВ в сети через mDNS/DNS-SD.
 *
 * Полностью повторяет логику приложения Clean Your TV 0.4.7
 * (см. декомпилированные tz1/rz1/qz1/rr0):
 *   - ищем сервисы: _androidtvremote2._tcp, _googlecast._tcp, _adb._tcp,
 *     _adb-tls-pairing._tcp, _adb-tls-connect._tcp
 *   - резолвим каждый сервис через NsdManager.resolveService
 *   - имя устройства = TXT "fn" (friendlyName), модель = TXT "md"
 *   - если "fn" пуст — берём serviceName (до "._type._tcp")
 *   - IP = первый Inet4Address из резолва (минус loopback и 0.0.0.0)
 *   - порт открыт? — параметр port5555Open (connect к host:5555, ADB Wi-Fi)
 *
 * Результат — List<MdnsDiscoverer.Tv> (имя, модель, host, порт открыт, sources).
 */
public class MdnsDiscoverer {

    /** Найденный ТВ (аналог FoundTv из исходника). */
    public static class Tv {
        public final String host;          // IP
        public final String friendlyName;  // TXT fn или serviceName
        public final String model;         // TXT md
        public final Set<String> sources;  // {ANDROID_TV_REMOTE, GOOGLE_CAST, ADB_MDNS...}
        public boolean port5555Open;       // заполняется после mDNS-сбора
        public final int adbPort;          // порт, где реально отвечает ADB (или 5555)

        Tv(String host, String friendlyName, String model,
           Set<String> sources, boolean port5555Open, int adbPort) {
            this.host = host;
            this.friendlyName = friendlyName;
            this.model = model;
            this.sources = sources;
            this.port5555Open = port5555Open;
            this.adbPort = adbPort;
        }

        public String displayName() {
            String n = (friendlyName == null || friendlyName.isEmpty()) ? host : friendlyName;
            if (model != null && !model.isEmpty()) {
                return n + " (" + model + ")";
            }
            return n;
        }
    }

    /** Тип сервиса → метка источника (как enum Lrd0 в исходнике). */
    public static final String[][] TYPES = {
            {"_androidtvremote2._tcp", "ANDROID_TV_REMOTE"},
            {"_googlecast._tcp", "GOOGLE_CAST"},
            {"_adb._tcp", "ADB_MDNS"},
            {"_adb-tls-pairing._tcp", "ADB_TLS_PAIRING"},
            {"_adb-tls-connect._tcp", "ADB_TLS_CONNECT"},
    };
    private static final int DISCOVER_TIMEOUT_MS = 3000;

    private final Context app;
    private final Handler main = new Handler(Looper.getMainLooper());
    private final ExecutorService pool = Executors.newCachedThreadPool();

    public MdnsDiscoverer(Context context) {
        this.app = context.getApplicationContext();
    }

    public interface Callback {
        void onResult(List<Tv> tvs);
    }

    /** Запустить mDNS-поиск (НЕ на UI-потоке). */
    public void discover(final Callback cb) {
        pool.submit(() -> {
            List<Tv> tvs = discoverSync();
            main.post(() -> cb.onResult(tvs));
        });
    }

    /** Синхронный mDNS-поиск внутри фонового потока (блокирует до ~3с).
     *  Должен вызываться НЕ из UI-потока. Если сбой — вернёт пусто. */
    public List<Tv> discoverSyncOrEmpty() {
        try {
            return discoverSync();
        } catch (Exception e) {
            return new ArrayList<>();
        }
    }

    /** Синхронный mDNS-поиск (блокирующий, до ~3с). */
    private List<Tv> discoverSync() {
        final List<Tv> result = new ArrayList<>();
        final Object byHostLock = new Object();
        final Map<String, Tv> byHost = new LinkedHashMap<>();

        final NsdManager nsd = (NsdManager) app.getSystemService(Context.NSD_SERVICE);
        if (nsd == null) {
            return result;
        }

        final CountDownLatch latch = new CountDownLatch(1);
        final List<NsdManager.DiscoveryListener> listeners = new ArrayList<>();

        final NsdManager.DiscoveryListener baseListener = new NsdManager.DiscoveryListener() {
            @Override
            public void onDiscoveryStarted(String serviceType) {
            }

            @Override
            public void onServiceFound(NsdServiceInfo serviceInfo) {
                // резолвим, чтобы достать IP и TXT
                final String type = serviceInfo.getServiceType();
                final String name = serviceInfo.getServiceName();
                nsd.resolveService(serviceInfo, new NsdManager.ResolveListener() {
                    @Override
                    public void onResolveFailed(NsdServiceInfo serviceInfo, int errorCode) {
                    }

                    @Override
                    public void onServiceResolved(NsdServiceInfo info) {
                        collect(info, type, name, byHost, byHostLock, result);
                    }
                });
            }

            @Override
            public void onServiceLost(NsdServiceInfo serviceInfo) {
            }

            @Override
            public void onDiscoveryStopped(String serviceType) {
            }

            @Override
            public void onStartDiscoveryFailed(String serviceType, int errorCode) {
                latch.countDown();
            }

            @Override
            public void onStopDiscoveryFailed(String serviceType, int errorCode) {
                latch.countDown();
            }
        };

        // запускаем поиск по всем типам
        for (String[] t : TYPES) {
            try {
                nsd.discoverServices(t[0], NsdManager.PROTOCOL_DNS_SD, baseListener);
                listeners.add(baseListener);
            } catch (Exception ignored) {
            }
        }

        // ждём ~3с, пока mDNS-сеть соберёт ответы
        try {
            latch.await(DISCOVER_TIMEOUT_MS, TimeUnit.MILLISECONDS);
        } catch (InterruptedException ignored) {
        }

        // останавливаем
        for (NsdManager.DiscoveryListener l : listeners) {
            try {
                nsd.stopServiceDiscovery(l);
            } catch (Exception ignored) {
            }
        }

        // Проверяем порт 5555 уже на фоновом потоке (в колбэках NSD его нельзя).
        for (Tv t : result) {
            t.port5555Open = portOpen(t.host, 5555, 350);
        }

        return result;
    }

    private void collect(NsdServiceInfo info, String type, String serviceName,
                         Map<String, Tv> byHost, Object lock, List<Tv> result) {
        // источник по типу
        String source = type;
        for (String[] t : TYPES) {
            if (type != null && type.endsWith(t[0])) {
                source = t[1];
                break;
            }
        }

        // имя: TXT fn → иначе serviceName до "._type"
        String fn = txtValue(info, "fn");
        if (fn == null || fn.isEmpty()) {
            fn = txtValue(info, "FRIENDLY_NAME");
        }
        if (fn == null || fn.isEmpty()) {
            fn = serviceName;
            for (String[] t : TYPES) {
                if (fn != null && fn.endsWith(t[0])) {
                    fn = fn.substring(0, fn.length() - t[0].length()).replaceAll("\\.$", "").trim();
                    break;
                }
            }
        }
        if (fn == null || fn.isEmpty()) {
            fn = info.getServiceName();
        }
        String model = txtValue(info, "md");
        if (model == null || model.isEmpty()) {
            model = txtValue(info, "model");
        }

        // IP из резолва (первый Inet4, не loopback)
        String host = null;
        List<InetAddress> hosts = getHosts(info);
        for (InetAddress a : hosts) {
            if (a instanceof Inet4Address) {
                String h = a.getHostAddress();
                if (h != null && !h.startsWith("127.") && !h.equals("0.0.0.0")) {
                    host = h;
                    break;
                }
            }
        }
        if (host == null && hosts.size() > 0) {
            host = hosts.get(0).getHostAddress();
        }
        if (host == null) {
            return;
        }

        synchronized (lock) {
            Tv existing = byHost.get(host);
            if (existing == null) {
                boolean adbOpen = portOpen(host, 5555, 350);
                Tv t = new Tv(host, fn, model == null ? "" : model,
                        new LinkedHashSet<String>(), adbOpen, adbOpen ? 5555 : 5555);
                byHost.put(host, t);
                result.add(t);
                existing = t;
            }
            existing.sources.add(source);
        }
    }

    private static String txtValue(NsdServiceInfo info, String key) {
        if (info == null || info.getAttributes() == null) {
            return null;
        }
        for (Map.Entry<String, byte[]> e : info.getAttributes().entrySet()) {
            if (e.getKey().equalsIgnoreCase(key) && e.getValue() != null) {
                return new String(e.getValue());
            }
        }
        return null;
    }

    @SuppressWarnings("deprecation")
    private static List<InetAddress> getHosts(NsdServiceInfo info) {
        List<InetAddress> out = new ArrayList<>();
        try {
            InetAddress h = info.getHost();
            if (h != null) {
                out.add(h);
            }
        } catch (Exception ignored) {
        }
        return out;
    }

    /** Открыт ли TCP-порт (ADB 5555) у хоста. */
    static boolean portOpen(String host, int port, int timeoutMs) {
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

    /** Дополнить список mDNS-результатов теми, у кого открыт 5555, но нет mDNS. */
    public static List<Tv> mergePortOnly(List<Tv> mdns, List<String> portOpenIps) {
        Map<String, Tv> byHost = new LinkedHashMap<>();
        for (Tv t : mdns) {
            byHost.put(t.host, t);
        }
        for (String ip : portOpenIps) {
            if (!byHost.containsKey(ip)) {
                byHost.put(ip, new Tv(ip, ip, "", new LinkedHashSet<String>(), true, 5555));
            }
        }
        List<Tv> out = new ArrayList<>(byHost.values());
        Collections.sort(out, (a, b) -> a.displayName().compareToIgnoreCase(b.displayName()));
        return out;
    }
}