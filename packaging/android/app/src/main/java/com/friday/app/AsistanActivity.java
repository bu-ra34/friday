package com.friday.app;

import android.Manifest;
import android.app.Activity;
import android.app.KeyguardManager;
import android.content.Context;
import android.content.Intent;
import android.content.pm.PackageManager;
import android.graphics.Color;
import android.graphics.Typeface;
import android.graphics.drawable.GradientDrawable;
import android.os.Build;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.view.Gravity;
import android.view.HapticFeedbackConstants;
import android.view.View;
import android.view.WindowInsets;
import android.view.WindowManager;
import android.view.animation.DecelerateInterpolator;
import android.widget.Button;
import android.widget.FrameLayout;
import android.widget.LinearLayout;
import android.widget.ScrollView;
import android.widget.TextView;

/**
 * Konusma paneli: "Hey Friday", asistan tusu ve ana ekran widget'i bunu acar. FRIDAY uygulamasi acilmaz; ekranin altinda
 * logo cikar, dinler, cevabi yazar ve okur, sonra kapanir. Arkadaki uygulama yerinde kalir.
 * Ekran kilitliyken once kilidin acilmasi istenir: FRIDAY sohbetleri okuyabildigi ve komut calistirabildigi icin kilitli
 * telefondan kullanilamaz.
 */
public class AsistanActivity extends Activity implements Ses.Host, Istemci.Dinleyici {
    static final int CLOSE_MS = 4000, REQ_MIC = 1;
    static volatile boolean visible;   // PhoneActions: panel ekrandayken uygulama acilabilir

    private final Handler main = new Handler(Looper.getMainLooper());
    private final Runnable autoClose = this::finish;
    private Ses ses;
    private Istemci net;
    private LogoView logo;
    private View card;
    private TextView status, said, answer;
    private ScrollView scroll;
    private LinearLayout confirm;
    private Button mic;
    private final StringBuilder text = new StringBuilder();
    private boolean waiting, asksBack, touched, unlocked, hidden;
    private int rounds;

    @Override
    @SuppressWarnings("deprecation")
    protected void onCreate(Bundle b) {
        super.onCreate(b);
        if (Build.VERSION.SDK_INT >= 27) { setShowWhenLocked(true); setTurnScreenOn(true); }
        else getWindow().addFlags(WindowManager.LayoutParams.FLAG_SHOW_WHEN_LOCKED | WindowManager.LayoutParams.FLAG_TURN_SCREEN_ON);
        getWindow().addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
        getWindow().addFlags(WindowManager.LayoutParams.FLAG_DRAWS_SYSTEM_BAR_BACKGROUNDS);
        getWindow().setStatusBarColor(0);
        getWindow().setNavigationBarColor(0xFF040B16);
        build();
        KeyguardManager km = (KeyguardManager) getSystemService(Context.KEYGUARD_SERVICE);
        if (km == null || !km.isKeyguardLocked()) { begin(); return; }
        say("Sizi duydum. Devam etmek için kilidi açın.");
        if (Build.VERSION.SDK_INT < 26) return;  // kullanici kilidi acinca onResume baslatir
        km.requestDismissKeyguard(this, new KeyguardManager.KeyguardDismissCallback() {
            @Override public void onDismissSucceeded() { begin(); }
            @Override public void onDismissCancelled() { finish(); }
            @Override public void onDismissError() { finish(); }
        });
    }

    /** Panel acikken yeniden cagrildi (asistan tusu): bastan dinle. */
    @Override
    protected void onNewIntent(Intent i) {
        super.onNewIntent(i);
        boolean busy = ses != null && ses.active() && !(waiting && text.length() > 0);  // dinliyor ya da dusunuyor
        if (unlocked && !busy) listen();
    }

    private void begin() {
        if (unlocked || isFinishing()) return;
        unlocked = true;
        if (Build.VERSION.SDK_INT >= 27) setShowWhenLocked(false);
        listen();
    }

    private void listen() {
        main.removeCallbacks(autoClose);
        if (MainActivity.pairedUrl(this).isEmpty() && !Sunucu.paired(this)) { say("Önce FRIDAY'e bağlanın."); return; }
        if (checkSelfPermission(Manifest.permission.RECORD_AUDIO) != PackageManager.PERMISSION_GRANTED) {
            requestPermissions(new String[]{Manifest.permission.RECORD_AUDIO}, REQ_MIC);
            return;
        }
        Uyandirma.hold();  // mikrofonu "Hey Friday" dinleyicisinden al
        if (net != null) net.close();
        net = new Istemci(this, this);
        net.open();        // siz konusurken baglanir, cumle bitince beklemeden gider
        if (ses == null) ses = new Ses(this, this);
        waiting = asksBack = false;
        text.setLength(0);
        said.setText("");
        answer.setText("");
        confirm.setVisibility(View.GONE);
        if (!hidden) card.performHapticFeedback(HapticFeedbackConstants.VIRTUAL_KEY);
        ses.start();
    }

    @Override
    public void onRequestPermissionsResult(int code, String[] perms, int[] res) {
        if (res.length > 0 && res[0] == PackageManager.PERMISSION_GRANTED) listen();
        else say("Mikrofon izni olmadan sizi duyamam. Ayarlar > Uygulamalar > FRIDAY > İzinler'den açabilirsiniz.");
    }

    // ------------------------------------------------------------------ Ses

    @Override public void listening(boolean on) {
        if (on) { status.setText("Dinliyorum"); logo.state(LogoView.LISTEN); }
        renderMic(on);
    }

    @Override public void partial(String t) { said.setText(t); }
    @Override public void level(float db) { logo.level(db); }

    @Override public void heard(String t) {
        waiting = true;
        said.setText(t);
        status.setText("Düşünüyorum");
        logo.state(LogoView.THINK);
        renderMic(false);
        net.send(t);
    }

    /** Cevap okundu: FRIDAY bir sey sorduysa bir kez daha dinler, yoksa panel kapanir. */
    @Override public boolean listenAgain() {
        if (asksBack && rounds++ < 3 && !hidden) { main.post(this::listen); }
        return false;
    }

    @Override public void talkEnded(String why) {
        Ses.talking = false;
        if (waiting && why.isEmpty()) { closeSoon(); return; }  // telefon gorusmesi basladi ya da cevap okundu
        if (!why.isEmpty()) say(why);
        else if (text.length() == 0) { status.setText("Duyamadım"); logo.state(LogoView.IDLE); }
        else logo.state(LogoView.IDLE);
        closeSoon();
    }

    // ------------------------------------------------------------------ FRIDAY'in cevabi

    @Override public void sentence(String t) {
        if (!waiting) return;
        text.append(t);
        render(text.toString());
        status.setText("");
        logo.state(LogoView.SPEAK);
        ses.part(t);
    }

    @Override public void answered(String t, boolean spoken) {
        if (!waiting) return;
        text.setLength(0);
        text.append(t);
        render(t);
        status.setText("");
        logo.state(LogoView.SPEAK);
        asksBack = Ses.clean(t).endsWith("?");
        if (!ses.active()) { closeSoon(); return; }
        if (!spoken) ses.part(t);
        ses.finish();
    }

    @Override public void working(String tool) { if (waiting) status.setText("Bakıyorum"); }

    @Override public void confirm(String id, String title, String body) {
        confirm.removeAllViews();
        TextView q = label(title.trim() + ": onaylıyor musunuz?", 15, 0xFFEAF6FF);
        q.setTypeface(Typeface.DEFAULT_BOLD);
        TextView what = label(body, 15, 0xFFC5E2F5);
        what.setMaxLines(6);
        LinearLayout row = new LinearLayout(this);
        Button no = button("Reddet", false), yes = button("Onayla", true);
        no.setOnClickListener(v -> { confirm.setVisibility(View.GONE); status.setText("Düşünüyorum"); net.answerConfirm(id, false); });
        yes.setOnClickListener(v -> { confirm.setVisibility(View.GONE); status.setText("Düşünüyorum"); net.answerConfirm(id, true); });
        LinearLayout.LayoutParams half = new LinearLayout.LayoutParams(0, dp(50), 1f);
        half.setMargins(dp(4), dp(10), dp(4), 0);
        row.addView(no, half);
        row.addView(yes, half);
        confirm.addView(q);
        confirm.addView(what);
        confirm.addView(row);
        confirm.setVisibility(View.VISIBLE);
        main.removeCallbacks(autoClose);
        status.setText("Onayınızı bekliyorum");
    }

    @Override public void confirmDone(String id) { confirm.setVisibility(View.GONE); }

    @Override public void failed(String why) {
        waiting = false;
        text.setLength(0);
        text.append(why);
        say(why);
        if (ses != null && ses.active()) ses.stop(); else closeSoon();
    }

    // ------------------------------------------------------------------ ekran

    private void say(String s) { status.setText(""); render(s); logo.state(LogoView.IDLE); }

    private void render(String s) {
        answer.setText(s.replaceAll("[*_#`]", "").trim());
        scroll.post(() -> scroll.fullScroll(View.FOCUS_DOWN));
    }

    private void renderMic(boolean on) { mic.setText(on ? "Bitir" : waiting ? "Durdur" : "Konuş"); }

    private void closeSoon() {
        waiting = false;
        renderMic(false);
        if (status.getText().toString().equals("Düşünüyorum")) status.setText("");
        logo.state(LogoView.IDLE);
        main.removeCallbacks(autoClose);
        if (hidden) finish();
        else if (!touched && confirm.getVisibility() != View.VISIBLE) main.postDelayed(autoClose, CLOSE_MS);
        else if (touched) Uyandirma.release();
    }

    private void onMic() {
        touched = false;
        if (ses == null || !ses.active()) { if (unlocked) { rounds = 0; listen(); } return; }
        if (waiting) net.cancel();
        waiting = false;
        ses.stop();
    }

    private void build() {
        FrameLayout root = new FrameLayout(this);
        root.setBackgroundColor(0x66000000);
        root.setOnClickListener(v -> finish());
        LinearLayout c = new LinearLayout(this);
        c.setOrientation(LinearLayout.VERTICAL);
        c.setGravity(Gravity.CENTER_HORIZONTAL);
        c.setClickable(true);
        c.setPadding(dp(20), dp(14), dp(20), dp(12));
        GradientDrawable g = new GradientDrawable(GradientDrawable.Orientation.TOP_BOTTOM, new int[]{0xFF0A1C30, 0xFF040B16});
        g.setCornerRadii(new float[]{dp(28), dp(28), dp(28), dp(28), 0, 0, 0, 0});
        g.setStroke(dp(1), 0x5500E5FF);
        c.setBackground(g);
        logo = new LogoView(this);
        c.addView(logo, new LinearLayout.LayoutParams(dp(104), dp(104)));
        status = label("", 14, 0xFF7EA7C4);
        status.setGravity(Gravity.CENTER);
        c.addView(status, new LinearLayout.LayoutParams(-1, -2));
        said = label("", 16, 0xFF9EC4DD);
        said.setGravity(Gravity.CENTER);
        said.setMaxLines(3);
        said.setPadding(0, dp(4), 0, dp(6));
        c.addView(said, new LinearLayout.LayoutParams(-1, -2));
        final int max = getResources().getDisplayMetrics().heightPixels * 2 / 5;
        scroll = new ScrollView(this) {
            @Override protected void onMeasure(int w, int h) { super.onMeasure(w, MeasureSpec.makeMeasureSpec(max, MeasureSpec.AT_MOST)); }
            @Override public boolean dispatchTouchEvent(android.view.MotionEvent e) { stay(); return super.dispatchTouchEvent(e); }
        };
        answer = label("", 19, 0xFFEAF6FF);
        answer.setLineSpacing(0, 1.18f);
        answer.setAccessibilityLiveRegion(View.ACCESSIBILITY_LIVE_REGION_POLITE);
        scroll.addView(answer);
        c.addView(scroll, new LinearLayout.LayoutParams(-1, -2));
        confirm = new LinearLayout(this);
        confirm.setOrientation(LinearLayout.VERTICAL);
        confirm.setPadding(0, dp(12), 0, 0);
        confirm.setVisibility(View.GONE);
        c.addView(confirm, new LinearLayout.LayoutParams(-1, -2));
        LinearLayout row = new LinearLayout(this);
        row.setPadding(0, dp(12), 0, 0);
        Button open = button("Uygulamada aç", false);
        open.setOnClickListener(v -> {
            startActivity(new Intent(this, MainActivity.class).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK));
            finish();
        });
        mic = button("Konuş", true);
        mic.setOnClickListener(v -> onMic());
        LinearLayout.LayoutParams half = new LinearLayout.LayoutParams(0, dp(50), 1f);
        half.setMargins(dp(4), 0, dp(4), 0);
        row.addView(open, half);
        row.addView(mic, half);
        c.addView(row, new LinearLayout.LayoutParams(-1, -2));
        FrameLayout.LayoutParams lp = new FrameLayout.LayoutParams(-1, -2, Gravity.BOTTOM);
        root.addView(c, lp);
        root.setOnApplyWindowInsetsListener((v, in) -> { bottomInset(c, in); return in; });
        card = c;
        setContentView(root);
        c.setTranslationY(dp(280));
        c.animate().translationY(0).setDuration(220).setInterpolator(new DecelerateInterpolator()).start();
    }

    @SuppressWarnings("deprecation")
    private void bottomInset(View c, WindowInsets in) { c.setPadding(dp(20), dp(14), dp(20), dp(12) + in.getSystemWindowInsetBottom()); }

    /** Kullanici cevabi okuyor / kaydiriyor: panel kendiliginden kapanmasin. */
    private void stay() { touched = true; main.removeCallbacks(autoClose); }

    private TextView label(String s, int sp, int color) {
        TextView t = new TextView(this);
        t.setText(s);
        t.setTextSize(sp);
        t.setTextColor(color);
        return t;
    }

    private Button button(String s, boolean primary) {
        Button b = new Button(this);
        b.setText(s);
        b.setAllCaps(false);
        b.setTextSize(16);
        b.setTypeface(Typeface.DEFAULT_BOLD);
        b.setStateListAnimator(null);
        b.setTextColor(primary ? 0xFF02060E : 0xFF9EF8FF);
        GradientDrawable g = new GradientDrawable();
        g.setCornerRadius(dp(14));
        if (primary) g.setColor(0xFF00E5FF); else { g.setColor(Color.TRANSPARENT); g.setStroke(dp(1), 0x6600E5FF); }
        b.setBackground(g);
        return b;
    }

    private int dp(int v) { return Math.round(v * getResources().getDisplayMetrics().density); }

    // ------------------------------------------------------------------ yasam dongusu

    @Override protected void onResume() {
        super.onResume();
        visible = true;
        hidden = false;
        if (!unlocked && Build.VERSION.SDK_INT < 26) {
            KeyguardManager km = (KeyguardManager) getSystemService(Context.KEYGUARD_SERVICE);
            if (km == null || !km.isKeyguardLocked()) begin();
        }
    }

    /** Ustune baska uygulama acildi. Komutu FRIDAY calistirdiysa (Spotify'i ac, yol tarifi) cevabi sonuna kadar okur, sonra
     *  kapanir; kullanici ayrildiysa hemen kapanir. */
    @Override protected void onStop() {
        super.onStop();
        visible = false;
        hidden = true;
        if (isFinishing() || isChangingConfigurations() || !unlocked) return;
        if (!waiting || ses == null || !ses.active()) finish();
        else main.postDelayed(autoClose, 60000);
    }

    @Override protected void onDestroy() {
        main.removeCallbacksAndMessages(null);
        if (net != null) { if (waiting && !hidden) net.cancel(); net.close(); }
        if (ses != null) ses.close();
        Ses.talking = false;
        visible = false;
        Uyandirma.release();
        super.onDestroy();
    }

    @Override public void finish() {
        super.finish();
        overridePendingTransition(0, android.R.anim.fade_out);
    }
}
