package ru.tvcontrol.app;

import android.annotation.SuppressLint;
import android.app.Activity;
import android.os.Build;
import android.os.Bundle;
import android.view.KeyEvent;
import android.view.View;
import android.view.Window;
import android.view.WindowManager;
import android.webkit.JavascriptInterface;
import android.webkit.WebResourceRequest;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;

/**
 * TV Remote — автономный пульт Android TV + M5StickC Plus2 (ESP32).
 * Никакого сервера на ПК не нужно: интерфейс лежит в assets (index.html),
 * команды уходят напрямую на ТВ по протоколу ADB (порт 5555) через AdbService,
 * либо на ESP32-пульт по Bluetooth (BtService).
 *
 * Сборка: только системный WebView, без AndroidX — чистые build-tools.
 */
public class MainActivity extends Activity {

    private WebView webView;
    private AdbService adb;
    private BtService bt;

    @SuppressLint("SetJavaScriptEnabled")
    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);

        // Полный экран: убираем тёмную верхнюю полосу (status bar) и нижнюю.
        requestWindowFeature(Window.FEATURE_NO_TITLE);
        getWindow().setFlags(WindowManager.LayoutParams.FLAG_FULLSCREEN,
                WindowManager.LayoutParams.FLAG_FULLSCREEN);
        if (Build.VERSION.SDK_INT >= 19) {
            getWindow().getDecorView().setSystemUiVisibility(
                    View.SYSTEM_UI_FLAG_IMMERSIVE_STICKY
                            | View.SYSTEM_UI_FLAG_FULLSCREEN
                            | View.SYSTEM_UI_FLAG_HIDE_NAVIGATION);
        }

        adb = new AdbService(this);
        bt = new BtService(this);

        webView = new WebView(this);
        WebSettings settings = webView.getSettings();
        settings.setJavaScriptEnabled(true);
        settings.setDomStorageEnabled(true);
        settings.setLoadWithOverviewMode(true);
        settings.setUseWideViewPort(true);

        // assets/index.html — локальный интерфейс, без интернета.
        webView.setWebViewClient(new WebViewClient() {
            @Override
            public boolean shouldOverrideUrlLoading(WebView view, WebResourceRequest request) {
                return false;
            }
        });

        webView.addJavascriptInterface(new Bridge(), "TVAndroid");

        setContentView(webView);
        webView.loadUrl("file:///android_asset/index.html");
    }

    /** Мост: JS вызывает TVAndroid.command(action, value, callbackId). */
    private class Bridge {
        @JavascriptInterface
        public void command(final String action, final String value, final String callbackId) {
            final CallbackHolder cb = new CallbackHolder(callbackId);

            switch (action == null ? "" : action) {
                case "discover":
                    adb.jsDiscover(false, cb);
                    break;
                case "scan":
                    adb.jsDiscover(true, cb);
                    break;
                case "add":
                    adb.jsAddDevice(value, cb);
                    break;
                case "select":
                    adb.jsSelect(value, cb);
                    break;
                // --- ESP32 / M5StickC по Bluetooth ---
                case "bt_scan":
                    bt.scan((ok, msg, payload) -> cb.onResult(ok, msg, payload));
                    break;
                case "bt_connect":
                    bt.connect(value, (ok, msg, payload) -> cb.onResult(ok, msg, payload));
                    break;
                case "bt_status":
                    bt.status((ok, msg, payload) -> cb.onResult(ok, msg, payload));
                    break;
                case "bt_disconnect":
                    bt.disconnect();
                    cb.onResult(true, "ESP32 отключен", null);
                    break;
                default:
                    // Если подключён ESP32-пульт — шлём команду через Bluetooth.
                    if (bt.isConnected()) {
                        bt.sendAction(action, value, (ok, msg, payload) -> cb.onResult(ok, msg, payload));
                    } else {
                        adb.jsCommand(action, value, cb);
                    }
                    break;
            }
        }
    }

    /** Обёртка callback'а: результат уходит в JS через window.onTvResult. */
    private class CallbackHolder implements AdbService.Callback {
        private final String id;
        private boolean used = false;

        CallbackHolder(String id) {
            this.id = id == null ? "" : id;
        }

        @Override
        public void onResult(final boolean ok, final String message, final String payload) {
            if (used) {
                return;
            }
            used = true;
            final String msg = message == null ? "" : message;
            final String pl = payload == null ? "" : payload;
            runOnUiThread(() -> {
                String js = "window.onTvResult("
                        + AdbService.jsonStr(id) + ","
                        + (ok ? "true" : "false") + ","
                        + AdbService.jsonStr(msg) + ","
                        + AdbService.jsonStr(pl) + ");";
                webView.evaluateJavascript(js, null);
            });
        }
    }

    @Override
    public boolean onKeyDown(int keyCode, KeyEvent event) {
        if (keyCode == KeyEvent.KEYCODE_BACK && webView != null && webView.canGoBack()) {
            webView.goBack();
            return true;
        }
        return super.onKeyDown(keyCode, event);
    }

    @Override
    protected void onDestroy() {
        if (webView != null) {
            webView.destroy();
        }
        super.onDestroy();
    }
}