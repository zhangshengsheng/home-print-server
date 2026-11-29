package com.zhangsheng.homeprint;

import android.app.Activity;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.widget.Button;
import android.widget.EditText;
import android.widget.TextView;
import android.widget.Toast;

import org.json.JSONObject;

public class SettingsActivity extends Activity {
    private final Handler main = new Handler(Looper.getMainLooper());
    private ApiClient api;
    private EditText etUrl, etKey, etPrinter;
    private TextView tvResult;

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        setContentView(R.layout.activity_settings);
        api = new ApiClient(this);
        etUrl = findViewById(R.id.et_url);
        etKey = findViewById(R.id.et_key);
        etPrinter = findViewById(R.id.et_printer);
        tvResult = findViewById(R.id.tv_result);

        Config c = api.getConfig();
        etUrl.setText(c.getUrl());
        etKey.setText(c.getKey());
        etPrinter.setText(c.getPrinter());

        findViewById(R.id.btn_save).setOnClickListener(v -> {
            String url = etUrl.getText().toString().trim();
            String key = etKey.getText().toString().trim();
            if (!url.startsWith("http://") && !url.startsWith("https://")) {
                Toast.makeText(this, "地址需以 http:// 或 https:// 开头", Toast.LENGTH_SHORT).show();
                return;
            }
            if (key.isEmpty()) {
                Toast.makeText(this, "请输入 API 密钥", Toast.LENGTH_SHORT).show();
                return;
            }
            api.getConfig().save(url, key, etPrinter.getText().toString());
            Toast.makeText(this, "已保存", Toast.LENGTH_SHORT).show();
        });

        findViewById(R.id.btn_test).setOnClickListener(v -> {
            String url = etUrl.getText().toString().trim();
            String key = etKey.getText().toString().trim();
            if (!url.startsWith("http://") && !url.startsWith("https://")) {
                Toast.makeText(this, "请先填写正确地址", Toast.LENGTH_SHORT).show();
                return;
            }
            // 临时保存以便 request 使用新值
            api.getConfig().save(url, key, etPrinter.getText().toString());
            tvResult.setText("正在测试…");
            new Thread(() -> {
                try {
                    String r = api.request("/health", "GET", null);
                    JSONObject o = new JSONObject(r);
                    main.post(() -> tvResult.setText("连接成功：" + o.toString()));
                } catch (Exception e) {
                    main.post(() -> tvResult.setText("连接失败：" + e.getMessage()));
                }
            }).start();
        });
    }

    @Override
    protected void onDestroy() {
        api.shutdown();
        super.onDestroy();
    }
}
