package com.friday.app;

import android.Manifest;
import android.content.Context;
import android.content.Intent;
import android.content.pm.PackageManager;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.speech.RecognitionListener;
import android.speech.RecognizerIntent;
import android.speech.SpeechRecognizer;
import android.speech.tts.TextToSpeech;
import android.speech.tts.UtteranceProgressListener;

import java.util.ArrayList;
import java.util.List;
import java.util.Locale;

/**
 * Telefonda karsilikli konusma: dinle (telefonun kendi konusma tanimasi, tr-TR) -> yaziyi FRIDAY'e yolla (bilgisayar ya
 * da sunucu fark etmez) -> cevabi oku -> yeniden dinle. Ses gelmeyince konusma biter.
 * "Hey Friday" / asistan paneli (AsistanActivity) ve uygulamadaki mikrofon dugmesi (MainActivity) ayni sinifi kullanir.
 * Butun cagrilar ana is parcaciginda yapilir.
 */
final class Ses implements RecognitionListener {
    interface Host {
        void heard(String text);        // taninan cumle
        void listening(boolean on);     // mikrofon acik / kapali
        void talkEnded(String why);     // konusma bitti; why bos degilse kullaniciya soylenir
        default void partial(String text) { }       // konusurken anlasilan
        default void level(float db) { }            // ses duzeyi (logo canlansin)
        default boolean listenAgain() { return true; }  // cevap okundu: yeniden dinlensin mi
    }

    static final int SPOKEN_MAX = 900;    // cevabin sesli okunan kismi (karakter)
    static volatile boolean talking;      // konusma suruyor: "Hey Friday" dinleyicisi beklesin

    private final Context ctx;
    private final Host host;
    private final Handler main = new Handler(Looper.getMainLooper());
    private SpeechRecognizer rec;
    private TextToSpeech tts;
    private boolean ttsReady, active, closing;
    private int spoken;
    private final List<String> pending = new ArrayList<>();   // null = cevap bitti
    private static final String SOR = "\u0000sor";             // pending icinde: buraya gelince mikrofonu ac
    private Soru soru;

    interface Soru { void said(String text); }   // sorunun sesli cevabi; ses gelmediyse bos

    Ses(Context ctx, Host host) { this.ctx = ctx; this.host = host; }

    boolean active() { return active; }

    void start() {
        if (ctx.checkSelfPermission(Manifest.permission.RECORD_AUDIO) != PackageManager.PERMISSION_GRANTED) {
            host.talkEnded("Sesli konuşma için mikrofon izni gerekiyor.");
            return;
        }
        if (!SpeechRecognizer.isRecognitionAvailable(ctx)) {
            host.talkEnded("Bu telefonda konuşma tanıma hizmeti yok (Google uygulaması kapalı olabilir).");
            return;
        }
        active = talking = true;
        soru = null;
        pending.clear();
        if (tts != null) tts.stop(); else openTts();  // cevap gelince hazir olsun
        listen();
    }

    void stop() {
        if (!active) return;
        end("");
    }

    void close() {
        active = false;
        closing = true;
        if (rec != null) { rec.destroy(); rec = null; }
        if (tts != null) { tts.shutdown(); tts = null; }
    }

    private void end(String why) {
        active = false;
        soru = null;
        pending.clear();
        if (rec != null) rec.cancel();
        if (tts != null) tts.stop();
        host.listening(false);
        host.talkEnded(why);
    }

    /** FRIDAY'in baslattigi ya da suren telefon gorusmesi: konusma sessizce biter, cevap ekranda kalir. */
    private boolean phoneCall() {
        return CallAgent.inCall(ctx) || android.os.SystemClock.elapsedRealtime() - CallAgent.dialedAt < 10000;
    }

    private void listen() {
        if (phoneCall()) { end(""); return; }
        spoken = 0;
        if (rec == null) {
            rec = SpeechRecognizer.createSpeechRecognizer(ctx);
            rec.setRecognitionListener(this);
        }
        Intent i = new Intent(RecognizerIntent.ACTION_RECOGNIZE_SPEECH)
            .putExtra(RecognizerIntent.EXTRA_LANGUAGE_MODEL, RecognizerIntent.LANGUAGE_MODEL_FREE_FORM)
            .putExtra(RecognizerIntent.EXTRA_LANGUAGE, "tr-TR")
            .putExtra(RecognizerIntent.EXTRA_CALLING_PACKAGE, ctx.getPackageName())
            .putExtra(RecognizerIntent.EXTRA_PARTIAL_RESULTS, true)
            .putExtra(RecognizerIntent.EXTRA_MAX_RESULTS, 1);
        host.listening(true);
        rec.startListening(i);
    }

    // ------------------------------------------------------------------ sesli cevap

    /** FRIDAY'in butun cevabi: oku, bitince yeniden dinle. */
    void answer(String text) {
        if (!active) return;
        part(text);
        finish();
    }

    /** Cevap yazilirken gelen cumleler: hepsi beklenmeden okunmaya baslar. */
    void part(String text) {
        if (!active) return;
        if (phoneCall()) { end(""); return; }
        speak(clean(text));
    }

    /** Cevap tamamlandi: son cumle okununca Host.listenAgain sorulur. */
    void finish() { if (active) speak(null); }

    /** Cevap beklenirken onay sorusu: okur, sonra bir cumle dinler. Dinlenen cumle host.heard'e degil soruyu sorana gider. */
    void ask(String question, Soru s) {
        if (!active) return;
        if (phoneCall()) { end(""); return; }
        soru = s;
        spoken = 0;
        speak(question);
        speak(SOR);
    }

    /** Soru baska yerde cevaplandi ya da suresi doldu. */
    void cancelAsk() {
        if (soru == null) return;
        soru = null;
        if (rec != null) rec.cancel();
        host.listening(false);
    }

    private boolean reply(String t) {
        Soru s = soru;
        if (s == null) return false;
        soru = null;
        s.said(t);
        return true;
    }

    /** Konusma disinda (araba modu) bir cevabi okur; mikrofon acilmaz. */
    void sayOnly(String text) {
        if (active || phoneCall()) return;
        spoken = 0;
        if (tts != null) tts.stop();
        speak(clean(text));
    }

    static String clean(String text) {
        return text.replaceAll("(?s)```.*?```", " Kodu ekrana yazdım. ").replaceAll("https?://\\S+", "")
            .replaceAll("\\[([^\\]]*)\\]\\([^)]*\\)", "$1").replaceAll("[*_#`|]", "").trim();
    }

    private void speak(String t) {
        if (tts == null) openTts();
        if (!ttsReady) { pending.add(t); return; }
        if (t == null) { tts.playSilentUtterance(1, TextToSpeech.QUEUE_ADD, "son"); return; }
        if (t.equals(SOR)) { tts.playSilentUtterance(150, TextToSpeech.QUEUE_ADD, "sor"); return; }
        if (t.isEmpty() || spoken >= SPOKEN_MAX) return;
        if (spoken + t.length() > SPOKEN_MAX) t = t.substring(0, SPOKEN_MAX - spoken) + ". Devamı ekranda.";
        spoken += t.length();
        tts.speak(t, TextToSpeech.QUEUE_ADD, null, "cevap");
    }

    private void openTts() {
        tts = new TextToSpeech(ctx, st -> main.post(() -> {
            if (closing || tts == null) return;
            ttsReady = st == TextToSpeech.SUCCESS;
            if (!ttsReady) {
                tts.shutdown();
                tts = null;
                if (active && !pending.isEmpty()) end("Telefonun sesli okuma hizmeti açılamadı; cevap ekranda.");
                return;
            }
            tts.setLanguage(new Locale("tr", "TR"));
            tts.setOnUtteranceProgressListener(new UtteranceProgressListener() {
                @Override public void onStart(String id) { }
                @Override public void onDone(String id) {
                    if (id.equals("son")) main.post(() -> spokenAll());
                    else if (id.equals("sor")) main.post(() -> { if (active && soru != null) listen(); });
                }
                @Override public void onError(String id) { main.post(() -> { if (active) end(""); }); }
            });
            List<String> wait = new ArrayList<>(pending);
            pending.clear();
            for (String p : wait) speak(p);
        }));
    }

    private void spokenAll() {
        if (!active) return;
        if (host.listenAgain()) listen(); else end("");
    }

    // ------------------------------------------------------------------ RecognitionListener

    private static String first(Bundle b) {
        ArrayList<String> r = b == null ? null : b.getStringArrayList(SpeechRecognizer.RESULTS_RECOGNITION);
        return r == null || r.isEmpty() || r.get(0) == null ? "" : r.get(0).trim();
    }

    @Override public void onResults(Bundle b) {
        host.listening(false);
        if (!active) return;
        String t = first(b);
        if (reply(t)) return;
        if (t.isEmpty()) end(""); else host.heard(t);
    }

    @Override public void onError(int e) {
        if (!active) return;
        if (e == SpeechRecognizer.ERROR_NO_MATCH || e == SpeechRecognizer.ERROR_SPEECH_TIMEOUT) {
            host.listening(false);
            if (!reply("")) end("");
        }
        else if (e == SpeechRecognizer.ERROR_NETWORK || e == SpeechRecognizer.ERROR_NETWORK_TIMEOUT)
            end("Konuşma tanıma için internet gerekiyor.");
        else end("Konuşma tanınamadı (hata " + e + ").");
    }

    @Override public void onPartialResults(Bundle b) {
        String t = first(b);
        if (active && !t.isEmpty()) host.partial(t);
    }

    @Override public void onEndOfSpeech() { host.listening(false); }
    @Override public void onRmsChanged(float v) { host.level(v); }
    @Override public void onReadyForSpeech(Bundle b) { }
    @Override public void onBeginningOfSpeech() { }
    @Override public void onBufferReceived(byte[] b) { }
    @Override public void onEvent(int t, Bundle b) { }
}
