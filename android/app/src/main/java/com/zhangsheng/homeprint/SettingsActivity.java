package com.zhangsheng.homeprint;

import android.app.Activity;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.widget.Button;
import android.widget.EditText;
import android.widget.Spinner;
import android.widget.TextView;
import android.widget.Toast;

import org.json.JSONObject;

/**
 * 设置页：连接信息（本机保存，远程 / 本地双地址）+ 打印默认值与备份策略（保存到服务端）。
 */
public class SettingsActivity extends Activity {
    private final Handler main = new Handler(Looper.getMainLooper());
    private ApiClient api;
    private EditText etRemote, etLocal, etKey, etPrinter, etCopies, etKeep;
    private EditText etWebhookUrl, etWebhookSecret;
    private Spinner spColor, spDuplex, spPaper, spWebhookType;
    private TextView tvResult, tvModeHint;
    private Button btnModeRemote, btnModeLocal;
    /** 当前选中的模式；点按钮即时切换，保存时写入。 */
    private String mode = Config.MODE_REMOTE;

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        setContentView(R.layout.activity_settings);
        api = new ApiClient(this);
        etRemote = findViewById(R.id.et_url_remote);
        etLocal = findViewById(R.id.et_url_local);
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
        tvModeHint = findViewById(R.id.tv_mode_hint);
        btnModeRemote = findViewById(R.id.btn_mode_remote);
        btnModeLocal = findViewById(R.id.btn_mode_local);

        Config c = api.getConfig();
        mode = c.getMode();
        etRemote.setText(c.getRemoteUrl());
        etLocal.setText(c.getLocalUrl());
        etKey.setText(c.getKey());
        etPrinter.setText(c.getPrinter());
        etCopies.setText("1");
        etKeep.setText("365");

        btnModeRemote.setOnClickListener(v -> switchMode(Config.MODE_REMOTE));
        btnModeLocal.setOnClickListener(v -> switchMode(Config.MODE_LOCAL));
        findViewById(R.id.btn_save).setOnClickListener(v -> saveAll());
        findViewById(R.id.btn_test).setOnClickListener(v -> testConnection());
        findViewById(R.id.btn_test_notify).setOnClickListener(v -> testNotify());
        applyModeUi();
        loadServerSettings();
    }

    /** 切换远程/本地：立刻写入本机配置，返回后打印即走新地址。 */
    private void switchMode(String next) {
        if (next.equals(mode)) {
            return;
        }
        mode = next;
        api.getConfig().setMode(next);
        applyModeUi();
        String label = Config.MODE_LOCAL.equals(next)
                ? getString(R.string.mode_local) : getString(R.string.mode_remote);
        Toast.makeText(this, getString(R.string.mode_switched, label), Toast.LENGTH_SHORT).show();
    }

    private void applyModeUi() {
        boolean remote = Config.MODE_REMOTE.equals(mode);
        btnModeRemote.setBackgroundResource(remote ? R.drawable.bg_btn_secondary : R.drawable.bg_btn_ghost);
        btnModeLocal.setBackgroundResource(remote ? R.drawable.bg_btn_ghost : R.drawable.bg_btn_secondary);
        btnModeRemote.setTextColor(getColor(remote ? R.color.brand : R.color.text));
        btnModeLocal.setTextColor(getColor(remote ? R.color.text : R.color.brand));
        if (tvModeHint != null) {
            String label = getString(remote ? R.string.mode_remote : R.string.mode_local);
            String url = Config.normalize((remote ? etRemote : etLocal).getText().toString());
            tvModeHint.setText(getString(R.string.mode_using, label, url));
        }
    }

    /** 读取服务端设置，回填打印默认值；失败不阻断本地连接配置。 */
    private void loadServerSettings() {
        if (!api.getConfig().isConfigured()) {
            return;
        }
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

    /** 校验并保存本机连接信息（两个地址都允许留空，但当前模式不能为空）。 */
    private boolean saveConnection() {
        String remote = Config.normalize(etRemote.getText().toString());
        String local = Config.normalize(etLocal.getText().toString());
        String key = etKey.getText().toString().trim();
        for (String u : new String[]{remote, local}) {
            if (!u.isEmpty() && !u.startsWith("http://") && !u.startsWith("https://")) {
                Toast.makeText(this, "地址需以 http:// 或 https:// 开头", Toast.LENGTH_SHORT).show();
                return false;
            }
        }
        String active = Config.MODE_LOCAL.equals(mode) ? local : remote;
        if (active.isEmpty()) {
            Toast.makeText(this, Config.MODE_LOCAL.equals(mode)
                    ? "请填写本地地址，或切到远程" : "请填写远程地址，或切到本地", Toast.LENGTH_SHORT).show();
            return false;
        }
        if (key.isEmpty()) {
            Toast.makeText(this, "请输入 API 密钥", Toast.LENGTH_SHORT).show();
            return false;
        }
        api.getConfig().save(remote, local, mode, key, etPrinter.getText().toString());
        return true;
    }

    private void saveAll() {
        if (!saveConnection()) {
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
        Toast.makeText(this, "连接信息已保存", Toast.LENGTH_SHORT).show();
        applyModeUi();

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
        if (!saveConnection()) {
            return;
        }
        applyModeUi();
        String label = getString(Config.MODE_LOCAL.equals(mode) ? R.string.mode_local : R.string.mode_remote);
        tvResult.setText("正在通过" + label + "地址测试…");
        new Thread(() -> {
            try {
                String r = api.request("/health", "GET", null);
                JSONObject o = new JSONObject(r);
                main.post(() -> tvResult.setText("连接成功（" + label + "）：" + o.toString()));
            } catch (Exception e) {
                main.post(() -> tvResult.setText("连接失败（" + label + "）：" + e.getMessage()));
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
    protected void onResume() {
        super.onResume();
        if (tvModeHint != null) {
            applyModeUi();
        }
    }

    @Override
    protected void onDestroy() {
        api.shutdown();
        super.onDestroy();
    }
}
