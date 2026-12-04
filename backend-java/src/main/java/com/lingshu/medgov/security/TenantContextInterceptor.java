package com.lingshu.medgov.security;

import jakarta.servlet.http.HttpServletRequest;
import jakarta.servlet.http.HttpServletResponse;
import org.springframework.stereotype.Component;
import org.springframework.web.servlet.HandlerInterceptor;

import java.util.regex.Pattern;

/**
 * 解析 HTTP 请求头 {@code X-LingShu-Tenant} 并绑定至当前线程租户上下文，
 * 在 {@code afterCompletion} 阶段无条件释放 ThreadLocal.
 */
@Component
public class TenantContextInterceptor implements HandlerInterceptor {

    private static final Pattern SAFE_TENANT_PATTERN = Pattern.compile("^[A-Za-z0-9_-]{2,64}$");

    @Override
    public boolean preHandle(HttpServletRequest request, HttpServletResponse response, Object handler) {
        String rawTenant = request.getHeader(TenantContextHolder.TENANT_HEADER);
        String resolvedTenant = resolveTenantId(rawTenant);
        TenantContextHolder.setTenantId(resolvedTenant);
        response.setHeader(TenantContextHolder.TENANT_HEADER, resolvedTenant);
        return true;
    }

    @Override
    public void afterCompletion(
            HttpServletRequest request,
            HttpServletResponse response,
            Object handler,
            Exception ex
    ) {
        TenantContextHolder.clear();
    }

    private String resolveTenantId(String rawTenant) {
        if (rawTenant == null || rawTenant.isBlank()) {
            return TenantContextHolder.DEFAULT_TENANT_ID;
        }
        String trimmed = rawTenant.trim();
        if (!SAFE_TENANT_PATTERN.matcher(trimmed).matches()) {
            throw new IllegalArgumentException("非法的租户标识头 " + TenantContextHolder.TENANT_HEADER + ": " + trimmed);
        }
        return trimmed;
    }
}
