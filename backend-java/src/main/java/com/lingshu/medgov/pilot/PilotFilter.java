package com.lingshu.medgov.pilot;

import com.fasterxml.jackson.databind.ObjectMapper;
import jakarta.servlet.*;
import jakarta.servlet.http.*;
import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.util.*;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.core.Ordered;
import org.springframework.core.annotation.Order;
import org.springframework.core.env.Environment;
import org.springframework.stereotype.Component;
import org.springframework.web.filter.OncePerRequestFilter;

@Component
@Order(Ordered.HIGHEST_PRECEDENCE + 1)
public class PilotFilter extends OncePerRequestFilter {
  private final PilotAuth auth;
  private final PilotStore db;
  private final ObjectMapper json;
  private final Set<String> origins;
  private final Environment env;
  private final PilotIntegrity integrity;
  private final ResearchGateway research;

  public PilotFilter(
      PilotAuth auth,
      PilotStore db,
      ObjectMapper json,
      @Value("${pilot.allowed-origins}") String origins,
      Environment env,
      PilotIntegrity integrity,
      ResearchGateway research) {
    this.auth = auth;
    this.db = db;
    this.json = json;
    this.origins = new HashSet<>(Arrays.asList(origins.split(",")));
    this.env = env;
    this.integrity = integrity;
    this.research = research;
  }

  @Override
  protected void doFilterInternal(
      HttpServletRequest req, HttpServletResponse res, FilterChain chain)
      throws ServletException, IOException {
    String path = req.getRequestURI();
    if (!path.startsWith("/api/")) {
      chain.doFilter(req, res);
      return;
    }
    res.setHeader("Cache-Control", "no-store");
    res.setHeader("X-Content-Type-Options", "nosniff");
    res.setHeader("Referrer-Policy", "no-referrer");
    try {
      if (path.startsWith("/api/v1")
          && !Arrays.asList(env.getActiveProfiles()).contains("legacy-demo"))
        throw new PilotException(404, "旧演示接口未启用，请使用单院试点入口");
      boolean researchPath = path.startsWith(ResearchGateway.PREFIX);
      if (!path.startsWith("/api/pilot/v1/") && !researchPath) {
        chain.doFilter(req, res);
        return;
      }
      if (!integrity.ready()) throw new PilotException(503, "数据完整性检查尚未完成，请稍后重试");
      if (research.starting()) throw new PilotException(503, "科研库正在启动，请稍后重试");
      boolean read = "GET".equals(req.getMethod());
      boolean protectedDownload = path.matches("/api/pilot/v1/exports/[^/]+/download")
          || (researchPath && (path.endsWith("/download") || path.endsWith("/export")));
      if (!read || protectedDownload) {
        String origin = req.getHeader("Origin");
        String own =
            req.getScheme()
                + "://"
                + req.getServerName()
                + ((req.getServerPort() == 80 || req.getServerPort() == 443)
                    ? ""
                    : ":" + req.getServerPort());
        if (origin != null && !origin.equals(own) && !origins.contains(origin))
          throw PilotException.forbidden("请求来源不受信任");
      }
      boolean publicPath =
          (read && path.equals("/api/pilot/v1/setup/status"))
              || ("POST".equals(req.getMethod())
                  && (path.equals("/api/pilot/v1/setup")
                      || path.equals("/api/pilot/v1/auth/login")));
      if (publicPath) {
        if (!read
            && (req.getContentType() == null
                || !req.getContentType().toLowerCase(Locale.ROOT).startsWith("application/json")))
          throw PilotException.bad("请使用JSON提交登录信息");
        chain.doFilter(req, res);
        return;
      }
      String token = null;
      if (req.getCookies() != null)
        for (Cookie c : req.getCookies())
          if ("PILOT_SESSION".equals(c.getName())) token = c.getValue();
      PilotAuth.Session s = auth.resolve(token);
      if (s == null) throw new PilotException(401, "请先登录，或登录已过期");
      req.setAttribute("pilotSession", s);
      if (!read || protectedDownload) {
        String csrf = req.getHeader("X-CSRF-Token");
        if (csrf == null
            || !MessageDigest.isEqual(
                csrf.getBytes(StandardCharsets.UTF_8),
                s.csrfToken().getBytes(StandardCharsets.UTF_8)))
          throw PilotException.forbidden("安全验证失败，请刷新页面后重试");
      }
      if (researchPath) {
        research.forward(req, res, s.user());
        return;
      }
      chain.doFilter(req, res);
    } catch (PilotException e) {
      try {
        PilotAuth.Session session = (PilotAuth.Session) req.getAttribute("pilotSession");
        db.audit(
            session == null ? "ANONYMOUS" : session.user().id(),
            "ACCESS_DENIED", path.length() > 128 ? "API" : path, "HTTP " + e.status);
      } catch (Exception ignored) {
      }
      res.setStatus(e.status);
      res.setContentType("application/json;charset=UTF-8");
      Map<String, Object> error = new LinkedHashMap<>();
      error.put("code", e.status);
      error.put("message", e.getMessage());
      error.put("data", null);
      json.writeValue(res.getOutputStream(), error);
    }
  }
}
