package com.friday.app;

import android.accessibilityservice.AccessibilityService;
import android.graphics.Bitmap;
import android.graphics.Color;
import android.hardware.HardwareBuffer;
import android.os.Build;
import android.os.SystemClock;
import android.view.Display;

import java.io.ByteArrayOutputStream;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;

/**
 * Ekran goruntusu: metin listesi bos ya da eksik kalinca FRIDAY ekranin kendisine bakar. Yalniz bir "screen" komutu
 * calisirken alinir, telefona kaydedilmez. Erisilebilirlik hizmeti gerekir (Android 11+); goruntuyu engelleyen
 * uygulamalarda (banka gibi) ekran siyah gelir ve gonderilmez.
 */
final class Goruntu {
    static final int EDGE = 1568, QUALITY = 80;

    private Goruntu() { }

    /** out[0] = JPEG. null = tamam, degilse alinamama nedeni. Arka plan is parcaciginda. */
    static String al(AccessibilityService s, byte[][] out) {
        if (Build.VERSION.SDK_INT < 30) return "Android 11 ya da yenisi gerekiyor";
        Bitmap[] b = {null};
        int code = cek(s, b);
        if (code == AccessibilityService.ERROR_TAKE_SCREENSHOT_INTERVAL_TIME_SHORT) {  // az once alinmis
            SystemClock.sleep(1100);
            code = cek(s, b);
        }
        if (code == AccessibilityService.ERROR_TAKE_SCREENSHOT_NO_ACCESSIBILITY_ACCESS)
            return "Ayarlar > Erişilebilirlik > FRIDAY'i kapatıp yeniden açmak gerekiyor";
        if (b[0] == null) return "telefon vermedi (" + code + ")";
        try {
            if (siyah(b[0])) return "bu uygulama ekran görüntüsüne izin vermiyor";
            Bitmap k = kucult(b[0]);
            ByteArrayOutputStream o = new ByteArrayOutputStream(300000);
            boolean ok = k.compress(Bitmap.CompressFormat.JPEG, QUALITY, o);
            if (k != b[0]) k.recycle();
            if (!ok) return "görüntü hazırlanamadı";
            out[0] = o.toByteArray();
            return null;
        } finally { b[0].recycle(); }
    }

    private static int cek(AccessibilityService s, Bitmap[] out) {
        int[] code = {-1};
        CountDownLatch done = new CountDownLatch(1);
        s.takeScreenshot(Display.DEFAULT_DISPLAY, Runnable::run, new AccessibilityService.TakeScreenshotCallback() {
            @Override public void onSuccess(AccessibilityService.ScreenshotResult r) {
                try (HardwareBuffer h = r.getHardwareBuffer()) {
                    Bitmap hw = Bitmap.wrapHardwareBuffer(h, r.getColorSpace());
                    if (hw != null) { out[0] = hw.copy(Bitmap.Config.ARGB_8888, false); hw.recycle(); }
                    code[0] = 0;
                } catch (RuntimeException e) {   // goruntu cozulemedi: metin listesi yine de gitsin
                    code[0] = -2;
                } finally { done.countDown(); }
            }
            @Override public void onFailure(int c) { code[0] = c; done.countDown(); }
        });
        try { done.await(4, TimeUnit.SECONDS); } catch (InterruptedException ignored) { }
        return code[0];
    }

    static Bitmap kucult(Bitmap b) {
        float k = EDGE / (float) Math.max(b.getWidth(), b.getHeight());
        return k >= 1 ? b : Bitmap.createScaledBitmap(b, Math.max(1, Math.round(b.getWidth() * k)),
            Math.max(1, Math.round(b.getHeight() * k)), true);
    }

    /** Korunan pencere siyah gelir. Ust ve alt cubuklar sayilmaz; koyu temali bir ekranda mutlaka daha acik bir nokta vardir. */
    static boolean siyah(Bitmap b) {
        int w = b.getWidth(), h = b.getHeight();
        for (int y = h / 10; y < h * 9 / 10; y += Math.max(1, h / 200))
            for (int x = 0; x < w; x += Math.max(1, w / 100)) {
                int c = b.getPixel(x, y);
                if (Color.red(c) > 10 || Color.green(c) > 10 || Color.blue(c) > 10) return false;
            }
        return true;
    }
}
