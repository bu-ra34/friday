package com.friday.app;

import android.Manifest;
import android.app.Activity;
import android.app.AlertDialog;
import android.content.ActivityNotFoundException;
import android.content.ClipData;
import android.content.ClipboardManager;
import android.content.Context;
import android.content.Intent;
import android.content.SharedPreferences;
import android.content.pm.PackageManager;
import android.graphics.Color;
import android.graphics.Typeface;
import android.graphics.drawable.GradientDrawable;
import android.net.Uri;
import android.net.http.SslError;
import android.os.Bundle;
import android.os.PowerManager;
import android.provider.Settings;
import android.text.InputType;
import android.view.Gravity;
import android.view.KeyEvent;
import android.view.View;
import android.view.ViewGroup;
import android.webkit.JavascriptInterface;
import android.webkit.PermissionRequest;
import android.webkit.SslErrorHandler;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceError;
import android.webkit.WebResourceRequest;
import android.webkit.WebResourceResponse;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.Button;
import android.widget.EditText;
import android.widget.FrameLayout;
import android.widget.LinearLayout;
import android.widget.ScrollView;
import android.widget.TextView;
import android.widget.Toast;

import com.google.mlkit.vision.barcode.common.Barcode;
import com.google.mlkit.vision.codescanner.GmsBarcodeScannerOptions;
import com.google.mlkit.vision.codescanner.GmsBarcodeScanning;

import java.util.Locale;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

/**
 * FRIDAY telefon uygulamasi. Ilk acilista esleştirme ekrani (Tailscale + QR / yapistir),
 * sonra PC'deki FRIDAY PWA'sini (https://<pc>.<tailnet>.ts.net/?t=<token>) tam ekran WebView'de acar.
 */
public class MainActivity extends Activity {
    static final String TS_PKG = "com.tailscale.ipn";
    static final int BG = Color.parseColor("#05070d"), CARD = Color.parseColor("#10141f"),
        GOLD = Color.parseColor("#f5b84b"), TEXT = Color.parseColor("#e6edf3"),
        MUTED = Color.parseColor("#8b94a7"), OK = Color.parseColor("#4ade80"), RED = Color.parseColor("#ff6474");
    static final int REQ_MIC = 1;

    private SharedPreferences prefs;
    private FrameLayout root;
    private WebView web;
    private View errorView;
    private TextView tsStatus;
    private Button tsButton;
    private PermissionRequest pendingWebPerm;
    private PhoneActions phone;
    // "Aramalari FRIDAY cevaplasin" ana anahtari (ekranin ustunde; PC Telefon sekmesiyle iki yonlu esitlenir)
    private android.widget.Switch ansSwitch;
    private android.widget.CheckBox ansDnd;
    private TextView ansReason;
    private boolean ansBinding;
    private android.content.BroadcastReceiver ansDndWatch;
    private final SharedPreferences.OnSharedPreferenceChangeListener ansListener = (sp, k) -> {
        if (k != null && k.startsWith("busy")) runOnUiThread(this::renderAnswer);  // PC'den geldi / bildirimden
    };
    private volatile String pageHost = "";  // o an yuklu sayfanin adresi (JavaBridge is parcacigi okur)
    static volatile boolean inForeground;   // PhoneActions: on plandaysak arka plan baslatma kisiti yok

    @Override
    protected void onCreate(Bundle b) {
        super.onCreate(b);
        getWindow().setStatusBarColor(BG);
        getWindow().setNavigationBarColor(BG);
        prefs = getSharedPreferences("friday", MODE_PRIVATE);
        root = new FrameLayout(this);
        root.setBackgroundColor(BG);
        setContentView(root);
        if (savedUrl().isEmpty()) showOnboarding(); else { showWeb(); LinkService.start(this); }
    }

    @Override
    protected void onResume() {
        super.onResume();
        inForeground = true;
        prefs.registerOnSharedPreferenceChangeListener(ansListener);
        if (ansDndWatch == null) {
            ansDndWatch = new android.content.BroadcastReceiver() {
                @Override public void onReceive(Context c, Intent i) { renderAnswer(); }
            };
            registerReceiver(ansDndWatch,
                new android.content.IntentFilter(android.app.NotificationManager.ACTION_INTERRUPTION_FILTER_CHANGED));
        }
        renderAnswer();
        refreshTailscale();  // Play Store'dan donunce ✓ guncellensin
        if (web != null && errorView != null) { hideError(); web.loadUrl(savedUrl()); }  // Tailscale'den donunce yeniden dene
        if (web != null) root.postDelayed(this::nextSetupPrompt, 1200);
    }

    @Override
    protected void onPause() {
        inForeground = false;
        prefs.unregisterOnSharedPreferenceChangeListener(ansListener);
        if (ansDndWatch != null) { try { unregisterReceiver(ansDndWatch); } catch (Exception ignored) { } ansDndWatch = null; }
        super.onPause();
    }

    private String savedUrl() { return pairedUrl(this); }

    /** Eslesmis FRIDAY adresi (?t=anahtar ile); LinkService de buradan okur. */
    static String pairedUrl(Context c) {
        String u = c.getSharedPreferences("friday", MODE_PRIVATE).getString("url", "");
        return u.isEmpty() ? BuildConfig.DEFAULT_URL : u;
    }

    // ------------------------------------------------------------------ Arka plan izinleri (bir kez aciklanir)

    static final String[] SETUP = {"overlay", "battery", "access"};

    private boolean setupOk(String k) {
        switch (k) {
            case "overlay": return android.os.Build.VERSION.SDK_INT < 29 || Settings.canDrawOverlays(this);
            case "battery": {
                PowerManager pm = (PowerManager) getSystemService(POWER_SERVICE);
                return pm == null || pm.isIgnoringBatteryOptimizations(getPackageName());
            }
            default: return FridayAccess.enabled(this);
        }
    }

    private String setupTitle(String k) {
        switch (k) {
            case "overlay": return "Arka planda uygulama açma";
            case "battery": return "Pil kısıtlaması";
            default: return "WhatsApp mesajı gönderme";
        }
    }

    private String setupText(String k) {
        switch (k) {
            case "overlay": return "FRIDAY telefonunuz cebinizdeyken de bilgisayardan gelen \"Spotify'ı aç\", \"alarm kur\" "
                + "gibi komutları yapabilsin diye Android \"Diğer uygulamaların üzerinde göster\" izni istiyor.\n\n"
                + "Açılan listede FRIDAY'i bulup izni açın.";
            case "battery": return "Android pil tasarrufu, ekran kapalıyken FRIDAY'in bilgisayarla bağlantısını kesebilir. "
                + "Komutlar her zaman ulaşsın diye FRIDAY'i pil kısıtlamasından muaf tutun.";
            default: return "FRIDAY bilgisayardan gelen komutlarla telefonunuzu sizin yerinize kullanabilsin (WhatsApp / "
                + "Instagram mesajı, ekrana bakma, dokunma, yazma) diye Erişilebilirlik ayarlarında \"FRIDAY telefon kontrolü\"nü "
                + "açın. Yalnız bilgisayardan bir komut çalışırken ekranı okur ve kullanır.\n\n"
                + "Gri / açılmıyorsa: Ayarlar > Uygulamalar > FRIDAY > ⋮ > \"Kısıtlanmış ayarlara izin ver\", sonra tekrar deneyin.";
        }
    }

    private void openSetup(String k) {
        Intent i;
        if (k.equals("overlay")) i = new Intent(Settings.ACTION_MANAGE_OVERLAY_PERMISSION, Uri.parse("package:" + getPackageName()));
        else if (k.equals("battery")) i = new Intent(Settings.ACTION_REQUEST_IGNORE_BATTERY_OPTIMIZATIONS,
            Uri.parse("package:" + getPackageName()));
        else i = new Intent(Settings.ACTION_ACCESSIBILITY_SETTINGS);
        try { startActivity(i); }
        catch (ActivityNotFoundException e) {
            try { startActivity(new Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS, Uri.parse("package:" + getPackageName()))); }
            catch (ActivityNotFoundException ignored) { Toast.makeText(this, "Ayar ekranı açılamadı.", Toast.LENGTH_LONG).show(); }
        }
    }

    private boolean prompting;

    /** Eksik arka plan izinlerinden henuz aciklanmamis ilkini BIR KEZ aciklar (sonrakiler donuste). */
    private void nextSetupPrompt() {
        if (prompting || web == null || isFinishing() || !inForeground) return;
        for (String k : SETUP) {
            if (setupOk(k) || prefs.getBoolean("asked_" + k, false)) continue;
            prefs.edit().putBoolean("asked_" + k, true).apply();
            prompting = true;
            new AlertDialog.Builder(this).setTitle(setupTitle(k)).setMessage(setupText(k))
                .setPositiveButton("Ayarı aç", (d, w) -> openSetup(k))
                .setNegativeButton("Sonra", null)
                .setOnDismissListener(d -> prompting = false).show();
            return;
        }
    }

    /** Uzun basma menusu: izinlerin durumu, dokununca ilgili ayar. */
    private void showSetup() {
        String[] items = new String[SETUP.length];
        for (int i = 0; i < SETUP.length; i++) items[i] = (setupOk(SETUP[i]) ? "✓  " : "✗  ") + setupTitle(SETUP[i]);
        new AlertDialog.Builder(this).setTitle("Arka plan izinleri").setItems(items, (d, i) ->
            new AlertDialog.Builder(this).setTitle(setupTitle(SETUP[i])).setMessage(setupText(SETUP[i]))
                .setPositiveButton("Ayarı aç", (d2, w) -> openSetup(SETUP[i]))
                .setNegativeButton("Kapat", null).show())
            .setNegativeButton("Kapat", null).show();
    }

    // ------------------------------------------------------------------ Esleştirme ekrani

    private void showOnboarding() {
        root.removeAllViews();
        destroyWeb();
        ScrollView sv = new ScrollView(this);
        LinearLayout col = new LinearLayout(this);
        col.setOrientation(LinearLayout.VERTICAL);
        col.setPadding(dp(22), dp(36), dp(22), dp(28));
        sv.addView(col);

        TextView title = text("FRIDAY", 34, GOLD, true);
        title.setLetterSpacing(0.25f);
        title.setGravity(Gravity.CENTER);
        col.addView(title);
        TextView sub = text("Telefonu bilgisayarındaki FRIDAY'e bağlayalım. Üç adım, bir kere yapılır.", 15, MUTED, false);
        sub.setGravity(Gravity.CENTER);
        sub.setPadding(0, dp(6), 0, dp(22));
        col.addView(sub);

        // ① Tailscale
        LinearLayout c1 = card(col);
        LinearLayout head = new LinearLayout(this);
        head.setGravity(Gravity.CENTER_VERTICAL);
        head.addView(text("①  Tailscale", 20, TEXT, true), new LinearLayout.LayoutParams(0, -2, 1));
        tsStatus = text("", 22, OK, true);
        head.addView(tsStatus);
        c1.addView(head);
        c1.addView(hint("Telefon, bilgisayara Tailscale üzerinden güvenle ulaşır. Uygulamayı kurup "
            + "bilgisayardakiyle AYNI hesapla giriş yapın ve bağlantıyı (VPN) açın."));
        c1.addView(hint("İpucu: Tailscale kendiliğinden kapanmasın diye Android Ayarlar > Ağ (Bağlantılar) > VPN > "
            + "Tailscale ⚙ > \"Her zaman açık VPN\"i açın."));
        tsButton = button("", true);
        tsButton.setOnClickListener(v -> { if (tailscaleInstalled()) openTailscale(); else installTailscale(); });
        c1.addView(tsButton);

        // ② Bağlan
        LinearLayout c2 = card(col);
        c2.addView(text("②  Bağlan", 20, TEXT, true));
        c2.addView(hint("Bilgisayarda FRIDAY'in gösterdiği QR kodu tarayın. "
            + "QR yoksa bağlantı kodunu kopyalayıp buraya yapıştırın."));
        Button scan = button("QR kodu tara", true);
        scan.setTextSize(19);
        scan.setMinHeight(dp(64));
        scan.setOnClickListener(v -> scanQr());
        c2.addView(scan);
        Button paste = button("Bağlantı kodunu yapıştır", false);
        paste.setOnClickListener(v -> pasteCode());
        c2.addView(paste);

        // ③ İzinler
        LinearLayout c3 = card(col);
        c3.addView(text("③  İzinler", 20, TEXT, true));
        c3.addView(hint("Mikrofon, bildirim, kişiler, arama ve SMS izinleri tek seferde istenir: Android her biri "
            + "için sırayla sorar, \"İzin ver\"e basmanız yeterli."));
        Button perms = button("İzinleri ver", false);
        perms.setOnClickListener(v -> askAllPerms());
        c3.addView(perms);

        root.addView(sv);
        refreshTailscale();
    }

    private void refreshTailscale() {
        if (tsStatus == null || tsButton == null || tsStatus.getParent() == null) return;
        boolean inst = tailscaleInstalled();
        tsStatus.setText(inst ? "✓" : "");
        tsButton.setText(inst ? "Tailscale'i aç" : "Tailscale'i yükle");
    }

    private void scanQr() {
        try {
            GmsBarcodeScannerOptions opt = new GmsBarcodeScannerOptions.Builder()
                .setBarcodeFormats(Barcode.FORMAT_QR_CODE).build();
            GmsBarcodeScanning.getClient(this, opt).startScan()
                .addOnSuccessListener(code -> acceptCode(code.getRawValue()))
                .addOnFailureListener(e -> scanFallback("QR tarayıcı açılamadı (" + e.getMessage() + ")."));
        } catch (Throwable t) {  // Google Play Hizmetleri yok / eski
            scanFallback("Bu telefonda QR tarayıcı yok.");
        }
    }

    private void scanFallback(String why) {
        new AlertDialog.Builder(this).setTitle("QR taranamadı")
            .setMessage(why + "\n\nTelefonun kamera uygulamasıyla QR'ı okutup çıkan bağlantıyı kopyalayın, "
                + "sonra \"Bağlantı kodunu yapıştır\"a basın.")
            .setPositiveButton("Yapıştır", (d, w) -> pasteCode())
            .setNegativeButton("Kapat", null).show();
    }

    private void pasteCode() {
        String clip = "";
        ClipboardManager cm = (ClipboardManager) getSystemService(CLIPBOARD_SERVICE);
        if (cm != null && cm.hasPrimaryClip()) {
            ClipData cd = cm.getPrimaryClip();
            if (cd != null && cd.getItemCount() > 0) {
                CharSequence cs = cd.getItemAt(0).coerceToText(this);
                if (cs != null) clip = cs.toString().trim();
            }
        }
        if (!clip.isEmpty() && parse(clip).url != null) { acceptCode(clip); return; }
        askCode(clip);
    }

    private void askCode(String prefill) {
        final EditText e = new EditText(this);
        e.setInputType(InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_VARIATION_URI);
        e.setHint("https://bilgisayar.xxxx.ts.net/?t=...");
        e.setText(prefill);
        new AlertDialog.Builder(this).setTitle("Bağlantı kodu").setView(pad(e))
            .setPositiveButton("Bağlan", (d, w) -> acceptCode(e.getText().toString()))
            .setNegativeButton("İptal", null).show();
    }

    /** Taranan / yapistirilan kodu dogrular, gerekirse uyarir, kaydedip baglanir. */
    private void acceptCode(String raw) {
        Parsed p = parse(raw);
        if (p.url == null) {
            new AlertDialog.Builder(this).setTitle("Bağlantı kodu geçersiz").setMessage(p.msg)
                .setPositiveButton("Elle gir", (d, w) -> askCode(raw == null ? "" : raw.trim()))
                .setNegativeButton("Kapat", null).show();
            return;
        }
        if (p.msg != null) {
            new AlertDialog.Builder(this).setTitle("Dikkat").setMessage(p.msg)
                .setPositiveButton("Yine de bağlan", (d, w) -> savePairing(p.url))
                .setNegativeButton("İptal", null).show();
            return;
        }
        savePairing(p.url);
    }

    private void savePairing(String url) {
        prefs.edit().putString("url", url).apply();
        Toast.makeText(this, "Eşleştirildi", Toast.LENGTH_SHORT).show();
        showWeb();
        LinkService.stop(this);  // yeni adres/anahtarla yeniden baslasin
        LinkService.start(this);
    }

    static final class Parsed {
        final String url, msg;  // url==null -> msg hata; url!=null && msg!=null -> uyari
        Parsed(String url, String msg) { this.url = url; this.msg = msg; }
    }

    static Parsed parse(String raw) {
        if (raw == null || raw.trim().isEmpty()) return new Parsed(null, "Kod boş.");
        String s = raw.trim();
        Matcher m = Pattern.compile("(?i)https?://\\S+").matcher(s);
        if (m.find()) s = m.group();
        else if (!s.contains("://")) s = (s.contains(".ts.net") ? "https://" : "http://") + s.split("\\s+")[0];
        Uri u = Uri.parse(s);
        String scheme = u.getScheme() == null ? "" : u.getScheme().toLowerCase(Locale.ROOT);
        String host = u.getHost() == null ? "" : u.getHost().toLowerCase(Locale.ROOT);
        if (!(scheme.equals("https") || scheme.equals("http")) || host.isEmpty())
            return new Parsed(null, "Bu bir FRIDAY bağlantısı değil. Beklenen biçim:\nhttps://bilgisayar.xxxx.ts.net/?t=...");
        String t = null;
        try { t = u.getQueryParameter("t"); } catch (Exception ignored) { }
        if (t == null || t.isEmpty())
            return new Parsed(null, "Bağlantıda eşleştirme anahtarı (t=...) yok. Kodu bilgisayardaki FRIDAY'den yeniden alın.");
        if (scheme.equals("https") && host.endsWith(".ts.net")) return new Parsed(s, null);
        return new Parsed(s, "Bu adres bir Tailscale (.ts.net) adresi değil"
            + (scheme.equals("http") ? " ve şifresiz (http)" : "") + ".\n\nYalnızca aynı Wi-Fi ağındayken çalışır; dışarıdayken bağlanamazsınız.");
    }

    // ------------------------------------------------------------------ WebView

    private void showWeb() {
        root.removeAllViews();
        tsStatus = null;
        tsButton = null;
        web = new WebView(this);
        web.setBackgroundColor(BG);
        WebSettings s = web.getSettings();
        s.setJavaScriptEnabled(true);
        s.setDomStorageEnabled(true);
        s.setDatabaseEnabled(true);
        s.setMediaPlaybackRequiresUserGesture(false);
        web.setWebViewClient(new WebViewClient() {
            @Override
            public void onPageStarted(WebView v, String url, android.graphics.Bitmap icon) {
                pageHost = hostOf(url);
            }

            /** Eslesen FRIDAY adresinin disindaki linkler WebView'de degil, telefonun tarayicisinda acilir. */
            @Override
            public boolean shouldOverrideUrlLoading(WebView v, WebResourceRequest r) {
                Uri u = r.getUrl();
                if (hostOf(u.toString()).equals(pairedHost())) return false;
                try { startActivity(new Intent(Intent.ACTION_VIEW, u)); } catch (ActivityNotFoundException ignored) { }
                return true;
            }

            @Override
            public void onReceivedError(WebView v, WebResourceRequest r, WebResourceError e) {
                if (r.isForMainFrame())
                    showError(String.valueOf(e.getDescription()), LinkService.netKind(MainActivity.this, savedUrl()));
            }

            @Override
            public void onReceivedHttpError(WebView v, WebResourceRequest r, WebResourceResponse resp) {
                int c = resp.getStatusCode();
                if (r.isForMainFrame() && (c == 401 || c == 403 || c == 502 || c == 503 || c == 504))
                    showError("HTTP " + c, LinkService.httpKind(c));
            }

            @Override
            public void onReceivedSslError(WebView v, SslErrorHandler h, SslError e) {
                h.cancel();
                showError("Sertifika hatası: " + e.getPrimaryError(), "ssl");
            }
        });
        web.setWebChromeClient(new WebChromeClient() {
            @Override
            public void onPermissionRequest(PermissionRequest r) { runOnUiThread(() -> handleWebPermission(r)); }
        });
        web.setOnLongClickListener(v -> { showMenu(); return true; });
        if (phone == null) phone = new PhoneActions(this, this);
        web.addJavascriptInterface(new Bridge(), "FridayAndroid");
        LinearLayout page = new LinearLayout(this);
        page.setOrientation(LinearLayout.VERTICAL);
        page.addView(answerBar(), new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT,
            ViewGroup.LayoutParams.WRAP_CONTENT));
        page.addView(web, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, 0, 1f));
        root.addView(page);
        renderAnswer();
        web.loadUrl(savedUrl());
        if (!prefs.getBoolean(K_PERMS, false) && !missingPerms(true).isEmpty()) {
            prompting = true;  // arka plan izni sorulari izin akisiyla cakismasin
            root.postDelayed(this::askAllPerms, 600);
        } else {
            java.util.List<String> need = missingPerms(false);  // mikrofon, bildirim, kisiler
            if (!need.isEmpty()) requestPermissions(need.toArray(new String[0]), REQ_MIC);
        }
    }

    /** Ekranin ustundeki anahtar: "Aramalari FRIDAY cevaplasin" + durum/neden + "Rahatsiz Etme acikken otomatik".
     *  ACIK: WhatsApp aramalarini PC'deki FRIDAY cevaplar, hucresel aramalar reddedilip arayana SMS gider.
     *  KAPALI: hicbir arama cevaplanmaz, Rahatsiz Etme acik olsa bile. */
    private View answerBar() {
        LinearLayout bar = new LinearLayout(this);
        bar.setOrientation(LinearLayout.VERTICAL);
        bar.setBackgroundColor(CARD);
        bar.setPadding(dp(16), dp(8), dp(12), dp(6));
        ansSwitch = new android.widget.Switch(this);
        ansSwitch.setText("Aramaları FRIDAY cevaplasın");
        ansSwitch.setTextColor(TEXT);
        ansSwitch.setTextSize(17);
        ansSwitch.setTypeface(Typeface.DEFAULT_BOLD);
        ansSwitch.setMinHeight(dp(44));
        ansSwitch.setOnCheckedChangeListener((b, on) -> {
            if (ansBinding) return;
            CallAgent.setAnswer(this, on);
            renderAnswer();
            toast(CallAgent.busyStatus(this));
        });
        bar.addView(ansSwitch, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT,
            ViewGroup.LayoutParams.WRAP_CONTENT));
        LinearLayout row = new LinearLayout(this);
        row.setGravity(Gravity.CENTER_VERTICAL);
        ansReason = text("", 13, MUTED, true);
        row.addView(ansReason, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f));
        ansDnd = new android.widget.CheckBox(this);
        ansDnd.setText("Rahatsız Etme açıkken otomatik");
        ansDnd.setTextColor(MUTED);
        ansDnd.setTextSize(12);
        ansDnd.setOnCheckedChangeListener((b, on) -> {
            if (ansBinding) return;
            CallAgent.setDndAuto(this, on);
            renderAnswer();
        });
        row.addView(ansDnd);
        bar.addView(row);
        return bar;
    }

    private void renderAnswer() {
        if (ansSwitch == null) return;
        ansBinding = true;
        boolean on = CallAgent.busyNow(this);
        ansSwitch.setChecked(on);
        ansDnd.setChecked(prefs.getBoolean(CallAgent.K_DND, true));
        String r = CallAgent.reason(this);
        if (!on && CallAgent.dndOn(this) && prefs.getBoolean(CallAgent.K_DND, true)) r += " (Rahatsız Etme açık ama anahtar kapalı)";
        ansReason.setText(r);
        ansReason.setTextColor(on ? OK : MUTED);
        ansBinding = false;
    }

    private void destroyWeb() {
        if (web == null) return;
        web.stopLoading();
        web.destroy();
        web = null;
        errorView = null;
    }

    /** Sayfa mikrofon isterse: Android izni varsa ver, yoksa once Android iznini iste. */
    private void handleWebPermission(PermissionRequest r) {
        boolean audio = false;
        for (String res : r.getResources()) if (PermissionRequest.RESOURCE_AUDIO_CAPTURE.equals(res)) audio = true;
        if (!audio) { r.deny(); return; }
        if (checkSelfPermission(Manifest.permission.RECORD_AUDIO) == PackageManager.PERMISSION_GRANTED) {
            r.grant(new String[]{PermissionRequest.RESOURCE_AUDIO_CAPTURE});
        } else {
            pendingWebPerm = r;
            requestPermissions(new String[]{Manifest.permission.RECORD_AUDIO}, REQ_MIC);
        }
    }

    // ------------------------------------------------------------------ Sayfa <-> telefon (window.FridayAndroid)

    static String hostOf(String url) {
        try {
            Uri u = Uri.parse(url);
            String h = u.getHost() == null ? "" : u.getHost().toLowerCase(Locale.ROOT);
            return h.isEmpty() ? "" : (u.getScheme() == null ? "" : u.getScheme().toLowerCase(Locale.ROOT)) + "://" + h
                + (u.getPort() > 0 ? ":" + u.getPort() : "");
        } catch (Exception e) { return ""; }
    }

    private String pairedHost() { return hostOf(savedUrl()); }

    /** Arayuz sadece eslesen FRIDAY adresinin sayfasina hizmet eder (baska bir site yuklenirse hicbir sey yapmaz). */
    private boolean trusted() {
        String p = pairedHost();
        return !p.isEmpty() && p.equals(pageHost);
    }

    final class Bridge {
        @JavascriptInterface
        public boolean available() { return trusted(); }

        @JavascriptInterface
        public String version() { return trusted() ? BuildConfig.VERSION_NAME : ""; }

        @JavascriptInterface
        public String run(String action, String arg) {
            if (!trusted()) return "Bu sayfa telefona komut veremez.";
            return phone.run(action, arg);
        }

        /** url: ayni FRIDAY adresindeki /api/update/apk?t=... (anahtar PC'de; GitHub'a telefon gitmez). */
        @JavascriptInterface
        public String installUpdate(String url) {
            if (!trusted() || !hostOf(url).equals(pairedHost()) || !Uri.parse(url).getPath().equals("/api/update/apk"))
                return "Geçersiz güncelleme adresi.";
            new Thread(() -> Updater.install(MainActivity.this, url), "friday-update").start();
            return "İndiriliyor…";
        }
    }

    @Override
    public void onRequestPermissionsResult(int code, String[] perms, int[] res) {
        if (code == REQ_ALL || code == REQ_CALL) { permsDone(perms, res); return; }
        if (code != REQ_MIC || pendingWebPerm == null) return;
        if (res.length > 0 && res[0] == PackageManager.PERMISSION_GRANTED)
            pendingWebPerm.grant(new String[]{PermissionRequest.RESOURCE_AUDIO_CAPTURE});
        else {
            pendingWebPerm.deny();
            Toast.makeText(this, "Mikrofon izni olmadan sesli komut çalışmaz.", Toast.LENGTH_LONG).show();
        }
        pendingWebPerm = null;
    }

    /** kind: LinkService.explain turleri (ts_off, ts_missing, pc_off, friday_off, auth, ssl). */
    private void showError(String detail, String kind) {
        if (web == null) return;
        if (errorView != null) root.removeView(errorView);
        ScrollView sv = new ScrollView(this);
        sv.setBackgroundColor(BG);
        LinearLayout col = new LinearLayout(this);
        col.setOrientation(LinearLayout.VERTICAL);
        col.setPadding(dp(22), dp(40), dp(22), dp(28));
        sv.addView(col);
        String[] e = LinkService.explain(kind);
        col.addView(text(e[0], 26, GOLD, true));
        TextView t = text(e[1], 16, TEXT, false);
        t.setPadding(0, dp(14), 0, dp(10));
        col.addView(t);
        TextView d = text("Ayrıntı: " + detail, 12, MUTED, false);
        d.setPadding(0, 0, 0, dp(18));
        col.addView(d);
        boolean tsProblem = kind.equals("ts_off") || kind.equals("ts_missing");
        boolean inst = tailscaleInstalled();
        if (tsProblem) {  // asil cozum ustte
            Button ts = button(inst ? "Tailscale'i aç" : "Tailscale'i yükle", true);
            ts.setOnClickListener(v -> { if (tailscaleInstalled()) openTailscale(); else installTailscale(); });
            col.addView(ts);
        }
        if (kind.equals("auth")) {
            Button re = button("Yeniden eşleştir", true);
            re.setOnClickListener(v -> repair());
            col.addView(re);
        }
        Button retry = button("Tekrar dene", !tsProblem && !kind.equals("auth"));
        retry.setOnClickListener(v -> { hideError(); web.loadUrl(savedUrl()); });
        col.addView(retry);
        if (!tsProblem) {
            Button ts = button(inst ? "Tailscale'i aç" : "Tailscale'i yükle", false);
            ts.setOnClickListener(v -> { if (tailscaleInstalled()) openTailscale(); else installTailscale(); });
            col.addView(ts);
        }
        if (kind.equals("ts_off")) {
            Button vpn = button("VPN ayarları (Her zaman açık)", false);
            vpn.setOnClickListener(v -> {
                try { startActivity(new Intent(Settings.ACTION_VPN_SETTINGS)); }
                catch (ActivityNotFoundException ex) { Toast.makeText(this, "VPN ayarları açılamadı.", Toast.LENGTH_LONG).show(); }
            });
            col.addView(vpn);
        }
        if (!kind.equals("auth")) {
            Button re = button("Yeniden eşleştir", false);
            re.setOnClickListener(v -> repair());
            col.addView(re);
        }
        col.addView(hint("İpucu: Uygulamanın içindeyken ekrana uzun basarak da bu seçeneklere ulaşabilirsiniz. "
            + "Bilgisayarda sorunu bulmak için: telefon_bagla.bat --kontrol"));
        errorView = sv;
        root.addView(sv);
    }

    private void hideError() {
        if (errorView != null) { root.removeView(errorView); errorView = null; }
    }

    private void showMenu() {
        String[] items = {"Yenile", "Adresi düzenle", "Tailscale'i aç", "Arka plan izinleri", "Arama ve SMS izinleri",
            "Meşgul modu: " + (prefs.getBoolean(CallAgent.K_BUSY, false) ? "AÇIK" : "KAPALI"),
            (prefs.getBoolean(CallAgent.K_DND, true) ? "✓  " : "✗  ")
                + "Rahatsız Etme açıkken aramaları reddet ve SMS at",
            "Yeniden eşleştir"};
        new AlertDialog.Builder(this).setTitle("FRIDAY").setItems(items, (d, i) -> {
            if (i == 0) { hideError(); web.loadUrl(savedUrl()); }
            else if (i == 1) editUrl();
            else if (i == 2) { if (tailscaleInstalled()) openTailscale(); else installTailscale(); }
            else if (i == 3) showSetup();
            else if (i == 4) askAllPerms();
            else if (i == 5) toast(CallAgent.busyCommand(this, prefs.getBoolean(CallAgent.K_BUSY, false) ? "off" : "on"));
            else if (i == 6) toast(CallAgent.busyCommand(this, prefs.getBoolean(CallAgent.K_DND, true) ? "dnd off" : "dnd on"));
            else repair();
        }).show();
    }

    private void toast(String s) { Toast.makeText(this, s, Toast.LENGTH_LONG).show(); }

    static final int REQ_CALL = 2;
    static final int REQ_ALL = 3;
    static final String K_PERMS = "perms_v161";  // 1.6.1: tek "Izinleri ver" akisi bir kez kendiliginden gosterilir
    static final String[] CALL_PERMS = {Manifest.permission.ANSWER_PHONE_CALLS,
        Manifest.permission.READ_PHONE_STATE, Manifest.permission.READ_CALL_LOG,
        Manifest.permission.SEND_SMS, Manifest.permission.RECEIVE_SMS, Manifest.permission.READ_SMS,
        Manifest.permission.READ_CONTACTS};

    /** Eksik izinler. all=false: yalniz temel (mikrofon, bildirim, kisiler); all=true: arama ve SMS de. */
    private java.util.List<String> missingPerms(boolean all) {
        java.util.List<String> want = new java.util.ArrayList<>();
        want.add(Manifest.permission.RECORD_AUDIO);
        if (android.os.Build.VERSION.SDK_INT >= 33) want.add(Manifest.permission.POST_NOTIFICATIONS);
        want.add(Manifest.permission.READ_CONTACTS);  // whatsapp: kisiyi rehberde bulmak
        if (all) for (String p : CALL_PERMS) {
            if (p.equals(Manifest.permission.ANSWER_PHONE_CALLS) && android.os.Build.VERSION.SDK_INT < 26) continue;
            if (!want.contains(p)) want.add(p);
        }
        java.util.List<String> need = new java.util.ArrayList<>();
        for (String p : want) if (checkSelfPermission(p) != PackageManager.PERMISSION_GRANTED) need.add(p);
        return need;
    }

    /** "Izinleri ver": once ne icin oldugu tek ekranda aciklanir, sonra TUM izinler tek istekte (Android sirayla
     *  sorar). Ilk acilista bir kez kendiliginden, ayrica eslestirme ekraninda (③) ve uzun basma menusunde
     *  ("Arama ve SMS izinleri"). */
    private void askAllPerms() {
        prefs.edit().putBoolean(K_PERMS, true).apply();
        java.util.List<String> need = missingPerms(true);
        if (need.isEmpty()) {
            prompting = false;
            toast("Tüm izinler verilmiş ✓ " + CallAgent.busyStatus(this));
            return;
        }
        prompting = true;
        new AlertDialog.Builder(this).setTitle("İzinleri ver")
            .setMessage("FRIDAY'in telefonda tam çalışması için birkaç izin gerekiyor; Android her birini sırayla "
                + "soracak.\n\n"
                + "• Mikrofon: sesli komut\n"
                + "• Bildirimler: hatırlatma ve arama özetleri\n"
                + "Arama ve SMS izinleri — meşgulken (meşgul modu ya da Rahatsız Etme) gelen aramayı FRIDAY birkaç "
                + "çalıştan sonra reddeder ve arayana tek bir SMS atar: \"" + SmsAgent.smsText(this) + "\" Arayan "
                + "SMS'le cevap verirse FRIDAY kısa bir yazışmayla not alır (en çok 5 mesaj, 1 saat) ve size özetler.\n"
                + "• Telefon: çalan aramayı görmek ve reddetmek\n"
                + "• Arama kayıtları: arayan numarayı okumak için\n"
                + "• SMS gönderme: arayana bilgi SMS'i ve cevaplar için\n"
                + "• SMS alma/okuma: YALNIZ az önce reddedilen numaradan gelen cevabı görmek için; diğer SMS'lerinize "
                + "dokunulmaz\n"
                + "• Kişiler: arayanın adını özete yazmak ve bilgisayardan \"annemi ara\" gibi isimleri bulmak için\n\n"
                + "Kurallar: yalnız cep numaralarına SMS (kısa kodlara, sabit hatlara asla), aynı numaraya en çok "
                + "30 dakikada bir. FRIDAY kod, şifre, ödeme bilgisi asla vermez. Sesli aramalar bilgisayardaki "
                + "WhatsApp Desktop'tan yapılır.")
            .setPositiveButton("İzinleri ver", (d, w) -> requestPermissions(need.toArray(new String[0]), REQ_ALL))
            .setNegativeButton("Sonra", (d, w) -> prompting = false)
            .setOnCancelListener(d -> prompting = false).show();
    }

    /** Izin sonucu: hepsi verildiyse kisa onay; reddedilen varsa hangileri ve (bir daha sorulamiyorsa) Ayarlar. */
    private void permsDone(String[] perms, int[] res) {
        prompting = false;
        java.util.List<String> denied = new java.util.ArrayList<>();
        boolean blocked = false;
        for (int i = 0; i < perms.length && i < res.length; i++) {
            if (res[i] == PackageManager.PERMISSION_GRANTED) continue;
            String label = permLabel(perms[i]);
            if (!denied.contains(label)) denied.add(label);
            if (!shouldShowRequestPermissionRationale(perms[i])) blocked = true;
        }
        if (denied.isEmpty()) { toast("İzinler verildi ✓ " + CallAgent.busyStatus(this)); return; }
        String msg = "Verilmeyen izinler: " + android.text.TextUtils.join(", ", denied) + ". İlgili özellikler "
            + "bunlar olmadan çalışmaz; uzun basma menüsü > \"Arama ve SMS izinleri\" ile tekrar isteyebilirsiniz.";
        if (!blocked) { toast(msg); return; }
        new AlertDialog.Builder(this).setTitle("Bazı izinler verilmedi")
            .setMessage(msg + "\n\nAndroid bunları artık sormuyor: Ayarlar > Uygulamalar > FRIDAY > İzinler'den açın.")
            .setPositiveButton("Ayarları aç", (d, w) -> {
                try {
                    startActivity(new Intent(android.provider.Settings.ACTION_APPLICATION_DETAILS_SETTINGS,
                        Uri.parse("package:" + getPackageName())));
                } catch (ActivityNotFoundException ignored) { toast("Ayar ekranı açılamadı."); }
            })
            .setNegativeButton("Kapat", null).show();
    }

    private static String permLabel(String p) {
        if (p.endsWith("RECORD_AUDIO")) return "Mikrofon";
        if (p.endsWith("POST_NOTIFICATIONS")) return "Bildirimler";
        if (p.endsWith("CONTACTS")) return "Kişiler";
        if (p.endsWith("CALL_LOG")) return "Arama kayıtları";
        if (p.endsWith("SMS")) return "SMS";
        return "Telefon";
    }

    private void editUrl() {
        final EditText e = new EditText(this);
        e.setInputType(InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_VARIATION_URI);
        e.setText(savedUrl());
        new AlertDialog.Builder(this).setTitle("FRIDAY adresi").setView(pad(e))
            .setPositiveButton("Kaydet", (d, w) -> { hideError(); acceptCode(e.getText().toString()); })
            .setNegativeButton("İptal", null).show();
    }

    private void repair() {
        prefs.edit().remove("url").apply();
        LinkService.stop(this);
        if (web != null) { web.clearCache(true); web.clearHistory(); }
        android.webkit.CookieManager.getInstance().removeAllCookies(null);
        android.webkit.WebStorage.getInstance().deleteAllData();
        if (!BuildConfig.DEFAULT_URL.isEmpty())
            Toast.makeText(this, "Not: bu APK sabit adresle derlendi.", Toast.LENGTH_LONG).show();
        showOnboarding();
    }

    @Override
    public boolean onKeyDown(int k, KeyEvent ev) {
        if (k == KeyEvent.KEYCODE_BACK && web != null && errorView == null && web.canGoBack()) { web.goBack(); return true; }
        return super.onKeyDown(k, ev);
    }

    @Override
    protected void onDestroy() {
        destroyWeb();
        if (phone != null) phone.close();
        super.onDestroy();
    }

    // ------------------------------------------------------------------ Tailscale

    private boolean tailscaleInstalled() { return LinkService.tailscaleInstalled(this); }

    private void openTailscale() {
        Intent i = getPackageManager().getLaunchIntentForPackage(TS_PKG);
        if (i != null) startActivity(i); else installTailscale();
    }

    private void installTailscale() {
        try {
            startActivity(new Intent(Intent.ACTION_VIEW, Uri.parse("market://details?id=" + TS_PKG)));
        } catch (ActivityNotFoundException e) {
            try {
                startActivity(new Intent(Intent.ACTION_VIEW, Uri.parse("https://play.google.com/store/apps/details?id=" + TS_PKG)));
            } catch (ActivityNotFoundException e2) {
                Toast.makeText(this, "Mağaza açılamadı: tailscale.com/download", Toast.LENGTH_LONG).show();
            }
        }
    }

    // ------------------------------------------------------------------ Gorunum yardimcilari

    private int dp(int v) { return Math.round(v * getResources().getDisplayMetrics().density); }

    private TextView text(String s, int sp, int color, boolean bold) {
        TextView t = new TextView(this);
        t.setText(s);
        t.setTextSize(sp);
        t.setTextColor(color);
        if (bold) t.setTypeface(Typeface.DEFAULT_BOLD);
        return t;
    }

    private TextView hint(String s) {
        TextView t = text(s, 14, MUTED, false);
        t.setPadding(0, dp(8), 0, dp(12));
        t.setLineSpacing(0, 1.15f);
        return t;
    }

    private LinearLayout card(LinearLayout parent) {
        LinearLayout c = new LinearLayout(this);
        c.setOrientation(LinearLayout.VERTICAL);
        c.setPadding(dp(18), dp(16), dp(18), dp(16));
        GradientDrawable g = new GradientDrawable();
        g.setColor(CARD);
        g.setCornerRadius(dp(16));
        g.setStroke(dp(1), Color.parseColor("#3a2f17"));
        c.setBackground(g);
        LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(-1, -2);
        lp.bottomMargin = dp(16);
        parent.addView(c, lp);
        return c;
    }

    private Button button(String label, boolean primary) {
        Button b = new Button(this);
        b.setText(label);
        b.setAllCaps(false);
        b.setTextSize(16);
        b.setTypeface(Typeface.DEFAULT_BOLD);
        b.setTextColor(primary ? BG : GOLD);
        b.setMinHeight(dp(52));
        GradientDrawable g = new GradientDrawable();
        g.setCornerRadius(dp(12));
        if (primary) g.setColor(GOLD); else { g.setColor(Color.TRANSPARENT); g.setStroke(dp(1), GOLD); }
        b.setBackground(g);
        LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(-1, -2);
        lp.topMargin = dp(10);
        b.setLayoutParams(lp);
        return b;
    }

    private View pad(View v) {
        FrameLayout f = new FrameLayout(this);
        f.setPadding(dp(20), dp(8), dp(20), 0);
        f.addView(v, new FrameLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT));
        return f;
    }
}
