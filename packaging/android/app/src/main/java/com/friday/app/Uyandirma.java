package com.friday.app;

import android.Manifest;
import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.app.Service;
import android.content.Context;
import android.content.Intent;
import android.content.IntentFilter;
import android.content.SharedPreferences;
import android.content.pm.PackageManager;
import android.content.pm.ServiceInfo;
import android.content.res.AssetManager;
import android.media.AudioFormat;
import android.media.AudioManager;
import android.media.AudioRecord;
import android.media.MediaRecorder;
import android.os.BatteryManager;
import android.os.Build;
import android.os.IBinder;
import android.os.PowerManager;
import android.os.SystemClock;
import android.provider.Settings;

import org.json.JSONObject;
import org.vosk.Model;
import org.vosk.Recognizer;

import java.io.File;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;

/**
 * "Hey Friday" ile uyanma. Ses telefonda, internetsiz taninir (Vosk); hicbir ses kaydedilmez ya da gonderilmez.
 * Yalniz cumle "hey friday" ile BASLARSA uyanir: ad cumlenin icinde gecince uyanmaz.
 * Pil: sessizlikte tanima calismaz, yalniz ses seviyesi olculur; "yalniz sarjdayken" secenegi vardir.
 * Mikrofon on plan servisi: Android bunu yalniz uygulama ekrandayken baslatmaya izin verir; telefon yeniden
 * baslayinca bildirime bir kez dokunmak gerekir (BootReceiver -> remind).
 */
public class Uyandirma extends Service {
    static final String K_WAKE = "wake", OFF = "off", ON = "on", CHARGE = "charge";
    static final String ASSET = "model-en", CHANNEL = "friday_wake", ACTION_OFF = "com.friday.app.WAKE_OFF";
    static final int NOTE_ID = 8, RATE = 16000, FRAME = RATE / 10;  // 100 ms
    static final int PRE = 5, HANG = 12;                            // konusma basi payi 0,5 sn; sessizlik 1,2 sn
    private static volatile boolean held;    // konusma suruyor: mikrofon Ses'in
    private static volatile Uyandirma live;

    private volatile boolean running;
    private Thread loop;

    static String mode(Context c) { return prefs(c).getString(K_WAKE, OFF); }
    private static SharedPreferences prefs(Context c) { return c.getSharedPreferences("friday", MODE_PRIVATE); }

    /** Bu APK uyandirma modeliyle mi derlendi? */
    static boolean available(Context c) {
        try { String[] l = c.getAssets().list(ASSET); return l != null && l.length > 0; }
        catch (IOException e) { return false; }
    }

    static void setMode(Context c, String m) {
        prefs(c).edit().putString(K_WAKE, m).apply();
        if (m.equals(OFF)) c.stopService(new Intent(c, Uyandirma.class)); else start(c);
    }

    /** Uygulama ekrandayken cagrilir (Android arka plandan mikrofon servisi baslattirmaz). */
    static void start(Context c) {
        if (mode(c).equals(OFF) || live != null || !available(c)
            || c.checkSelfPermission(Manifest.permission.RECORD_AUDIO) != PackageManager.PERMISSION_GRANTED) return;
        Intent i = new Intent(c, Uyandirma.class);
        try { if (Build.VERSION.SDK_INT >= 26) c.startForegroundService(i); else c.startService(i); }
        catch (Exception ignored) { }
    }

    static void hold() { held = true; }
    static void release() { held = false; }

    /** Telefon yeniden basladi: Android izin vermedigi icin dinleme kendiliginden baslamaz, bir dokunus istenir. */
    static void remind(Context c) {
        if (mode(c).equals(OFF) || !available(c)) return;
        NotificationManager nm = (NotificationManager) c.getSystemService(NOTIFICATION_SERVICE);
        try { nm.notify(NOTE_ID, note(c, "Hey Friday kapalı", "Yeniden dinlemesi için dokunun.", MainActivity.class).build()); }
        catch (Exception ignored) { }
    }

    private static Notification.Builder note(Context c, String title, String text, Class<?> open) {
        Notification.Builder b;
        if (Build.VERSION.SDK_INT >= 26) {
            NotificationManager nm = (NotificationManager) c.getSystemService(NOTIFICATION_SERVICE);
            NotificationChannel ch = new NotificationChannel(CHANNEL, "Hey Friday", NotificationManager.IMPORTANCE_LOW);
            ch.setShowBadge(false);
            nm.createNotificationChannel(ch);
            b = new Notification.Builder(c, CHANNEL);
        } else b = new Notification.Builder(c);
        return b.setSmallIcon(R.mipmap.ic_launcher).setContentTitle(title).setContentText(text).setAutoCancel(true)
            .setContentIntent(PendingIntent.getActivity(c, 11, new Intent(c, open),
                PendingIntent.FLAG_IMMUTABLE | PendingIntent.FLAG_UPDATE_CURRENT));
    }

    @Override public IBinder onBind(Intent i) { return null; }

    @Override
    @SuppressWarnings("deprecation")
    public int onStartCommand(Intent intent, int flags, int id) {
        if (intent != null && ACTION_OFF.equals(intent.getAction())) { setMode(this, OFF); stopSelf(); return START_NOT_STICKY; }
        PendingIntent off = PendingIntent.getService(this, 12, new Intent(this, Uyandirma.class).setAction(ACTION_OFF),
            PendingIntent.FLAG_IMMUTABLE | PendingIntent.FLAG_UPDATE_CURRENT);
        Notification n = note(this, "Hey Friday açık", mode(this).equals(CHARGE)
                ? "Telefon şarjdayken \"Hey Friday\" deyince dinler. Ses telefondan çıkmaz."
                : "\"Hey Friday\" deyince dinler. Ses telefondan çıkmaz.", MainActivity.class)
            .addAction(new Notification.Action.Builder(0, "Kapat", off).build()).setOngoing(true).build();
        try {
            if (Build.VERSION.SDK_INT >= 30) startForeground(NOTE_ID, n, ServiceInfo.FOREGROUND_SERVICE_TYPE_MICROPHONE);
            else startForeground(NOTE_ID, n);
        } catch (Exception e) {  // Android 14: uygulama ekranda degilken mikrofon servisi baslayamaz
            stopSelf();
            return START_NOT_STICKY;
        }
        if (loop == null) {
            live = this;
            running = true;
            loop = new Thread(this::run, "friday-wake");
            loop.start();
        }
        return START_NOT_STICKY;
    }

    @Override
    public void onDestroy() {
        running = false;
        if (live == this) live = null;
        if (loop != null) loop.interrupt();
        super.onDestroy();
    }

    // ------------------------------------------------------------------ dinleme

    /** Cumle "hey friday" ile basliyor mu? Model yalniz bu iki sozcugu ve [unk]'u (baska her sey) yazar. */
    static boolean isWake(String heard) {
        return heard != null && (heard.trim() + " ").startsWith("hey friday ");
    }

    private boolean mayListen() {
        if (held) return false;
        AudioManager am = (AudioManager) getSystemService(AUDIO_SERVICE);
        if (am != null && am.getMode() != AudioManager.MODE_NORMAL) return false;  // telefon gorusmesi
        if (!mode(this).equals(CHARGE)) return true;
        Intent b = registerReceiver(null, new IntentFilter(Intent.ACTION_BATTERY_CHANGED));
        return b != null && b.getIntExtra(BatteryManager.EXTRA_PLUGGED, 0) != 0;
    }

    private void run() {
        PowerManager.WakeLock wl = ((PowerManager) getSystemService(POWER_SERVICE))
            .newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "friday:wake");
        wl.setReferenceCounted(false);
        try (Model model = new Model(unpack().getPath());
             Recognizer rec = new Recognizer(model, RATE, "[\"hey friday\", \"[unk]\"]")) {
            while (running) {
                if (!mayListen()) { if (wl.isHeld()) wl.release(); Thread.sleep(1500); continue; }
                wl.acquire(6 * 60 * 60 * 1000L);
                if (listen(rec)) wake();
            }
        } catch (InterruptedException ignored) {
        } catch (Throwable t) {
            android.util.Log.e("friday", "uyandirma durdu", t);
        } finally {
            if (wl.isHeld()) wl.release();
            stopSelf();
        }
    }

    /** Mikrofonu acip dinler. true = "hey friday" duyuldu; false = dinleme gecici olarak birakilmali. */
    private boolean listen(Recognizer rec) throws InterruptedException {
        int min = AudioRecord.getMinBufferSize(RATE, AudioFormat.CHANNEL_IN_MONO, AudioFormat.ENCODING_PCM_16BIT);
        AudioRecord mic;
        try {
            mic = new AudioRecord(MediaRecorder.AudioSource.VOICE_RECOGNITION, RATE, AudioFormat.CHANNEL_IN_MONO,
                AudioFormat.ENCODING_PCM_16BIT, Math.max(min, FRAME * 2 * 10));
        } catch (SecurityException e) { throw new InterruptedException(); }  // mikrofon izni geri alindi
        try {
            if (mic.getState() != AudioRecord.STATE_INITIALIZED) { Thread.sleep(3000); return false; }
            mic.startRecording();
            short[][] pre = new short[PRE][FRAME];
            int n = 0, quiet = 0, seen = 0;
            boolean speech = false;
            double floor = 200;
            long check = SystemClock.elapsedRealtime();
            while (running) {
                short[] f = pre[n++ % PRE];
                int got = 0;
                while (got < FRAME) {
                    int r = mic.read(f, got, FRAME - got);
                    if (r <= 0) { Thread.sleep(1000); return false; }
                    got += r;
                }
                double sum = 0;
                for (short v : f) sum += (double) v * v;
                double rms = Math.sqrt(sum / FRAME);
                boolean loud = rms > Math.max(150, floor * 2.2);
                if (!loud) floor = Math.max(30, floor * 0.95 + rms * 0.05);
                else floor = Math.min(floor * 1.005, 4000);  // surekli gurultu zamanla tabana karisir
                if (loud && !speech) {
                    speech = true;
                    seen = 0;
                    rec.reset();
                    for (int i = Math.max(0, n - PRE); i < n - 1; i++) rec.acceptWaveForm(pre[i % PRE], FRAME);
                }
                if (speech) {
                    quiet = loud ? 0 : quiet + 1;
                    boolean end = rec.acceptWaveForm(f, FRAME);
                    String t = end ? text(rec.getResult(), "text") : text(rec.getPartialResult(), "partial");
                    seen = isWake(t) ? seen + 1 : 0;
                    if (seen >= 3 || end && seen > 0) return true;  // 0,3 sn ayni sonuc ya da cumle bitti
                    if (end && quiet > 0) speech = false;
                    if (quiet >= HANG) {
                        speech = false;
                        if (isWake(text(rec.getFinalResult(), "text"))) return true;
                    }
                } else if (SystemClock.elapsedRealtime() - check > 2000) {
                    check = SystemClock.elapsedRealtime();
                    if (!mayListen()) return false;
                }
                if (held) return false;
            }
            return false;
        } finally {
            try { mic.stop(); } catch (Exception ignored) { }
            mic.release();
        }
    }

    private static String text(String json, String key) {
        try { return new JSONObject(json).optString(key, ""); } catch (Exception e) { return ""; }
    }

    private void wake() {
        hold();  // mikrofon bosalsin; konusma bitince panel (AsistanActivity) birakir
        Intent i = new Intent(this, AsistanActivity.class).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
        if (MainActivity.inForeground || Build.VERSION.SDK_INT < 29 || Settings.canDrawOverlays(this)) startActivity(i);
        else {  // "diger uygulamalarin uzerinde goster" izni yok: arka plandan ekran acilamaz
            NotificationManager nm = (NotificationManager) getSystemService(NOTIFICATION_SERVICE);
            nm.notify(NOTE_ID + 1, note(this, "FRIDAY sizi duydu", "Konuşmak için dokunun.", AsistanActivity.class).build());
        }
        final long until = SystemClock.elapsedRealtime() + 20000;  // ekran hic acilmadiysa dinlemeye geri don
        new Thread(() -> {
            while (SystemClock.elapsedRealtime() < until) SystemClock.sleep(500);
            if (!Ses.talking && !AsistanActivity.visible) release();
        }, "friday-wake-wait").start();
    }

    // ------------------------------------------------------------------ model

    private File unpack() throws IOException {
        File dir = new File(getFilesDir(), ASSET + "-" + BuildConfig.VERSION_CODE), done = new File(dir, ".tamam");
        if (done.exists()) return dir;
        File[] old = getFilesDir().listFiles((d, n) -> n.startsWith(ASSET + "-"));
        if (old != null) for (File f : old) delete(f);
        copy(getAssets(), ASSET, dir);
        if (!done.createNewFile()) throw new IOException("model yazilamadi");
        return dir;
    }

    private static void copy(AssetManager am, String from, File to) throws IOException {
        String[] kids = am.list(from);
        if (kids == null || kids.length == 0) {
            try (InputStream in = am.open(from); OutputStream out = new FileOutputStream(to)) {
                byte[] buf = new byte[65536];
                for (int n; (n = in.read(buf)) > 0; ) out.write(buf, 0, n);
            }
            return;
        }
        if (!to.isDirectory() && !to.mkdirs()) throw new IOException("klasor acilamadi: " + to);
        for (String k : kids) copy(am, from + "/" + k, new File(to, k));
    }

    private static void delete(File f) {
        File[] kids = f.listFiles();
        if (kids != null) for (File k : kids) delete(k);
        if (!f.delete()) f.deleteOnExit();
    }
}
