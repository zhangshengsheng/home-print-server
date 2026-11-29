package com.zhangsheng.homeprint;

import android.app.Activity;
import android.content.Intent;
import android.graphics.Color;
import android.view.View;
import android.widget.ImageView;
import android.widget.TextView;

/**
 * 底部导航：打印 / 任务 / 设备 三个常驻 Tab。
 * Tab 之间用 FLAG_ACTIVITY_REORDER_TO_FRONT + 无动画切换，页面常驻内存、秒切不重建。
 */
public class BottomBar {
    public static final int TAB_PRINT = 0;
    public static final int TAB_JOBS = 1;
    public static final int TAB_DEVICE = 2;

    /** 把导航条塞进 activity 的 host 容器（FrameLayout），并高亮当前 tab。 */
    public static void attach(Activity activity, int hostId, int currentTab) {
        View bar = activity.getLayoutInflater()
                .inflate(R.layout.view_bottom_nav, activity.findViewById(hostId), true);
        highlight(activity, bar, currentTab);
        wire(activity, bar, R.id.tab_print, TAB_PRINT);
        wire(activity, bar, R.id.tab_jobs, TAB_JOBS);
        wire(activity, bar, R.id.tab_device, TAB_DEVICE);
    }

    private static void wire(final Activity activity, View bar, int itemId, final int tab) {
        bar.findViewById(itemId).setOnClickListener(v -> switchTo(activity, tab));
    }

    private static Class<?> tabClass(int tab) {
        switch (tab) {
            case TAB_JOBS: return JobsActivity.class;
            case TAB_DEVICE: return DeviceActivity.class;
            default: return MainActivity.class;
        }
    }

    public static void switchTo(Activity activity, int tab) {
        Class<?> target = tabClass(tab);
        if (activity.getClass() == target) {
            return;
        }
        Intent i = new Intent(activity, target);
        i.addFlags(Intent.FLAG_ACTIVITY_REORDER_TO_FRONT);
        activity.startActivity(i);
        activity.overridePendingTransition(0, 0);
    }

    private static void highlight(Activity a, View bar, int tab) {
        int[] items = {R.id.tab_print, R.id.tab_jobs, R.id.tab_device};
        int[] icons = {R.id.tab_print_icon, R.id.tab_jobs_icon, R.id.tab_device_icon};
        int[] labels = {R.id.tab_print_label, R.id.tab_jobs_label, R.id.tab_device_label};
        int on = a.getColor(R.color.brand);
        int off = a.getColor(R.color.text_faint);
        for (int i = 0; i < items.length; i++) {
            boolean selected = i == tab;
            ImageView icon = bar.findViewById(icons[i]);
            icon.setColorFilter(selected ? on : off);
            TextView label = bar.findViewById(labels[i]);
            label.setTextColor(selected ? on : off);
            label.setTypeface(null, selected ? android.graphics.Typeface.BOLD
                    : android.graphics.Typeface.NORMAL);
        }
    }
}
