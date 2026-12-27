package com.friday.app;

import android.content.ClipData;
import android.content.Context;
import android.content.Intent;
import android.graphics.Bitmap;
import android.graphics.BitmapFactory;
import android.graphics.ImageDecoder;
import android.graphics.Matrix;
import android.media.ExifInterface;
import android.net.Uri;
import android.os.Build;
import android.provider.MediaStore;

import androidx.core.content.FileProvider;

import java.io.File;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.util.ArrayList;
import java.util.List;

/**
 * FRIDAY'e fotograf / dosya gonderme: kamera, galeri ve dosya secimi. Fotograflar burada kucultulur (uzun kenar 1568 px,
 * JPEG; HEIC de cevrilir): hizli gider, konum gibi gizli fotograf bilgileri (EXIF) da gitmez.
 * Kamera izni istenmez: fotografi telefonun kendi kamera uygulamasi ceker.
 */
final class Dosya {
    static final int EDGE = 1568;

    private Dosya() { }

    private static File dir(Context c) throws IOException {
        File d = new File(c.getCacheDir(), "ekler");
        if (!d.isDirectory() && !d.mkdirs()) throw new IOException("önbellek klasörü açılamadı");
        File[] old = d.listFiles();
        if (old != null) for (File f : old) if (System.currentTimeMillis() - f.lastModified() > 3600000) f.delete();
        return d;
    }

    private static Uri uri(Context c, File f) { return FileProvider.getUriForFile(c, c.getPackageName() + ".files", f); }

    static File newPhoto(Context c) throws IOException { return new File(dir(c), "foto-" + System.currentTimeMillis() + ".jpg"); }

    static Intent camera(Context c, File out) {
        Uri u = uri(c, out);
        Intent i = new Intent(MediaStore.ACTION_IMAGE_CAPTURE).putExtra(MediaStore.EXTRA_OUTPUT, u)
            .addFlags(Intent.FLAG_GRANT_WRITE_URI_PERMISSION | Intent.FLAG_GRANT_READ_URI_PERMISSION);
        i.setClipData(ClipData.newRawUri("", u));
        return i;
    }

    static Intent picker(boolean images, boolean many) {
        return new Intent(Intent.ACTION_GET_CONTENT).addCategory(Intent.CATEGORY_OPENABLE).setType(images ? "image/*" : "*/*")
            .putExtra(Intent.EXTRA_ALLOW_MULTIPLE, many).putExtra(Intent.EXTRA_LOCAL_ONLY, false);
    }

    /** Secilenler (en cok 4); fotograflar kucultulmus kopyasiyla degisir. Arka plan is parcaciginda. */
    static Uri[] picked(Context c, Intent data) {
        List<Uri> in = new ArrayList<>();
        if (data != null && data.getClipData() != null)
            for (int i = 0; i < Math.min(4, data.getClipData().getItemCount()); i++) in.add(data.getClipData().getItemAt(i).getUri());
        else if (data != null && data.getData() != null) in.add(data.getData());
        List<Uri> out = new ArrayList<>();
        for (Uri u : in) {
            String t = c.getContentResolver().getType(u);
            if (t != null && t.startsWith("image/") && !t.equals("image/gif")) {
                try { out.add(uri(c, shrink(c, u))); continue; } catch (Throwable ignored) { }  // cozulemedi: oldugu gibi
            }
            out.add(u);
        }
        return out.isEmpty() ? null : out.toArray(new Uri[0]);
    }

    static File shrink(Context c, Uri u) throws IOException {
        Bitmap b;
        if (Build.VERSION.SDK_INT >= 28) {
            b = ImageDecoder.decodeBitmap(ImageDecoder.createSource(c.getContentResolver(), u), (d, info, s) -> {
                int w = info.getSize().getWidth(), h = info.getSize().getHeight();
                float k = Math.min(1f, EDGE / (float) Math.max(w, h));
                d.setTargetSize(Math.max(1, Math.round(w * k)), Math.max(1, Math.round(h * k)));
                d.setAllocator(ImageDecoder.ALLOCATOR_SOFTWARE);
            });
        } else b = decodeOld(c, u);
        File f = newPhoto(c);
        try (OutputStream o = new FileOutputStream(f)) {
            if (!b.compress(Bitmap.CompressFormat.JPEG, 86, o)) throw new IOException("fotoğraf yazılamadı");
        } finally { b.recycle(); }
        return f;
    }

    /** Android 7-8: once kaba ornekleme, sonra tam olcu ve fotografin yonu. */
    @SuppressWarnings("deprecation")
    private static Bitmap decodeOld(Context c, Uri u) throws IOException {
        BitmapFactory.Options o = new BitmapFactory.Options();
        o.inJustDecodeBounds = true;
        try (InputStream in = c.getContentResolver().openInputStream(u)) { BitmapFactory.decodeStream(in, null, o); }
        int edge = Math.max(o.outWidth, o.outHeight);
        if (edge <= 0) throw new IOException("fotoğraf okunamadı");
        o.inJustDecodeBounds = false;
        o.inSampleSize = Math.max(1, Integer.highestOneBit(edge / EDGE));
        Bitmap b;
        int turn = 0;
        try (InputStream in = c.getContentResolver().openInputStream(u)) { b = BitmapFactory.decodeStream(in, null, o); }
        if (b == null) throw new IOException("fotoğraf okunamadı");
        try (InputStream in = c.getContentResolver().openInputStream(u)) {
            int x = new ExifInterface(in).getAttributeInt(ExifInterface.TAG_ORIENTATION, 1);
            turn = x == 6 ? 90 : x == 3 ? 180 : x == 8 ? 270 : 0;
        }
        float k = Math.min(1f, EDGE / (float) Math.max(b.getWidth(), b.getHeight()));
        Matrix m = new Matrix();
        m.postScale(k, k);
        m.postRotate(turn);
        return Bitmap.createBitmap(b, 0, 0, b.getWidth(), b.getHeight(), m, true);
    }

    static byte[] read(File f) throws IOException {
        try (InputStream in = new java.io.FileInputStream(f)) {
            java.io.ByteArrayOutputStream o = new java.io.ByteArrayOutputStream();
            byte[] buf = new byte[65536];
            for (int n; (n = in.read(buf)) > 0; ) o.write(buf, 0, n);
            return o.toByteArray();
        }
    }
}
