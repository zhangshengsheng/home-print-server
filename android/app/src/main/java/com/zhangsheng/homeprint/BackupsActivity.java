package com.zhangsheng.homeprint;

import android.app.Activity;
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

    /** 优先服务端统一预览引擎（NAS 上渲染、只拉页面图）；失败回退下载后本地渲染。 */
    private void preview(JSONObject item) {
        String id = item.optString("id", "");
        String name = item.optString("filename", "backup.pdf");
        if (!item.optBoolean("exists", false)) {
            Toast.makeText(this, "该文件已被清理", Toast.LENGTH_SHORT).show();
            return;
        }
        tvHint.setText("正在生成服务端预览…");
        new Thread(() -> {
            try {
                JSONObject meta = new JSONObject(api.request(
                        "/api/files/" + id + "/preview", "POST", null));
                final String pid = meta.optString("preview_id", "");
                final int pages = Math.max(1, meta.optInt("page_count", 1));
                if (pid.isEmpty()) throw new IllegalStateException("服务端未返回预览标识");
                main.post(() -> {
                    tvHint.setText("服务端预览已就绪");
                    startActivity(PreviewActivity.intentForServer(BackupsActivity.this,
                            pid, pages, name));
                });
            } catch (Exception serverErr) {
                // 服务端预览不可用（格式不支持 / 文件过大等）→ 下载到本地渲染
                main.post(() -> tvHint.setText("服务端预览不可用，正在下载本地预览…"));
                try {
                    File dir = getExternalFilesDir("backups");
                    if (dir != null && !dir.exists()) dir.mkdirs();
                    File dest = new File(dir, safeName(id + "_" + name));
                    api.downloadToFile("/api/files/" + id + "/download", dest, null);
                    final File f = dest;
                    main.post(() -> {
                        tvHint.setText("已在 App 内打开预览");
                        startActivity(PreviewActivity.intentForPath(BackupsActivity.this,
                                f.getAbsolutePath(), name));
                    });
                } catch (Exception e) {
                    final String msg = e.getMessage() == null ? e.toString() : e.getMessage();
                    main.post(() -> {
                        tvHint.setText("预览失败：" + msg);
                        Toast.makeText(BackupsActivity.this, "预览失败：" + msg,
                                Toast.LENGTH_LONG).show();
                    });
                }
            }
        }).start();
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
