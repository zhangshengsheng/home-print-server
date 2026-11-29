package com.zhangsheng.homeprint;

import android.content.Context;
import android.content.SharedPreferences;

/** 本地配置：服务地址、密钥、默认打印机，存于 SharedPreferences */
public class Config {
    private static final String PREF = "homeprint";
    private static final String K_URL = "server_url";
    private static final String K_KEY = "api_key";
    private static final String K_PRINTER = "printer";

    private final SharedPreferences pref;

    public Config(Context ctx) {
        pref = ctx.getApplicationContext().getSharedPreferences(PREF, Context.MODE_PRIVATE);
    }

    public String getUrl() {
        String u = pref.getString(K_URL, "").trim();
        while (u.endsWith("/")) u = u.substring(0, u.length() - 1);
        return u;
    }

    public String getKey() {
        return pref.getString(K_KEY, "").trim();
    }

    public String getPrinter() {
        return pref.getString(K_PRINTER, "").trim();
    }

    public boolean isConfigured() {
        return !getUrl().isEmpty() && !getKey().isEmpty();
    }

    public void save(String url, String key, String printer) {
        pref.edit()
                .putString(K_URL, url.trim())
                .putString(K_KEY, key.trim())
                .putString(K_PRINTER, printer.trim())
                .apply();
    }
}
