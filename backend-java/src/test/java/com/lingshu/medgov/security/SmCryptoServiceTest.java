package com.lingshu.medgov.security;

import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;

import java.nio.charset.StandardCharsets;
import java.security.GeneralSecurityException;
import java.util.Base64;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertNotEquals;
import static org.junit.jupiter.api.Assertions.assertNotNull;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.junit.jupiter.api.Assertions.assertTrue;

class SmCryptoServiceTest {

    private SmCryptoService cryptoService;

    @BeforeEach
    void setUp() {
        cryptoService = new SmCryptoService("TEST_HOSP_SM3_SALT_2026");
    }

    @Test
    void hmacSm3ShouldBeDeterministicTrimWhitespaceAndIsolateBySalt() {
        String digestA = cryptoService.hmacSm3Hex("11010119800101001X");
        String digestTrimmed = cryptoService.hmacSm3Hex("  11010119800101001X  ");
        String digestDifferentId = cryptoService.hmacSm3Hex("110101198001010028");

        assertEquals(64, digestA.length());
        assertTrue(digestA.matches("^[0-9A-F]{64}$"));
        assertEquals(digestA, digestTrimmed);
        assertNotEquals(digestA, digestDifferentId);

        SmCryptoService anotherTenantCrypto = new SmCryptoService("OTHER_HOSP_SM3_SALT_2026");
        assertNotEquals(digestA, anotherTenantCrypto.hmacSm3Hex("11010119800101001X"));
    }

    @Test
    void sm3DigestShouldMatchGmt0004StandardVector() {
        String digest = cryptoService.sm3DigestHex("abc");
        assertEquals(
                "66C7F0F462EEEDD9D1F2D46BDC10E4E24167C4875CF2F7A2297DA02B8F4BA8E0",
                digest
        );
    }

    @Test
    void sm4GcmShouldEncryptAndDecryptRoundTripWithRandomIv() throws Exception {
        byte[] key = "0123456789ABCDEF".getBytes(StandardCharsets.UTF_8);
        String plainText = "患者姓名:张伟|住院号:ZY20260318001";

        String cipher1 = cryptoService.encryptSm4Gcm(plainText, key);
        String cipher2 = cryptoService.encryptSm4Gcm(plainText, key);

        assertNotNull(cipher1);
        assertNotEquals(cipher1, cipher2, "随机 12 字节 IV 应确保相同明文生成不同密文");
        assertEquals(plainText, cryptoService.decryptSm4Gcm(cipher1, key));
        assertEquals(plainText, cryptoService.decryptSm4Gcm(cipher2, key));

        String emptyCipher = cryptoService.encryptSm4Gcm("", key);
        assertEquals("", cryptoService.decryptSm4Gcm(emptyCipher, key));
    }

    @Test
    void sm4GcmShouldRejectInvalidKeyAndTamperedCiphertext() throws Exception {
        byte[] shortKey = "SHORT_KEY".getBytes(StandardCharsets.UTF_8);
        assertThrows(IllegalArgumentException.class, () -> cryptoService.encryptSm4Gcm("hello", shortKey));

        byte[] key = "0123456789ABCDEF".getBytes(StandardCharsets.UTF_8);
        byte[] wrongKey = "FEDCBA9876543210".getBytes(StandardCharsets.UTF_8);
        String cipher = cryptoService.encryptSm4Gcm("敏感身份证号", key);

        assertThrows(GeneralSecurityException.class, () -> cryptoService.decryptSm4Gcm(cipher, wrongKey));

        byte[] rawBytes = Base64.getDecoder().decode(cipher);
        rawBytes[rawBytes.length - 1] ^= 0x01;
        String tampered = Base64.getEncoder().encodeToString(rawBytes);
        assertThrows(GeneralSecurityException.class, () -> cryptoService.decryptSm4Gcm(tampered, key));
    }
}
