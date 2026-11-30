package com.couchcode.tv;

import android.content.Context;
import android.graphics.Canvas;
import android.graphics.Paint;
import android.os.Handler;
import android.os.Looper;
import android.view.View;
import android.view.animation.AccelerateDecelerateInterpolator;

/**
 * Munequito pixelado propio (inspirado en el estilo de Claude Code, no es el arte oficial).
 * Rejilla 20x14 dibujada con rectangulos: muy barato para una TV de 1 GB.
 * Animaciones ligeras: saltito (traslacion por hardware) y parpadeo cada pocos segundos.
 */
public class MascotView extends View {
    enum State { IDLE, WAVE, ASK, WORK, HAPPY, ERROR }

    private static final String[] BASE = {
        "....OOOOOOOO....",
        "...OOOOOOOOOO...",
        "..OOOOOOOOOOOO..",
        "..OOEEOOOOEEOO..",
        "OOOOEEOOOOEEOOOO",
        "OOOOOOOOOOOOOOOO",
        "..OOOOOOOOOOOO..",
        "..DDDDDDDDDDDD..",
        "..O.O......O.O..",
        "..O.O......O.O..",
    };
    private static final int W = 20, H = 14, OX = 2, OY = 3;

    private final Paint paint = new Paint();
    private State state = State.IDLE;
    private boolean blink;
    private final Handler h = new Handler(Looper.getMainLooper());
    private final Runnable blinker = new Runnable() {
        @Override public void run() {
            blink = true; invalidate();
            h.postDelayed(() -> { blink = false; invalidate(); }, 140);
            h.postDelayed(this, 3200 + (long) (Math.random() * 2500));
        }
    };

    public MascotView(Context c) { super(c); paint.setAntiAlias(false); }

    void setState(State s) { state = s; invalidate(); }

    @Override protected void onAttachedToWindow() {
        super.onAttachedToWindow();
        h.postDelayed(blinker, 2500);
        bob();
    }

    @Override protected void onDetachedFromWindow() {
        h.removeCallbacksAndMessages(null);
        animate().cancel();
        super.onDetachedFromWindow();
    }

    private void bob() {
        if (!isAttachedToWindow()) return;
        float d = -getResources().getDisplayMetrics().density * (state == State.HAPPY ? 8 : 4);
        animate().translationY(d).setDuration(state == State.HAPPY ? 260 : 700)
                .setInterpolator(new AccelerateDecelerateInterpolator())
                .withEndAction(() -> animate().translationY(0).setDuration(state == State.HAPPY ? 260 : 700)
                        .withEndAction(this::bob).start()).start();
    }

    @Override protected void onMeasure(int wSpec, int hSpec) {
        int w = MeasureSpec.getSize(wSpec);
        setMeasuredDimension(w, w * H / W);
    }

    private static int color(char ch) {
        switch (ch) {
            case 'O': return 0xFFD97757;
            case 'D': return 0xFFB85F42;
            case 'E': return 0xFF1A1412;
            case 'Y': return 0xFFF4C267;
            case 'K': return 0xFF3A3A40;
            case 'P': return 0xFFFFFFFF;
            case 'R': return 0xFFE5675F;
            default: return 0;
        }
    }

    @Override protected void onDraw(Canvas cv) {
        float px = getWidth() / (float) W;
        char[][] g = new char[BASE.length][];
        for (int r = 0; r < BASE.length; r++) g[r] = BASE[r].toCharArray();
        // Ojos segun estado
        if (blink || state == State.HAPPY) { setEyes(g, 'O'); }
        if (state == State.HAPPY) { // ^ ^
            g[3][4] = 'E'; g[3][5] = 'E'; g[4][3] = 'E'; g[4][6] = 'E';
            g[3][10] = 'E'; g[3][11] = 'E'; g[4][9] = 'E'; g[4][12] = 'E';
        }
        if (state == State.ERROR) {
            g[3][4] = 'O'; g[3][11] = 'O';
            for (int c = 6; c <= 9; c++) g[5][c] = 'E';
            g[6][5] = 'E'; g[6][10] = 'E';
        }
        for (int r = 0; r < g.length; r++)
            for (int c = 0; c < g[r].length; c++) dot(cv, px, r + OY, c + OX, color(g[r][c]));
        // Accesorios
        switch (state) {
            case ASK: { // bocadillo con un "?" legible (7x7) arriba a la derecha
                String[] q = {
                    "PPPPPP",
                    "PKKKKP",
                    "PPPPKP",
                    "PPPKKP",
                    "PPPKPP",
                    "PPPPPP",
                    "PPPKPP",
                };
                for (int r = 0; r < q.length; r++)
                    for (int c = 0; c < q[r].length(); c++)
                        dot(cv, px, r, c + 14, q[r].charAt(c) == 'K' ? 0xFF3A3A40 : 0xFFFFF3EA);
                break;
            }
            case WAVE:
                dot(cv, px, 3, 0, 0xFFD97757); dot(cv, px, 2, 0, 0xFFD97757); dot(cv, px, 1, 0, 0xFFD97757); dot(cv, px, 1, 1, 0xFFD97757);
                break;
            case WORK:
                dot(cv, px, 0, 16, 0xFFF4C267); dot(cv, px, 1, 15, 0xFFF4C267); dot(cv, px, 1, 17, 0xFFF4C267); dot(cv, px, 2, 16, 0xFFF4C267);
                break;
            case HAPPY:
                int[][] sp = {{0, 1}, {1, 0}, {1, 2}, {2, 1}, {0, 18}, {1, 17}, {1, 19}, {2, 18}};
                for (int[] s : sp) dot(cv, px, s[0], s[1], 0xFFF4C267);
                break;
            case ERROR:
                dot(cv, px, 10, 0, 0xFF3A3A40); dot(cv, px, 10, 1, 0xFF3A3A40); dot(cv, px, 11, 2, 0xFF3A3A40);
                dot(cv, px, 10, 18, 0xFF3A3A40); dot(cv, px, 11, 17, 0xFFE5675F);
                break;
            default:
        }
    }

    private static void setEyes(char[][] g, char v) {
        g[3][4] = v; g[3][5] = v; g[3][10] = v; g[3][11] = v;
        g[4][4] = v; g[4][5] = v; g[4][10] = v; g[4][11] = v;
    }

    private void dot(Canvas cv, float px, int r, int c, int color) {
        if (color == 0) return;
        paint.setColor(color);
        cv.drawRect(c * px, r * px, (c + 1) * px + 0.5f, (r + 1) * px + 0.5f, paint);
    }
}
