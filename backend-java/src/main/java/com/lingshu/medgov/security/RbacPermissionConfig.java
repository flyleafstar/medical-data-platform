package com.lingshu.medgov.security;

import cn.dev33.satoken.stp.StpInterface;
import org.springframework.context.annotation.Configuration;

import java.util.ArrayList;
import java.util.Collection;
import java.util.Collections;
import java.util.LinkedHashMap;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Map;
import java.util.Objects;
import java.util.Set;
import java.util.concurrent.ConcurrentHashMap;

/**
 * 基于 Sa-Token 的医院多租户 RBAC 角色与细粒度权限矩阵配置.
 * 按三甲医院医疗数据治理职责分离原则，隔离数据工程、隐私合规、临床审核、审计追踪与租户管理员权限.
 */
@Configuration
public class RbacPermissionConfig implements StpInterface {

    // 平台标准角色常量
    public static final String ROLE_DATA_ENGINEER = "DATA_ENGINEER";
    public static final String ROLE_PRIVACY_OFFICER = "PRIVACY_OFFICER";
    public static final String ROLE_CLINICAL_REVIEWER = "CLINICAL_REVIEWER";
    public static final String ROLE_AUDITOR = "AUDITOR";
    public static final String ROLE_TENANT_ADMIN = "TENANT_ADMIN";

    // 平台标准权限码常量
    public static final String PERM_INGESTION_SYNC = "ingestion:sync";
    public static final String PERM_INGESTION_UPLOAD = "ingestion:upload";
    public static final String PERM_VAULT_APPROVE = "vault:approve";
    public static final String PERM_QC_MANAGE = "qc:manage";
    public static final String PERM_ARCHIVE_COMMIT = "archive:commit";
    public static final String PERM_ARCHIVE_REVOKE = "archive:revoke";

    private static final Map<String, List<String>> ROLE_PERMISSION_MATRIX;

    static {
        Map<String, List<String>> matrix = new LinkedHashMap<>();
        matrix.put(ROLE_DATA_ENGINEER, List.of(
                PERM_INGESTION_SYNC,
                PERM_INGESTION_UPLOAD,
                PERM_QC_MANAGE
        ));
        matrix.put(ROLE_PRIVACY_OFFICER, List.of(
                PERM_VAULT_APPROVE,
                PERM_ARCHIVE_REVOKE
        ));
        matrix.put(ROLE_CLINICAL_REVIEWER, List.of(
                PERM_QC_MANAGE,
                PERM_ARCHIVE_COMMIT
        ));
        matrix.put(ROLE_AUDITOR, List.of());
        matrix.put(ROLE_TENANT_ADMIN, List.of(
                PERM_INGESTION_SYNC,
                PERM_INGESTION_UPLOAD,
                PERM_VAULT_APPROVE,
                PERM_QC_MANAGE,
                PERM_ARCHIVE_COMMIT,
                PERM_ARCHIVE_REVOKE
        ));
        ROLE_PERMISSION_MATRIX = Collections.unmodifiableMap(matrix);
    }

    /**
     * 租户隔离的主体角色绑定表: key = "{tenantId}::{loginId}", value = 不可变角色列表.
     */
    private final Map<String, List<String>> tenantUserRoles = new ConcurrentHashMap<>();

    public void assignRoles(String tenantId, String loginId, Collection<String> roles) {
        Objects.requireNonNull(tenantId, "tenantId must not be null");
        Objects.requireNonNull(loginId, "loginId must not be null");
        Objects.requireNonNull(roles, "roles must not be null");

        List<String> validated = new ArrayList<>();
        for (String role : roles) {
            if (!ROLE_PERMISSION_MATRIX.containsKey(role)) {
                throw new IllegalArgumentException("未定义的平台角色: " + role);
            }
            if (!validated.contains(role)) {
                validated.add(role);
            }
        }
        tenantUserRoles.put(bindingKey(tenantId, loginId), List.copyOf(validated));
    }

    public List<String> getPermissionsForRole(String role) {
        return ROLE_PERMISSION_MATRIX.getOrDefault(role, List.of());
    }

    public Map<String, List<String>> getRolePermissionMatrix() {
        return ROLE_PERMISSION_MATRIX;
    }

    @Override
    public List<String> getPermissionList(Object loginId, String loginType) {
        List<String> roles = getRoleList(loginId, loginType);
        Set<String> perms = new LinkedHashSet<>();
        for (String role : roles) {
            perms.addAll(getPermissionsForRole(role));
        }
        return List.copyOf(perms);
    }

    @Override
    public List<String> getRoleList(Object loginId, String loginType) {
        if (loginId == null) {
            return List.of();
        }
        String key = bindingKey(TenantContextHolder.getTenantId(), String.valueOf(loginId));
        return tenantUserRoles.getOrDefault(key, List.of());
    }

    private static String bindingKey(String tenantId, String loginId) {
        return tenantId.trim() + "::" + loginId.trim();
    }
}
