package com.zhangsheng.homeprint;

import android.app.Activity;
import android.app.AlertDialog;
import android.content.Intent;
import android.content.res.ColorStateList;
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
    private View dotConnection;
    private boolean updateChecked = false;

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        setContentView(R.layout.activity_main);
        api = new ApiClient(this);
        tvConnection = findViewById(R.id.tv_connection);
        dotConnection = findViewById(R.id.dot_connection);

        findViewById(R.id.btn_print).setOnClickListener(v -> go(PrintActivity.class));
        findViewById(R.id.btn_jobs).setOnClickListener(v -> go(JobsActivity.class));
        findViewById(R.id.btn_device).setOnClickListener(v -> go(DeviceActivity.class));
        findViewById(R.id.btn_backups).setOnClickListener(v -> go(BackupsActivity.class));
        findViewById(R.id.btn_settings).setOnClickListener(v -> go(SettingsActivity.class));
    }

    /** 连接状态圆点：灰=未配置、橙=连接中、绿=已连接、红=失败。 */
    private void setDot(int colorRes) {
        if (dotConnection == null) {
            return;
        }
        dotConnection.setBackgroundTintList(ColorStateList.valueOf(getColor(colorRes)));
    }

    @Override
    protected void onResume() {
        super.onResume();
        Config c = api.getConfig();
        if (!c.isConfigured()) {
            tvConnection.setText("未配置 · 请先进入设置");
            setDot(R.color.text_faint);
            return;
        }
        tvConnection.setText("连接中：" + c.getUrl());
        setDot(R.color.warn);
        new Thread(() -> {
            try {
                String r = api.request("/health", "GET", null);
                JSONObject o = new JSONObject(r);
                String status = o.optString("status", "?");
                main.post(() -> {
                    tvConnection.setText("已连接 · " + c.getUrl() + " · " + status);
                    setDot(R.color.ok);
                });
            } catch (Exception e) {
                main.post(() -> {
                    tvConnection.setText("连接失败：" + e.getMessage());
                    setDot(R.color.danger);
                });
            }
        }).start();
        if (!updateChecked) {
            updateChecked = true;
            checkUpdate();
        }
    }

    /** 每次冷启动检查一次服务端内置 APK 的版本，发现更新则提示。 */
    private void checkUpdate() {
        new Thread(() -> {
            try {
                int local = getPackageManager().getPackageInfo(getPackageName(), 0).versionCode;
                String r = api.request("/api/app/version?current=" + local, "GET", null);
                JSONObject o = new JSONObject(r);
                if (!o.optBoolean("update_available", false)) {
                    return;
                }
                final String versionName = o.optString("version_name", "");
                final String changelog = o.optString("changelog", "");
                final StringBuilder msg = new StringBuilder("发现新版本 v").append(versionName);
                if (!changelog.isEmpty()) {
                    msg.append("\n\n更新说明：\n").append(changelog);
                }
                main.post(() -> new AlertDialog.Builder(MainActivity.this)
                        .setTitle("版本更新")
                        .setMessage(msg.toString())
                        .setPositiveButton("立即更新", (d, w) ->
                                startActivity(new Intent(MainActivity.this, UpdateActivity.class)))
                        .setNegativeButton("稍后", null)
                        .show());
            } catch (Exception ignored) {
                // 检查更新失败不影响正常使用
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
