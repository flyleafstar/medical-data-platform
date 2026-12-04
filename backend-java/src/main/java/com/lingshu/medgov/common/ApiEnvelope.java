package com.lingshu.medgov.common;

/**
 * 平台统一 REST 响应信封，严格对齐前端 {@code ApiEnvelope<T>} 契约，并携带国密 SM3 追踪摘要.
 */
public record ApiEnvelope<T>(
        int code,
        String message,
        T data,
        String sm3TraceId
) {
    public static final int CODE_OK = 0;

    public static <T> ApiEnvelope<T> ok(T data, String traceId) {
        return new ApiEnvelope<>(CODE_OK, "OK", data, traceId);
    }

    public static <T> ApiEnvelope<T> fail(int code, String msg, String traceId) {
        return new ApiEnvelope<>(code, msg, null, traceId);
    }
}
