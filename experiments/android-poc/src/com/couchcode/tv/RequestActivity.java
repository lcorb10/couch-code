package com.couchcode.tv;

import android.app.Activity;
import android.graphics.Color;
import android.os.Bundle;
import android.text.InputType;
import android.view.Gravity;
import android.view.KeyEvent;
import android.view.View;
import android.view.inputmethod.EditorInfo;
import android.widget.Button;
import android.widget.EditText;
import android.widget.GridLayout;
import android.widget.LinearLayout;
import android.widget.ScrollView;
import android.widget.TextView;
import java.util.ArrayList;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Set;
import org.json.JSONArray;
import org.json.JSONObject;

/**
 * Pantalla "Muestrame" (estilo A) para tres tipos de solicitud:
 *  - permission: comando exacto; Aprobar UNA vez con PIN (lo verifica el PC) o Denegar.
 *  - question:   preguntas con opciones (AskUserQuestion); sin PIN, se envia solo la respuesta.
 *  - plan:       plan de Claude (ExitPlanMode); aprobar requiere PIN.
 * El PIN nunca se guarda en la TV. El texto se muestra siempre como texto plano.
 */
public class RequestActivity extends Activity {
    private static String rId, rType, rTitle, rProject, rMessage;
    private static JSONObject rDetail;
    private static boolean rAwaiting;
    private static RequestActivity current;

    private TextView status, pinDots;
    private LinearLayout left, actions, pinPanel;
    private MascotView mascot;
    private final StringBuilder pin = new StringBuilder();
    private String pinBehaviorFor;     // "permission" o "plan"
    private boolean busy;

    // Preguntas
    private JSONArray questions;
    private int qIndex;
    private final JSONObject answers = new JSONObject();

    static void pending(String id, String type, String title, String project, String message, JSONObject detail, boolean awaiting) {
        if (rAwaiting && !awaiting && rId != null && !rId.equals(id) && HubService.activeId != null) {
            Log2.i("Se conserva " + rId + " (esperando decision); se ignora " + id + " en la pantalla");
            return;
        }
        rId = id; rType = type; rTitle = title; rProject = project; rMessage = message; rDetail = detail; rAwaiting = awaiting;
    }

    static boolean isOpen() { return current != null; }

    static void closeIfOpen() { RequestActivity a = current; if (a != null) a.finish(); }

    @Override protected void onCreate(Bundle b) {
        super.onCreate(b);
        current = this;
        int p = Theme.dp(this, 32);

        LinearLayout root = new LinearLayout(this);
        root.setBackgroundColor(Theme.BG);
        root.setPadding(p, Theme.dp(this, 26), p, Theme.dp(this, 22));

        left = new LinearLayout(this);
        left.setOrientation(LinearLayout.VERTICAL);
        root.addView(left, new LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.MATCH_PARENT, 1f));

        LinearLayout right = new LinearLayout(this);
        right.setOrientation(LinearLayout.VERTICAL);
        right.setGravity(Gravity.CENTER_HORIZONTAL);
        LinearLayout.LayoutParams rl = new LinearLayout.LayoutParams(Theme.dp(this, 250), LinearLayout.LayoutParams.MATCH_PARENT);
        rl.leftMargin = Theme.dp(this, 32);
        root.addView(right, rl);

        mascot = new MascotView(this);
        mascot.setState(rAwaiting ? MascotView.State.ASK : MascotView.State.WAVE);
        LinearLayout.LayoutParams ml = new LinearLayout.LayoutParams(Theme.dp(this, 150), LinearLayout.LayoutParams.WRAP_CONTENT);
        ml.topMargin = Theme.dp(this, 8);
        ml.bottomMargin = Theme.dp(this, 14);
        right.addView(mascot, ml);
        pinPanel = buildPinPanel();
        pinPanel.setVisibility(View.GONE);
        right.addView(pinPanel, new LinearLayout.LayoutParams(LinearLayout.LayoutParams.MATCH_PARENT, LinearLayout.LayoutParams.WRAP_CONTENT));

        // Cabecera comun
        LinearLayout head = new LinearLayout(this);
        head.setGravity(Gravity.CENTER_VERTICAL);
        head.addView(Theme.chip(this, rAwaiting ? "ESPERANDO TU DECISION" : "AVISO", rAwaiting ? Theme.ORANGE : Theme.WARN));
        String tool = rDetail == null ? "" : rDetail.optString("tool", "");
        TextView pj = Theme.text(this, "Proyecto " + (rProject == null || rProject.isEmpty() ? "?" : rProject)
                + (tool.isEmpty() ? "" : "  ·  " + tool), 14, Theme.MUTED, false);
        pj.setPadding(Theme.dp(this, 12), 0, 0, 0);
        head.addView(pj);
        left.addView(head);

        status = Theme.text(this, "", 15, Theme.WARN, false);
        if ("question".equals(rType) && rAwaiting) buildQuestion();
        else if ("plan".equals(rType)) buildPlan();
        else buildPermission();

        setContentView(root);
        if (rId != null) Hub.markSeen(this, rId);
        refreshFullRecord();
        Log2.i("RequestActivity abierta para " + rId + " tipo=" + rType + " esperando=" + rAwaiting);
    }

    // ---------------------------------------------------------------- permiso
    private void buildPermission() {
        TextView t = Theme.text(this, permissionTitle(), 30, Theme.TEXT, true);
        t.setPadding(0, Theme.dp(this, 14), 0, Theme.dp(this, 6));
        left.addView(t);
        String desc = rDetail == null ? "" : rDetail.optString("description", "");
        if (!desc.isEmpty()) left.addView(Theme.text(this, desc, 17, Theme.MUTED, false));
        String sum = rDetail == null ? "" : rDetail.optString("summary", "");
        ScrollView sv = new ScrollView(this);
        LinearLayout body = new LinearLayout(this);
        body.setOrientation(LinearLayout.VERTICAL);
        if (!sum.isEmpty()) {
            TextView code = Theme.code(this, "$ " + sum, 20);
            code.setTag("summary");
            LinearLayout.LayoutParams cl = new LinearLayout.LayoutParams(LinearLayout.LayoutParams.MATCH_PARENT, LinearLayout.LayoutParams.WRAP_CONTENT);
            cl.topMargin = Theme.dp(this, 14);
            body.addView(code, cl);
        } else if (rMessage != null) {
            TextView m = Theme.text(this, rMessage, 18, Theme.TEXT, false);
            m.setPadding(0, Theme.dp(this, 12), 0, 0);
            body.addView(m);
        }
        sv.addView(body);
        left.addView(sv, new LinearLayout.LayoutParams(LinearLayout.LayoutParams.MATCH_PARENT, 0, 1f));
        left.addView(status);
        status.setText(rAwaiting ? "Aprobar vale solo para esta accion. La terminal del PC tambien puede responder."
                : "Responde en la terminal del PC.");

        actions = new LinearLayout(this);
        if (rAwaiting) {
            addAction("Aprobar con PIN", true, 1.3f, v -> showPin("permission"));
            addAction("Denegar", false, 1f, v -> decide("deny", null, null));
            addAction("Despues", false, 1f, v -> postpone());
        } else {
            addAction("Entendido, respondo en el PC", true, 1.4f, v -> leave("visto en la TV"));
            addAction("Despues", false, 1f, v -> postpone());
        }
        left.addView(actions);
        actions.getChildAt(0).requestFocus();
    }

    private String permissionTitle() {
        String tool = rDetail == null ? "" : rDetail.optString("tool", "");
        if ("Bash".equals(tool) || "PowerShell".equals(tool)) return "Claude quiere ejecutar un comando";
        if ("Write".equals(tool) || "Edit".equals(tool)) return "Claude quiere modificar un archivo";
        if ("WebFetch".equals(tool)) return "Claude quiere abrir una pagina web";
        return rTitle == null ? "Claude necesita tu permiso" : rTitle;
    }

    // ---------------------------------------------------------------- plan
    private void buildPlan() {
        TextView t = Theme.text(this, "Claude quiere ejecutar este plan", 30, Theme.TEXT, true);
        t.setPadding(0, Theme.dp(this, 14), 0, Theme.dp(this, 10));
        left.addView(t);
        ScrollView sv = new ScrollView(this);
        sv.setFocusable(true);   // se puede bajar con las flechas
        String plan = rDetail == null ? "" : rDetail.optString("plan", rDetail.optString("plan_preview", ""));
        TextView pt = Theme.code(this, plan, 17);
        pt.setTag("plan");
        pt.setTypeface(android.graphics.Typeface.SANS_SERIF);
        sv.addView(pt);
        left.addView(sv, new LinearLayout.LayoutParams(LinearLayout.LayoutParams.MATCH_PARENT, 0, 1f));
        left.addView(status);
        status.setText(rAwaiting ? "Aprobar el plan permite a Claude empezar a hacer cambios. Requiere PIN."
                : "Responde en la terminal del PC.");
        actions = new LinearLayout(this);
        if (rAwaiting) {
            addAction("Aprobar plan con PIN", true, 1.3f, v -> showPin("plan"));
            addAction("Rechazar", false, 1f, v -> decide("deny", null, null));
            addAction("Despues", false, 1f, v -> postpone());
        } else {
            addAction("Entendido", true, 1f, v -> leave("visto en la TV"));
        }
        left.addView(actions);
        actions.getChildAt(0).requestFocus();
    }

    // ---------------------------------------------------------------- preguntas
    private void buildQuestion() {
        questions = rDetail == null ? null : rDetail.optJSONArray("questions");
        if (questions == null || questions.length() == 0) { buildPermission(); return; }
        qIndex = 0;
        renderQuestion();
    }

    private void renderQuestion() {
        while (left.getChildCount() > 1) left.removeViewAt(1);   // conserva la cabecera
        JSONObject q = questions.optJSONObject(qIndex);
        final String qText = q.optString("question");
        final boolean multi = q.optBoolean("multiSelect", false);
        String header = q.optString("header", "");
        TextView step = Theme.text(this, (questions.length() > 1 ? "Pregunta " + (qIndex + 1) + " de " + questions.length() + "  ·  " : "")
                + header, 15, Theme.ORANGE_LIGHT, true);
        step.setPadding(0, Theme.dp(this, 12), 0, 0);
        left.addView(step);
        TextView t = Theme.text(this, qText, 26, Theme.TEXT, true);
        t.setPadding(0, Theme.dp(this, 6), 0, Theme.dp(this, 10));
        left.addView(t);

        ScrollView sv = new ScrollView(this);
        LinearLayout opts = new LinearLayout(this);
        opts.setOrientation(LinearLayout.VERTICAL);
        sv.addView(opts);
        left.addView(sv, new LinearLayout.LayoutParams(LinearLayout.LayoutParams.MATCH_PARENT, 0, 1f));

        final Set<String> chosen = new LinkedHashSet<>();
        final List<Button> optionButtons = new ArrayList<>();
        JSONArray os = q.optJSONArray("options");
        for (int i = 0; os != null && i < os.length(); i++) {
            JSONObject o = os.optJSONObject(i);
            final String label = o.optString("label");
            String desc = o.optString("description", "");
            Button ob = Theme.button(this, optionText(label, desc, multi, false), false, 17);
            ob.setGravity(Gravity.START | Gravity.CENTER_VERTICAL);
            ob.setOnClickListener(v -> {
                if (!multi) { submitAnswer(qText, label); return; }
                if (chosen.contains(label)) chosen.remove(label); else chosen.add(label);
                ob.setText(optionText(label, desc, true, chosen.contains(label)));
            });
            LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(LinearLayout.LayoutParams.MATCH_PARENT, LinearLayout.LayoutParams.WRAP_CONTENT);
            lp.bottomMargin = Theme.dp(this, 8);
            opts.addView(ob, lp);
            optionButtons.add(ob);
        }

        // Otra respuesta (teclado o voz con el micro del teclado de Google)
        final EditText other = new EditText(this);
        other.setHint("Otra respuesta (escribe o dicta)");
        other.setHintTextColor(Theme.MUTED);
        other.setTextColor(Theme.TEXT);
        other.setTextSize(17);
        other.setSingleLine(true);
        other.setInputType(InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_FLAG_CAP_SENTENCES);
        other.setImeOptions(EditorInfo.IME_ACTION_DONE);
        other.setFilters(new android.text.InputFilter[]{new android.text.InputFilter.LengthFilter(500)});
        other.setBackground(Theme.round(this, Theme.CODE_BG, 12, Theme.CODE_BORDER, 1));
        int ep = Theme.dp(this, 12);
        other.setPadding(ep, ep, ep, ep);
        other.setOnEditorActionListener((v, id, ev) -> {
            String s = other.getText().toString().trim();
            if (!s.isEmpty()) submitAnswer(qText, s);
            return true;
        });
        opts.addView(other);

        left.addView(status);
        status.setText(multi ? "Marca una o varias opciones y pulsa Confirmar." : "Elige una opcion con las flechas y OK.");
        actions = new LinearLayout(this);
        if (multi) addAction("Confirmar seleccion", true, 1.3f, v -> {
            String s = other.getText().toString().trim();
            if (!chosen.isEmpty()) submitAnswer(qText, android.text.TextUtils.join(", ", chosen));
            else if (!s.isEmpty()) submitAnswer(qText, s);
            else status.setText("Elige al menos una opcion.");
        });
        addAction("Responder en el PC", false, 1f, v -> leave("pregunta: responder en el PC"));
        left.addView(actions);
        if (!optionButtons.isEmpty()) optionButtons.get(0).requestFocus();
    }

    private static String optionText(String label, String desc, boolean multi, boolean checked) {
        String box = multi ? (checked ? "[x]  " : "[  ]  ") : "";
        return box + label + (desc.isEmpty() ? "" : "\n" + desc);
    }

    private void submitAnswer(String qText, String value) {
        try { answers.put(qText, value); } catch (Throwable ignored) {}
        if (qIndex + 1 < questions.length()) { qIndex++; renderQuestion(); return; }
        decide("allow", null, answers);
    }

    // ---------------------------------------------------------------- PIN
    private LinearLayout buildPinPanel() {
        LinearLayout panel = new LinearLayout(this);
        panel.setOrientation(LinearLayout.VERTICAL);
        panel.setGravity(Gravity.CENTER_HORIZONTAL);
        panel.addView(Theme.text(this, "PIN", 20, Theme.TEXT, true));
        pinDots = Theme.text(this, "", 26, Theme.ORANGE, true);
        pinDots.setLetterSpacing(0.3f);
        pinDots.setPadding(0, Theme.dp(this, 4), 0, Theme.dp(this, 10));
        panel.addView(pinDots);
        GridLayout g = new GridLayout(this);
        g.setColumnCount(3);
        String[] keys = {"1", "2", "3", "4", "5", "6", "7", "8", "9", "<", "0", "OK"};
        for (String k : keys) {
            Button bt = Theme.button(this, k.equals("<") ? "Borrar" : k, k.equals("OK"), k.length() > 1 ? 15 : 22);
            bt.setOnClickListener(v -> pinKey(k));
            GridLayout.LayoutParams lp = new GridLayout.LayoutParams();
            lp.width = Theme.dp(this, 74);
            lp.height = Theme.dp(this, 52);
            lp.setMargins(Theme.dp(this, 4), Theme.dp(this, 4), Theme.dp(this, 4), Theme.dp(this, 4));
            g.addView(bt, lp);
        }
        panel.addView(g);
        Button cancel = Theme.button(this, "Cancelar", false, 15);
        cancel.setOnClickListener(v -> hidePin());
        LinearLayout.LayoutParams cl = new LinearLayout.LayoutParams(Theme.dp(this, 160), LinearLayout.LayoutParams.WRAP_CONTENT);
        cl.topMargin = Theme.dp(this, 6);
        panel.addView(cancel, cl);
        return panel;
    }

    private void showPin(String forType) {
        pinBehaviorFor = forType;
        pin.setLength(0); refreshPin();
        actions.setVisibility(View.GONE);
        pinPanel.setVisibility(View.VISIBLE);
        status.setText("Escribe el PIN con las flechas y OK, o con los numeros del control.");
        ((GridLayout) pinPanel.getChildAt(2)).getChildAt(0).requestFocus();
    }

    private void hidePin() {
        pin.setLength(0);
        pinPanel.setVisibility(View.GONE);
        actions.setVisibility(View.VISIBLE);
        actions.getChildAt(0).requestFocus();
    }

    private void pinKey(String k) {
        if (busy) return;
        if (k.equals("<")) { if (pin.length() > 0) pin.setLength(pin.length() - 1); }
        else if (k.equals("OK")) { if (pin.length() >= 4) decide("allow", pin.toString(), null); }
        else if (pin.length() < 8) pin.append(k);
        refreshPin();
    }

    private void refreshPin() {
        StringBuilder s = new StringBuilder();
        for (int i = 0; i < Math.max(4, pin.length()); i++) s.append(i < pin.length() ? "●" : "○");
        pinDots.setText(s.toString());
    }

    // ---------------------------------------------------------------- acciones
    private void decide(String behavior, String pinValue, JSONObject ans) {
        if (busy || rId == null) return;
        busy = true;
        final String id = rId;
        status.setText("Enviando...");
        new Thread(() -> {
            String msg; boolean done = false;
            try {
                JSONObject req = new JSONObject().put("behavior", behavior);
                if (pinValue != null) req.put("pin", pinValue);
                if (ans != null) req.put("answers", ans);
                Hub.Resp r = Hub.call(this, "POST", "/v1/requests/" + id + "/decision", req.toString(), true);
                String err = "";
                try { err = r.json().optString("error", ""); } catch (Throwable ignored) {}
                if (r.code == 200) {
                    done = true;
                    if (ans != null) msg = "Respuesta enviada. Claude continua.";
                    else if (behavior.equals("allow")) msg = "plan".equals(rType) ? "Plan aprobado. Claude empieza." : "Aprobado solo esta vez. Claude continua.";
                    else msg = "Denegado. Claude lo sabra.";
                } else if (err.equals("pin_incorrecto")) {
                    msg = "PIN incorrecto. Intentos restantes: " + r.json().optInt("remaining", 0);
                } else if (err.equals("pin_bloqueado")) {
                    msg = "Demasiados intentos. Bloqueado " + (r.json().optInt("retry_after", 600) / 60 + 1) + " min.";
                } else if (err.equals("no_esperando")) {
                    msg = "Claude ya no espera esta respuesta (se respondio en el PC o expiro).";
                } else if (err.equals("respuesta_invalida")) {
                    msg = "El PC rechazo la respuesta como invalida.";
                } else {
                    msg = "No se pudo enviar (http " + r.code + " " + err + ")";
                }
                Log2.i("Decision " + behavior + " sobre " + id + " -> http " + r.code + " " + err);
            } catch (Throwable t) {
                msg = "Error de conexion con el PC: " + t.getMessage();
            }
            final String fm = msg; final boolean fd = done;
            runOnUiThread(() -> {
                busy = false;
                status.setText(fm);
                pin.setLength(0);
                if (pinDots != null) refreshPin();
                if (fd) {
                    mascot.setState(behavior.equals("allow") ? MascotView.State.HAPPY : MascotView.State.IDLE);
                    status.setTextColor(Theme.OK);
                    status.postDelayed(() -> leave("decision en la TV"), 1600);
                } else if (fm.startsWith("Claude ya no")) {
                    status.postDelayed(() -> leave("ya resuelta"), 2500);
                } else if (fm.startsWith("Error de conexion")) {
                    mascot.setState(MascotView.State.ERROR);
                }
            });
        }).start();
    }

    /** Pide el registro completo (comando entero o plan completo) y actualiza la vista. */
    private void refreshFullRecord() {
        final String id = rId;
        if (id == null) return;
        new Thread(() -> {
            try {
                Hub.Resp r = Hub.call(this, "GET", "/v1/requests/" + id, null, true);
                if (r.code != 200) return;
                JSONObject d = r.json().optJSONObject("detail");
                if (d == null) return;
                runOnUiThread(() -> {
                    View s = getWindow().getDecorView().findViewWithTag("summary");
                    if (s instanceof TextView && !d.optString("summary", "").isEmpty()) ((TextView) s).setText("$ " + d.optString("summary"));
                    View p = getWindow().getDecorView().findViewWithTag("plan");
                    if (p instanceof TextView && !d.optString("plan", "").isEmpty()) ((TextView) p).setText(d.optString("plan"));
                });
            } catch (Throwable ignored) {}
        }).start();
    }

    private void addAction(String text, boolean primary, float weight, View.OnClickListener l) {
        Button b = Theme.button(this, text, primary, 18);
        b.setOnClickListener(l);
        LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(0, Theme.dp(this, 56), weight);
        lp.setMargins(Theme.dp(this, 4), Theme.dp(this, 8), Theme.dp(this, 4), 0);
        actions.addView(b, lp);
    }

    private void postpone() {
        if (rId != null) Hub.postpone(this, rId, 10);
        leave("pospuesto en la TV");
    }

    private void leave(String why) {
        rAwaiting = false;
        finish();
        HubService.restore(this, why);
    }

    @Override public boolean onKeyUp(int keyCode, KeyEvent e) {
        if (pinPanel != null && pinPanel.getVisibility() == View.VISIBLE) {
            if (keyCode >= KeyEvent.KEYCODE_0 && keyCode <= KeyEvent.KEYCODE_9) { pinKey(String.valueOf(keyCode - KeyEvent.KEYCODE_0)); return true; }
            if (keyCode == KeyEvent.KEYCODE_BACK) { hidePin(); return true; }
        }
        if (keyCode == KeyEvent.KEYCODE_BACK) { leave("Atras en la TV"); return true; }
        return super.onKeyUp(keyCode, e);
    }

    @Override protected void onDestroy() {
        if (current == this) current = null;
        super.onDestroy();
    }

    static int unused() { return Color.TRANSPARENT; }
}
