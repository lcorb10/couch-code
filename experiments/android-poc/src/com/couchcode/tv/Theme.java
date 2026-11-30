package com.couchcode.tv;

import android.content.Context;
import android.content.res.ColorStateList;
import android.graphics.Color;
import android.graphics.Typeface;
import android.graphics.drawable.Drawable;
import android.graphics.drawable.GradientDrawable;
import android.graphics.drawable.StateListDrawable;
import android.util.TypedValue;
import android.view.Gravity;
import android.view.View;
import android.widget.Button;
import android.widget.TextView;

/** Estilo A "Terracota calido": paleta, tipografia y controles con foco visible para el mando. */
final class Theme {
    private Theme() {}

    static final int ORANGE = Color.rgb(217, 119, 87);
    static final int ORANGE_LIGHT = Color.rgb(232, 149, 111);
    static final int BG = Color.rgb(28, 26, 24);
    static final int CARD = Color.rgb(38, 35, 32);
    static final int CODE_BG = Color.rgb(45, 41, 37);
    static final int CODE_BORDER = Color.rgb(61, 54, 49);
    static final int BTN = Color.rgb(47, 42, 38);
    static final int BTN_BORDER = Color.rgb(74, 66, 59);
    static final int TEXT = Color.rgb(243, 237, 230);
    static final int MUTED = Color.rgb(170, 160, 150);
    static final int CODE_TEXT = Color.rgb(247, 233, 220);
    static final int WARN = Color.rgb(250, 204, 120);
    static final int INFO = Color.rgb(127, 179, 232);
    static final int OK = Color.rgb(126, 208, 139);

    static int dp(Context c, float v) { return Math.round(v * c.getResources().getDisplayMetrics().density); }

    static GradientDrawable round(Context c, int fill, float radiusDp, int strokeColor, float strokeDp) {
        GradientDrawable g = new GradientDrawable();
        g.setColor(fill);
        g.setCornerRadius(dp(c, radiusDp));
        if (strokeDp > 0) g.setStroke(dp(c, strokeDp), strokeColor);
        return g;
    }

    /** Fondo de boton: normal oscuro; con foco, naranja con borde claro (bien visible a distancia). */
    static Drawable buttonBg(Context c, boolean primary) {
        StateListDrawable s = new StateListDrawable();
        GradientDrawable focused = round(c, ORANGE, 12, Color.rgb(255, 242, 232), 2.5f);
        GradientDrawable normal = primary
                ? round(c, Color.rgb(94, 58, 44), 12, ORANGE, 2)
                : round(c, BTN, 12, BTN_BORDER, 2);
        s.addState(new int[]{android.R.attr.state_focused}, focused);
        s.addState(new int[]{android.R.attr.state_pressed}, focused);
        s.addState(new int[]{}, normal);
        return s;
    }

    static Button button(Context c, String text, boolean primary, float sp) {
        Button b = new Button(c);
        b.setText(text);
        b.setAllCaps(false);
        b.setTextSize(TypedValue.COMPLEX_UNIT_SP, sp);
        b.setTypeface(Typeface.create("sans-serif-medium", Typeface.NORMAL));
        b.setTextColor(new ColorStateList(
                new int[][]{{android.R.attr.state_focused}, {}},
                new int[]{BG, TEXT}));
        b.setBackground(buttonBg(c, primary));
        b.setStateListAnimator(null);
        b.setShadowLayer(0, 0, 0, 0);
        int p = dp(c, 10);
        b.setPadding(p, p, p, p);
        b.setFocusable(true);
        b.setOnFocusChangeListener((v, has) -> v.animate().scaleX(has ? 1.04f : 1f).scaleY(has ? 1.04f : 1f).setDuration(120).start());
        return b;
    }

    static TextView text(Context c, String s, float sp, int color, boolean bold) {
        TextView t = new TextView(c);
        t.setText(s);
        t.setTextColor(color);
        t.setTextSize(TypedValue.COMPLEX_UNIT_SP, sp);
        t.setTypeface(Typeface.create(bold ? "sans-serif-medium" : "sans-serif", bold ? Typeface.BOLD : Typeface.NORMAL));
        t.setShadowLayer(0, 0, 0, 0);
        return t;
    }

    static TextView code(Context c, String s, float sp) {
        TextView t = text(c, s, sp, CODE_TEXT, false);
        t.setTypeface(Typeface.MONOSPACE);
        t.setBackground(round(c, CODE_BG, 12, CODE_BORDER, 1));
        int p = dp(c, 14);
        t.setPadding(p, p, p, p);
        return t;
    }

    /** Etiqueta tipo "BLOQUEADO" / "ATENCION" / "INFO". */
    static TextView chip(Context c, String label, int bg) {
        TextView t = text(c, label, 11, BG, true);
        t.setLetterSpacing(0.08f);
        t.setBackground(round(c, bg, 99, 0, 0));
        t.setPadding(dp(c, 10), dp(c, 3), dp(c, 10), dp(c, 3));
        t.setGravity(Gravity.CENTER);
        return t;
    }

    static int priorityColor(String prio) {
        if ("bloqueante".equals(prio)) return ORANGE;
        if ("requiere_atencion".equals(prio)) return WARN;
        return INFO;
    }

    static String priorityLabel(String prio) {
        if ("bloqueante".equals(prio)) return "BLOQUEADO";
        if ("requiere_atencion".equals(prio)) return "ATENCION";
        return "INFO";
    }

    static void hide(View v) { v.setVisibility(View.GONE); }
}
