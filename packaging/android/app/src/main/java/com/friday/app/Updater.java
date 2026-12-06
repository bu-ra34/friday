package com.friday.app;

import android.app.Activity;
import android.content.Intent;
import android.net.Uri;
import android.os.Build;
import android.provider.Settings;
import android.widget.Toast;

import androidx.core.content.FileProvider;

import java.io.File;
import java.io.FileOutputStream;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.URL;

/**
 * Uygulama ici guncelleme: PC'deki FRIDAY'in /api/update/apk?t=... ucundan (PC GitHub'dan kendi anahtariyla ceker)
 * APK'yi uygulama onbellegine indirir, sonra Android paket yukleyicisini FileProvider ile acar.
 * "Bilinmeyen uygulamalari yukle" izni yoksa once o ayar ekranina gonderir.
 */
final class Updater {
    private Updater() { }

    static void install(Activity act, String url) {
        if (Build.VERSION.SDK_INT >= 26 && !act.getPackageManager().canRequestPackageInstalls()) {
            act.runOnUiThread(() -> {
                Toast.makeText(act, "Güncelleme için FRIDAY'e \"bilinmeyen uygulamaları yükleme\" izni verin, "
                    + "sonra Güncelle'ye tekrar basın.", Toast.LENGTH_LONG).show();
                act.startActivity(new Intent(Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES,
                    Uri.parse("package:" + act.getPackageName())));
            });
            return;
        }
        toast(act, "Güncelleme indiriliyor…");
        File dir = new File(act.getCacheDir(), "updates");
        File apk = new File(dir, "FRIDAY-update.apk");
        HttpURLConnection c = null;
        try {
            if (!dir.isDirectory() && !dir.mkdirs()) throw new Exception("önbellek klasörü açılamadı");
            c = (HttpURLConnection) new URL(url).openConnection();
            c.setConnectTimeout(15000);
            c.setReadTimeout(60000);
            if (c.getResponseCode() != 200) throw new Exception("PC cevabı HTTP " + c.getResponseCode());
            try (InputStream in = c.getInputStream(); OutputStream out = new FileOutputStream(apk)) {
                byte[] buf = new byte[65536];
                for (int n; (n = in.read(buf)) > 0; ) out.write(buf, 0, n);
            }
            if (apk.length() < 10000) throw new Exception("indirilen dosya bozuk");
            Uri uri = FileProvider.getUriForFile(act, act.getPackageName() + ".files", apk);
            Intent i = new Intent(Intent.ACTION_VIEW).setDataAndType(uri, "application/vnd.android.package-archive")
                .addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION | Intent.FLAG_ACTIVITY_NEW_TASK);
            act.runOnUiThread(() -> act.startActivity(i));
        } catch (Exception e) {
            toast(act, "Güncelleme indirilemedi: " + e.getMessage());
        } finally {
            if (c != null) c.disconnect();
        }
    }

    private static void toast(Activity act, String msg) {
        act.runOnUiThread(() -> Toast.makeText(act, msg, Toast.LENGTH_LONG).show());
    }
}
