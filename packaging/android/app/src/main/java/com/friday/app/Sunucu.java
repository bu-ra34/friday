package com.friday.app;

import android.content.Context;
import android.content.SharedPreferences;
import android.net.Uri;
import android.os.Build;
import android.webkit.CookieManager;

import org.json.JSONObject;

import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.nio.charset.StandardCharsets;

/**
 * Hep acik sunucudaki FRIDAY (sunucu.py): bilgisayar kapaliyken telefon buna baglanir, Tailscale gerekmez.
 * Eslesme: sunucuda "friday-sunucu esle" ile uretilen tek kullanimlik baglanti (https://.../?t=anahtar#kod=12345678).
 * Uygulama kodu bir kez kullanir; sunucu bu telefona ozel bir cerez verir. Sonraki her istek anahtar + cerez ister,
 * telefon sunucudan silinirse (friday-sunucu sil) 403 alir.
 * Bilgisayar eslesmesi (MainActivity "url") hic degismez; ikisi yan yana durur.
 */
final class Sunucu {
    static final String K_URL = "srv_url", K_COOKIE = "srv_cookie", K_MODE = "srv_mode";
    static final String AUTO = "auto", PC = "pc", SRV = "srv";  // hangi FRIDAY: once bilgisayar / hep bilgisayar / hep sunucu
    static final String COOKIE = "__Host-friday";

    private static SharedPreferences prefs(Context c) { return c.getSharedPreferences("friday", Context.MODE_PRIVATE); }

    static String url(Context c) { return prefs(c).getString(K_URL, ""); }
    static boolean paired(Context c) { return !url(c).isEmpty() && !cookie(c).isEmpty(); }
    static String base(Context c) { return MainActivity.hostOf(url(c)); }
    static String token(Context c) { return tokenOf(url(c)); }
    static String cookie(Context c) { return prefs(c).getString(K_COOKIE, ""); }
    static String mode(Context c) { return prefs(c).getString(K_MODE, AUTO); }
    static void setMode(Context c, String m) { prefs(c).edit().putString(K_MODE, m).apply(); }

    static String tokenOf(String url) {
        try { String t = Uri.parse(url).getQueryParameter("t"); return t == null ? "" : t; }
        catch (Exception e) { return ""; }
    }

    /** "https://.../?t=...#kod=12345678" -> kod; sunucu baglantisi degilse "". */
    static String codeOf(String url) {
        String f = Uri.parse(url).getFragment();
        return f != null && f.matches("kod=\\d{8}") ? f.substring(4) : "";
    }

    /** Kodu kullanip bu telefonu sunucuya ekler (ag; arka plan is parcaciginda). null = tamam, metin = hata. */
    static String pair(Context c, String link) {
        String base = MainActivity.hostOf(link), token = tokenOf(link), code = codeOf(link);
        if (!base.startsWith("https://")) return "Sunucu bağlantısı https ile başlamalı.";
        try {
            HttpURLConnection h = open("POST", base + "/api/cihaz", token, null, 20000, 20000);
            try {
                h.setRequestProperty("User-Agent", "FRIDAY uygulamasi (" + ascii(Build.MANUFACTURER + " " + Build.MODEL) + ")");
                write(h, new JSONObject().put("kod", code).toString(), base);
                int s = h.getResponseCode();
                if (s == 403) return "Kod yanlış ya da süresi doldu (10 dakika geçerli, tek kullanımlık). Sunucuda yeni kod üretin.";
                if (s != 200) return "Sunucu bu bağlantıyı tanımadı (HTTP " + s + ").";
                String ck = "";
                for (String v : h.getHeaderFields().getOrDefault("Set-Cookie", java.util.Collections.emptyList()))
                    if (v.startsWith(COOKIE + "=")) ck = v;
                if (ck.isEmpty()) return "Sunucu cihaz kaydı vermedi.";
                prefs(c).edit().putString(K_URL, base + "/?t=" + Uri.encode(token)).putString(K_COOKIE, ck.split(";", 2)[0]).apply();
                CookieManager.getInstance().setCookie(base, ck);  // uygulamanin sayfasi (WebView) da girisli olsun
                CookieManager.getInstance().flush();
                return null;
            } finally { h.disconnect(); }
        } catch (Exception e) {
            return "Sunucuya ulaşılamadı: " + e.getMessage();
        }
    }

    static void forget(Context c) {
        String base = base(c);
        prefs(c).edit().remove(K_URL).remove(K_COOKIE).remove(K_MODE).apply();
        if (!base.isEmpty()) CookieManager.getInstance().setCookie(base, COOKIE + "=; Path=/; Max-Age=0; Secure");
    }

    /** WebView cerezleri silinmis olabilir ("Yeniden eslestir"): sayfa acilmadan geri koy. */
    static void restoreCookie(Context c) {
        if (paired(c)) CookieManager.getInstance().setCookie(base(c), cookie(c) + "; Path=/; Max-Age=15552000; Secure; HttpOnly; SameSite=Lax");
    }

    /** Bilgisayardaki FRIDAY su an cevap veriyor mu (kisa yoklama; ag, arka plan is parcaciginda). */
    static boolean pcUp(Context c) {
        String pc = MainActivity.pairedUrl(c);
        if (pc.isEmpty()) return false;
        if (!LinkService.netKind(c, pc).equals("pc_off")) return false;  // Tailscale yok / kapali: bosuna bekleme
        try {
            HttpURLConnection h = open("HEAD", MainActivity.hostOf(pc) + "/", null, null, 2500, 2500);
            try { return h.getResponseCode() == 200; } finally { h.disconnect(); }
        } catch (Exception e) { return false; }
    }

    /** Simdi hangi FRIDAY kullanilmali? Donus: sunucu mu (ag, arka plan is parcaciginda). */
    static boolean useServer(Context c) {
        if (!paired(c)) return false;
        if (MainActivity.pairedUrl(c).isEmpty()) return true;
        String m = mode(c);
        return m.equals(SRV) || !m.equals(PC) && !pcUp(c);
    }

    // ------------------------------------------------------------------ HTTP

    /** Dinleyen (uzun yoklama) baglantiyi disaridan kesebilmek icin acilan baglanti verilir. */
    interface Holder { void set(HttpURLConnection h); }

    static String http(String method, String url, String body, String token, String cookie, int connectMs, int readMs, Holder hold)
            throws Exception {
        HttpURLConnection h = open(method, url, token, cookie, connectMs, readMs);
        if (hold != null) hold.set(h);
        try {
            if (body != null) write(h, body, MainActivity.hostOf(url));
            int code = h.getResponseCode();
            if (code != 200) throw new LinkService.HttpError(code);
            try (InputStream in = h.getInputStream()) {
                ByteArrayOutputStream out = new ByteArrayOutputStream();
                byte[] buf = new byte[8192];
                for (int n; (n = in.read(buf)) > 0; ) {
                    out.write(buf, 0, n);
                    if (out.size() > 256 * 1024) throw new IOException("yanıt çok büyük");
                }
                return out.toString("UTF-8");
            }
        } finally {
            if (hold != null) hold.set(null);
            h.disconnect();
        }
    }

    private static HttpURLConnection open(String method, String url, String token, String cookie, int connectMs, int readMs)
            throws IOException {
        HttpURLConnection h = (HttpURLConnection) new URL(url).openConnection();
        h.setRequestMethod(method);
        h.setConnectTimeout(connectMs);
        h.setReadTimeout(readMs);
        h.setUseCaches(false);
        h.setInstanceFollowRedirects(false);
        h.setRequestProperty("Connection", "close");  // ag degisince eski aga bagli havuzdaki soket kullanilmasin
        if (token != null) h.setRequestProperty("X-Friday-Token", token);
        if (cookie != null && !cookie.isEmpty()) h.setRequestProperty("Cookie", cookie);
        return h;
    }

    private static void write(HttpURLConnection h, String body, String origin) throws IOException {
        byte[] b = body.getBytes(StandardCharsets.UTF_8);
        h.setDoOutput(true);
        h.setRequestProperty("Content-Type", "application/json; charset=utf-8");
        h.setRequestProperty("Origin", origin);
        h.setFixedLengthStreamingMode(b.length);
        try (OutputStream o = h.getOutputStream()) { o.write(b); }
    }

    private static String ascii(String s) { return s.replaceAll("[^\\x20-\\x7e]", ""); }
}
