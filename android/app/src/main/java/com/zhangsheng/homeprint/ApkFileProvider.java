package com.zhangsheng.homeprint;

import android.content.ContentProvider;
import android.content.ContentValues;
import android.database.Cursor;
import android.net.Uri;
import android.os.ParcelFileDescriptor;

import java.io.File;
import java.io.FileNotFoundException;

/**
 * 把 App 私有目录中的 APK 临时授权给系统安装器读取。
 * 自定义轻量实现，避免引入 androidx 依赖；仅允许单个固定文件名。
 */
public class ApkFileProvider extends ContentProvider {
    public static final String AUTHORITY = "com.zhangsheng.homeprint.fileprovider";
    private static final String APK_NAME = "home-print.apk";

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
        return "application/vnd.android.package-archive";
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
        String name = uri.getLastPathSegment();
        if (!APK_NAME.equals(name)) {
            throw new FileNotFoundException("非法文件名");
        }
        File dir = new File(getContext().getExternalFilesDir("apk"), "update");
        File file = new File(dir, APK_NAME);
        if (!file.isFile()) {
            throw new FileNotFoundException("APK 不存在");
        }
        return ParcelFileDescriptor.open(file, ParcelFileDescriptor.MODE_READ_ONLY);
    }
}
