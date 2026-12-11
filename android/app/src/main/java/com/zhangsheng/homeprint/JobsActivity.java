package com.zhangsheng.homeprint;

import android.app.Activity;
import android.graphics.Color;
import android.graphics.drawable.GradientDrawable;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.view.LayoutInflater;
import android.view.View;
import android.view.ViewGroup;
import android.widget.BaseAdapter;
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
    private TextView tvDetail, tvHint, tvEmpty;
    private Button btnConfirmDone, btnConfirmFail, btnRetry;
    private JobAdapter adapter;
    private List<JSONObject> jobs = new ArrayList<>();
    private String selectedId;
    private String selectedStatus;
    private boolean selectedRetryable;
    private Runnable refreshTask;

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        setContentView(R.layout.activity_jobs);
        api = new ApiClient(this);
        list = findViewById(R.id.list_jobs);
        tvDetail = findViewById(R.id.tv_detail);
        tvHint = findViewById(R.id.tv_hint);
        tvEmpty = findViewById(R.id.tv_empty);
        adapter = new JobAdapter();
        list.setAdapter(adapter);
        list.setEmptyView(tvEmpty);

        findViewById(R.id.btn_refresh).setOnClickListener(v -> refresh());
        list.setOnItemClickListener((parent, view, pos, id) -> {
            if (pos >= jobs.size()) return;
            selectedId = jobs.get(pos).optString("job_id", "");
            selectedStatus = jobs.get(pos).optString("status", "");
            selectedRetryable = false;
            updateConfirmButtons();
            tvHint.setText("已选中任务，可点击下方按钮取消");
            loadDetail(selectedId);
        });
        findViewById(R.id.btn_cancel).setOnClickListener(v -> cancelSelected());
        // F-47：unknown 任务人工修订
        btnConfirmDone = findViewById(R.id.btn_confirm_done);
        btnConfirmFail = findViewById(R.id.btn_confirm_fail);
        btnConfirmDone.setOnClickListener(v -> confirmSelected("completed"));
        btnConfirmFail.setOnClickListener(v -> confirmSelected("failed"));
        // 失败任务一键重试：用原始文件重新提交，历史任务保留
        btnRetry = findViewById(R.id.btn_retry);
        btnRetry.setOnClickListener(v -> retrySelected());
        BottomBar.attach(this, R.id.bottom_nav_host, BottomBar.TAB_JOBS);
        refresh();
    }

    @Override
    protected void onResume() {
        super.onResume();
        // 任务页可见期间每 5 秒自动刷新，打印进度不用手动点刷新
        if (refreshTask == null) {
            refreshTask = new Runnable() {
                @Override
                public void run() {
                    if (api.getConfig().isConfigured()) {
                        refresh(true);
                    }
                    main.postDelayed(this, 5000);
                }
            };
        }
        main.postDelayed(refreshTask, 5000);
    }

    @Override
    protected void onPause() {
        main.removeCallbacks(refreshTask);
        super.onPause();
    }

    private void refresh() {
        refresh(false);
    }

    /** silent=true 时为自动刷新：不动详情文字、不闪「加载中」，避免打断正在查看的任务。 */
    private void refresh(final boolean silent) {
        if (!silent) {
            tvDetail.setText("加载中…");
        }
        new Thread(() -> {
            try {
                JSONObject o = new JSONObject(api.request("/api/jobs?limit=30", "GET", null));
                JSONArray arr = o.optJSONArray("jobs");
                List<JSONObject> items = new ArrayList<>();
                if (arr != null) {
                    for (int i = 0; i < arr.length(); i++) {
                        items.add(arr.optJSONObject(i));
                    }
                }
                main.post(() -> {
                    jobs = items;
                    adapter.notifyDataSetChanged();
                    if (!silent || selectedId == null) {
                        tvDetail.setText("共 " + items.size() + " 个任务");
                    }
                });
            } catch (Exception e) {
                if (!silent) {
                    main.post(() -> tvDetail.setText("加载失败：" + e.getMessage()));
                }
            }
        }).start();
    }

    /** 状态 → 中文标签。 */
    static String statusLabel(String s) {
        if (s == null) return "未知";
        switch (s) {
            case "queued": return "排队中";
            case "preparing": return "准备中";
            case "submitted": return "已提交";
            case "printing": return "打印中";
            case "completed": return "已完成";
            case "failed": return "失败";
            case "cancelled": return "已取消";
            case "cancel_requested": return "取消中";
            case "unknown": return "待确认";
            default: return s;
        }
    }

    /** 状态 → [徽章文字色, 徽章底色]。 */
    static int[] statusColors(String s) {
        if (s == null) s = "";
        switch (s) {
            case "completed": return new int[]{R.color.ok, R.color.ok_soft};
            case "failed": return new int[]{R.color.danger, R.color.danger_soft};
            case "unknown": return new int[]{R.color.warn, R.color.warn_soft};
            case "queued": case "cancelled": return new int[]{R.color.text_muted, R.color.surface_sunken};
            case "preparing": case "submitted": case "printing": case "cancel_requested":
                return new int[]{R.color.brand, R.color.brand_soft};
            default: return new int[]{R.color.text_muted, R.color.surface_sunken};
        }
    }

    /** 任务类型 → 中文标签。 */
    static String typeLabel(String t) {
        if (t == null) return "文件";
        switch (t) {
            case "file": return "文件";
            case "text": return "文本";
            case "raw": return "原始流";
            case "batch": return "批量合并";
            case "print": return "打印";
            default: return t;
        }
    }

    /** created_at（ISO）→ 紧凑的「MM-dd HH:mm」。 */
    static String shortTime(String iso) {
        if (iso == null || iso.length() < 16) return iso == null ? "" : iso;
        return iso.substring(5, 16).replace("T", " ");
    }

    private void loadDetail(String id) {
        new Thread(() -> {
            try {
                JSONObject o = new JSONObject(api.request("/api/jobs/" + id, "GET", null));
                String status = o.optString("status", "?");
                StringBuilder text = new StringBuilder();
                text.append("状态：").append(statusLabel(status))
                        .append("（").append(o.optString("status", "")).append("）");
                if (o.optString("stage", "").length() > 0) {
                    text.append(" · ").append(o.optString("stage", ""));
                }
                text.append("\n任务ID：").append(o.optString("job_id", ""))
                        .append("\n类型：").append(o.optString("type", ""))
                        .append(" · 份数：").append(o.optInt("copies", 1))
                        .append("\n创建：").append(shortTime(o.optString("created_at", "")))
                        .append(" · 更新：").append(shortTime(o.optString("updated_at", "")));
                String errMsg = o.optString("error_message", "");
                if (!errMsg.isEmpty()) {
                    text.append("\n\n失败原因：").append(errMsg);
                }
                JSONArray ev = o.optJSONArray("events");
                if (ev != null && ev.length() > 0) {
                    text.append("\n\n时间线：");
                    // 服务端按最新在前返回，这里倒序还原成发生顺序
                    for (int i = ev.length() - 1; i >= 0; i--) {
                        JSONObject e = ev.optJSONObject(i);
                        String stage = e.optString("stage", "");
                        String label = stageLabel(stage, e.optString("status", ""));
                        String msg = e.optString("message", "");
                        text.append("\n  · ").append(shortTime(e.optString("at", "")))
                                .append("  ").append(label);
                        if (!msg.isEmpty() && !msg.equals(stage)) {
                            text.append("：").append(msg);
                        }
                    }
                }
                final String result = text.toString();
                final boolean retryable = o.optBoolean("retryable", false);
                main.post(() -> {
                    tvDetail.setText(result);
                    tvDetail.setTextColor(statusColorValue(status));
                    selectedStatus = status;
                    selectedRetryable = retryable;
                    updateConfirmButtons();
                });
            } catch (Exception e) {
                main.post(() -> tvDetail.setText("查询失败：" + e.getMessage()));
            }
        }).start();
    }

    private int statusColorValue(String status) {
        try {
            int[] pair = statusColors(status);
            return getResources().getColor(pair[0]);
        } catch (Exception e) {
            return Color.DKGRAY;
        }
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
                    Toast.makeText(this, "已请求取消", Toast.LENGTH_SHORT).show();
                    selectedId = null;
                    selectedStatus = null;
                    updateConfirmButtons();
                    refresh();
                });
            } catch (Exception e) {
                main.post(() -> Toast.makeText(this, "取消失败：" + e.getMessage(),
                        Toast.LENGTH_LONG).show());
            }
        }).start();
    }

    /** F-47：unknown 任务的人工确认操作，只在选中任务为 unknown 时出现。 */
    private void updateConfirmButtons() {
        boolean show = selectedId != null && "unknown".equals(selectedStatus);
        btnConfirmDone.setVisibility(show ? View.VISIBLE : View.GONE);
        btnConfirmFail.setVisibility(show ? View.VISIBLE : View.GONE);
        btnConfirmDone.setEnabled(true);
        btnConfirmFail.setEnabled(true);
        boolean canRetry = selectedId != null && !selectedId.isEmpty() && selectedRetryable;
        btnRetry.setVisibility(canRetry ? View.VISIBLE : View.GONE);
        btnRetry.setEnabled(true);
    }

    /** 事件阶段 → 中文标签，未知阶段原样显示。 */
    static String stageLabel(String stage, String status) {
        if (status != null && status.length() > 0) {
            switch (status) {
                case "completed": return "打印完成";
                case "failed": return "打印失败";
                case "cancelled": return "已取消";
                case "unknown": return "状态未知";
                default: break;
            }
        }
        if (stage == null) return "事件";
        switch (stage) {
            case "queued": return "已排队";
            case "preparing": return "准备中";
            case "submitted": return "已提交到打印队列";
            case "printing": return "正在打印";
            case "submit_failed": return "提交失败";
            case "verify_failed": return "无法确认结果";
            case "retry": return "重试创建";
            case "cancel": return "已取消";
            case "recover": return "重启恢复";
            default: return stage;
        }
    }

    /** POST /api/jobs/{id}/retry：用原始文件新建任务，成功后跳转到新任务详情。 */
    private void retrySelected() {
        if (selectedId == null || selectedId.isEmpty()) return;
        final String oldId = selectedId;
        btnRetry.setEnabled(false);
        new Thread(() -> {
            try {
                JSONObject r = new JSONObject(api.request("/api/jobs/" + oldId + "/retry", "POST", null));
                String newId = r.optString("job_id", "");
                main.post(() -> {
                    Toast.makeText(this, "已重新提交", Toast.LENGTH_SHORT).show();
                    selectedId = newId;
                    selectedStatus = null;
                    selectedRetryable = false;
                    updateConfirmButtons();
                    refresh();
                    if (!newId.isEmpty()) loadDetail(newId);
                });
            } catch (Exception e) {
                main.post(() -> {
                    btnRetry.setEnabled(true);
                    String msg = String.valueOf(e.getMessage());
                    Toast.makeText(this, msg.contains("409") ? "原始文件已被清理，无法重试，请重新上传"
                            : "重试失败：" + msg, Toast.LENGTH_LONG).show();
                });
            }
        }).start();
    }

    /** POST /api/jobs/{id}/confirm，decision=completed|failed，成功后收起操作并刷新列表。 */
    private void confirmSelected(String decision) {
        if (selectedId == null || selectedId.isEmpty()) return;
        btnConfirmDone.setEnabled(false);
        btnConfirmFail.setEnabled(false);
        new Thread(() -> {
            try {
                JSONObject body = new JSONObject();
                body.put("decision", decision);
                body.put("note", "");
                api.request("/api/jobs/" + selectedId + "/confirm", "POST", body);
                main.post(() -> {
                    Toast.makeText(this, "已标记为"
                            + ("completed".equals(decision) ? "已完成" : "失败"),
                            Toast.LENGTH_SHORT).show();
                    selectedId = null;
                    selectedStatus = null;
                    updateConfirmButtons();
                    tvHint.setText("已人工确认任务状态");
                    refresh();
                });
            } catch (Exception e) {
                main.post(() -> {
                    updateConfirmButtons();
                    Toast.makeText(this, "确认失败：" + e.getMessage(),
                            Toast.LENGTH_LONG).show();
                });
            }
        }).start();
    }

    /** 任务卡片适配器：文件名 + 元信息 + 彩色状态徽章。 */
    private class JobAdapter extends BaseAdapter {
        @Override
        public int getCount() { return jobs.size(); }

        @Override
        public Object getItem(int position) { return jobs.get(position); }

        @Override
        public long getItemId(int position) { return position; }

        @Override
        public View getView(int position, View convertView, ViewGroup parent) {
            View v = convertView;
            if (v == null) {
                v = LayoutInflater.from(JobsActivity.this)
                        .inflate(R.layout.list_item_job, parent, false);
            }
            JSONObject j = jobs.get(position);
            String status = j.optString("status", "");

            TextView name = v.findViewById(R.id.tv_job_name);
            TextView meta = v.findViewById(R.id.tv_job_meta);
            TextView chip = v.findViewById(R.id.tv_job_status);

            String filename = j.optString("filename", j.optString("job_name", ""));
            name.setText(filename.isEmpty() ? j.optString("job_id", "任务") : filename);
            meta.setText(typeLabel(j.optString("type", "")) + " · "
                    + "×" + j.optInt("copies", 1) + " · " + shortTime(j.optString("created_at", "")));
            chip.setText(statusLabel(status));

            try {
                int[] pair = statusColors(status);
                chip.setTextColor(getResources().getColor(pair[0]));
                GradientDrawable bg = (GradientDrawable) chip.getBackground().mutate();
                bg.setColor(getResources().getColor(pair[1]));
            } catch (Exception ignore) {
                // 主题异常时保持默认样式
            }
            return v;
        }
    }

    @Override
    protected void onDestroy() {
        api.shutdown();
        super.onDestroy();
    }
}
