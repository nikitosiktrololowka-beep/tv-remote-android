package ru.tvcontrol.app;

import android.content.Context;
import android.content.SharedPreferences;
import android.util.Base64;

import java.io.ByteArrayOutputStream;
import java.security.KeyFactory;
import java.security.KeyPair;
import java.security.KeyPairGenerator;
import java.security.PrivateKey;
import java.security.interfaces.RSAPublicKey;
import java.security.spec.PKCS8EncodedKeySpec;
import java.util.Arrays;

/**
 * Хранит RSA-ключ клиента ADB (аналог adbkey / adbkey.pub).
 * Ключ генерируется один раз и сохраняется в SharedPreferences.
 * Нужен для авторизации на ТВ: при первом подключении на экране ТВ
 * появится диалог «Разрешить отладку» — после подтверждения ключ запоминается.
 */
public final class AdbAuth {

    private static final String PREFS = "tvcontrol";
    private static final String KEY_PRIV = "adb_priv";
    private static final String KEY_PUB_BLOB = "adb_pub_blob";

    private PrivateKey privateKey;
    private String publicKeyPayload;

    private AdbAuth() {
    }

    /** Загрузить ключ или создать новый при первом запуске. */
    public static AdbAuth loadOrCreate(Context ctx) {
        AdbAuth a = new AdbAuth();
        SharedPreferences sp = ctx.getSharedPreferences(PREFS, Context.MODE_PRIVATE);
        String privB64 = sp.getString(KEY_PRIV, null);
        String pubB64 = sp.getString(KEY_PUB_BLOB, null);
        if (privB64 != null && pubB64 != null) {
            try {
                byte[] priv = Base64.decode(privB64, Base64.DEFAULT);
                KeyFactory kf = KeyFactory.getInstance("RSA");
                a.privateKey = kf.generatePrivate(new PKCS8EncodedKeySpec(priv));
                a.publicKeyPayload = pubB64 + " adbkey@tv-control";
                return a;
            } catch (Exception ignored) {
                // повреждённый ключ — пересоздаём
            }
        }
        try {
            KeyPairGenerator kpg = KeyPairGenerator.getInstance("RSA");
            kpg.initialize(2048);
            KeyPair kp = kpg.generateKeyPair();
            a.privateKey = kp.getPrivate();
            byte[] blob = sshBlob(kp);
            String b64 = Base64.encodeToString(blob, Base64.NO_WRAP);
            a.publicKeyPayload = b64 + " adbkey@tv-control";
            sp.edit()
                    .putString(KEY_PRIV, Base64.encodeToString(kp.getPrivate().getEncoded(), Base64.NO_WRAP))
                    .putString(KEY_PUB_BLOB, b64)
                    .apply();
            return a;
        } catch (Exception e) {
            return a;
        }
    }

    public PrivateKey privateKey() {
        return privateKey;
    }

    /** Полезная нагрузка для AUTH: base64(ssh-rsa blob) + user@host. */
    public String publicKeyPayload() {
        return publicKeyPayload;
    }

    // ------------------------------------------------------------------
    // SSH-формат публичного ключа (как в adbkey.pub)
    // ------------------------------------------------------------------

    private static byte[] sshBlob(KeyPair kp) throws Exception {
        RSAPublicKey pub = (RSAPublicKey) kp.getPublic();
        byte[] name = "ssh-rsa".getBytes("US-ASCII");
        byte[] e = mpint(pub.getPublicExponent().toByteArray());
        byte[] n = mpint(pub.getModulus().toByteArray());
        ByteArrayOutputStream out = new ByteArrayOutputStream();
        writeString(out, name);
        writeString(out, e);
        writeString(out, n);
        return out.toByteArray();
    }

    private static byte[] mpint(byte[] raw) {
        int start = 0;
        while (start < raw.length - 1 && raw[start] == 0 && (raw[start + 1] & 0x80) == 0) {
            start++;
        }
        byte[] trimmed = Arrays.copyOfRange(raw, start, raw.length);
        if ((trimmed[0] & 0x80) != 0) {
            byte[] out = new byte[trimmed.length + 1];
            out[0] = 0;
            System.arraycopy(trimmed, 0, out, 1, trimmed.length);
            return out;
        }
        return trimmed;
    }

    private static void writeString(ByteArrayOutputStream out, byte[] data) throws Exception {
        int l = data.length;
        out.write((l >>> 24) & 0xff);
        out.write((l >>> 16) & 0xff);
        out.write((l >>> 8) & 0xff);
        out.write(l & 0xff);
        out.write(data);
    }
}