package com.lingshu.medgov.pilot;

import jakarta.annotation.PreDestroy;
import java.nio.ByteBuffer;
import java.nio.channels.FileChannel;
import java.nio.channels.FileLock;
import java.nio.charset.StandardCharsets;
import java.nio.file.*;
import java.nio.file.attribute.PosixFilePermissions;
import java.security.*;
import java.util.*;
import javax.crypto.*;
import javax.crypto.spec.*;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.stereotype.Component;

@Component
public class PilotFiles {
  private final Path base;
  private final byte[] key;
  private FileChannel lockChannel;
  private FileLock serviceLock;
  private final SecureRandom random = new SecureRandom();

  public PilotFiles(@Value("${pilot.data-dir}") String dir, @Value("${pilot.mode}") String mode) {
    try {
      base = Path.of(dir).toAbsolutePath().normalize();
      Files.createDirectories(base);
      lockChannel =
          FileChannel.open(
              base.resolve("service.lock"), StandardOpenOption.CREATE, StandardOpenOption.WRITE);
      serviceLock = lockChannel.tryLock();
      if (serviceLock == null) {
        lockChannel.close();
        throw new IllegalStateException("数据目录正在使用或备份，请停止另一个实例后重试");
      }
      // Check before the DataSource has a chance to create a new, empty account database.
      Path research = base.resolve("research");
      if (Files.exists(research, LinkOption.NOFOLLOW_LINKS)) {
        if (!Files.isDirectory(research, LinkOption.NOFOLLOW_LINKS))
          throw new IllegalStateException("科研目录不是本地目录，请恢复完整备份");
        try (var entries = Files.list(research)) {
          if (entries.findAny().isPresent()) {
            Path database = base.resolve("database.mv.db");
            if ("LOCAL_H2".equals(mode)
                && (!Files.isRegularFile(database, LinkOption.NOFOLLOW_LINKS)
                    || Files.size(database) == 0))
              throw new IllegalStateException("已有科研数据但缺少原单院账号库，请恢复同一份完整备份");
            if (!hasResearchDatabase())
              throw new IllegalStateException("科研目录缺少有效数据库，请恢复同一份完整备份");
          }
        }
      }
      Files.createDirectories(base.resolve("files"));
      Files.createDirectories(base.resolve("keys"));
      protect(base, true);
      protect(base.resolve("files"), true);
      protect(base.resolve("keys"), true);
      Path keyPath = base.resolve("keys/pilot.key");
      if (!Files.exists(keyPath)) {
        boolean priorFiles;
        try (var entries = Files.list(base.resolve("files"))) {
          priorFiles = entries.findAny().isPresent();
        }
        if (Files.exists(base.resolve("database.mv.db")) || priorFiles) {
          throw new IllegalStateException("已有数据但缺少密钥，请从完整备份恢复，禁止生成替代密钥");
        }
        byte[] generated = new byte[32];
        random.nextBytes(generated);
        try {
          Files.write(keyPath, generated, StandardOpenOption.CREATE_NEW);
        } catch (FileAlreadyExistsException ignored) {
        }
        protect(keyPath, false);
      }
      key = Files.readAllBytes(keyPath);
      if (key.length != 32) throw new IllegalStateException("本机密钥文件无效");
    } catch (Exception e) {
      close();
      throw new IllegalStateException("无法初始化试点文件目录与密钥: " + e.getMessage(), e);
    }
  }

  public boolean hasResearchDatabase() {
    Path database = base.resolve("research/research.sqlite3");
    try {
      return Files.isRegularFile(database, LinkOption.NOFOLLOW_LINKS) && Files.size(database) > 0;
    } catch (java.io.IOException e) {
      throw new IllegalStateException("无法检查科研数据库，请核对数据目录", e);
    }
  }

  @PreDestroy
  public void close() {
    try {
      if (serviceLock != null) serviceLock.release();
      if (lockChannel != null) lockChannel.close();
    } catch (Exception ignored) {
    }
  }

  public String fingerprint() {
    try {
      return HexFormat.of().formatHex(MessageDigest.getInstance("SHA-256").digest(key));
    } catch (Exception e) {
      throw new IllegalStateException(e);
    }
  }

  public void put(String id, byte[] bytes) {
    try {
      byte[] iv = new byte[12];
      random.nextBytes(iv);
      Cipher cipher = Cipher.getInstance("AES/GCM/NoPadding");
      cipher.init(
          Cipher.ENCRYPT_MODE, new SecretKeySpec(key, "AES"), new GCMParameterSpec(128, iv));
      byte[] encrypted = cipher.doFinal(bytes);
      Path p = path(id);
      Files.write(
          p,
          ByteBuffer.allocate(iv.length + encrypted.length).put(iv).put(encrypted).array(),
          StandardOpenOption.CREATE_NEW);
      protect(p, false);
    } catch (Exception e) {
      throw new IllegalStateException("文件保存失败", e);
    }
  }

  public byte[] get(String id) {
    try {
      byte[] bytes = Files.readAllBytes(path(id));
      Cipher cipher = Cipher.getInstance("AES/GCM/NoPadding");
      cipher.init(
          Cipher.DECRYPT_MODE,
          new SecretKeySpec(key, "AES"),
          new GCMParameterSpec(128, Arrays.copyOfRange(bytes, 0, 12)));
      return cipher.doFinal(Arrays.copyOfRange(bytes, 12, bytes.length));
    } catch (Exception e) {
      throw new PilotException(503, "源文件不可读取，请检查文件与密钥是否随数据库完整恢复");
    }
  }

  public void delete(String id) {
    try {
      Files.deleteIfExists(path(id));
    } catch (Exception ignored) {
    }
  }

  public String pseudonym(String scope, String value) {
    try {
      Mac m = Mac.getInstance("HmacSHA256");
      m.init(new SecretKeySpec(key, "HmacSHA256"));
      return scope.toUpperCase(Locale.ROOT)
          + "_"
          + HexFormat.of()
              .formatHex(m.doFinal((scope + "\u0000" + value).getBytes(StandardCharsets.UTF_8)))
              .substring(0, 32);
    } catch (Exception e) {
      throw new IllegalStateException(e);
    }
  }

  private Path path(String id) {
    if (!id.matches("[a-f0-9-]{36}")) throw PilotException.bad("文件标识无效");
    return base.resolve("files").resolve(id + ".csv.enc");
  }

  private static void protect(Path p, boolean directory) {
    try {
      Files.setPosixFilePermissions(
          p, PosixFilePermissions.fromString(directory ? "rwx------" : "rw-------"));
    } catch (UnsupportedOperationException ignored) {
    } catch (Exception e) {
      throw new IllegalStateException("无法设置文件权限", e);
    }
  }
}
