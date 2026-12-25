package com.friday.app;

import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.app.Service;
import android.content.Context;
import android.content.Intent;
import android.content.SharedPreferences;
import android.content.pm.PackageManager;
import android.content.pm.ServiceInfo;
import android.net.ConnectivityManager;
import android.net.Network;
import android.net.NetworkCapabilities;
import android.net.NetworkRequest;
import android.net.Uri;
import android.os.Build;
import android.os.IBinder;
import android.os.PowerManager;
import android.os.SystemClock;

import org.json.JSONArray;
import org.json.JSONObject;

import java.net.HttpURLConnection;
import java.net.URLEncoder;
import java.util.ArrayList;
import java.util.List;
import java.util.Locale;
import java.util.UUID;

/**
 * Arka plan baglantisi: uygulama kapali / ekran kilitliyken de PC'deki FRIDAY'in telefon komutlarini alir.
 * Dusuk oncelikli kalici bildirimle (FRIDAY bagli) on plan servisi; dongu: GET /api/phone/poll (PC <=25 sn bekletir)
 * -> her komutu PhoneActions ile calistir -> POST /api/phone/result. Hata olursa artan bekleme (2..60 sn).
 * Eslesme adresi ve anahtar MainActivity ile ayni yerde (prefs "friday" / "url").
 * Ag degisince (Wi-Fi <-> mobil veri, Tailscale VPN acildi/kapandi) bekleyen yoklama kesilir ve beklemeden yeniden
 * baglanilir: eski aga bagli kalmis soket 40 sn takilmaz. Hata turu bildirimde Turkce anlatilir (Tailscale kapali /
 * bilgisayar kapali-uykuda / FRIDAY kapali / esleştirme gecersiz).
 */
public class LinkService extends Service {
    static final String CHANNEL = "friday_link";
    static final int NOTE_ID = 7;
    static final int CONNECT_MS = 10000;
    static final int POLL_READ_MS = 40000;  // PC yoklamayi <=25 sn bekletir; bundan uzun sessizlik = kopuk baglanti
    static final long SETTLE_MS = 3000;     // kayit aninda gelen "ag var" geri cagrilari yok sayilir

    private volatile boolean running;
    private Thread loop;
    private PhoneActions phone;
    private volatile HttpURLConnection current;
    private final Object wake = new Object();
    private volatile boolean kicked;   // ag degisti: beklemeyi kes, hemen yeniden baglan
    private volatile long watchSince;
    private final List<ConnectivityManager.NetworkCallback> callbacks = new ArrayList<>();
    static final String ACTION_TOGGLE = "com.friday.app.TOGGLE_ANSWER";
    private static volatile LinkService live;
    private android.content.BroadcastReceiver dndWatch;
    private String lastNote = "FRIDAY bağlı", lastText = "Bilgisayardan telefon komutları alınıyor.";

    /** "Aramalari FRIDAY cevaplasin" telefonda degisti: bildirimi guncelle, bekleyen yoklamayi kesip PC'ye hemen bildir. */
    static void refresh(Context c) {
        LinkService s = live;
        if (s == null) return;
        s.status(s.lastNote, s.lastText);
        s.kicked = true;
        HttpURLConnection h = s.current;
        if (h != null && !h.getDoOutput()) {
            try { h.disconnect(); } catch (Exception ignored) { }
        }
        synchronized (s.wake) { s.wake.notifyAll(); }
    }

    /** Eslesmis ise servisi baslatir (MainActivity, acilis alicisi). */
    static void start(Context c) {
        if (MainActivity.pairedUrl(c).isEmpty() && !Sunucu.paired(c)) return;
        Intent i = new Intent(c, LinkService.class);
        try {
            if (Build.VERSION.SDK_INT >= 26) c.startForegroundService(i); else c.startService(i);
        } catch (Exception ignored) { }  // Android 12+ arka plandan baslatma kisiti: uygulama acilinca tekrar denenir
    }

    static void stop(Context c) { c.stopService(new Intent(c, LinkService.class)); }

    /** Bu telefonun kalici kimligi (PC birden cok yoklayani ayirir). */
    static String deviceId(Context c) {
        SharedPreferences p = c.getSharedPreferences("friday", MODE_PRIVATE);
        String id = p.getString("cid", "");
        if (id.isEmpty()) {
            id = "svc-" + UUID.randomUUID().toString().replace("-", "").substring(0, 16);
            p.edit().putString("cid", id).apply();
        }
        return id;
    }

    @Override
    public IBinder onBind(Intent i) { return null; }

    @Override
    public int onStartCommand(Intent intent, int flags, int startId) {
        live = this;
        // bildirimdeki "Aramalari FRIDAY cevaplasin" dugmesi: acik (elle ya da Rahatsiz Etme) ise kapat, degilse ac
        if (intent != null && ACTION_TOGGLE.equals(intent.getAction())) CallAgent.setAnswer(this, !CallAgent.busyNow(this));
        watchDnd();
        Notification n = note(lastNote, lastText);
        if (Build.VERSION.SDK_INT >= 34) startForeground(NOTE_ID, n, ServiceInfo.FOREGROUND_SERVICE_TYPE_SPECIAL_USE);
        else startForeground(NOTE_ID, n);
        boolean pc = !MainActivity.pairedUrl(this).isEmpty(), srv = Sunucu.paired(this);
        if (!pc && !srv) { stopSelf(); return START_NOT_STICKY; }
        running = true;
        if (phone == null) phone = new PhoneActions(getApplicationContext(), null);
        if (pc && (loop == null || !loop.isAlive())) {
            loop = new Thread(this::pollLoop, "friday-link");
            loop.start();
        }
        if (srv && (srvLoop == null || !srvLoop.isAlive())) {
            srvLoop = new Thread(this::serverLoop, "friday-srv");
            srvLoop.start();
        }
        watchNetwork();
        return START_STICKY;
    }

    @Override
    public void onDestroy() {
        running = false;
        if (live == this) live = null;
        if (dndWatch != null) { try { unregisterReceiver(dndWatch); } catch (Exception ignored) { } dndWatch = null; }
        unwatchNetwork();
        for (HttpURLConnection c : new HttpURLConnection[]{current, srvCurrent}) if (c != null) c.disconnect();
        if (loop != null) loop.interrupt();
        if (srvLoop != null) srvLoop.interrupt();
        if (phone != null) phone.close();
        super.onDestroy();
    }

    /** Rahatsiz Etme acilip kapaninca: bildirimdeki durum guncellensin ve PC hemen ogrensin. */
    private void watchDnd() {
        if (dndWatch != null) return;
        dndWatch = new android.content.BroadcastReceiver() {
            @Override public void onReceive(Context c, Intent i) { refresh(c); }
        };
        try {
            registerReceiver(dndWatch, new android.content.IntentFilter(NotificationManager.ACTION_INTERRUPTION_FILTER_CHANGED));
        } catch (Exception e) { dndWatch = null; }
    }

    // ------------------------------------------------------------------ Ag degisimi

    /** Fiziksel ag (Wi-Fi / mobil) ve VPN (Tailscale) gelip gidince yoklamayi hemen yeniler. */
    private void watchNetwork() {
        if (!callbacks.isEmpty()) return;
        ConnectivityManager cm = (ConnectivityManager) getSystemService(CONNECTIVITY_SERVICE);
        if (cm == null) return;
        watchSince = SystemClock.elapsedRealtime();
        NetworkRequest physical = new NetworkRequest.Builder()
            .addCapability(NetworkCapabilities.NET_CAPABILITY_INTERNET).build();  // varsayilan: NOT_VPN
        NetworkRequest vpn = new NetworkRequest.Builder().addTransportType(NetworkCapabilities.TRANSPORT_VPN)
            .removeCapability(NetworkCapabilities.NET_CAPABILITY_NOT_VPN).build();
        for (NetworkRequest r : new NetworkRequest[]{physical, vpn}) {
            ConnectivityManager.NetworkCallback cb = new ConnectivityManager.NetworkCallback() {
                @Override public void onAvailable(Network n) { kick(); }
                @Override public void onLost(Network n) { kick(); }
            };
            try { cm.registerNetworkCallback(r, cb); callbacks.add(cb); } catch (Exception ignored) { }
        }
    }

    private void unwatchNetwork() {
        ConnectivityManager cm = (ConnectivityManager) getSystemService(CONNECTIVITY_SERVICE);
        for (ConnectivityManager.NetworkCallback cb : callbacks) {
            try { if (cm != null) cm.unregisterNetworkCallback(cb); } catch (Exception ignored) { }
        }
        callbacks.clear();
    }

    /** Bekleyen yoklamayi keser (eski aga bagli soket) ve bekleme suresini sifirlayip hemen yeniden dener. */
    private void kick() {
        if (SystemClock.elapsedRealtime() - watchSince < SETTLE_MS) return;
        kicked = srvKicked = true;
        for (HttpURLConnection c : new HttpURLConnection[]{current, srvCurrent}) {
            if (c != null && !c.getDoOutput()) {  // yalniz yoklama; komut cevabi (POST) yarida kesilmesin
                try { c.disconnect(); } catch (Exception ignored) { }
            }
        }
        synchronized (wake) { wake.notifyAll(); }
    }

    // ------------------------------------------------------------------ Hata turleri (bildirim + MainActivity hata ekrani)

    static boolean tailscaleInstalled(Context c) {
        try { c.getPackageManager().getPackageInfo(MainActivity.TS_PKG, 0); return true; }
        catch (PackageManager.NameNotFoundException e) { return false; }
    }

    static boolean vpnActive(Context c) {
        try {
            ConnectivityManager cm = (ConnectivityManager) c.getSystemService(CONNECTIVITY_SERVICE);
            for (Network n : cm.getAllNetworks()) {
                NetworkCapabilities nc = cm.getNetworkCapabilities(n);
                if (nc != null && nc.hasTransport(NetworkCapabilities.TRANSPORT_VPN)) return true;
            }
        } catch (Exception ignored) { }
        return false;
    }

    /** Tailscale'i acar; kurulu degilse Play Store sayfasi. */
    static Intent tailscaleIntent(Context c) {
        Intent i = c.getPackageManager().getLaunchIntentForPackage(MainActivity.TS_PKG);
        if (i == null) i = new Intent(Intent.ACTION_VIEW,
            Uri.parse("https://play.google.com/store/apps/details?id=" + MainActivity.TS_PKG));
        return i.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
    }

    /** Baglanilamadiginda (HTTP cevabi yok) neden: ts_missing / ts_off / pc_off. Tailscale disi adreste hep pc_off. */
    static String netKind(Context c, String url) {
        String h = Uri.parse(url == null ? "" : url).getHost();
        if (h == null || !h.toLowerCase(Locale.ROOT).endsWith(".ts.net")) return "pc_off";
        if (!tailscaleInstalled(c)) return "ts_missing";
        if (!vpnActive(c)) return "ts_off";
        return "pc_off";  // VPN acik ama bilgisayar cevap vermiyor: kapali / uykuda / PC'de Tailscale kapali
    }

    static String httpKind(int code) {
        if (code == 401 || code == 403) return "auth";
        if (code == 404) return "old";
        if (code == 502 || code == 503 || code == 504) return "friday_off";  // tailscale serve var, FRIDAY yok
        return "pc_off";
    }

    /** Sunucudaki FRIDAY'in cevabi: anahtarsiz / silinmis cihaz 404 ya da 403 alir. */
    static String serverKind(int code) { return code == 403 || code == 401 || code == 404 ? "srv_auth" : "srv_off"; }

    /** {baslik, aciklama} */
    static String[] explain(String kind) {
        switch (kind) {
            case "srv_auth": return new String[]{"Sunucu bu telefonu tanımadı",
                "Telefonun kaydı sunucudan silinmiş ya da anahtar değişmiş. Sunucuda yeni bir eşleme bağlantısı üretip "
                    + "(friday-sunucu esle) yeniden bağlanın."};
            case "srv_off": return new String[]{"Sunucudaki FRIDAY şu an kapalı",
                "Sunucu açık ama FRIDAY cevap vermiyor. Aynı sunucudaki site yoğunsa FRIDAY kendini kısa süre durdurur, sonra "
                    + "kendiliğinden açılır. Birkaç dakika sonra yeniden deneyin."};
            case "srv_net": return new String[]{"Sunucuya ulaşılamadı", "Telefonun internet bağlantısını kontrol edin."};
            case "auth": return new String[]{"Eşleştirme geçersiz",
                "Bilgisayar bu telefonu tanımadı; bağlantı kodu eskimiş olabilir. Uygulamayı açıp yeniden eşleştirin "
                    + "(bilgisayarda Komut Merkezi > Telefon > QR Kodu Göster)."};
            case "old": return new String[]{"Bilgisayardaki FRIDAY eski",
                "Arka plan bağlantısı için bilgisayarda FRIDAY'i güncelleyin."};
            case "friday_off": return new String[]{"FRIDAY bilgisayarda çalışmıyor",
                "Bilgisayar açık ve Tailscale bağlı, ama FRIDAY kapalı. Bilgisayarda FRIDAY'i başlatın; telefon kendiliğinden bağlanır."};
            case "ts_off": return new String[]{"Tailscale kapalı",
                "Telefon bilgisayara Tailscale ile ulaşır; Tailscale'i açıp bağlanın. Hep açık kalsın diye: Ayarlar > "
                    + "Ağ (Bağlantılar) > VPN > Tailscale > \"Her zaman açık VPN\"."};
            case "ssl": return new String[]{"Güvenli bağlantı kurulamadı",
                "Sertifika doğrulanamadı. Telefonun tarih ve saatini kontrol edin; sürerse bilgisayarda telefon_bagla.bat'ı "
                    + "yeniden çalıştırın."};
            case "ts_missing": return new String[]{"Tailscale yüklü değil",
                "Telefonun bilgisayara ulaşması için Tailscale gerekli: yükleyip bilgisayardakiyle aynı hesapla giriş yapın."};
            default: return new String[]{"Bilgisayar kapalı ya da uykuda",
                "Tailscale açık ama bilgisayar cevap vermiyor. Bilgisayarı açın / uyandırın ve orada Tailscale'in bağlı "
                    + "olduğundan emin olun (telefon_bagla.bat --kontrol). Yeniden deneniyor."};
        }
    }

    private Notification note(String title, String text) { return note(title, text, null); }

    private Notification note(String title, String text, Intent tap) {
        if (tap == null) { lastNote = title; lastText = text; }
        NotificationManager nm = (NotificationManager) getSystemService(NOTIFICATION_SERVICE);
        Notification.Builder b;
        if (Build.VERSION.SDK_INT >= 26) {
            NotificationChannel ch = new NotificationChannel(CHANNEL, "FRIDAY bağlantısı", NotificationManager.IMPORTANCE_LOW);
            ch.setShowBadge(false);
            nm.createNotificationChannel(ch);
            b = new Notification.Builder(this, CHANNEL);
        } else {
            b = new Notification.Builder(this).setPriority(Notification.PRIORITY_LOW);
        }
        PendingIntent open = PendingIntent.getActivity(this, tap == null ? 0 : 1,
            tap == null ? new Intent(this, MainActivity.class) : tap,
            PendingIntent.FLAG_IMMUTABLE | PendingIntent.FLAG_UPDATE_CURRENT);
        boolean on = CallAgent.busyNow(this);
        String line = "Aramaları FRIDAY cevaplasın: " + CallAgent.reason(this);
        PendingIntent toggle = PendingIntent.getService(this, 2,
            new Intent(this, LinkService.class).setAction(ACTION_TOGGLE),
            PendingIntent.FLAG_IMMUTABLE | PendingIntent.FLAG_UPDATE_CURRENT);
        @SuppressWarnings("deprecation")
        Notification.Action act = new Notification.Action.Builder(0,
            on ? "Kapat: aramaları ben cevaplarım" : "Aç: aramaları FRIDAY cevaplasın", toggle).build();
        return b.setSmallIcon(R.mipmap.ic_launcher).setContentTitle(title).setContentText(line)
            .setSubText(on ? "Aramalar: FRIDAY" : "Aramalar: siz")
            .setStyle(new Notification.BigTextStyle().bigText(line + "\n" + text))
            .addAction(act)
            .setContentIntent(open).setOngoing(true).build();
    }

    private void status(String title, String text) { status(title, text, null); }

    private void status(String title, String text, Intent tap) {
        NotificationManager nm = (NotificationManager) getSystemService(NOTIFICATION_SERVICE);
        nm.notify(NOTE_ID, note(title, text, tap));
    }

    /** Hata turunu bildirimde gosterir; Tailscale kapali / yuklu degilse dokununca Tailscale (ya da Play Store) acilir. */
    private void problem(String kind) {
        String[] e = explain(kind);
        pcProblem = kind;
        if (srvOk) { status("FRIDAY sunucudan bağlı", e[0] + ". Bilgisayar açılınca ona geçilir."); return; }
        if (kind.equals("ts_off") || kind.equals("ts_missing"))
            status(e[0] + (kind.equals("ts_off") ? " — açmak için dokunun" : " — yüklemek için dokunun"), e[1],
                tailscaleIntent(this));
        else status("FRIDAY: " + e[0], e[1]);
    }

    // ------------------------------------------------------------------ Sunucudaki FRIDAY (bilgisayardan bagimsiz ikinci yoklama)

    private Thread srvLoop;
    private volatile HttpURLConnection srvCurrent;
    private volatile boolean srvOk, srvKicked;
    private volatile String pcProblem = "";   // bilgisayar baglantisinin son hatasi ("" = bagli ya da hic denenmedi)

    /** Sunucu telefona komut (alarm, mesaj...) ve bildirim (hatirlatma) yollar. "Aramalari FRIDAY cevaplasin" anahtari
     *  sunucuya sorulmaz: sahibi telefondur, bilgisayarla esitlenir. */
    private void serverLoop() {
        int backoff = 0;
        String shown = "";
        while (running) {
            srvKicked = false;
            if (!Sunucu.paired(this)) return;
            String base = Sunucu.base(this), token = Sunucu.token(this), cookie = Sunucu.cookie(this);
            try {
                String owner = CallAgent.prefs(this).getString(SmsAgent.K_OWNER, "");
                JSONObject got = new JSONObject(Sunucu.http("GET", base + "/api/phone/poll?cid=" + URLEncoder.encode(deviceId(this), "UTF-8")
                    + "&t=" + URLEncoder.encode(token, "UTF-8") + "&owner=" + URLEncoder.encode(owner, "UTF-8"),
                    null, token, cookie, CONNECT_MS, POLL_READ_MS, h -> srvCurrent = h));
                backoff = 0;
                if (!shown.equals("ok")) {
                    shown = "ok";
                    srvOk = true;
                    if (MainActivity.pairedUrl(this).isEmpty()) status("FRIDAY sunucudan bağlı", "Telefon komutları sunucudaki FRIDAY'den alınıyor.");
                    else if (!pcProblem.isEmpty()) problem(pcProblem);
                }
                JSONArray cmds = got.optJSONArray("cmds");
                for (int i = 0; cmds != null && i < cmds.length() && running; i++) execute(cmds.getJSONObject(i), base, token, cookie);
            } catch (Exception e) {
                if (!running) return;
                if (srvKicked) continue;
                String k = e instanceof HttpError ? serverKind(((HttpError) e).code) : "srv_net";
                backoff = k.equals("srv_auth") ? 300 : backoff == 0 ? 3 : Math.min(60, backoff * 2);
                if (!shown.equals(k) && (backoff >= 12)) {
                    shown = k;
                    srvOk = false;
                    String[] t = explain(k);
                    if (MainActivity.pairedUrl(this).isEmpty() || k.equals("srv_auth") && !pcProblem.isEmpty()) status("FRIDAY: " + t[0], t[1]);
                    else if (!pcProblem.isEmpty()) problem(pcProblem);
                }
                synchronized (wake) {
                    if (srvKicked || !running) continue;
                    try { wake.wait(backoff * 1000L); } catch (InterruptedException ignored) { }
                }
            }
        }
    }

    // ------------------------------------------------------------------ Uzun yoklama dongusu

    private void pollLoop() {
        int backoff = 0, fails = 0;
        String shown = "";
        while (running) {
            if (kicked) { kicked = false; backoff = 0; fails = 0; }
            String paired = MainActivity.pairedUrl(this);
            if (paired.isEmpty()) { if (!Sunucu.paired(this)) stopSelf(); return; }
            Uri u = Uri.parse(paired);
            String base = MainActivity.hostOf(paired), token = u.getQueryParameter("t");
            try {
                if (base.isEmpty() || token == null || token.isEmpty()) throw new HttpError(403);
                int seq = CallAgent.prefs(this).getInt(CallAgent.K_SEQ, 0);
                String url = base + "/api/phone/poll?t=" + URLEncoder.encode(token, "UTF-8")
                    + "&cid=" + URLEncoder.encode(deviceId(this), "UTF-8") + CallAgent.syncQuery(this);
                JSONObject got = new JSONObject(Sunucu.http("GET", url, null, null, null, CONNECT_MS, POLL_READ_MS, h -> current = h));
                if (CallAgent.adopt(this, got.optJSONObject("answer"), seq)) status(lastNote, lastText);
                if (!shown.equals("ok")) {
                    pcProblem = "";
                    status("FRIDAY bağlı", "Bilgisayardan telefon komutları alınıyor.");
                    shown = "ok";
                }
                backoff = 0;
                fails = 0;
                rememberProfile(got);
                JSONArray cmds = got.optJSONArray("cmds");
                for (int i = 0; cmds != null && i < cmds.length() && running; i++) execute(cmds.getJSONObject(i), base, token, null);
            } catch (Exception e) {
                if (!running) return;
                if (kicked) continue;  // ag degisti, yoklamayi biz kestik: hata sayilmaz, hemen yeniden
                String k = e instanceof HttpError ? httpKind(((HttpError) e).code) : netKind(this, paired);
                fails++;
                if (k.equals("auth") || k.equals("old")) backoff = 60;
                else backoff = backoff == 0 ? 2 : Math.min(60, backoff * 2);
                // ag kopmalari gecici olabilir (Wi-Fi -> mobil): ust uste 3. hatada soyle; HTTP cevaplari kesin, hemen
                if (!shown.equals(k) && (e instanceof HttpError || fails >= 3)) { problem(k); shown = k; }
                pause(backoff);
            }
        }
    }

    /** PC'nin verdigi sahip adi ve mesgul SMS metni (SmsAgent; PC kapaliyken de dogru metin gitsin). */
    private void rememberProfile(JSONObject got) {
        String owner = got.optString("owner", ""), text = got.optString("sms_text", ""),
            missed = got.optString("missed_text", "");
        if (owner.isEmpty() && text.isEmpty()) return;
        android.content.SharedPreferences p = getSharedPreferences("friday", MODE_PRIVATE);
        if (owner.equals(p.getString(SmsAgent.K_OWNER, "")) && text.equals(p.getString(SmsAgent.K_SMS_TEXT, ""))
            && missed.equals(p.getString(SmsAgent.K_MISSED_TEXT, ""))) return;
        p.edit().putString(SmsAgent.K_OWNER, owner).putString(SmsAgent.K_SMS_TEXT, text)
            .putString(SmsAgent.K_MISSED_TEXT, missed).apply();
    }

    private void execute(JSONObject cmd, String base, String token, String cookie) {
        String id = cmd.optString("id", "");
        if (id.isEmpty()) return;
        PowerManager pm = (PowerManager) getSystemService(POWER_SERVICE);
        PowerManager.WakeLock wl = pm.newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "friday:cmd");
        wl.acquire(60000);
        try {
            String result;
            byte[][] image = {null};
            try { synchronized (phone) { result = phone.run(cmd.optString("action", ""), cmd.optString("arg", ""), image); } }
            catch (Throwable t) { result = "Hata: " + t.getClass().getSimpleName() + ": " + t.getMessage(); }
            JSONObject body = new JSONObject().put("id", id).put("result", result == null ? "" : result);
            if (image[0] != null) body.put("image", android.util.Base64.encodeToString(image[0], android.util.Base64.NO_WRAP));
            for (int tries = 0; tries < 3; tries++) {  // cevap kaybolmasin; komut tekrar CALISTIRILMAZ, sadece cevap
                try {
                    Sunucu.http("POST", base + "/api/phone/result", body.toString(), token, cookie, CONNECT_MS, 15000, null);
                    break;
                }
                catch (HttpError e) {  // 404: PC artik beklemiyor; 502/503: FRIDAY yeniden basliyor olabilir
                    if (e.code < 500) break;
                    sleep(2);
                }
                catch (Exception e) { sleep(1); }
            }
        } catch (Exception ignored) {
        } finally {
            if (wl.isHeld()) wl.release();
        }
    }

    static final class HttpError extends Exception {
        final int code;
        HttpError(int code) { super("HTTP " + code); this.code = code; }
    }

    private void sleep(int sec) {
        try { Thread.sleep(sec * 1000L); } catch (InterruptedException ignored) { }
    }

    /** sec kadar bekler; ag degisirse (kick) hemen doner. */
    private void pause(int sec) {
        synchronized (wake) {
            if (kicked || !running) return;
            try { wake.wait(sec * 1000L); } catch (InterruptedException ignored) { }
        }
    }
}
