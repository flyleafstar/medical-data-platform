package com.lingshu.medgov.pilot;

import org.springframework.boot.ApplicationArguments;
import org.springframework.boot.ApplicationRunner;
import org.springframework.core.annotation.Order;
import org.springframework.stereotype.Component;
import org.springframework.transaction.annotation.Transactional;
import org.springframework.transaction.support.TransactionSynchronization;
import org.springframework.transaction.support.TransactionSynchronizationManager;

/** Binds the database to its original crypto key and single-hospital identity. */
@Component
@Order(0)
public class PilotIntegrity implements ApplicationRunner {
  private final PilotStore db;
  private final PilotFiles files;
  private final PilotAuth auth;
  private volatile boolean ready;

  public boolean ready() {
    return ready;
  }

  public PilotIntegrity(PilotStore db, PilotFiles files, PilotAuth auth) {
    this.db = db;
    this.files = files;
    this.auth = auth;
  }

  @Override
  @Transactional
  public void run(ApplicationArguments args) {
    db.jdbc()
        .queryForObject(
            "SELECT setting_value FROM pilot_settings WHERE name='setup_lock' FOR UPDATE",
            String.class);
    bind("crypto_fingerprint", files.fingerprint(), "密钥与数据库不匹配，请恢复同一份完整备份");
    bind("hospital_id", auth.hospitalId(), "医院标识与已有数据库不一致，请勿改变已初始化工作区的医院标识");
    TransactionSynchronizationManager.registerSynchronization(
        new TransactionSynchronization() {
          @Override
          public void afterCommit() {
            ready = true;
          }
        });
  }

  private void bind(String name, String expected, String failure) {
    var existing =
        db.jdbc()
            .query(
                "SELECT setting_value FROM pilot_settings WHERE name=?",
                (rs, n) -> rs.getString(1),
                name);
    if (existing.isEmpty()) {
      Integer users = db.jdbc().queryForObject("SELECT COUNT(*) FROM pilot_users", Integer.class);
      Integer records =
          db.jdbc().queryForObject("SELECT COUNT(*) FROM pilot_objects", Integer.class);
      if (users == null || records == null || users > 0 || records > 0)
        throw new IllegalStateException("已有数据缺少完整性绑定记录，请先核对迁移或恢复来源");
      db.jdbc()
          .update("INSERT INTO pilot_settings(name,setting_value) VALUES(?,?)", name, expected);
    } else if (!existing.get(0).equals(expected)) throw new IllegalStateException(failure);
  }
}
