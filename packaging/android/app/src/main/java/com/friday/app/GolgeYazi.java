package com.friday.app;

import android.content.Context;
import android.graphics.Bitmap;
import android.graphics.BlurMaskFilter;
import android.graphics.Canvas;
import android.graphics.Paint;
import android.graphics.Path;
import android.graphics.RectF;
import android.graphics.Typeface;
import android.text.Layout;
import android.view.Gravity;
import android.widget.TextView;

/** Beyaz yazi; yalniz yazi satirlarinin arkasinda kenarlari yumusak koyu bir ton. Ekranin geri kalani oldugu gibi gorunur. */
final class GolgeYazi extends TextView {
    private static final int KUCULT = 4;   // ton kucuk cizilip buyutulur: hem yumusak hem ucuz
    private final float d;
    private final Paint ton = new Paint(Paint.ANTI_ALIAS_FLAG), koy = new Paint(Paint.FILTER_BITMAP_FLAG);
    private final RectF kutu = new RectF();
    private Bitmap resim;
    private Layout cizilen;
    private String yazi = "";

    GolgeYazi(Context c, float sp, Typeface tf) {
        super(c);
        d = c.getResources().getDisplayMetrics().density;
        setTextSize(sp);
        setTextColor(0xFFFFFFFF);
        setTypeface(tf);
        setGravity(Gravity.CENTER);
        setIncludeFontPadding(false);
        setLineSpacing(0, 1.16f);
        setShadowLayer(3 * d, 0, d, 0x80000000);
        int yan = Math.round(34 * d), ust = Math.round(28 * d);
        setPadding(yan, ust, yan, ust);
        if (android.os.Build.VERSION.SDK_INT >= 23) setBreakStrategy(Layout.BREAK_STRATEGY_BALANCED);
        ton.setColor(0xFF050B14);
        ton.setMaskFilter(new BlurMaskFilter(16 * d, BlurMaskFilter.Blur.NORMAL));  // tuvalin olceginden etkilenir, kucultme hesaba katili
        koy.setAlpha(196);
    }

    static Typeface tip(Context c, String ad) {
        try { return Typeface.createFromAsset(c.getAssets(), ad); }
        catch (RuntimeException e) { return Typeface.DEFAULT; }
    }

    @Override protected void onDraw(Canvas c) {
        Layout l = getLayout();
        String s = getText().toString();
        if (l != null && !s.trim().isEmpty()) {
            if (l != cizilen || !s.equals(yazi) || resim == null) { cizilen = l; yazi = s; tonla(l); }
            kutu.set(0, 0, resim.getWidth() * KUCULT, resim.getHeight() * KUCULT);
            c.drawBitmap(resim, null, kutu, koy);
        }
        super.onDraw(c);
    }

    private void tonla(Layout l) {
        int w = Math.max(1, (getWidth() + KUCULT - 1) / KUCULT), h = Math.max(1, (l.getHeight() + getPaddingTop() + getPaddingBottom()) / KUCULT + 1);
        if (resim == null || resim.getWidth() != w || resim.getHeight() != h) resim = Bitmap.createBitmap(w, h, Bitmap.Config.ARGB_8888);
        else resim.eraseColor(0);
        Canvas c = new Canvas(resim);
        c.scale(1f / KUCULT, 1f / KUCULT);
        Path p = new Path();
        float r = 22 * d;
        for (int i = 0; i < l.getLineCount(); i++) {
            if (l.getLineWidth(i) < 1) continue;
            kutu.set(getPaddingLeft() + l.getLineLeft(i) - 18 * d, getPaddingTop() + l.getLineTop(i) - 5 * d,
                getPaddingLeft() + l.getLineRight(i) + 18 * d, getPaddingTop() + l.getLineBottom(i) + 5 * d);
            p.addRoundRect(kutu, r, r, Path.Direction.CW);
        }
        c.drawPath(p, ton);
    }
}
