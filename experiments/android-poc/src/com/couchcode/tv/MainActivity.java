package com.couchcode.tv;

import android.app.Activity;
import android.content.Intent;
import android.media.AudioFormat;
import android.media.AudioRecord;
import android.media.MediaRecorder;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.speech.RecognizerIntent;
import android.text.TextUtils;
import android.view.Gravity;
import android.view.View;
import android.widget.Button;
import android.widget.LinearLayout;
import android.widget.ScrollView;
import android.widget.TextView;
import java.util.ArrayList;
import org.json.JSONArray;
import org.json.JSONObject;

/** Pantalla de inicio de Couch Code (estilo A): estado, pendientes, sesiones y diagnostico. */
public class MainActivity extends Activity {
    private static final int REQ_VOICE = 7;
    private final Handler h = new Handler(Looper.getMainLooper());
    private MascotView mascot;
    private TextView conn, diagOut;
    private LinearLayout pendingList, sessionsList, diag;
    private String lastSig = "";

    private final Runnable tick = new Runnable() {
        @Override public void run() { refresh(); h.postDelayed(this, 2000); }
    };

    @Override protected void onCreate(Bundle b) {
        super.onCreate(b);
        HubService.start(this);   // por si el servicio no estaba corriendo
        int p = Theme.dp(this, 34);

        LinearLayout root = new LinearLayout(this);
        root.setBackgroundColor(Theme.BG);
        root.setPadding(p, Theme.dp(this, 28), p, Theme.dp(this, 24));

        // ---------- Columna izquierda: identidad y estado
        LinearLayout left = new LinearLayout(this);
        left.setOrientation(LinearLayout.VERTICAL);
        left.setGravity(Gravity.CENTER_HORIZONTAL);
        mascot = new MascotView(this);
        mascot.setState(MascotView.State.WAVE);
        LinearLayout.LayoutParams ml = new LinearLayout.LayoutParams(Theme.dp(this, 200), LinearLayout.LayoutParams.WRAP_CONTENT);
        ml.topMargin = Theme.dp(this, 26);
        left.addView(mascot, ml);
        TextView title = Theme.text(this, "Couch Code", 40, Theme.TEXT, true);
        title.setPadding(0, Theme.dp(this, 18), 0, 0);
        left.addView(title);
        TextView sub = Theme.text(this, "Tu asistente de Claude Code en la tele", 16, Theme.MUTED, false);
        left.addView(sub);
        conn = Theme.text(this, "Conectando con el PC...", 15, Theme.BG, true);
        conn.setBackground(Theme.round(this, Theme.WARN, 99, 0, 0));
        conn.setPadding(Theme.dp(this, 14), Theme.dp(this, 6), Theme.dp(this, 14), Theme.dp(this, 6));
        LinearLayout.LayoutParams cl = new LinearLayout.LayoutParams(LinearLayout.LayoutParams.WRAP_CONTENT, LinearLayout.LayoutParams.WRAP_CONTENT);
        cl.topMargin = Theme.dp(this, 18);
        left.addView(conn, cl);
        TextView hint = Theme.text(this, "Los permisos se aprueban con PIN.\nAtras te devuelve a lo que veias.", 14, Theme.MUTED, false);
        hint.setGravity(Gravity.CENTER);
        hint.setPadding(0, Theme.dp(this, 20), 0, 0);
        left.addView(hint);
        root.addView(left, new LinearLayout.LayoutParams(Theme.dp(this, 320), LinearLayout.LayoutParams.MATCH_PARENT));

        // ---------- Columna derecha: pendientes, sesiones, acciones
        LinearLayout right = new LinearLayout(this);
        right.setOrientation(LinearLayout.VERTICAL);
        LinearLayout.LayoutParams rl = new LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.MATCH_PARENT, 1f);
        rl.leftMargin = Theme.dp(this, 34);
        root.addView(right, rl);

        ScrollView sv = new ScrollView(this);
        LinearLayout content = new LinearLayout(this);
        content.setOrientation(LinearLayout.VERTICAL);
        sv.addView(content);
        right.addView(sv, new LinearLayout.LayoutParams(LinearLayout.LayoutParams.MATCH_PARENT, 0, 1f));

        content.addView(section("Pendientes"));
        pendingList = new LinearLayout(this);
        pendingList.setOrientation(LinearLayout.VERTICAL);
        content.addView(pendingList);
        content.addView(section("Sesiones de Claude Code"));
        sessionsList = new LinearLayout(this);
        sessionsList.setOrientation(LinearLayout.VERTICAL);
        content.addView(sessionsList);

        diag = new LinearLayout(this);
        diag.setOrientation(LinearLayout.VERTICAL);
        diag.setVisibility(View.GONE);
        content.addView(diag);
        diag.addView(section("Diagnostico"));
        diagOut = Theme.code(this, "Pruebas del microfono del control y del dictado de Google.", 15);
        diag.addView(diagOut);
        LinearLayout drow = new LinearLayout(this);
        drow.addView(action("Probar microfono (4 s)", false, v -> testMic()));
        drow.addView(action("Probar dictado", false, v -> testVoice()));
        diag.addView(drow);

        LinearLayout bottom = new LinearLayout(this);
        Button testBtn = action("Probar un aviso", true, v -> {
            OverlayManager.show(this, "informativa", "couch-code", "Asi se ven los avisos", "Todo funciona correctamente", false, null, 6, MascotView.State.HAPPY);
        });
        bottom.addView(testBtn);
        bottom.addView(action("Diagnostico", false, v -> diag.setVisibility(diag.getVisibility() == View.VISIBLE ? View.GONE : View.VISIBLE)));
        bottom.addView(action("Salir", false, v -> finish()));
        right.addView(bottom);

        setContentView(root);
        testBtn.requestFocus();
        loadSessions();
        Log2.i("Inicio abierto");
    }

    @Override protected void onResume() { super.onResume(); h.post(tick); }
    @Override protected void onPause() { h.removeCallbacks(tick); super.onPause(); }

    private TextView section(String s) {
        TextView t = Theme.text(this, s.toUpperCase(), 13, Theme.ORANGE_LIGHT, true);
        t.setLetterSpacing(0.08f);
        t.setPadding(0, Theme.dp(this, 14), 0, Theme.dp(this, 8));
        return t;
    }

    private Button action(String text, boolean primary, View.OnClickListener l) {
        Button b = Theme.button(this, text, primary, 16);
        b.setOnClickListener(l);
        LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(0, Theme.dp(this, 54), 1f);
        lp.setMargins(Theme.dp(this, 4), Theme.dp(this, 8), Theme.dp(this, 4), 0);
        b.setLayoutParams(lp);
        return b;
    }

    private void refresh() {
        boolean ok = HubService.running(this);
        conn.setText(ok ? "●  Conectado al PC (cifrado)" : (Hub.token(this) == null ? "Sin emparejar" : "●  Sin conexion con el PC"));
        conn.setBackground(Theme.round(this, ok ? Theme.OK : Theme.WARN, 99, 0, 0));
        JSONArray open = HubService.lastOpen;
        String sig = (open == null ? "null" : open.toString()) + ok;
        if (sig.equals(lastSig)) return;
        lastSig = sig;
        pendingList.removeAllViews();
        int n = 0;
        for (int i = 0; open != null && i < open.length(); i++) {
            JSONObject o = open.optJSONObject(i);
            if (o == null || "resolved".equals(o.optString("status"))) continue;
            n++;
            pendingList.addView(requestRow(o));
        }
        if (n == 0) {
            TextView none = Theme.text(this, ok ? "Nada pendiente. Claude esta trabajando tranquilo." : "Sin datos del PC.", 17, Theme.MUTED, false);
            none.setPadding(0, 0, 0, Theme.dp(this, 6));
            pendingList.addView(none);
        }
        mascot.setState(!ok ? MascotView.State.ERROR : n > 0 ? MascotView.State.ASK : MascotView.State.IDLE);
    }

    private View requestRow(JSONObject o) {
        String prio = o.optString("priority");
        String type = o.optString("type");
        JSONObject detail = o.optJSONObject("detail");
        String line = HubService.lineFor(type, o.optString("message", ""), detail);
        Button b = Theme.button(this, o.optString("title", "Solicitud") + "\n" + line, "bloqueante".equals(prio), 16);
        b.setGravity(Gravity.START | Gravity.CENTER_VERTICAL);
        b.setMaxLines(2);
        b.setEllipsize(TextUtils.TruncateAt.END);
        b.setOnClickListener(v -> {
            if ("media_review".equals(type)) {
                MediaActivity.pending(o.optString("id"), detail, o.optString("message"));
                startActivity(new Intent(this, MediaActivity.class));
                return;
            }
            RequestActivity.pending(o.optString("id"), type, o.optString("title"), o.optString("project"),
                    o.optString("message"), detail, o.optBoolean("awaiting_decision", false));
            startActivity(new Intent(this, RequestActivity.class));
        });
        LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(LinearLayout.LayoutParams.MATCH_PARENT, LinearLayout.LayoutParams.WRAP_CONTENT);
        lp.bottomMargin = Theme.dp(this, 8);
        b.setLayoutParams(lp);
        return b;
    }

    private void loadSessions() {
        new Thread(() -> {
            String text;
            try {
                Hub.Resp r = Hub.call(this, "GET", "/v1/sessions", null, true);
                JSONArray arr = r.code == 200 ? r.json().optJSONArray("sessions") : null;
                StringBuilder sb = new StringBuilder();
                for (int i = 0; arr != null && i < arr.length() && i < 6; i++) {
                    JSONObject s = arr.optJSONObject(i);
                    sb.append("●  ").append(s.optString("project", "?"))
                      .append("   ").append(s.optString("last_event", s.optString("last_event_name", ""))).append('\n');
                }
                text = sb.length() == 0 ? "No hay sesiones activas." : sb.toString().trim();
            } catch (Throwable t) { text = "No se pudieron leer las sesiones."; }
            final String ft = text;
            runOnUiThread(() -> {
                sessionsList.removeAllViews();
                sessionsList.addView(Theme.text(this, ft, 16, Theme.TEXT, false));
            });
        }).start();
    }

    // ---------------------------------------------------------------- diagnostico
    private void say(String s) { runOnUiThread(() -> diagOut.setText(s)); Log2.i(s); }

    private void testMic() {
        if (checkSelfPermission(android.Manifest.permission.RECORD_AUDIO) != 0) { say("Falta el permiso de microfono"); return; }
        say("Escuchando 4 segundos... habla cerca del control.");
        mascot.setState(MascotView.State.WORK);
        new Thread(() -> {
            int rate = 16000;
            int min = AudioRecord.getMinBufferSize(rate, AudioFormat.CHANNEL_IN_MONO, AudioFormat.ENCODING_PCM_16BIT);
            AudioRecord rec = null;
            try {
                rec = new AudioRecord(MediaRecorder.AudioSource.VOICE_RECOGNITION, rate,
                        AudioFormat.CHANNEL_IN_MONO, AudioFormat.ENCODING_PCM_16BIT, Math.max(min, rate));
                if (rec.getState() != AudioRecord.STATE_INITIALIZED) { say("No se pudo abrir el microfono"); return; }
                rec.startRecording();
                short[] buf = new short[1600];
                long end = System.currentTimeMillis() + 4000;
                double peak = 0;
                while (System.currentTimeMillis() < end) {
                    int r = rec.read(buf, 0, buf.length);
                    for (int i = 0; i < r; i++) peak = Math.max(peak, Math.abs(buf[i]) / 32768.0);
                }
                say(String.format("Microfono: pico %.2f  %s", peak, peak > 0.02 ? "-> se oye sonido" : "-> silencio"));
            } catch (Throwable t) {
                say("Error de microfono: " + t);
            } finally {
                if (rec != null) { try { rec.stop(); } catch (Throwable ignored) {} rec.release(); }
            }
        }).start();
    }

    private void testVoice() {
        Intent i = new Intent(RecognizerIntent.ACTION_RECOGNIZE_SPEECH)
                .putExtra(RecognizerIntent.EXTRA_LANGUAGE_MODEL, RecognizerIntent.LANGUAGE_MODEL_FREE_FORM)
                .putExtra(RecognizerIntent.EXTRA_LANGUAGE, "es-CO")
                .putExtra(RecognizerIntent.EXTRA_PROMPT, "Habla ahora");
        if (i.resolveActivity(getPackageManager()) == null) { say("No hay servicio de dictado disponible"); return; }
        try { startActivityForResult(i, REQ_VOICE); } catch (Throwable t) { say("No se pudo abrir el dictado: " + t); }
    }

    @Override protected void onActivityResult(int req, int res, Intent data) {
        super.onActivityResult(req, res, data);
        if (req != REQ_VOICE) return;
        ArrayList<String> r = data == null ? null : data.getStringArrayListExtra(RecognizerIntent.EXTRA_RESULTS);
        say(res == RESULT_OK && r != null && !r.isEmpty() ? "Dictado: " + r.get(0) : "Dictado cancelado");
    }
}
