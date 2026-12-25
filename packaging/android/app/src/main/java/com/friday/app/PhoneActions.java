package com.friday.app;

import android.Manifest;
import android.app.Activity;
import android.app.KeyguardManager;
import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.content.ClipData;
import android.content.ClipboardManager;
import android.content.Context;
import android.content.Intent;
import android.content.IntentFilter;
import android.content.pm.PackageManager;
import android.content.pm.ResolveInfo;
import android.database.Cursor;
import android.hardware.camera2.CameraCharacteristics;
import android.hardware.camera2.CameraManager;
import android.media.AudioManager;
import android.net.ConnectivityManager;
import android.net.Network;
import android.net.NetworkCapabilities;
import android.net.Uri;
import android.os.BatteryManager;
import android.os.Build;
import android.os.Handler;
import android.os.Looper;
import android.os.VibrationEffect;
import android.os.Vibrator;
import android.provider.AlarmClock;
import android.provider.ContactsContract;
import android.provider.Settings;
import android.speech.tts.TextToSpeech;
import android.view.WindowManager;

import java.net.URLEncoder;
import java.text.Normalizer;
import java.util.ArrayList;
import java.util.HashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

/**
 * PC'deki FRIDAY'in phone_do araci icin telefon tarafi (Termux gerekmez). Iki yoldan cagrilir: arka plan servisi
 * (LinkService, /api/phone/poll) ya da sayfa (ui/index.html "phone_cmd" -> FridayAndroid.run). Donen kisa Turkce
 * metin PC'ye /api/phone/result ile gider. Eylemler Termux koprusundeki (mobile/bridge.py ACTIONS) ile ayni adlari
 * ve arguman bicimlerini kullanir. Servisten (Activity yokken) de calisir.
 */
final class PhoneActions {
    static final Locale TR = new Locale("tr", "TR");
    static final String CHANNEL = "friday";
    static final String NO_OVERLAY = "Telefon arka planda: uygulama/sayfa açmak için FRIDAY'e \"Diğer uygulamaların "
        + "üzerinde göster\" izni gerekli. Telefonda FRIDAY'i açıp ekrana uzun basın > \"Arka plan izinleri\".";
    static final String[] WA_PKGS = {"com.whatsapp", "com.whatsapp.w4b"};
    static final String IG_PKG = "com.instagram.android";
    /** Erisilebilirlik izni kapaliyken (WhatsApp gonderimi ve ekran kontrolu) kullaniciya verilen talimat. */
    static final String ACCESS_HOWTO = "erişilebilirlik izni kapalı. Telefonda: Ayarlar > Erişilebilirlik > "
        + "İndirilen/Yüklü uygulamalar > FRIDAY > Aç. "
        + "Gri ve açılmıyorsa önce Ayarlar > Uygulamalar > FRIDAY > sağ üst ⋮ > 'Kısıtlanmış ayarlara izin ver'. "
        + "(FRIDAY uygulamasında uzun bas > Arka plan izinleri de aynı ekranı açar.)";
    /** FridayAccess uzerinden ekran kontrolu; arka plan is parcaciginda calisir (bekleme icerir). */
    static final java.util.Set<String> SCREEN_ACTIONS = new java.util.HashSet<>(java.util.Arrays.asList(
        "screen", "tap", "type", "back", "home", "recents", "scroll", "wait", "instagram"));

    private final Context act;          // Service ya da Activity (Context islemleri)
    private final Activity activity;    // sadece pencere parlakligi / izin istemek icin; servisten null
    private final Handler main = new Handler(Looper.getMainLooper());
    private TextToSpeech tts;
    private boolean torchOn;

    PhoneActions(Context ctx, Activity activity) { this.act = ctx; this.activity = activity; }

    /** Activity baslatilabilir mi? Android 10+ arka plan kisiti: FRIDAY on planda degilse overlay izni sart. */
    boolean canStartUi() {
        return Build.VERSION.SDK_INT < 29 || MainActivity.inForeground || AsistanActivity.visible || Settings.canDrawOverlays(act);
    }

    void close() {
        if (tts != null) { tts.shutdown(); tts = null; }
    }

    /** Her eylem UI is parcaciginda calisir (pencere parlakligi, startActivity), en cok 6 sn beklenir.
     *  whatsapp istisna: cagiran (arka plan) is parcaciginda calisir, Gonder tiklamasini ~8 sn bekler. */
    String run(String action, String arg) { return run(action, arg, null); }

    /** image: "screen" komutunun ekran goruntusu (JPEG) buraya konur; null = cagiran goruntu tasiyamiyor. */
    String run(String action, String arg, byte[][] image) {
        final String a = action == null ? "" : action.trim().toLowerCase(Locale.ROOT);
        final String s = arg == null ? "" : arg.trim();
        if (a.equals("call")) return CallAgent.CALL_MOVED;  // 1.6: sesli arama PC'deki WhatsApp Desktop'tan
        if (a.equals("contact")) {  // PC'nin WhatsApp aramasi icin rehber sorgusu: arka plan is parcaciginda
            try { return CallAgent.contactCommand(this, s); }
            catch (Throwable t) { return "NONE|" + t.getClass().getSimpleName(); }
        }
        if (a.equals("busy")) return CallAgent.busyCommand(act, s);
        if (a.equals("dial")) {  // 1.7: normal hattan arama, sahip kendisi konusur; arka plan is parcaciginda
            if (Looper.myLooper() == Looper.getMainLooper()) return "Bu telefon komutu ana iş parçacığında çalıştırılamaz.";
            try { return CallAgent.dialCommand(this, act, s); }
            catch (Throwable t) { return "Aranamadı: " + t.getClass().getSimpleName() + "."; }
        }
        if (a.equals("location") || a.equals("notifications") || a.equals("notif_reply") || a.equals("now_playing")) {
            if (Looper.myLooper() == Looper.getMainLooper()) return "Bu telefon komutu ana iş parçacığında çalıştırılamaz.";
            try {
                return a.equals("location") ? Konum.get(act) : a.equals("notifications") ? BildirimDinleyici.list(act, s)
                    : a.equals("now_playing") ? BildirimDinleyici.nowPlaying(act) : BildirimDinleyici.reply(act, s);
            } catch (Throwable t) { return "Hata: " + t.getClass().getSimpleName() + ": " + t.getMessage(); }
        }
        if (a.equals("whatsapp") || SCREEN_ACTIONS.contains(a)) {
            if (Looper.myLooper() == Looper.getMainLooper()) return "Bu telefon komutu ana iş parçacığında çalıştırılamaz.";
            try { return a.equals("whatsapp") ? whatsapp(s) : screenAction(a, s, image); }
            catch (Throwable t) { return "Hata: " + t.getClass().getSimpleName() + ": " + t.getMessage(); }
        }
        final String[] out = {null};
        final CountDownLatch done = new CountDownLatch(1);
        main.post(() -> {
            try { out[0] = dispatch(a, s); }
            catch (Throwable t) { out[0] = "Hata: " + t.getClass().getSimpleName() + ": " + t.getMessage(); }
            finally { done.countDown(); }
        });
        try { done.await(6, TimeUnit.SECONDS); } catch (InterruptedException ignored) { }
        return out[0] == null ? "Telefon işlemi zaman aşımına uğradı." : out[0];
    }

    private String dispatch(String a, String s) {
        switch (a) {
            case "open_app": return openApp(s);
            case "open_url": return openUrl(s);
            case "alarm": return alarm(s);
            case "timer": return timer(s);
            case "flashlight": return flashlight(s);
            case "volume": return volume(s);
            case "battery": return battery();
            case "notify": return notify(s);
            case "clipboard": return setClipboard(s);
            case "get_clipboard": return getClipboard();
            case "vibrate": return vibrate(s);
            case "ring": vibrate("1500"); return notify(s.isEmpty() ? "Telefon burada!" : s);
            case "tts": return speak(s);
            case "brightness": return brightness(s);
            case "wifi": return wifi();
            case "media": return media(s);
            case "play_search": return playSearch(s);
            case "navigate": return navigate(s);
            case "maps": return maps(s);
            case "car_mode": return carMode(s);
            case "status": return battery() + "\n" + volume("") + "\n" + wifi();
            case "sync": return "Hafıza eşitleme yalnız Termux köprüsüyle çalışır.";
            default:
                return "Bilinmeyen telefon komutu: '" + a + "'. Desteklenenler: open_app, open_url, whatsapp, instagram, "
                    + "screen, tap, type, back, home, recents, scroll, wait, alarm, timer, "
                    + "flashlight, volume, battery, notify, clipboard, get_clipboard, vibrate, ring, tts, brightness, "
                    + "wifi, status, call, dial, contact, busy, media, play_search, location, navigate, maps, notifications, notif_reply, car_mode.";
        }
    }

    // ------------------------------------------------------------------ Uygulama acma

    /** Turkce harfleri sadeleştirir, kucuk harf, sadece harf/rakam: "İnstagram'ı" -> "instagrami". */
    static String norm(String s) {
        String t = s.toLowerCase(TR).replace('ı', 'i').replace('ş', 's').replace('ç', 'c').replace('ğ', 'g')
            .replace('ö', 'o').replace('ü', 'u');
        t = Normalizer.normalize(t, Normalizer.Form.NFD).replaceAll("\\p{M}", "");
        return t.replaceAll("[^a-z0-9]", "");
    }

    /** "instagram'ı aç", "spotify uygulamasını" -> aday adlar (en olasidan baslayarak). */
    static List<String> candidates(String name) {
        String raw = name.toLowerCase(TR).replaceAll("['’`].*$", " ");
        raw = raw.replaceAll("\\b(uygulamas[ıi]n?[ıi]?|uygulama|app|aç|ac|başlat|baslat)\\b", " ");
        String n = norm(raw);
        List<String> out = new ArrayList<>();
        if (n.isEmpty()) return out;
        out.add(n);
        Matcher m = Pattern.compile("^(.{3,}?)(y?[iu]|n?[iu]n|y?[ae]|n?[ie]|d[ae]n?)$").matcher(n);
        if (m.find() && !out.contains(m.group(1))) out.add(m.group(1));
        return out;
    }

    static final Map<String, String> INTENTS = new HashMap<>();
    static {
        INTENTS.put("kamera", "android.media.action.STILL_IMAGE_CAMERA");
        INTENTS.put("camera", "android.media.action.STILL_IMAGE_CAMERA");
        INTENTS.put("ayarlar", Settings.ACTION_SETTINGS);
        INTENTS.put("settings", Settings.ACTION_SETTINGS);
        INTENTS.put("saat", AlarmClock.ACTION_SHOW_ALARMS);
        INTENTS.put("alarm", AlarmClock.ACTION_SHOW_ALARMS);
        INTENTS.put("clock", AlarmClock.ACTION_SHOW_ALARMS);
    }

    /** Puan: tam esit 100, etiket adla baslar 80, ad etiketle baslar ("instagrami") 70, icerir 60, paket 50. */
    static int score(String label, String pkg, String c) {
        if (label.isEmpty() || c.isEmpty()) return 0;
        if (label.equals(c)) return 100;
        if (c.length() >= 3 && label.startsWith(c)) return 80;
        if (label.length() >= 3 && c.startsWith(label)) return 70;
        if (c.length() >= 4 && label.contains(c)) return 60;
        if (c.length() >= 4 && pkg.contains(c)) return 50;
        return 0;
    }

    private String openApp(String name) {
        if (name.isEmpty()) return "Hangi uygulama, Efendim?";
        if (!canStartUi()) return NO_OVERLAY;
        List<String> cands = candidates(name);
        if (cands.isEmpty()) return "Uygulama adı anlaşılamadı.";
        PackageManager pm = act.getPackageManager();
        Intent q = new Intent(Intent.ACTION_MAIN).addCategory(Intent.CATEGORY_LAUNCHER);
        List<ResolveInfo> apps = pm.queryIntentActivities(q, 0);
        ResolveInfo best = null;
        String bestLabel = null;
        int bestScore = 0;
        for (ResolveInfo ri : apps) {
            String label = String.valueOf(ri.loadLabel(pm));
            String nl = norm(label), pkg = ri.activityInfo.packageName.toLowerCase(Locale.ROOT);
            for (int i = 0; i < cands.size(); i++) {
                int sc = score(nl, pkg, cands.get(i)) - i;  // kesilmemis ad biraz once gelir
                if (sc > bestScore || (sc == bestScore && sc > 0 && bestLabel != null && label.length() < bestLabel.length())) {
                    best = ri; bestLabel = label; bestScore = sc;
                }
            }
        }
        if (best == null || bestScore < 60) {
            for (String c : cands) {
                String ia = INTENTS.get(c);
                if (ia != null) {
                    try {
                        act.startActivity(new Intent(ia).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK));
                        return name + " açıldı.";
                    } catch (Exception e) { return name + " açılamadı: " + e.getMessage(); }
                }
            }
        }
        if (best == null) return "'" + name + "' uygulamasını telefonda bulamadım, Efendim.";
        Intent li = pm.getLaunchIntentForPackage(best.activityInfo.packageName);
        if (li == null) {
            li = new Intent(Intent.ACTION_MAIN).addCategory(Intent.CATEGORY_LAUNCHER)
                .setClassName(best.activityInfo.packageName, best.activityInfo.name);
        }
        li.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
        act.startActivity(li);
        return bestLabel + " açıldı.";
    }

    private String openUrl(String url) {
        if (!canStartUi()) return NO_OVERLAY;
        String u = url.trim();
        if (!u.matches("(?i)^https?://.*")) {
            if (u.contains("://") || u.contains(" ") || !u.contains(".")) return "Sadece http(s) linki açabilirim, Efendim.";
            u = "https://" + u;
        }
        act.startActivity(new Intent(Intent.ACTION_VIEW, Uri.parse(u)).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK));
        return "Açıldı: " + u;
    }

    // ------------------------------------------------------------------ Muzik, harita, araba modu

    static final String SPOTIFY = "com.spotify.music";

    /** O an calan uygulamaya (Spotify, YouTube Music...) kulaklik dugmesi gibi komut verir; ekrana gelmez. */
    private String media(String key) {
        AudioManager am = (AudioManager) act.getSystemService(Context.AUDIO_SERVICE);
        int code;
        String said;
        switch (key.toLowerCase(Locale.ROOT)) {
            case "up": am.adjustStreamVolume(AudioManager.STREAM_MUSIC, AudioManager.ADJUST_RAISE, AudioManager.FLAG_SHOW_UI); return "Ses açıldı.";
            case "down": am.adjustStreamVolume(AudioManager.STREAM_MUSIC, AudioManager.ADJUST_LOWER, AudioManager.FLAG_SHOW_UI); return "Ses kısıldı.";
            case "mute": am.adjustStreamVolume(AudioManager.STREAM_MUSIC, AudioManager.ADJUST_TOGGLE_MUTE, AudioManager.FLAG_SHOW_UI); return "Müzik sesi kapatıldı / açıldı.";
            case "play": code = android.view.KeyEvent.KEYCODE_MEDIA_PLAY; said = "Müzik devam ediyor."; break;
            case "pause": code = android.view.KeyEvent.KEYCODE_MEDIA_PAUSE; said = "Müzik durduruldu."; break;
            case "playpause": code = android.view.KeyEvent.KEYCODE_MEDIA_PLAY_PAUSE; said = "Oynat / duraklat yapıldı."; break;
            case "next": code = android.view.KeyEvent.KEYCODE_MEDIA_NEXT; said = "Sonraki şarkıya geçildi."; break;
            case "previous": code = android.view.KeyEvent.KEYCODE_MEDIA_PREVIOUS; said = "Önceki şarkıya dönüldü."; break;
            case "wake_spotify":  // arka planda uyandir: Spotify hesabinin cihaz listesinde gorunsun
                for (int a : new int[]{android.view.KeyEvent.ACTION_DOWN, android.view.KeyEvent.ACTION_UP})
                    act.sendOrderedBroadcast(new Intent(Intent.ACTION_MEDIA_BUTTON).setPackage(SPOTIFY).putExtra(Intent.EXTRA_KEY_EVENT,
                        new android.view.KeyEvent(a, android.view.KeyEvent.KEYCODE_MEDIA_PLAY)), null);
                return "Spotify uyandırılıyor.";
            default: return "Geçersiz işlem.";
        }
        am.dispatchMediaKeyEvent(new android.view.KeyEvent(android.view.KeyEvent.ACTION_DOWN, code));
        am.dispatchMediaKeyEvent(new android.view.KeyEvent(android.view.KeyEvent.ACTION_UP, code));
        return said;
    }

    /** Spotify (yoksa telefonun muzik uygulamasi) araya sozu alip calar; hesap baglantisi gerekmez. */
    private String playSearch(String q) {
        if (q.isEmpty()) return "Ne çalayım, Efendim?";
        if (!canStartUi()) return NO_OVERLAY;
        Intent i = new Intent(android.provider.MediaStore.INTENT_ACTION_MEDIA_PLAY_FROM_SEARCH).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
            .putExtra(android.provider.MediaStore.EXTRA_MEDIA_FOCUS, "vnd.android.cursor.item/*")
            .putExtra(android.app.SearchManager.QUERY, q);
        PackageManager pm = act.getPackageManager();
        if (i.setPackage(SPOTIFY).resolveActivity(pm) == null && i.setPackage(null).resolveActivity(pm) == null)
            return "Telefonda aratıp çalabilecek bir müzik uygulaması yok.";
        act.startActivity(i);
        return "Telefondaki müzik uygulamasında aratılıp çalınıyor: " + q;
    }

    private static final String MAPS = "com.google.android.apps.maps";

    private String map(String uri, String fallback, String ok) {
        if (!canStartUi()) return NO_OVERLAY;
        PackageManager pm = act.getPackageManager();
        Intent i = new Intent(Intent.ACTION_VIEW, Uri.parse(uri)).setPackage(MAPS).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
        if (i.resolveActivity(pm) == null) i = new Intent(Intent.ACTION_VIEW, Uri.parse(fallback)).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
        if (i.resolveActivity(pm) == null) return "Telefonda harita uygulaması yok.";
        act.startActivity(i);
        return ok;
    }

    /** "adres" ya da "enlem,boylam|ad": yol tarifi. */
    private String navigate(String arg) {
        int bar = arg.indexOf('|');
        String to = (bar >= 0 ? arg.substring(0, bar) : arg).trim(), name = bar >= 0 ? arg.substring(bar + 1).trim() : "";
        if (to.isEmpty()) return "Nereye, Efendim?";
        boolean point = to.matches("-?\\d+\\.\\d+,-?\\d+\\.\\d+");
        return map("google.navigation:q=" + (point ? to : Uri.encode(to)),
            "geo:0,0?q=" + (point ? to + (name.isEmpty() ? "" : "(" + Uri.encode(name) + ")") : Uri.encode(to)),
            "Yol tarifi açıldı: " + (name.isEmpty() ? to : name) + ".");
    }

    private String maps(String q) {
        if (q.isEmpty()) return "Haritada ne arayayım, Efendim?";
        String u = "geo:0,0?q=" + Uri.encode(q);
        return map(u, u, "Haritada açıldı: " + q + ".");
    }

    private String carMode(String arg) {
        if (!canStartUi()) return NO_OVERLAY;
        boolean on = truthy(arg.isEmpty() ? "on" : arg);
        act.startActivity(new Intent(act, MainActivity.class).setAction(on ? MainActivity.ACTION_CAR : MainActivity.ACTION_CAR_OFF)
            .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK | Intent.FLAG_ACTIVITY_SINGLE_TOP));
        return on ? "Araba modu açıldı." : "Araba modu kapandı.";
    }

    // ------------------------------------------------------------------ WhatsApp mesaji ("kisi|mesaj")

    static final class Contact {
        final String name, number;
        Contact(String name, String number) { this.name = name; this.number = number; }
    }

    /** "Efe|merhaba" ya da "Efe: merhaba" -> {"Efe", "merhaba"}; ayrac yoksa null. */
    static String[] splitTarget(String arg) {
        int i = arg.indexOf('|');
        if (i < 0) i = arg.indexOf(':');
        if (i <= 0) return null;
        return new String[]{arg.substring(0, i).trim(), arg.substring(i + 1).trim()};
    }

    /** Numara gibi mi (en az 7 rakam, sadece rakam/bosluk/+-()). */
    static boolean looksLikeNumber(String s) {
        return s.matches("[+0-9 ()\\-.]{7,}") && s.replaceAll("[^0-9]", "").length() >= 7;
    }

    /** Uluslararasi bicim (sadece rakam): "0532 111 22 33" -> "905321112233"; yerel numara Turkiye (+90) sayilir. */
    static String normalizeNumber(String raw) {
        boolean plus = raw.trim().startsWith("+");
        String d = raw.replaceAll("[^0-9]", "");
        if (plus) return d;
        if (d.startsWith("00")) return d.substring(2);
        if (d.startsWith("0") && d.length() == 11) return "90" + d.substring(1);
        if (d.length() == 10 && d.startsWith("5")) return "90" + d;
        return d;
    }

    /** Kisi adayi: "Efem'e" -> ["efeme"?..]: kesme isaretinden sonrasi atilir, iyelik/hal ekleri denenir. */
    static List<String> nameCandidates(String who) {
        String raw = who.toLowerCase(TR).replaceAll("['’`].*$", "").trim();
        List<String> out = new ArrayList<>();
        String full = norm(raw);
        if (full.isEmpty()) return out;
        out.add(full);
        String[] words = raw.split("\\s+");
        String last = norm(words[words.length - 1]);
        // "efem" -> "efe" (iyelik), "ahmete" -> "ahmet", "ayseye" -> "ayse"
        Matcher m = Pattern.compile("^(.{2,}?)(?:y?[ae]|n?[ie]n|[iu]?m|y?[iu])$").matcher(last);
        if (m.find()) {
            String stem = words.length > 1 ? full.substring(0, full.length() - last.length()) + m.group(1) : m.group(1);
            if (!out.contains(stem)) out.add(stem);
        }
        return out;
    }

    /** Ad eslesme puani: tam 100, bir kelimesi tam 90, ad ile baslar 80, bir kelimesi ile baslar 70, icerir 60. */
    static int nameScore(String display, String c) {
        String full = norm(display);
        if (full.isEmpty() || c.isEmpty()) return 0;
        if (full.equals(c)) return 100;
        int best = 0;
        for (String w : display.toLowerCase(TR).split("\\s+")) {
            String nw = norm(w);
            if (nw.isEmpty()) continue;
            if (nw.equals(c)) best = Math.max(best, 90);
            else if (c.length() >= 3 && nw.startsWith(c)) best = Math.max(best, 70);
        }
        if (c.length() >= 3 && full.startsWith(c)) best = Math.max(best, 80);
        if (c.length() >= 4 && full.contains(c)) best = Math.max(best, 60);
        return best;
    }

    /** Rehberden en iyi eslesen kisiler (ayni en yuksek puanli farkli adlar); izin yoksa null. */
    List<Contact> findContacts(String who) {
        if (act.checkSelfPermission(Manifest.permission.READ_CONTACTS) != PackageManager.PERMISSION_GRANTED) return null;
        List<String> cands = nameCandidates(who);
        Map<String, Contact> byName = new HashMap<>();
        Map<String, Integer> scoreOf = new HashMap<>();
        String[] cols = {ContactsContract.CommonDataKinds.Phone.DISPLAY_NAME, ContactsContract.CommonDataKinds.Phone.NUMBER,
            ContactsContract.CommonDataKinds.Phone.TYPE};
        try (Cursor c = act.getContentResolver().query(ContactsContract.CommonDataKinds.Phone.CONTENT_URI, cols,
                null, null, null)) {
            if (c == null) return new ArrayList<>();
            while (c.moveToNext()) {
                String name = c.getString(0), num = c.getString(1);
                if (name == null || num == null) continue;
                int sc = 0;
                for (int i = 0; i < cands.size(); i++) sc = Math.max(sc, nameScore(name, cands.get(i)) - i);
                if (sc < 59) continue;
                boolean mobile = c.getInt(2) == ContactsContract.CommonDataKinds.Phone.TYPE_MOBILE;
                Contact old = byName.get(name);
                if (old == null || mobile) byName.put(name, new Contact(name, num));
                scoreOf.put(name, sc);
            }
        }
        int top = 0;
        for (int v : scoreOf.values()) top = Math.max(top, v);
        List<Contact> out = new ArrayList<>();
        for (Map.Entry<String, Integer> e : scoreOf.entrySet()) {
            if (e.getValue() >= top - 1) out.add(byName.get(e.getKey()));  // ayni duzeydekiler (aday sirasi farki 1)
        }
        if (out.size() > 1 && top >= 90) {  // tam ad eslesmesi varsa yalnizca onlar
            List<Contact> exact = new ArrayList<>();
            for (Contact k : out) if (scoreOf.get(k.name) == top) exact.add(k);
            out = exact;
        }
        return out;
    }

    private String whatsapp(String arg) throws Exception {
        String[] parts = splitTarget(arg);
        if (parts == null || parts[0].isEmpty()) return "Kime ve ne yazayım? Biçim: 'kişi|mesaj', Efendim.";
        if (parts[1].isEmpty()) return "Mesaj boş, Efendim.";
        String who = parts[0], label, number;
        if (looksLikeNumber(who)) {
            number = normalizeNumber(who);
            label = who;
        } else {
            List<Contact> found = findContacts(who);
            if (found == null) return "Rehber izni yok: telefonda FRIDAY'i açıp kişiler (rehber) iznini verin.";
            if (found.isEmpty()) return "Rehberde '" + who + "' bulunamadı, Efendim. Adı ya da numarayı söyler misiniz?";
            if (found.size() > 1) {
                StringBuilder b = new StringBuilder("Hangisine, Efendim? ");
                for (int i = 0; i < Math.min(5, found.size()); i++) b.append(i == 0 ? "" : ", ").append(found.get(i).name);
                return b.toString();
            }
            label = found.get(0).name;
            number = normalizeNumber(found.get(0).number);
        }
        if (number.length() < 8) return "Numara geçersiz: " + who;
        if (!canStartUi()) return NO_OVERLAY;
        KeyguardManager km = (KeyguardManager) act.getSystemService(Context.KEYGUARD_SERVICE);
        if (km != null && km.isKeyguardLocked())
            return "Telefon kilitli: WhatsApp mesajı için ekran kilidini açın, sonra tekrar deneyin.";
        Uri uri = Uri.parse("https://api.whatsapp.com/send?phone=" + number + "&text="
            + URLEncoder.encode(parts[1], "UTF-8").replace("+", "%20"));
        Intent wa = null;
        for (String pkg : WA_PKGS) {
            Intent i = new Intent(Intent.ACTION_VIEW, uri).setPackage(pkg).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
            if (i.resolveActivity(act.getPackageManager()) != null) { wa = i; break; }
        }
        if (wa == null) return "Telefonda WhatsApp kurulu değil.";
        boolean auto = FridayAccess.running();
        CountDownLatch clicked = auto ? FridayAccess.arm(15000) : null;
        act.startActivity(wa);
        if (!auto) return "Sohbet açıldı ve mesaj yazıldı ama Gönder'e basılamadı: FRIDAY uygulamasının (WhatsApp'ın değil) "
            + ACCESS_HOWTO;
        boolean ok = clicked.await(8, TimeUnit.SECONDS);
        FridayAccess.disarm();
        return ok ? "Mesaj gönderildi: " + label
            : "Sohbet açıldı, mesaj yazıldı ama gönder tuşuna basılamadı (gönder tuşu bulunamadı).";
    }

    // ------------------------------------------------------------------ Ekran kontrolu (FridayAccess)

    /** Erisilebilirlik hizmeti calismiyorsa kullaniciya talimat; calisiyorsa null. */
    String accessProblem() {
        if (FridayAccess.running()) return null;
        if (FridayAccess.enabled(act)) return "Ekranı kontrol edemiyorum: FRIDAY erişilebilirlik hizmeti açık görünüyor ama "
            + "çalışmıyor. Telefonda Ayarlar > Erişilebilirlik > FRIDAY'i kapatıp yeniden açın.";
        return "Ekranı kontrol edemiyorum: FRIDAY uygulamasının " + ACCESS_HOWTO;
    }

    private String screenAction(String a, String s, byte[][] image) throws Exception {
        if (a.equals("wait")) {
            long ms = 1000;
            try { ms = Long.parseLong(s.replaceAll("[^0-9]", "")); } catch (NumberFormatException ignored) { }
            ms = Math.max(0, Math.min(5000, ms));
            Thread.sleep(ms);
            return "Beklendi: " + ms + " ms";
        }
        if (a.equals("instagram")) return instagram(s);
        String bad = accessProblem();
        if (bad != null) return bad;
        FridayAccess fa = FridayAccess.get();
        if (a.equals("screen")) return screen(fa, s.toLowerCase(Locale.ROOT), image);
        AsistanActivity.stepAside();  // dokunma ve kaydirma "Hey Friday" paneline degil, arkasindaki uygulamaya gitsin
        switch (a) {
            case "tap": return fa.tap(s);
            case "type": return fa.type(s);
            case "scroll": return fa.scroll(s);
            default: return fa.global(a);  // back / home / recents
        }
    }

    /** Numarali metin listesi. arg: "" = yalniz metin, "oto" = metin yetmiyorsa ekran goruntusu de, "goruntu" = her zaman.
     *  "Hey Friday" paneli okuma boyunca gizlenir; yoksa FRIDAY arkadaki uygulamayi degil kendini gorur. */
    private String screen(FridayAccess fa, String mode, byte[][] image) {
        boolean force = mode.equals("goruntu");
        boolean hid = AsistanActivity.hide(true);
        try {
            if (hid) android.os.SystemClock.sleep(250);
            KeyguardManager km = (KeyguardManager) act.getSystemService(Context.KEYGUARD_SERVICE);
            boolean locked = km != null && km.isKeyguardLocked();
            String t = (locked ? "(Telefon kilitli: kilit ekranı görünüyor.)\n" : "") + fa.screen(200, 6000, 220);
            if (locked || !(force || mode.equals("oto") && fa.sonEksik)) return t;
            String why = image == null ? "arka plan bağlantısı kapalı" : Goruntu.al(fa, image);
            return why == null ? t : t + "\n(Ekran görüntüsü alınamadı: " + why + ".)";
        } finally { if (hid) AsistanActivity.hide(false); }
    }

    // ------------------------------------------------------------------ Instagram DM ("kullaniciadi|mesaj")

    /** Instagram'da mesaj yazma alani: kimligi "composer" iceren ya da ipucu/metni "Mesaj..." olan yazilabilir alan. */
    static android.view.accessibility.AccessibilityNodeInfo igComposer(android.view.accessibility.AccessibilityNodeInfo n,
                                                                       int depth) {
        if (n == null || depth > 60) return null;
        if (n.isEditable() && n.isVisibleToUser()) {
            String id = FridayAccess.shortId(n).toLowerCase(Locale.ROOT);
            String hint = Build.VERSION.SDK_INT >= 26 ? FridayAccess.str(n.getHintText()) : "";
            String t = norm(hint + " " + FridayAccess.str(n.getText()));
            if (id.contains("composer") || t.startsWith("mesaj") || t.startsWith("message")) return n;
        }
        for (int i = 0; i < n.getChildCount(); i++) {
            android.view.accessibility.AccessibilityNodeInfo hit = igComposer(n.getChild(i), depth + 1);
            if (hit != null) return hit;
        }
        return null;
    }

    /** Ada/aciklamaya ya da kimlige gore gorunur dugum ("Mesaj" tusu, "Gonder" tusu). */
    static android.view.accessibility.AccessibilityNodeInfo byLabel(android.view.accessibility.AccessibilityNodeInfo n,
                                                                    String[] labels, String idPart, int depth) {
        if (n == null || depth > 60) return null;
        if (n.isVisibleToUser()) {
            String id = FridayAccess.shortId(n).toLowerCase(Locale.ROOT);
            if (idPart != null && id.contains(idPart)) return n;
            for (String l : labels) {
                if (norm(FridayAccess.str(n.getText())).equals(l) || norm(FridayAccess.str(n.getContentDescription())).equals(l))
                    return n;
            }
        }
        for (int i = 0; i < n.getChildCount(); i++) {
            android.view.accessibility.AccessibilityNodeInfo hit = byLabel(n.getChild(i), labels, idPart, depth + 1);
            if (hit != null) return hit;
        }
        return null;
    }

    /** Instagram on plandayken mesaj alanini bekler; profil sayfasi acildiysa "Mesaj" tusuna (bir kez) basar. */
    private android.view.accessibility.AccessibilityNodeInfo waitComposer(FridayAccess fa, long ms) {
        long end = android.os.SystemClock.elapsedRealtime() + ms;
        boolean pressed = false;
        while (android.os.SystemClock.elapsedRealtime() < end) {
            android.view.accessibility.AccessibilityNodeInfo root = fa.getRootInActiveWindow();
            if (root != null && IG_PKG.equals(FridayAccess.pkgOf(root))) {
                android.view.accessibility.AccessibilityNodeInfo c = igComposer(root, 0);
                if (c != null) return c;
                if (!pressed) {
                    android.view.accessibility.AccessibilityNodeInfo m = byLabel(root,
                        new String[]{"mesaj", "message", "mesajgonder", "sendmessage"}, null, 0);
                    if (m != null && fa.click(m)) pressed = true;
                }
            }
            android.os.SystemClock.sleep(350);
        }
        return null;
    }

    private String instagram(String arg) throws Exception {
        String[] parts = splitTarget(arg);
        if (parts == null || parts[0].isEmpty()) return "Kime ve ne yazayım? Biçim: 'kullanıcıadı|mesaj', Efendim.";
        String user = parts[0].replaceFirst("^@", "").replaceAll("^https?://(www\\.)?instagram\\.com/", "")
            .replaceAll("/.*$", "").trim();
        if (!user.matches("[A-Za-z0-9._]{1,30}")) return "Instagram kullanıcı adı geçersiz: '" + parts[0] + "'.";
        if (parts[1].isEmpty()) return "Mesaj boş, Efendim.";
        if (act.getPackageManager().getLaunchIntentForPackage(IG_PKG) == null) return "Telefonda Instagram kurulu değil.";
        if (!canStartUi()) return NO_OVERLAY;
        KeyguardManager km = (KeyguardManager) act.getSystemService(Context.KEYGUARD_SERVICE);
        if (km != null && km.isKeyguardLocked())
            return "Telefon kilitli: Instagram mesajı için ekran kilidini açın, sonra tekrar deneyin.";
        String bad = accessProblem();
        if (bad != null) return bad;
        FridayAccess fa = FridayAccess.get();
        // Instagram zaten baska bir sohbetteyse eski mesaj alanina yazmamak icin once ana ekran, sonra yeni sohbet
        if (IG_PKG.equals(FridayAccess.pkgOf(fa.getRootInActiveWindow()))) {
            fa.performGlobalAction(android.accessibilityservice.AccessibilityService.GLOBAL_ACTION_HOME);
            android.os.SystemClock.sleep(500);
        }
        android.view.accessibility.AccessibilityNodeInfo box = null;
        String[] links = {"https://ig.me/m/" + user, "instagram://user?username=" + user,
            "https://www.instagram.com/" + user + "/"};
        for (int i = 0; i < links.length && box == null; i++) {
            Intent in = new Intent(Intent.ACTION_VIEW, Uri.parse(links[i])).setPackage(IG_PKG)
                .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
            if (in.resolveActivity(act.getPackageManager()) == null) continue;
            try { act.startActivity(in); } catch (Exception e) { continue; }
            android.os.SystemClock.sleep(1200);  // yeni ekran gelsin (eski sohbet penceresi gorunmesin)
            box = waitComposer(fa, i == 2 ? 4500 : 5500);  // toplam ~25 sn icinde kalsin (PC 30 sn bekler)
        }
        if (box == null) return "Instagram'da @" + user + " sohbeti açılamadı (mesaj alanı bulunamadı).\n--- ekran ---\n"
            + fa.screen(15, 1500);
        if (!FridayAccess.setText(box, parts[1])) {
            fa.click(box);
            android.os.SystemClock.sleep(300);
            box.refresh();
            if (!FridayAccess.setText(box, parts[1]))
                return "Sohbet açıldı ama mesaj yazılamadı.\n--- ekran ---\n" + fa.screen(15, 1500);
        }
        android.view.accessibility.AccessibilityNodeInfo send = null;
        for (int t = 0; t < 10 && send == null; t++) {  // Gonder tusu yazi girilince belirir
            android.os.SystemClock.sleep(300);
            android.view.accessibility.AccessibilityNodeInfo root = fa.getRootInActiveWindow();
            if (root != null) send = byLabel(root, new String[]{"gonder", "send"}, "send", 0);
        }
        if (send == null || !fa.click(send))
            return "Mesaj yazıldı ama Gönder'e basılamadı.\n--- ekran ---\n" + fa.screen(15, 1500);
        String typed = FridayAccess.str(parts[1]);
        for (int t = 0; t < 8; t++) {  // dogrulama: yazma alani bosalmali (ipucu metni gorunebilir)
            android.os.SystemClock.sleep(300);
            android.view.accessibility.AccessibilityNodeInfo root = fa.getRootInActiveWindow();
            android.view.accessibility.AccessibilityNodeInfo c = root == null ? null : igComposer(root, 0);
            if (c != null && !FridayAccess.str(c.getText()).equals(typed)) return "Mesaj gönderildi: @" + user;
        }
        return "Gönder'e basıldı ama gönderildiği doğrulanamadı (mesaj alanı hâlâ dolu).\n--- ekran ---\n"
            + fa.screen(15, 1500);
    }

    // ------------------------------------------------------------------ Alarm / zamanlayici

    /** "07:30", "7", "0730", "06:30, 06:40 ve 7" -> [[7,30], ...]; gecersizde null. */
    static List<int[]> parseTimes(String text) {
        List<int[]> out = new ArrayList<>();
        for (String p : text.split(",|;|\\bve\\b|\\n")) {
            p = p.trim().toLowerCase(TR).replaceFirst("^saat\\s*", "").trim();
            if (p.isEmpty()) continue;
            Matcher m = Pattern.compile("(\\d{1,2})(?:\\s*[:.\\s]\\s*(\\d{1,2}))?").matcher(p);
            Matcher m2 = Pattern.compile("(\\d{2})(\\d{2})").matcher(p);
            Matcher hit = m.matches() ? m : (m2.matches() ? m2 : null);
            if (hit == null) return null;
            int h = Integer.parseInt(hit.group(1)), mi = hit.group(2) == null ? 0 : Integer.parseInt(hit.group(2));
            if (h > 23 || mi > 59) return null;
            out.add(new int[]{h, mi});
        }
        return out.isEmpty() ? null : out;
    }

    private String alarm(String arg) {
        String times = arg, label = "";
        int bar = arg.indexOf('|');
        if (bar >= 0) { times = arg.substring(0, bar); label = arg.substring(bar + 1).trim(); }
        List<int[]> ts = parseTimes(times);
        if (ts == null) return "Saat anlaşılamadı. Örnek: '07:30' ya da '06:30, 06:40', Efendim.";
        if (!canStartUi()) return NO_OVERLAY;
        List<String> ok = new ArrayList<>();
        for (int[] t : ts) {
            Intent i = new Intent(AlarmClock.ACTION_SET_ALARM)
                .putExtra(AlarmClock.EXTRA_HOUR, t[0]).putExtra(AlarmClock.EXTRA_MINUTES, t[1])
                .putExtra(AlarmClock.EXTRA_SKIP_UI, true).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
            if (!label.isEmpty()) i.putExtra(AlarmClock.EXTRA_MESSAGE, label);
            act.startActivity(i);
            ok.add(String.format(Locale.ROOT, "%02d:%02d", t[0], t[1]));
        }
        return "Alarm kuruldu: " + String.join(", ", ok) + (label.isEmpty() ? "" : " — " + label);
    }

    private String timer(String arg) {
        double min;
        try { min = Double.parseDouble(arg.replace(',', '.').replaceAll("[^0-9.]", "")); }
        catch (NumberFormatException e) { return "Süre anlaşılamadı (dakika), Efendim."; }
        int total = (int) Math.round(min * 60);
        if (total < 1 || total > 86400) return "Süre 1 saniye ile 24 saat arasında olmalı, Efendim.";
        if (!canStartUi()) return NO_OVERLAY;
        act.startActivity(new Intent(AlarmClock.ACTION_SET_TIMER).putExtra(AlarmClock.EXTRA_LENGTH, total)
            .putExtra(AlarmClock.EXTRA_SKIP_UI, true).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK));
        int m = total / 60, s = total % 60;
        return "Zamanlayıcı kuruldu: " + m + " dk" + (s > 0 ? " " + s + " sn" : "");
    }

    // ------------------------------------------------------------------ Fener / ses / pil / parlaklik

    static boolean truthy(String v) {
        String s = v.trim().toLowerCase(TR);
        return !(s.equals("off") || s.equals("kapat") || s.equals("kapa") || s.equals("false") || s.equals("0")
            || s.equals("hayır") || s.equals("sondur") || s.equals("söndür"));
    }

    private String flashlight(String arg) {
        boolean on = arg.isEmpty() ? !torchOn : truthy(arg);
        CameraManager cm = (CameraManager) act.getSystemService(Context.CAMERA_SERVICE);
        try {
            for (String id : cm.getCameraIdList()) {
                Boolean f = cm.getCameraCharacteristics(id).get(CameraCharacteristics.FLASH_INFO_AVAILABLE);
                if (Boolean.TRUE.equals(f)) {
                    cm.setTorchMode(id, on);
                    torchOn = on;
                    return on ? "Fener açıldı." : "Fener kapandı.";
                }
            }
            return "Bu telefonda fener yok.";
        } catch (Exception e) {
            return "Fener ayarlanamadı: " + e.getMessage();
        }
    }

    static final Map<String, Integer> STREAMS = new HashMap<>();
    static {
        for (String k : new String[]{"müzik", "muzik", "medya", "music", ""}) STREAMS.put(k, AudioManager.STREAM_MUSIC);
        for (String k : new String[]{"alarm"}) STREAMS.put(k, AudioManager.STREAM_ALARM);
        for (String k : new String[]{"bildirim", "notification"}) STREAMS.put(k, AudioManager.STREAM_NOTIFICATION);
        for (String k : new String[]{"zil", "ring"}) STREAMS.put(k, AudioManager.STREAM_RING);
        for (String k : new String[]{"sistem", "system"}) STREAMS.put(k, AudioManager.STREAM_SYSTEM);
        for (String k : new String[]{"arama", "call"}) STREAMS.put(k, AudioManager.STREAM_VOICE_CALL);
    }

    /** "%50" / "yüzde 50" yuzde; duz sayi max'tan buyukse (<=100) yine yuzde; yoksa dogrudan seviye. -1 = gecersiz. */
    static int level(String level, int max) {
        String s = level.trim().toLowerCase(TR);
        boolean pct = s.contains("%") || s.contains("yüzde") || s.contains("yuzde");
        String digits = s.replaceAll("[^0-9.,]", "").replace(',', '.');
        double n;
        try { n = Double.parseDouble(digits); } catch (NumberFormatException e) { return -1; }
        if (!pct && n > max) pct = true;
        if (pct) return n > 100 ? -1 : (int) Math.round(n * max / 100.0);
        return (int) Math.round(n);
    }

    private String volume(String arg) {
        String stream = "", lv = arg.trim();
        int bar = lv.indexOf('|');
        if (bar >= 0) { stream = lv.substring(0, bar).trim().toLowerCase(TR); lv = lv.substring(bar + 1).trim(); }
        else if (STREAMS.containsKey(lv.toLowerCase(TR))) { stream = lv.toLowerCase(TR); lv = ""; }
        Integer st = STREAMS.get(stream);
        if (st == null) return "Ses kanalı: müzik, alarm, bildirim, zil, sistem ya da arama olmalı, Efendim.";
        String nm = stream.isEmpty() ? "müzik" : stream;
        AudioManager am = (AudioManager) act.getSystemService(Context.AUDIO_SERVICE);
        int max = am.getStreamMaxVolume(st);
        if (lv.isEmpty()) return nm + " sesi " + am.getStreamVolume(st) + "/" + max;
        int v = level(lv, max);
        if (v < 0) return "Seviye anlaşılamadı. Örnek: '8' ya da '%50', Efendim.";
        v = Math.min(v, max);
        try {
            am.setStreamVolume(st, v, AudioManager.FLAG_SHOW_UI);
        } catch (SecurityException e) {
            return "Ses ayarlanamadı (Rahatsız Etmeyin açık olabilir).";
        }
        return nm + " sesi " + v + "/" + max + " yapıldı.";
    }

    private String battery() {
        Intent b = act.registerReceiver(null, new IntentFilter(Intent.ACTION_BATTERY_CHANGED));
        if (b == null) return "Pil bilgisi alınamadı.";
        int lvl = b.getIntExtra(BatteryManager.EXTRA_LEVEL, -1), scale = b.getIntExtra(BatteryManager.EXTRA_SCALE, 100);
        int st = b.getIntExtra(BatteryManager.EXTRA_STATUS, -1), plug = b.getIntExtra(BatteryManager.EXTRA_PLUGGED, 0);
        int temp = b.getIntExtra(BatteryManager.EXTRA_TEMPERATURE, Integer.MIN_VALUE);
        String durum = st == BatteryManager.BATTERY_STATUS_FULL ? "dolu"
            : (st == BatteryManager.BATTERY_STATUS_CHARGING || plug != 0) ? "şarjda" : "şarjda değil";
        String out = "Pil %" + Math.round(lvl * 100f / Math.max(1, scale)) + ", " + durum;
        return temp == Integer.MIN_VALUE ? out : out + ", " + Math.round(temp / 10f) + " °C";
    }

    private String brightness(String arg) {
        String s = arg.trim().toLowerCase(TR);
        final Activity act = MainActivity.inForeground ? activity : null;
        if (act == null) return "Parlaklık yalnız FRIDAY ekranı açıkken ayarlanabilir.";
        WindowManager.LayoutParams lp = act.getWindow().getAttributes();
        if (s.isEmpty() || s.equals("auto") || s.equals("otomatik")) {
            lp.screenBrightness = WindowManager.LayoutParams.BRIGHTNESS_OVERRIDE_NONE;
            act.getWindow().setAttributes(lp);
            return "Parlaklık otomatik yapıldı (FRIDAY ekranı).";
        }
        int v = level(s, 255);
        if (v < 0 || v > 255) return "Parlaklık anlaşılamadı. Örnek: 'auto', '%50' ya da 0-255, Efendim.";
        lp.screenBrightness = Math.max(0.01f, v / 255f);
        act.getWindow().setAttributes(lp);
        return "Parlaklık " + v + "/255 yapıldı (FRIDAY açıkken geçerli).";
    }

    private String wifi() {
        ConnectivityManager cm = (ConnectivityManager) act.getSystemService(Context.CONNECTIVITY_SERVICE);
        boolean wifi = false, cell = false;
        for (Network n : cm.getAllNetworks()) {
            NetworkCapabilities nc = cm.getNetworkCapabilities(n);
            if (nc == null) continue;
            wifi |= nc.hasTransport(NetworkCapabilities.TRANSPORT_WIFI);
            cell |= nc.hasTransport(NetworkCapabilities.TRANSPORT_CELLULAR);
        }
        return wifi ? "Wi-Fi bağlı." : cell ? "Wi-Fi bağlı değil (mobil veri)." : "Wi-Fi bağlı değil.";
    }

    // ------------------------------------------------------------------ Bildirim / titresim / pano / konusma

    private String notify(String arg) {
        String title = "FRIDAY", text = arg;
        int bar = arg.indexOf('|');
        if (bar >= 0) { title = arg.substring(0, bar).trim(); text = arg.substring(bar + 1).trim(); }
        if (Build.VERSION.SDK_INT >= 33
            && act.checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED) {
            if (activity != null) activity.requestPermissions(new String[]{Manifest.permission.POST_NOTIFICATIONS}, 2);
            return "Bildirim izni yok: telefonda FRIDAY'e bildirim izni verin, sonra tekrar deneyin.";
        }
        NotificationManager nm = (NotificationManager) act.getSystemService(Context.NOTIFICATION_SERVICE);
        Notification.Builder nb;
        if (Build.VERSION.SDK_INT >= 26) {
            nm.createNotificationChannel(new NotificationChannel(CHANNEL, "FRIDAY", NotificationManager.IMPORTANCE_HIGH));
            nb = new Notification.Builder(act, CHANNEL);
        } else {
            nb = new Notification.Builder(act);
        }
        nb.setSmallIcon(R.mipmap.ic_launcher).setContentTitle(title.isEmpty() ? "FRIDAY" : title)
            .setContentText(text.isEmpty() ? " " : text).setStyle(new Notification.BigTextStyle().bigText(text))
            .setAutoCancel(true).setContentIntent(android.app.PendingIntent.getActivity(act, 5, new Intent(act, MainActivity.class),
                android.app.PendingIntent.FLAG_IMMUTABLE | android.app.PendingIntent.FLAG_UPDATE_CURRENT));
        nm.notify((int) (System.currentTimeMillis() & 0x7fffffff), nb.build());
        return "Bildirim gönderildi.";
    }

    private String vibrate(String arg) {
        int ms;
        try { ms = Integer.parseInt(arg.replaceAll("[^0-9]", "")); } catch (NumberFormatException e) { ms = 400; }
        ms = Math.max(50, Math.min(5000, ms));
        Vibrator v = (Vibrator) act.getSystemService(Context.VIBRATOR_SERVICE);
        if (v == null || !v.hasVibrator()) return "Bu telefonda titreşim yok.";
        if (Build.VERSION.SDK_INT >= 26) v.vibrate(VibrationEffect.createOneShot(ms, VibrationEffect.DEFAULT_AMPLITUDE));
        else v.vibrate(ms);
        return "Titretildi.";
    }

    private String setClipboard(String text) {
        ClipboardManager cm = (ClipboardManager) act.getSystemService(Context.CLIPBOARD_SERVICE);
        cm.setPrimaryClip(ClipData.newPlainText("FRIDAY", text));
        return "Panoya kopyalandı.";
    }

    private String getClipboard() {
        ClipboardManager cm = (ClipboardManager) act.getSystemService(Context.CLIPBOARD_SERVICE);
        if (cm == null || !cm.hasPrimaryClip() || cm.getPrimaryClip() == null || cm.getPrimaryClip().getItemCount() == 0)
            return "Pano boş (ya da FRIDAY ön planda değil).";
        CharSequence cs = cm.getPrimaryClip().getItemAt(0).coerceToText(act);
        String s = cs == null ? "" : cs.toString();
        if (s.isEmpty()) return "Pano boş.";
        return s.length() > 1500 ? s.substring(0, 1500) + " …(kısaltıldı)" : s;
    }

    private String speak(String text) {
        if (text.isEmpty()) return "Metin boş.";
        if (tts == null) {
            tts = new TextToSpeech(act, st -> {
                if (st == TextToSpeech.SUCCESS && tts != null) {
                    tts.setLanguage(TR);
                    tts.speak(text, TextToSpeech.QUEUE_ADD, null, "friday");
                }
            });
        } else {
            tts.speak(text, TextToSpeech.QUEUE_ADD, null, "friday");
        }
        return "Seslendiriliyor.";
    }
}
