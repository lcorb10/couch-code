package com.couchcode.tv;

import android.app.Activity;
import android.graphics.Bitmap;
import android.graphics.BitmapFactory;
import android.graphics.Color;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.text.InputType;
import android.view.Gravity;
import android.view.KeyEvent;
import android.view.View;
import android.view.inputmethod.EditorInfo;
import android.widget.Button;
import android.widget.EditText;
import android.widget.FrameLayout;
import android.widget.ImageView;
import android.widget.LinearLayout;
import android.widget.TextView;
import android.widget.VideoView;
import java.io.File;
import java.util.Locale;
import org.json.JSONArray;
import org.json.JSONObject;

/**
 * Revision de medios (estilo A). Pensada para una TV de ~1 GB:
 * - el PC entrega versiones ligeras (720p H.264 / JPEG 1280px);
 * - se descarga un elemento a la vez a la cache de la app y se reproduce con el reproductor del sistema;
 * - un solo VideoView/ImageView, liberado al salir; la cache se borra al cerrar.
 * Mando: OK = pausa/reanuda, izq/der = -5/+5 s (video) o anterior/siguiente (imagen),
 * arriba = panel de respuesta, abajo = ocultar panel, Atras = salir.
 */
public class MediaActivity extends Activity {
    private static String rId, rNote, rAsk;
    private static JSONArray rItems;
    private static MediaActivity current;

    private final Handler h = new Handler(Looper.getMainLooper());
    private FrameLayout stage;
    private VideoView video;
    private ImageView image;
    private TextView info, counter, status;
    private LinearLayout panel, textRow;
    private EditText comment;
    private MascotView mascot;
    private int index;
    private double markerS = -1;
    private File currentFile;
    private boolean sent;
    private LinearLayout bar;
    private TextView seekToast;
    private int barLevel = 1;   // 0 oculto, 1 info, 2 info + panel de respuesta

    static void pending(String id, JSONObject detail, String note) {
        rId = id;
        rItems = detail == null ? null : detail.optJSONArray("items");
        rNote = detail == null ? note : detail.optString("note", note);
        rAsk = detail == null ? null : detail.optString("ask", null);
        if (rAsk != null && (rAsk.isEmpty() || "null".equals(rAsk))) rAsk = null;
    }

    static boolean isOpen() { return current != null; }

    static void closeIfOpen() { MediaActivity a = current; if (a != null) a.finish(); }

    private final Runnable tick = new Runnable() {
        @Override public void run() {
            if (video != null && video.getVisibility() == View.VISIBLE) {
                int pos = video.getCurrentPosition(), dur = video.getDuration();
                String m = markerS >= 0 ? "   ·   marca en " + fmt((int) (markerS * 1000)) : "";
                counter.setText(fmt(pos) + " / " + fmt(Math.max(dur, 0)) + m + itemsLabel());
            }
            h.postDelayed(this, 500);
        }
    };

    @Override protected void onCreate(Bundle b) {
        super.onCreate(b);
        current = this;
        FrameLayout root = new FrameLayout(this);
        root.setBackgroundColor(Color.BLACK);

        stage = new FrameLayout(this);
        root.addView(stage, new FrameLayout.LayoutParams(-1, -1));
        video = new VideoView(this);
        FrameLayout.LayoutParams vl = new FrameLayout.LayoutParams(-1, -1, Gravity.CENTER);
        stage.addView(video, vl);
        image = new ImageView(this);
        image.setScaleType(ImageView.ScaleType.FIT_CENTER);
        stage.addView(image, new FrameLayout.LayoutParams(-1, -1));

        // Barra inferior estilo A
        bar = new LinearLayout(this);
        bar.setOrientation(LinearLayout.VERTICAL);
        bar.setBackground(Theme.round(this, 0xE6262320, 18, Theme.ORANGE, 2));
        int p = Theme.dp(this, 14);
        bar.setPadding(p, p, p, p);
        FrameLayout.LayoutParams bl = new FrameLayout.LayoutParams(-1, -2, Gravity.BOTTOM);
        bl.setMargins(Theme.dp(this, 24), 0, Theme.dp(this, 24), Theme.dp(this, 18));
        root.addView(bar, bl);

        LinearLayout top = new LinearLayout(this);
        top.setGravity(Gravity.CENTER_VERTICAL);
        mascot = new MascotView(this);
        mascot.setState(MascotView.State.WAVE);
        LinearLayout.LayoutParams ml = new LinearLayout.LayoutParams(Theme.dp(this, 64), -2);
        ml.rightMargin = Theme.dp(this, 12);
        top.addView(mascot, ml);
        LinearLayout texts = new LinearLayout(this);
        texts.setOrientation(LinearLayout.VERTICAL);
        info = Theme.text(this, rNote == null || rNote.isEmpty() ? "Claude quiere mostrarte algo" : rNote, 18, Theme.TEXT, true);
        info.setMaxLines(2);
        texts.addView(info);
        counter = Theme.text(this, "Cargando...", 14, Theme.MUTED, false);
        texts.addView(counter);
        top.addView(texts, new LinearLayout.LayoutParams(0, -2, 1f));
        TextView keys = Theme.text(this, "OK pausa  ·  ◀ ▶ 10 s  ·  ▲ responder  ·  ▼ ocultar", 13, Theme.MUTED, false);
        top.addView(keys);
        bar.addView(top);

        status = Theme.text(this, rAsk != null ? "Claude pregunta: " + rAsk : "", 16, Theme.WARN, true);
        status.setPadding(0, Theme.dp(this, 8), 0, 0);
        if (rAsk == null) status.setVisibility(View.GONE);
        bar.addView(status);

        // Panel de respuesta (se abre con flecha arriba)
        panel = new LinearLayout(this);
        panel.setOrientation(LinearLayout.VERTICAL);
        panel.setVisibility(View.GONE);
        LinearLayout row = new LinearLayout(this);
        row.addView(btn("Esta bien", true, v -> send("ok", null)));
        row.addView(btn("Hay un problema", false, v -> askText("problema")));
        row.addView(btn("Comentar", false, v -> askText("comentario")));
        row.addView(btn("Volver a la marca", false, v -> toMarker()));
        if (rItems != null && rItems.length() > 1) row.addView(btn("Siguiente", false, v -> load(index + 1)));
        panel.addView(row);
        textRow = new LinearLayout(this);
        textRow.setVisibility(View.GONE);
        comment = new EditText(this);
        comment.setHint("Escribe o dicta tu comentario (micro del teclado)");
        comment.setHintTextColor(Theme.MUTED);
        comment.setTextColor(Theme.TEXT);
        comment.setTextSize(17);
        comment.setSingleLine(true);
        comment.setInputType(InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_FLAG_CAP_SENTENCES);
        comment.setImeOptions(EditorInfo.IME_ACTION_SEND);
        comment.setFilters(new android.text.InputFilter[]{new android.text.InputFilter.LengthFilter(1000)});
        comment.setBackground(Theme.round(this, Theme.CODE_BG, 12, Theme.CODE_BORDER, 1));
        int ep = Theme.dp(this, 12);
        comment.setPadding(ep, ep, ep, ep);
        textRow.addView(comment, new LinearLayout.LayoutParams(0, -2, 1f));
        Button sendBtn = btn("Enviar", true, v -> send(pendingVerdict, comment.getText().toString().trim()));
        textRow.addView(sendBtn);
        comment.setOnEditorActionListener((v, id, ev) -> { send(pendingVerdict, comment.getText().toString().trim()); return true; });
        panel.addView(textRow);
        bar.addView(panel);

        seekToast = Theme.text(this, "", 30, Theme.TEXT, true);
        seekToast.setBackground(Theme.round(this, 0xCC1C1A18, 16, Theme.ORANGE, 2));
        seekToast.setPadding(Theme.dp(this, 22), Theme.dp(this, 10), Theme.dp(this, 22), Theme.dp(this, 10));
        seekToast.setVisibility(View.GONE);
        root.addView(seekToast, new FrameLayout.LayoutParams(-2, -2, Gravity.CENTER));
        setContentView(root);
        if (rId != null) Hub.markSeen(this, rId);
        load(0);
        Log2.i("MediaActivity abierta para " + rId + " elementos=" + (rItems == null ? 0 : rItems.length()));
    }

    private String pendingVerdict = "comentario";

    private Button btn(String t, boolean primary, View.OnClickListener l) {
        Button b = Theme.button(this, t, primary, 15);
        b.setOnClickListener(l);
        LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(-2, Theme.dp(this, 48));
        lp.setMargins(Theme.dp(this, 4), Theme.dp(this, 8), Theme.dp(this, 4), 0);
        b.setLayoutParams(lp);
        b.setPadding(Theme.dp(this, 16), 0, Theme.dp(this, 16), 0);
        return b;
    }

    private String itemsLabel() {
        return rItems != null && rItems.length() > 1 ? "   ·   " + (index + 1) + " de " + rItems.length() : "";
    }

    // ---------------------------------------------------------------- carga
    private void load(int i) {
        if (rItems == null || rItems.length() == 0) { counter.setText("Sin elementos"); return; }
        index = (i % rItems.length() + rItems.length()) % rItems.length();
        JSONObject it = rItems.optJSONObject(index);
        final String id = it.optString("media_id");
        final boolean isVideo = "video".equals(it.optString("kind"));
        markerS = it.isNull("marker_s") ? -1 : it.optDouble("marker_s", -1);
        counter.setText("Descargando " + it.optString("name", "") + "..." + itemsLabel());
        mascot.setState(MascotView.State.WORK);
        stopVideo();
        image.setImageDrawable(null);
        new Thread(() -> {
            try {
                File dir = new File(getCacheDir(), "media");
                dir.mkdirs();
                for (File f : dir.listFiles()) f.delete();      // un solo archivo a la vez
                File out = new File(dir, id + (isVideo ? ".mp4" : ".jpg"));
                long n = Hub.download(this, "/v1/media/" + id + "/proxy", out, 400L * 1024 * 1024);
                Log2.i("Medio " + id + " descargado: " + n / 1024 + " KB");
                runOnUiThread(() -> show(out, isVideo));
            } catch (Throwable t) {
                Log2.e("No se pudo descargar el medio", t);
                runOnUiThread(() -> { counter.setText("No se pudo cargar: " + t.getMessage()); mascot.setState(MascotView.State.ERROR); });
            }
        }).start();
    }

    private void show(File f, boolean isVideo) {
        currentFile = f;
        mascot.setState(rAsk != null ? MascotView.State.ASK : MascotView.State.WAVE);
        if (isVideo) {
            image.setVisibility(View.GONE);
            video.setVisibility(View.VISIBLE);
            video.setVideoPath(f.getAbsolutePath());
            video.setOnPreparedListener(mp -> {
                if (markerS > 0) mp.seekTo((long) Math.max(0, (markerS - 3) * 1000), android.media.MediaPlayer.SEEK_CLOSEST);
                video.start();
            });
            video.setOnErrorListener((mp, w, e) -> { counter.setText("Error de reproduccion (" + w + "/" + e + ")"); return true; });
            h.removeCallbacks(tick);
            h.post(tick);
        } else {
            video.setVisibility(View.GONE);
            image.setVisibility(View.VISIBLE);
            BitmapFactory.Options o = new BitmapFactory.Options();
            o.inJustDecodeBounds = true;
            BitmapFactory.decodeFile(f.getAbsolutePath(), o);
            int s = 1;
            while (o.outWidth / (s * 2) >= 1280 || o.outHeight / (s * 2) >= 720) s *= 2;
            o = new BitmapFactory.Options();
            o.inSampleSize = s;
            o.inPreferredConfig = Bitmap.Config.RGB_565;   // mitad de memoria
            image.setImageBitmap(BitmapFactory.decodeFile(f.getAbsolutePath(), o));
            counter.setText(rItems.optJSONObject(index).optString("name", "") + itemsLabel());
        }
    }

    private void toMarker() {
        if (video.getVisibility() == View.VISIBLE && markerS >= 0) {
            video.seekTo((int) Math.max(0, (markerS - 3) * 1000));
            video.start();
        }
    }

    private void stopVideo() {
        h.removeCallbacks(tick);
        try { video.stopPlayback(); } catch (Throwable ignored) {}
    }

    // ---------------------------------------------------------------- respuesta
    private void setBarLevel(int lvl) {
        barLevel = Math.max(0, Math.min(2, lvl));
        bar.setVisibility(barLevel == 0 ? View.GONE : View.VISIBLE);
        if (barLevel == 2) showPanel();
        else { panel.setVisibility(View.GONE); textRow.setVisibility(View.GONE); getWindow().getDecorView().requestFocus(); }
    }

    private void seekBy(int ms) {
        int dur = video.getDuration();
        int to = Math.max(0, Math.min(dur > 0 ? dur - 500 : Integer.MAX_VALUE, video.getCurrentPosition() + ms));
        video.seekTo(to);
        seekToast.setText((ms > 0 ? "+" : "-") + Math.abs(ms / 1000) + " s  →  " + fmt(to));
        seekToast.setVisibility(View.VISIBLE);
        h.removeCallbacks(hideToast);
        h.postDelayed(hideToast, 1200);
    }

    private final Runnable hideToast = () -> seekToast.setVisibility(View.GONE);

    private void showPanel() {
        barLevel = 2;
        bar.setVisibility(View.VISIBLE);
        panel.setVisibility(View.VISIBLE);
        ((LinearLayout) panel.getChildAt(0)).getChildAt(0).requestFocus();
    }

    private void askText(String verdict) {
        pendingVerdict = verdict;
        textRow.setVisibility(View.VISIBLE);
        comment.requestFocus();
        status.setVisibility(View.VISIBLE);
        status.setText(verdict.equals("problema") ? "Describe el problema (puedes dictarlo con el micro del teclado)" : "Escribe o dicta tu comentario");
    }

    private void send(String verdict, String text) {
        if (sent || rId == null) return;
        if (!"ok".equals(verdict) && (text == null || text.isEmpty())) { status.setText("Escribe o dicta algo antes de enviar."); return; }
        sent = true;
        status.setVisibility(View.VISIBLE);
        status.setText("Enviando a Claude...");
        final String id = rId;
        new Thread(() -> {
            String msg; boolean ok = false;
            try {
                JSONObject body = new JSONObject().put("verdict", verdict);
                if (text != null && !text.isEmpty()) body.put("text", text);
                Hub.Resp r = Hub.call(this, "POST", "/v1/requests/" + id + "/feedback", body.toString(), true);
                ok = r.code == 200;
                msg = ok ? "Enviado. Claude ya tiene tu respuesta." : (r.code == 409 ? "Claude ya no espera esta revision." : "No se pudo enviar (http " + r.code + ")");
            } catch (Throwable t) { msg = "Error de conexion: " + t.getMessage(); }
            final String fm = msg; final boolean fok = ok;
            runOnUiThread(() -> {
                status.setText(fm);
                if (fok) { mascot.setState(MascotView.State.HAPPY); status.setTextColor(Theme.OK); h.postDelayed(() -> leave("revisado en la TV"), 1600); }
                else sent = false;
            });
        }).start();
    }

    private void leave(String why) {
        stopVideo();
        finish();
        HubService.restore(this, why);
    }

    // ---------------------------------------------------------------- mando
    @Override public boolean dispatchKeyEvent(KeyEvent e) {
        if (e.getAction() != KeyEvent.ACTION_DOWN) return super.dispatchKeyEvent(e);
        boolean panelOpen = barLevel == 2;
        boolean isVideo = video.getVisibility() == View.VISIBLE;
        int step = e.getRepeatCount() > 3 ? 30000 : 10000;   // mantener pulsado acelera
        switch (e.getKeyCode()) {
            case KeyEvent.KEYCODE_DPAD_UP:
                if (!panelOpen) { setBarLevel(barLevel + 1); return true; }
                break;
            case KeyEvent.KEYCODE_DPAD_DOWN:
                if (panelOpen && comment.hasFocus()) break;
                if (panelOpen && !isOnBottomRow()) break;
                setBarLevel(barLevel - 1); return true;
            case KeyEvent.KEYCODE_DPAD_CENTER:
            case KeyEvent.KEYCODE_ENTER:
            case KeyEvent.KEYCODE_MEDIA_PLAY_PAUSE:
            case KeyEvent.KEYCODE_MEDIA_PLAY:
            case KeyEvent.KEYCODE_MEDIA_PAUSE:
                if (!panelOpen && isVideo) {
                    if (video.isPlaying()) { video.pause(); seekToast.setText("Pausa  " + fmt(video.getCurrentPosition())); }
                    else { video.start(); seekToast.setText("▶  " + fmt(video.getCurrentPosition())); }
                    seekToast.setVisibility(View.VISIBLE); h.removeCallbacks(hideToast); h.postDelayed(hideToast, 1000);
                    return true;
                }
                break;
            case KeyEvent.KEYCODE_DPAD_LEFT:
            case KeyEvent.KEYCODE_MEDIA_REWIND:
                if (!panelOpen) { if (isVideo) seekBy(-step); else load(index - 1); return true; }
                break;
            case KeyEvent.KEYCODE_DPAD_RIGHT:
            case KeyEvent.KEYCODE_MEDIA_FAST_FORWARD:
                if (!panelOpen) { if (isVideo) seekBy(step); else load(index + 1); return true; }
                break;
            case KeyEvent.KEYCODE_BACK:
                if (panelOpen) { setBarLevel(1); return true; }
                if (barLevel == 0) { setBarLevel(1); return true; }
                leave("Atras en la revision");
                return true;
            default:
        }
        return super.dispatchKeyEvent(e);
    }

    /** true si el foco esta en la fila de botones (para que abajo cierre el panel). */
    private boolean isOnBottomRow() {
        View f = getCurrentFocus();
        return f != null && f.getParent() == panel.getChildAt(0);
    }

    @Override protected void onStop() { super.onStop(); if (isFinishing()) stopVideo(); }

    @Override protected void onDestroy() {
        stopVideo();
        image.setImageDrawable(null);
        File dir = new File(getCacheDir(), "media");
        File[] fs = dir.listFiles();
        if (fs != null) for (File f : fs) f.delete();   // nada se queda guardado en la TV
        if (current == this) current = null;
        super.onDestroy();
    }

    private static String fmt(int ms) {
        int s = Math.max(0, ms / 1000);
        return String.format(Locale.US, "%d:%02d", s / 60, s % 60);
    }
}
