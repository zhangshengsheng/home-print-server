package com.zhangsheng.homeprint;

import android.app.Activity;
import android.app.AlertDialog;
import android.content.Intent;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.provider.Settings;
import android.widget.Button;
import android.widget.ProgressBar;
import android.widget.TextView;

import org.json.JSONObject;

import java.io.File;
import java.io.FileInputStream;
import java.security.MessageDigest;

/** 下载服务端内置的最新版 APK，校验完整性后调起系统安装器。 */
public class UpdateActivity extends Activity {
    private final Handler main = new Handler(Looper.getMainLooper());
    private ApiClient api;
    private TextView tvStatus;
    private ProgressBar progress;
    private Button btnInstall;
    private File apkFile;

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        setContentView(R.layout.activity_update);
        api = new ApiClient(this);
        tvStatus = findViewById(R.id.tv_update_status);
        progress = findViewById(R.id.pb_update);
        btnInstall = findViewById(R.id.btn_install);
        btnInstall.setEnabled(false);
        btnInstall.setOnClickListener(v -> install());
        findViewById(R.id.btn_update_back).setOnClickListener(v -> finish());
        download();
    }

    private void download() {
        tvStatus.setTextColor(getResources().getColor(R.color.text));
        tvStatus.setText("正在获取版本信息…");
        new Thread(() -> {
            try {
                JSONObject info = new JSONObject(api.request("/api/app/version", "GET", null));
                if (!info.optBoolean("available", false)) {
                    throw new IllegalStateException("服务端未内置 APK");
                }
                final String versionName = info.optString("version_name", "");
                final String sha = info.optString("sha256", "");
                final String url = info.optString("download_url", "/api/app/download");
                main.post(() -> tvStatus.setText("正在下载 v" + versionName + "…"));

                File dir = new File(getExternalFilesDir("apk"), "update");
                if (!dir.exists() && !dir.mkdirs()) {
                    throw new IllegalStateException("无法创建下载目录");
                }
                apkFile = new File(dir, ApkFileProvider.APK_NAME);
                api.downloadToFile(url, apkFile, (percent, done, total) ->
                        main.post(() -> {
                            progress.setProgress(percent);
                            tvStatus.setText("下载中 " + percent + "%（" + (done / 1024)
                                    + " / " + (total / 1024) + " KB）");
                        }));

                if (sha != null && sha.length() >= 64
                        && !sha.equalsIgnoreCase(sha256(apkFile))) {
                    throw new IllegalStateException("APK 校验失败，请重试");
                }
                main.post(() -> {
                    progress.setProgress(100);
                    tvStatus.setTextColor(getResources().getColor(R.color.ok));
                    tvStatus.setText("下载完成 v" + versionName + "（"
                            + (apkFile.length() / 1024) + " KB），校验通过，点击安装");
                    btnInstall.setEnabled(true);
                });
            } catch (Exception e) {
                final String msg = e.getMessage() == null ? e.toString() : e.getMessage();
                main.post(() -> {
                    tvStatus.setTextColor(getResources().getColor(R.color.danger));
                    tvStatus.setText("更新失败：" + msg);
                    progress.setProgress(0);
                });
            }
        }).start();
    }

    private void install() {
        if (apkFile == null || !apkFile.isFile()) {
            return;
        }
        if (Build.VERSION.SDK_INT >= 26 && !getPackageManager().canRequestPackageInstalls()) {
            new AlertDialog.Builder(this)
                    .setTitle("需要安装权限")
                    .setMessage("请在系统设置中允许「家庭打印」安装未知应用，返回后点击安装。")
                    .setPositiveButton("去设置", (d, w) -> {
                        try {
                            Intent i = new Intent(Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES,
                                    Uri.parse("package:" + getPackageName()));
                            startActivity(i);
                        } catch (Exception e) {
                            startActivity(new Intent(Settings.ACTION_SECURITY_SETTINGS));
                        }
                    })
                    .setNegativeButton("取消", null)
                    .show();
            return;
        }
        try {
            Uri uri = Uri.parse("content://" + ApkFileProvider.AUTHORITY + "/apk/"
                    + ApkFileProvider.APK_NAME);
            Intent intent = new Intent(Intent.ACTION_VIEW);
            intent.setDataAndType(uri, "application/vnd.android.package-archive");
            intent.addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION);
            intent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
            startActivity(intent);
        } catch (Exception e) {
            tvStatus.setText("无法调起安装：" + e.getMessage());
        }
    }

    private static String sha256(File file) throws Exception {
        MessageDigest digest = MessageDigest.getInstance("SHA-256");
        try (FileInputStream fis = new FileInputStream(file)) {
            byte[] buf = new byte[8192];
            int n;
            while ((n = fis.read(buf)) != -1) {
                digest.update(buf, 0, n);
            }
        }
        StringBuilder sb = new StringBuilder();
        for (byte b : digest.digest()) {
            sb.append(String.format("%02x", b & 0xff));
        }
        return sb.toString();
    }

    @Override
    protected void onDestroy() {
        api.shutdown();
        super.onDestroy();
    }
}
