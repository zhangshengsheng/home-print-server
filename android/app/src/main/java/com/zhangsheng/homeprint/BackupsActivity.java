package com.zhangsheng.homeprint;

import android.app.Activity;
import android.content.Intent;
import android.net.Uri;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.view.View;
import android.view.ViewGroup;
import android.widget.BaseAdapter;
import android.widget.Button;
import android.widget.ListView;
import android.widget.TextView;
import android.widget.Toast;

import org.json.JSONArray;
import org.json.JSONObject;

import java.io.File;
import java.util.ArrayList;
import java.util.List;

/** 备份管理：已归档打印文件的列表、统计、预览、下载与删除。对齐 Web 的 /api/files。 */
public class BackupsActivity extends Activity {
    private final Handler main = new Handler(Looper.getMainLooper());
    private ApiClient api;
    private ListView list;
    private TextView tvStats, tvHint;
    private final List<JSONObject> items = new ArrayList<>();
    private BackupAdapter adapter;

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        setContentView(R.layout.activity_backups);
        api = new ApiClient(this);
        list = findViewById(R.id.list_backups);
        tvStats = findViewById(R.id.tv_stats);
        tvHint = findViewById(R.id.tv_hint);
        adapter = new BackupAdapter();
        list.setAdapter(adapter);
        findViewById(R.id.btn_refresh).setOnClickListener(v -> refresh());
        refresh();
    }

    private void refresh() {
        tvStats.setText("加载中…");
        new Thread(() -> {
            try {
                JSONObject stats = new JSONObject(api.request("/api/files/stats", "GET", null));
                JSONObject page = new JSONObject(api.request("/api/files?limit=100", "GET", null));
                JSONArray arr = page.optJSONArray("items");
                final List<JSONObject> loaded = new ArrayList<>();
                if (arr != null) {
                    for (int i = 0; i < arr.length(); i++) loaded.add(arr.getJSONObject(i));
                }
                final String statText = "共 " + stats.optInt("count", 0) + " 份 · "
                        + stats.optDouble("total_mb", 0) + " MB";
                main.post(() -> {
                    items.clear();
                    items.addAll(loaded);
                    adapter.notifyDataSetChanged();
                    tvStats.setText(statText);
                });
            } catch (Exception e) {
                main.post(() -> {
                    tvStats.setText("加载失败");
                    tvHint.setText(e.getMessage());
                });
            }
        }).start();
    }

    /** 下载备份到 App 私有目录，再用系统应用打开预览。 */
    private void preview(JSONObject item) {
        String id = item.optString("id", "");
        String name = item.optString("filename", "backup.pdf");
        if (!item.optBoolean("exists", false)) {
            Toast.makeText(this, "该文件已被清理", Toast.LENGTH_SHORT).show();
            return;
        }
        tvHint.setText("正在下载 " + name + " …");
        new Thread(() -> {
            try {
                File dir = getExternalFilesDir("backups");
                if (dir != null && !dir.exists()) dir.mkdirs();
                File dest = new File(dir, safeName(id + "_" + name));
                api.downloadToFile("/api/files/" + id + "/download", dest, null);
                final File f = dest;
                main.post(() -> openWith(f, name));
            } catch (Exception e) {
                main.post(() -> {
                    tvHint.setText("下载失败：" + e.getMessage());
                    Toast.makeText(BackupsActivity.this, "下载失败：" + e.getMessage(), Toast.LENGTH_LONG).show();
                });
            }
        }).start();
    }

    private void openWith(File file, String name) {
        try {
            Uri uri = ApkFileProvider.backupUri(file.getName());
            Intent intent = new Intent(Intent.ACTION_VIEW);
            intent.setDataAndType(uri, guessMime(name));
            intent.addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION);
            startActivity(Intent.createChooser(intent, "打开预览：" + name));
            tvHint.setText("已下载到 App 备份目录，可用系统应用打开预览");
        } catch (Exception e) {
            tvHint.setText("无法打开预览：" + e.getMessage());
        }
    }

    private void deleteBackup(JSONObject item) {
        String id = item.optString("id", "");
        String name = item.optString("filename", "");
        new Thread(() -> {
            try {
                api.request("/api/files/" + id, "DELETE", null);
                main.post(() -> {
                    Toast.makeText(BackupsActivity.this, "已删除：" + name, Toast.LENGTH_SHORT).show();
                    refresh();
                });
            } catch (Exception e) {
                main.post(() -> Toast.makeText(BackupsActivity.this, "删除失败：" + e.getMessage(),
                        Toast.LENGTH_LONG).show());
            }
        }).start();
    }

    private static String guessMime(String name) {
        String n = name.toLowerCase();
        if (n.endsWith(".pdf")) return "application/pdf";
        if (n.endsWith(".png")) return "image/png";
        if (n.endsWith(".jpg") || n.endsWith(".jpeg")) return "image/jpeg";
        return "*/*";
    }

    private static String safeName(String name) {
        return name.replaceAll("[\\\\/:*?\"<>|]", "_");
    }

    private class BackupAdapter extends BaseAdapter {
        @Override public int getCount() { return items.size(); }
        @Override public Object getItem(int p) { return items.get(p); }
        @Override public long getItemId(int p) { return p; }

        @Override public View getView(int pos, View convert, ViewGroup parent) {
            View v = convert;
            if (v == null) v = getLayoutInflater().inflate(R.layout.list_item_backup, parent, false);
            JSONObject it = items.get(pos);
            ((TextView) v.findViewById(R.id.tv_name)).setText(it.optString("filename", "?"));
            String size = it.optLong("size", 0) >= 1048576
                    ? String.format("%.1f MB", it.optLong("size", 0) / 1048576.0)
                    : Math.max(1, it.optLong("size", 0) / 1024) + " KB";
            ((TextView) v.findViewById(R.id.tv_meta)).setText(size + " · "
                    + it.optString("created_at", "") + (it.optBoolean("exists", false) ? "" : " · 已清理"));
            Button btnView = v.findViewById(R.id.btn_view);
            Button btnDel = v.findViewById(R.id.btn_del);
            btnView.setEnabled(it.optBoolean("exists", false));
            btnView.setOnClickListener(x -> preview(it));
            btnDel.setOnClickListener(x -> deleteBackup(it));
            return v;
        }
    }

    @Override
    protected void onDestroy() {
        api.shutdown();
        super.onDestroy();
    }
}
