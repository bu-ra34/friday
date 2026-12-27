package com.friday.app;

import android.accessibilityservice.AccessibilityService;
import android.accessibilityservice.GestureDescription;
import android.content.ComponentName;
import android.content.Context;
import android.graphics.Path;
import android.graphics.Rect;
import android.os.Bundle;
import android.os.SystemClock;
import android.provider.Settings;
import android.view.accessibility.AccessibilityEvent;
import android.view.accessibility.AccessibilityNodeInfo;
import android.view.accessibility.AccessibilityWindowInfo;

import java.util.ArrayList;
import java.util.List;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;

/**
 * FRIDAY'in telefon ekranini okuyup kullandigi erisilebilirlik hizmeti. Pasiftir: olaylarda yalniz PhoneActions.whatsapp
 * bir gonderim bekletirken (arm, ~15 sn) WhatsApp gonder tusuna BIR KEZ basar; baska hicbir olayda bir sey yapmaz.
 * Ekran kontrolu (screen / tap / type / back / home / recents / scroll / instagram) yalniz FRIDAY'den bir phone_do komutu
 * geldiginde, komutu calistiran arka plan is parcacigindan cagrilir. Yapilandirma: res/xml/friday_access.xml.
 */
public class FridayAccess extends AccessibilityService {
    private static volatile FridayAccess instance;
    private static volatile long pendingUntil;
    private static volatile CountDownLatch pending;
    /** Son ekran dokumundeki numarali ogeler ("tap 3" icin). */
    private static final List<AccessibilityNodeInfo> last = new ArrayList<>();
    static final int MAX_NODES = 150;
    /** Son dokumun metni yetersizdi: ekran goruntusune de bakilmali. */
    volatile boolean sonEksik;

    /** Gonderim bekletir; tiklaninca sayac sifirlanir. */
    static synchronized CountDownLatch arm(long ms) {
        pending = new CountDownLatch(1);
        pendingUntil = SystemClock.elapsedRealtime() + ms;
        return pending;
    }

    static synchronized void disarm() {
        pending = null;
        pendingUntil = 0;
    }

    static boolean running() { return instance != null; }

    static FridayAccess get() { return instance; }

    /** Ayarlarda FRIDAY erisilebilirlik hizmeti acik mi (servis henuz baglanmamis olsa da). */
    static boolean enabled(Context c) {
        String on = Settings.Secure.getString(c.getContentResolver(), Settings.Secure.ENABLED_ACCESSIBILITY_SERVICES);
        if (on == null) return false;
        ComponentName me = new ComponentName(c, FridayAccess.class);
        for (String s : on.split(":")) {
            ComponentName cn = ComponentName.unflattenFromString(s);
            if (me.equals(cn)) return true;
        }
        return false;
    }

    @Override
    protected void onServiceConnected() { instance = this; }

    @Override
    public boolean onUnbind(android.content.Intent i) {
        instance = null;
        return super.onUnbind(i);
    }

    @Override
    public void onDestroy() {
        instance = null;
        super.onDestroy();
    }

    @Override
    public void onInterrupt() { }

    @Override
    public void onAccessibilityEvent(AccessibilityEvent e) {
        CountDownLatch latch = pending;
        if (latch == null || SystemClock.elapsedRealtime() > pendingUntil) return;  // komut yokken pasif
        CharSequence pkg = e.getPackageName();
        if (pkg == null || !(pkg.toString().equals("com.whatsapp") || pkg.toString().equals("com.whatsapp.w4b"))) return;
        AccessibilityNodeInfo root = getRootInActiveWindow();
        if (root == null) return;
        AccessibilityNodeInfo send = findSend(root, pkg.toString());
        if (send == null) return;
        synchronized (FridayAccess.class) {
            if (pending != latch) return;  // baska bir olayda zaten tiklandi
            AccessibilityNodeInfo target = send;
            while (target != null && !target.isClickable()) target = target.getParent();
            if (target == null || !target.isEnabled()) return;
            if (target.performAction(AccessibilityNodeInfo.ACTION_CLICK)) {
                pending = null;
                pendingUntil = 0;
                latch.countDown();
            }
        }
    }

    private static AccessibilityNodeInfo findSend(AccessibilityNodeInfo root, String pkg) {
        List<AccessibilityNodeInfo> hits = root.findAccessibilityNodeInfosByViewId(pkg + ":id/send");
        if (hits != null) for (AccessibilityNodeInfo n : hits) if (n != null && n.isVisibleToUser()) return n;
        return byDesc(root, 0);
    }

    private static AccessibilityNodeInfo byDesc(AccessibilityNodeInfo n, int depth) {
        if (n == null || depth > 40) return null;
        CharSequence d = n.getContentDescription();
        if (d != null && n.isVisibleToUser()) {
            String s = d.toString().trim();
            if (s.equalsIgnoreCase("Gönder") || s.equalsIgnoreCase("Send")) return n;
        }
        for (int i = 0; i < n.getChildCount(); i++) {
            AccessibilityNodeInfo hit = byDesc(n.getChild(i), depth + 1);
            if (hit != null) return hit;
        }
        return null;
    }

    // ------------------------------------------------------------------ Genel ekran kontrolu (PC komutuyla)

    static String str(CharSequence c) { return c == null ? "" : c.toString().replaceAll("\\s+", " ").trim(); }

    /** "com.x:id/send_button" -> "send_button". */
    static String shortId(AccessibilityNodeInfo n) {
        String id = n.getViewIdResourceName();
        if (id == null) return "";
        int i = id.indexOf(":id/");
        return i >= 0 ? id.substring(i + 4) : id;
    }

    static String clip(String s, int n) { return s.length() <= n ? s : s.substring(0, n - 1) + "…"; }

    /** Listelenmeye deger mi: gorunur ve metni / aciklamasi var, yazilabilir, kaydirilabilir ya da kimlikli tiklanabilir. */
    static boolean meaningful(AccessibilityNodeInfo n) {
        if (!n.isVisibleToUser()) return false;
        if (!str(n.getText()).isEmpty() || !str(n.getContentDescription()).isEmpty()) return true;
        if (n.isEditable() || n.isScrollable()) return true;
        return n.isClickable() && !shortId(n).isEmpty();
    }

    /** On plandaki uygulamanin penceresi. "Hey Friday" paneli onundeyse (o sirada gorunmez yapilmistir) arkasindaki uygulama. */
    AccessibilityNodeInfo root() {
        AccessibilityNodeInfo r = null;
        for (int i = 0; i < 10; i++) {
            if (i > 0) SystemClock.sleep(120);
            r = AsistanActivity.visible ? behind() : getRootInActiveWindow();
            if (r != null && !(AsistanActivity.visible && pkgOf(r).equals(getPackageName()))) return r;
        }
        return r;   // FRIDAY uygulamasinin kendisi acikti ya da pencere yok
    }

    private AccessibilityNodeInfo behind() {
        AccessibilityNodeInfo own = null;
        for (AccessibilityWindowInfo w : getWindows()) {   // ustten alta
            if (w.getType() != AccessibilityWindowInfo.TYPE_APPLICATION) continue;
            AccessibilityNodeInfo r = w.getRoot();
            if (r == null) continue;
            if (!pkgOf(r).equals(getPackageName())) return r;
            if (own == null) own = r;
        }
        return own;
    }

    /** Icerigi cogunlukla resim ve video olan, yazilarini erisilebilirlige eksik veren uygulamalar. */
    static final java.util.Set<String> GORSEL = new java.util.HashSet<>(java.util.Arrays.asList("com.instagram.android",
        "com.instagram.barcelona", "com.zhiliaoapp.musically", "com.ss.android.ugc.trill", "com.snapchat.android"));

    /** Metin listesi ekrani anlatmaya yetmiyor mu: hic pencere yok, birkac kisa yazi var ya da gorsel bir uygulama. */
    static boolean eksik(String pkg, List<AccessibilityNodeInfo> nodes) {
        if (GORSEL.contains(pkg)) return true;
        int n = 0, chars = 0;
        for (AccessibilityNodeInfo x : nodes) {
            String t = str(x.getText());
            if (t.isEmpty()) t = str(x.getContentDescription());
            if (t.isEmpty()) continue;
            n++;
            chars += t.length();
        }
        return n < 5 || chars < 60;
    }

    static String pkgOf(AccessibilityNodeInfo root) { return root == null ? "" : str(root.getPackageName()); }

    private static void collect(AccessibilityNodeInfo n, List<AccessibilityNodeInfo> out, int depth) {
        if (n == null || depth > 60 || out.size() >= MAX_NODES) return;
        if (meaningful(n)) out.add(n);
        for (int i = 0; i < n.getChildCount() && out.size() < MAX_NODES; i++) collect(n.getChild(i), out, depth + 1);
    }

    static String line(int i, AccessibilityNodeInfo n, int max) {
        StringBuilder b = new StringBuilder().append(i).append('.');
        String t = str(n.getText()), d = str(n.getContentDescription()), id = shortId(n);
        if (!t.isEmpty()) b.append(" \"").append(clip(t, max)).append('"');
        if (!d.isEmpty() && !d.equals(t)) b.append(" desc=\"").append(clip(d, max)).append('"');
        if (!id.isEmpty()) b.append(" id=").append(clip(id, 40));
        List<String> f = new ArrayList<>();
        if (n.isClickable() || n.isLongClickable()) f.add("tıklanır");
        if (n.isEditable()) f.add("yazılır");
        if (n.isScrollable()) f.add("kaydırılır");
        if (n.isChecked()) f.add("seçili");
        if (!n.isEnabled()) f.add("pasif");
        if (!f.isEmpty()) b.append(" [").append(String.join(",", f)).append(']');
        return b.toString();
    }

    /** On plandaki pencerenin numarali dokumu; numaralar "tap N" / "type N|metin" icin saklanir. */
    String screen(int maxLines, int maxChars) { return screen(maxLines, maxChars, 70); }

    String screen(int maxLines, int maxChars, int maxText) {
        AccessibilityNodeInfo root = root();
        sonEksik = true;
        if (root == null) return "Ekran okunamadı (etkin pencere yok).";
        List<AccessibilityNodeInfo> nodes = new ArrayList<>();
        collect(root, nodes, 0);
        synchronized (last) { last.clear(); last.addAll(nodes); }
        sonEksik = eksik(pkgOf(root), nodes);
        StringBuilder b = new StringBuilder("Uygulama: ").append(pkgOf(root)).append(" (").append(nodes.size()).append(" öğe)");
        int shown = 0;
        for (int i = 0; i < nodes.size() && shown < maxLines; i++) {
            String l = line(i + 1, nodes.get(i), maxText);
            if (b.length() + l.length() + 1 > maxChars) break;
            b.append('\n').append(l);
            shown++;
        }
        if (shown < nodes.size()) b.append("\n(+").append(nodes.size() - shown).append(" öğe daha; tamamı için screen)");
        return b.toString();
    }

    /** tap/type/back sonrasi: ekran otursun, sonra kisa ozet. */
    String after(String result) {
        SystemClock.sleep(700);
        return result + "\n--- ekran ---\n" + screen(15, 1500);
    }

    /** Numara (son dokumden), viewId ya da metin/aciklama (bulanik, Turkce harf duyarsiz). */
    AccessibilityNodeInfo find(String arg) {
        String a = arg.trim();
        if (a.matches("\\d{1,3}")) {
            int i = Integer.parseInt(a) - 1;
            synchronized (last) {
                if (i < 0 || i >= last.size()) return null;
                AccessibilityNodeInfo n = last.get(i);
                return n.refresh() ? n : null;
            }
        }
        AccessibilityNodeInfo root = root();
        if (root == null) return null;
        List<AccessibilityNodeInfo> nodes = new ArrayList<>();
        collect(root, nodes, 0);
        String want = PhoneActions.norm(a), wid = a.contains(":id/") ? a.substring(a.indexOf(":id/") + 4) : a;
        AccessibilityNodeInfo best = null;
        int bestScore = 0;
        for (AccessibilityNodeInfo n : nodes) {
            int sc = 0;
            String id = shortId(n);
            if (!id.isEmpty() && id.equalsIgnoreCase(wid)) sc = 110;
            for (String s : new String[]{str(n.getText()), str(n.getContentDescription())}) {
                String ns = PhoneActions.norm(s);
                if (ns.isEmpty() || want.isEmpty()) continue;
                if (ns.equals(want)) sc = Math.max(sc, 100);
                else if (want.length() >= 2 && ns.startsWith(want)) sc = Math.max(sc, 80);
                else if (want.length() >= 3 && ns.contains(want)) sc = Math.max(sc, 60);
                else if (ns.length() >= 3 && want.contains(ns)) sc = Math.max(sc, 40);
            }
            if (sc > 0 && (n.isClickable() || clickableParent(n) != null)) sc += 5;
            if (sc > bestScore) { best = n; bestScore = sc; }
        }
        return best;
    }

    static AccessibilityNodeInfo clickableParent(AccessibilityNodeInfo n) {
        for (AccessibilityNodeInfo p = n; p != null; p = p.getParent()) if (p.isClickable()) return p;
        return null;
    }

    /** Dugumu ya da en yakin tiklanir atasini tiklar; olmazsa ekran koordinatina dokunma hareketi. */
    boolean click(AccessibilityNodeInfo n) {
        AccessibilityNodeInfo c = clickableParent(n);
        if (c != null && c.isEnabled() && c.performAction(AccessibilityNodeInfo.ACTION_CLICK)) return true;
        Rect r = new Rect();
        n.getBoundsInScreen(r);
        return !r.isEmpty() && tapAt(r.centerX(), r.centerY());
    }

    boolean tapAt(float x, float y) { return gesture(x, y, x, y, 60); }

    boolean gesture(float x1, float y1, float x2, float y2, long ms) {
        Path p = new Path();
        p.moveTo(x1, y1);
        if (x1 != x2 || y1 != y2) p.lineTo(x2, y2);
        GestureDescription g = new GestureDescription.Builder()
            .addStroke(new GestureDescription.StrokeDescription(p, 0, ms)).build();
        final boolean[] ok = {false};
        final CountDownLatch done = new CountDownLatch(1);
        boolean sent = dispatchGesture(g, new GestureResultCallback() {
            @Override public void onCompleted(GestureDescription d) { ok[0] = true; done.countDown(); }
            @Override public void onCancelled(GestureDescription d) { done.countDown(); }
        }, null);
        if (!sent) return false;
        try { done.await(3, TimeUnit.SECONDS); } catch (InterruptedException ignored) { }
        return ok[0];
    }

    static String label(AccessibilityNodeInfo n) {
        String t = str(n.getText());
        if (t.isEmpty()) t = str(n.getContentDescription());
        if (t.isEmpty()) t = shortId(n);
        return clip(t, 50);
    }

    String tap(String arg) {
        if (arg.trim().isEmpty()) return "Neye dokunayım? Numara (screen listesinden), metin ya da id verin.";
        AccessibilityNodeInfo n = find(arg);
        if (n == null) return after("Bulunamadı: '" + arg + "' (numaralar son screen listesine göredir).");
        String what = label(n);
        return after(click(n) ? "Dokunuldu: " + what : "Dokunulamadı: " + what);
    }

    static AccessibilityNodeInfo firstEditable(AccessibilityNodeInfo n, int depth) {
        if (n == null || depth > 60) return null;
        if (n.isEditable() && n.isVisibleToUser()) return n;
        for (int i = 0; i < n.getChildCount(); i++) {
            AccessibilityNodeInfo hit = firstEditable(n.getChild(i), depth + 1);
            if (hit != null) return hit;
        }
        return null;
    }

    static boolean setText(AccessibilityNodeInfo n, String text) {
        Bundle b = new Bundle();
        b.putCharSequence(AccessibilityNodeInfo.ACTION_ARGUMENT_SET_TEXT_CHARSEQUENCE, text);
        return n.performAction(AccessibilityNodeInfo.ACTION_SET_TEXT, b);
    }

    /** "metin" -> odaktaki / ilk yazilabilir alana; "N|metin" -> N numarali alana. */
    String type(String arg) {
        String text = arg;
        AccessibilityNodeInfo target = null;
        int bar = arg.indexOf('|');
        if (bar > 0 && arg.substring(0, bar).trim().matches("\\d{1,3}")) {
            AccessibilityNodeInfo n = find(arg.substring(0, bar).trim());
            if (n == null) return "Alan bulunamadı: " + arg.substring(0, bar).trim() + " (önce screen).";
            target = n.isEditable() ? n : firstEditable(n, 0);
            if (target == null) return "Seçilen öğe yazılabilir değil: " + label(n);
            text = arg.substring(bar + 1);
        }
        if (target == null) {
            AccessibilityNodeInfo root = root();
            if (root == null) return "Ekran okunamadı (etkin pencere yok).";
            AccessibilityNodeInfo f = root.findFocus(AccessibilityNodeInfo.FOCUS_INPUT);
            target = f != null && f.isEditable() ? f : firstEditable(root, 0);
        }
        if (target == null) return after("Ekranda yazılabilir alan yok.");
        boolean ok = setText(target, text);
        if (!ok) {
            click(target);
            SystemClock.sleep(300);
            target.refresh();
            ok = setText(target, text);
        }
        return after(ok ? "Yazıldı (" + label(target) + "): " + clip(text, 60) : "Yazılamadı: " + label(target));
    }

    String global(String name) {
        int a;
        switch (name) {
            case "back": a = GLOBAL_ACTION_BACK; break;
            case "home": a = GLOBAL_ACTION_HOME; break;
            default: a = GLOBAL_ACTION_RECENTS; break;
        }
        boolean ok = performGlobalAction(a);
        String tr = name.equals("back") ? "Geri" : name.equals("home") ? "Ana ekran" : "Son uygulamalar";
        if (!ok) return tr + " yapılamadı.";
        return name.equals("back") ? after("Geri gidildi.") : tr + " açıldı.";
    }

    static AccessibilityNodeInfo firstScrollable(AccessibilityNodeInfo n, int depth) {
        if (n == null || depth > 60) return null;
        if (n.isScrollable() && n.isVisibleToUser()) return n;
        for (int i = 0; i < n.getChildCount(); i++) {
            AccessibilityNodeInfo hit = firstScrollable(n.getChild(i), depth + 1);
            if (hit != null) return hit;
        }
        return null;
    }

    String scroll(String dir) {
        boolean up = dir.trim().toLowerCase(PhoneActions.TR).matches("up|yukar\\w*");
        AccessibilityNodeInfo root = root();
        if (root == null) return "Ekran okunamadı (etkin pencere yok).";
        AccessibilityNodeInfo s = firstScrollable(root, 0);
        boolean ok = s != null && s.performAction(up ? AccessibilityNodeInfo.ACTION_SCROLL_BACKWARD
            : AccessibilityNodeInfo.ACTION_SCROLL_FORWARD);
        if (!ok) {  // kaydirilabilir dugum yok / reddetti: ekranin ortasinda kaydirma hareketi
            Rect r = new Rect();
            root.getBoundsInScreen(r);
            float x = r.centerX(), y1 = r.top + r.height() * 0.7f, y2 = r.top + r.height() * 0.3f;
            ok = !r.isEmpty() && (up ? gesture(x, y2, x, y1, 350) : gesture(x, y1, x, y2, 350));
        }
        return after(ok ? (up ? "Yukarı kaydırıldı." : "Aşağı kaydırıldı.") : "Kaydırılamadı.");
    }
}
