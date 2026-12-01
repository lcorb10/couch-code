package com.couchcode.tv;

import android.content.Context;
import android.content.Intent;
import android.graphics.PixelFormat;
import android.os.Handler;
import android.os.Looper;
import android.provider.Settings;
import android.text.TextUtils;
import android.view.Gravity;
import android.view.KeyEvent;
import android.view.View;
import android.view.WindowManager;
import android.view.animation.DecelerateInterpolator;
import android.view.animation.LinearInterpolator;
import android.widget.Button;
import android.widget.FrameLayout;
import android.widget.LinearLayout;
import android.widget.TextView;

/**
 * Aviso flotante estilo A (arriba a la derecha) con el munequito.
 * Seguridad: un solo aviso a la vez, se cierra solo tras un tiempo maximo,
 * y la tecla Atras siempre lo cierra.
 */
final class OverlayManager {
    private OverlayManager() {}

    private static final Handler H = new Handler(Looper.getMainLooper());
    private static View current;
    private static boolean currentInteractive;
    private static Runnable timeout;
    private static String reqId;   // si no es null, los botones actuan sobre una solicitud real del hub
    private static String reqKind; // "media" abre la revision de medios

    static void setKind(String k) { reqKind = k; }

    /** Compatibilidad con las ordenes de prueba por adb. */
    static String show(Context app, String title, String body, boolean interactive, int seconds) {
        return show(app, interactive ? "bloqueante" : "requiere_atencion", "", title, body, interactive, null,
                seconds, interactive ? MascotView.State.ASK : MascotView.State.WAVE);
    }

    static String showRequest(Context app, String title, String body, String requestId, int seconds) {
        return show(app, "bloqueante", "", title, body, true, requestId, seconds, MascotView.State.ASK);
    }

    static String show(Context app, String prio, String project, String title, String line,
                       boolean interactive, String requestId, int seconds, MascotView.State mascotState) {
        if (!Settings.canDrawOverlays(app)) return "SIN PERMISO de superposicion (SYSTEM_ALERT_WINDOW)";
        if (current != null && currentInteractive && !"bloqueante".equals(prio)) {
            Log2.i("Aviso '" + title + "' omitido: hay un aviso con botones en pantalla");
            return "OMITIDO";
        }
        hide(app);
        currentInteractive = interactive;
        reqId = requestId;
        reqKind = null;
        final Context ctx = app.getApplicationContext();
        WindowManager wm = ctx.getSystemService(WindowManager.class);

        LinearLayout card = new LinearLayout(ctx) {
            @Override public boolean dispatchKeyEvent(KeyEvent e) {
                if (e.getKeyCode() == KeyEvent.KEYCODE_BACK && e.getAction() == KeyEvent.ACTION_UP) {
                    Log2.i("Aviso cerrado con Atras");
                    boolean real = reqId != null;
                    hide(ctx);
                    if (real) HubService.restore(ctx, "Atras en el aviso");
                    return true;
                }
                return super.dispatchKeyEvent(e);
            }
        };
        card.setOrientation(LinearLayout.VERTICAL);
        card.setBackground(Theme.round(ctx, Theme.CARD, 18, Theme.priorityColor(prio), 2));
        card.setElevation(Theme.dp(ctx, 12));

        // Fila superior: munequito + textos
        LinearLayout top = new LinearLayout(ctx);
        top.setGravity(Gravity.CENTER_VERTICAL);
        int pad = Theme.dp(ctx, 16);
        top.setPadding(pad, pad, pad, Theme.dp(ctx, 12));
        MascotView mascot = new MascotView(ctx);
        mascot.setState(mascotState);
        LinearLayout.LayoutParams mlp = new LinearLayout.LayoutParams(Theme.dp(ctx, 76), LinearLayout.LayoutParams.WRAP_CONTENT);
        mlp.rightMargin = Theme.dp(ctx, 14);
        top.addView(mascot, mlp);

        LinearLayout texts = new LinearLayout(ctx);
        texts.setOrientation(LinearLayout.VERTICAL);
        LinearLayout chipRow = new LinearLayout(ctx);
        chipRow.setGravity(Gravity.CENTER_VERTICAL);
        chipRow.addView(Theme.chip(ctx, Theme.priorityLabel(prio), Theme.priorityColor(prio)));
        if (project != null && !project.isEmpty()) {
            TextView pj = Theme.text(ctx, project, 13, Theme.MUTED, false);
            pj.setPadding(Theme.dp(ctx, 8), 0, 0, 0);
            pj.setSingleLine(true);
            pj.setEllipsize(TextUtils.TruncateAt.END);
            chipRow.addView(pj);
        }
        texts.addView(chipRow);
        TextView t = Theme.text(ctx, title, 19, Theme.TEXT, true);
        t.setPadding(0, Theme.dp(ctx, 5), 0, 0);
        t.setMaxLines(2);
        t.setEllipsize(TextUtils.TruncateAt.END);
        texts.addView(t);
        if (line != null && !line.isEmpty()) {
            TextView l = Theme.text(ctx, line, 14, Theme.CODE_TEXT, false);
            l.setTypeface(android.graphics.Typeface.MONOSPACE);
            l.setPadding(0, Theme.dp(ctx, 4), 0, 0);
            l.setMaxLines(2);
            l.setEllipsize(TextUtils.TruncateAt.END);
            texts.addView(l);
        }
        top.addView(texts, new LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f));
        card.addView(top);

        Button first = null;
        if (interactive) {
            LinearLayout row = new LinearLayout(ctx);
            row.setPadding(pad, 0, pad, Theme.dp(ctx, 12));
            Button show = Theme.button(ctx, "Muestrame", true, 16);
            Button later = Theme.button(ctx, "Despues", false, 16);
            LinearLayout.LayoutParams bl = new LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f);
            bl.setMargins(Theme.dp(ctx, 4), 0, Theme.dp(ctx, 4), 0);
            row.addView(show, bl);
            row.addView(later, new LinearLayout.LayoutParams(bl));
            show.setOnClickListener(v -> {
                Log2.i("Boton Muestrame pulsado");
                boolean real = reqId != null;
                boolean media = "media".equals(reqKind);
                hide(ctx);
                if (real) HubService.pauseForReview(ctx);   // pausa lo que se este viendo antes de abrir
                Class<?> target = !real ? MainActivity.class : media ? MediaActivity.class : RequestActivity.class;
                ctx.startActivity(new Intent(ctx, target).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK));
            });
            later.setOnClickListener(v -> {
                Log2.i("Boton Despues pulsado");
                String id = reqId;
                hide(ctx);
                if (id != null) { Hub.postpone(ctx, id, 10); HubService.restore(ctx, "Despues en el aviso"); }
            });
            card.addView(row);
            first = show;
        }

        // Barra de tiempo restante
        int secs = Math.max(3, Math.min(seconds, 180));
        FrameLayout track = new FrameLayout(ctx);
        track.setBackground(Theme.round(ctx, 0x33808080, 9, 0, 0));
        View bar = new View(ctx);
        bar.setBackground(Theme.round(ctx, Theme.priorityColor(prio), 9, 0, 0));
        track.addView(bar, new FrameLayout.LayoutParams(FrameLayout.LayoutParams.MATCH_PARENT, Theme.dp(ctx, 4)));
        LinearLayout.LayoutParams tl = new LinearLayout.LayoutParams(LinearLayout.LayoutParams.MATCH_PARENT, Theme.dp(ctx, 4));
        tl.setMargins(Theme.dp(ctx, 16), 0, Theme.dp(ctx, 16), Theme.dp(ctx, 12));
        card.addView(track, tl);

        int flags = WindowManager.LayoutParams.FLAG_NOT_TOUCH_MODAL | WindowManager.LayoutParams.FLAG_LAYOUT_IN_SCREEN;
        if (!interactive) flags |= WindowManager.LayoutParams.FLAG_NOT_FOCUSABLE;
        WindowManager.LayoutParams lp = new WindowManager.LayoutParams(
                Theme.dp(ctx, 430), WindowManager.LayoutParams.WRAP_CONTENT,
                WindowManager.LayoutParams.TYPE_APPLICATION_OVERLAY, flags, PixelFormat.TRANSLUCENT);
        lp.gravity = Gravity.TOP | Gravity.END;
        lp.x = Theme.dp(ctx, 24);
        lp.y = Theme.dp(ctx, 24);
        try {
            wm.addView(card, lp);
        } catch (Throwable e) {
            Log2.e("addView fallo", e);
            return "ERROR al mostrar el aviso: " + e;
        }
        current = card;

        // Animaciones: entrada desde la derecha y barra que se vacia
        card.setAlpha(0f);
        card.setTranslationX(Theme.dp(ctx, 60));
        card.animate().alpha(1f).translationX(0).setDuration(380).setInterpolator(new DecelerateInterpolator()).start();
        bar.post(() -> { bar.setPivotX(0); bar.animate().scaleX(0f).setDuration(secs * 1000L).setInterpolator(new LinearInterpolator()).start(); });
        if (first != null) first.requestFocus();

        try { ctx.startForegroundService(new Intent(ctx, KeepAliveService.class)); }
        catch (Throwable e) { Log2.e("No se pudo iniciar el servicio en primer plano", e); }
        timeout = () -> { Log2.i("Aviso cerrado por tiempo (" + secs + " s)"); hide(ctx); };
        H.postDelayed(timeout, secs * 1000L);
        return "AVISO MOSTRADO interactivo=" + interactive + " cierre_auto_s=" + secs;
    }

    static void hide(Context app) {
        Context ctx = app.getApplicationContext();
        if (timeout != null) { H.removeCallbacks(timeout); timeout = null; }
        if (current != null) {
            try { ctx.getSystemService(WindowManager.class).removeViewImmediate(current); }
            catch (Throwable ignored) {}
            current = null;
        }
        currentInteractive = false;
        try { ctx.stopService(new Intent(ctx, KeepAliveService.class)); } catch (Throwable ignored) {}
    }

    static int dp(Context c, int v) { return Theme.dp(c, v); }
}
