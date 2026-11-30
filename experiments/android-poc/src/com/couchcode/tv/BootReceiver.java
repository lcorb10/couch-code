package com.couchcode.tv;

import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;

/** Al encender la tele, vuelve a conectarse al hub si ya estaba emparejada. */
public class BootReceiver extends BroadcastReceiver {
    @Override public void onReceive(Context c, Intent i) {
        String a = i.getAction();
        if (!Intent.ACTION_BOOT_COMPLETED.equals(a) && !Intent.ACTION_MY_PACKAGE_REPLACED.equals(a)) return;
        Log2.i("BootReceiver: " + a);
        if (Hub.token(c) != null) HubService.start(c);
    }
}
