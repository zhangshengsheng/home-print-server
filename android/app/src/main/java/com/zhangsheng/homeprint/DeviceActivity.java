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
        fetch("/api/device/status", R.id.tv_status, null);
        fetch("/api/usage?days=30", R.id.tv_usage, null);
        fetch("/api/queue", R.id.tv_queue, "queue");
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
