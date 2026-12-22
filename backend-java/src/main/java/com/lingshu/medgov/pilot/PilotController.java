package com.lingshu.medgov.pilot;

import jakarta.servlet.http.*;
import java.io.IOException;
import java.util.*;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.http.*;
import org.springframework.web.bind.annotation.*;
import org.springframework.web.multipart.MultipartFile;

@RestController
@RequestMapping("/api/pilot/v1")
public class PilotController {
  private final PilotAuth auth;
  private final PilotService service;
  private final boolean secureCookie;

  public PilotController(
      PilotAuth auth,
      PilotService service,
      @Value("${pilot.cookie-secure:false}") boolean secureCookie) {
    this.auth = auth;
    this.service = service;
    this.secureCookie = secureCookie;
  }

  public record Credentials(String username, String password) {}

  public record Setup(String username, String password, String displayName) {}

  public record NewUser(String username, String password, String displayName, String role) {}

  public record Process(Map<String, String> mapping, String templateName) {}

  public record Exclude(List<Integer> rows, String reason) {}

  public record Review(String decision, String comment) {}

  public record Reason(String reason) {}

  public record Template(String name, String domain, Map<String, String> mapping) {}

  public record ExportRequest(
      String batchId,
      List<String> fields,
      String purpose,
      Integer expiresInHours,
      Integer maxDownloads) {}

  @GetMapping("/setup/status")
  Object setupStatus() {
    return ok(auth.status());
  }

  @PostMapping("/setup")
  Object setup(@RequestBody Setup input, HttpServletResponse response) {
    var session = auth.setup(input.username(), input.password(), input.displayName());
    cookie(response, session.token(), 8 * 3600);
    return ok(auth.view(session));
  }

  @PostMapping("/auth/login")
  Object login(@RequestBody Credentials input, HttpServletResponse response) {
    var session = auth.login(input.username(), input.password());
    cookie(response, session.token(), 8 * 3600);
    return ok(auth.view(session));
  }

  @GetMapping("/auth/me")
  Object me(HttpServletRequest request) {
    return ok(auth.view(session(request)));
  }

  @PostMapping("/auth/logout")
  Object logout(HttpServletRequest request, HttpServletResponse response) {
    auth.logout(session(request));
    cookie(response, "", 0);
    return ok(Map.of("loggedOut", true));
  }

  @GetMapping("/users")
  Object users(HttpServletRequest request) {
    return ok(auth.listUsers(user(request)));
  }

  @PostMapping("/users")
  Object newUser(HttpServletRequest request, @RequestBody NewUser input) {
    return ok(
        auth.createUser(
            user(request), input.username(), input.password(), input.displayName(), input.role()));
  }

  @PostMapping("/users/{id}/disable")
  Object disable(HttpServletRequest request, @PathVariable String id) {
    return ok(auth.disable(user(request), id));
  }

  @GetMapping("/batches")
  Object batches(HttpServletRequest request) {
    return ok(service.batches(user(request)));
  }

  @PostMapping(value = "/batches", consumes = MediaType.MULTIPART_FORM_DATA_VALUE)
  Object upload(
      HttpServletRequest request,
      @RequestParam MultipartFile file,
      @RequestParam String name,
      @RequestParam String purpose,
      @RequestParam String domain)
      throws IOException {
    return ok(service.upload(user(request), file, name, purpose, domain));
  }

  @GetMapping("/batches/{id}")
  Object batch(HttpServletRequest request, @PathVariable String id) {
    return ok(service.batch(user(request), id));
  }

  @PostMapping("/batches/{id}/process")
  Object process(HttpServletRequest request, @PathVariable String id, @RequestBody Process input) {
    return ok(service.process(user(request), id, input.mapping(), input.templateName()));
  }

  @GetMapping("/batches/{id}/records")
  Object batchRecords(HttpServletRequest request, @PathVariable String id) {
    return ok(service.records(user(request), id));
  }

  @GetMapping("/batches/{id}/issues")
  Object issues(HttpServletRequest request, @PathVariable String id) {
    return ok(service.issues(user(request), id));
  }

  @PostMapping("/batches/{id}/exclude")
  Object exclude(HttpServletRequest request, @PathVariable String id, @RequestBody Exclude input) {
    return ok(service.exclude(user(request), id, input.rows(), input.reason()));
  }

  @PostMapping("/batches/{id}/review")
  Object reviewBatch(
      HttpServletRequest request, @PathVariable String id, @RequestBody Review input) {
    return ok(service.reviewBatch(user(request), id, input.decision(), input.comment()));
  }

  @PostMapping("/batches/{id}/revoke")
  Object revokeBatch(
      HttpServletRequest request, @PathVariable String id, @RequestBody Reason input) {
    return ok(service.revokeBatch(user(request), id, input.reason()));
  }

  @GetMapping("/templates")
  Object templates(HttpServletRequest request) {
    return ok(service.templates(user(request)));
  }

  @PostMapping("/templates")
  Object template(HttpServletRequest request, @RequestBody Template input) {
    return ok(service.saveTemplate(user(request), input.name(), input.domain(), input.mapping()));
  }

  @GetMapping("/published-batches")
  Object publishedBatches(HttpServletRequest request) {
    return ok(service.publishedBatches(user(request)));
  }

  @GetMapping("/records")
  Object query(
      HttpServletRequest request,
      @RequestParam(required = false) String batchId,
      @RequestParam(required = false) String patientKey,
      @RequestParam(required = false) String department,
      @RequestParam(required = false) String from,
      @RequestParam(required = false) String to,
      @RequestParam(defaultValue = "1") int page,
      @RequestParam(defaultValue = "20") int pageSize) {
    return ok(
        service.query(user(request), batchId, patientKey, department, from, to, page, pageSize));
  }

  @GetMapping("/exports")
  Object exports(HttpServletRequest request) {
    return ok(service.exports(user(request)));
  }

  @PostMapping("/exports")
  Object requestExport(HttpServletRequest request, @RequestBody ExportRequest input) {
    return ok(
        service.requestExport(
            user(request),
            input.batchId(),
            input.fields(),
            input.purpose(),
            input.expiresInHours(),
            input.maxDownloads()));
  }

  @PostMapping("/exports/{id}/review")
  Object reviewExport(
      HttpServletRequest request, @PathVariable String id, @RequestBody Review input) {
    return ok(service.reviewExport(user(request), id, input.decision(), input.comment()));
  }

  @PostMapping("/exports/{id}/revoke")
  Object revokeExport(
      HttpServletRequest request, @PathVariable String id, @RequestBody Reason input) {
    return ok(service.revokeExport(user(request), id, input.reason()));
  }

  @GetMapping("/exports/{id}/download")
  ResponseEntity<byte[]> download(HttpServletRequest request, @PathVariable String id) {
    var result = service.download(user(request), id);
    return ResponseEntity.ok()
        .contentType(MediaType.parseMediaType("text/csv;charset=UTF-8"))
        .header(
            HttpHeaders.CONTENT_DISPOSITION,
            ContentDisposition.attachment().filename(result.filename()).build().toString())
        .header(HttpHeaders.CACHE_CONTROL, "no-store")
        .body(result.bytes());
  }

  @GetMapping("/audit")
  Object audit(HttpServletRequest request, @RequestParam(defaultValue = "100") int limit) {
    return ok(service.audit(user(request), limit));
  }

  private void cookie(HttpServletResponse response, String token, int seconds) {
    response.addHeader(
        HttpHeaders.SET_COOKIE,
        ResponseCookie.from("PILOT_SESSION", token)
            .httpOnly(true)
            .secure(secureCookie)
            .path("/")
            .sameSite("Strict")
            .maxAge(seconds)
            .build()
            .toString());
  }

  static PilotAuth.Session session(HttpServletRequest request) {
    var s = (PilotAuth.Session) request.getAttribute("pilotSession");
    if (s == null) throw new PilotException(401, "请先登录");
    return s;
  }

  private static PilotAuth.User user(HttpServletRequest request) {
    return session(request).user();
  }

  private static Map<String, Object> ok(Object data) {
    return Map.of("code", 0, "message", "OK", "data", data);
  }
}
