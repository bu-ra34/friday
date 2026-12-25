package com.friday.app;

import android.content.Context;
import android.graphics.Canvas;
import android.graphics.DashPathEffect;
import android.graphics.Paint;
import android.graphics.RadialGradient;
import android.graphics.RectF;
import android.graphics.Shader;
import android.os.SystemClock;
import android.view.View;

/** FRIDAY'in logosu (sayfadaki isikli cekirdek): dinlerken sese gore buyur, dusunurken hizli doner, konusurken nabiz atar. */
final class LogoView extends View {
    static final int IDLE = 0, LISTEN = 1, THINK = 2, SPEAK = 3;
    private final Paint ring = new Paint(Paint.ANTI_ALIAS_FLAG), core = new Paint(Paint.ANTI_ALIAS_FLAG), glow = new Paint(Paint.ANTI_ALIAS_FLAG);
    private final RectF box = new RectF();
    private final float d;
    private int state = IDLE;
    private float level, target, angle;
    private long last;

    LogoView(Context c) {
        super(c);
        d = c.getResources().getDisplayMetrics().density;
        ring.setStyle(Paint.Style.STROKE);
        setContentDescription("FRIDAY");
    }

    void state(int s) { state = s; if (s != LISTEN) target = 0; invalidate(); }

    /** SpeechRecognizer ses duzeyi (yaklasik -2..10 dB). */
    void level(float db) { target = Math.max(0, Math.min(1, (db + 2) / 11f)); }

    @Override protected void onSizeChanged(int w, int h, int ow, int oh) {
        float r = Math.min(w, h) / 2f;
        core.setShader(new RadialGradient(w / 2f, h / 2f, r * .42f, new int[]{0xFFFFFFFF, 0xFF9EF8FF, 0xFF00E5FF, 0xFF00588F},
            new float[]{0f, .3f, .62f, 1f}, Shader.TileMode.CLAMP));
        glow.setShader(new RadialGradient(w / 2f, h / 2f, r, new int[]{0x6600E5FF, 0x2200E5FF, 0x0000E5FF},
            new float[]{.3f, .6f, 1f}, Shader.TileMode.CLAMP));
    }

    @Override protected void onDraw(Canvas c) {
        long now = SystemClock.uptimeMillis();
        float dt = last == 0 ? 16 : Math.min(50, now - last);
        last = now;
        level += (target - level) * Math.min(1, dt / 90f);
        angle = (angle + dt * (state == THINK ? .28f : .045f)) % 360;
        float beat = state == SPEAK ? .5f + .5f * (float) Math.sin(now / 130.0) : state == LISTEN ? level : .15f + .1f * (float) Math.sin(now / 700.0);
        float cx = getWidth() / 2f, cy = getHeight() / 2f, r = Math.min(cx, cy);
        c.save();
        c.scale(.86f + .14f * beat, .86f + .14f * beat, cx, cy);
        c.drawCircle(cx, cy, r, glow);
        c.restore();
        int accent = state == THINK ? 0xFFFFB432 : state == LISTEN ? 0xFF2DF2A4 : 0xFF00E5FF;
        arc(c, cx, cy, r * .76f, angle, 2.2f, accent, 11, 5);
        arc(c, cx, cy, r * .62f, -angle * 1.4f, 1.4f, 0xCC9EF8FF, 34, 9);
        arc(c, cx, cy, r * .52f, angle * 2, 1f, 0x779EF8FF, 3, 4);
        c.save();
        c.scale(1 + .3f * beat, 1 + .3f * beat, cx, cy);
        c.drawCircle(cx, cy, r * .33f, core);
        c.restore();
        if (isShown()) postInvalidateOnAnimation();
    }

    private void arc(Canvas c, float cx, float cy, float r, float a, float w, int color, float on, float off) {
        ring.setColor(color);
        ring.setStrokeWidth(w * d);
        ring.setPathEffect(new DashPathEffect(new float[]{on * d, off * d}, 0));
        box.set(cx - r, cy - r, cx + r, cy + r);
        c.save();
        c.rotate(a, cx, cy);
        c.drawOval(box, ring);
        c.restore();
    }
}
