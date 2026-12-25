package com.friday.app;

import android.Manifest;
import android.content.Context;
import android.content.pm.PackageManager;
import android.location.Location;
import android.location.LocationListener;
import android.location.LocationManager;
import android.os.Build;
import android.os.Bundle;
import android.os.Looper;

import java.util.ArrayList;
import java.util.List;
import java.util.Locale;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;

/** "En yakin eczane nerede?": telefonun o anki yeri. Yalniz sorulunca bakilir, hicbir yere yazilmaz. */
final class Konum {
    static final long FRESH_MS = 2 * 60 * 1000, OLD_MS = 30 * 60 * 1000;

    private Konum() { }

    /** "enlem,boylam|dogruluk m|kac sn once"; alinamazsa nedeni (arka plan is parcaciginda, en cok ~12 sn). */
    static String get(Context c) throws InterruptedException {
        if (c.checkSelfPermission(Manifest.permission.ACCESS_COARSE_LOCATION) != PackageManager.PERMISSION_GRANTED
            && c.checkSelfPermission(Manifest.permission.ACCESS_FINE_LOCATION) != PackageManager.PERMISSION_GRANTED)
            return "Konum izni yok: FRIDAY uygulamasında Menü > \"Telefon izinleri\"nden verin.";
        LocationManager m = (LocationManager) c.getSystemService(Context.LOCATION_SERVICE);
        List<String> on = new ArrayList<>();
        if (m != null) for (String p : m.getProviders(true)) if (!p.equals(LocationManager.PASSIVE_PROVIDER)) on.add(p);
        if (on.isEmpty()) return "Telefonun konumu kapalı: hızlı ayarlardan Konum'u açın.";
        Location best = last(m, on);
        if (best != null && age(best) < FRESH_MS && best.getAccuracy() < 200) return text(best);
        final Location[] got = {null};
        final CountDownLatch done = new CountDownLatch(1);
        List<LocationListener> ls = new ArrayList<>();
        for (String p : on) {
            LocationListener l = new LocationListener() {
                @Override public void onLocationChanged(Location x) {
                    synchronized (got) { if (got[0] == null || x.getAccuracy() < got[0].getAccuracy()) got[0] = x; }
                    if (x.getAccuracy() < 200) done.countDown();
                }
                @Override public void onStatusChanged(String s, int i, Bundle b) { }
                @Override public void onProviderEnabled(String s) { }
                @Override public void onProviderDisabled(String s) { }
            };
            try { m.requestLocationUpdates(p, 0, 0, l, Looper.getMainLooper()); ls.add(l); } catch (SecurityException | IllegalArgumentException ignored) { }
        }
        done.await(11, TimeUnit.SECONDS);
        for (LocationListener l : ls) m.removeUpdates(l);
        synchronized (got) { if (got[0] != null) return text(got[0]); }
        if (best != null && age(best) < OLD_MS) return text(best);
        return "Konum alınamadı. " + (Build.VERSION.SDK_INT >= 29 && !MainActivity.inForeground && !AsistanActivity.visible
            ? "Android konumu yalnız FRIDAY ekrandayken veriyor." : "Açık havada ya da Wi-Fi açıkken yeniden deneyin.");
    }

    private static Location last(LocationManager m, List<String> on) {
        Location best = null;
        for (String p : on) {
            try {
                Location l = m.getLastKnownLocation(p);
                if (l != null && (best == null || l.getElapsedRealtimeNanos() > best.getElapsedRealtimeNanos())) best = l;
            } catch (SecurityException ignored) { }
        }
        return best;
    }

    private static long age(Location l) { return (android.os.SystemClock.elapsedRealtimeNanos() - l.getElapsedRealtimeNanos()) / 1000000; }

    private static String text(Location l) {
        return String.format(Locale.US, "%.6f,%.6f|%d|%d", l.getLatitude(), l.getLongitude(), Math.round(l.getAccuracy()), age(l) / 1000);
    }
}
