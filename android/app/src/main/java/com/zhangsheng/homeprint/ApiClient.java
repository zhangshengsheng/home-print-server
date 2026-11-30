package com.zhangsheng.homeprint;

import org.json.JSONObject;

import java.io.BufferedReader;
import java.io.File;
import java.io.InputStream;
import java.io.InputStreamReader;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.util.concurrent.Callable;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.Future;
import java.util.concurrent.TimeUnit;

/**
 * HTTP 客户端：纯 HttpURLConnection，无第三方依赖。
 * 所有请求带 X-API-Key；POST/PUT 用 JSON；错误解析统一错误码。
 */
public class ApiClient {
    private final Config config;
    private final ExecutorService pool = Executors.newCachedThreadPool();

    public ApiClient(android.content.Context context) {
        this.config = new Config(context);
    }

    public Config getConfig() {
        return config;
    }

    /** 同步请求（应在子线程调用）。429 时按 Retry-After 退避后自动重试一次。 */
    public String request(String path, String method, JSONObject body) throws Exception {
        if (!config.isConfigured()) {
            throw new IllegalStateException("请先在设置中填写服务地址与密钥");
        }
        String urlStr = config.getUrl() + path;
        byte[] payload = body == null ? null : body.toString().getBytes(StandardCharsets.UTF_8);
        for (int attempt = 0; ; attempt++) {
            HttpURLConnection conn = (HttpURLConnection) new URL(urlStr).openConnection();
            conn.setRequestMethod(method);
            conn.setConnectTimeout(15000);
            conn.setReadTimeout(120000);
            conn.setRequestProperty("X-API-Key", config.getKey());
            conn.setRequestProperty("Content-Type", "application/json; charset=utf-8");
            conn.setDoInput(true);
            if (payload != null) {
                conn.setDoOutput(true);
                conn.setFixedLengthStreamingMode(payload.length);
                try (OutputStream os = conn.getOutputStream()) {
                    os.write(payload);
                    os.flush();
                }
            }

            int code;
            String response;
            try {
                code = conn.getResponseCode();
                InputStream is = code >= 400 ? conn.getErrorStream() : conn.getInputStream();
                response = is == null ? "" : readAll(is);
            } finally {
                conn.disconnect();
            }

            // 429 限流：服务端在处理前拒绝，重试不会重复提交；每请求最多退避重试一次，
            // 配合服务端突发桶把设备页 6 个并发请求平滑掉（远程直连时公网档突发小）。
            if (code == 429 && attempt == 0) {
                Thread.sleep(backoffMillis(conn));
                continue;
            }

            if (code >= 400) {
                try {
                    JSONObject err = new JSONObject(response).optJSONObject("error");
                    if (err != null) {
                        String c = err.optString("code", "");
                        String m = err.optString("message", "");
                        throw new ApiException(code, c, m);
                    }
                } catch (org.json.JSONException ignored) {
                }
                throw new ApiException(code, "http_error", "HTTP " + code + ": " + safe(response, 200));
            }
            return response;
        }
    }

    /** 读取 Retry-After 头（秒），缺省 2s，封顶 15s，避免超长等待卡住界面。 */
    private static long backoffMillis(HttpURLConnection conn) {
        String ra = conn.getHeaderField("Retry-After");
        long seconds = 2;
        if (ra != null) {
            try {
                seconds = Math.max(1, Long.parseLong(ra.trim()));
            } catch (NumberFormatException ignored) {
            }
        }
        return Math.min(seconds, 15) * 1000L;
    }

    /** 带进度的二进制下载（用于 APK 更新），应在子线程调用 */
    public void downloadToFile(String path, File dest, ProgressListener listener) throws Exception {
        if (!config.isConfigured()) {
            throw new IllegalStateException("请先在设置中填写服务地址与密钥");
        }
        HttpURLConnection conn = (HttpURLConnection) new URL(config.getUrl() + path).openConnection();
        conn.setRequestMethod("GET");
        conn.setConnectTimeout(15000);
        conn.setReadTimeout(180000);
        conn.setRequestProperty("X-API-Key", config.getKey());
        conn.setDoInput(true);
        try {
            int code = conn.getResponseCode();
            if (code >= 400) {
                InputStream es = conn.getErrorStream();
                String msg = es == null ? "" : readAll(es);
                throw new ApiException(code, "http_error", "HTTP " + code + ": " + safe(msg, 200));
            }
            long total = conn.getContentLengthLong();
            File parent = dest.getParentFile();
            if (parent != null && !parent.exists()) parent.mkdirs();
            try (InputStream is = conn.getInputStream();
                 java.io.FileOutputStream os = new java.io.FileOutputStream(dest)) {
                byte[] buf = new byte[8192];
                long done = 0;
                int n;
                while ((n = is.read(buf)) != -1) {
                    os.write(buf, 0, n);
                    done += n;
                    if (listener != null) {
                        listener.onProgress(total > 0 ? (int) (done * 100 / total) : 0, done, total);
                    }
                }
                os.flush();
            }
        } finally {
            conn.disconnect();
        }
    }

    public interface ProgressListener {
        void onProgress(int percent, long downloaded, long total);
    }

    /** 同步下载二进制内容（用于服务端预览页图片）；429 退避后自动重试一次。 */
    public byte[] downloadBytes(String path) throws Exception {
        if (!config.isConfigured()) {
            throw new IllegalStateException("请先在设置中填写服务地址与密钥");
        }
        for (int attempt = 0; ; attempt++) {
            HttpURLConnection conn = (HttpURLConnection) new URL(config.getUrl() + path).openConnection();
            conn.setRequestMethod("GET");
            conn.setConnectTimeout(15000);
            conn.setReadTimeout(60000);
            conn.setRequestProperty("X-API-Key", config.getKey());
            conn.setDoInput(true);
            try {
                int code = conn.getResponseCode();
                // 多页预览会连续拉取页图，429 时退避重试一次（finally 会断开连接）
                if (code == 429 && attempt == 0) {
                    long wait = backoffMillis(conn);
                    conn.disconnect();
                    Thread.sleep(wait);
                    continue;
                }
                InputStream is = code >= 400 ? conn.getErrorStream() : conn.getInputStream();
                if (code >= 400) {
                    String msg = is == null ? "" : readAll(is);
                    throw new ApiException(code, "http_error", "HTTP " + code + ": " + safe(msg, 200));
                }
                java.io.ByteArrayOutputStream bos = new java.io.ByteArrayOutputStream();
                byte[] buf = new byte[16 * 1024];
                int n;
                try (InputStream in = is) {
                    while ((n = in.read(buf)) > 0) {
                        bos.write(buf, 0, n);
                    }
                }
                return bos.toByteArray();
            } finally {
                conn.disconnect();
            }
        }
    }

    /** 异步请求：返回 Future，调用方用 Handler 切回 UI 线程 */
    public Future<String> requestAsync(final String path, final String method, final JSONObject body) {
        return pool.submit(new Callable<String>() {
            @Override
            public String call() throws Exception {
                return request(path, method, body);
            }
        });
    }

    public void shutdown() {
        pool.shutdownNow();
    }

    private static String readAll(InputStream is) throws Exception {
        BufferedReader br = new BufferedReader(new InputStreamReader(is, StandardCharsets.UTF_8));
        StringBuilder sb = new StringBuilder();
        String line;
        while ((line = br.readLine()) != null) sb.append(line).append('\n');
        br.close();
        return sb.toString();
    }

    private static String safe(String s, int max) {
        if (s == null) return "";
        return s.length() > max ? s.substring(0, max) : s;
    }

    public static class ApiException extends Exception {
        public final int httpCode;
        public final String errorCode;

        public ApiException(int httpCode, String errorCode, String message) {
            super(message);
            this.httpCode = httpCode;
            this.errorCode = errorCode;
        }

        @Override
        public String getMessage() {
            return "[" + httpCode + " " + errorCode + "] " + super.getMessage();
        }
    }

    /** 等待 Future 并在超时时中断（供 UI 线程等待，避免长期卡死） */
    public static String await(Future<String> f) throws Exception {
        try {
            return f.get(120, TimeUnit.SECONDS);
        } catch (java.util.concurrent.TimeoutException e) {
            f.cancel(true);
            throw new Exception("请求超时");
        }
    }
}
