package com.zhangsheng.homeprint;

import android.app.Activity;
import android.content.Intent;
import android.content.pm.PackageInfo;
import android.graphics.Typeface;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.text.SpannableStringBuilder;
import android.text.Spanned;
import android.text.style.ForegroundColorSpan;
import android.text.style.StyleSpan;
import android.widget.TextView;
import android.widget.Toast;

import org.json.JSONArray;
import org.json.JSONObject;

/** 设备 Tab：打印机状态、墨水监控、用量统计 + 备份/设置/更新入口。 */
public class DeviceActivity extends Activity {
    private final Handler main = new Handler(Looper.getMainLooper());
    private ApiClient api;
    private TextView tvUpdateDesc;
    private boolean updateChecked = false;
    private Runnable refreshTask;

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        setContentView(R.layout.activity_device);
        api = new ApiClient(this);
        tvUpdateDesc = findViewById(R.id.tv_update_desc);
        findViewById(R.id.btn_refresh).setOnClickListener(v -> refresh());
        findViewById(R.id.btn_backups).setOnClickListener(v ->
                startActivity(new Intent(this, BackupsActivity.class)));
        findViewById(R.id.btn_settings).setOnClickListener(v ->
                startActivity(new Intent(this, SettingsActivity.class)));
        findViewById(R.id.btn_update).setOnClickListener(v -> {
            showLocalVersion();
            startActivity(new Intent(this, UpdateActivity.class));
        });
        BottomBar.attach(this, R.id.bottom_nav_host, BottomBar.TAB_DEVICE);
        showLocalVersion();
        refresh();
    }

    @Override
    protected void onResume() {
        super.onResume();
        refresh();
        if (!updateChecked) {
            updateChecked = true;
            silentUpdateCheck();
        }
        // 设备页可见期间每 20 秒自动刷新状态
        if (refreshTask == null) {
            refreshTask = this::refresh;
        }
        main.postDelayed(refreshTask, 20000);
    }

    @Override
    protected void onPause() {
        main.removeCallbacks(refreshTask);
        super.onPause();
    }

    private String localVersionName() {
        try {
            PackageInfo pi = getPackageManager().getPackageInfo(getPackageName(), 0);
            return pi.versionName == null ? "?" : pi.versionName;
        } catch (Exception e) {
            return "?";
        }
    }

    private int localVersionCode() {
        try {
            return getPackageManager().getPackageInfo(getPackageName(), 0).versionCode;
        } catch (Exception e) {
            return 0;
        }
    }

    private void showLocalVersion() {
        if (tvUpdateDesc != null) {
            tvUpdateDesc.setText(getString(R.string.app_update_desc, localVersionName()));
        }
    }

    /** 静默检查服务端内置 APK 是否有新版本，有则更新入口行文字提示。 */
    private void silentUpdateCheck() {
        if (!api.getConfig().isConfigured()) {
            return;
        }
        new Thread(() -> {
            try {
                String r = api.request("/api/app/version?current=" + localVersionCode(), "GET", null);
                JSONObject o = new JSONObject(r);
                if (o.optBoolean("update_available", false)) {
                    final String v = o.optString("version_name", "");
                    main.post(() -> {
                        if (tvUpdateDesc != null) {
                            tvUpdateDesc.setText("发现新版本 v" + v + "，点击更新");
                            tvUpdateDesc.setTextColor(getColor(R.color.warn));
                        }
                        Toast.makeText(this, "发现新版本 v" + v + "，可在设备页更新",
                                Toast.LENGTH_LONG).show();
                    });
                }
            } catch (Exception ignored) {
                // 静默检查失败不打扰用户
            }
        }).start();
    }

    private void refresh() {
        fetch("/api/printers", R.id.tv_printers, "printers");
        loadDeviceStatus();
        loadInkMonitor();
        loadInkTrend();
        fetch("/api/usage?days=30", R.id.tv_usage, null);
        fetch("/api/queue", R.id.tv_queue, "queue");
    }

    /** 墨水监控状态：采样、阈值、告警。 */
    private void loadInkMonitor() {
        new Thread(() -> {
            try {
                JSONObject o = new JSONObject(api.request("/api/monitor/status", "GET", null));
                StringBuilder sb = new StringBuilder();
                sb.append("监控：").append(o.optBoolean("enabled", false) ? "已开启" : "已关闭");
                if (!o.isNull("interval_minutes")) sb.append(" · 每 ").append(o.optInt("interval_minutes")).append(" 分钟采样");
                JSONObject th = o.optJSONObject("thresholds");
                int low = th == null ? -1 : th.optInt("low", -1);
                int crit = th == null ? -1 : th.optInt("critical", -1);
                if (low >= 0) sb.append("\n低墨阈值 ").append(low).append("% · 临界 ").append(crit).append("%");
                int samples = o.optInt("samples", 0);
                sb.append("\n已采样 ").append(samples).append(" 次");
                JSONArray alerts = o.optJSONArray("alerts");
                if (alerts != null && alerts.length() > 0) {
                    sb.append("\n最近告警 ").append(alerts.length()).append(" 条：");
                    for (int i = 0; i < Math.min(3, alerts.length()); i++) {
                        JSONObject a = alerts.optJSONObject(i);
                        sb.append("\n  • ").append(a.optString("message", a.optString("level", " alert")));
                    }
                } else {
                    sb.append("\n暂无告警");
                }
                final String text = sb.toString();
                main.post(() -> ((TextView) findViewById(R.id.tv_monitor)).setText(text));
            } catch (Exception e) {
                main.post(() -> ((TextView) findViewById(R.id.tv_monitor)).setText("获取失败：" + e.getMessage()));
            }
        }).start();
    }

    /** 墨水趋势：把采样序列渲染成紧凑文本折线（近 7 天，每色取末 12 点）。 */
    private void loadInkTrend() {
        new Thread(() -> {
            try {
                JSONObject o = new JSONObject(api.request("/api/ink/history?hours=168", "GET", null));
                JSONObject series = o.optJSONObject("series");
                StringBuilder sb = new StringBuilder();
                if (series != null) {
                    String[] colors = {"C", "M", "Y", "K"};
                    String[] names = {"青", "品", "黄", "黑"};
                    for (int c = 0; c < colors.length; c++) {
                        JSONArray pts = series.optJSONArray(colors[c]);
                        if (pts == null || pts.length() == 0) {
                            sb.append(names[c]).append(" 无数据\n");
                            continue;
                        }
                        int from = Math.max(0, pts.length() - 12);
                        sb.append(names[c]).append(" ");
                        for (int i = from; i < pts.length(); i++) {
                            int p = pts.optJSONObject(i).optInt("percent", -1);
                            sb.append(p >= 0 ? bar(p) : "?");
                        }
                        int last = pts.optJSONObject(pts.length() - 1).optInt("percent", -1);
                        sb.append("  ").append(last >= 0 ? last + "%" : "?").append('\n');
                    }
                }
                if (sb.length() == 0) sb.append("暂无墨水历史采样（监控开启后按间隔记录）");
                final String text = sb.toString();
                main.post(() -> ((TextView) findViewById(R.id.tv_ink_trend)).setText(text));
            } catch (Exception e) {
                main.post(() -> ((TextView) findViewById(R.id.tv_ink_trend)).setText("获取失败：" + e.getMessage()));
            }
        }).start();
    }

    /** 用 5 格块表示百分比档位，纯文本无需图表库。 */
    private String bar(int percent) {
        int filled = Math.max(0, Math.min(5, (percent + 9) / 20));
        StringBuilder b = new StringBuilder();
        for (int i = 0; i < filled; i++) b.append('█');
        for (int i = filled; i < 5; i++) b.append('░');
        return b.toString();
    }

    /** 设备状态：结构化展示墨量、固件、累计页数，而不是原始 JSON。 */
    private void loadDeviceStatus() {
        new Thread(() -> {
            try {
                JSONObject d = new JSONObject(api.request("/api/device/status", "GET", null));
                String text = formatDevice(d);
                CharSequence meta = renderMeta(d);
                main.post(() -> {
                    ((TextView) findViewById(R.id.tv_meta)).setText(meta);
                    ((TextView) findViewById(R.id.tv_status)).setText(text);
                });
            } catch (Exception e) {
                main.post(() -> ((TextView) findViewById(R.id.tv_status))
                        .setText("获取失败：" + e.getMessage()));
            }
        }).start();
    }

    /** 型号 / 固件 / SN / 累计页数 / 卡纸：分段上色，重点信息一眼可辨。 */
    private CharSequence renderMeta(JSONObject d) {
        JSONObject dev = d.optJSONObject("device");
        JSONObject usage = d.optJSONObject("usage");
        SpannableStringBuilder sb = new SpannableStringBuilder();
        if (dev != null) {
            addMeta(sb, dev.optString("model", ""), 0xFF152033, true);
            String fw = dev.optString("firmware", "");
            if (!fw.isEmpty()) addMeta(sb, "固件 " + fw, 0xFF2563EB, false);
            String sn = dev.optString("serial", "");
            if (!sn.isEmpty()) addMeta(sb, "SN " + sn, 0xFF0F9F6E, false);
        }
        int total = usage == null ? -1 : usage.optInt("total_pages", -1);
        if (total >= 0) addMeta(sb, "累计 " + total + " 页", 0xFF7C3AED, true);
        int jam = usage == null ? 0 : usage.optInt("jam_events", 0);
        if (jam > 0) addMeta(sb, "卡纸 " + jam + " 次", 0xFFB45309, true);
        return sb;
    }

    private void addMeta(SpannableStringBuilder sb, String text, int color, boolean bold) {
        if (text == null || text.trim().isEmpty()) return;
        if (sb.length() > 0) {
            int dotStart = sb.length();
            sb.append(" · ");
            sb.setSpan(new ForegroundColorSpan(0xFFCBD5E1), dotStart, sb.length(),
                    Spanned.SPAN_EXCLUSIVE_EXCLUSIVE);
        }
        int start = sb.length();
        sb.append(text);
        sb.setSpan(new ForegroundColorSpan(color), start, sb.length(), Spanned.SPAN_EXCLUSIVE_EXCLUSIVE);
        if (bold) {
            sb.setSpan(new StyleSpan(Typeface.BOLD), start, sb.length(), Spanned.SPAN_EXCLUSIVE_EXCLUSIVE);
        }
    }

    private String formatDevice(JSONObject d) {
        StringBuilder sb = new StringBuilder();
        boolean online = d.optBoolean("online", false);
        String stateLabel = d.optString("state_label", d.optString("state", "未知"));
        sb.append(online ? "● 在线" : "○ 不可达").append(" · ").append(stateLabel).append('\n');

        JSONObject ink = d.optJSONObject("ink");
        JSONArray items = ink == null ? null : ink.optJSONArray("items");
        if (items != null && items.length() > 0) {
            sb.append("墨量：");
            for (int i = 0; i < items.length(); i++) {
                JSONObject it = items.optJSONObject(i);
                if (i > 0) sb.append(" · ");
                String label = it.optString("label", "");
                sb.append("K".equals(label) ? "黑色" : ("CMY".equals(label) ? "彩色" : label));
                if (!it.isNull("percent")) {
                    int p = it.optInt("percent", -1);
                    sb.append(p >= 0 ? " " + p + "%" : " 未知");
                } else {
                    sb.append(" 未知");
                }
            }
            sb.append('\n');
            if (ink.optBoolean("coarse", false)) {
                sb.append("（墨仓机型为档位读数，满箱时长期显示 100%）\n");
            }
        } else {
            sb.append("墨量：设备未上报\n");
        }

        JSONObject dev = d.optJSONObject("device");
        if (dev != null && dev.optBoolean("available", false)) {
            if ("Installed".equals(dev.optString("duplex_unit", ""))) {
                sb.append("双面单元：已安装\n");
            }
        }

        JSONObject usage = d.optJSONObject("usage");
        if (usage != null && usage.optBoolean("available", false)) {
            int total = usage.optInt("total_pages", -1);
            if (total >= 0) {
                sb.append("累计打印：").append(total).append(" 页（黑白 ")
                        .append(usage.optInt("monochrome_pages", 0)).append(" / 彩色 ")
                        .append(usage.optInt("color_pages", 0)).append("）\n");
            }
            int jam = usage.optInt("jam_events", 0);
            if (jam > 0) sb.append("卡纸记录：").append(jam).append(" 次\n");
        }

        if (!d.isNull("queued_jobs")) {
            sb.append("队列：").append(d.optInt("queued_jobs", 0)).append(" 个任务\n");
        }
        if (!d.isNull("accepting_jobs")) {
            sb.append("接受新任务：").append(d.optBoolean("accepting_jobs", false) ? "是" : "否").append('\n');
        }
        return sb.toString().trim();
    }

    private void appendLine(StringBuilder sb, String key, String value) {
        if (value != null && !value.isEmpty() && !"null".equals(value)) {
            sb.append(key).append("：").append(value).append('\n');
        }
    }

    private void fetch(String path, final int viewId, final String arrayKey) {
        new Thread(() -> {
            try {
                JSONObject o = new JSONObject(api.request(path, "GET", null));
                main.post(() -> {
                    TextView tv = findViewById(viewId);
                    tv.setText(pretty(o, arrayKey));
                });
            } catch (Exception e) {
                main.post(() -> {
                    TextView tv = findViewById(viewId);
                    tv.setText("获取失败：" + e.getMessage());
                });
            }
        }).start();
    }

    private String pretty(JSONObject o, String arrayKey) {
        StringBuilder sb = new StringBuilder();
        JSONArray arr = arrayKey == null ? null : o.optJSONArray(arrayKey);
        if (arr != null) {
            for (int i = 0; i < arr.length(); i++) {
                sb.append("• ").append(arr.optJSONObject(i).toString()).append('\n');
            }
            return sb.toString();
        }
        java.util.Iterator<String> keys = o.keys();
        while (keys.hasNext()) {
            String k = keys.next();
            Object v = o.opt(k);
            if (v instanceof JSONObject) {
                sb.append(k).append(":\n");
                java.util.Iterator<String> k2 = ((JSONObject) v).keys();
                while (k2.hasNext()) {
                    String kk = k2.next();
                    sb.append("  ").append(kk).append(": ")
                            .append(((JSONObject) v).opt(kk)).append('\n');
                }
            } else if (v instanceof JSONArray) {
                sb.append(k).append(": ").append(((JSONArray) v).length()).append(" 项\n");
            } else {
                sb.append(k).append(": ").append(v).append('\n');
            }
        }
        return sb.toString();
    }

    @Override
    protected void onDestroy() {
        api.shutdown();
        super.onDestroy();
    }
}
