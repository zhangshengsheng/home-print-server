package com.zhangsheng.homeprint;

import android.app.Activity;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.widget.EditText;
import android.widget.Spinner;
import android.widget.TextView;
import android.widget.Toast;

import org.json.JSONObject;

/**
 * 设置页：连接信息（本机保存）+ 打印默认值与备份策略（保存到服务端，Web/App/API 共用）。
 */
public class SettingsActivity extends Activity {
    private final Handler main = new Handler(Looper.getMainLooper());
    private ApiClient api;
    private EditText etUrl, etKey, etPrinter, etCopies, etKeep;
    private EditText etWebhookUrl, etWebhookSecret;
    private Spinner spColor, spDuplex, spPaper, spWebhookType;
    private TextView tvResult;

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        setContentView(R.layout.activity_settings);
        api = new ApiClient(this);
        etUrl = findViewById(R.id.et_url);
        etKey = findViewById(R.id.et_key);
        etPrinter = findViewById(R.id.et_printer);
        etCopies = findViewById(R.id.et_copies);
        etKeep = findViewById(R.id.et_keep);
        spColor = findViewById(R.id.sp_set_color);
        spDuplex = findViewById(R.id.sp_set_duplex);
        spPaper = findViewById(R.id.sp_set_paper);
        spWebhookType = findViewById(R.id.sp_webhook_type);
        etWebhookUrl = findViewById(R.id.et_webhook_url);
        etWebhookSecret = findViewById(R.id.et_webhook_secret);
        tvResult = findViewById(R.id.tv_result);

        Config c = api.getConfig();
        etUrl.setText(c.getUrl());
        etKey.setText(c.getKey());
        etPrinter.setText(c.getPrinter());
        etCopies.setText("1");
        etKeep.setText("365");

        findViewById(R.id.btn_save).setOnClickListener(v -> saveAll());
        findViewById(R.id.btn_test).setOnClickListener(v -> testConnection());
        findViewById(R.id.btn_test_notify).setOnClickListener(v -> testNotify());
        loadServerSettings();
    }

    /** 读取服务端设置，回填打印默认值；失败不阻断本地连接配置。 */
    private void loadServerSettings() {
        if (!api.getConfig().isConfigured()) return;
        new Thread(() -> {
            try {
                JSONObject root = new JSONObject(api.request("/api/settings", "GET", null));
                JSONObject settings = root.optJSONObject("settings");
                if (settings == null) return;
                JSONObject print = settings.optJSONObject("print");
                JSONObject files = settings.optJSONObject("files");
                JSONObject notify = settings.optJSONObject("notify");
                final int copies = print == null ? 1 : print.optInt("copies", 1);
                final String color = print == null ? "color" : print.optString("color_mode", "color");
                final String duplex = print == null ? "none" : print.optString("duplex", "none");
                final String paper = print == null ? "A4" : print.optString("media_size", "A4");
                final int keep = files == null ? 365 : files.optInt("keep_days", 365);
                final String whType = notify == null ? "generic" : notify.optString("webhook_type", "generic");
                final String whUrlHint = (notify != null && notify.optBoolean("webhook_url_set", false))
                        ? "已配置（" + notify.optString("webhook_url_masked", "") + "），留空不修改" : "";
                final String whSecretHint = (notify != null && notify.optBoolean("webhook_secret_set", false))
                        ? "已配置（" + notify.optString("webhook_secret_masked", "") + "），留空不修改" : "";
                main.post(() -> {
                    etCopies.setText(String.valueOf(copies));
                    etKeep.setText(String.valueOf(keep));
                    selectByValue(spColor, R.array.color_values, color);
                    selectByValue(spDuplex, R.array.duplex_values, duplex);
                    selectByValue(spPaper, R.array.paper_values, paper);
                    selectByValue(spWebhookType, R.array.webhook_type_values, whType);
                    etWebhookUrl.setHint(whUrlHint.isEmpty() ? getString(R.string.webhook_url_hint) : whUrlHint);
                    etWebhookSecret.setHint(whSecretHint.isEmpty() ? getString(R.string.webhook_secret_hint) : whSecretHint);
                    tvResult.setText("已读取服务端设置");
                });
            } catch (Exception e) {
                main.post(() -> tvResult.setText("服务端设置读取失败（可先保存连接信息）：" + e.getMessage()));
            }
        }).start();
    }

    private void saveAll() {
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
        int copies;
        int keep;
        try {
            copies = Integer.parseInt(etCopies.getText().toString().trim());
            keep = Integer.parseInt(etKeep.getText().toString().trim());
        } catch (NumberFormatException e) {
            Toast.makeText(this, "份数与保留天数必须是数字", Toast.LENGTH_SHORT).show();
            return;
        }
        if (copies < 1 || copies > 50) {
            Toast.makeText(this, "份数需在 1–50 之间", Toast.LENGTH_SHORT).show();
            return;
        }
        if (keep < 1 || keep > 3650) {
            Toast.makeText(this, "保留天数需在 1–3650 之间", Toast.LENGTH_SHORT).show();
            return;
        }
        api.getConfig().save(url, key, etPrinter.getText().toString());
        Toast.makeText(this, "连接信息已保存", Toast.LENGTH_SHORT).show();

        final int fCopies = copies;
        final int fKeep = keep;
        final String color = valueOf(spColor, R.array.color_values, "color");
        final String duplex = valueOf(spDuplex, R.array.duplex_values, "none");
        final String paper = valueOf(spPaper, R.array.paper_values, "A4");
        tvResult.setText("正在保存默认值到服务端…");
        new Thread(() -> {
            try {
                JSONObject print = new JSONObject()
                        .put("copies", fCopies)
                        .put("color_mode", color)
                        .put("duplex", duplex)
                        .put("media_size", paper);
                JSONObject files = new JSONObject().put("keep_days", fKeep);
                JSONObject notify = new JSONObject().put(
                        "webhook_type", valueOf(spWebhookType, R.array.webhook_type_values, "generic"));
                String whUrl = etWebhookUrl.getText().toString().trim();
                String whSecret = etWebhookSecret.getText().toString().trim();
                if (!whUrl.isEmpty()) notify.put("webhook_url", whUrl);
                if (!whSecret.isEmpty()) notify.put("webhook_secret", whSecret);
                JSONObject body = new JSONObject().put("print", print).put("files", files).put("notify", notify);
                api.request("/api/settings", "POST", body);
                main.post(() -> {
                    etWebhookUrl.setText("");
                    etWebhookSecret.setText("");
                    tvResult.setText("已保存：默认 " + fCopies + " 份 / " + color + " / "
                            + paper + " / " + duplex + "，备份保留 " + fKeep + " 天；通知渠道已更新");
                });
            } catch (Exception e) {
                main.post(() -> tvResult.setText("服务端保存失败：" + e.getMessage()));
            }
        }).start();
    }

    /** 发送测试通知：若本页填了新的地址/密钥，先保存再测试。 */
    private void testNotify() {
        if (!api.getConfig().isConfigured()) {
            Toast.makeText(this, "请先保存连接信息", Toast.LENGTH_SHORT).show();
            return;
        }
        tvResult.setText("正在发送测试通知…");
        new Thread(() -> {
            try {
                String whUrl = etWebhookUrl.getText().toString().trim();
                String whSecret = etWebhookSecret.getText().toString().trim();
                if (!whUrl.isEmpty() || !whSecret.isEmpty()) {
                    JSONObject notify = new JSONObject().put(
                            "webhook_type", valueOf(spWebhookType, R.array.webhook_type_values, "generic"));
                    if (!whUrl.isEmpty()) notify.put("webhook_url", whUrl);
                    if (!whSecret.isEmpty()) notify.put("webhook_secret", whSecret);
                    api.request("/api/settings", "POST", new JSONObject().put("notify", notify));
                    main.post(() -> { etWebhookUrl.setText(""); etWebhookSecret.setText(""); });
                }
                JSONObject res = new JSONObject(api.request("/api/notify/test", "POST", null));
                boolean ok = res.optBoolean("delivered", false)
                        || (res.optJSONObject("webhook") != null && res.optJSONObject("webhook").optBoolean("ok", false));
                final boolean fOk = ok;
                main.post(() -> tvResult.setText(fOk ? "测试通知已发送成功" : "测试返回：" + res.toString()));
            } catch (Exception e) {
                main.post(() -> tvResult.setText("测试失败：" + e.getMessage()));
            }
        }).start();
    }

    private void testConnection() {
        String url = etUrl.getText().toString().trim();
        String key = etKey.getText().toString().trim();
        if (!url.startsWith("http://") && !url.startsWith("https://")) {
            Toast.makeText(this, "请先填写正确地址", Toast.LENGTH_SHORT).show();
            return;
        }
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
    }

    private void selectByValue(Spinner spinner, int arrayRes, String value) {
        String[] values = getResources().getStringArray(arrayRes);
        for (int i = 0; i < values.length; i++) {
            if (values[i].equalsIgnoreCase(value)) {
                spinner.setSelection(i);
                return;
            }
        }
    }

    private String valueOf(Spinner spinner, int arrayRes, String fallback) {
        String[] values = getResources().getStringArray(arrayRes);
        int pos = spinner.getSelectedItemPosition();
        if (pos < 0 || pos >= values.length) return fallback;
        String v = values[pos];
        return v == null || v.isEmpty() ? fallback : v;
    }

    @Override
    protected void onDestroy() {
        api.shutdown();
        super.onDestroy();
    }
}
