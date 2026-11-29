package com.zhangsheng.homeprint;

import android.content.Context;
import android.graphics.Bitmap;
import android.graphics.Matrix;
import android.graphics.drawable.BitmapDrawable;
import android.graphics.drawable.Drawable;
import android.util.AttributeSet;
import android.view.GestureDetector;
import android.view.MotionEvent;
import android.view.ScaleGestureDetector;
import android.widget.ImageView;

/**
 * 预览用图片控件：双指缩放、单指拖动、双击放大/复位。
 * 只用系统 API，不引入第三方缩放库。
 */
public class ZoomableImageView extends ImageView {
    private final Matrix matrix = new Matrix();
    private final float[] vals = new float[9];
    private final ScaleGestureDetector scaleDetector;
    private final GestureDetector gestureDetector;
    private float fitScale = 1f;
    private float minScale = 0.5f;
    private float maxScale = 6f;
    private float lastX, lastY;

    public ZoomableImageView(Context ctx) {
        this(ctx, null);
    }

    public ZoomableImageView(Context ctx, AttributeSet attrs) {
        super(ctx, attrs);
        setScaleType(ScaleType.MATRIX);

        scaleDetector = new ScaleGestureDetector(ctx, new ScaleGestureDetector.SimpleOnScaleGestureListener() {
            @Override
            public boolean onScale(ScaleGestureDetector d) {
                float cur = scale();
                if (cur <= 0f) return false;
                float factor = d.getScaleFactor();
                float target = cur * factor;
                // 夹在 [minScale, maxScale] 之间，避免缩到看不见或放到失真
                if (target < minScale) factor = minScale / cur;
                else if (target > maxScale) factor = maxScale / cur;
                matrix.postScale(factor, factor, d.getFocusX(), d.getFocusY());
                setImageMatrix(matrix);
                return true;
            }
        });

        gestureDetector = new GestureDetector(ctx, new GestureDetector.SimpleOnGestureListener() {
            @Override
            public boolean onDoubleTap(MotionEvent e) {
                float cur = scale();
                if (cur <= 0f) return false;
                float target = cur < fitScale * 1.6f ? Math.min(maxScale, fitScale * 2.6f) : fitScale;
                float factor = target / cur;
                matrix.postScale(factor, factor, e.getX(), e.getY());
                setImageMatrix(matrix);
                return true;
            }
        });
    }

    private float scale() {
        matrix.getValues(vals);
        return vals[Matrix.MSCALE_X];
    }

    @Override
    public void setImageBitmap(Bitmap bm) {
        super.setImageBitmap(bm);
        post(this::fit);
    }

    @Override
    public void setImageDrawable(Drawable drawable) {
        super.setImageDrawable(drawable);
        post(this::fit);
    }

    @Override
    protected void onSizeChanged(int w, int h, int oldw, int oldh) {
        super.onSizeChanged(w, h, oldw, oldh);
        fit();
    }

    /** 缩放到完整显示并居中，作为「复位」用。 */
    public void fit() {
        Drawable d = getDrawable();
        if (d == null || getWidth() == 0 || getHeight() == 0) return;
        int bw = d.getIntrinsicWidth();
        int bh = d.getIntrinsicHeight();
        if (bw <= 0 || bh <= 0) return;
        fitScale = Math.min((float) getWidth() / bw, (float) getHeight() / bh);
        minScale = fitScale * 0.9f;
        maxScale = fitScale * 6f;
        matrix.reset();
        matrix.postScale(fitScale, fitScale);
        matrix.postTranslate((getWidth() - bw * fitScale) / 2f, (getHeight() - bh * fitScale) / 2f);
        setImageMatrix(matrix);
    }

    /** 释放旧图，翻页时避免内存一路涨。先解除引用再回收，避免绘制中用到已回收位图。 */
    public void clearBitmap() {
        Drawable d = getDrawable();
        setImageDrawable(null);
        if (d instanceof BitmapDrawable) {
            Bitmap b = ((BitmapDrawable) d).getBitmap();
            if (b != null && !b.isRecycled()) b.recycle();
        }
    }

    @Override
    public boolean onTouchEvent(MotionEvent ev) {
        scaleDetector.onTouchEvent(ev);
        gestureDetector.onTouchEvent(ev);
        switch (ev.getActionMasked()) {
            case MotionEvent.ACTION_DOWN:
                lastX = ev.getX();
                lastY = ev.getY();
                break;
            case MotionEvent.ACTION_MOVE:
                // 双指缩放过程中不跟着拖动，否则焦点会飘
                if (!scaleDetector.isInProgress() && ev.getPointerCount() == 1) {
                    float x = ev.getX();
                    float y = ev.getY();
                    matrix.postTranslate(x - lastX, y - lastY);
                    setImageMatrix(matrix);
                    lastX = x;
                    lastY = y;
                }
                break;
            default:
                break;
        }
        return true;
    }
}
