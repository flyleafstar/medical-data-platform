package com.lingshu.medgov.security;

import org.bouncycastle.crypto.digests.SM3Digest;
import org.bouncycastle.crypto.macs.HMac;
import org.bouncycastle.crypto.params.KeyParameter;
import org.bouncycastle.jce.provider.BouncyCastleProvider;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.stereotype.Service;

import javax.crypto.Cipher;
import javax.crypto.spec.GCMParameterSpec;
import javax.crypto.spec.SecretKeySpec;
import java.nio.charset.StandardCharsets;
import java.security.SecureRandom;
import java.security.Security;
import java.util.Base64;
import java.util.HexFormat;
import java.util.Objects;
import java.util.UUID;

/**
 * 国密 SM3 不可逆伪匿名哈希与 SM4-GCM 敏感列加密服务 (满足医院等保三级与密评要求).
 */
@Service
public class SmCryptoService {

    private static final String DEFAULT_SM3_SALT = "LINGSHU_SM3_DEFAULT_SALT";
    private static final int SM4_KEY_LENGTH_BYTES = 16;
    private static final int SM4_GCM_IV_LENGTH_BYTES = 12;
    private static final int SM4_GCM_TAG_LENGTH_BITS = 128;
    private static final int SM4_GCM_TAG_LENGTH_BYTES = SM4_GCM_TAG_LENGTH_BITS / 8;

    static {
        if (Security.getProvider(BouncyCastleProvider.PROVIDER_NAME) == null) {
            Security.addProvider(new BouncyCastleProvider());
        }
    }

    private final String sm3Salt;
    private final SecureRandom secureRandom = new SecureRandom();

    public SmCryptoService() {
        this(DEFAULT_SM3_SALT);
    }

    @Autowired
    public SmCryptoService(
            @Value("${lingshu.security.sm3-hmac-salt:" + DEFAULT_SM3_SALT + "}") String sm3Salt
    ) {
        this.sm3Salt = (sm3Salt == null || sm3Salt.isBlank()) ? DEFAULT_SM3_SALT : sm3Salt;
    }

    /**
     * 基于 HMAC-SM3 生成跨 HIS/LIS/PACS 一致的伪匿名患者主索引摘要.
     */
    public String hmacSm3Hex(String rawIdentifier) {
        Objects.requireNonNull(rawIdentifier, "rawIdentifier must not be null");
        HMac hmac = new HMac(new SM3Digest());
        hmac.init(new KeyParameter(sm3Salt.getBytes(StandardCharsets.UTF_8)));
        byte[] input = rawIdentifier.trim().getBytes(StandardCharsets.UTF_8);
        hmac.update(input, 0, input.length);
        byte[] out = new byte[hmac.getMacSize()];
        hmac.doFinal(out, 0);
        return HexFormat.of().withUpperCase().formatHex(out);
    }

    /**
     * 计算标准国密 SM3 摘要 (64 位大写十六进制), 用于审计链、Vault 存证与请求追踪摘要.
     */
    public String sm3DigestHex(String rawContent) {
        Objects.requireNonNull(rawContent, "rawContent must not be null");
        SM3Digest digest = new SM3Digest();
        byte[] input = rawContent.getBytes(StandardCharsets.UTF_8);
        digest.update(input, 0, input.length);
        byte[] out = new byte[digest.getDigestSize()];
        digest.doFinal(out, 0);
        return HexFormat.of().withUpperCase().formatHex(out);
    }

    /**
     * 生成绑定租户与操作动作的 SM3 链路追踪摘要 ID.
     */
    public String generateTraceId(String tenantId, String action) {
        String payload = (tenantId == null ? "" : tenantId)
                + "|" + (action == null ? "" : action)
                + "|" + System.nanoTime()
                + "|" + UUID.randomUUID();
        return sm3DigestHex(payload);
    }

    /**
     * 使用国密 SM4-GCM 加密院端 Mapping Vault 敏感字段或源库 JDBC 凭据.
     */
    public String encryptSm4Gcm(String plainText, byte[] key16Bytes) throws Exception {
        Objects.requireNonNull(plainText, "plainText must not be null");
        validateSm4Key(key16Bytes);
        byte[] iv = new byte[SM4_GCM_IV_LENGTH_BYTES];
        secureRandom.nextBytes(iv);
        Cipher cipher = Cipher.getInstance("SM4/GCM/NoPadding", BouncyCastleProvider.PROVIDER_NAME);
        cipher.init(
                Cipher.ENCRYPT_MODE,
                new SecretKeySpec(key16Bytes, "SM4"),
                new GCMParameterSpec(SM4_GCM_TAG_LENGTH_BITS, iv)
        );
        byte[] cipherBytes = cipher.doFinal(plainText.getBytes(StandardCharsets.UTF_8));
        byte[] combined = new byte[iv.length + cipherBytes.length];
        System.arraycopy(iv, 0, combined, 0, iv.length);
        System.arraycopy(cipherBytes, 0, combined, iv.length, cipherBytes.length);
        return Base64.getEncoder().encodeToString(combined);
    }

    /**
     * 解密由 {@link #encryptSm4Gcm(String, byte[])} 生成的国密 SM4-GCM Base64 密文.
     */
    public String decryptSm4Gcm(String cipherBase64, byte[] key16Bytes) throws Exception {
        Objects.requireNonNull(cipherBase64, "cipherBase64 must not be null");
        validateSm4Key(key16Bytes);
        byte[] combined = Base64.getDecoder().decode(cipherBase64);
        if (combined.length < SM4_GCM_IV_LENGTH_BYTES + SM4_GCM_TAG_LENGTH_BYTES) {
            throw new IllegalArgumentException("Invalid SM4-GCM ciphertext payload length");
        }
        byte[] iv = new byte[SM4_GCM_IV_LENGTH_BYTES];
        byte[] cipherBytes = new byte[combined.length - SM4_GCM_IV_LENGTH_BYTES];
        System.arraycopy(combined, 0, iv, 0, SM4_GCM_IV_LENGTH_BYTES);
        System.arraycopy(combined, SM4_GCM_IV_LENGTH_BYTES, cipherBytes, 0, cipherBytes.length);
        Cipher cipher = Cipher.getInstance("SM4/GCM/NoPadding", BouncyCastleProvider.PROVIDER_NAME);
        cipher.init(
                Cipher.DECRYPT_MODE,
                new SecretKeySpec(key16Bytes, "SM4"),
                new GCMParameterSpec(SM4_GCM_TAG_LENGTH_BITS, iv)
        );
        byte[] plainBytes = cipher.doFinal(cipherBytes);
        return new String(plainBytes, StandardCharsets.UTF_8);
    }

    private static void validateSm4Key(byte[] key16Bytes) {
        if (key16Bytes == null || key16Bytes.length != SM4_KEY_LENGTH_BYTES) {
            throw new IllegalArgumentException("SM4 key must be exactly 16 bytes");
        }
    }
}
