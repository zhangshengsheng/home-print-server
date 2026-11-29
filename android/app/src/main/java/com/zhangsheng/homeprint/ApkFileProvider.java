package com.zhangsheng.homeprint;

import android.content.ContentProvider;
import android.content.ContentValues;
import android.database.Cursor;
import android.net.Uri;
import android.os.ParcelFileDescriptor;

import java.io.File;
import java.io.FileNotFoundException;

/**
 * 轻量 FileProvider（无 androidx 依赖）：把 App 私有目录中的文件临时授权给系统读取。
 * - apk/<name>     → getExternalFilesDir("apk")/update/ 下的 APK（安装更新用）
 * - backup/<name>  → getExternalFilesDir("backups") 下的打印备份（预览/分享用）
 * 仅允许白名单目录内的单个文件名，拒绝路径穿越。
 */
public class ApkFileProvider extends ContentProvider {
    public static final String AUTHORITY = "com.zhangsheng.homeprint.fileprovider";
    public static final String APK_NAME = "home-print.apk";
    public static final String PATH_APK = "apk";
    public static final String PATH_BACKUP = "backup";

    public static Uri apkUri() {
        return new Uri.Builder().scheme("content").authority(AUTHORITY)
                .appendPath(PATH_APK).appendPath(APK_NAME).build();
    }

    public static Uri backupUri(String fileName) {
        return new Uri.Builder().scheme("content").authority(AUTHORITY)
                .appendPath(PATH_BACKUP).appendPath(fileName).build();
    }

    @Override
    public boolean onCreate() {
        return true;
    }

    @Override
    public Cursor query(Uri uri, String[] projection, String selection,
                        String[] selectionArgs, String sortOrder) {
        return null;
    }

    @Override
    public String getType(Uri uri) {
        String name = uri.getLastPathSegment();
        if (name != null && name.toLowerCase().endsWith(".pdf")) return "application/pdf";
        if (name != null && (name.toLowerCase().endsWith(".png") || name.toLowerCase().endsWith(".jpg")
                || name.toLowerCase().endsWith(".jpeg"))) return "image/*";
        return "application/octet-stream";
    }

    @Override
    public Uri insert(Uri uri, ContentValues values) {
        return null;
    }

    @Override
    public int delete(Uri uri, String selection, String[] selectionArgs) {
        return 0;
    }

    @Override
    public int update(Uri uri, ContentValues values, String selection, String[] selectionArgs) {
        return 0;
    }

    @Override
    public ParcelFileDescriptor openFile(Uri uri, String mode) throws FileNotFoundException {
        java.util.List<String> segs = uri.getPathSegments();
        if (segs == null || segs.size() < 2) throw new FileNotFoundException("非法路径");
        String kind = segs.get(0);
        String name = segs.get(1);
        if (name == null || name.isEmpty() || name.contains("/") || name.contains("\\")
                || name.equals(".") || name.equals("..")) {
            throw new FileNotFoundException("非法文件名");
        }
        File file;
        if (PATH_APK.equals(kind)) {
            if (!APK_NAME.equals(name)) throw new FileNotFoundException("非法文件名");
            file = new File(new File(getContext().getExternalFilesDir("apk"), "update"), APK_NAME);
        } else if (PATH_BACKUP.equals(kind)) {
            file = new File(getContext().getExternalFilesDir("backups"), name);
        } else {
            throw new FileNotFoundException("未知类别");
        }
        if (!file.isFile()) throw new FileNotFoundException("文件不存在");
        return ParcelFileDescriptor.open(file, ParcelFileDescriptor.MODE_READ_ONLY);
    }
}
