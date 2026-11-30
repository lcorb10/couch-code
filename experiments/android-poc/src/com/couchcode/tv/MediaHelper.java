package com.couchcode.tv;

import android.content.ComponentName;
import android.content.Context;
import android.media.MediaMetadata;
import android.media.session.MediaController;
import android.media.session.MediaSessionManager;
import android.media.session.PlaybackState;
import android.os.SystemClock;
import java.util.List;

/** Pausa y reanuda la reproduccion de otra app sin cerrarla, guardando la posicion. */
final class MediaHelper {
    private MediaHelper() {}

    // Sesion guardada (solo en memoria; el PoC no persiste nada)
    static String savedPkg;
    static long savedPos = -1;
    static String savedTitle;

    private static List<MediaController> sessions(Context ctx) {
        MediaSessionManager msm = ctx.getSystemService(MediaSessionManager.class);
        return msm.getActiveSessions(new ComponentName(ctx, MediaListener.class));
    }

    static long currentPosition(PlaybackState st) {
        if (st == null) return -1;
        long pos = st.getPosition();
        if (st.getState() == PlaybackState.STATE_PLAYING && st.getLastPositionUpdateTime() > 0) {
            long delta = SystemClock.elapsedRealtime() - st.getLastPositionUpdateTime();
            pos += (long) (delta * st.getPlaybackSpeed());
        }
        return pos;
    }

    static String describe(Context ctx) {
        StringBuilder sb = new StringBuilder();
        try {
            List<MediaController> list = sessions(ctx);
            sb.append("sesiones=").append(list.size());
            for (MediaController c : list) {
                PlaybackState st = c.getPlaybackState();
                MediaMetadata md = c.getMetadata();
                sb.append("\n  pkg=").append(c.getPackageName())
                  .append(" estado=").append(st == null ? "null" : st.getState())
                  .append(" pos_ms=").append(currentPosition(st))
                  .append(" acciones=").append(st == null ? 0 : st.getActions());
                if (md != null) {
                    sb.append(" titulo=").append(md.getString(MediaMetadata.METADATA_KEY_TITLE))
                      .append(" duracion_ms=").append(md.getLong(MediaMetadata.METADATA_KEY_DURATION))
                      .append(" media_id=").append(md.getString(MediaMetadata.METADATA_KEY_MEDIA_ID));
                }
            }
        } catch (SecurityException se) {
            sb.append("SIN PERMISO de acceso a notificaciones: ").append(se.getMessage());
        } catch (Throwable t) {
            sb.append("error: ").append(t);
        }
        return sb.toString();
    }

    static long savedDuration = -1;

    private static String titleOf(MediaController c) {
        MediaMetadata md = c.getMetadata();
        return md == null ? null : md.getString(MediaMetadata.METADATA_KEY_TITLE);
    }

    /**
     * Pausa la primera sesion que este reproduciendo.
     * Leccion de la prueba real en YouTube: NO extrapolar la posicion con
     * lastPositionUpdateTime (YouTube la deja desactualizada y da minutos de error).
     * Se pausa primero y se lee la posicion ya en estado PAUSED, que es exacta.
     */
    static String pause(Context ctx) {
        try {
            for (MediaController c : sessions(ctx)) {
                PlaybackState st = c.getPlaybackState();
                if (st != null && st.getState() == PlaybackState.STATE_PLAYING) {
                    savedPkg = c.getPackageName();
                    savedTitle = titleOf(c);
                    MediaMetadata md = c.getMetadata();
                    savedDuration = md == null ? -1 : md.getLong(MediaMetadata.METADATA_KEY_DURATION);
                    c.getTransportControls().pause();
                    savedPos = -1;
                    for (int i = 0; i < 15; i++) {           // hasta 1.5 s
                        try { Thread.sleep(100); } catch (InterruptedException ignored) {}
                        PlaybackState p = c.getPlaybackState();
                        if (p != null && p.getState() == PlaybackState.STATE_PAUSED) { savedPos = p.getPosition(); break; }
                    }
                    String exact = savedPos >= 0 ? "exacta" : "no disponible";
                    return "PAUSADO pkg=" + savedPkg + " pos_ms=" + savedPos + " (" + exact + ") duracion_ms="
                            + savedDuration + " titulo=" + savedTitle;
                }
            }
            return "No hay ninguna sesion reproduciendo. " + describe(ctx);
        } catch (SecurityException se) {
            return "SIN PERMISO: " + se.getMessage();
        }
    }

    static boolean isSavedPlaying(Context ctx) {
        if (savedPkg == null) return true;
        try {
            for (MediaController c : sessions(ctx)) {
                if (!savedPkg.equals(c.getPackageName())) continue;
                PlaybackState st = c.getPlaybackState();
                return st != null && st.getState() == PlaybackState.STATE_PLAYING;
            }
        } catch (Throwable ignored) {}
        return false;
    }

    private static Thread watcher;

    /**
     * Durante 120 s tras reanudar, registra cada cambio (titulo, duracion, estado, posicion)
     * para aprender como se ven los anuncios. Si hubo un contenido distinto (anuncio) y luego
     * vuelve el video original lejos del punto guardado, lo devuelve UNA vez a la posicion guardada.
     * Nunca salta anuncios ni pulsa botones.
     */
    private static void watchAfterResume(final MediaController c) {
        if (watcher != null) watcher.interrupt();
        final String title = savedTitle; final long pos = savedPos; final long dur = savedDuration;
        watcher = new Thread(() -> {
            String last = ""; boolean sawOther = false, corrected = false;
            long end = SystemClock.elapsedRealtime() + 120_000;
            try {
                while (SystemClock.elapsedRealtime() < end && !Thread.currentThread().isInterrupted()) {
                    PlaybackState st = c.getPlaybackState();
                    String t = titleOf(c);
                    MediaMetadata md = c.getMetadata();
                    long d = md == null ? -1 : md.getLong(MediaMetadata.METADATA_KEY_DURATION);
                    long p = st == null ? -1 : st.getPosition();
                    int s = st == null ? -1 : st.getState();
                    String sig = t + "|" + d + "|" + s;
                    boolean same = title != null && title.equals(t);
                    if (!sig.equals(last)) {
                        Log2.i("OBS titulo=" + t + " dur_ms=" + d + " estado=" + s + " pos_ms=" + p
                                + (same ? " [video original]" : " [OTRO contenido: anuncio?]"));
                        last = sig;
                    }
                    if (!same) sawOther = true;
                    if (same && sawOther && !corrected && s == PlaybackState.STATE_PLAYING && pos >= 0
                            && (dur <= 0 || pos < dur - 1000) && Math.abs(p - pos) > 5000 && p < pos - 5000) {
                        c.getTransportControls().seekTo(pos);
                        corrected = true;
                        Log2.i("OBS tras el anuncio el video volvio en " + p + " ms; corregido a " + pos);
                    }
                    Thread.sleep(500);
                }
            } catch (InterruptedException ignored) {
            } catch (Throwable e) { Log2.e("watcher", e); }
            Log2.i("OBS fin de observacion");
        });
        watcher.start();
    }

    /** Reanuda la sesion guardada. Si la posicion se movio mas de 2 s, vuelve a la guardada. */
    static String resume(Context ctx) {
        if (savedPkg == null) return "No hay sesion guardada";
        try {
            for (MediaController c : sessions(ctx)) {
                if (!savedPkg.equals(c.getPackageName())) continue;
                PlaybackState st = c.getPlaybackState();
                long now = st == null ? -1 : st.getPosition();   // sin extrapolar
                String extra = "";
                boolean canSeek = st != null && (st.getActions() & PlaybackState.ACTION_SEEK_TO) != 0;
                boolean sameItem = savedTitle != null && savedTitle.equals(titleOf(c));
                boolean inRange = savedDuration <= 0 || savedPos < savedDuration - 1000;
                if (!sameItem) {
                    extra = " (contenido distinto: NO se salta de posicion)";
                } else if (savedPos >= 0 && now >= 0 && Math.abs(now - savedPos) > 2000 && canSeek && inRange) {
                    c.getTransportControls().seekTo(savedPos);
                    extra = " (corregida posicion " + now + " -> " + savedPos + ")";
                }
                c.getTransportControls().play();
                watchAfterResume(c);
                return "REANUDADO pkg=" + savedPkg + " pos_guardada_ms=" + savedPos + " pos_actual_ms=" + now + extra;
            }
            return "La sesion de " + savedPkg + " ya no existe (la app se cerro?)";
        } catch (SecurityException se) {
            return "SIN PERMISO: " + se.getMessage();
        }
    }
}
