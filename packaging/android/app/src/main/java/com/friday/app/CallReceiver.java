package com.friday.app;

import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;
import android.telephony.TelephonyManager;

/** Gelen hucresel arama: mesgul modu (elle ya da Rahatsiz Etme) aciksa birkac caldiktan sonra FRIDAY aramayi
 *  reddeder ve arayana SMS atar (SmsAgent). Rahatsiz Etme'nin gecirdigi aramalar da CALL_STATE_RINGING'e duser.
 *  1.6.2: "Acmadigim aramalara mesaj at" aciksa, calip acilmadan biten (cevapsiz / elle reddedilen) aramada arayana
 *  SMS gider: RINGING -> IDLE (arada OFFHOOK yok). */
public class CallReceiver extends BroadcastReceiver {
    @Override
    public void onReceive(Context c, Intent i) {
        if (i == null || !TelephonyManager.ACTION_PHONE_STATE_CHANGED.equals(i.getAction())) return;
        String state = i.getStringExtra(TelephonyManager.EXTRA_STATE);
        // Numara yalniz READ_CALL_LOG izniyle gelir; yayin iki kez gelebilir (numarali/numarasiz)
        String number = i.getStringExtra(TelephonyManager.EXTRA_INCOMING_NUMBER);
        Context app = c.getApplicationContext();
        if (TelephonyManager.EXTRA_STATE_RINGING.equals(state)) {
            boolean busy = CallAgent.busyNow(c);
            CallAgent.ringStart(app, number, busy);
            if (busy) CallAgent.rejectLater(app, number);
        } else if (TelephonyManager.EXTRA_STATE_OFFHOOK.equals(state)) {
            CallAgent.ringAnswered(app);
        } else if (TelephonyManager.EXTRA_STATE_IDLE.equals(state)) {
            String missed = CallAgent.ringEnded(app);
            if (missed != null) {
                PendingResult pr = goAsync();
                new Thread(() -> {
                    try { SmsAgent.afterMissed(app, missed, CallAgent.lookupName(app, missed)); }
                    catch (Throwable ignored) { }
                    finally { pr.finish(); }
                }, "friday-missed").start();
            }
        }
    }
}
