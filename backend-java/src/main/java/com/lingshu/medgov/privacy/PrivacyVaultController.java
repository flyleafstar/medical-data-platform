package com.lingshu.medgov.privacy;

import org.springframework.context.annotation.Profile;

import cn.dev33.satoken.annotation.SaCheckPermission;
import com.lingshu.medgov.common.ApiEnvelope;
import com.lingshu.medgov.security.RbacPermissionConfig;
import com.lingshu.medgov.security.SmCryptoService;
import com.lingshu.medgov.security.TenantContextHolder;
import jakarta.validation.Valid;
import jakarta.validation.constraints.Max;
import jakarta.validation.constraints.Min;
import jakarta.validation.constraints.NotBlank;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PathVariable;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.RequestBody;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RequestParam;
import org.springframework.web.bind.annotation.RestController;

import java.util.List;

/**
 * 院端物理隔离 Mapping Vault 双人审批控制面 API.
 */
@RestController
@RequestMapping("/api/v1/vault")
@Profile("legacy-demo")
public class PrivacyVaultController {

    private final VaultApprovalService vaultApprovalService;
    private final SmCryptoService smCryptoService;

    public PrivacyVaultController(
            VaultApprovalService vaultApprovalService,
            SmCryptoService smCryptoService
    ) {
        this.vaultApprovalService = vaultApprovalService;
        this.smCryptoService = smCryptoService;
    }

    public record CreateApprovalRequest(
            @NotBlank(message = "personId 不能为空") String personId,
            @NotBlank(message = "applicantId 不能为空") String applicantId,
            @NotBlank(message = "purpose 不能为空") String purpose,
            @Min(value = VaultApprovalService.MIN_TTL_MINUTES, message = "ttlMinutes 不能小于 1 分钟")
            @Max(value = VaultApprovalService.MAX_TTL_MINUTES, message = "ttlMinutes 不能超过 1440 分钟")
            Integer ttlMinutes
    ) {}

    public record ApproveOrderRequest(
            @NotBlank(message = "approverId 不能为空") String approverId,
            String comment
    ) {}

    public record RevokeOrderRequest(
            @NotBlank(message = "operatorId 不能为空") String operatorId,
            @NotBlank(message = "reason 不能为空") String reason
    ) {}

    /**
     * 查询当前租户下的 Vault 身份回溯双人审批单列表.
     */
    @GetMapping("/approvals")
    public ApiEnvelope<List<VaultApprovalService.VaultApprovalOrder>> listApprovals(
            @RequestParam(value = "status", required = false) VaultApprovalService.ApprovalStatus status
    ) {
        String tenantId = TenantContextHolder.getTenantId();
        List<VaultApprovalService.VaultApprovalOrder> orders = vaultApprovalService.listOrders(tenantId, status);
        return ApiEnvelope.ok(orders, smCryptoService.generateTraceId(tenantId, "VAULT_APPROVAL_LIST"));
    }

    /**
     * 创建新的 Vault 身份回溯审批单 (初始状态 PENDING_FIRST_APPROVAL).
     */
    @PostMapping("/approvals")
    public ApiEnvelope<VaultApprovalService.VaultApprovalOrder> createApproval(
            @Valid @RequestBody CreateApprovalRequest request
    ) {
        String tenantId = TenantContextHolder.getTenantId();
        VaultApprovalService.VaultApprovalOrder created = vaultApprovalService.createOrder(
                tenantId,
                request.personId(),
                request.applicantId(),
                request.purpose(),
                request.ttlMinutes()
        );
        return ApiEnvelope.ok(created, smCryptoService.generateTraceId(tenantId, "VAULT_APPROVAL_CREATE"));
    }

    /**
     * 执行首次或二次审批，双人校验通过后签发限时访问令牌并落链 SM3 摘要.
     */
    @PostMapping("/approvals/{orderId}/approve")
    @SaCheckPermission(RbacPermissionConfig.PERM_VAULT_APPROVE)
    public ApiEnvelope<VaultApprovalService.VaultApprovalOrder> approveOrder(
            @PathVariable("orderId") String orderId,
            @Valid @RequestBody ApproveOrderRequest request
    ) {
        String tenantId = TenantContextHolder.getTenantId();
        VaultApprovalService.VaultApprovalOrder updated = vaultApprovalService.approve(
                tenantId,
                orderId,
                request.approverId(),
                request.comment()
        );
        return ApiEnvelope.ok(updated, smCryptoService.generateTraceId(tenantId, "VAULT_APPROVAL_APPROVE"));
    }

    /**
     * 提前撤回审批单或吊销活跃的限时访问令牌.
     */
    @PostMapping("/approvals/{orderId}/revoke")
    @SaCheckPermission(RbacPermissionConfig.PERM_VAULT_APPROVE)
    public ApiEnvelope<VaultApprovalService.VaultApprovalOrder> revokeOrder(
            @PathVariable("orderId") String orderId,
            @Valid @RequestBody RevokeOrderRequest request
    ) {
        String tenantId = TenantContextHolder.getTenantId();
        VaultApprovalService.VaultApprovalOrder revoked = vaultApprovalService.revoke(
                tenantId,
                orderId,
                request.operatorId(),
                request.reason()
        );
        return ApiEnvelope.ok(revoked, smCryptoService.generateTraceId(tenantId, "VAULT_APPROVAL_REVOKE"));
    }
}
