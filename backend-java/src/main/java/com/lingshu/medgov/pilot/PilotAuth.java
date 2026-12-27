package com.lingshu.medgov.pilot;

import java.nio.charset.StandardCharsets;
import java.security.*;
import java.time.Instant;
import java.util.*;
import java.util.concurrent.ConcurrentHashMap;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.security.crypto.bcrypt.BCryptPasswordEncoder;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

@Service
public class PilotAuth {
  public record User(
      String id,
      String username,
      String displayName,
      String role,
      boolean enabled,
      String createdAt) {}

  public record Session(User user, String csrfToken, String token) {}

  private record Attempt(int count, long since) {}

  private final PilotStore db;
  private final BCryptPasswordEncoder password = new BCryptPasswordEncoder(12);
  private final SecureRandom random = new SecureRandom();
  private final Map<String, Attempt> attempts = new ConcurrentHashMap<>();
  private final String hospitalId, mode;
  private final boolean researchEnabled;

  public PilotAuth(
      PilotStore db,
      @Value("${pilot.hospital-id}") String hospitalId,
      @Value("${pilot.mode}") String mode,
      @Value("${pilot.research-enabled}") boolean researchEnabled) {
    this.db = db;
    this.hospitalId = hospitalId;
    this.mode = mode;
    this.researchEnabled = researchEnabled;
  }

  public Map<String, Object> status() {
    return Map.of("setupRequired", countUsers() == 0, "mode", mode, "researchEnabled", researchEnabled);
  }

  private int countUsers() {
    return Objects.requireNonNull(
        db.jdbc().queryForObject("SELECT COUNT(*) FROM pilot_users", Integer.class));
  }

  @Transactional
  public Session setup(String username, String rawPassword, String displayName) {
    db.jdbc()
        .queryForObject(
            "SELECT setting_value FROM pilot_settings WHERE name='setup_lock' FOR UPDATE",
            String.class);
    if (countUsers() != 0) throw PilotException.conflict("初始化已完成，请使用已有账号登录");
    User user = insertUser(username, rawPassword, displayName, "ADMIN");
    db.audit(user.id(), "SETUP", user.id(), "创建首个管理员；本地试点模式");
    return issue(user);
  }

  @Transactional
  public Session login(String username, String rawPassword) {
    if (username == null
        || username.length() > 64
        || rawPassword == null
        || rawPassword.getBytes(StandardCharsets.UTF_8).length > 72)
      throw new PilotException(401, "账号或密码不正确，或账号已停用");
    String key = username == null ? "" : username.trim().toLowerCase(Locale.ROOT);
    long now = System.currentTimeMillis();
    Attempt a = attempts.get(key);
    if (a != null && now - a.since() < 900000 && a.count() >= 10)
      throw new PilotException(429, "登录尝试过多，请15分钟后重试");
    var rows =
        db.jdbc()
            .query(
                "SELECT password_hash FROM pilot_users WHERE username=?",
                (r, n) -> r.getString(1),
                key);
    User user = findByUsername(key);
    boolean match =
        rawPassword != null && !rows.isEmpty() && password.matches(rawPassword, rows.get(0));
    if (!match || user == null || !user.enabled()) {
      attempts.compute(
          key,
          (k, old) ->
              old == null || now - old.since() > 900000
                  ? new Attempt(1, now)
                  : new Attempt(old.count() + 1, old.since()));
      db.audit("ANONYMOUS", "LOGIN_DENIED", "AUTH", "账号或密码不匹配");
      throw new PilotException(401, "账号或密码不正确，或账号已停用");
    }
    attempts.remove(key);
    db.audit(user.id(), "LOGIN", user.id(), "登录成功");
    return issue(user);
  }

  private Session issue(User user) {
    String token = randomToken(), csrf = randomToken();
    db.jdbc().update("DELETE FROM pilot_sessions WHERE expires_at<?", System.currentTimeMillis());
    db.jdbc()
        .update(
            "INSERT INTO pilot_sessions(token_hash,user_id,csrf_token,expires_at) VALUES(?,?,?,?)",
            digest(token),
            user.id(),
            csrf,
            System.currentTimeMillis() + 8 * 3600000L);
    return new Session(user, csrf, token);
  }

  public Session resolve(String token) {
    if (token == null || token.length() > 128) return null;
    var rows =
        db.jdbc()
            .query(
                "SELECT user_id,csrf_token FROM pilot_sessions WHERE token_hash=? AND expires_at>?",
                (r, n) -> new String[] {r.getString(1), r.getString(2)},
                digest(token),
                System.currentTimeMillis());
    if (rows.isEmpty()) return null;
    User u = getUser(rows.get(0)[0]);
    if (!u.enabled()) return null;
    return new Session(u, rows.get(0)[1], token);
  }

  @Transactional
  public void logout(Session session) {
    db.jdbc().update("DELETE FROM pilot_sessions WHERE token_hash=?", digest(session.token()));
    db.audit(session.user().id(), "LOGOUT", session.user().id(), "退出登录");
  }

  public Map<String, Object> view(Session s) {
    return Map.of(
        "user", s.user(), "csrfToken", s.csrfToken(), "hospitalId", hospitalId, "mode", mode);
  }

  public List<User> listUsers(User actor) {
    require(actor, "ADMIN");
    return db.jdbc()
        .query(
            "SELECT id,username,display_name,role,enabled,created_at FROM pilot_users ORDER BY"
                + " created_at",
            (r, n) ->
                new User(
                    r.getString(1),
                    r.getString(2),
                    r.getString(3),
                    r.getString(4),
                    r.getBoolean(5),
                    r.getString(6)));
  }

  @Transactional
  public User createUser(
      User actor, String username, String rawPassword, String displayName, String role) {
    require(actor, "ADMIN");
    User u = insertUser(username, rawPassword, displayName, role);
    db.audit(actor.id(), "USER_CREATE", u.id(), "角色 " + u.role());
    return u;
  }

  private User insertUser(String username, String rawPassword, String displayName, String role) {
    if (username == null || !username.matches("[A-Za-z0-9_][A-Za-z0-9_.-]{2,63}"))
      throw PilotException.bad("账号需为3–64位字母、数字、下划线、点或短横线");
    if (rawPassword == null
        || rawPassword.getBytes(StandardCharsets.UTF_8).length < 12
        || rawPassword.getBytes(StandardCharsets.UTF_8).length > 72
        || !rawPassword.matches("(?s).*[A-Za-z].*")
        || !rawPassword.matches("(?s).*\\d.*")) throw PilotException.bad("密码需为12–72字节，至少包含字母和数字");
    if (displayName == null || displayName.isBlank() || displayName.length() > 80)
      throw PilotException.bad("请填写1–80字显示名");
    if (!Set.of("ADMIN", "OPERATOR", "REVIEWER", "VIEWER").contains(role == null ? "" : role))
      throw PilotException.bad("账号角色不支持");
    String name = username.toLowerCase(Locale.ROOT);
    if (findByUsername(name) != null) throw PilotException.conflict("账号已存在");
    User u =
        new User(
            UUID.randomUUID().toString(),
            name,
            displayName.trim(),
            role,
            true,
            Instant.now().toString());
    db.jdbc()
        .update(
            "INSERT INTO"
                + " pilot_users(id,username,display_name,password_hash,role,enabled,created_at)"
                + " VALUES(?,?,?,?,?,TRUE,?)",
            u.id(),
            u.username(),
            u.displayName(),
            password.encode(rawPassword),
            role,
            u.createdAt());
    return u;
  }

  @Transactional
  public User disable(User actor, String id) {
    require(actor, "ADMIN");
    if (actor.id().equals(id)) throw PilotException.bad("不能停用当前账号");
    getUser(id);
    db.jdbc().update("UPDATE pilot_users SET enabled=FALSE WHERE id=?", id);
    db.jdbc().update("DELETE FROM pilot_sessions WHERE user_id=?", id);
    db.audit(actor.id(), "USER_DISABLE", id, "账号已停用，会话已失效");
    return getUser(id);
  }

  private User findByUsername(String name) {
    var list =
        db.jdbc()
            .query(
                "SELECT id,username,display_name,role,enabled,created_at FROM pilot_users WHERE"
                    + " username=?",
                (r, n) ->
                    new User(
                        r.getString(1),
                        r.getString(2),
                        r.getString(3),
                        r.getString(4),
                        r.getBoolean(5),
                        r.getString(6)),
                name);
    return list.isEmpty() ? null : list.get(0);
  }

  public User getUser(String id) {
    var list =
        db.jdbc()
            .query(
                "SELECT id,username,display_name,role,enabled,created_at FROM pilot_users WHERE"
                    + " id=?",
                (r, n) ->
                    new User(
                        r.getString(1),
                        r.getString(2),
                        r.getString(3),
                        r.getString(4),
                        r.getBoolean(5),
                        r.getString(6)),
                id);
    if (list.isEmpty()) throw new PilotException(401, "账号不存在或已停用");
    return list.get(0);
  }

  public static void require(User u, String... roles) {
    if (u == null) throw new PilotException(401, "请先登录");
    if (!Arrays.asList(roles).contains(u.role())) throw PilotException.forbidden("当前账号没有执行此操作的权限");
  }

  public String hospitalId() {
    return hospitalId;
  }

  private String randomToken() {
    byte[] b = new byte[32];
    random.nextBytes(b);
    return Base64.getUrlEncoder().withoutPadding().encodeToString(b);
  }

  public static String digest(String text) {
    try {
      return HexFormat.of()
          .formatHex(
              MessageDigest.getInstance("SHA-256").digest(text.getBytes(StandardCharsets.UTF_8)));
    } catch (Exception e) {
      throw new IllegalStateException(e);
    }
  }
}
