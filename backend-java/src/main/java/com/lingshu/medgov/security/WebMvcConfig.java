package com.lingshu.medgov.security;

import org.springframework.context.annotation.Profile;

import cn.dev33.satoken.interceptor.SaInterceptor;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.context.annotation.Configuration;
import org.springframework.web.servlet.config.annotation.InterceptorRegistry;
import org.springframework.web.servlet.config.annotation.WebMvcConfigurer;

/**
 * Spring MVC 拦截器注册配置：保障多租户上下文解析清理与可选 Sa-Token 注解鉴权顺序执行.
 */
@Configuration
@Profile("legacy-demo")
public class WebMvcConfig implements WebMvcConfigurer {

    private final TenantContextInterceptor tenantContextInterceptor;
    private final boolean rbacEnforce;

    public WebMvcConfig(
            TenantContextInterceptor tenantContextInterceptor,
            @Value("${lingshu.security.rbac-enforce:false}") boolean rbacEnforce
    ) {
        this.tenantContextInterceptor = tenantContextInterceptor;
        this.rbacEnforce = rbacEnforce;
    }

    @Override
    public void addInterceptors(InterceptorRegistry registry) {
        registry.addInterceptor(tenantContextInterceptor)
                .addPathPatterns("/api/**")
                .excludePathPatterns("/error")
                .order(0);

        if (rbacEnforce) {
            registry.addInterceptor(new SaInterceptor())
                    .addPathPatterns("/api/**")
                    .excludePathPatterns("/error")
                    .order(1);
        }
    }
}
