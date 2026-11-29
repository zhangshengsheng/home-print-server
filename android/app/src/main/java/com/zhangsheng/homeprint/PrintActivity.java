package com.zhangsheng.homeprint;

import android.app.Activity;
import android.content.Intent;
import android.database.Cursor;
import android.net.Uri;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.provider.OpenableColumns;
import android.view.View;
import android.widget.AdapterView;
import android.widget.Button;
import android.widget.CheckBox;
import android.widget.EditText;
import android.widget.LinearLayout;
import android.widget.Spinner;
import android.widget.TextView;
import android.widget.Toast;

import org.json.JSONArray;
import org.json.JSONObject;

import java.io.ByteArrayOutputStream;
import java.io.InputStream;
import java.util.Base64;

public class PrintActivity extends Activity {
    private static final int REQ_PICK = 1001;
    private final Handler main = new Handler(Looper.getMainLooper());
    private ApiClient api;
    private Spinner spType, spDuplex, spColor, spPaper;
    private EditText etText, etCopies, etRaw, etPageRange;
    private LinearLayout fileArea;
    private TextView tvFile, tvResult;
    private CheckBox cbFallback;
    private Uri pickedUri;

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        setContentView(R.layout.activity_print);
        api = new ApiClient(this);

        spType = findViewById(R.id.sp_type);
        spDuplex = findViewById(R.id.sp_duplex);
        spColor = findViewById(R.id.sp_color);
        spPaper = findViewById(R.id.sp_paper);
        etText = findViewById(R.id.et_text);
        etCopies = findViewById(R.id.et_copies);
        etRaw = findViewById(R.id.et_raw);
        etPageRange = findViewById(R.id.et_page_range);
        fileArea = findViewById(R.id.file_area);
        tvFile = findViewById(R.id.tv_file);
        tvResult = findViewById(R.id.tv_result);
        cbFallback = findViewById(R.id.cb_fallback);
        etPageRange.setVisibility(View.GONE); // 默认"文字"类型，页码范围不可用

        spType.setOnItemSelectedListener(new AdapterView.OnItemSelectedListener() {
            @Override
            public void onItemSelected(AdapterView<?> parent, View view, int pos, long id) {
                // 0 文字 / 1 文件 / 2 批量 / 3 原始
                etText.setVisibility(pos == 0 ? View.VISIBLE : View.GONE);
                fileArea.setVisibility(pos == 1 || pos == 2 ? View.VISIBLE : View.GONE);
                etRaw.setVisibility(pos == 3 ? View.VISIBLE : View.GONE);
                // 页码范围仅对单文件打印有效（批量/文字/RAW 无统一页概念）
                etPageRange.setVisibility(pos == 1 ? View.VISIBLE : View.GONE);
                if (pos == 2) {
                    ((TextView) findViewById(R.id.btn_pick_file)).setText("选择多个 PDF");
                } else {
                    ((TextView) findViewById(R.id.btn_pick_file)).setText(R.string.select_file);
                }
            }

            @Override
            public void onNothingSelected(AdapterView<?> parent) {
            }
        });

        findViewById(R.id.btn_pick_file).setOnClickListener(v -> {
            Intent intent = new Intent(Intent.ACTION_GET_CONTENT);
            intent.setType("*/*");
            intent.putExtra(Intent.EXTRA_ALLOW_MULTIPLE, spType.getSelectedItemPosition() == 2);
            intent.addCategory(Intent.CATEGORY_OPENABLE);
            startActivityForResult(Intent.createChooser(intent, "选择文件"), REQ_PICK);
        });

        findViewById(R.id.btn_submit).setOnClickListener(v -> submit());
        loadServerDefaults();
    }

    /**
     * 从服务端设置页拉取打印默认值并预填表单。
     * 服务端设置优先，但用户在手机上仍可临时改动；失败时静默保留本页默认。
     */
    private void loadServerDefaults() {
        if (!api.getConfig().isConfigured()) return;
        new Thread(() -> {
            try {
                JSONObject root = new JSONObject(api.request("/api/settings", "GET", null));
                JSONObject print = root.optJSONObject("settings") == null
                        ? null : root.getJSONObject("settings").optJSONObject("print");
                if (print == null) return;
                int copies = print.optInt("copies", 1);
                String color = print.optString("color_mode", "");
                String duplex = print.optString("duplex", "");
                String paper = print.optString("media_size", "");
                main.post(() -> {
                    etCopies.setText(String.valueOf(copies));
                    setSpinnerByValue(spColor, R.array.color_values, color);
                    setSpinnerByValue(spDuplex, R.array.duplex_values, duplex);
                    setSpinnerByValue(spPaper, R.array.paper_values, paper);
                });
            } catch (Exception ignored) {
                // 读不到默认值不影响手动打印
            }
        }).start();
    }

    private void setSpinnerByValue(Spinner spinner, int arrayRes, String value) {
        if (value == null) return;
        String[] values = getResources().getStringArray(arrayRes);
        for (int i = 0; i < values.length; i++) {
            if (values[i].equalsIgnoreCase(value)) {
                spinner.setSelection(i);
                return;
            }
        }
    }

    @Override
    protected void onActivityResult(int req, int res, Intent data) {
        super.onActivityResult(req, res, data);
        if (req != REQ_PICK || res != RESULT_OK || data == null) return;
        if (data.getClipData() != null && data.getClipData().getItemCount() > 0) {
            pickedUri = data.getClipData().getItemAt(0).getUri();
            tvFile.setText("已选 " + data.getClipData().getItemCount() + " 个文件（批量）");
        } else if (data.getData() != null) {
            pickedUri = data.getData();
            tvFile.setText(displayName(pickedUri));
        }
    }

    private void submit() {
        if (!api.getConfig().isConfigured()) {
            Toast.makeText(this, R.string.not_configured, Toast.LENGTH_LONG).show();
            return;
        }
        int type = spType.getSelectedItemPosition();
        if ((type == 1 || type == 2) && pickedUri == null) {
            Toast.makeText(this, "请先选择文件", Toast.LENGTH_SHORT).show();
            return;
        }
        if (type == 0 && etText.getText().toString().trim().isEmpty()) {
            Toast.makeText(this, "请输入文字内容", Toast.LENGTH_SHORT).show();
            return;
        }
        tvResult.setText("正在提交…");
        final int finalType = type;
        new Thread(() -> {
            try {
                JSONObject body = buildBody(finalType);
                String path = finalType == 2 ? "/api/print/batch" : "/api/print";
                String r = api.request(path, "POST", body);
                JSONObject o = new JSONObject(r);
                String jid = o.optString("job_id", "");
                String msg = "提交成功 · 任务ID: " + (jid.isEmpty() ? o.toString() : jid)
                        + "\n状态: queued（可到「任务」页查询实际结果）";
                main.post(() -> tvResult.setText(msg));
            } catch (Exception e) {
                main.post(() -> tvResult.setText("提交失败：" + e.getMessage()));
            }
        }).start();
    }

    private JSONObject buildBody(int type) throws Exception {
        JSONObject body = new JSONObject();
        String printer = api.getConfig().getPrinter();
        if (!printer.isEmpty()) body.put("printer", printer);

        int copies = 1;
        try {
            copies = Integer.parseInt(etCopies.getText().toString().trim());
        } catch (NumberFormatException ignored) {
        }
        if (copies < 1) copies = 1;
        body.put("copies", copies);

        String duplex = getArrayValue(R.array.duplex_values, spDuplex.getSelectedItemPosition());
        if (!duplex.isEmpty()) body.put("duplex", duplex);
        String color = getArrayValue(R.array.color_values, spColor.getSelectedItemPosition());
        if (!color.isEmpty()) body.put("color_mode", color);
        String paper = getArrayValue(R.array.paper_values, spPaper.getSelectedItemPosition());
        if (!paper.isEmpty()) body.put("media_size", paper);
        if (cbFallback.isChecked()) body.put("allow_fallback", true);

        switch (type) {
            case 0: // 文字
                body.put("type", "text");
                body.put("content", etText.getText().toString());
                body.put("encoding", "raw");
                body.put("job_name", "Android 文字打印");
                break;
            case 1: { // 文件
                body.put("type", "file");
                body.put("content", readBase64(pickedUri));
                body.put("filename", displayName(pickedUri));
                String range = etPageRange.getText().toString().replaceAll("\\s", "");
                if (!range.isEmpty()) {
                    if (!range.matches("[0-9,\\-]+")) {
                        throw new IllegalArgumentException("页码范围格式无效，请用数字、逗号和连字符，如 1-3,5,8");
                    }
                    body.put("page_ranges", range);
                }
                break;
            }
            case 2: // 批量
                JSONArray files = new JSONArray();
                JSONObject one = new JSONObject();
                one.put("content", readBase64(pickedUri));
                one.put("filename", displayName(pickedUri));
                files.put(one);
                body.put("files", files);
                break;
            case 3: // 原始字节
                body.put("type", "raw");
                body.put("content", normalizeRaw(etRaw.getText().toString()));
                body.put("raw_format", "escpos");
                body.put("raw_socket", true);
                break;
            default:
                throw new IllegalArgumentException("未知打印类型");
        }
        return body;
    }

    /** 十六进制或 base64 输入统一转成 base64 */
    private String normalizeRaw(String input) {
        String v = input.trim().replaceAll("\\s+", "").replace(",", "");
        if (v.matches("[0-9a-fA-F]+") && v.length() % 2 == 0) {
            byte[] bytes = new byte[v.length() / 2];
            for (int i = 0; i < bytes.length; i++) {
                bytes[i] = (byte) Integer.parseInt(v.substring(i * 2, i * 2 + 2), 16);
            }
            return Base64.getEncoder().encodeToString(bytes);
        }
        return v; // 已是 base64
    }

    private String readBase64(Uri uri) throws Exception {
        try (InputStream is = getContentResolver().openInputStream(uri)) {
            if (is == null) throw new Exception("无法读取文件");
            ByteArrayOutputStream bos = new ByteArrayOutputStream();
            byte[] buf = new byte[8192];
            int n;
            while ((n = is.read(buf)) > 0) bos.write(buf, 0, n);
            return Base64.getEncoder().encodeToString(bos.toByteArray());
        }
    }

    private String displayName(Uri uri) {
        String name = "file";
        try (Cursor c = getContentResolver().query(uri, null, null, null, null)) {
            if (c != null && c.moveToFirst()) {
                int idx = c.getColumnIndex(OpenableColumns.DISPLAY_NAME);
                if (idx >= 0) name = c.getString(idx);
            }
        } catch (Exception ignored) {
        }
        return name;
    }

    private String getArrayValue(int arr, int pos) {
        String[] values = getResources().getStringArray(arr);
        return pos >= 0 && pos < values.length ? values[pos] : "";
    }

    @Override
    protected void onDestroy() {
        api.shutdown();
        super.onDestroy();
    }
}
