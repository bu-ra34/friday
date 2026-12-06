package com.friday.app;

import android.Manifest;
import android.content.Context;
import android.content.SharedPreferences;
import android.net.Uri;
import android.os.Build;
import android.telephony.SmsManager;

import org.json.JSONObject;

import java.io.ByteArrayOutputStream;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;

/**
 * Mesgulken reddedilen hucresel aramadan sonra arayana SMS ve kisa bir SMS yazismasi (surum 1.6).
 * Kurallar (calls.py ile ayni): yalniz Turkiye cep numarasi (5xx...; kisa kod / sabit hat / gizli / harfli gonderen:
 * asla), ayni numaraya en cok 30 dakikada bir otomatik SMS; yazisma penceresi 1 saat ve en cok 5 cevap.
 * Cevaplari PC'deki FRIDAY uretir (POST /api/phone/call, event=sms; ayni guvenlik kurallari). PC'ye ulasilamazsa
 * ilk SMS yine gider (metin PC'den onceden alinmistir), cevap verilmez; sahip SMS'leri telefonunda gorur.
 */
final class SmsAgent {
    static final String K_SMS_TEXT = "sms_text", K_OWNER = "owner", K_MISSED_TEXT = "missed_text";
    static final long GAP_MS = 30L * 60 * 1000;      // ayni numaraya en cok 30 dk'da bir otomatik SMS
    static final long WINDOW_MS = 60L * 60 * 1000;   // yazisma penceresi
    static final int MAX_REPLIES = 5;

    static SharedPreferences prefs(Context c) { return CallAgent.prefs(c); }

    /** "+90 532 111 22 33" / "0532..." / "532..." -> "5321112233"; rakam disi (ör. "TURKCELL") -> "". */
    static String national(String number) {
        String raw = number == null ? "" : number.trim();
        if (raw.isEmpty() || !raw.matches("\\+?[0-9 ()\\-]+")) return "";
        String d = raw.replaceAll("[^0-9]", "");
        if (d.length() == 12 && d.startsWith("90")) return d.substring(2);
        if (d.length() == 11 && d.startsWith("0")) return d.substring(1);
        return d;
    }

    static boolean isMobile(String number) {
        String d = national(number);
        return d.length() == 10 && d.charAt(0) == '5';
    }

    static String defaultText(String owner) {
        // PC metni (calls.sms_text, sahibin adiyla) hic alinmadiysa: ad bilinmez, genel tanitim
        return "Merhaba, ben FRIDAY, telefon sahibinin asistanıyım. Kendisi şu an müsait değil. "
            + "Buraya yazabilir veya WhatsApp'tan arayabilirsiniz.";
    }

    /** PC'nin (calls.sms_text) verdigi metin; hic baglanmadiysa yerel kopya. */
    static String smsText(Context c) {
        SharedPreferences p = prefs(c);
        String t = p.getString(K_SMS_TEXT, "");
        return t.isEmpty() ? defaultText(p.getString(K_OWNER, "")) : t;
    }

    static String defaultMissedText(String owner) {
        return "Merhaba, ben FRIDAY, telefon sahibinin asistanıyım. Kendisi şu an telefona bakamadı, size en kısa sürede "
            + "dönecek. İsterseniz buraya yazabilirsiniz.";
    }

    static String missedText(Context c) {
        SharedPreferences p = prefs(c);
        String t = p.getString(K_MISSED_TEXT, "");
        return t.isEmpty() ? defaultMissedText(p.getString(K_OWNER, "")) : t;
    }

    /** Arama reddedildi: kurallara uyuyorsa SMS at, pencere ac; PC'ye (varsa) "rejected" olayi. */
    static void afterReject(Context ctx, String number, String contact) {
        afterCall(ctx, number, contact, "rejected", smsText(ctx));
    }

    /** 1.6.2: arama calip acilmadan bitti ("acmadigim aramalara mesaj at"): ayni kurallar, PC'ye "missed" olayi. */
    static void afterMissed(Context ctx, String number, String contact) {
        afterCall(ctx, number, contact, "missed", missedText(ctx));
    }

    static void afterCall(Context ctx, String number, String contact, String event, String text) {
        String status;
        String key = national(number);
        SharedPreferences p = prefs(ctx);
        long now = System.currentTimeMillis();
        if (number == null || number.trim().isEmpty()) status = "hidden";
        else if (!isMobile(number)) status = "not_mobile";
        else if (now - p.getLong("sms_last_" + key, 0) < GAP_MS) status = "throttled";
        else if (!CallAgent.granted(ctx, Manifest.permission.SEND_SMS)) status = "no_perm";
        else if (send(ctx, number, text)) {
            status = "sent";
            p.edit().putLong("sms_last_" + key, now).putLong("sms_win_" + key, now).putInt("sms_n_" + key, 0).apply();
        } else status = "failed";
        try {
            post(ctx, new JSONObject().put("event", event).put("number", number == null ? "" : number)
                .put("contact", contact == null ? "" : contact).put("sms", status), 15000);
        } catch (Exception ignored) { }  // PC kapali: kayit yalniz telefonda (SMS gecmisi)
    }

    /** Bu numarayla yazisma penceresi acik mi (1 saat, 5 cevaptan az)? */
    static boolean windowOpen(Context ctx, String number) {
        if (!isMobile(number)) return false;
        String key = national(number);
        SharedPreferences p = prefs(ctx);
        long since = p.getLong("sms_win_" + key, 0);
        return since > 0 && System.currentTimeMillis() - since < WINDOW_MS && p.getInt("sms_n_" + key, 0) < MAX_REPLIES;
    }

    static void closeWindow(Context ctx, String key) {
        prefs(ctx).edit().remove("sms_win_" + key).remove("sms_n_" + key).apply();
    }

    /** SmsReceiver (arka plan is parcacigi): gelen SMS'i PC'ye ilet, cevabi SMS olarak gonder. */
    static void onIncoming(Context ctx, String number, String body) {
        if (!windowOpen(ctx, number)) return;
        String key = national(number);
        JSONObject r;
        try {
            r = post(ctx, new JSONObject().put("event", "sms").put("number", number).put("text", body)
                .put("contact", CallAgent.lookupName(ctx, number)), 60000);
        } catch (Exception e) {
            return;  // PC'ye ulasilamadi: cevap yok, sahip SMS'i telefonunda gorur
        }
        String say = r.optString("say", "").trim();
        if (!say.isEmpty() && CallAgent.granted(ctx, Manifest.permission.SEND_SMS) && windowOpen(ctx, number)) {
            if (send(ctx, number, say)) {
                SharedPreferences p = prefs(ctx);
                p.edit().putInt("sms_n_" + key, p.getInt("sms_n_" + key, 0) + 1).apply();
            }
        }
        if (r.optBoolean("end", false)) closeWindow(ctx, key);
    }

    @SuppressWarnings("deprecation")
    static boolean send(Context ctx, String number, String text) {
        if (!isMobile(number) || text == null || text.trim().isEmpty()) return false;
        try {
            SmsManager sm = Build.VERSION.SDK_INT >= 31 ? ctx.getSystemService(SmsManager.class) : SmsManager.getDefault();
            if (sm == null) return false;
            ArrayList<String> parts = sm.divideMessage(text);
            if (parts.size() > 1) sm.sendMultipartTextMessage(number, null, parts, null, null);
            else sm.sendTextMessage(number, null, text, null, null);
            return true;
        } catch (Exception e) {
            return false;
        }
    }

    // ------------------------------------------------------------------ PC

    static JSONObject post(Context ctx, JSONObject body, int readMs) throws Exception {
        String paired = MainActivity.pairedUrl(ctx);
        String base = MainActivity.hostOf(paired);
        String token = Uri.parse(paired).getQueryParameter("t");
        if (base.isEmpty() || token == null || token.isEmpty()) throw new java.io.IOException("eşleşme yok");
        HttpURLConnection c = (HttpURLConnection) new URL(base + "/api/phone/call").openConnection();
        try {
            byte[] b = body.toString().getBytes(StandardCharsets.UTF_8);
            c.setRequestMethod("POST");
            c.setConnectTimeout(5000);
            c.setReadTimeout(readMs);
            c.setUseCaches(false);
            c.setDoOutput(true);
            c.setRequestProperty("Content-Type", "application/json; charset=utf-8");
            c.setRequestProperty("X-Friday-Token", token);
            c.setRequestProperty("Origin", base);
            c.setFixedLengthStreamingMode(b.length);
            try (OutputStream o = c.getOutputStream()) { o.write(b); }
            if (c.getResponseCode() != 200) throw new java.io.IOException("HTTP " + c.getResponseCode());
            try (InputStream in = c.getInputStream()) {
                ByteArrayOutputStream out = new ByteArrayOutputStream();
                byte[] buf = new byte[4096];
                for (int n; (n = in.read(buf)) > 0; ) out.write(buf, 0, n);
                return new JSONObject(out.toString("UTF-8"));
            }
        } finally {
            c.disconnect();
        }
    }
}
