package com.zhangsheng.homeprint;

import android.app.Activity;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.widget.TextView;

import org.json.JSONArray;
import org.json.JSONObject;

public class DeviceActivity extends Activity {
    private final Handler main = new Handler(Looper.getMainLooper());
    private ApiClient api;

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        setContentView(R.layout.activity_device);
        api = new ApiClient(this);
        findViewById(R.id.btn_refresh).setOnClickListener(v -> refresh());
        refresh();
    }

    private void refresh() {
        fetch("/api/printers", R.id.tv_printers, "printers");
        loadDeviceStatus();
        fetch("/api/usage?days=30", R.id.tv_usage, null);
        fetch("/api/queue", R.id.tv_queue, "queue");
    }

    /** 设备状态：结构化展示墨量、固件、累计页数，而不是原始 JSON。 */
    private void loadDeviceStatus() {
        new Thread(() -> {
            try {
                JSONObject d = new JSONObject(api.request("/api/device/status", "GET", null));
                String text = formatDevice(d);
                main.post(() -> ((TextView) findViewById(R.id.tv_status)).setText(text));
            } catch (Exception e) {
                main.post(() -> ((TextView) findViewById(R.id.tv_status))
                        .setText("获取失败：" + e.getMessage()));
            }
        }).start();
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
        } else {
            sb.append("墨量：设备未上报\n");
        }

        JSONObject dev = d.optJSONObject("device");
        if (dev != null && dev.optBoolean("available", false)) {
            appendLine(sb, "型号", dev.optString("model", ""));
            appendLine(sb, "固件", dev.optString("firmware", ""));
            appendLine(sb, "序列号", dev.optString("serial", ""));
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
