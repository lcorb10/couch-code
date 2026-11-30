package com.couchcode.tv;

import android.util.Log;

/** Logs con un tag fijo para leerlos desde el PC con: adb logcat -s CouchCode */
final class Log2 {
    static final String TAG = "CouchCode";
    private Log2() {}
    static void i(String msg) { Log.i(TAG, msg); }
    static void e(String msg, Throwable t) { Log.e(TAG, msg, t); }
}
