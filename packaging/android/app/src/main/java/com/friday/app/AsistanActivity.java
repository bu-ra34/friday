package com.friday.app;

import android.Manifest;
import android.app.Activity;
import android.app.KeyguardManager;
import android.content.Context;
import android.content.Intent;
import android.content.pm.PackageManager;
import android.os.Build;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.os.SystemClock;
import android.view.Gravity;
import android.view.HapticFeedbackConstants;
import android.view.View;
import android.view.WindowInsets;
import android.view.WindowManager;
import android.view.animation.DecelerateInterpolator;
import android.widget.FrameLayout;
import android.widget.LinearLayout;
import android.widget.ScrollView;

import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;

/**
 * "Hey Friday", asistan tusu ve ana ekran widget'i bunu acar. FRIDAY uygulamasi acilmaz; ekran oldugu gibi gorunur, altta
 * yalniz kure ve beyaz yazi vardir, yazinin arkasinda koyu bir ton. Dugme yoktur: "bitir" ya da bos yere dokunmak kapatir,
 * "uygulamayi ac" uygulamayi acar, kureye dokunmak durdurur ya da yeniden dinletir. Arama ve mesaj onayi sesle sorulur.
 * Ekran kilitliyken once kilidin acilmasi istenir: FRIDAY sohbetleri okuyabildigi ve komut calistirabildigi icin kilitli
 * telefondan kullanilamaz.
 */
public class AsistanActivity extends Activity implements Ses.Host, Istemci.Dinleyici {
    static final int CLOSE_MS = 4000, REQ_MIC = 1, LOGO = 478;   // dp: isik halesiyle birlikte, kurenin yaricapi bunun 6,5'te biri
    static volatile boolean visible;   // PhoneActions: panel ekrandayken uygulama acilabilir
    private static volatile AsistanActivity current;

    private final Handler main = new Handler(Looper.getMainLooper());
    private final Runnable autoClose = this::finish;
    private Ses ses;
    private Istemci net;
    private LogoView logo;
    private LinearLayout col;
    private GolgeYazi said, answer;
    private ScrollView scroll;
    private final StringBuilder text = new StringBuilder();
    private boolean waiting, asksBack, touched, unlocked, hidden, elsewhere, stopped;
    private String pendingConfirm;   // cevap bekleyen onayin numarasi
    private int rounds, misses;

    @Override
    @SuppressWarnings("deprecation")
    protected void onCreate(Bundle b) {
        super.onCreate(b);
        current = this;
        if (Build.VERSION.SDK_INT >= 27) { setShowWhenLocked(true); setTurnScreenOn(true); }
        else getWindow().addFlags(WindowManager.LayoutParams.FLAG_SHOW_WHEN_LOCKED | WindowManager.LayoutParams.FLAG_TURN_SCREEN_ON);
        getWindow().addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
        getWindow().addFlags(WindowManager.LayoutParams.FLAG_DRAWS_SYSTEM_BAR_BACKGROUNDS);
        getWindow().setStatusBarColor(0);
        getWindow().setNavigationBarColor(0);
        if (Build.VERSION.SDK_INT >= 29) getWindow().setNavigationBarContrastEnforced(false);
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
        touched = elsewhere = false;
        pendingConfirm = null;
        text.setLength(0);
        question("");
        render("");
        if (!hidden) logo.performHapticFeedback(HapticFeedbackConstants.VIRTUAL_KEY);
        ses.start();
    }

    @Override
    public void onRequestPermissionsResult(int code, String[] perms, int[] res) {
        if (res.length > 0 && res[0] == PackageManager.PERMISSION_GRANTED) listen();
        else say("Mikrofon izni olmadan sizi duyamam. Ayarlar > Uygulamalar > FRIDAY > İzinler'den açabilirsiniz.");
    }

    // ------------------------------------------------------------------ Ses

    @Override public void listening(boolean on) {
        if (!on) return;
        logo.state(LogoView.LISTEN);
        if (pendingConfirm == null) question("Dinliyorum");
    }

    @Override public void partial(String t) { question(t); }
    @Override public void level(float db) { logo.level(db); }

    @Override public void heard(String t) {
        if (SozKomut.bitir(t)) { finish(); return; }
        if (SozKomut.uygulamayiAc(t)) { openApp(); return; }
        waiting = true;
        question(t);
        logo.state(LogoView.THINK);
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
        else if (text.length() == 0) question(stopped ? "" : "Duyamadım");
        stopped = false;
        logo.state(LogoView.IDLE);
        closeSoon();
    }

    // ------------------------------------------------------------------ FRIDAY'in cevabi

    @Override public void sentence(String t) {
        if (!waiting) return;
        text.append(t);
        render(text.toString());
        logo.state(LogoView.SPEAK);
        ses.part(t);
    }

    @Override public void answered(String t, boolean spoken) {
        if (!waiting) return;
        text.setLength(0);
        text.append(t);
        render(t);
        logo.state(LogoView.SPEAK);
        asksBack = Ses.clean(t).endsWith("?");
        if (!ses.active()) { closeSoon(); return; }
        if (!spoken) ses.part(t);
        ses.finish();
    }

    @Override public void working(String tool) { }

    /** Kurallar uygulamadaki onayla ayni: acik bir "evet" gelmeden arama yapilmaz, mesaj gitmez. Sesle yalniz arama ve mesaj
     *  onaylanir; komut calistirma gibi baska bir onay uygulamadaki karta kalir. */
    @Override public void confirm(String id, String kind, String body) {
        if (!waiting || ses == null || !ses.active()) return;   // bu panelin istegi degil: uygulamada durur
        pendingConfirm = id;
        misses = 0;
        main.removeCallbacks(autoClose);
        if (!kind.equals("mesaj") && !kind.equals("telefon araması")) {
            elsewhere = true;
            render(body.trim() + "\nBunu uygulamada onaylayın.");
            ses.part("Bunu uygulamada onaylamanız gerekiyor.");
            return;
        }
        render(body.trim() + "\nEvet mi, hayır mı?");
        ask(id, body.trim() + " Onaylıyor musunuz, evet mi hayır mı?");
    }

    private void ask(String id, String q) {
        logo.state(LogoView.SPEAK);
        ses.ask(q, t -> {
            if (!id.equals(pendingConfirm)) return;
            int c = SozKomut.onay(t);
            if (c == SozKomut.YOK && misses++ < 1) { ask(id, "Anlayamadım. Evet mi, hayır mı?"); return; }
            pendingConfirm = null;
            question(c == SozKomut.EVET ? "Evet" : "Hayır");   // net bir evet yoksa yapilmaz
            render("");
            logo.state(LogoView.THINK);
            net.answerConfirm(id, c == SozKomut.EVET);
        });
    }

    @Override public void confirmDone(String id) {
        if (!id.equals(pendingConfirm)) return;
        pendingConfirm = null;
        elsewhere = false;
        if (ses != null) ses.cancelAsk();
        render("");
        logo.state(LogoView.THINK);
    }

    @Override public void failed(String why) {
        waiting = false;
        text.setLength(0);
        text.append(why);
        say(why);
        if (ses != null && ses.active()) ses.stop(); else closeSoon();
    }

    // ------------------------------------------------------------------ ekran

    private void say(String s) { question(""); render(s); logo.state(LogoView.IDLE); }

    private void question(String s) { put(said, s); }

    private void render(String s) {
        String t = s.replaceAll("[*_#`]", "").trim();
        answer.setTextSize(t.length() > 150 ? 18 : 23);
        put(answer, t);
        scroll.post(() -> scroll.fullScroll(View.FOCUS_DOWN));
    }

    private static void put(GolgeYazi v, String s) {
        v.setText(s);
        v.setVisibility(s.isEmpty() ? View.GONE : View.VISIBLE);
    }

    private void closeSoon() {
        waiting = false;
        logo.state(LogoView.IDLE);
        main.removeCallbacks(autoClose);
        if (hidden) finish();
        else if (!touched) main.postDelayed(autoClose, elsewhere ? 2 * CLOSE_MS : CLOSE_MS);
        else Uyandirma.release();
    }

    /** Kureye dokunmak: konusuyor ya da dusunuyorsa durdurur, bosta ise yeniden dinler. */
    private void onOrb() {
        touched = false;
        if (ses == null || !ses.active()) { if (unlocked) { rounds = 0; listen(); } return; }
        if (waiting) net.cancel();
        waiting = false;
        pendingConfirm = null;
        stopped = true;
        ses.stop();
    }

    private void openApp() {
        startActivity(new Intent(this, MainActivity.class).setAction(MainActivity.ACTION_CHAT).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK));
        finish();
    }

    @SuppressWarnings("deprecation")
    private void build() {
        FrameLayout root = new FrameLayout(this);   // zemin yok: arkadaki ekran oldugu gibi gorunur
        root.setSystemUiVisibility(View.SYSTEM_UI_FLAG_LAYOUT_STABLE | View.SYSTEM_UI_FLAG_LAYOUT_FULLSCREEN | View.SYSTEM_UI_FLAG_LAYOUT_HIDE_NAVIGATION);
        root.setOnClickListener(v -> finish());
        root.setContentDescription("Kapat");
        col = new LinearLayout(this);
        col.setOrientation(LinearLayout.VERTICAL);
        col.setGravity(Gravity.CENTER_HORIZONTAL);
        col.setClipChildren(false);
        col.setClipToPadding(false);
        said = new GolgeYazi(this, 17, GolgeYazi.tip(this, "inter-medium.otf"));
        said.setMaxLines(4);
        col.addView(said, new LinearLayout.LayoutParams(-2, -2));
        final int max = getResources().getDisplayMetrics().heightPixels / 2;
        scroll = new ScrollView(this) {
            @Override protected void onMeasure(int w, int h) { super.onMeasure(w, MeasureSpec.makeMeasureSpec(max, MeasureSpec.AT_MOST)); }
            @Override public boolean dispatchTouchEvent(android.view.MotionEvent e) { stay(); return super.dispatchTouchEvent(e); }
        };
        scroll.setVerticalScrollBarEnabled(false);
        scroll.setOverScrollMode(View.OVER_SCROLL_NEVER);
        answer = new GolgeYazi(this, 23, GolgeYazi.tip(this, "inter-semibold.otf"));
        answer.setAccessibilityLiveRegion(View.ACCESSIBILITY_LIVE_REGION_POLITE);
        answer.setOnClickListener(v -> { if (elsewhere) openApp(); });
        scroll.addView(answer, new FrameLayout.LayoutParams(-2, -2, Gravity.CENTER_HORIZONTAL));
        LinearLayout.LayoutParams sp = new LinearLayout.LayoutParams(-2, -2);
        sp.topMargin = -dp(32);
        col.addView(scroll, sp);
        logo = new LogoView(this);
        logo.setOnClickListener(v -> onOrb());
        FrameLayout.LayoutParams lp = new FrameLayout.LayoutParams(dp(LOGO), dp(LOGO), Gravity.BOTTOM | Gravity.CENTER_HORIZONTAL);
        root.setClipChildren(false);
        root.addView(logo, lp);
        root.addView(col, new FrameLayout.LayoutParams(-1, -2, Gravity.BOTTOM));
        bottomInset(0);
        root.setOnApplyWindowInsetsListener((v, in) -> { bottomInset(in.getSystemWindowInsetBottom()); return in; });
        setContentView(root);
        question("");
        render("");
        logo.setAlpha(0);
        logo.setScaleX(.7f);
        logo.setScaleY(.7f);
        logo.animate().alpha(1).scaleX(1).scaleY(1).setDuration(260).setInterpolator(new DecelerateInterpolator()).start();
    }

    /** Kurenin merkezi alttan 149, yazinin sonu 264 dp yukarida; gezinme cubugu varsa onun ustunden sayilir. */
    private void bottomInset(int px) {
        ((FrameLayout.LayoutParams) logo.getLayoutParams()).bottomMargin = px + dp(149 - LOGO / 2);
        ((FrameLayout.LayoutParams) col.getLayoutParams()).bottomMargin = px + dp(244);
        logo.requestLayout();
        col.requestLayout();
    }

    /** Kullanici cevabi okuyor / kaydiriyor: panel kendiliginden kapanmasin. */
    private void stay() { touched = true; main.removeCallbacks(autoClose); }

    private int dp(int v) { return Math.round(v * getResources().getDisplayMetrics().density); }

    // ------------------------------------------------------------------ ekran okunurken yol verme (PhoneActions, arka plan)

    /** FRIDAY ekrana bakarken panel bir anligina gorunmez olur; dokunma da almaz ki sistem arkadaki pencereyi bildirsin.
     *  Panel ekranda degilse false. */
    static boolean hide(boolean on) {
        AsistanActivity a = current;
        if (a == null || on && !visible) return false;
        CountDownLatch done = new CountDownLatch(1);
        a.main.post(() -> {
            WindowManager.LayoutParams p = a.getWindow().getAttributes();
            int f = WindowManager.LayoutParams.FLAG_NOT_TOUCHABLE | WindowManager.LayoutParams.FLAG_NOT_FOCUSABLE;
            p.flags = on ? p.flags | f : p.flags & ~f;
            p.alpha = on ? 0f : 1f;
            a.getWindow().setAttributes(p);
            done.countDown();
        });
        try { return done.await(1, TimeUnit.SECONDS) || on; } catch (InterruptedException e) { return true; }
    }

    /** Dokunma, yazma, geri: panel arkaya gecer, komut asil uygulamada calisir; cevap sesli okunur. */
    static void stepAside() {
        AsistanActivity a = current;
        if (a == null || !visible) return;
        a.main.post(() -> a.moveTaskToBack(true));
        for (int i = 0; i < 15 && visible; i++) SystemClock.sleep(100);
        SystemClock.sleep(300);
    }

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
        if (current == this) current = null;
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
