package com.couchcode.tv;

import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.Service;
import android.content.Context;
import android.content.Intent;
import android.content.pm.ServiceInfo;
import android.os.Handler;
import android.os.IBinder;
import android.os.Looper;
import java.util.HashMap;
import java.util.HashSet;
import java.util.Map;
import java.util.Set;
import org.json.JSONArray;
import org.json.JSONObject;

/**
 * Consulta el hub cada 2 s y reacciona segun la prioridad.
 * Nunca aprueba nada: solo muestra, pausa/reanuda y marca visto/pospuesto.
 */
public class HubService extends Service {
    private static final String CH = "couchcode_hub";
    private static final Handler MAIN = new Handler(Looper.getMainLooper());
    static volatile String activeId;           // solicitud bloqueante que pauso el video
    static volatile boolean pausedByUs;
    // Estado para la pantalla de inicio (sin peticiones extra a la red)
    static volatile JSONArray lastOpen;
    static volatile long lastOkAt;
    static volatile String lastError;

    static boolean running(Context c) { return lastOkAt > 0 && System.currentTimeMillis() - lastOkAt < 10_000; }
    private volatile boolean running;
    private Thread loop;
    private final Set<String> notified = new HashSet<>();
    private boolean primed;

    static void start(Context c) {
        try { c.getApplicationContext().startForegroundService(new Intent(c, HubService.class)); }
        catch (Throwable t) { Log2.e("No se pudo iniciar HubService", t); }
    }

    @Override public int onStartCommand(Intent intent, int flags, int startId) {
        try {
            NotificationManager nm = getSystemService(NotificationManager.class);
            nm.createNotificationChannel(new NotificationChannel(CH, "Couch Code", NotificationManager.IMPORTANCE_MIN));
            Notification n = new Notification.Builder(this, CH).setContentTitle("Couch Code conectado al PC")
                    .setSmallIcon(android.R.drawable.ic_dialog_info).build();
            startForeground(43, n, ServiceInfo.FOREGROUND_SERVICE_TYPE_SPECIAL_USE);
        } catch (Throwable t) {
            Log2.e("HubService no pudo pasar a primer plano", t);
            stopSelf();
            return START_NOT_STICKY;
        }
        if (loop == null) {
            running = true;
            loop = new Thread(this::run, "hub-poll");
            loop.start();
            Log2.i("HubService iniciado contra " + Hub.url(this));
        }
        return START_STICKY;
    }

    private void run() {
        int backoff = 2000;
        while (running) {
            try {
                if (Hub.token(this) == null) { Thread.sleep(5000); continue; }
                Hub.Resp r = Hub.call(this, "GET", "/v1/requests?status=open&limit=30", null, true);
                if (r.code == 401) { Log2.i("Token rechazado (dispositivo revocado?)"); Thread.sleep(30000); continue; }
                if (r.code != 200) throw new RuntimeException("http " + r.code);
                JSONArray reqs = r.json().getJSONArray("requests");
                lastOpen = reqs;
                lastOkAt = System.currentTimeMillis();
                lastError = null;
                handle(reqs);
                backoff = 2000;
                Thread.sleep(2000);
            } catch (InterruptedException e) {
                return;
            } catch (Throwable t) {
                lastError = t.getMessage();
                Log2.i("Hub no disponible: " + t.getMessage());
                try { Thread.sleep(backoff); } catch (InterruptedException e) { return; }
                backoff = Math.min(backoff * 2, 30000);
            }
        }
    }

    private void handle(JSONArray reqs) throws Exception {
        Map<String, JSONObject> open = new HashMap<>();
        for (int i = 0; i < reqs.length(); i++) {
            JSONObject o = reqs.getJSONObject(i);
            open.put(o.getString("id"), o);
        }
        // Primera lectura: no avisar de lo antiguo para no saturar al arrancar.
        if (!primed) { notified.addAll(open.keySet()); primed = true; Log2.i("Hub: " + open.size() + " abiertas al arrancar"); }

        // La solicitud que nos hizo pausar ya no esta abierta -> se atendio en el PC.
        String act = activeId;
        if (act != null && !open.containsKey(act)) {
            Log2.i("Solicitud " + act + " atendida fuera de la TV; restaurando");
            MAIN.post(() -> restore(this, "atendida en el PC"));
        }

        for (JSONObject o : open.values()) {
            String id = o.getString("id");
            String status = o.optString("status");
            if ("postponed".equals(status)) { notified.remove(id); continue; }
            if (!"pending".equals(status) || notified.contains(id)) continue;
            notified.add(id);
            final String prio = o.optString("priority");
            final String title = o.optString("title", "Claude");
            final String project = o.optString("project", "");
            final String msg = o.optString("message", "");
            final JSONObject detail = o.optJSONObject("detail");
            final boolean awaiting = o.optBoolean("awaiting_decision", false);
            final String type = o.optString("type", "");
            final String line = lineFor(type, msg, detail);
            Log2.i("Nueva solicitud " + id + " tipo=" + type + " prioridad=" + prio + " esperando=" + awaiting);
            MAIN.post(() -> react(id, type, prio, title, line, msg, project, detail, awaiting));
        }
    }

    /** Linea corta para el aviso: comando, primera pregunta o inicio del plan. */
    static String lineFor(String type, String msg, JSONObject detail) {
        if (detail != null) {
            if ("question".equals(type)) {
                org.json.JSONArray qs = detail.optJSONArray("questions");
                if (qs != null && qs.length() > 0) return trim(qs.optJSONObject(0).optString("question", ""), 120);
            }
            if ("media_review".equals(type)) return trim(detail.optString("note", msg).replace('\n', ' '), 120);
            if ("plan".equals(type)) return trim(detail.optString("plan_preview", "").replace('\n', ' '), 120);
            String sum = detail.optString("summary", "");
            if (!sum.isEmpty()) return "$ " + trim(sum, 120);
        }
        String first = msg.split("\n", 2)[0];
        return trim(first, 140);
    }

    private void react(String id, String type, String prio, String title, String line, String full, String project,
                       JSONObject detail, boolean awaiting) {
        if (RequestActivity.isOpen() || MediaActivity.isOpen()) {
            // El usuario esta respondiendo algo: no robar foco ni cerrar el teclado.
            if (!"bloqueante".equals(prio)) { Log2.i("Aviso " + id + " omitido (pantalla de Couch Code abierta)"); return; }
            Chime.play(1);
            OverlayManager.show(this, prio, project, title, line + "  (lo veras en Pendientes)", false, null, 8, MascotView.State.ASK);
            return;
        }
        if ("media_review".equals(type)) {
            MediaActivity.pending(id, detail, full);
            Chime.play("bloqueante".equals(prio) ? 2 : 1);
            if ("bloqueante".equals(prio)) pauseForReview(this);
            OverlayManager.show(this, prio, project, title, line, true, id, 90, MascotView.State.WAVE);
            OverlayManager.setKind("media");
            return;
        }
        RequestActivity.pending(id, type, title, project, full, detail, awaiting);
        switch (prio) {
            case "bloqueante":
                if (activeId == null) {
                    String p = MediaHelper.pause(this);
                    pausedByUs = p.startsWith("PAUSADO");
                    Log2.i("Bloqueante: " + p);
                }
                activeId = id;
                Chime.play(2);
                OverlayManager.show(this, prio, project, title, line, true, id, 120, MascotView.State.ASK);
                break;
            case "requiere_atencion":
                Chime.play(1);
                OverlayManager.show(this, prio, project, title, line, false, null, 15, MascotView.State.WAVE);
                break;
            default:
                boolean done = "stop".equals(type) || "completed".equals(type);
                OverlayManager.show(this, prio, project, title, line, false, null, done ? 10 : 8,
                        done ? MascotView.State.HAPPY : MascotView.State.IDLE);
        }
    }

    /** Pausa el entretenimiento una sola vez (si no lo pausamos ya) para revisar algo. */
    static void pauseForReview(Context c) {
        if (pausedByUs) return;
        String p = MediaHelper.pause(c);
        pausedByUs = p.startsWith("PAUSADO");
        Log2.i("Pausa para revisar: " + p);
    }

    /** Cierra la interfaz de Claude y reanuda el video si lo pausamos nosotros. */
    static void restore(Context c, String why) {
        Log2.i("Restaurando actividad anterior (" + why + ")");
        activeId = null;
        OverlayManager.hide(c);
        RequestActivity.closeIfOpen();
        MediaActivity.closeIfOpen();
        if (pausedByUs) {
            pausedByUs = false;
            MAIN.postDelayed(() -> resumeWithRetry(c, 1), 800);
        }
    }

    /**
     * Leccion de Disney+: si se ordena play() antes de que la app vuelva al frente, la ignora.
     * Se reintenta hasta confirmar que esta reproduciendo (max 6 intentos, 1 por segundo).
     */
    private static void resumeWithRetry(Context c, int attempt) {
        if (MediaHelper.isSavedPlaying(c)) { Log2.i("Restauracion confirmada en intento " + (attempt - 1)); return; }
        if (attempt > 6) { Log2.i("Restauracion NO confirmada tras 6 intentos"); return; }
        Log2.i("Restauracion intento " + attempt + ": " + MediaHelper.resume(c));
        MAIN.postDelayed(() -> resumeWithRetry(c, attempt + 1), 1000);
    }

    private static String trim(String s, int n) { return s.length() <= n ? s : s.substring(0, n - 1) + "…"; }

    @Override public void onDestroy() {
        running = false;
        if (loop != null) loop.interrupt();
        Log2.i("HubService detenido");
    }

    @Override public IBinder onBind(Intent intent) { return null; }
}
