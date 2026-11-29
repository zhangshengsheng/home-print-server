package com.zhangsheng.homeprint;

import android.app.Activity;
import android.app.AlertDialog;
import android.content.Intent;
import android.content.pm.PackageInfo;
import android.content.res.ColorStateList;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.view.View;
import android.widget.TextView;
import android.widget.Toast;

import org.json.JSONObject;

public class MainActivity extends Activity {
    private final Handler main = new Handler(Looper.getMainLooper());
    private ApiClient api;
    private TextView tvConnection, tvMode, tvUpdateDesc;
    private View dotConnection;
    private boolean updateChecked = false;

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        setContentView(R.layout.activity_main);
        api = new ApiClient(this);
        tvConnection = findViewById(R.id.tv_connection);
        tvMode = findViewById(R.id.tv_mode);
        tvUpdateDesc = findViewById(R.id.tv_update_desc);
        dotConnection = findViewById(R.id.dot_connection);

        findViewById(R.id.btn_print).setOnClickListener(v -> go(PrintActivity.class));
        findViewById(R.id.btn_jobs).setOnClickListener(v -> go(JobsActivity.class));
        findViewById(R.id.btn_device).setOnClickListener(v -> go(DeviceActivity.class));
        findViewById(R.id.btn_backups).setOnClickListener(v -> go(BackupsActivity.class));
        findViewById(R.id.btn_settings).setOnClickListener(v -> go(SettingsActivity.class));
        findViewById(R.id.btn_mode).setOnClickListener(v -> toggleMode());
        findViewById(R.id.btn_update).setOnClickListener(v -> checkUpdate(true));
        showLocalVersion();
    }

    /** 连接状态圆点：灰=未配置、橙=连接中、绿=已连接、红=失败。 */
    private void setDot(int colorRes) {
        if (dotConnection == null) {
            return;
        }
        dotConnection.setBackgroundTintList(ColorStateList.valueOf(getColor(colorRes)));
    }

    private void showLocalVersion() {
        if (tvUpdateDesc != null) {
            tvUpdateDesc.setText(getString(R.string.app_update_desc, localVersionName()));
        }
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

    private String modeLabel() {
        return getString(Config.MODE_LOCAL.equals(api.getConfig().getMode())
                ? R.string.mode_local : R.string.mode_remote);
    }

    private void bindMode() {
        if (tvMode != null) {
            tvMode.setText(Config.MODE_LOCAL.equals(api.getConfig().getMode())
                    ? R.string.mode_local : R.string.mode_remote);
        }
    }

    /** 顶部胶囊：在远程 / 本地之间切换并重连，不需要进设置改地址。 */
    private void toggleMode() {
        Config c = api.getConfig();
        c.setMode(c.otherMode());
        bindMode();
        Toast.makeText(this, getString(R.string.mode_switched, modeLabel()), Toast.LENGTH_SHORT).show();
        connect(false);
    }

    @Override
    protected void onResume() {
        super.onResume();
        bindMode();
        showLocalVersion();
        connect(true);
        if (!updateChecked) {
            updateChecked = true;
            checkUpdate(false);
        }
    }

    private String healthStatus() throws Exception {
        JSONObject o = new JSONObject(api.request("/health", "GET", null));
        return o.optString("status", "?");
    }

    /**
     * 连接检测。allowFallback=true 时，当前地址不通会自动试另一条
     * （例如在外面用远程、回家后远程反代失效，自动切到局域网地址）。
     */
    private void connect(final boolean allowFallback) {
        final Config c = api.getConfig();
        if (!c.isConfigured()) {
            tvConnection.setText("未配置 · 请先进入设置");
            setDot(R.color.text_faint);
            return;
        }
        final String mode = c.getMode();
        final String url = c.getUrl();
        tvConnection.setText("连接中：" + modeLabel() + " · " + url);
        setDot(R.color.warn);
        new Thread(() -> {
            try {
                final String status = healthStatus();
                main.post(() -> {
                    tvConnection.setText("已连接 · " + modeLabel() + " · " + url + " · " + status);
                    setDot(R.color.ok);
                });
            } catch (Exception e) {
                if (allowFallback && !c.getOtherUrl().isEmpty() && !c.getOtherUrl().equals(url)) {
                    c.setMode(c.otherMode());
                    try {
                        final String status2 = healthStatus();
                        final String otherUrl = c.getUrl();
                        final String label = modeLabel();
                        main.post(() -> {
                            bindMode();
                            tvConnection.setText("已切换到" + label + " · " + otherUrl + " · " + status2);
                            setDot(R.color.ok);
                            Toast.makeText(this, "原地址不可用，已自动切到" + label,
                                    Toast.LENGTH_SHORT).show();
                        });
                        return;
                    } catch (Exception ignored) {
                        c.setMode(mode);
                    }
                }
                main.post(() -> {
                    tvConnection.setText("连接失败（" + modeLabel() + "）：" + e.getMessage());
                    setDot(R.color.danger);
                });
            }
        }).start();
    }

    /**
     * 检查服务端内置 APK 的版本。manual=true 时无论结果都给反馈（主页「应用更新」）。
     */
    private void checkUpdate(final boolean manual) {
        if (!api.getConfig().isConfigured()) {
            if (manual) {
                showLocalVersion();
                Toast.makeText(this, "请先在设置中填写服务地址与密钥", Toast.LENGTH_SHORT).show();
            }
            return;
        }
        if (manual) {
            tvUpdateDesc.setText(getString(R.string.update_checking));
        }
        new Thread(() -> {
            try {
                final String localName = localVersionName();
                String r = api.request("/api/app/version?current=" + localVersionCode(), "GET", null);
                JSONObject o = new JSONObject(r);
                if (!o.optBoolean("update_available", false)) {
                    main.post(() -> {
                        showLocalVersion();
                        if (manual) {
                            Toast.makeText(this, getString(R.string.up_to_date, localName),
                                    Toast.LENGTH_SHORT).show();
                        }
                    });
                    return;
                }
                final String versionName = o.optString("version_name", "");
                final String changelog = o.optString("changelog", "");
                final StringBuilder msg = new StringBuilder("发现新版本 v")
                        .append(versionName).append("（当前 v").append(localName).append("）");
                if (!changelog.isEmpty()) {
                    msg.append("\n\n更新说明：\n").append(changelog);
                }
                main.post(() -> {
                    showLocalVersion();
                    new AlertDialog.Builder(MainActivity.this)
                            .setTitle("版本更新")
                            .setMessage(msg.toString())
                            .setPositiveButton("立即更新", (d, w) ->
                                    startActivity(new Intent(MainActivity.this, UpdateActivity.class)))
                            .setNegativeButton("稍后", null)
                            .show();
                });
            } catch (Exception e) {
                final String err = e.getMessage() == null ? e.toString() : e.getMessage();
                main.post(() -> {
                    showLocalVersion();
                    if (manual) {
                        Toast.makeText(this, getString(R.string.update_failed, err),
                                Toast.LENGTH_LONG).show();
                    }
                });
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
