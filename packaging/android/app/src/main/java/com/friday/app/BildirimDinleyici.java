package com.friday.app;

import android.app.Notification;
import android.app.RemoteInput;
import android.content.ComponentName;
import android.content.Context;
import android.content.Intent;
import android.content.pm.PackageManager;
import android.media.MediaMetadata;
import android.media.session.MediaController;
import android.media.session.MediaSessionManager;
import android.media.session.PlaybackState;
import android.os.Bundle;
import android.os.Parcelable;
import android.provider.Settings;
import android.service.notification.NotificationListenerService;
import android.service.notification.StatusBarNotification;

import org.json.JSONObject;

import java.text.SimpleDateFormat;
import java.util.ArrayDeque;
import java.util.ArrayList;
import java.util.Date;
import java.util.Deque;
import java.util.List;
import java.util.Locale;

/**
 * Bildirim okuma: "WhatsApp'tan ne geldi?" ve sahibin sozuyle bildirimin ustunden cevap. Kullanici Ayarlar'dan izin verir.
 * Bildirimler yalniz sorulunca okunur; telefonda diske yazilmaz, FRIDAY'e kendiliginden gonderilmez. Kapatilan son
 * bildirimler bellekte kisa sure durur ("az once ne gelmisti?").
 */
public class BildirimDinleyici extends NotificationListenerService {
    static final String HOWTO = "Bildirimleri okuyamıyorum: izin kapalı. FRIDAY uygulamasında Menü > \"Bildirimleri okuma izni\"nden açın.";
    static final int KEEP = 40;
    static final long KEEP_MS = 12L * 3600 * 1000;
    private static volatile BildirimDinleyici live;
    private final Deque<Item> gone = new ArrayDeque<>();

    static final class Item {
        String app = "", title = "", text = "";
        long at;
        StatusBarNotification sbn;
    }

    static boolean enabled(Context c) {
        String s = Settings.Secure.getString(c.getContentResolver(), "enabled_notification_listeners");
        return s != null && s.contains(new ComponentName(c, BildirimDinleyici.class).flattenToString());
    }

    @Override public void onListenerConnected() { live = this; }
    @Override public void onListenerDisconnected() { live = null; }
    @Override public void onDestroy() { if (live == this) live = null; super.onDestroy(); }

    @Override public void onNotificationRemoved(StatusBarNotification n) {
        Item i = item(n);
        if (i == null) return;
        i.sbn = null;
        synchronized (gone) {
            gone.addFirst(i);
            while (gone.size() > KEEP) gone.removeLast();
        }
    }

    /** Kendi bildirimlerimiz, surekli olanlar (muzik, indirme) ve grup ozetleri atlanir. */
    private Item item(StatusBarNotification n) {
        Notification x = n.getNotification();
        if (n.getPackageName().equals(getPackageName()) || n.isOngoing() || (x.flags & Notification.FLAG_GROUP_SUMMARY) != 0) return null;
        Bundle e = x.extras;
        Item i = new Item();
        i.at = n.getPostTime();
        i.sbn = n;
        i.title = str(e.getCharSequence(Notification.EXTRA_CONVERSATION_TITLE));
        if (i.title.isEmpty()) i.title = str(e.getCharSequence(Notification.EXTRA_TITLE));
        i.text = messages(e);
        if (i.text.isEmpty()) i.text = str(e.getCharSequence(Notification.EXTRA_BIG_TEXT));
        if (i.text.isEmpty()) i.text = str(e.getCharSequence(Notification.EXTRA_TEXT));
        if (i.title.isEmpty() && i.text.isEmpty()) return null;
        PackageManager pm = getPackageManager();
        try { i.app = String.valueOf(pm.getApplicationLabel(pm.getApplicationInfo(n.getPackageName(), 0))); }
        catch (PackageManager.NameNotFoundException ignored) { i.app = n.getPackageName(); }
        return i;
    }

    /** Sohbet uygulamalari: bildirimdeki son mesajlar ("Ayse: geliyorum / 5 dk"). */
    @SuppressWarnings("deprecation")
    private static String messages(Bundle e) {
        Parcelable[] m = e.getParcelableArray(Notification.EXTRA_MESSAGES);
        if (m == null) return "";
        List<String> out = new ArrayList<>();
        for (int k = Math.max(0, m.length - 6); k < m.length; k++) {
            if (!(m[k] instanceof Bundle)) continue;
            Bundle b = (Bundle) m[k];
            String t = str(b.getCharSequence("text")), who = str(b.getCharSequence("sender"));
            if (!t.isEmpty()) out.add((e.getBoolean(Notification.EXTRA_IS_GROUP_CONVERSATION) && !who.isEmpty() ? who + ": " : "") + t);
        }
        return String.join(" / ", out);
    }

    private static String str(CharSequence s) { return s == null ? "" : s.toString().replaceAll("\\s+", " ").trim(); }

    private List<Item> all() {
        List<Item> l = new ArrayList<>();
        StatusBarNotification[] a = getActiveNotifications();
        if (a != null) for (StatusBarNotification n : a) { Item i = item(n); if (i != null) l.add(i); }
        synchronized (gone) {
            for (Item i : gone) if (System.currentTimeMillis() - i.at < KEEP_MS) l.add(i);
        }
        l.sort((x, y) -> Long.compare(y.at, x.at));
        return l;
    }

    static String list(Context c, String app) {
        BildirimDinleyici s = live;
        if (s == null) return enabled(c) ? "Bildirim hizmeti henüz başlamadı, birkaç saniye sonra yeniden deneyin." : HOWTO;
        String want = PhoneActions.norm(app);
        StringBuilder b = new StringBuilder();
        java.util.Set<String> seen = new java.util.HashSet<>();
        SimpleDateFormat f = new SimpleDateFormat("HH:mm", Locale.ROOT);
        int n = 0;
        for (Item i : s.all()) {
            if (!want.isEmpty() && !PhoneActions.norm(i.app).contains(want) && !want.contains(PhoneActions.norm(i.app))) continue;
            String t = i.text.length() > 400 ? i.text.substring(0, 400) + "…" : i.text;
            if (!seen.add(i.app + i.title + t)) continue;
            b.append(i.app).append(" | ").append(i.title).append(" | ").append(f.format(new Date(i.at))).append(" | ").append(t)
                .append(i.sbn == null ? " (kapatılmış)" : "").append('\n');
            if (++n == 20 || b.length() > 3400) break;
        }
        return n == 0 ? (want.isEmpty() ? "Okunmamış bildirim yok." : app + " için bildirim yok.") : b.toString().trim();
    }

    private static Notification.Action replyAction(StatusBarNotification n) {
        Notification.Action[] a = n == null ? null : n.getNotification().actions;
        if (a != null) for (Notification.Action x : a) {
            RemoteInput[] in = x.getRemoteInputs();
            if (in != null) for (RemoteInput r : in) if (r.getAllowFreeFormInput()) return x;
        }
        return null;
    }

    /** "kisi|metin": o kisinin acik bildirimine cevap yazar. Kisi belirsizse yazmaz, sorar. */
    static String reply(Context c, String arg) {
        int bar = arg.indexOf('|');
        if (bar <= 0 || arg.substring(bar + 1).trim().isEmpty()) return "Kime ve ne yazayım, Efendim?";
        String who = arg.substring(0, bar).trim(), text = arg.substring(bar + 1).trim();
        BildirimDinleyici s = live;
        if (s == null) return HOWTO;
        Item best = null;
        int top = 0;
        List<String> names = new ArrayList<>();
        for (Item i : s.all()) {
            if (replyAction(i.sbn) == null) continue;
            int sc = 0;
            for (String k : PhoneActions.nameCandidates(who)) sc = Math.max(sc, PhoneActions.nameScore(i.title, k));
            if (sc < 60) continue;
            if (sc > top) { top = sc; best = i; names.clear(); }
            if (sc == top && !names.contains(i.title)) names.add(i.title);
        }
        if (best == null) return "Gönderilmedi: " + who + " için cevap yazılabilen açık bir bildirim yok. WhatsApp ise phone_do whatsapp ile yazılabilir.";
        if (names.size() > 1) return "Gönderilmedi. Hangisine, Efendim? " + String.join(", ", names);
        Notification.Action a = replyAction(best.sbn);
        Intent i = new Intent();
        Bundle b = new Bundle();
        for (RemoteInput r : a.getRemoteInputs()) if (r.getAllowFreeFormInput()) b.putCharSequence(r.getResultKey(), text);
        RemoteInput.addResultsToIntent(a.getRemoteInputs(), i, b);
        try { a.actionIntent.send(c, 0, i); }
        catch (android.app.PendingIntent.CanceledException e) { return "Gönderilmedi: bildirim artık geçerli değil."; }
        return "Cevap " + best.app + " üzerinden " + best.title + " kişisine gönderildi: " + text;
    }

    /** O an calan ({"ad","sanatci","caliyor"}); bildirim izni yoksa ya da calan yoksa "". */
    static String nowPlaying(Context c) {
        if (!enabled(c)) return "";
        try {
            MediaSessionManager m = (MediaSessionManager) c.getSystemService(Context.MEDIA_SESSION_SERVICE);
            for (MediaController x : m.getActiveSessions(new ComponentName(c, BildirimDinleyici.class))) {
                MediaMetadata d = x.getMetadata();
                PlaybackState st = x.getPlaybackState();
                if (d == null || st == null || str(d.getText(MediaMetadata.METADATA_KEY_TITLE)).isEmpty()) continue;
                return new JSONObject().put("ad", str(d.getText(MediaMetadata.METADATA_KEY_TITLE)))
                    .put("sanatci", str(d.getText(MediaMetadata.METADATA_KEY_ARTIST)))
                    .put("caliyor", st.getState() == PlaybackState.STATE_PLAYING).toString();
            }
        } catch (Exception ignored) { }
        return "";
    }
}
