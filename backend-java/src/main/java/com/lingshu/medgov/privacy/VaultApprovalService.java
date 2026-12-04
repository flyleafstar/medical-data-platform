package com.lingshu.medgov.privacy;

import com.lingshu.medgov.security.SmCryptoService;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.stereotype.Service;

import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.security.SecureRandom;
import java.time.Clock;
import java.time.Instant;
import java.util.Base64;
import java.util.Comparator;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Objects;
import java.util.UUID;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.atomic.AtomicReference;

/**
 * 院端物理隔离 Mapping Vault 患者真实身份回溯双人审批状态机服务.
 * 状态机流转: PENDING_FIRST_APPROVAL -> PENDING_SECOND_APPROVAL -> APPROVED_ACTIVE -> EXPIRED / REVOKED.
 * 强校验：审批人不得与申请人相同、二次审批人不得与首次审批人相同，签发限时访问令牌并链式记录国密 SM3 审计摘要.
 */
@Service
public class VaultApprovalService {

    public static final int DEFAULT_TTL_MINUTES = 30;
    public static final int MIN_TTL_MINUTES = 1;
    public static final int MAX_TTL_MINUTES = 1440;

    public enum ApprovalStatus {
        PENDING_FIRST_APPROVAL,
        PENDING_SECOND_APPROVAL,
        APPROVED_ACTIVE,
        EXPIRED,
        REVOKED
    }

    public record VaultApprovalOrder(
            String orderId,
            String tenantId,
            String personId,
            String applicantId,
            String purpose,
            int ttlMinutes,
            ApprovalStatus status,
            String firstApproverId,
            Instant firstApprovedAt,
            String firstComment,
            String secondApproverId,
            Instant secondApprovedAt,
            String secondComment,
            String accessToken,
            String tokenSm3Digest,
            Instant tokenExpiresAt,
            String revokedBy,
            Instant revokedAt,
            String revokeReason,
            String sm3AuditDigest,
            Instant createdAt,
            Instant updatedAt
    ) {}

    private final SmCryptoService smCryptoService;
    private final Clock clock;
    private final SecureRandom secureRandom = new SecureRandom();
    private final Map<String, VaultApprovalOrder> orders = new ConcurrentHashMap<>();

    @Autowired
    public VaultApprovalService(SmCryptoService smCryptoService) {
        this(smCryptoService, Clock.systemUTC());
    }

    public VaultApprovalService(SmCryptoService smCryptoService, Clock clock) {
        this.smCryptoService = Objects.requireNonNull(smCryptoService, "smCryptoService must not be null");
        this.clock = Objects.requireNonNull(clock, "clock must not be null");
    }

    /**
     * 提交新的 Vault 身份重标识审批工单，初始进入 PENDING_FIRST_APPROVAL.
     */
    public VaultApprovalOrder createOrder(
            String tenantId,
            String personId,
            String applicantId,
            String purpose,
            Integer ttlMinutes
    ) {
        String cleanTenant = requireNonBlank(tenantId, "tenantId 不能为空");
        String cleanPerson = requireNonBlank(personId, "personId 不能为空");
        String cleanApplicant = requireNonBlank(applicantId, "applicantId 不能为空");
        String cleanPurpose = requireNonBlank(purpose, "申请事由 purpose 不能为空");
        int resolvedTtl = (ttlMinutes == null) ? DEFAULT_TTL_MINUTES : ttlMinutes;
        if (resolvedTtl < MIN_TTL_MINUTES || resolvedTtl > MAX_TTL_MINUTES) {
            throw new IllegalArgumentException(
                    "令牌有效时长 ttlMinutes 必须在 " + MIN_TTL_MINUTES + "~" + MAX_TTL_MINUTES + " 分钟之间");
        }

        Instant now = clock.instant();
        String orderId = "VLT_" + UUID.randomUUID().toString().replace("-", "").substring(0, 10).toUpperCase(Locale.ROOT);
        String digest = computeChainDigest(
                "GENESIS", cleanTenant, orderId, ApprovalStatus.PENDING_FIRST_APPROVAL, cleanApplicant, cleanPerson, now
        );

        VaultApprovalOrder order = new VaultApprovalOrder(
                orderId,
                cleanTenant,
                cleanPerson,
                cleanApplicant,
                cleanPurpose,
                resolvedTtl,
                ApprovalStatus.PENDING_FIRST_APPROVAL,
                null,
                null,
                null,
                null,
                null,
                null,
                null,
                null,
                null,
                null,
                null,
                null,
                digest,
                now,
                now
        );
        orders.put(orderId, order);
        return order;
    }

    /**
     * 执行双人审批推进：
     * - PENDING_FIRST_APPROVAL -> PENDING_SECOND_APPROVAL (校验审批人 != 申请人)
     * - PENDING_SECOND_APPROVAL -> APPROVED_ACTIVE (校验二次审批人 != 申请人 且 != 首次审批人，签发限时令牌)
     */
    public VaultApprovalOrder approve(String tenantId, String orderId, String approverId, String comment) {
        String cleanTenant = requireNonBlank(tenantId, "tenantId 不能为空");
        String cleanOrderId = requireNonBlank(orderId, "orderId 不能为空");
        String cleanApprover = requireNonBlank(approverId, "approverId 不能为空");
        String cleanComment = (comment == null) ? "" : comment.trim();

        AtomicReference<VaultApprovalOrder> resultRef = new AtomicReference<>();
        orders.compute(cleanOrderId, (key, current) -> {
            if (current == null || !current.tenantId().equals(cleanTenant)) {
                throw new IllegalArgumentException("未找到属于当前租户的审批工单: " + cleanOrderId);
            }
            Instant now = clock.instant();
            VaultApprovalOrder refreshed = refreshExpiration(current, now);

            if (refreshed.applicantId().equalsIgnoreCase(cleanApprover)) {
                throw new IllegalStateException("职责分离校验失败：审批人不能与申请人相同 (" + cleanApprover + ")");
            }

            if (refreshed.status() == ApprovalStatus.PENDING_FIRST_APPROVAL) {
                String nextDigest = computeChainDigest(
                        refreshed.sm3AuditDigest(),
                        cleanTenant,
                        cleanOrderId,
                        ApprovalStatus.PENDING_SECOND_APPROVAL,
                        cleanApprover,
                        cleanComment,
                        now
                );
                VaultApprovalOrder next = new VaultApprovalOrder(
                        refreshed.orderId(),
                        refreshed.tenantId(),
                        refreshed.personId(),
                        refreshed.applicantId(),
                        refreshed.purpose(),
                        refreshed.ttlMinutes(),
                        ApprovalStatus.PENDING_SECOND_APPROVAL,
                        cleanApprover,
                        now,
                        cleanComment,
                        null,
                        null,
                        null,
                        null,
                        null,
                        null,
                        null,
                        null,
                        null,
                        nextDigest,
                        refreshed.createdAt(),
                        now
                );
                resultRef.set(next);
                return next;
            }

            if (refreshed.status() == ApprovalStatus.PENDING_SECOND_APPROVAL) {
                if (refreshed.firstApproverId() != null
                        && refreshed.firstApproverId().equalsIgnoreCase(cleanApprover)) {
                    throw new IllegalStateException("双人审批校验失败：二次审批人不能与首次审批人相同 (" + cleanApprover + ")");
                }
                String issuedToken = issueSecureToken();
                String tokenDigest = smCryptoService.sm3DigestHex(issuedToken);
                Instant expiresAt = now.plusSeconds(refreshed.ttlMinutes() * 60L);
                String nextDigest = computeChainDigest(
                        refreshed.sm3AuditDigest(),
                        cleanTenant,
                        cleanOrderId,
                        ApprovalStatus.APPROVED_ACTIVE,
                        cleanApprover,
                        tokenDigest,
                        now
                );
                VaultApprovalOrder next = new VaultApprovalOrder(
                        refreshed.orderId(),
                        refreshed.tenantId(),
                        refreshed.personId(),
                        refreshed.applicantId(),
                        refreshed.purpose(),
                        refreshed.ttlMinutes(),
                        ApprovalStatus.APPROVED_ACTIVE,
                        refreshed.firstApproverId(),
                        refreshed.firstApprovedAt(),
                        refreshed.firstComment(),
                        cleanApprover,
                        now,
                        cleanComment,
                        issuedToken,
                        tokenDigest,
                        expiresAt,
                        null,
                        null,
                        null,
                        nextDigest,
                        refreshed.createdAt(),
                        now
                );
                resultRef.set(next);
                return next;
            }

            throw new IllegalStateException("当前工单状态 [" + refreshed.status() + "] 不允许执行审批操作");
        });
        return resultRef.get();
    }

    /**
     * 人工撤回审批单或提前吊销已生效的 Vault 限时访问令牌，流转至终态 REVOKED.
     */
    public VaultApprovalOrder revoke(String tenantId, String orderId, String operatorId, String reason) {
        String cleanTenant = requireNonBlank(tenantId, "tenantId 不能为空");
        String cleanOrderId = requireNonBlank(orderId, "orderId 不能为空");
        String cleanOperator = requireNonBlank(operatorId, "operatorId 不能为空");
        String cleanReason = requireNonBlank(reason, "撤回原因 reason 不能为空");

        AtomicReference<VaultApprovalOrder> resultRef = new AtomicReference<>();
        orders.compute(cleanOrderId, (key, current) -> {
            if (current == null || !current.tenantId().equals(cleanTenant)) {
                throw new IllegalArgumentException("未找到属于当前租户的审批工单: " + cleanOrderId);
            }
            Instant now = clock.instant();
            VaultApprovalOrder refreshed = refreshExpiration(current, now);
            if (refreshed.status() == ApprovalStatus.REVOKED) {
                throw new IllegalStateException("该审批工单已处于 REVOKED 状态，无需重复撤回");
            }
            if (refreshed.status() == ApprovalStatus.EXPIRED) {
                throw new IllegalStateException("该审批工单令牌已过期 (EXPIRED)，无法再执行撤回");
            }

            String nextDigest = computeChainDigest(
                    refreshed.sm3AuditDigest(),
                    cleanTenant,
                    cleanOrderId,
                    ApprovalStatus.REVOKED,
                    cleanOperator,
                    cleanReason,
                    now
            );
            VaultApprovalOrder revoked = new VaultApprovalOrder(
                    refreshed.orderId(),
                    refreshed.tenantId(),
                    refreshed.personId(),
                    refreshed.applicantId(),
                    refreshed.purpose(),
                    refreshed.ttlMinutes(),
                    ApprovalStatus.REVOKED,
                    refreshed.firstApproverId(),
                    refreshed.firstApprovedAt(),
                    refreshed.firstComment(),
                    refreshed.secondApproverId(),
                    refreshed.secondApprovedAt(),
                    refreshed.secondComment(),
                    null,
                    refreshed.tokenSm3Digest(),
                    refreshed.tokenExpiresAt(),
                    cleanOperator,
                    now,
                    cleanReason,
                    nextDigest,
                    refreshed.createdAt(),
                    now
            );
            resultRef.set(revoked);
            return revoked;
        });
        return resultRef.get();
    }

    /**
     * 获取单条审批工单并自动刷新超时状态 (APPROVED_ACTIVE -> EXPIRED).
     */
    public VaultApprovalOrder getOrder(String tenantId, String orderId) {
        String cleanTenant = requireNonBlank(tenantId, "tenantId 不能为空");
        String cleanOrderId = requireNonBlank(orderId, "orderId 不能为空");

        VaultApprovalOrder updated = orders.computeIfPresent(cleanOrderId, (key, current) ->
                refreshExpiration(current, clock.instant())
        );
        if (updated == null || !updated.tenantId().equals(cleanTenant)) {
            throw new IllegalArgumentException("未找到属于当前租户的审批工单: " + cleanOrderId);
        }
        return updated;
    }

    /**
     * 查询当前租户的所有审批工单，自动刷新已超时的活跃令牌状态.
     */
    public List<VaultApprovalOrder> listOrders(String tenantId, ApprovalStatus statusFilter) {
        String cleanTenant = requireNonBlank(tenantId, "tenantId 不能为空");
        Instant now = clock.instant();
        for (String key : List.copyOf(orders.keySet())) {
            orders.computeIfPresent(key, (id, current) ->
                    current.tenantId().equals(cleanTenant) ? refreshExpiration(current, now) : current
            );
        }
        return orders.values().stream()
                .filter(order -> order.tenantId().equals(cleanTenant))
                .filter(order -> statusFilter == null || order.status() == statusFilter)
                .sorted(Comparator.comparing(VaultApprovalOrder::createdAt).reversed())
                .toList();
    }

    /**
     * 校验限时访问令牌是否有效（归属租户匹配、状态为 APPROVED_ACTIVE、未过期且令牌常数时间比对通过）.
     */
    public boolean verifyAccessToken(String tenantId, String orderId, String candidateToken) {
        if (tenantId == null || orderId == null || candidateToken == null || candidateToken.isBlank()) {
            return false;
        }
        VaultApprovalOrder current = orders.computeIfPresent(orderId.trim(), (key, order) ->
                refreshExpiration(order, clock.instant())
        );
        if (current == null || !current.tenantId().equals(tenantId.trim())) {
            return false;
        }
        if (current.status() != ApprovalStatus.APPROVED_ACTIVE || current.accessToken() == null) {
            return false;
        }
        return MessageDigest.isEqual(
                current.accessToken().getBytes(StandardCharsets.UTF_8),
                candidateToken.trim().getBytes(StandardCharsets.UTF_8)
        );
    }

    private VaultApprovalOrder refreshExpiration(VaultApprovalOrder order, Instant now) {
        if (order.status() == ApprovalStatus.APPROVED_ACTIVE
                && order.tokenExpiresAt() != null
                && !now.isBefore(order.tokenExpiresAt())) {
            String nextDigest = computeChainDigest(
                    order.sm3AuditDigest(),
                    order.tenantId(),
                    order.orderId(),
                    ApprovalStatus.EXPIRED,
                    "SYSTEM_TTL_GUARD",
                    String.valueOf(order.tokenExpiresAt()),
                    now
            );
            return new VaultApprovalOrder(
                    order.orderId(),
                    order.tenantId(),
                    order.personId(),
                    order.applicantId(),
                    order.purpose(),
                    order.ttlMinutes(),
                    ApprovalStatus.EXPIRED,
                    order.firstApproverId(),
                    order.firstApprovedAt(),
                    order.firstComment(),
                    order.secondApproverId(),
                    order.secondApprovedAt(),
                    order.secondComment(),
                    null,
                    order.tokenSm3Digest(),
                    order.tokenExpiresAt(),
                    order.revokedBy(),
                    order.revokedAt(),
                    order.revokeReason(),
                    nextDigest,
                    order.createdAt(),
                    now
            );
        }
        return order;
    }

    private String issueSecureToken() {
        byte[] randomBytes = new byte[24];
        secureRandom.nextBytes(randomBytes);
        return "VLT_TK_" + Base64.getUrlEncoder().withoutPadding().encodeToString(randomBytes);
    }

    private String computeChainDigest(
            String prevDigest,
            String tenantId,
            String orderId,
            ApprovalStatus status,
            String actorId,
            String detail,
            Instant timestamp
    ) {
        String payload = String.join("|",
                prevDigest,
                tenantId,
                orderId,
                status.name(),
                actorId,
                detail == null ? "" : detail,
                timestamp.toString()
        );
        return smCryptoService.sm3DigestHex(payload);
    }

    private static String requireNonBlank(String value, String message) {
        if (value == null || value.isBlank()) {
            throw new IllegalArgumentException(message);
        }
        return value.trim();
    }
}
