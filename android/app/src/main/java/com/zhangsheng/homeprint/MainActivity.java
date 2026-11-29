package com.zhangsheng.homeprint;

import android.app.Activity;
import android.content.Intent;
import android.content.res.ColorStateList;
import android.graphics.drawable.GradientDrawable;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.view.LayoutInflater;
import android.view.View;
import android.widget.LinearLayout;
import android.widget.TextView;
import android.widget.Toast;

import org.json.JSONArray;
import org.json.JSONObject;

import java.util.ArrayList;
import java.util.List;

/**
 * 打印 Tab（主页）：连接状态、快捷打印入口、最近任务概览。
 * 任务 / 设备两个 Tab 通过底部导航切换（BottomBar）。
 */
public class MainActivity extends Activity {
    private final Handler main = new Handler(Looper.getMainLooper());
    private ApiClient api;
    private TextView tvConnection, tvMode;
    private View dotConnection;
    private LinearLayout recentContainer;
    private TextView tvRecentEmpty;

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        setContentView(R.layout.activity_main);
        api = new ApiClient(this);
        tvConnection = findViewById(R.id.tv_connection);
        tvMode = findViewById(R.id.tv_mode);
        dotConnection = findViewById(R.id.dot_connection);
        recentContainer = findViewById(R.id.recent_container);
        tvRecentEmpty = findViewById(R.id.tv_recent_empty);

        findViewById(R.id.btn_print_file).setOnClickListener(v -> {
            Intent i = new Intent(this, PrintActivity.class);
            i.putExtra("preset_type", "file");
            startActivity(i);
        });
        findViewById(R.id.btn_print_text).setOnClickListener(v -> {
            Intent i = new Intent(this, PrintActivity.class);
            i.putExtra("preset_type", "text");
            startActivity(i);
        });
        findViewById(R.id.btn_mode).setOnClickListener(v -> toggleMode());
        findViewById(R.id.btn_all_jobs).setOnClickListener(v ->
                BottomBar.switchTo(this, BottomBar.TAB_JOBS));
        BottomBar.attach(this, R.id.bottom_nav_host, BottomBar.TAB_PRINT);
    }

    /** 连接状态圆点：灰=未配置、橙=连接中、绿=已连接、红=失败。 */
    private void setDot(int colorRes) {
        if (dotConnection == null) {
            return;
        }
        dotConnection.setBackgroundTintList(ColorStateList.valueOf(getColor(colorRes)));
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
        connect(true);
        loadRecentJobs();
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

    // ---------------- 最近任务 ----------------

    private void loadRecentJobs() {
        if (!api.getConfig().isConfigured()) {
            tvRecentEmpty.setText("未配置服务，连接后显示最近任务");
            return;
        }
        new Thread(() -> {
            try {
                JSONObject o = new JSONObject(api.request("/api/jobs?limit=3", "GET", null));
                JSONArray arr = o.optJSONArray("jobs");
                final List<JSONObject> items = new ArrayList<>();
                if (arr != null) {
                    for (int i = 0; i < arr.length(); i++) {
                        items.add(arr.optJSONObject(i));
                    }
                }
                main.post(() -> renderRecent(items));
            } catch (Exception e) {
                main.post(() -> tvRecentEmpty.setText("任务加载失败"));
            }
        }).start();
    }

    private void renderRecent(java.util.List<JSONObject> items) {
        recentContainer.removeAllViews();
        if (items.isEmpty()) {
            tvRecentEmpty.setVisibility(View.VISIBLE);
            recentContainer.addView(tvRecentEmpty);
            return;
        }
        LayoutInflater inf = getLayoutInflater();
        for (JSONObject j : items) {
            View row = inf.inflate(R.layout.list_item_job, recentContainer, false);
            String status = j.optString("status", "");
            String filename = j.optString("filename", j.optString("job_name", ""));
            ((TextView) row.findViewById(R.id.tv_job_name))
                    .setText(filename.isEmpty() ? "任务" : filename);
            ((TextView) row.findViewById(R.id.tv_job_meta))
                    .setText(JobsActivity.typeLabel(j.optString("type", "")) + " · "
                            + "×" + j.optInt("copies", 1) + " · "
                            + JobsActivity.shortTime(j.optString("created_at", "")));
            TextView chip = row.findViewById(R.id.tv_job_status);
            chip.setText(JobsActivity.statusLabel(status));
            try {
                int[] pair = JobsActivity.statusColors(status);
                chip.setTextColor(getColor(pair[0]));
                GradientDrawable bg = (GradientDrawable) chip.getBackground().mutate();
                bg.setColor(getColor(pair[1]));
            } catch (Exception ignored) {
            }
            row.setOnClickListener(v -> BottomBar.switchTo(this, BottomBar.TAB_JOBS));
            recentContainer.addView(row);
        }
    }

    @Override
    protected void onDestroy() {
        api.shutdown();
        super.onDestroy();
    }
}
