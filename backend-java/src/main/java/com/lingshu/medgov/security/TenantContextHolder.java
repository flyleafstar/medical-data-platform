package com.lingshu.medgov.security;

/**
 * 基于 ThreadLocal 的多租户医院工作空间上下文持有器.
 * 请求结束时必须由 {@link TenantContextInterceptor#afterCompletion} 显式清理，防止线程池复用导致内存泄漏与跨院数据污染.
 */
public final class TenantContextHolder {

    public static final String TENANT_HEADER = "X-LingShu-Tenant";
    public static final String DEFAULT_TENANT_ID = "HOSP_FIRST_AFFILIATED";

    private static final ThreadLocal<String> TENANT_LOCAL = new ThreadLocal<>();

    private TenantContextHolder() {
    }

    public static void setTenantId(String tenantId) {
        if (tenantId == null || tenantId.isBlank()) {
            TENANT_LOCAL.set(DEFAULT_TENANT_ID);
            return;
        }
        TENANT_LOCAL.set(tenantId.trim());
    }

    public static String getTenantId() {
        String current = TENANT_LOCAL.get();
        return (current == null || current.isBlank()) ? DEFAULT_TENANT_ID : current;
    }

    public static void clear() {
        TENANT_LOCAL.remove();
    }
}
