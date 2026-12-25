package com.friday.app;

import android.app.PendingIntent;
import android.appwidget.AppWidgetManager;
import android.appwidget.AppWidgetProvider;
import android.content.ComponentName;
import android.content.Context;
import android.content.Intent;
import android.os.Build;
import android.widget.RemoteViews;

/** Ana ekran widget'i: logoya dokununca konusma paneli, kameraya dokununca fotograf sorma. */
public class FridayWidget extends AppWidgetProvider {
    @Override
    public void onUpdate(Context c, AppWidgetManager m, int[] ids) {
        int f = PendingIntent.FLAG_IMMUTABLE | PendingIntent.FLAG_UPDATE_CURRENT;
        RemoteViews v = new RemoteViews(c.getPackageName(), R.layout.widget);
        v.setOnClickPendingIntent(R.id.widget_talk, PendingIntent.getActivity(c, 21,
            new Intent(c, AsistanActivity.class).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK), f));
        v.setOnClickPendingIntent(R.id.widget_photo, PendingIntent.getActivity(c, 22,
            new Intent(c, MainActivity.class).setAction(MainActivity.ACTION_PHOTO).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK), f));
        m.updateAppWidget(ids, v);
    }

    /** Telefonun "ana ekrana ekle" penceresini acar; desteklenmiyorsa false. */
    static boolean pin(Context c) {
        if (Build.VERSION.SDK_INT < 26) return false;
        AppWidgetManager m = AppWidgetManager.getInstance(c);
        return m.isRequestPinAppWidgetSupported() && m.requestPinAppWidget(new ComponentName(c, FridayWidget.class), null, null);
    }
}
