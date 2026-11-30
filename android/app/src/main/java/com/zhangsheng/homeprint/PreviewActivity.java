package com.zhangsheng.homeprint;

import android.app.Activity;
import android.content.Intent;
import android.graphics.Bitmap;
import android.graphics.BitmapFactory;
import android.graphics.Color;
import android.graphics.pdf.PdfRenderer;
import android.net.Uri;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.os.ParcelFileDescriptor;
import android.text.method.ScrollingMovementMethod;
import android.view.View;
import android.widget.Button;
import android.widget.ProgressBar;
import android.widget.TextView;

import android.widget.Toast;

import org.json.JSONObject;

import java.io.ByteArrayOutputStream;
import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.InputStream;
import java.io.OutputStream;

/**
 * 页面内预览：PDF 用系统 PdfRenderer 逐页渲染成位图，图片直接解码，文本直接显示。
 * 不走 Intent.ACTION_VIEW，因此不会跳到系统 PDF 阅读器或相册。
 * 两种模式：仅查看；打印确认（带 preview_id + sha256 进来，底部出现「确认打印」，
 * 确认后带 preview_id + preview_sha256 提交 /api/print）。
 */
public class PreviewActivity extends Activity {
    public static final String EXTRA_URI = "preview_uri";
    public static final String EXTRA_PATH = "preview_path";
    public static final String EXTRA_NAME = "preview_name";
    /** 服务端预览模式：直接拉取统一预览引擎渲染好的页面图片，不经本地 PdfRenderer */
    public static final String EXTRA_PID = "preview_pid";
    public static final String EXTRA_PAGES = "preview_pages";
    /** 打印确认模式：服务端预览响应里的 document 哈希与打印参数 */
    public static final String EXTRA_SHA256 = "preview_sha256";
    public static final String EXTRA_PRINT_PARAMS = "preview_print_params";
    public static final String EXTRA_CONFIRM_PRINT = "preview_confirm_print";

    private final Handler main = new Handler(Looper.getMainLooper());
    private ApiClient api;
    private ZoomableImageView image;
    private TextView tvName, tvPage, tvHint, tvText, tvClose;
    private ProgressBar loading;
    private View pageBar;
    private Button btnPrev, btnNext, btnConfirm;

    private Uri uri;
    private String path, name;
    private String serverPid;
    private boolean confirmPrint;
    private String confirmSha256, confirmParams;
    private boolean submitting;
    private ParcelFileDescriptor pfd;
    private PdfRenderer renderer;
    private int pageIndex = 0;
    private int pageCount = 0;

    @Override
    protected void onCreate(Bundle saved) {
        super.onCreate(saved);
        setContentView(R.layout.activity_preview);
        // 预览是深色沉浸背景，状态栏跟着走，避免白底割裂
        getWindow().setStatusBarColor(Color.parseColor("#0B1220"));
        getWindow().getDecorView().setSystemUiVisibility(0);
        image = findViewById(R.id.pv_image);
        tvName = findViewById(R.id.pv_name);
        tvPage = findViewById(R.id.pv_page);
        tvHint = findViewById(R.id.pv_hint);
        tvText = findViewById(R.id.pv_text);
        tvClose = findViewById(R.id.pv_close);
        loading = findViewById(R.id.pv_loading);
        pageBar = findViewById(R.id.pv_pagebar);
        btnPrev = findViewById(R.id.pv_prev);
        btnNext = findViewById(R.id.pv_next);

        uri = getIntent().getParcelableExtra(EXTRA_URI);
        path = getIntent().getStringExtra(EXTRA_PATH);
        name = getIntent().getStringExtra(EXTRA_NAME);
        serverPid = getIntent().getStringExtra(EXTRA_PID);
        pageCount = getIntent().getIntExtra(EXTRA_PAGES, 0);
        confirmPrint = getIntent().getBooleanExtra(EXTRA_CONFIRM_PRINT, false);
        confirmSha256 = getIntent().getStringExtra(EXTRA_SHA256);
        confirmParams = getIntent().getStringExtra(EXTRA_PRINT_PARAMS);
        if (name == null && path != null) name = new File(path).getName();
        tvName.setText(name == null ? "预览" : name);
        api = new ApiClient(this);

        tvClose.setOnClickListener(v -> finish());
        tvText.setMovementMethod(new ScrollingMovementMethod());
        btnPrev.setOnClickListener(v -> renderPage(pageIndex - 1));
        btnNext.setOnClickListener(v -> renderPage(pageIndex + 1));
        btnConfirm = findViewById(R.id.pv_confirm);
        if (confirmPrint) {
            // 打印确认模式：底部出现「确认打印」，提交后带结果返回
            btnConfirm.setVisibility(View.VISIBLE);
            btnConfirm.setOnClickListener(v -> submitConfirmedPrint());
        }

        load();
    }

    private void load() {
        loading.setVisibility(View.VISIBLE);
        // 服务端预览模式：页面图在 NAS 上渲染，这里只按页码拉图
        if (serverPid != null && !serverPid.isEmpty() && pageCount > 0) {
            renderServerPage(0);
            return;
        }
        new Thread(() -> {
            try {
                File local = ensureLocalFile();
                String kind = kindOf(name != null ? name : local.getName(), uri == null ? "" : String.valueOf(getContentResolver().getType(uri)));
                if ("image".equals(kind)) {
                    Bitmap bmp = decodeImage(local);
                    main.post(() -> showBitmap(bmp));
                } else if ("pdf".equals(kind)) {
                    openPdf(local);
                } else if ("text".equals(kind)) {
                    String text = readText(local);
                    main.post(() -> {
                        loading.setVisibility(View.GONE);
                        tvText.setText(text);
                        tvText.setVisibility(View.VISIBLE);
                        image.setVisibility(View.GONE);
                    });
                } else {
                    main.post(() -> showHint("这个格式（Word / Excel / PPT 等）暂不支持页面内预览。\n\n"
                            + "可以先在电脑上转成 PDF 再打印，或直接提交打印。"));
                }
            } catch (Throwable t) {
                main.post(() -> showHint("预览失败：" + t.getMessage()));
            }
        }).start();
    }

    private void showBitmap(Bitmap bmp) {
        loading.setVisibility(View.GONE);
        if (bmp == null) {
            showHint("图片解码失败");
            return;
        }
        image.setImageBitmap(bmp);
    }

    private void showHint(String text) {
        loading.setVisibility(View.GONE);
        pageBar.setVisibility(View.GONE);
        image.setVisibility(View.GONE);
        tvHint.setText(text);
        tvHint.setVisibility(View.VISIBLE);
    }

    // ---------------- PDF ----------------

    private void openPdf(File file) throws Exception {
        pfd = ParcelFileDescriptor.open(file, ParcelFileDescriptor.MODE_READ_ONLY);
        renderer = new PdfRenderer(pfd);
        pageCount = renderer.getPageCount();
        main.post(() -> {
            loading.setVisibility(View.GONE);
            pageBar.setVisibility(pageCount > 1 ? View.VISIBLE : View.GONE);
            renderPage(0);
        });
    }

    private void renderPage(int index) {
        if (serverPid != null && !serverPid.isEmpty()) {
            renderServerPage(index);
            return;
        }
        if (renderer == null || pageCount == 0) return;
        pageIndex = Math.max(0, Math.min(index, pageCount - 1));
        tvPage.setText((pageIndex + 1) + " / " + pageCount);
        btnPrev.setEnabled(pageIndex > 0);
        btnNext.setEnabled(pageIndex < pageCount - 1);
        btnPrev.setAlpha(pageIndex > 0 ? 1f : 0.4f);
        btnNext.setAlpha(pageIndex < pageCount - 1 ? 1f : 0.4f);
        loading.setVisibility(View.VISIBLE);
        final int target = pageIndex;
        new Thread(() -> {
            try {
                Bitmap bmp;
                synchronized (this) {
                    PdfRenderer.Page page = renderer.openPage(target);
                    // 2 倍宽渲染，放大后仍清晰；上限 1400px 控制内存
                    int w = Math.min(1400, Math.max(720, page.getWidth() * 2));
                    int h = Math.max(1, (int) ((float) w * page.getHeight() / page.getWidth()));
                    bmp = Bitmap.createBitmap(w, h, Bitmap.Config.ARGB_8888);
                    bmp.eraseColor(Color.WHITE);
                    page.render(bmp, null, null, PdfRenderer.Page.RENDER_MODE_FOR_DISPLAY);
                    page.close();
                }
                final Bitmap out = bmp;
                main.post(() -> {
                    // 连点翻页时，晚到的旧页面直接丢弃
                    if (target != pageIndex) return;
                    image.clearBitmap();
                    image.setImageBitmap(out);
                    loading.setVisibility(View.GONE);
                    tvHint.setVisibility(View.GONE);
                    tvText.setVisibility(View.GONE);
                    image.setVisibility(View.VISIBLE);
                });
            } catch (Throwable t) {
                main.post(() -> {
                    loading.setVisibility(View.GONE);
                    tvHint.setText("这一页渲染失败：" + t.getMessage());
                    tvHint.setVisibility(View.VISIBLE);
                });
            }
        }).start();
    }

    // ---------------- 服务端页图（备份预览等） ----------------

    private void renderServerPage(int index) {
        pageCount = Math.max(pageCount, 1);
        pageIndex = Math.max(0, Math.min(index, pageCount - 1));
        tvPage.setText((pageIndex + 1) + " / " + pageCount);
        btnPrev.setEnabled(pageIndex > 0);
        btnNext.setEnabled(pageIndex < pageCount - 1);
        btnPrev.setAlpha(pageIndex > 0 ? 1f : 0.4f);
        btnNext.setAlpha(pageIndex < pageCount - 1 ? 1f : 0.4f);
        pageBar.setVisibility(pageCount > 1 ? View.VISIBLE : View.GONE);
        loading.setVisibility(View.VISIBLE);
        final int target = pageIndex;
        new Thread(() -> {
            try {
                byte[] png = api.downloadBytes("/api/preview/" + serverPid
                        + "/pages/" + (target + 1));
                BitmapFactory.Options opt = new BitmapFactory.Options();
                opt.inSampleSize = 1;
                Bitmap bmp = BitmapFactory.decodeByteArray(png, 0, png.length, opt);
                if (bmp == null) throw new IllegalStateException("页面图片解码失败");
                main.post(() -> {
                    if (target != pageIndex) return; // 连点翻页丢弃旧页
                    image.clearBitmap();
                    image.setImageBitmap(bmp);
                    loading.setVisibility(View.GONE);
                    tvHint.setVisibility(View.GONE);
                    tvText.setVisibility(View.GONE);
                    image.setVisibility(View.VISIBLE);
                });
            } catch (Throwable t) {
                final String msg = t.getMessage() == null ? t.toString() : t.getMessage();
                main.post(() -> {
                    loading.setVisibility(View.GONE);
                    tvHint.setText("第 " + (target + 1) + " 页加载失败：" + msg
                            + "\n\n可在备份列表重试，或改用下载后本地预览。");
                    tvHint.setVisibility(View.VISIBLE);
                });
            }
        }).start();
    }

    // ---------------- 打印确认 ----------------

    /** 确认打印：带 preview_id + preview_sha256 提交，服务端校验一致才打印。 */
    private void submitConfirmedPrint() {
        if (submitting || serverPid == null || serverPid.isEmpty()) return;
        submitting = true;
        btnConfirm.setEnabled(false);
        btnConfirm.setText("正在提交…");
        new Thread(() -> {
            try {
                JSONObject body = new JSONObject(confirmParams == null ? "{}" : confirmParams);
                body.put("type", "file");
                body.put("preview_id", serverPid);
                body.put("preview_sha256", confirmSha256 == null ? "" : confirmSha256);
                String jid = new JSONObject(api.request("/api/print", "POST", body))
                        .optString("job_id", "");
                main.post(() -> {
                    Toast.makeText(this, "提交成功 · 任务ID: "
                            + (jid.isEmpty() ? "未知" : jid), Toast.LENGTH_LONG).show();
                    setResult(RESULT_OK, new Intent().putExtra("job_id", jid));
                    finish();
                });
            } catch (Exception e) {
                main.post(() -> {
                    submitting = false;
                    btnConfirm.setEnabled(true);
                    btnConfirm.setText(R.string.confirm_print);
                    boolean mismatch = e instanceof ApiClient.ApiException
                            && "preview_mismatch".equals(((ApiClient.ApiException) e).errorCode);
                    Toast.makeText(this, mismatch
                            ? "预览与打印内容不一致，请重新预览"
                            : "提交失败：" + e.getMessage(), Toast.LENGTH_LONG).show();
                });
            }
        }).start();
    }

    // ---------------- 文件读取 ----------------

    /** path 优先；content:// 先复制到 cache，PdfRenderer 需要可随机读的文件描述符。 */
    private File ensureLocalFile() throws Exception {
        if (path != null && new File(path).exists()) return new File(path);
        if (uri == null) throw new IllegalStateException("没有可预览的文件");
        File dir = new File(getCacheDir(), "preview");
        if (!dir.exists()) dir.mkdirs();
        String suffix = ".bin";
        if (name != null && name.lastIndexOf('.') > 0) suffix = name.substring(name.lastIndexOf('.'));
        File out = new File(dir, "p" + Math.abs(uri.toString().hashCode()) + suffix);
        if (out.exists() && out.length() > 0) return out;
        try (InputStream in = openStream(uri); OutputStream os = new FileOutputStream(out)) {
            byte[] buf = new byte[64 * 1024];
            int n;
            while ((n = in.read(buf)) > 0) os.write(buf, 0, n);
        }
        return out;
    }

    private InputStream openStream(Uri u) throws Exception {
        if ("file".equals(u.getScheme())) {
            return new FileInputStream(new File(u.getPath()));
        }
        return getContentResolver().openInputStream(u);
    }

    private Bitmap decodeImage(File f) {
        BitmapFactory.Options probe = new BitmapFactory.Options();
        probe.inJustDecodeBounds = true;
        BitmapFactory.decodeFile(f.getAbsolutePath(), probe);
        int sample = 1;
        int maxSide = 2048;
        while (probe.outWidth / (sample * 2) >= maxSide || probe.outHeight / (sample * 2) >= maxSide) {
            sample *= 2;
        }
        BitmapFactory.Options opt = new BitmapFactory.Options();
        opt.inSampleSize = sample;
        return BitmapFactory.decodeFile(f.getAbsolutePath(), opt);
    }

    private String readText(File f) throws Exception {
        try (InputStream in = new FileInputStream(f)) {
            ByteArrayOutputStream bos = new ByteArrayOutputStream();
            byte[] buf = new byte[32 * 1024];
            int n;
            while ((n = in.read(buf)) > 0 && bos.size() < 256 * 1024) {
                bos.write(buf, 0, n);
            }
            String text = bos.toString("UTF-8");
            return text.length() > 40000 ? text.substring(0, 40000) + "\n\n…（内容过长，仅显示前 4 万字）" : text;
        }
    }

    static String kindOf(String name, String mime) {
        String n = name == null ? "" : name.toLowerCase();
        String m = mime == null ? "" : mime.toLowerCase();
        if (n.endsWith(".pdf") || m.contains("pdf")) return "pdf";
        if (m.startsWith("image/") || n.matches(".*\\.(png|jpe?g|gif|webp|bmp)$")) return "image";
        if (m.startsWith("text/") || n.matches(".*\\.(txt|md|csv|log|json|xml|ini|conf)$")) return "text";
        return "none";
    }

    /** 供其它页面直接跳转用。 */
    public static Intent intentForPath(Activity from, String absolutePath, String displayName) {
        Intent i = new Intent(from, PreviewActivity.class);
        i.putExtra(EXTRA_PATH, absolutePath);
        i.putExtra(EXTRA_NAME, displayName);
        return i;
    }

    /** 服务端页图模式：预览由 NAS 统一预览引擎渲染（如备份预览）。 */
    public static Intent intentForServer(Activity from, String previewId,
                                         int pageCount, String displayName) {
        Intent i = new Intent(from, PreviewActivity.class);
        i.putExtra(EXTRA_PID, previewId);
        i.putExtra(EXTRA_PAGES, pageCount);
        i.putExtra(EXTRA_NAME, displayName);
        return i;
    }

    public static Intent intentForUri(Activity from, Uri uri, String displayName) {
        Intent i = new Intent(from, PreviewActivity.class);
        i.putExtra(EXTRA_URI, uri);
        i.putExtra(EXTRA_NAME, displayName);
        return i;
    }

    /** 打印确认模式：展示服务端页图，确认后带 preview_id + preview_sha256 提交打印。 */
    public static Intent intentForPrintConfirm(Activity from, Uri uri, String displayName,
                                               String previewId, String sha256, int pages,
                                               JSONObject printParams) {
        Intent i = new Intent(from, PreviewActivity.class);
        i.putExtra(EXTRA_URI, uri);
        i.putExtra(EXTRA_NAME, displayName);
        i.putExtra(EXTRA_PID, previewId);
        i.putExtra(EXTRA_PAGES, pages);
        i.putExtra(EXTRA_SHA256, sha256);
        i.putExtra(EXTRA_PRINT_PARAMS, printParams == null ? "{}" : printParams.toString());
        i.putExtra(EXTRA_CONFIRM_PRINT, true);
        return i;
    }

    @Override
    protected void onDestroy() {
        // 与渲染线程互斥：避免渲染中把 renderer 关掉导致崩溃
        synchronized (this) {
            try {
                if (renderer != null) renderer.close();
                if (pfd != null) pfd.close();
            } catch (Exception ignored) {
            }
            renderer = null;
            pfd = null;
        }
        if (api != null) {
            api.shutdown();
        }
        super.onDestroy();
    }
}
