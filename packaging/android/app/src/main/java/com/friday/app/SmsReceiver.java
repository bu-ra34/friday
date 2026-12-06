package com.friday.app;

import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;
import android.provider.Telephony;
import android.telephony.SmsMessage;

import java.util.LinkedHashMap;
import java.util.Map;

/** Gelen SMS: yalniz FRIDAY'in az once reddedip SMS attigi numaradan (acik pencere) gelirse PC'ye iletilir.
 *  Diger tum SMS'lere dokunulmaz (okunmaz, iletilmez). */
public class SmsReceiver extends BroadcastReceiver {
    @Override
    public void onReceive(Context c, Intent i) {
        if (i == null || !Telephony.Sms.Intents.SMS_RECEIVED_ACTION.equals(i.getAction())) return;
        SmsMessage[] msgs;
        try { msgs = Telephony.Sms.Intents.getMessagesFromIntent(i); } catch (Exception e) { return; }
        if (msgs == null) return;
        Map<String, StringBuilder> by = new LinkedHashMap<>();  // cok parcali SMS birlestirilir
        for (SmsMessage m : msgs) {
            if (m == null || m.getOriginatingAddress() == null) continue;
            String from = m.getOriginatingAddress();
            if (!SmsAgent.windowOpen(c, from)) continue;
            StringBuilder b = by.get(from);
            if (b == null) by.put(from, b = new StringBuilder());
            b.append(m.getMessageBody() == null ? "" : m.getMessageBody());
        }
        if (by.isEmpty()) return;
        final Context app = c.getApplicationContext();
        new Thread(() -> {
            for (Map.Entry<String, StringBuilder> e : by.entrySet()) {
                try { SmsAgent.onIncoming(app, e.getKey(), e.getValue().toString().trim()); }
                catch (Throwable ignored) { }
            }
        }, "friday-sms").start();
    }
}
