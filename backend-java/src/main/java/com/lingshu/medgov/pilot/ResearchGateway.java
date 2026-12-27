package com.lingshu.medgov.pilot;

import com.fasterxml.jackson.core.JsonProcessingException;
import com.fasterxml.jackson.databind.DeserializationFeature;
import com.fasterxml.jackson.databind.ObjectMapper;
import jakarta.servlet.http.HttpServletRequest;
import jakarta.servlet.http.HttpServletResponse;
import java.io.*;
import java.net.URLEncoder;
import java.net.http.HttpRequest;
import java.net.http.HttpRequest.BodyPublishers;
import java.nio.charset.StandardCharsets;
import java.util.*;
import java.util.regex.Pattern;
import org.springframework.http.MediaType;
import org.springframework.stereotype.Component;

/**
 * Invoked by PilotFilter after authentication and before MVC multipart parsing. The pilot CSV
 * limit stays independent of the larger raw research upload limit. Only explicit headers cross
 * the boundary; cookies, browser-supplied identities and connection credentials never do.
 */
@Component
public class ResearchGateway {
  static final String PREFIX = "/api/research/v1/";
  private static final String IMPORT = "bridge/import-published";
  private static final Pattern PATH =
      Pattern.compile("[A-Za-z0-9_-][A-Za-z0-9_.-]*(/[A-Za-z0-9_-][A-Za-z0-9_.-]*)*");
  private static final Pattern WORKSPACE = Pattern.compile("[A-Za-z0-9_-]{1,128}");
  private static final int MIB = 1024 * 1024;
  private static final int UPLOAD_LIMIT = 136 * MIB;
  private final ResearchWorker worker;
  private final PilotStore db;
  private final ObjectMapper mapper;

  public ResearchGateway(ResearchWorker worker, PilotStore db, ObjectMapper mapper) {
    this.worker = worker;
    this.db = db;
    this.mapper = mapper;
  }

  boolean starting() {
    return worker.starting();
  }

  public void forward(HttpServletRequest req, HttpServletResponse res, PilotAuth.User actor)
      throws IOException {
    String method = req.getMethod();
    String route = req.getRequestURI().substring(PREFIX.length());
    if (!Set.of("GET", "POST", "PUT", "DELETE").contains(method))
      throw new PilotException(405, "科研库不支持此请求方法");
    if (route.length() > 1024 || !PATH.matcher(route).matches())
      throw PilotException.bad("科研库请求路径无效");
    // Only enabled editors may own projects or receive assignments. Never forward a
    // display name, role or directory supplied by the browser to the research service.
    boolean directory = route.equals("projects/directory");
    if ((directory || route.equals("projects/people")) && method.equals("GET")) {
      PilotAuth.require(actor, "ADMIN", "OPERATOR");
      res.setContentType("application/json;charset=UTF-8");
      res.setHeader("Cache-Control", "no-store");
      res.getOutputStream().write(mapper.writeValueAsBytes(Map.of(
          "code", 200, "message", "OK", "data", projectPeople(null, directory))));
      return;
    }
    String tenant = req.getHeader("X-LingShu-Tenant");
    String query = req.getQueryString();
    String batchId = null;
    HttpRequest.Builder request;
    try {
      if (route.equals("bridge") || route.startsWith("bridge/")) {
        if (!IMPORT.equals(route) || !"POST".equals(method) || query != null)
          throw PilotException.bad("无效的科研导入请求");
        PilotAuth.require(actor, "ADMIN", "OPERATOR");
        ImportBatch input = readImport(req);
        tenant = input.workspaceId();
        batchId = input.batchId();
        String trusted = publishedBatch(batchId);
        request =
            worker.request(IMPORT)
                .header("Content-Type", "application/json")
                .POST(BodyPublishers.ofString(trusted));
      } else {
        if (query != null && (query.length() > 8192 || query.contains("#")))
          throw PilotException.bad("科研库查询参数无效");
        request = worker.request(query == null ? route : route + "?" + query);
        if (req.getContentType() != null) {
          MediaType type = MediaType.parseMediaType(req.getContentType());
          String mime = type.getType() + "/" + type.getSubtype();
          boolean upload = isUpload(route)
              && ("application/zip".equals(mime) || "multipart/form-data".equals(mime));
          if (!upload && !"application/json".equals(mime))
            throw new PilotException(415, "请使用 JSON、ZIP 或表单文件上传");
          request.header("Content-Type", req.getContentType());
        } else if (!method.equals("GET") && req.getContentLengthLong() > 0) {
          throw new PilotException(415, "请指定科研请求格式");
        }
        if ("ingestion/upload".equals(route) && req.getHeader("X-Filename") != null)
          request.header("X-Filename", req.getHeader("X-Filename"));
        request.method(method, body(req, route));
      }
      if (tenant != null && !tenant.isBlank()) {
        if (!WORKSPACE.matcher(tenant).matches()) throw PilotException.bad("科研库编号无效");
        request.header("X-LingShu-Tenant", tenant);
      }
      if (route.startsWith("projects/") && method.equals("POST")) {
        String target = req.getHeader("X-Project-Target");
        if (target != null && !target.isBlank()) {
          PilotAuth.require(actor, "ADMIN", "OPERATOR");
          if (!target.matches("[0-9a-f-]{36}")) throw PilotException.bad("请选择有效的分工账号");
          var users = projectPeople(target, route.equals("projects/member"));
          if (users.size() != 1) throw PilotException.conflict("分工账号已停用或不符合岗位要求，请重新选择");
          request.header("X-Project-User", users.get(0).get("id"))
              .header("X-Project-Role", users.get(0).get("role"))
              .header("X-Project-Name", URLEncoder.encode(users.get(0).get("name"),
                  StandardCharsets.UTF_8).replace("+", "%20"));
        }
      }
      request.header("X-Research-User", actor.id())
          .header("X-Research-Role", actor.role())
          .header("X-Research-Name",
              URLEncoder.encode(actor.displayName(), StandardCharsets.UTF_8).replace("+", "%20"))
          .header("X-Pilot-Published", publishedVersions());
    } catch (IllegalArgumentException e) {
      throw PilotException.bad("科研库请求参数无效");
    }

    var response = worker.send(request.build());
    try (var stream = response.body()) {
      int status = response.statusCode();
      if (status >= 300 && status < 400) throw new PilotException(502, "科研库返回了意外的重定向");
      if (IMPORT.equals(route)) {
        db.audit(actor.id(), status == 200 ? "RESEARCH_IMPORT" : "RESEARCH_IMPORT_DENIED",
            batchId, "转入科研库 " + tenant + "，HTTP " + status);
      }
      res.setStatus(status);
      for (String header : List.of("Content-Type", "Content-Disposition", "Content-Length"))
        response.headers().firstValue(header).ifPresent(v -> res.setHeader(header, v));
      // Even an inline SVG returned by the image endpoint must not run as a same-origin script.
      res.setHeader("Content-Security-Policy", "sandbox; default-src 'none'");
      stream.transferTo(res.getOutputStream());
    }
  }

  private List<Map<String, String>> projectPeople(String id, boolean allRoles) {
    String sql = "SELECT id,display_name,role FROM pilot_users WHERE enabled=TRUE "
        + (allRoles ? "" : "AND role IN ('ADMIN','OPERATOR')")
        + (id == null ? " ORDER BY display_name,id" : " AND id=?");
    return db.jdbc().query(sql, (rs, n) -> Map.of("id", rs.getString(1),
        "name", rs.getString(2), "role", rs.getString(3)),
        id == null ? new Object[0] : new Object[] {id});
  }

  private static boolean isUpload(String route) {
    return route.equals("ingestion/upload") || route.equals("ingestion/prepare");
  }

  private static HttpRequest.BodyPublisher body(HttpServletRequest req, String route)
      throws IOException {
    if (req.getMethod().equals("GET")) return BodyPublishers.noBody();
    long length = req.getContentLengthLong();
    int max = isUpload(route) ? UPLOAD_LIMIT : 8 * MIB;
    if (length > max) throw new PilotException(413, "科研库请求过大，请分批提交");
    if (length == 0) return BodyPublishers.noBody();
    if (length < 0) {
      // Python reads a declared Content-Length. Bound the conversion for chunked clients.
      byte[] bytes = req.getInputStream().readNBytes(max + 1);
      if (bytes.length > max) throw new PilotException(413, "科研库请求过大，请分批提交");
      return BodyPublishers.ofByteArray(bytes);
    }
    InputStream source = req.getInputStream();
    return BodyPublishers.fromPublisher(BodyPublishers.ofInputStream(() -> source), length);
  }

  private record ImportBatch(String batchId, String workspaceId) {}

  private ImportBatch readImport(HttpServletRequest req) throws IOException {
    if (req.getContentType() == null || !req.getContentType().split(";", 2)[0].trim()
        .equalsIgnoreCase("application/json"))
      throw PilotException.bad("请使用 JSON 提交批次与科研库编号");
    byte[] body = req.getInputStream().readNBytes(4097);
    if (body.length > 4096) throw new PilotException(413, "只需提供来源批次和目标科研库编号");
    try {
      ImportBatch input = mapper.readerFor(ImportBatch.class)
          .with(DeserializationFeature.FAIL_ON_UNKNOWN_PROPERTIES)
          .with(DeserializationFeature.FAIL_ON_TRAILING_TOKENS).readValue(body);
      if (input == null || input.batchId() == null || !input.batchId().matches("[a-f0-9-]{36}")
          || input.workspaceId() == null || !WORKSPACE.matcher(input.workspaceId()).matches())
        throw PilotException.bad("请指定已发布批次和目标科研库");
      return input;
    } catch (JsonProcessingException e) {
      throw PilotException.bad("只能提交批次编号和科研库编号，数据由服务端读取");
    }
  }

  private String publishedBatch(String id) {
    var batch = db.get("BATCH", id);
    if (!"PUBLISHED".equals(batch.get("status"))) throw PilotException.conflict("只能转入已发布的批次");
    var fields = "LAB".equals(batch.get("domain"))
        ? PilotService.EXPORT_FIELDS : PilotService.EXPORT_FIELDS.subList(0, 4);
    List<Map<String, Object>> records = new ArrayList<>();
    for (var row : db.children("RECORD", id)) {
      if (!"VALID".equals(row.get("status"))) continue;
      if (!batch.get("version").equals(row.get("batchVersion")))
        throw PilotException.conflict("来源记录版本已变化，请重新核对");
      Map<String, Object> allowed = new LinkedHashMap<>();
      for (String field : fields) allowed.put(field, row.get(field));
      records.add(allowed);
    }
    if (records.isEmpty() || !Integer.valueOf(records.size()).equals(batch.get("validRows")))
      throw PilotException.conflict("来源批次有效记录不完整，请重新核对");
    return db.json(Map.of("batchId", id, "version", batch.get("version"),
        "domain", batch.get("domain"), "records", records));
  }

  private String publishedVersions() {
    var ids = db.jdbc().query(
        "SELECT id,payload FROM pilot_objects WHERE kind='BATCH' AND state='PUBLISHED' ORDER BY id",
        (rs, n) -> rs.getString(1) + ":" + db.parse(rs.getString(2)).get("version"));
    String versions = String.join(",", ids);
    // Never truncate the list: a missing source is interpreted as revoked in the research DB.
    if (versions.length() > 56 * 1024)
      throw new PilotException(503, "已发布批次数超过本地科研库容量，请联系管理员");
    return versions;
  }
}
