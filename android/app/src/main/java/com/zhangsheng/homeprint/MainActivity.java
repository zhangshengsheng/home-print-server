package com.zhangsheng.homeprint;

import android.app.Activity;
import android.content.Intent;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.view.View;
import android.widget.Button;
import android.widget.TextView;
import android.widget.Toast;

import org.json.JSONObject;

public class MainActivity extends Activity {
    private final Handler main = new Handler(Looper.getMainLooper());
    private ApiClient api;
    private TextView tvConnection;

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        setContentView(R.layout.activity_main);
        api = new ApiClient(this);
        tvConnection = findViewById(R.id.tv_connection);

        findViewById(R.id.btn_print).setOnClickListener(v -> go(PrintActivity.class));
        findViewById(R.id.btn_jobs).setOnClickListener(v -> go(JobsActivity.class));
        findViewById(R.id.btn_device).setOnClickListener(v -> go(DeviceActivity.class));
        findViewById(R.id.btn_settings).setOnClickListener(v -> go(SettingsActivity.class));
    }

    @Override
    protected void onResume() {
        super.onResume();
        Config c = api.getConfig();
        if (!c.isConfigured()) {
            tvConnection.setText("未配置 · 请先进入设置");
            return;
        }
        tvConnection.setText("连接中：" + c.getUrl());
        new Thread(() -> {
            try {
                String r = api.request("/health", "GET", null);
                JSONObject o = new JSONObject(r);
                String status = o.optString("status", "?");
                main.post(() -> tvConnection.setText("已连接 · " + c.getUrl() + " · " + status));
            } catch (Exception e) {
                main.post(() -> tvConnection.setText("连接失败：" + e.getMessage()));
            }
        }).start();
    }

    @Override
    protected void onDestroy() {
        api.shutdown();
        super.onDestroy();
    }

    private void go(Class<? extends Activity> cls) {
        startActivity(new Intent(this, cls));
    }
}
