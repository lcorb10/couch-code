package com.couchcode.tv;

import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;

/**
 * Ordenes de prueba desde el PC (solo adb puede enviarlas: exige permiso DUMP).
 * Ejemplo: adb shell am broadcast -a com.couchcode.tv.CMD -n com.couchcode.tv/.CommandReceiver --es cmd notice
 * cmd: notice | prompt | hide | sessions | pause | resume
 */
public class CommandReceiver extends BroadcastReceiver {
    @Override public void onReceive(Context ctx, Intent intent) {
        String cmd = intent.getStringExtra("cmd");
        String title = intent.getStringExtra("title");
        String body = intent.getStringExtra("body");
        int secs = intent.getIntExtra("secs", 20);
        if (title == null) title = "CLAUDE - Requiere atencion";
        if (body == null) body = "Necesito que revises un cambio en auth_service.py.";
        // sound: 0 sin sonido, 1 suave, 2 doble. Por defecto: notice=1, prompt=2
        int sound = intent.getIntExtra("sound", "prompt".equals(cmd) ? 2 : 1);
        if ("notice".equals(cmd) || "prompt".equals(cmd) || "chime".equals(cmd)) Chime.play(sound);
        if ("pair".equals(cmd)) {
            final PendingResult pr = goAsync();
            final String code = intent.getStringExtra("code");
            final String url = intent.getStringExtra("url");
            final Context app = ctx.getApplicationContext();
            new Thread(() -> {
                String r = Hub.pair(app, code, url);
                Log2.i("cmd=pair -> " + r);
                if (r.startsWith("EMPAREJADO")) {
                    new android.os.Handler(android.os.Looper.getMainLooper()).post(() -> {
                        OverlayManager.show(app, "Couch Code", "Conectado al PC. Los avisos de Claude llegaran aqui.", false, 8);
                        HubService.start(app);
                    });
                }
                pr.setResultData(r);
                pr.finish();
            }).start();
            return;
        }
        String result;
        try {
            switch (cmd == null ? "" : cmd) {
                case "hubstart": OverlayManager.show(ctx, "Couch Code", "Conectando con el PC...", false, 5);
                                 HubService.start(ctx); result = "HubService pedido"; break;
                case "chime":    result = "SONIDO nivel " + sound; break;
                case "notice":   result = OverlayManager.show(ctx, title, body, false, secs); break;
                case "prompt":   result = OverlayManager.show(ctx, title, body, true, secs); break;
                case "hide":     OverlayManager.hide(ctx); result = "OCULTO"; break;
                case "sessions": result = MediaHelper.describe(ctx); break;
                case "pause":    result = MediaHelper.pause(ctx); break;
                case "resume":   result = MediaHelper.resume(ctx); break;
                default:         result = "orden desconocida: " + cmd;
            }
        } catch (Throwable t) {
            Log2.e("Fallo la orden " + cmd, t);
            result = "ERROR " + t;
        }
        Log2.i("cmd=" + cmd + " -> " + result);
        setResultData(result);
    }
}
