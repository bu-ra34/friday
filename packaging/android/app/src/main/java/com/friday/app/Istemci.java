package com.friday.app;

import android.content.Context;
import android.os.Handler;
import android.os.Looper;

import org.json.JSONObject;

import java.io.BufferedReader;
import java.io.InputStreamReader;
import java.net.HttpURLConnection;
import java.net.URLEncoder;
import java.nio.charset.StandardCharsets;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;

/**
 * Konusma panelinin FRIDAY baglantisi (sayfa acmadan): olay akisini (/api/events) dinler, cumleyi /api/send ile yollar.
 * Bilgisayar acikse bilgisayara, degilse sunucuya baglanir (Sunucu.useServer; uygulamadaki secim aynen gecerli).
 * Yalniz kendi yolladigi cumlenin cevabini iletir: once kendi "user" olayi, sonra onu izleyen cevap.
 */
final class Istemci {
    interface Dinleyici {  // hepsi ana is parcaciginda
        void sentence(String text);                 // cevabin yeni cumlesi
        void answered(String text, boolean spoken); // cevabin son hali; spoken: cumleleri zaten iletildi
        void working(String what);                  // bir arac calisiyor
        void confirm(String id, String title, String text);
        void confirmDone(String id);
        void failed(String why);
    }

    private final Context ctx;
    private final Dinleyici out;
    private final Handler main = new Handler(Looper.getMainLooper());
    private final CountDownLatch ready = new CountDownLatch(1);
    private volatile HttpURLConnection stream;
    private volatile boolean closed;
    private volatile String base, token, cookie, failure;
    private volatile String mine;      // yollanan cumle; null = beklenen cevap yok
    private boolean started, spoke;    // kendi sorumuz islenmeye basladi / cevabin cumlesi iletildi (akis is parcacigi)

    Istemci(Context ctx, Dinleyici out) { this.ctx = ctx.getApplicationContext(); this.out = out; }

    /** Dinlerken baglanir: cumle bitince beklemeden gider. */
    void open() { new Thread(this::run, "friday-panel").start(); }

    private void run() {
        try {
            boolean server = Sunucu.useServer(ctx);
            String url = server ? Sunucu.url(ctx) : MainActivity.pairedUrl(ctx);
            base = MainActivity.hostOf(url);
            token = Sunucu.tokenOf(url);
            cookie = server ? Sunucu.cookie(ctx) : null;
            HttpURLConnection h = stream = Sunucu.open("GET", base + "/api/events?t=" + URLEncoder.encode(token, "UTF-8"),
                token, cookie, 10000, 60000);
            int code = h.getResponseCode();
            if (code != 200) {
                String kind = server ? LinkService.serverKind(code) : LinkService.httpKind(code);
                throw new Exception(LinkService.explain(kind)[0]);
            }
            try (BufferedReader in = new BufferedReader(new InputStreamReader(h.getInputStream(), StandardCharsets.UTF_8))) {
                for (String line; !closed && (line = in.readLine()) != null; ) {
                    if (!line.startsWith("data:")) continue;
                    event(new JSONObject(line.substring(5)));
                    ready.countDown();  // ilk olay (gecmis) geldi: kayit acildi, cevap kacmaz
                }
            }
            if (!closed && mine != null) fail("Bağlantı koptu.");
        } catch (Exception e) {
            if (closed) return;
            failure = e instanceof java.io.IOException || e.getMessage() == null ? "FRIDAY'e ulaşılamadı. İnternet bağlantınızı kontrol edin."
                : e.getMessage();
            ready.countDown();
            if (mine != null) fail(failure);
        }
    }

    private void event(JSONObject o) {
        String type = o.optString("type");
        if (type.equals("confirm")) {
            main.post(() -> out.confirm(o.optString("id"), o.optString("why") + " " + o.optString("kind"), o.optString("text")));
            return;
        }
        if (type.equals("confirm_done")) { main.post(() -> out.confirmDone(o.optString("id"))); return; }
        String m = mine;
        if (m == null) return;
        if (type.equals("user") && o.optString("text").trim().equals(m)) { started = true; spoke = false; return; }
        if (!started) return;
        if (type.equals("assistant_delta")) {
            String t = o.optString("text");
            spoke = true;
            main.post(() -> out.sentence(t));
        } else if (type.equals("assistant_end")) {
            boolean s = spoke;
            mine = null;
            started = false;
            main.post(() -> out.answered(o.optString("text"), s));
        } else if (type.equals("tool")) {
            main.post(() -> out.working(o.optString("name")));
        }
    }

    void send(String text) {
        final String t = text.trim();
        new Thread(() -> {
            try {
                if (!ready.await(15, TimeUnit.SECONDS)) { fail("FRIDAY'e ulaşılamadı."); return; }
                if (failure != null) { fail(failure); return; }
                mine = t;
                post("/api/send", new JSONObject().put("text", t));
            } catch (Exception e) {
                mine = null;
                fail("Gönderilemedi, bağlantı koptu.");
            }
        }, "friday-panel-send").start();
    }

    void answerConfirm(String id, boolean ok) {
        new Thread(() -> {
            try { post("/api/confirm", new JSONObject().put("id", id).put("ok", ok)); } catch (Exception ignored) { }
        }, "friday-panel-confirm").start();
    }

    /** Suren cevabi keser (paneldeki Durdur). */
    void cancel() {
        if (mine == null) return;
        mine = null;
        new Thread(() -> { try { post("/api/stop", new JSONObject()); } catch (Exception ignored) { } }, "friday-panel-stop").start();
    }

    private void post(String path, JSONObject body) throws Exception {
        Sunucu.http("POST", base + path, body.toString(), token, cookie, 10000, 20000, null);
    }

    private void fail(String why) { if (!closed) main.post(() -> out.failed(why)); }

    void close() {
        closed = true;
        HttpURLConnection h = stream;
        if (h != null) new Thread(h::disconnect, "friday-panel-close").start();  // ag islemi ana is parcaciginda yapilmaz
    }
}
