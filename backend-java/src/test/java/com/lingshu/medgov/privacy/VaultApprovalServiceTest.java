package com.lingshu.medgov.privacy;

import com.lingshu.medgov.security.SmCryptoService;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;

import java.time.Clock;
import java.time.Instant;
import java.time.ZoneId;
import java.time.ZoneOffset;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertNotEquals;
import static org.junit.jupiter.api.Assertions.assertNotNull;
import static org.junit.jupiter.api.Assertions.assertNull;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.junit.jupiter.api.Assertions.assertTrue;

class VaultApprovalServiceTest {

    private static final String TENANT = "HOSP_FIRST_AFFILIATED";

    private MutableClock clock;
    private VaultApprovalService service;

    @BeforeEach
    void setUp() {
        clock = new MutableClock(Instant.parse("2026-03-20T08:00:00Z"), ZoneOffset.UTC);
        service = new VaultApprovalService(new SmCryptoService("TEST_VAULT_SALT"), clock);
    }

    @Test
    void shouldRejectApplicantSelfApprovalAndDuplicateFirstApprover() {
        VaultApprovalService.VaultApprovalOrder created = service.createOrder(
                TENANT, "EMPI_8F3A91C201", "doc_zhang", "危急值临床回访", 30
        );
        assertEquals(VaultApprovalService.ApprovalStatus.PENDING_FIRST_APPROVAL, created.status());
        assertEquals(64, created.sm3AuditDigest().length());

        // 申请人自批必须拒绝
        assertThrows(IllegalStateException.class, () ->
                service.approve(TENANT, created.orderId(), "doc_zhang", "尝试自批")
        );

        // 首次审批人通过
        VaultApprovalService.VaultApprovalOrder firstApproved = service.approve(
                TENANT, created.orderId(), "officer_li", "初审核验通过"
        );
        assertEquals(VaultApprovalService.ApprovalStatus.PENDING_SECOND_APPROVAL, firstApproved.status());
        assertEquals("officer_li", firstApproved.firstApproverId());
        assertNull(firstApproved.accessToken());
        assertNotEquals(created.sm3AuditDigest(), firstApproved.sm3AuditDigest());

        // 申请人仍不能作为二次审批人
        assertThrows(IllegalStateException.class, () ->
                service.approve(TENANT, created.orderId(), "doc_zhang", "申请人尝试二次审批")
        );

        // 首次审批人同人重复二次审批必须拒绝
        assertThrows(IllegalStateException.class, () ->
                service.approve(TENANT, created.orderId(), "officer_li", "同人重复审批")
        );
        assertEquals(
                VaultApprovalService.ApprovalStatus.PENDING_SECOND_APPROVAL,
                service.getOrder(TENANT, created.orderId()).status()
        );
    }

    @Test
    void shouldIssueTimedTokenOnDualApprovalAndExpireAfterTtl() {
        VaultApprovalService.VaultApprovalOrder created = service.createOrder(
                TENANT, "EMPI_8F3A91C202", "doc_wang", "伦理审查身份复核", 15
        );
        VaultApprovalService.VaultApprovalOrder afterFirst = service.approve(
                TENANT, created.orderId(), "officer_a", "初审通过"
        );
        VaultApprovalService.VaultApprovalOrder active = service.approve(
                TENANT, created.orderId(), "officer_b", "复审通过"
        );

        assertEquals(VaultApprovalService.ApprovalStatus.APPROVED_ACTIVE, active.status());
        assertNotNull(active.accessToken());
        assertTrue(active.accessToken().startsWith("VLT_TK_"));
        assertEquals(64, active.tokenSm3Digest().length());
        assertEquals(Instant.parse("2026-03-20T08:15:00Z"), active.tokenExpiresAt());
        assertNotEquals(afterFirst.sm3AuditDigest(), active.sm3AuditDigest());

        assertTrue(service.verifyAccessToken(TENANT, created.orderId(), active.accessToken()));
        assertFalse(service.verifyAccessToken(TENANT, created.orderId(), "VLT_TK_WRONG"));
        assertFalse(service.verifyAccessToken("HOSP_OTHER", created.orderId(), active.accessToken()));

        // 已生效工单禁止第三次审批
        assertThrows(IllegalStateException.class, () ->
                service.approve(TENANT, created.orderId(), "officer_c", "重复审批")
        );

        // 推进 14 分钟仍有效
        clock.advanceMinutes(14);
        assertTrue(service.verifyAccessToken(TENANT, created.orderId(), active.accessToken()));

        // 推进到 15 分钟到达过期时刻 -> 自动转为 EXPIRED 且令牌失效
        clock.advanceMinutes(1);
        assertFalse(service.verifyAccessToken(TENANT, created.orderId(), active.accessToken()));
        VaultApprovalService.VaultApprovalOrder expired = service.getOrder(TENANT, created.orderId());
        assertEquals(VaultApprovalService.ApprovalStatus.EXPIRED, expired.status());
        assertNull(expired.accessToken());
        assertNotEquals(active.sm3AuditDigest(), expired.sm3AuditDigest());

        // 过期工单无法再撤回
        assertThrows(IllegalStateException.class, () ->
                service.revoke(TENANT, created.orderId(), "officer_a", "过期后撤回")
        );
    }

    @Test
    void shouldRevokeActiveOrderAndInvalidateTokenImmediately() {
        VaultApprovalService.VaultApprovalOrder created = service.createOrder(
                TENANT, "EMPI_8F3A91C203", "doc_zhao", "临床质控追溯", 60
        );
        service.approve(TENANT, created.orderId(), "officer_1", "一审通过");
        VaultApprovalService.VaultApprovalOrder active = service.approve(
                TENANT, created.orderId(), "officer_2", "二审通过"
        );
        String issuedToken = active.accessToken();
        assertTrue(service.verifyAccessToken(TENANT, created.orderId(), issuedToken));

        VaultApprovalService.VaultApprovalOrder revoked = service.revoke(
                TENANT, created.orderId(), "privacy_chief", "发现异常查询行为提前吊销"
        );
        assertEquals(VaultApprovalService.ApprovalStatus.REVOKED, revoked.status());
        assertNull(revoked.accessToken());
        assertEquals("privacy_chief", revoked.revokedBy());
        assertNotEquals(active.sm3AuditDigest(), revoked.sm3AuditDigest());
        assertFalse(service.verifyAccessToken(TENANT, created.orderId(), issuedToken));

        // 不可重复撤回或再次审批
        assertThrows(IllegalStateException.class, () ->
                service.revoke(TENANT, created.orderId(), "privacy_chief", "重复撤回")
        );
        assertThrows(IllegalStateException.class, () ->
                service.approve(TENANT, created.orderId(), "officer_3", "撤回后尝试审批")
        );
    }

    @Test
    void shouldEnforceTenantIsolationOnVaultOrders() {
        VaultApprovalService.VaultApprovalOrder order = service.createOrder(
                TENANT, "EMPI_8F3A91C204", "doc_a", "多中心审计", 20
        );

        assertThrows(IllegalArgumentException.class, () ->
                service.approve("HOSP_SECOND", order.orderId(), "officer_x", "跨租户审批")
        );
        assertThrows(IllegalArgumentException.class, () ->
                service.getOrder("HOSP_SECOND", order.orderId())
        );
    }

    private static final class MutableClock extends Clock {
        private Instant current;
        private final ZoneId zone;

        private MutableClock(Instant initial, ZoneId zone) {
            this.current = initial;
            this.zone = zone;
        }

        void advanceMinutes(long minutes) {
            this.current = this.current.plusSeconds(minutes * 60L);
        }

        @Override
        public ZoneId getZone() {
            return zone;
        }

        @Override
        public Clock withZone(ZoneId targetZone) {
            return new MutableClock(current, targetZone);
        }

        @Override
        public Instant instant() {
            return current;
        }
    }
}
