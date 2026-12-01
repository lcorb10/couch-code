package com.couchcode.tv;

import android.content.Context;
import android.content.SharedPreferences;
import java.io.ByteArrayOutputStream;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import org.json.JSONObject;

/** Cliente HTTP minimo del hub del PC (sin dependencias). El token se guarda en preferencias privadas. */
final class Hub {
    private Hub() {}
    /** URL del hub generada por build.sh a partir de HUB_HOST (ver hub.env.example). */
    static final String DEFAULT_URL = Config.HUB_URL;

    static SharedPreferences prefs(Context c) {
        return c.getApplicationContext().getSharedPreferences("hub", Context.MODE_PRIVATE);
    }
    static String url(Context c) {
        String u = prefs(c).getString("url", DEFAULT_URL);
        // Migracion: si el hub ya usa TLS, nunca volver a HTTP plano.
        if (DEFAULT_URL.startsWith("https://") && u.startsWith("http://")) {
            u = "https://" + u.substring("http://".length());
            prefs(c).edit().putString("url", u).apply();
        }
        return u;
    }

    // ---- Token cifrado con una clave AES-GCM del Android Keystore (no extraible) ----
    private static final String KEY_ALIAS = "couchcode_token_key";

    private static javax.crypto.SecretKey key() throws Exception {
        java.security.KeyStore ks = java.security.KeyStore.getInstance("AndroidKeyStore");
        ks.load(null);
        if (ks.containsAlias(KEY_ALIAS)) return ((java.security.KeyStore.SecretKeyEntry) ks.getEntry(KEY_ALIAS, null)).getSecretKey();
        javax.crypto.KeyGenerator kg = javax.crypto.KeyGenerator.getInstance(
                android.security.keystore.KeyProperties.KEY_ALGORITHM_AES, "AndroidKeyStore");
        kg.init(new android.security.keystore.KeyGenParameterSpec.Builder(KEY_ALIAS,
                android.security.keystore.KeyProperties.PURPOSE_ENCRYPT | android.security.keystore.KeyProperties.PURPOSE_DECRYPT)
                .setBlockModes(android.security.keystore.KeyProperties.BLOCK_MODE_GCM)
                .setEncryptionPaddings(android.security.keystore.KeyProperties.ENCRYPTION_PADDING_NONE)
                .setKeySize(256).build());
        return kg.generateKey();
    }

    static void saveToken(Context c, String token) {
        try {
            javax.crypto.Cipher ci = javax.crypto.Cipher.getInstance("AES/GCM/NoPadding");
            ci.init(javax.crypto.Cipher.ENCRYPT_MODE, key());
            byte[] ct = ci.doFinal(token.getBytes(StandardCharsets.UTF_8));
            prefs(c).edit()
                    .putString("token_iv", android.util.Base64.encodeToString(ci.getIV(), android.util.Base64.NO_WRAP))
                    .putString("token_ct", android.util.Base64.encodeToString(ct, android.util.Base64.NO_WRAP))
                    .remove("token").apply();
        } catch (Throwable t) {
            Log2.e("No se pudo cifrar el token", t);
            throw new RuntimeException(t);
        }
    }

    static String token(Context c) {
        SharedPreferences p = prefs(c);
        String legacy = p.getString("token", null);
        if (legacy != null) { saveToken(c, legacy); return legacy; }   // migra el token antiguo en claro
        String iv = p.getString("token_iv", null), ct = p.getString("token_ct", null);
        if (iv == null || ct == null) return null;
        try {
            javax.crypto.Cipher ci = javax.crypto.Cipher.getInstance("AES/GCM/NoPadding");
            ci.init(javax.crypto.Cipher.DECRYPT_MODE, key(),
                    new javax.crypto.spec.GCMParameterSpec(128, android.util.Base64.decode(iv, android.util.Base64.NO_WRAP)));
            return new String(ci.doFinal(android.util.Base64.decode(ct, android.util.Base64.NO_WRAP)), StandardCharsets.UTF_8);
        } catch (Throwable t) {
            Log2.e("No se pudo descifrar el token", t);
            return null;
        }
    }

    static final class Resp {
        final int code; final String body;
        Resp(int code, String body) { this.code = code; this.body = body; }
        JSONObject json() throws Exception { return new JSONObject(body); }
    }

    /** Descarga un archivo del hub (con token) a 'out', en streaming y con un tope de tamano. */
    static long download(Context c, String path, java.io.File out, long maxBytes) throws Exception {
        HttpURLConnection h = (HttpURLConnection) new URL(url(c) + path).openConnection();
        h.setConnectTimeout(4000);
        h.setReadTimeout(20000);
        String t = token(c);
        if (t == null) throw new IllegalStateException("sin emparejar");
        h.setRequestProperty("Authorization", "Bearer " + t);
        int code = h.getResponseCode();
        if (code != 200) { h.disconnect(); throw new RuntimeException("http " + code); }
        long total = 0;
        try (InputStream in = h.getInputStream(); java.io.FileOutputStream fo = new java.io.FileOutputStream(out)) {
            byte[] buf = new byte[64 * 1024]; int n;
            while ((n = in.read(buf)) > 0) {
                total += n;
                if (total > maxBytes) throw new RuntimeException("archivo demasiado grande");
                fo.write(buf, 0, n);
            }
        } finally { h.disconnect(); }
        return total;
    }

    static Resp call(Context c, String method, String path, String jsonBody, boolean auth) throws Exception {
        HttpURLConnection h = (HttpURLConnection) new URL(url(c) + path).openConnection();
        h.setConnectTimeout(3000);
        h.setReadTimeout(5000);
        h.setRequestMethod(method);
        h.setRequestProperty("Accept", "application/json");
        if (auth) {
            String t = token(c);
            if (t == null) throw new IllegalStateException("sin emparejar");
            h.setRequestProperty("Authorization", "Bearer " + t);
        }
        if (jsonBody != null) {
            h.setDoOutput(true);
            h.setRequestProperty("Content-Type", "application/json");
            byte[] b = jsonBody.getBytes(StandardCharsets.UTF_8);
            try (OutputStream o = h.getOutputStream()) { o.write(b); }
        }
        int code = h.getResponseCode();
        InputStream in = code >= 400 ? h.getErrorStream() : h.getInputStream();
        String body = "";
        if (in != null) {
            ByteArrayOutputStream bo = new ByteArrayOutputStream();
            byte[] buf = new byte[4096]; int n; int total = 0;
            while ((n = in.read(buf)) > 0 && total < 512 * 1024) { bo.write(buf, 0, n); total += n; }
            in.close();
            body = bo.toString("UTF-8");
        }
        h.disconnect();
        return new Resp(code, body);
    }

    static String pair(Context c, String code, String hubUrl) {
        try {
            if (hubUrl != null) prefs(c).edit().putString("url", hubUrl).apply();
            JSONObject req = new JSONObject().put("code", code).put("device_name", "Android TV").put("kind", "tv");
            Resp r = call(c, "POST", "/v1/pair", req.toString(), false);
            if (r.code != 200) return "EMPAREJAMIENTO FALLIDO http=" + r.code + " " + r.body;
            JSONObject j = r.json();
            saveToken(c, j.getString("token"));
            prefs(c).edit().putString("device_id", j.optString("device_id")).apply();
            return "EMPAREJADO device_id=" + j.optString("device_id");
        } catch (Throwable t) {
            return "EMPAREJAMIENTO ERROR " + t;
        }
    }

    static void markSeen(Context c, String id) { postQuiet(c, "/v1/requests/" + id + "/seen", null); }
    static void postpone(Context c, String id, int minutes) {
        postQuiet(c, "/v1/requests/" + id + "/postpone", "{\"minutes\":" + minutes + "}");
    }
    private static void postQuiet(Context c, String path, String body) {
        new Thread(() -> {
            try { Resp r = call(c, "POST", path, body, true); Log2.i("POST " + path + " -> " + r.code); }
            catch (Throwable t) { Log2.e("POST " + path, t); }
        }).start();
    }
}
