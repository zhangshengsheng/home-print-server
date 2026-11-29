package com.zhangsheng.homeprint;

import android.app.Activity;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.view.View;
import android.widget.AdapterView;
import android.widget.ArrayAdapter;
import android.widget.Button;
import android.widget.ListView;
import android.widget.TextView;
import android.widget.Toast;

import org.json.JSONArray;
import org.json.JSONObject;

import java.util.ArrayList;
import java.util.List;

public class JobsActivity extends Activity {
    private final Handler main = new Handler(Looper.getMainLooper());
    private ApiClient api;
    private ListView list;
    private TextView tvDetail, tvHint;
    private ArrayAdapter<String> adapter;
    private List<String> jobIds = new ArrayList<>();
    private String selectedId;

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        setContentView(R.layout.activity_jobs);
        api = new ApiClient(this);
        list = findViewById(R.id.list_jobs);
        tvDetail = findViewById(R.id.tv_detail);
        tvHint = findViewById(R.id.tv_hint);
        adapter = new ArrayAdapter<>(this, R.layout.list_item_job, R.id.tv_job, new ArrayList<>());
        list.setAdapter(adapter);

        findViewById(R.id.btn_refresh).setOnClickListener(v -> refresh());
        list.setOnItemClickListener((parent, view, pos, id) -> {
            if (pos >= jobIds.size()) return;
            selectedId = jobIds.get(pos);
            tvHint.setText("已选中任务");
            loadDetail(selectedId);
        });
        findViewById(R.id.btn_cancel).setOnClickListener(v -> cancelSelected());
        refresh();
    }

    private void refresh() {
        tvDetail.setText("加载中…");
        new Thread(() -> {
            try {
                JSONObject o = new JSONObject(api.request("/api/jobs?limit=30", "GET", null));
                JSONArray arr = o.optJSONArray("jobs");
                List<String> lines = new ArrayList<>();
                jobIds = new ArrayList<>();
                if (arr != null) {
                    for (int i = 0; i < arr.length(); i++) {
                        JSONObject j = arr.getJSONObject(i);
                        String id = j.optString("job_id", "");
                        jobIds.add(id);
                        lines.add(id.substring(0, Math.min(8, id.length())) + "  "
                                + j.optString("status", "?") + "  "
                                + j.optString("type", "?") + "  "
                                + j.optString("filename", j.optString("job_name", "")));
                    }
                }
                final List<String> f = lines;
                main.post(() -> {
                    adapter.clear();
                    adapter.addAll(f);
                    adapter.notifyDataSetChanged();
                    tvDetail.setText("共 " + f.size() + " 个任务");
                });
            } catch (Exception e) {
                main.post(() -> tvDetail.setText("加载失败：" + e.getMessage()));
            }
        }).start();
    }

    private void loadDetail(String id) {
        new Thread(() -> {
            try {
                JSONObject o = new JSONObject(api.request("/api/jobs/" + id, "GET", null));
                String text = "任务ID: " + o.optString("job_id", "")
                        + "\n状态: " + o.optString("status", "?")
                        + " / " + o.optString("stage", "")
                        + "\n类型: " + o.optString("type", "")
                        + "\n份数: " + o.optInt("copies", 1)
                        + "\n创建: " + o.optString("created_at", "")
                        + "\n更新: " + o.optString("updated_at", "");
                if (o.has("error_code") && !o.optString("error_code").isEmpty()) {
                    text += "\n错误: " + o.optString("error_code") + " " + o.optString("error_message");
                }
                JSONArray ev = o.optJSONArray("events");
                if (ev != null && ev.length() > 0) {
                    text += "\n事件:";
                    for (int i = 0; i < ev.length(); i++) {
                        text += "\n  " + ev.optJSONObject(i).optString("event", "")
                                + " " + ev.optJSONObject(i).optString("created_at", "");
                    }
                }
                final String result = text;
                main.post(() -> tvDetail.setText(result));
            } catch (Exception e) {
                main.post(() -> tvDetail.setText("查询失败：" + e.getMessage()));
            }
        }).start();
    }

    private void cancelSelected() {
        if (selectedId == null || selectedId.isEmpty()) {
            Toast.makeText(this, "请先选择一个任务", Toast.LENGTH_SHORT).show();
            return;
        }
        new Thread(() -> {
            try {
                api.request("/api/jobs/" + selectedId, "DELETE", null);
                main.post(() -> {
                    Toast.makeText(this, "已取消", Toast.LENGTH_SHORT).show();
                    selectedId = null;
                    refresh();
                });
            } catch (Exception e) {
                main.post(() -> Toast.makeText(this, "取消失败：" + e.getMessage(),
                        Toast.LENGTH_LONG).show());
            }
        }).start();
    }

    @Override
    protected void onDestroy() {
        api.shutdown();
        super.onDestroy();
    }
}
