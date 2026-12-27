package com.friday.app;

import android.Manifest;
import android.app.Activity;
import android.content.Intent;
import android.content.pm.PackageManager;
import android.os.Bundle;
import android.speech.RecognitionListener;
import android.speech.RecognizerIntent;
import android.speech.SpeechRecognizer;
import android.speech.tts.TextToSpeech;
import android.speech.tts.UtteranceProgressListener;

import java.util.ArrayList;
import java.util.Locale;

/**
 * Telefonda karsilikli konusma: dinle (telefonun kendi konusma tanimasi, tr-TR) -> yaziyi acik sayfadaki FRIDAY'e
 * yolla (bilgisayar ya da sunucu fark etmez) -> cevabi oku -> yeniden dinle. Ses gelmeyince konusma biter.
 * Varsayilan asistan olarak acilinca, "Hey Friday" ile uyaninca ve sunucu sayfasindaki mikrofon dugmesiyle baslar.
 * Butun cagrilar ana is parcaciginda yapilir.
 */
final class Ses implements RecognitionListener {
    interface Host {
        void heard(String text);        // taninan cumle
        void listening(boolean on);     // mikrofon acik / kapali
        void talkEnded(String why);     // konusma bitti; why bos degilse kullaniciya soylenir
    }

    private final Activity act;
    private final Host host;
    private SpeechRecognizer rec;
    private TextToSpeech tts;
    private boolean ttsReady, active;
    private String pending;

    Ses(Activity act, Host host) { this.act = act; this.host = host; }

    boolean active() { return active; }

    void start() {
        if (act.checkSelfPermission(Manifest.permission.RECORD_AUDIO) != PackageManager.PERMISSION_GRANTED) {
            host.talkEnded("Sesli konuşma için mikrofon izni gerekiyor.");
            return;
        }
        if (!SpeechRecognizer.isRecognitionAvailable(act)) {
            host.talkEnded("Bu telefonda konuşma tanıma hizmeti yok (Google uygulaması kapalı olabilir).");
            return;
        }
        active = true;
        if (tts != null) tts.stop();
        listen();
    }

    void stop() {
        if (!active) return;
        end("");
    }

    void close() {
        active = false;
        if (rec != null) { rec.destroy(); rec = null; }
        if (tts != null) { tts.shutdown(); tts = null; }
    }

    private void end(String why) {
        active = false;
        pending = null;
        if (rec != null) rec.cancel();
        if (tts != null) tts.stop();
        host.listening(false);
        host.talkEnded(why);
    }

    /** FRIDAY'in baslattigi ya da suren telefon gorusmesi: konusma sessizce biter, cevap ekranda kalir. */
    private boolean phoneCall() {
        return CallAgent.inCall(act) || android.os.SystemClock.elapsedRealtime() - CallAgent.dialedAt < 10000;
    }

    private void listen() {
        if (phoneCall()) { end(""); return; }
        if (rec == null) {
            rec = SpeechRecognizer.createSpeechRecognizer(act);
            rec.setRecognitionListener(this);
        }
        Intent i = new Intent(RecognizerIntent.ACTION_RECOGNIZE_SPEECH)
            .putExtra(RecognizerIntent.EXTRA_LANGUAGE_MODEL, RecognizerIntent.LANGUAGE_MODEL_FREE_FORM)
            .putExtra(RecognizerIntent.EXTRA_LANGUAGE, "tr-TR")
            .putExtra(RecognizerIntent.EXTRA_CALLING_PACKAGE, act.getPackageName())
            .putExtra(RecognizerIntent.EXTRA_MAX_RESULTS, 1);
        host.listening(true);
        rec.startListening(i);
    }

    /** FRIDAY'in cevabi: oku, bitince yeniden dinle. */
    void answer(String text) {
        if (!active) return;
        if (phoneCall()) { end(""); return; }
        String t = text.replaceAll("(?s)```.*?```", " Kodu ekrana yazdım. ").replaceAll("https?://\\S+", "")
            .replaceAll("[*_#`]", "").trim();
        if (t.length() > 900) t = t.substring(0, 900) + ". Devamı ekranda.";
        if (t.isEmpty()) { listen(); return; }
        if (tts == null) {
            pending = t;
            tts = new TextToSpeech(act, st -> act.runOnUiThread(() -> {
                if (tts == null) return;
                ttsReady = st == TextToSpeech.SUCCESS;
                if (!ttsReady) { if (active) end("Telefonun sesli okuma hizmeti açılamadı; cevap ekranda."); return; }
                tts.setLanguage(new Locale("tr", "TR"));
                tts.setOnUtteranceProgressListener(new UtteranceProgressListener() {
                    @Override public void onStart(String id) { }
                    @Override public void onDone(String id) { act.runOnUiThread(() -> { if (active) listen(); }); }
                    @Override public void onError(String id) { act.runOnUiThread(() -> { if (active) end(""); }); }
                });
                if (active && pending != null) say(pending);
            }));
        } else if (ttsReady) say(t);
        else pending = t;
    }

    private void say(String t) {
        pending = null;
        tts.speak(t, TextToSpeech.QUEUE_FLUSH, null, "friday-cevap");
    }

    // ------------------------------------------------------------------ RecognitionListener

    @Override public void onResults(Bundle b) {
        host.listening(false);
        if (!active) return;
        ArrayList<String> r = b.getStringArrayList(SpeechRecognizer.RESULTS_RECOGNITION);
        String t = r == null || r.isEmpty() || r.get(0) == null ? "" : r.get(0).trim();
        if (t.isEmpty()) end(""); else host.heard(t);
    }

    @Override public void onError(int e) {
        if (!active) return;
        if (e == SpeechRecognizer.ERROR_NO_MATCH || e == SpeechRecognizer.ERROR_SPEECH_TIMEOUT) end("");
        else if (e == SpeechRecognizer.ERROR_NETWORK || e == SpeechRecognizer.ERROR_NETWORK_TIMEOUT)
            end("Konuşma tanıma için internet gerekiyor.");
        else end("Konuşma tanınamadı (hata " + e + ").");
    }

    @Override public void onEndOfSpeech() { host.listening(false); }
    @Override public void onReadyForSpeech(Bundle b) { }
    @Override public void onBeginningOfSpeech() { }
    @Override public void onRmsChanged(float v) { }
    @Override public void onBufferReceived(byte[] b) { }
    @Override public void onPartialResults(Bundle b) { }
    @Override public void onEvent(int t, Bundle b) { }
}
