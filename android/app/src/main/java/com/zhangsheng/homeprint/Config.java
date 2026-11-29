package com.zhangsheng.homeprint;

import android.content.Context;
import android.content.SharedPreferences;

/**
 * 本地配置：服务地址、密钥、默认打印机，存于 SharedPreferences。
 *
 * V1.7 起支持「远程 / 本地」两套地址：
 * - 远程：公网反代域名，在家外面用（默认 http://print.example.com）
 * - 本地：局域网直连 NAS，在家用，速度快且不绕公网（默认 http://192.0.2.160:28090）
 * 当前只激活其中一个，切换时不需要重新填地址。
 */
public class Config {
    private static final String PREF = "homeprint";
    private static final String K_MODE = "mode";
    private static final String K_REMOTE = "remote_url";
    private static final String K_LOCAL = "local_url";
    private static final String K_URL_LEGACY = "server_url";
    private static final String K_KEY = "api_key";
    private static final String K_PRINTER = "printer";
    private static final String K_ADDR_REV = "addr_rev";
    /** 地址默认值修订号：v1.9 起两条地址都带宿主机端口 28090，老配置自动跟着换。 */
    private static final int ADDR_REV = 3;

    public static final String MODE_REMOTE = "remote";
    public static final String MODE_LOCAL = "local";

    /** 默认远程地址（公网域名 + 宿主机端口） */
    public static final String DEFAULT_REMOTE = "http://print.example.com:28090";
    /** 默认本地地址（飞牛域名 + 宿主机端口，在家直连 NAS） */
    public static final String DEFAULT_LOCAL = "http://nas.example.com:28090";
    /** 历史版本写过的默认值，仅用于迁移判断；用户自己改过的不动。 */
    private static final String[] LEGACY_REMOTE = {
            "http://print.example.com", ""
    };
    private static final String[] LEGACY_LOCAL = {
            "http://nas.example.com", "http://192.0.2.160:28090", ""
    };

    private final SharedPreferences pref;

    public Config(Context ctx) {
        pref = ctx.getApplicationContext().getSharedPreferences(PREF, Context.MODE_PRIVATE);
        migrateLegacyUrl();
        migrateAddressDefaults();
    }

    /** 老版本只存了单个 server_url：按是否内网地址归入本地/远程，只迁移一次。 */
    private void migrateLegacyUrl() {
        if (pref.contains(K_REMOTE) || pref.contains(K_LOCAL)) {
            return;
        }
        String legacy = normalize(pref.getString(K_URL_LEGACY, ""));
        String remote = DEFAULT_REMOTE;
        String local = DEFAULT_LOCAL;
        String mode = MODE_REMOTE;
        if (!legacy.isEmpty()) {
            if (isPrivateHost(legacy)) {
                local = legacy;
                mode = MODE_LOCAL;
            } else {
                remote = legacy;
                mode = MODE_REMOTE;
            }
        }
        pref.edit()
                .putString(K_REMOTE, remote)
                .putString(K_LOCAL, local)
                .putString(K_MODE, mode)
                .apply();
    }

    /** 老配置里的默认值统一升级为带端口的新默认值；用户自己填的地址不覆盖。 */
    private void migrateAddressDefaults() {
        if (pref.getInt(K_ADDR_REV, 0) >= ADDR_REV) {
            return;
        }
        String remote = normalize(pref.getString(K_REMOTE, ""));
        String local = normalize(pref.getString(K_LOCAL, ""));
        if (matchesAny(remote, LEGACY_REMOTE)) {
            pref.edit().putString(K_REMOTE, DEFAULT_REMOTE).apply();
        }
        if (matchesAny(local, LEGACY_LOCAL)) {
            pref.edit().putString(K_LOCAL, DEFAULT_LOCAL).apply();
        }
        pref.edit().putInt(K_ADDR_REV, ADDR_REV).apply();
    }

    private static boolean matchesAny(String value, String[] candidates) {
        for (String c : candidates) {
            if (c.equals(value)) {
                return true;
            }
        }
        return false;
    }

    public String getMode() {
        String m = pref.getString(K_MODE, MODE_REMOTE);
        return MODE_LOCAL.equals(m) ? MODE_LOCAL : MODE_REMOTE;
    }

    public void setMode(String mode) {
        pref.edit().putString(K_MODE, MODE_LOCAL.equals(mode) ? MODE_LOCAL : MODE_REMOTE).apply();
    }

    public String getRemoteUrl() {
        return normalize(pref.getString(K_REMOTE, DEFAULT_REMOTE));
    }

    public String getLocalUrl() {
        return normalize(pref.getString(K_LOCAL, DEFAULT_LOCAL));
    }

    /** 当前激活的地址；若该项为空则回退到另一项，避免切换后完全不可用。 */
    public String getUrl() {
        String active = MODE_LOCAL.equals(getMode()) ? getLocalUrl() : getRemoteUrl();
        if (!active.isEmpty()) {
            return active;
        }
        return MODE_LOCAL.equals(getMode()) ? getRemoteUrl() : getLocalUrl();
    }

    /** 另一套地址，用于失败时自动探测。 */
    public String getOtherUrl() {
        return MODE_LOCAL.equals(getMode()) ? getRemoteUrl() : getLocalUrl();
    }

    public String otherMode() {
        return MODE_LOCAL.equals(getMode()) ? MODE_REMOTE : MODE_LOCAL;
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

    public void save(String remoteUrl, String localUrl, String mode, String key, String printer) {
        pref.edit()
                .putString(K_REMOTE, normalize(remoteUrl))
                .putString(K_LOCAL, normalize(localUrl))
                .putString(K_MODE, MODE_LOCAL.equals(mode) ? MODE_LOCAL : MODE_REMOTE)
                .putString(K_KEY, key.trim())
                .putString(K_PRINTER, printer.trim())
                .apply();
    }

    /** 去掉首尾空白与结尾斜杠，避免拼出 //api/... */
    public static String normalize(String url) {
        if (url == null) {
            return "";
        }
        String u = url.trim();
        while (u.endsWith("/")) {
            u = u.substring(0, u.length() - 1);
        }
        return u;
    }

    /** 粗略判断是否内网地址：192.168/10./127./localhost/172.16-31。 */
    public static boolean isPrivateHost(String url) {
        String u = normalize(url).toLowerCase();
        int idx = u.indexOf("://");
        String host = idx >= 0 ? u.substring(idx + 3) : u;
        int slash = host.indexOf('/');
        if (slash >= 0) {
            host = host.substring(0, slash);
        }
        int colon = host.lastIndexOf(':');
        if (colon > 0) {
            host = host.substring(0, colon);
        }
        if (host.equals("localhost") || host.startsWith("127.")) {
            return true;
        }
        if (host.startsWith("192.168.") || host.startsWith("10.")) {
            return true;
        }
        if (host.startsWith("172.")) {
            String[] parts = host.split("\\.");
            if (parts.length > 1) {
                try {
                    int second = Integer.parseInt(parts[1]);
                    return second >= 16 && second <= 31;
                } catch (NumberFormatException ignored) {
                    return false;
                }
            }
        }
        return false;
    }
}
