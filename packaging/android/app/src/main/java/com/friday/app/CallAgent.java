package com.friday.app;

import android.Manifest;
import android.app.NotificationManager;
import android.content.Context;
import android.content.SharedPreferences;
import android.content.pm.PackageManager;
import android.database.Cursor;
import android.net.Uri;
import android.os.Build;
import android.provider.ContactsContract;
import android.telecom.TelecomManager;

import java.util.ArrayList;
import java.util.List;
import java.util.Locale;
import java.util.concurrent.atomic.AtomicBoolean;

/**
 * Hucresel aramalar (surum 1.6): mesgulken (elle ya da Rahatsiz Etme) calan arama birkac caldiktan sonra REDDEDILIR
 * (TelecomManager.endCall) ve arayana SMS gider (SmsAgent). Root'suz Android, uygulamanin sesini hatta (uplink)
 * vermez; bu yuzden FRIDAY hucresel aramada KONUSMAZ (1.5.1'deki cevapla-konus yolu kaldirildi, bkz. backups/).
 * Sahibin kendi konusacagi aramayi baslatabilir (dialCommand, 1.7). FRIDAY'in konustugu sesli aramalar bilgisayardaki WhatsApp Desktop'tan yapilir (wacall.py).
 */
final class CallAgent {
    static final String K_BUSY = "busy", K_DND = "busy_dnd", K_DELAY = "busy_delay";
    /** 1.6.1 "Aramalari FRIDAY cevaplasin" anahtari: K_BUSY = elle acik, K_DND = "Rahatsiz Etme acikken otomatik",
     *  K_HOLD = anahtar kapatildi (bu Rahatsiz Etme suresince de cevaplama; Rahatsiz Etme kapaninca kalkar).
     *  K_DIRTY/K_SEQ: telefonda degisti, PC'ye bildirilecek (LinkService yoklamasi, iki yonlu esitleme). */
    static final String K_HOLD = "busy_hold", K_DIRTY = "busy_dirty", K_SEQ = "busy_seq", K_REV = "busy_rev";
    /** 1.6.2 "Acmadigim aramalara mesaj at" (PC'den gelir) ve calan aramanin izi (yayinlar ayri sureclere dusebilir). */
    static final String K_MISSED = "missed_sms", K_RING_TS = "ring_ts", K_RING_NUM = "ring_num", K_RING_BUSY = "ring_busy";
    static final long RING_MAX_MS = 10L * 60 * 1000;  // bundan uzun "calma" bayat iz sayilir
    static final String REASON_ON = "Açık", REASON_DND = "Rahatsız Etme nedeniyle açık", REASON_OFF = "Kapalı";
    static final int DEFAULT_DELAY_SEC = 6;   // ~2 calis
    static final AtomicBoolean PENDING = new AtomicBoolean(false);
    static final String CALL_MOVED = "Sesli aramalar artık bilgisayardaki WhatsApp Desktop'tan yapılıyor "
        + "(Android, uygulamanın sesini hücresel hatta vermiyor). FRIDAY'e bilgisayardan 'X'i ara' deyin.";

    // ------------------------------------------------------------------ Mesgul modu (elle + Rahatsiz Etme)

    /** Mesgul mu? Elle acik YA DA (ayar acik ve Rahatsiz Etme acik: filtre ALL/UNKNOWN degil). */
    static boolean busyActive(boolean manual, boolean followDnd, int filter) {
        return manual || (followDnd && filter != NotificationManager.INTERRUPTION_FILTER_ALL
            && filter != NotificationManager.INTERRUPTION_FILTER_UNKNOWN);
    }

    static SharedPreferences prefs(Context c) { return c.getSharedPreferences("friday", Context.MODE_PRIVATE); }

    static int dndFilter(Context c) {
        if (Build.VERSION.SDK_INT < 23) return NotificationManager.INTERRUPTION_FILTER_ALL;
        NotificationManager nm = (NotificationManager) c.getSystemService(Context.NOTIFICATION_SERVICE);
        return nm == null ? NotificationManager.INTERRUPTION_FILTER_ALL : nm.getCurrentInterruptionFilter();
    }

    static boolean dndOn(Context c) {
        int f = dndFilter(c);
        return f != NotificationManager.INTERRUPTION_FILTER_ALL && f != NotificationManager.INTERRUPTION_FILTER_UNKNOWN;
    }

    /** Anahtar su an acik mi (elle ya da Rahatsiz Etme nedeniyle)? KAPATILDIYSA (K_HOLD) Rahatsiz Etme'de de kapali. */
    static boolean busyNow(Context c) {
        SharedPreferences p = prefs(c);
        if (p.getBoolean(K_HOLD, false) && !dndOn(c)) p.edit().putBoolean(K_HOLD, false).apply();  // Rahatsiz Etme bitti
        return busyActive(p.getBoolean(K_BUSY, false), p.getBoolean(K_DND, true) && !p.getBoolean(K_HOLD, false),
            dndFilter(c));
    }

    /** "Acik" | "Rahatsiz Etme nedeniyle acik" | "Kapali". */
    static String reason(Context c) {
        if (prefs(c).getBoolean(K_BUSY, false)) return REASON_ON;
        return busyNow(c) ? REASON_DND : REASON_OFF;
    }

    /** Ana anahtar (uygulama ekrani, bildirim dugmesi, sesli komut). KAPALI: Rahatsiz Etme acik olsa bile cevaplanmaz. */
    static void setAnswer(Context c, boolean on) {
        SharedPreferences p = prefs(c);
        p.edit().putBoolean(K_BUSY, on).putBoolean(K_HOLD, !on && p.getBoolean(K_DND, true)).apply();
        changed(c);
    }

    /** Ikincil secenek: "Rahatsiz Etme acikken otomatik". */
    static void setDndAuto(Context c, boolean on) {
        prefs(c).edit().putBoolean(K_DND, on).putBoolean(K_HOLD, false).apply();
        changed(c);
    }

    /** Telefonda degisti: PC'ye bildirilmek uzere isaretle ve bekleyen yoklamayi hemen yenile. */
    static void changed(Context c) {
        SharedPreferences p = prefs(c);
        p.edit().putBoolean(K_DIRTY, true).putInt(K_SEQ, p.getInt(K_SEQ, 0) + 1).apply();
        LinkService.refresh(c);
    }

    /** Yoklama sorgusuna eklenecek durum: "&ans=1&dnda=1&hold=0&dnd=0&dirty=1&seq=7". */
    static String syncQuery(Context c) {
        SharedPreferences p = prefs(c);
        busyNow(c);  // Rahatsiz Etme bittiyse K_HOLD'u kaldirir
        return "&ans=" + (p.getBoolean(K_BUSY, false) ? 1 : 0) + "&dnda=" + (p.getBoolean(K_DND, true) ? 1 : 0)
            + "&hold=" + (p.getBoolean(K_HOLD, false) ? 1 : 0) + "&dnd=" + (dndOn(c) ? 1 : 0)
            + "&dirty=" + (p.getBoolean(K_DIRTY, false) ? 1 : 0) + "&seq=" + p.getInt(K_SEQ, 0);
    }

    /** PC'nin yoklama cevabindaki "answer": gonderdigimiz degisiklik onaylandiysa (ack == seq) temizle; telefonda
     *  bekleyen (onaylanmamis) degisiklik yoksa PC'nin degerlerini benimse. Degistiyse true. */
    static boolean adopt(Context c, org.json.JSONObject a, int sentSeq) {
        if (a == null) return false;
        SharedPreferences p = prefs(c);
        SharedPreferences.Editor e = p.edit();
        boolean dirty = p.getBoolean(K_DIRTY, false);
        if (dirty && a.has("ack") && String.valueOf(sentSeq).equals(a.optString("ack"))
            && p.getInt(K_SEQ, 0) == sentSeq) {
            e.putBoolean(K_DIRTY, false);
            dirty = false;
        }
        boolean was = busyNow(c);
        if (!dirty) {
            e.putBoolean(K_BUSY, a.optBoolean("answer", p.getBoolean(K_BUSY, false)))
                .putBoolean(K_DND, a.optBoolean("dnd_auto", p.getBoolean(K_DND, true)))
                .putBoolean(K_HOLD, a.optBoolean("hold", false) && dndOn(c))
                .putInt(K_REV, a.optInt("rev", 0));
        }
        if (a.has("missed")) e.putBoolean(K_MISSED, a.optBoolean("missed", false));  // yalniz PC degistirir
        e.apply();
        return was != busyNow(c);
    }

    static String busyStatus(Context c) {
        SharedPreferences p = prefs(c);
        boolean dnd = dndFilter(c) != NotificationManager.INTERRUPTION_FILTER_ALL;
        return "Aramaları FRIDAY cevaplasın: " + reason(c) + ". Meşgul modu " + (p.getBoolean(K_BUSY, false) ? "AÇIK" : "kapalı")
            + "; Rahatsız Etme " + (dnd ? "açık" : "kapalı") + " (Rahatsız Etme'de de FRIDAY devralsın: "
            + (p.getBoolean(K_DND, true) ? "evet" : "hayır") + "). Şu an hücresel aramaları "
            + (busyNow(c) ? "FRIDAY " + p.getInt(K_DELAY, DEFAULT_DELAY_SEC) + " sn sonra reddeder ve arayana SMS atar."
                          : "sen cevaplarsın.")
            + " Açmadığın aramalara SMS: " + (p.getBoolean(K_MISSED, false) ? "AÇIK" : "kapalı") + "."
            + missingPerms(c);
    }

    /** "on" | "off" | "status" | "on|8" (8 sn sonra reddet) | "dnd on" / "dnd off". */
    static String busyCommand(Context c, String arg) {
        String a = arg == null ? "" : arg.trim().toLowerCase(Locale.ROOT);
        SharedPreferences.Editor e = prefs(c).edit();
        String[] parts = a.split("\\|");
        String cmd = parts[0].trim();
        if (parts.length > 1) {
            try { e.putInt(K_DELAY, Math.max(0, Math.min(30, Integer.parseInt(parts[1].trim())))); }
            catch (NumberFormatException ignored) { }
        }
        e.apply();
        if (cmd.startsWith("missed")) prefs(c).edit().putBoolean(K_MISSED, !cmd.endsWith("off") && !cmd.endsWith("kapat")).apply();
        else if (cmd.startsWith("dnd")) setDndAuto(c, !cmd.endsWith("off") && !cmd.endsWith("kapat"));
        else if (cmd.equals("on") || cmd.equals("aç") || cmd.equals("ac") || cmd.equals("true") || cmd.equals("1"))
            setAnswer(c, true);
        else if (cmd.equals("off") || cmd.equals("kapat") || cmd.equals("false") || cmd.equals("0"))
            setAnswer(c, false);
        return busyStatus(c);
    }

    static String missingPerms(Context c) {
        List<String> miss = new ArrayList<>();
        if (!granted(c, Manifest.permission.READ_PHONE_STATE)) miss.add("telefon durumu");
        if (!granted(c, Manifest.permission.READ_CALL_LOG)) miss.add("arama kaydı (arayan numara)");
        if (Build.VERSION.SDK_INT >= 26 && !granted(c, Manifest.permission.ANSWER_PHONE_CALLS)) miss.add("aramaları yönetme");
        if (!granted(c, Manifest.permission.SEND_SMS)) miss.add("SMS gönderme");
        if (!granted(c, Manifest.permission.RECEIVE_SMS)) miss.add("SMS alma");
        String s = miss.isEmpty() ? "" : " Eksik izin: " + String.join(", ", miss)
            + " (telefonda FRIDAY'i açın, uzun basın > Arama ve SMS izinleri).";
        if (Build.VERSION.SDK_INT < 28) s += " Not: Android 9'dan eski telefonlarda arama reddedilemez.";
        return s;
    }

    static boolean granted(Context c, String perm) {
        return c.checkSelfPermission(perm) == PackageManager.PERMISSION_GRANTED;
    }

    // ------------------------------------------------------------------ Gelen arama: mesgulse reddet + SMS

    static volatile String ringingNumber = "";

    /** CallReceiver: gecikmeden sonra hala caliyor ve hala mesgulse aramayi sonlandir, SmsAgent'a devret. */
    static void rejectLater(Context ctx, String number) {
        if (number != null && !number.isEmpty()) ringingNumber = number;  // ikinci yayin numarayi getirir
        if (!PENDING.compareAndSet(false, true)) return;
        new Thread(() -> {
            try {
                int delay = prefs(ctx).getInt(K_DELAY, DEFAULT_DELAY_SEC);
                try { Thread.sleep(delay * 1000L); } catch (InterruptedException ignored) { }
                String num = ringingNumber;
                if (!ringing(ctx) || !busyNow(ctx) || Build.VERSION.SDK_INT < 28
                        || !granted(ctx, Manifest.permission.ANSWER_PHONE_CALLS)) return;
                TelecomManager tm = (TelecomManager) ctx.getSystemService(Context.TELECOM_SERVICE);
                boolean ended;
                try { ended = tm != null && tm.endCall(); } catch (SecurityException e) { ended = false; }
                if (ended) SmsAgent.afterReject(ctx, num, lookupName(ctx, num));
            } catch (Throwable ignored) {
            } finally {
                ringingNumber = "";
                PENDING.set(false);
            }
        }, "friday-reject").start();
    }

    // ------------------------------------------------------------------ Acilmayan arama: arayana SMS (1.6.2)

    /** RINGING: iz baslat (ikinci yayin yalniz numarayi tamamlar). busy: mesgul yolu (reddet + SMS) devralacak. */
    static void ringStart(Context c, String number, boolean busy) {
        SharedPreferences p = prefs(c);
        long now = System.currentTimeMillis();
        SharedPreferences.Editor e = p.edit();
        if (now - p.getLong(K_RING_TS, 0) > RING_MAX_MS) e.putLong(K_RING_TS, now).putString(K_RING_NUM, "").putBoolean(K_RING_BUSY, busy);
        else if (busy) e.putBoolean(K_RING_BUSY, true);
        if (number != null && !number.isEmpty()) e.putString(K_RING_NUM, number);
        e.apply();
    }

    /** OFFHOOK: arama acildi (ya da giden arama): iz silinir, mesaj gitmez. */
    static void ringAnswered(Context c) { prefs(c).edit().remove(K_RING_TS).remove(K_RING_NUM).remove(K_RING_BUSY).apply(); }

    /** IDLE: calip acilmadan bittiyse ve ayar aciksa arayanin numarasi (mesaj atilacak), degilse null. */
    static String ringEnded(Context c) {
        SharedPreferences p = prefs(c);
        long ts = p.getLong(K_RING_TS, 0);
        String num = p.getString(K_RING_NUM, "");
        boolean busy = p.getBoolean(K_RING_BUSY, false);
        ringAnswered(c);
        return missedTarget(ts, System.currentTimeMillis(), num, busy, p.getBoolean(K_MISSED, false));
    }

    static String missedTarget(long ringTs, long now, String num, boolean busy, boolean enabled) {
        if (!enabled || busy || ringTs <= 0 || now - ringTs > RING_MAX_MS || num == null || num.isEmpty()) return null;
        return num;
    }

    static boolean ringing(Context c) {
        try {
            android.telephony.TelephonyManager t = (android.telephony.TelephonyManager)
                c.getSystemService(Context.TELEPHONY_SERVICE);
            return t != null && t.getCallState() == android.telephony.TelephonyManager.CALL_STATE_RINGING;
        } catch (SecurityException e) { return false; }
    }

    static String lookupName(Context c, String number) {
        if (number == null || number.isEmpty() || !granted(c, Manifest.permission.READ_CONTACTS)) return "";
        Uri u = Uri.withAppendedPath(ContactsContract.PhoneLookup.CONTENT_FILTER_URI, Uri.encode(number));
        try (Cursor cur = c.getContentResolver().query(u, new String[]{ContactsContract.PhoneLookup.DISPLAY_NAME},
                null, null, null)) {
            if (cur != null && cur.moveToFirst()) return cur.getString(0);
        } catch (Exception ignored) { }
        return "";
    }

    // ------------------------------------------------------------------ Normal hattan arama (1.7): sahip konusur

    /** Son aramanin baslatildigi an: Ses (sesli konusma) gorusmenin ustune konusmasin, dinlemesin. */
    static volatile long dialedAt = -60000;

    static boolean inCall(Context c) {
        android.media.AudioManager am = (android.media.AudioManager) c.getSystemService(Context.AUDIO_SERVICE);
        if (am != null && am.getMode() != android.media.AudioManager.MODE_NORMAL) return true;
        try {
            android.telephony.TelephonyManager t = (android.telephony.TelephonyManager)
                c.getSystemService(Context.TELEPHONY_SERVICE);
            return t != null && t.getCallState() != android.telephony.TelephonyManager.CALL_STATE_IDLE;
        } catch (SecurityException e) { return false; }
    }

    /** Aranabilir numara (rakam, basta +) ya da null. "*" ve "#" iceren (ayar / USSD) kodlar asla aranmaz. */
    static String dialable(String raw) {
        String s = raw == null ? "" : raw.trim();
        if (!s.matches("\\+?[0-9 ()\\-./]{3,25}")) return null;
        String d = s.replaceAll("[^0-9+]", "");
        return d.replace("+", "").length() >= 3 ? d : null;
    }

    /** Ad rehberdekiyle tam ya da kelime olarak eslesiyor mu? ("Ali" icin "Aliye" yetmez: once sorulur.) */
    static boolean sureMatch(String who, String display) {
        List<String> cands = PhoneActions.nameCandidates(who);
        for (int i = 0; i < cands.size(); i++) if (PhoneActions.nameScore(display, cands.get(i)) >= 90) return true;
        return false;
    }

    /** phone_do dial: "kisi ya da numara". Telefon arar, SAHIP konusur. "ASK|soru" = kim oldugu belirsiz, aranmadi. */
    static String dialCommand(PhoneActions pa, Context c, String who) {
        String w = who == null ? "" : who.trim(), label = w, num = dialable(w);
        if (w.isEmpty()) return "ASK|Kimi arayayım, Efendim?";
        if (w.contains("*") || w.contains("#")) return "Aranamadı: bu bir telefon numarası değil.";
        if (num == null) {
            List<PhoneActions.Contact> found = pa.findContacts(w);
            if (found == null) return "Aranamadı: rehber izni yok. Telefonda FRIDAY'i açıp kişiler iznini verin.";
            if (found.isEmpty()) return "ASK|Rehberde '" + w + "' bulunamadı. Adı rehberdeki gibi ya da numarayı söyler misiniz?";
            if (found.size() > 1) {
                StringBuilder b = new StringBuilder("ASK|Hangisini arayayım, Efendim? ");
                for (int i = 0; i < Math.min(5, found.size()); i++) b.append(i == 0 ? "" : ", ").append(found.get(i).name);
                return b.toString();
            }
            label = found.get(0).name;
            if (!sureMatch(w, label)) return "ASK|Rehberde '" + w + "' yok, en yakını " + label + ". Onu mu arayayım?";
            num = dialable(found.get(0).number.replaceAll("[^0-9+]", ""));
            if (num == null) return "Aranamadı: " + label + " için rehberde geçerli bir numara yok.";
        }
        if (inCall(c)) return "Aranamadı: telefonda zaten bir görüşme var.";
        Uri tel = Uri.fromParts("tel", num, null);
        // Kisa numaralari (112 gibi) Android uygulamaya aratmaz; izin yoksa da numara tus takimina yazilir
        boolean kisa = num.replace("+", "").length() < 7, izin = granted(c, Manifest.permission.CALL_PHONE);
        if (kisa || !izin) {
            String neden = kisa ? "" : " FRIDAY'in kendisi arasın isterseniz uygulamada Arama ve SMS izinleri'nden telefon iznini verin.";
            if (!pa.canStartUi()) return "Aranamadı: numara ekrana getirilemedi, telefonda FRIDAY'i açın." + neden;
            c.startActivity(new android.content.Intent(android.content.Intent.ACTION_DIAL, tel)
                .addFlags(android.content.Intent.FLAG_ACTIVITY_NEW_TASK));
            return label + " için numarayı telefona yazdım, aramak için yeşil tuşa basın." + neden;
        }
        TelecomManager tm = (TelecomManager) c.getSystemService(Context.TELECOM_SERVICE);
        if (tm == null) return "Aranamadı: bu cihaz arama yapamıyor.";
        dialedAt = android.os.SystemClock.elapsedRealtime();
        tm.placeCall(tel, new android.os.Bundle());
        for (int i = 0; i < 20; i++) {
            android.os.SystemClock.sleep(200);
            if (inCall(c)) return "Aranıyor: " + label + ".";
        }
        return "Arama isteğini telefona verdim (" + label + ") ama başladığını göremedim. Telefon hat seçmenizi istiyor olabilir.";
    }

    // ------------------------------------------------------------------ PC'nin WhatsApp aramasi icin rehber sorgusu

    /** phone_do contact: "OK|ad|numara" | "ASK|Hangisini arayayım...?" | "NONE|neden" (PC WhatsApp aramasi icin). */
    static String contactCommand(PhoneActions pa, String who) {
        String w = who == null ? "" : who.trim();
        if (w.isEmpty()) return "NONE|boş ad";
        if (PhoneActions.looksLikeNumber(w)) return "OK||" + w.replaceAll("[^0-9+]", "");
        List<PhoneActions.Contact> found = pa.findContacts(w);
        if (found == null) return "NONE|rehber izni yok";
        if (found.isEmpty()) return "NONE|rehberde yok";
        if (found.size() > 1) {
            StringBuilder b = new StringBuilder("ASK|Hangisini arayayım, Efendim? ");
            for (int i = 0; i < Math.min(5, found.size()); i++) b.append(i == 0 ? "" : ", ").append(found.get(i).name);
            return b.toString();
        }
        return "OK|" + found.get(0).name + "|" + found.get(0).number.replaceAll("[^0-9+]", "");
    }
}
