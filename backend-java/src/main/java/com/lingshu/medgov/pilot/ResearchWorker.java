package com.lingshu.medgov.pilot;

import jakarta.annotation.PreDestroy;
import java.io.BufferedReader;
import java.io.IOException;
import java.net.URI;
import java.net.http.*;
import java.nio.charset.StandardCharsets;
import java.nio.file.*;
import java.security.SecureRandom;
import java.time.Duration;
import java.util.*;
import java.util.concurrent.*;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.boot.ApplicationArguments;
import org.springframework.boot.ApplicationRunner;
import org.springframework.context.annotation.DependsOn;
import org.springframework.core.annotation.Order;
import org.springframework.stereotype.Component;

/** One local Python worker per locked pilot data directory. No shared port or persistent token. */
@Component
@DependsOn("pilotFiles")
@Order(1)
public class ResearchWorker implements ApplicationRunner {
  private final boolean enabled;
  private final String python;
  private final Path script;
  private final Path data;
  private final String token;
  private final HttpClient client;
  private final PilotFiles files;
  private final PilotStore db;
  private Process child;
  private volatile int port;

  public ResearchWorker(
      PilotFiles files,
      PilotStore db,
      @Value("${pilot.research-enabled}") boolean enabled,
      @Value("${pilot.python}") String python,
      @Value("${pilot.research-script}") String script,
      @Value("${pilot.data-dir}") String data) {
    this.files = files;
    this.db = db;
    this.enabled = enabled;
    this.python = python;
    this.script = Path.of(script).toAbsolutePath().normalize();
    this.data = Path.of(data).toAbsolutePath().normalize();
    byte[] secret = new byte[32];
    new SecureRandom().nextBytes(secret);
    this.token = Base64.getUrlEncoder().withoutPadding().encodeToString(secret);
    client =
        HttpClient.newBuilder()
            .version(HttpClient.Version.HTTP_1_1)
            .proxy(HttpClient.Builder.NO_PROXY)
            .followRedirects(HttpClient.Redirect.NEVER)
            .connectTimeout(Duration.ofSeconds(3))
            .build();
  }

  boolean starting() {
    return enabled && port == 0;
  }

  @Override
  public void run(ApplicationArguments args) throws Exception {
    var paired = db.jdbc().queryForObject(
        "SELECT COUNT(*) FROM pilot_settings WHERE name='research_activated'", Integer.class);
    if (paired != null && paired > 0 && !files.hasResearchDatabase())
      throw new IllegalStateException("此单院工作台已使用科研库，现缺少科研数据库，请恢复同一份完整备份");
    if (!enabled) return;
    if (!Files.isRegularFile(script))
      throw new IllegalStateException("找不到科研库后台脚本，请从项目根目录运行或设置 PILOT_RESEARCH_SCRIPT");
    var builder =
        new ProcessBuilder(python, "-u", script.toString(), "--host", "127.0.0.1", "--port", "0");
    var env = builder.environment();
    // Do not pass unrelated environment credentials (e.g. hospital DB credentials) to Python.
    env.keySet().retainAll(Set.of("PATH", "HOME", "LANG", "LC_ALL", "TMPDIR", "TZ", "SYSTEMROOT",
        "PILOT_FEED_DIR", "PILOT_MAPPING_CONFIG"));
    env.put("RESEARCH_GATEWAY_TOKEN", token);
    env.put("RESEARCH_PILOT_BINDING", files.fingerprint());
    env.put("RESEARCH_PARENT_PID", Long.toString(ProcessHandle.current().pid()));
    env.put("RESEARCH_PORT", "0");
    env.put("PILOT_DATA_DIR", data.toString());
    builder.redirectError(ProcessBuilder.Redirect.INHERIT);
    child = builder.start();
    try {
      BufferedReader stdout = child.inputReader(StandardCharsets.UTF_8);
      FutureTask<String> firstLine = new FutureTask<>(stdout::readLine);
      Thread.startVirtualThread(firstLine);
      String ready = firstLine.get(30, TimeUnit.SECONDS);
      if (ready == null || !ready.matches("RESEARCH_READY [0-9]{1,5}"))
        throw new IllegalStateException("科研库未返回本机端口，请检查 Python 环境和数据目录");
      int bound = Integer.parseInt(ready.substring("RESEARCH_READY ".length()));
      if (bound < 1 || bound > 65535) throw new IllegalStateException("科研库端口无效");
      // Discard access logs, which may include query terms. Keep draining after the handshake.
      Thread.startVirtualThread(
          () -> {
            try (stdout) {
              stdout.transferTo(java.io.Writer.nullWriter());
            } catch (IOException ignored) {
              // Closing the child also closes the pipe.
            }
          });
      var health =
          client.send(
              local(bound, "health").timeout(Duration.ofSeconds(5)).GET().build(),
              HttpResponse.BodyHandlers.discarding());
      if (health.statusCode() != 200) throw new IllegalStateException("科研库身份或健康检查失败");
      if (!files.hasResearchDatabase()) throw new IllegalStateException("科研服务未创建持久化数据库");
      if (paired != null && paired == 0)
        db.jdbc().update(
            "INSERT INTO pilot_settings(name,setting_value) VALUES('research_activated','1')");
      port = bound;
    } catch (Exception e) {
      stopChild();
      throw new IllegalStateException("科研库未就绪，已取消启动。请检查 Python 环境与服务日志", e);
    }
  }

  private HttpRequest.Builder local(int boundPort, String relative) {
    return HttpRequest.newBuilder(URI.create("http://127.0.0.1:" + boundPort + "/api/v1/" + relative))
        .header("X-Research-Token", token)
        .timeout(Duration.ofMinutes(3));
  }

  HttpRequest.Builder request(String relative) {
    int activePort = port;
    if (activePort == 0 || !child.isAlive())
      throw new PilotException(503, "科研库服务不可用，请检查服务日志并重新启动");
    return local(activePort, relative);
  }

  HttpResponse<java.io.InputStream> send(HttpRequest request) {
    try {
      return client.send(request, HttpResponse.BodyHandlers.ofInputStream());
    } catch (InterruptedException e) {
      Thread.currentThread().interrupt();
      throw new PilotException(503, "科研库请求被中断，请刷新后确认状态");
    } catch (IOException e) {
      throw new PilotException(502, "科研库连接失败，请刷新确认状态后再决定是否重试");
    }
  }

  private void stopChild() {
    if (child == null || !child.isAlive()) return;
    child.destroy();
    try {
      if (!child.waitFor(20, TimeUnit.SECONDS)) child.destroyForcibly().waitFor();
    } catch (InterruptedException e) {
      child.destroyForcibly();
      Thread.currentThread().interrupt();
    }
  }

  @PreDestroy
  public void close() {
    port = 0;
    stopChild();
    client.shutdownNow();
  }
}
