package com.friday.app;

import android.app.Activity;
import android.app.KeyguardManager;
import android.content.Context;
import android.content.Intent;
import android.graphics.Color;
import android.os.Build;
import android.os.Bundle;
import android.view.Gravity;
import android.view.WindowManager;
import android.widget.TextView;

/**
 * Telefonun varsayilan dijital asistani olarak secilebilen giris (ACTION_ASSIST) ve "Hey Friday" uyandirmasinin kapisi.
 * Konusmayi MainActivity baslatir. Ekran kilitliyken once kilidin acilmasi istenir: FRIDAY sohbetleri okuyabildigi ve
 * komut calistirabildigi icin kilitli telefondan kullanilamaz.
 */
public class AsistanActivity extends Activity {
    @Override
    @SuppressWarnings("deprecation")
    protected void onCreate(Bundle b) {
        super.onCreate(b);
        if (Build.VERSION.SDK_INT >= 27) { setShowWhenLocked(true); setTurnScreenOn(true); }
        else getWindow().addFlags(WindowManager.LayoutParams.FLAG_SHOW_WHEN_LOCKED | WindowManager.LayoutParams.FLAG_TURN_SCREEN_ON);
        KeyguardManager km = (KeyguardManager) getSystemService(Context.KEYGUARD_SERVICE);
        if (km == null || !km.isKeyguardLocked()) { go(); return; }
        TextView t = new TextView(this);
        t.setText("FRIDAY sizi duydu.\nDevam etmek için kilidi açın.");
        t.setTextSize(20);
        t.setTextColor(Color.parseColor("#ffb43a"));
        t.setBackgroundColor(Color.parseColor("#0d1017"));
        t.setGravity(Gravity.CENTER);
        setContentView(t);
        if (Build.VERSION.SDK_INT < 26) { go(); return; }  // kilit ekrani MainActivity'nin onunde kalir
        km.requestDismissKeyguard(this, new KeyguardManager.KeyguardDismissCallback() {
            @Override public void onDismissSucceeded() { go(); }
            @Override public void onDismissCancelled() { leave(); }
            @Override public void onDismissError() { leave(); }
        });
    }

    private void go() {
        startActivity(MainActivity.talkIntent(this));
        finish();
    }

    private void leave() {
        Uyandirma.release();
        finish();
    }
}
