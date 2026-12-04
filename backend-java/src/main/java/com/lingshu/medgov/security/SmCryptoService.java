package com.lingshu.medgov.security;

import org.bouncycastle.crypto.digests.SM3Digest;
import org.bouncycastle.crypto.macs.HMac;
import org.bouncycastle.crypto.params.KeyParameter;
import org.bouncycastle.jce.provider.BouncyCastleProvider;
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

/**
 * 国密 SM3 不可逆伪匿名哈希与 SM4-GCM 敏感列加密服务 (满足医院等保三级与密评要求).
 */
@Service
public class SmCryptoService {

    static {
        if (Security.getProvider(BouncyCastleProvider.PROVIDER_NAME) == null) {
            Security.addProvider(new BouncyCastleProvider());
        }
    }

    @Value("${lingshu.security.sm3-hmac-salt}")
    private String sm3Salt;

    /**
     * 基于 HMAC-SM3 生成跨 HIS/LIS/PACS 一致的伪匿名患者主索引摘要.
     */
    public String hmacSm3Hex(String rawIdentifier) {
        HMac hmac = new HMac(new SM3Digest());
        hmac.init(new KeyParameter(sm3Salt.getBytes(StandardCharsets.UTF_8)));
        byte[] input = rawIdentifier.trim().getBytes(StandardCharsets.UTF_8);
        hmac.update(input, 0, input.length);
        byte[] out = new byte[hmac.getMacSize()];
        hmac.doFinal(out, 0);
        return HexFormat.of().withUpperCase().formatHex(out);
    }

    /**
     * 使用国密 SM4-GCM 加密院端 Mapping Vault 敏感字段或源库 JDBC 凭据.
     */
    public String encryptSm4Gcm(String plainText, byte[] key16Bytes) throws Exception {
        byte[] iv = new byte[12];
        new SecureRandom().nextBytes(iv);
        Cipher cipher = Cipher.getInstance("SM4/GCM/NoPadding", BouncyCastleProvider.PROVIDER_NAME);
        cipher.init(Cipher.ENCRYPT_MODE, new SecretKeySpec(key16Bytes, "SM4"), new GCMParameterSpec(128, iv));
        byte[] cipherBytes = cipher.doFinal(plainText.getBytes(StandardCharsets.UTF_8));
        byte[] combined = new byte[iv.length + cipherBytes.length];
        System.arraycopy(iv, 0, combined, 0, iv.length);
        System.arraycopy(cipherBytes, 0, combined, iv.length, cipherBytes.length);
        return Base64.getEncoder().encodeToString(combined);
    }
}
