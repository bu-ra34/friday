package com.friday.app;

import android.content.Context;
import android.graphics.Canvas;
import android.graphics.Paint;
import android.graphics.Path;
import android.graphics.PorterDuff;
import android.graphics.PorterDuffXfermode;
import android.graphics.RadialGradient;
import android.graphics.RectF;
import android.graphics.Shader;
import android.graphics.SweepGradient;
import android.os.SystemClock;
import android.view.View;

import java.util.Random;

/** FRIDAY'in kuresi: sayfadaki kurenin (ui/index.html, Orb) telefondaki birebir cizimi. Dinlerken sese gore buyur, dusunurken
 *  tarar, konusurken titresir. Gorunmuyorken cizilmez. */
final class LogoView extends View {
    static final int IDLE = 0, LISTEN = 1, THINK = 2, SPEAK = 3;
    private static final float TAU = (float) (2 * Math.PI);
    // ui/index.html THEMES.friday: h1, h2, glow, spd, think, ripple, talk, bright
    private static final float[][] HAL = {
        {188, 208, .62f, .42f, 0, 0, 0, .86f}, {164, 190, .98f, .85f, 0, 1, 0, 1}, {38, 192, .92f, 1.55f, 1, 0, 0, .98f}, {190, 214, .88f, 1.08f, 0, 0, 1, 1}};

    private final float[] cur = HAL[IDLE].clone();
    private final Paint ciz = new Paint(Paint.ANTI_ALIAS_FLAG), dol = new Paint(Paint.ANTI_ALIAS_FLAG);
    private final PorterDuffXfermode isik = new PorterDuffXfermode(PorterDuff.Mode.ADD);
    private final RectF box = new RectF();
    private final Path yol = new Path();
    private final float[][] parca = new float[26][];   // a, r, w, flat, cos, sin, boy, faz, renk
    private final float d;
    private int state = IDLE;
    private float level, target, L, Ls, T, clock;
    private long last;

    LogoView(Context c) {
        super(c);
        d = c.getResources().getDisplayMetrics().density;
        ciz.setStyle(Paint.Style.STROKE);
        Random z = new Random(7);
        for (int i = 0; i < parca.length; i++) {
            double egim = i % 3 == 0 ? .49 + (z.nextFloat() - .5) * .16 : -.42 + (z.nextFloat() - .5) * .14;
            parca[i] = new float[]{z.nextFloat() * TAU, 1.24f + z.nextFloat() * .62f, .14f + z.nextFloat() * .34f, .22f + z.nextFloat() * .14f,
                (float) Math.cos(egim), (float) Math.sin(egim), .55f + z.nextFloat() * 1.25f, z.nextFloat() * TAU, (z.nextFloat() - .5f) * 28};
        }
        setLayerType(LAYER_TYPE_HARDWARE, null);   // isiklar kendi katmaninda toplanir, arkadaki ekran bozulmaz
        setContentDescription("FRIDAY");
    }

    void state(int s) { state = s; if (s != LISTEN) target = 0; invalidate(); }

    /** SpeechRecognizer ses duzeyi (yaklasik -2..10 dB). */
    void level(float db) { target = Math.max(0, Math.min(1, (db + 2) / 11f)); }

    /** Yalniz kurenin kendisi dokunulur; cevresindeki isik bos yer sayilir. */
    @Override public boolean onTouchEvent(android.view.MotionEvent e) {
        float x = e.getX() - getWidth() / 2f, y = e.getY() - getHeight() / 2f, r = Math.min(getHeight(), getWidth()) / 6.5f * 1.6f;
        return (e.getAction() != android.view.MotionEvent.ACTION_DOWN || x * x + y * y <= r * r) && super.onTouchEvent(e);
    }

    /** CSS hsla() -> ARGB. */
    static int hsla(float h, float s, float l, float a) {
        h = ((h % 360) + 360) % 360 / 60;
        s = Math.max(0, Math.min(1, s / 100));
        l /= 100;
        float c = (1 - Math.abs(2 * l - 1)) * s, x = c * (1 - Math.abs(h % 2 - 1)), m = l - c / 2, r = 0, g = 0, b = 0;
        if (h < 1) { r = c; g = x; } else if (h < 2) { r = x; g = c; } else if (h < 3) { g = c; b = x; }
        else if (h < 4) { g = x; b = c; } else if (h < 5) { r = x; b = c; } else { r = c; b = x; }
        return Math.round(Math.max(0, Math.min(1, a)) * 255) << 24 | Math.round((r + m) * 255) << 16 | Math.round((g + m) * 255) << 8 | Math.round((b + m) * 255);
    }

    private void ilerle() {
        long now = SystemClock.uptimeMillis();
        float dt = last == 0 ? .016f : Math.min(.06f, Math.max(.001f, (now - last) / 1000f));
        last = now;
        float[] t = HAL[state];
        float k = 1 - (float) Math.exp(-dt / .1);
        for (int i = 0; i < cur.length; i++) cur[i] += (t[i] - cur[i]) * k;
        level += (target - level) * Math.min(1, dt / .06f);
        float hedef = state == SPEAK ? .35f + .3f * (float) Math.sin(clock * 9) * (float) Math.sin(clock * 3.7)
            : cur[5] > .05f ? Math.max(level, cur[5] * (.12f + .08f * (float) Math.sin(clock * 2.5))) : 0;
        L += (hedef - L) * (1 - Math.exp(-dt / (hedef > L ? .05 : .15)));
        Ls += (L - Ls) * (1 - Math.exp(-dt / .11));
        T += dt * cur[3];
        clock += dt;
        float hiz = .42f + .58f * cur[3] + 1.5f * cur[4];
        for (float[] p : parca) p[0] += dt * p[2] * hiz;
    }

    @Override protected void onDraw(Canvas c) {
        ilerle();
        cizKure(c, getWidth() / 2f, getHeight() / 2f, Math.min(getHeight(), getWidth()) / 6.5f);
        if (isShown() && getWindowVisibility() == VISIBLE) postInvalidateDelayed(state == IDLE ? 40 : 24);
        else last = 0;
    }

    private void cember(Canvas c, float cx, float cy, float r) { c.drawCircle(cx, cy, r, ciz); }

    private void yay(Canvas c, float cx, float cy, float r, float bas, float boy) {
        box.set(cx - r, cy - r, cx + r, cy + r);
        c.drawArc(box, (float) Math.toDegrees(bas), (float) Math.toDegrees(boy), false, ciz);
    }

    private void kalem(int renk, float kalin) { ciz.setColor(renk); ciz.setStrokeWidth(kalin); }

    private void yaylar(Canvas c, float cx, float cy, float r, float a, float[] boy, float[] ara) {
        for (int i = 0; i < boy.length; i++) { yay(c, cx, cy, r, a, boy[i]); a += boy[i] + ara[i]; }
    }

    private void halka(Canvas c, float cx, float cy, float r, float basik, float egim, boolean on) {
        c.save();
        c.rotate((float) Math.toDegrees(egim), cx, cy);
        box.set(cx - r, cy - r * basik, cx + r, cy + r * basik);
        c.drawArc(box, on ? 0 : 180, 180, false, ciz);
        c.restore();
    }

    private void parcalar(Canvas c, float cx, float cy, float R, boolean on, float glow, float h1) {
        float sc = Math.max(.45f, Math.min(1.2f, R / d / 100)) * d, gor = .36f + .52f * Math.min(1.25f, glow);
        dol.setXfermode(isik);
        for (float[] p : parca) {
            float z = (float) Math.sin(p[0]);
            if (z >= 0 != on) continue;
            float rr = R * (p[1] - .18f * cur[4] * (p[1] - 1) + .12f * Ls * cur[6]), x = (float) Math.cos(p[0]) * rr, y = z * rr * p[3], der = (z + 1) / 2;
            dol.setColor(hsla(h1 + p[8], 94, 80, (.14f + .64f * der) * (.65f + .35f * (float) Math.sin(clock * 2.4 + p[7])) * gor));
            c.drawCircle(cx + x * p[4] - y * p[5], cy + x * p[5] + y * p[4], p[6] * (.55f + .65f * der) * sc, dol);
        }
    }

    private static final float[] Y1 = {1.25f, .72f, 1.45f, .55f}, A1 = {.42f, .55f, .46f, .88f}, Y2 = {.95f, 1.35f, .82f}, A2 = {.65f, 1.15f, 1.36f};

    /** Orb.draw() ile ayni sira ve oranlar. */
    void cizKure(Canvas c, float cx, float cy, float R) {
        final float glow0 = cur[2], think = cur[4], ripple = cur[5], talk = cur[6], bright = cur[7];
        final float sinir = Math.min(cx, cy);
        R *= 1 + .018f * (float) Math.sin(clock * 1.35) * (1 - .5f * talk);
        R *= 1 + (.09f * talk + .04f * ripple) * Ls;
        final float glow = glow0 + Ls * (.85f * talk + .5f * ripple), g1 = Math.min(1, glow);
        final float h1 = cur[0] + 10 * (float) Math.sin(clock * 1.4) * think, h2 = cur[1];

        // 1. isik halesi
        ciz.setXfermode(isik);
        dol.setXfermode(isik);
        float HR = Math.min(R * (2.8f + .7f * Math.min(1.5f, glow)), sinir), ic = R * .4f / HR;
        dol.setColor(0xFF000000);
        dol.setShader(new RadialGradient(cx, cy, HR, new int[]{hsla(h1, 95, 64, .44f * glow), hsla(h1, 95, 64, .44f * glow), hsla(h1, 90, 58, .22f * glow),
            hsla(h2, 86, 54, .075f * glow), hsla(h2, 80, 45, 0)}, new float[]{0, ic, ic + .14f * (1 - ic), ic + .38f * (1 - ic), 1}, Shader.TileMode.CLAMP));
        c.drawCircle(cx, cy, HR, dol);
        dol.setShader(null);

        // 2. olcek halkasi
        float calR = R * 1.54f, ta = .14f + .16f * g1, rot = T * .14f;
        kalem(hsla(h1, 88, 72, ta * .55f), d);
        cember(c, cx, cy, calR);
        for (int i = 0; i < 72; i++) {
            boolean ana = i % 6 == 0;
            float a = i / 72f * TAU + rot, co = (float) Math.cos(a), si = (float) Math.sin(a);
            float r1 = calR - (ana ? Math.max(5 * d, R * .09f) : Math.max(2.5f * d, R * .045f)), r2 = ana ? calR + Math.max(2 * d, R * .03f) : calR;
            kalem(ana ? hsla(h1, 90, 82, ta * 1.5f) : hsla(h2, 90, 68, ta * .65f), (ana ? 1.4f : .8f) * d);
            c.drawLine(cx + co * r1, cy + si * r1, cx + co * r2, cy + si * r2, ciz);
        }

        // 3. ters donen yaylar
        float aa = (.28f + .24f * think + .18f * talk + .12f * Ls) * Math.min(1.15f, glow);
        kalem(hsla(h1, 95, 72, aa), Math.max(1.4f * d, R * .032f));
        yaylar(c, cx, cy, R * 1.36f, T * .42f, Y1, A1);
        kalem(hsla(h2, 95, 72, aa * .9f), Math.max(1.1f * d, R * .022f));
        yaylar(c, cx, cy, R * 1.22f, -T * (.64f + .5f * think), Y2, A2);

        // 4. egik halkalarin arkasi
        float gy = (.14f + .14f * think + .08f * ripple) * (.65f + .5f * g1);
        kalem(hsla(h1, 88, 76, gy * .7f), 1.1f * d);
        halka(c, cx, cy, R * 1.68f, .24f, -.42f, false);
        kalem(hsla(h2, 85, 74, gy * .52f), 1.1f * d);
        halka(c, cx, cy, R * 1.48f, .22f, .49f, false);
        parcalar(c, cx, cy, R, false, glow, h1);

        // 5. dusunme ve dinleme dalgalari
        for (int k = 0; k < 3 && think > .02f; k++) {
            float ph = (clock * .48f + k / 3f) % 1;
            kalem(hsla(h1, 95, 74, (float) Math.pow(1 - ph, 1.6) * .42f * think), (1.5f * (1 - ph) + .4f) * d);
            cember(c, cx, cy, R * (1.05f + ph * .95f));
        }
        for (int k = 0; k < 3 && ripple > .02f; k++) {
            float ph = (clock * .8f + k / 3f) % 1, lv = Math.max(L, .1f);
            kalem(hsla(h1, 95, 74, (float) Math.pow(1 - ph, 1.8) * (.15f + .6f * lv) * ripple), 1.4f * d);
            cember(c, cx, cy, R * (1.03f + ph * (.35f + .85f * lv)));
        }

        // 6. ses cubuklari
        ciz.setStrokeCap(Paint.Cap.ROUND);
        for (int i = 0; i < 36; i++) {
            float th = i / 36f * TAU - TAU / 4, dalga = .5f + .5f * (float) Math.sin(i * .72 + T * (3.2 + 2.5 * talk + 3 * think));
            float ses = (talk * .22f + ripple * .16f) * Ls * (.45f + .55f * dalga);
            float tara = think * .09f * (float) Math.pow(.5 + .5 * Math.sin(th * 3 - T * 4.5), 2), r0 = R * 1.05f, r1 = r0 + R * (.04f + .035f * dalga + ses + tara);
            kalem(hsla(i % 4 == 0 ? h2 : h1, 98, 78, .38f + .45f * Math.min(1, Ls + think * .6f)), Math.max(1.6f * d, R * .036f));
            float co = (float) Math.cos(th), si = (float) Math.sin(th);
            c.drawLine(cx + co * r0, cy + si * r0, cx + co * r1, cy + si * r1, ciz);
        }
        ciz.setStrokeCap(Paint.Cap.BUTT);

        // 7. cekirdek
        dol.setXfermode(null);
        dol.setColor(0xFF000000);
        dol.setShader(new RadialGradient(cx, cy, R, new int[]{hsla(h1, 100, 92, .96f), hsla(h1, 100, 92, .96f), hsla(h1, 98, 66, .92f), hsla(h2, 85, 36, .88f),
            hsla(h2, 78, 14, .95f)}, new float[]{0, .06f, .06f + .24f * .94f, .06f + .62f * .94f, 1}, Shader.TileMode.CLAMP));
        c.drawCircle(cx, cy, R, dol);
        dol.setShader(null);
        kalem(hsla(h1, 100, 86, .38f * bright), 1.2f * d);
        cember(c, cx, cy, R * .66f);
        kalem(hsla(h1, 100, 90, .55f * bright), 1.2f * d);
        cember(c, cx, cy, R * .36f);
        float hex = T * .35f;
        yol.rewind();
        for (int k = 0; k < 6; k++) {
            float a = hex + k * TAU / 6, x = cx + (float) Math.cos(a) * R * .78f, y = cy + (float) Math.sin(a) * R * .78f;
            if (k == 0) yol.moveTo(x, y); else yol.lineTo(x, y);
        }
        yol.close();
        kalem(hsla(h1, 98, 84, .34f + .25f * think), Math.max(d, R * .022f));
        c.drawPath(yol, ciz);
        for (int k = 0; k < 10; k++) {
            kalem(hsla(k % 2 == 0 ? h1 : h2, 98, 82, .28f + .35f * Ls + .2f * think), Math.max(2 * d, R * .085f));
            yay(c, cx, cy, R * .79f, -hex * 1.4f + k * TAU / 10, .32f);
        }
        if (think > .03f || talk > .03f) {
            float sa = .28f * think + .14f * talk;
            dol.setXfermode(isik);
            dol.setColor(0xFF000000);
            dol.setShader(new SweepGradient(cx, cy, new int[]{0x00FFFFFF, hsla(h1, 100, 88, sa), 0x00FFFFFF, 0x00FFFFFF, hsla(h2, 96, 82, sa * .85f), 0x00FFFFFF, 0x00FFFFFF},
                new float[]{0, .08f, .18f, .5f, .58f, .68f, 1}));
            c.save();
            c.rotate((float) Math.toDegrees(T * 2.1f) % 360, cx, cy);
            c.drawCircle(cx, cy, R * .96f, dol);
            c.restore();
            dol.setShader(null);
        }
        kalem(hsla(h1, 100, 86, .42f + .32f * g1), 1.6f * d);
        cember(c, cx, cy, R);
        kalem(hsla(h1, 90, 82, gy), 1.1f * d);
        halka(c, cx, cy, R * 1.68f, .24f, -.42f, true);
        kalem(hsla(h2, 88, 80, gy * .78f), 1.1f * d);
        halka(c, cx, cy, R * 1.48f, .22f, .49f, true);
        parcalar(c, cx, cy, R, true, glow, h1);
    }
}
