package com.couchcode.tv;

import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.Service;
import android.content.Intent;
import android.content.pm.ServiceInfo;
import android.os.IBinder;

/** Servicio en primer plano para que el sistema no mate el proceso mientras hay un aviso. */
public class KeepAliveService extends Service {
    private static final String CH = "couchcode_keepalive";

    @Override public int onStartCommand(Intent intent, int flags, int startId) {
        try {
            NotificationManager nm = getSystemService(NotificationManager.class);
            nm.createNotificationChannel(new NotificationChannel(CH, "Couch Code", NotificationManager.IMPORTANCE_MIN));
            Notification n = new Notification.Builder(this, CH)
                    .setContentTitle("Couch Code activo")
                    .setSmallIcon(android.R.drawable.ic_dialog_info)
                    .build();
            startForeground(42, n, ServiceInfo.FOREGROUND_SERVICE_TYPE_SPECIAL_USE);
            Log2.i("KeepAliveService en primer plano");
        } catch (Throwable t) {
            Log2.e("No se pudo iniciar en primer plano", t);
            stopSelf();
        }
        return START_NOT_STICKY; // si el sistema lo mata, no se relanza solo
    }

    @Override public IBinder onBind(Intent intent) { return null; }

    @Override public void onDestroy() { Log2.i("KeepAliveService detenido"); }
}
