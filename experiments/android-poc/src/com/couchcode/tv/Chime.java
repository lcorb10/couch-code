package com.couchcode.tv;

import android.media.AudioAttributes;
import android.media.AudioFormat;
import android.media.AudioTrack;

/**
 * Sonido de aviso sintetizado (sin archivos). No pide foco de audio,
 * asi que no pausa ni baja el video que se este viendo.
 * level: 0 = sin sonido (informativo), 1 = suave (requiere atencion), 2 = doble (bloqueante)
 */
final class Chime {
    private Chime() {}

    static void play(int level) {
        if (level <= 0) return;
        new Thread(() -> {
            AudioTrack t = null;
            try {
                int rate = 44100;
                // Campanita de 4 notas ascendentes (Do6 Mi6 Sol6 Do7) con timbre de campana:
                // distinta de cualquier musica o dialogo y bien audible sobre una pelicula.
                short[] one = bell(rate, new double[]{1046.5, 1318.5, 1568.0, 2093.0}, 0.12, 0.9);
                short[] pcm = one;
                if (level >= 2) {
                    short[] gap = new short[(int) (rate * 0.12)];
                    pcm = concat(concat(one, gap), one);
                }
                t = new AudioTrack.Builder()
                        .setAudioAttributes(new AudioAttributes.Builder()
                                .setUsage(AudioAttributes.USAGE_ASSISTANCE_SONIFICATION)
                                .setContentType(AudioAttributes.CONTENT_TYPE_SONIFICATION).build())
                        .setAudioFormat(new AudioFormat.Builder()
                                .setEncoding(AudioFormat.ENCODING_PCM_16BIT)
                                .setSampleRate(rate).setChannelMask(AudioFormat.CHANNEL_OUT_MONO).build())
                        .setTransferMode(AudioTrack.MODE_STATIC)
                        .setBufferSizeInBytes(pcm.length * 2)
                        .build();
                t.write(pcm, 0, pcm.length);
                t.play();
                Thread.sleep(pcm.length * 1000L / rate + 100);
                Log2.i("Sonido de aviso nivel " + level);
            } catch (Throwable e) {
                Log2.e("No se pudo reproducir el sonido", e);
            } finally {
                if (t != null) t.release();
            }
        }).start();
    }

    /** Notas seguidas con ataque y caida suaves para que no suene brusco. */
    private static short[] tones(int rate, double[] freqs, double secEach, double vol) {
        int n = (int) (rate * secEach);
        short[] out = new short[n * freqs.length + (int) (rate * 0.25)];
        int k = 0;
        for (int f = 0; f < freqs.length; f++) {
            boolean last = f == freqs.length - 1;
            int len = last ? n + (int) (rate * 0.25) : n;      // la ultima nota resuena un poco mas
            for (int i = 0; i < len; i++, k++) {
                double env = Math.min(1.0, i / (rate * 0.008)) * Math.exp(-i / (rate * (last ? 0.18 : 0.09)));
                double s = Math.sin(2 * Math.PI * freqs[f] * i / rate)
                         + 0.25 * Math.sin(2 * Math.PI * freqs[f] * 2 * i / rate);
                out[k] = (short) (s / 1.25 * env * vol * 32767);
            }
        }
        return out;
    }

    /** Notas de campana superpuestas: cada una empieza 'step' s despues y resuena ~0.9 s. */
    private static short[] bell(int rate, double[] freqs, double step, double vol) {
        double ring = 0.9;
        int total = (int) (rate * (step * (freqs.length - 1) + ring));
        double[] mix = new double[total];
        for (int f = 0; f < freqs.length; f++) {
            int start = (int) (rate * step * f);
            boolean last = f == freqs.length - 1;
            int len = Math.min(total - start, (int) (rate * ring));
            for (int i = 0; i < len; i++) {
                double tt = i / (double) rate;
                double env = Math.min(1.0, i / (rate * 0.004)) * Math.exp(-tt / (last ? 0.35 : 0.22));
                double w = 2 * Math.PI * freqs[f] * tt;
                // parciales inarmonicos tipicos de campana
                double s = Math.sin(w) + 0.45 * Math.sin(2.76 * w) + 0.25 * Math.sin(5.4 * w) * Math.exp(-tt / 0.08);
                mix[start + i] += s * env;
            }
        }
        double peak = 0;
        for (double v : mix) peak = Math.max(peak, Math.abs(v));
        short[] out = new short[total];
        for (int i = 0; i < total; i++) out[i] = (short) (mix[i] / peak * vol * 32767);
        return out;
    }

    private static short[] concat(short[] a, short[] b) {
        short[] r = new short[a.length + b.length];
        System.arraycopy(a, 0, r, 0, a.length);
        System.arraycopy(b, 0, r, a.length, b.length);
        return r;
    }
}
