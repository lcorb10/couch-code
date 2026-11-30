package com.couchcode.tv;

import android.service.notification.NotificationListenerService;

/**
 * Servicio vacio. Solo existe para que el sistema nos permita usar
 * MediaSessionManager.getActiveSessions() (requiere un listener habilitado).
 * No lee ni guarda notificaciones.
 */
public class MediaListener extends NotificationListenerService {
    @Override public void onListenerConnected() { Log2.i("MediaListener conectado"); }
    @Override public void onListenerDisconnected() { Log2.i("MediaListener desconectado"); }
}
