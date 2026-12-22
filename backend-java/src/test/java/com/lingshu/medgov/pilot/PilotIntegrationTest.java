package com.lingshu.medgov.pilot;

import static org.junit.jupiter.api.Assertions.*;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.*;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.*;

import com.fasterxml.jackson.databind.*;
import jakarta.servlet.http.Cookie;
import java.nio.charset.StandardCharsets;
import java.nio.file.*;
import java.util.*;
import java.util.concurrent.*;
import org.junit.jupiter.api.*;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.autoconfigure.web.servlet.AutoConfigureMockMvc;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.mock.web.MockMultipartFile;
import org.springframework.test.context.*;
import org.springframework.test.web.servlet.*;
import org.springframework.test.web.servlet.request.MockHttpServletRequestBuilder;

@SpringBootTest
@AutoConfigureMockMvc
@ActiveProfiles("local")
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
class PilotIntegrationTest {
  static final Path DIR = createDir();

  static Path createDir() {
    try {
      return Files.createTempDirectory("pilot-http-test-");
    } catch (Exception e) {
      throw new RuntimeException(e);
    }
  }

  @DynamicPropertySource
  static void props(DynamicPropertyRegistry r) {
    r.add("pilot.data-dir", () -> DIR.toString());
    r.add(
        "spring.datasource.url",
        () -> "jdbc:h2:file:" + DIR.resolve("database") + ";DB_CLOSE_ON_EXIT=FALSE");
  }

  @Autowired MockMvc mvc;
  @Autowired ObjectMapper json;
  @Autowired PilotStore db;

  record Login(Cookie cookie, String csrf, String id) {}

  Login admin, operator, reviewer, reviewer2, viewer;
  final Map<String, String> visitMapping =
      Map.of("patientId", "pat", "visitId", "visit", "department", "dept", "visitDate", "date");

  @BeforeAll
  void accounts() throws Exception {
    mvc.perform(get("/api/pilot/v1/setup/status"))
        .andExpect(status().isOk())
        .andExpect(jsonPath("$.data.setupRequired").value(true));
    var result =
        mvc.perform(
                post("/api/pilot/v1/setup")
                    .contentType("application/json")
                    .content(
                        json.writeValueAsBytes(
                            Map.of(
                                "username",
                                "admin",
                                "password",
                                "SafePassword123!",
                                "displayName",
                                "管理员"))))
            .andExpect(status().isOk())
            .andReturn();
    admin = parseLogin(result);
    operator = create("operator", "OPERATOR");
    reviewer = create("reviewer", "REVIEWER");
    reviewer2 = create("reviewer2", "REVIEWER");
    viewer = create("viewer", "VIEWER");
  }

  Login create(String name, String role) throws Exception {
    request(
        post("/api/pilot/v1/users"),
        admin,
        Map.of("username", name, "password", "SafePassword123!", "displayName", name, "role", role),
        200);
    return parseLogin(
        mvc.perform(
                post("/api/pilot/v1/auth/login")
                    .contentType("application/json")
                    .content(
                        json.writeValueAsBytes(
                            Map.of("username", name, "password", "SafePassword123!"))))
            .andExpect(status().isOk())
            .andReturn());
  }

  Login parseLogin(MvcResult r) throws Exception {
    JsonNode data = json.readTree(r.getResponse().getContentAsByteArray()).get("data");
    String header = r.getResponse().getHeader("Set-Cookie");
    assertNotNull(header);
    assertTrue(header.contains("HttpOnly"));
    assertTrue(header.contains("SameSite=Strict"));
    return new Login(
        new Cookie("PILOT_SESSION", header.split(";", 2)[0].split("=", 2)[1]),
        data.get("csrfToken").asText(),
        data.get("user").get("id").asText());
  }

  JsonNode request(MockHttpServletRequestBuilder req, Login login, Object body, int expected)
      throws Exception {
    if (login != null) req.cookie(login.cookie()).header("X-CSRF-Token", login.csrf());
    if (body != null) req.contentType("application/json").content(json.writeValueAsBytes(body));
    var result = mvc.perform(req).andExpect(status().is(expected)).andReturn();
    return json.readTree(result.getResponse().getContentAsByteArray());
  }

  JsonNode upload(Login user, String csv, String purpose) throws Exception {
    return json.readTree(
            mvc.perform(
                    multipart("/api/pilot/v1/batches")
                        .file(
                            new MockMultipartFile(
                                "file",
                                "test.csv",
                                "text/csv",
                                csv.getBytes(StandardCharsets.UTF_8)))
                        .param("name", "测试批次")
                        .param("purpose", purpose)
                        .param("domain", "VISIT")
                        .cookie(user.cookie())
                        .header("X-CSRF-Token", user.csrf()))
                .andExpect(status().isOk())
                .andReturn()
                .getResponse()
                .getContentAsByteArray())
        .get("data");
  }

  String batch() throws Exception {
    String unique = UUID.randomUUID().toString();
    return upload(
            operator,
            "pat,visit,dept,date,姓名\n" + unique + ",V001,内科,2026-01-01,仅用于检查应丢弃\n",
            "合成测试")
        .get("id")
        .asText();
  }

  void process(String id, Login actor) throws Exception {
    request(
        post("/api/pilot/v1/batches/" + id + "/process"),
        actor,
        Map.of("mapping", visitMapping),
        200);
  }

  void publish(String id) throws Exception {
    process(id, operator);
    request(
        post("/api/pilot/v1/batches/" + id + "/review"),
        reviewer,
        Map.of("decision", "APPROVE", "comment", "已核对来源及问题"),
        200);
  }

  String export(String id, Login who) throws Exception {
    return request(
            post("/api/pilot/v1/exports"),
            who,
            Map.of(
                "batchId", id, "fields", List.of("patientKey", "department"), "purpose", "院内合成测试"),
            200)
        .get("data")
        .get("id")
        .asText();
  }

  void approveExport(String id, Login who, int status) throws Exception {
    request(
        post("/api/pilot/v1/exports/" + id + "/review"),
        who,
        Map.of("decision", "APPROVE", "comment", "已核对范围"),
        status);
  }

  @Test
  void loginAndServerIdentityAreEnforced() throws Exception {
    request(get("/api/pilot/v1/batches"), null, null, 401);
    request(
        post("/api/pilot/v1/setup"),
        null,
        Map.of("username", "another", "password", "SafePassword123!", "displayName", "x"),
        409);
    request(
        post("/api/pilot/v1/auth/login"),
        null,
        Map.of("username", "admin", "password", "wrong"),
        401);
    mvc.perform(
            post("/api/pilot/v1/templates")
                .cookie(operator.cookie())
                .contentType("application/json")
                .content("{}"))
        .andExpect(status().isForbidden());
    request(
        post("/api/pilot/v1/templates").header("Origin", "https://attacker.invalid"),
        operator,
        Map.of(),
        403);
    request(get("/api/pilot/v1/users"), viewer, null, 403);
    request(get("/api/v1/cdr/multimodal-search"), admin, null, 404);
    request(
        post("/api/pilot/v1/users"),
        admin,
        Map.of("username", "weak", "password", "short", "displayName", "x", "role", "VIEWER"),
        400);
    request(
        post("/api/pilot/v1/users"),
        viewer,
        Map.of(
            "username",
            "fake",
            "password",
            "SafePassword123!",
            "displayName",
            "x",
            "role",
            "ADMIN"),
        403);
    var me =
        request(
            get("/api/pilot/v1/auth/me").header("X-LingShu-Tenant", "OTHER_HOSPITAL"),
            viewer,
            null,
            200);
    assertEquals("LOCAL_HOSPITAL", me.get("data").get("hospitalId").asText());
  }

  @Test
  void completeFlowNeverReturnsRawIdentifiersAndRequiresIndependentReview() throws Exception {
    String b = batch();
    assertEquals(
        0,
        request(get("/api/pilot/v1/records").param("batchId", b), viewer, null, 200)
            .get("data")
            .get("total")
            .asInt());
    process(b, operator);
    var records = request(get("/api/pilot/v1/batches/" + b + "/records"), reviewer, null, 200);
    assertTrue(records.get("data").get(0).get("patientKey").asText().startsWith("PATIENT_"));
    assertFalse(records.toString().contains("仅用于检查应丢弃"));
    assertFalse(records.toString().contains("_dedupe"));
    request(
        post("/api/pilot/v1/batches/" + b + "/review"),
        operator,
        Map.of("decision", "APPROVE", "comment", "self"),
        403);
    request(
        post("/api/pilot/v1/batches/" + b + "/review"),
        reviewer,
        Map.of("decision", "APPROVE", "comment", "核对通过"),
        200);
    request(
        post("/api/pilot/v1/batches/" + b + "/process"),
        operator,
        Map.of("mapping", visitMapping),
        409);
    var query = request(get("/api/pilot/v1/records").param("batchId", b), viewer, null, 200);
    assertEquals(1, query.get("data").get("total").asInt());
    var published = request(get("/api/pilot/v1/published-batches"), viewer, null, 200);
    assertFalse(published.toString().contains("headers"));
    String e = export(b, reviewer);
    approveExport(e, reviewer, 403);
    approveExport(e, admin, 200);
    approveExport(e, admin, 403);
    approveExport(e, reviewer2, 200);
    request(get("/api/pilot/v1/exports/" + e + "/download"), viewer, null, 403);
    var out =
        mvc.perform(
                get("/api/pilot/v1/exports/" + e + "/download")
                    .cookie(reviewer.cookie())
                    .header("X-CSRF-Token", reviewer.csrf()))
            .andExpect(status().isOk())
            .andReturn();
    assertTrue(out.getResponse().getContentAsString(StandardCharsets.UTF_8).contains("PATIENT_"));
    assertFalse(out.getResponse().getContentAsString(StandardCharsets.UTF_8).contains("V001"));
    request(get("/api/pilot/v1/exports/" + e + "/download"), reviewer, null, 403);
    assertTrue(
        request(get("/api/pilot/v1/audit"), admin, null, 200)
            .toString()
            .contains("REQUEST_DENIED"));
  }

  @Test
  void blockingRowsNeedExplicitIsolationAndReprocessInvalidatesPreviousReview() throws Exception {
    String uuid = UUID.randomUUID().toString();
    String b =
        upload(
                operator,
                "pat,visit,dept,date\n"
                    + uuid
                    + ",V1,内科,2026-01-01\n"
                    + uuid
                    + ",V1,内科,2026-01-01\n,V2,内科,bad-date\nsecret,V3,电话:13800138000,2026-01-01\n",
                "异常隔离测试")
            .get("id")
            .asText();
    process(b, operator);
    var issues = request(get("/api/pilot/v1/batches/" + b + "/issues"), reviewer, null, 200);
    String all = issues.toString();
    assertTrue(all.contains("DUPLICATE"));
    assertTrue(all.contains("DATE"));
    assertTrue(all.contains("REQUIRED"));
    assertTrue(all.contains("PRIVACY"));
    assertFalse(all.contains("13800138000"));
    request(
        post("/api/pilot/v1/batches/" + b + "/review"),
        reviewer,
        Map.of("decision", "APPROVE", "comment", "未处理"),
        409);
    request(
        post("/api/pilot/v1/batches/" + b + "/exclude"),
        operator,
        Map.of("rows", List.of(3, 4, 5), "reason", "隔离异常行，仅保留核对通过数据"),
        200);
    request(
        post("/api/pilot/v1/batches/" + b + "/review"),
        reviewer,
        Map.of("decision", "REJECT", "comment", "重新核对字段"),
        200);
    process(b, operator);
    var state = request(get("/api/pilot/v1/batches/" + b), reviewer, null, 200).get("data");
    assertEquals(2, state.get("version").asInt());
    assertEquals(0, state.get("excludedRows").asInt());
    assertFalse(state.has("reviewedBy"));
  }

  @Test
  void duplicateFileUsesSameBatchAndCsvFormatLimitsAreHonest() throws Exception {
    String csv = "pat,visit,dept,date\n" + UUID.randomUUID() + ",V1,\"内科,测试\",2026-01-01\n";
    var first = upload(operator, csv, "CSV格式测试");
    var second = upload(operator, csv, "CSV格式测试");
    assertEquals(first.get("id"), second.get("id"));
    assertTrue(second.get("duplicate").asBoolean());
    process(first.get("id").asText(), operator);
    mvc.perform(
            multipart("/api/pilot/v1/batches")
                .file(
                    new MockMultipartFile(
                        "file", "x.dcm", "application/octet-stream", new byte[] {1, 2}))
                .param("name", "x")
                .param("purpose", "x")
                .param("domain", "VISIT")
                .cookie(operator.cookie())
                .header("X-CSRF-Token", operator.csrf()))
        .andExpect(status().isBadRequest());
    mvc.perform(
            multipart("/api/pilot/v1/batches")
                .file(
                    new MockMultipartFile(
                        "file",
                        "x.csv",
                        "text/csv",
                        "pat,pat\na,b".getBytes(StandardCharsets.UTF_8)))
                .param("name", "x")
                .param("purpose", "x")
                .param("domain", "VISIT")
                .cookie(operator.cookie())
                .header("X-CSRF-Token", operator.csrf()))
        .andExpect(status().isBadRequest());
    request(
        post("/api/pilot/v1/batches/" + first.get("id").asText() + "/process"),
        operator,
        Map.of("mapping", Map.of("name", "pat")),
        400);
  }

  @Test
  void editorCannotBecomeOwnReviewerByUsingAdministratorRole() throws Exception {
    String b = batch();
    process(b, admin);
    request(
        post("/api/pilot/v1/batches/" + b + "/review"),
        admin,
        Map.of("decision", "APPROVE", "comment", "尝试自审"),
        403);
    request(
        post("/api/pilot/v1/batches/" + b + "/review"),
        reviewer,
        Map.of("decision", "APPROVE", "comment", "独立核对"),
        200);
  }

  @Test
  void concurrentDownloadsAndReviewsConsumeOnlyOneApprovalAndDownload() throws Exception {
    String b = batch();
    publish(b);
    String e = export(b, viewer);
    ExecutorService pool = Executors.newFixedThreadPool(2);
    try {
      Callable<Integer> approve =
          () ->
              mvc.perform(
                      post("/api/pilot/v1/exports/" + e + "/review")
                          .cookie(admin.cookie())
                          .header("X-CSRF-Token", admin.csrf())
                          .contentType("application/json")
                          .content("{\"decision\":\"APPROVE\",\"comment\":\"核对范围\"}"))
                  .andReturn()
                  .getResponse()
                  .getStatus();
      var approvals = pool.invokeAll(List.of(approve, approve));
      List<Integer> codes = List.of(approvals.get(0).get(), approvals.get(1).get());
      assertTrue(codes.contains(200));
      assertEquals(1, codes.stream().filter(x -> x == 200).count());
      approveExport(e, reviewer, 200);
      Callable<Integer> get =
          () ->
              mvc.perform(
                      get("/api/pilot/v1/exports/" + e + "/download")
                          .cookie(viewer.cookie())
                          .header("X-CSRF-Token", viewer.csrf()))
                  .andReturn()
                  .getResponse()
                  .getStatus();
      var results = pool.invokeAll(List.of(get, get));
      List<Integer> downloads = List.of(results.get(0).get(), results.get(1).get());
      assertEquals(1, downloads.stream().filter(x -> x == 200).count());
      assertTrue(downloads.contains(403));
      assertEquals(1, ((Number) db.get("EXPORT", e).get("downloadCount")).intValue());
    } finally {
      pool.shutdownNow();
    }
  }

  @Test
  void expirationAndBatchRevocationInvalidateIssuedAuthorization() throws Exception {
    String b = batch();
    publish(b);
    String e = export(b, viewer);
    approveExport(e, admin, 200);
    approveExport(e, reviewer, 200);
    var expired = db.get("EXPORT", e);
    expired.put("expiresAt", "2000-01-01T00:00:00Z");
    db.save(expired);
    request(get("/api/pilot/v1/exports/" + e + "/download"), viewer, null, 403);
    String e2 = export(b, viewer);
    approveExport(e2, admin, 200);
    approveExport(e2, reviewer, 200);
    request(
        post("/api/pilot/v1/batches/" + b + "/revoke"), reviewer, Map.of("reason", "撤回测试"), 200);
    request(get("/api/pilot/v1/exports/" + e2 + "/download"), viewer, null, 409);
    assertEquals(
        0,
        request(get("/api/pilot/v1/records").param("batchId", b), viewer, null, 200)
            .get("data")
            .get("total")
            .asInt());
  }

  @Test
  void csvFormulaPayloadIsNeutralizedAtExportBoundary() throws Exception {
    String b =
        upload(
                operator,
                "pat,visit,dept,date\n" + UUID.randomUUID() + ",V1,=2+2,2026-01-01\n",
                "公式注入测试")
            .get("id")
            .asText();
    publish(b);
    String e = export(b, viewer);
    approveExport(e, admin, 200);
    approveExport(e, reviewer, 200);
    String out =
        mvc.perform(
                get("/api/pilot/v1/exports/" + e + "/download")
                    .cookie(viewer.cookie())
                    .header("X-CSRF-Token", viewer.csrf()))
            .andExpect(status().isOk())
            .andReturn()
            .getResponse()
            .getContentAsString(StandardCharsets.UTF_8);
    assertTrue(out.contains("'=2+2"));
  }

  @Test
  void labRulesHandleTypeRangeQuotedNewlinesAndNeverReturnInvalidValue() throws Exception {
    String seed = UUID.randomUUID().toString();
    String csv =
        "pat,visit,dept,date,test,value,unit,time\n"
            + seed
            + ",V1,内科,2026-01-01,\"复查\n项目\",5.3,mmol/L,2026-01-01\n"
            + seed
            + ",V1,内科,2026-01-01,错误值,NaN,mmol/L,2026-01-01\n"
            + seed
            + ",V1,内科,2026-01-01,极端值,1000001,mmol/L,2026-01-01\n";
    var result =
        mvc.perform(
                multipart("/api/pilot/v1/batches")
                    .file(
                        new MockMultipartFile(
                            "file", "lab.csv", "text/csv", csv.getBytes(StandardCharsets.UTF_8)))
                    .param("name", "检验测试")
                    .param("purpose", "合成测试")
                    .param("domain", "LAB")
                    .cookie(operator.cookie())
                    .header("X-CSRF-Token", operator.csrf()))
            .andExpect(status().isOk())
            .andReturn();
    String b =
        json.readTree(result.getResponse().getContentAsByteArray()).get("data").get("id").asText();
    var mapping = new LinkedHashMap<>(visitMapping);
    mapping.put("testName", "test");
    mapping.put("value", "value");
    mapping.put("unit", "unit");
    mapping.put("testDate", "time");
    request(
        post("/api/pilot/v1/batches/" + b + "/process"), operator, Map.of("mapping", mapping), 200);
    String issues =
        request(get("/api/pilot/v1/batches/" + b + "/issues"), reviewer, null, 200).toString();
    assertTrue(issues.contains("TYPE"));
    assertTrue(issues.contains("RANGE"));
    var records =
        request(get("/api/pilot/v1/batches/" + b + "/records"), reviewer, null, 200).get("data");
    assertEquals(3, records.size());
    assertEquals(5.3, records.get(0).get("value").asDouble());
    assertFalse(records.get(1).has("value"));
  }

  @Test
  void uploadSizeRowsAndIdentityColumnMappingAreBounded() throws Exception {
    byte[] tooBig = new byte[5 * 1024 * 1024 + 1];
    mvc.perform(
            multipart("/api/pilot/v1/batches")
                .file(new MockMultipartFile("file", "big.csv", "text/csv", tooBig))
                .param("name", "大文件")
                .param("purpose", "边界测试")
                .param("domain", "VISIT")
                .cookie(operator.cookie())
                .header("X-CSRF-Token", operator.csrf()))
        .andExpect(status().is(413));
    String many = "pat,visit,dept,date\n" + "P1,V1,内科,2026-01-01\n".repeat(10001);
    mvc.perform(
            multipart("/api/pilot/v1/batches")
                .file(
                    new MockMultipartFile(
                        "file", "many.csv", "text/csv", many.getBytes(StandardCharsets.UTF_8)))
                .param("name", "行数")
                .param("purpose", "边界测试")
                .param("domain", "VISIT")
                .cookie(operator.cookie())
                .header("X-CSRF-Token", operator.csrf()))
        .andExpect(status().isBadRequest());
    String b = batch();
    var bad = new LinkedHashMap<>(visitMapping);
    bad.put("department", "姓名");
    request(post("/api/pilot/v1/batches/" + b + "/process"), operator, Map.of("mapping", bad), 400);
  }

  @Test
  void finalPublicationRechecksDuplicatesAndIdentifiersAreUnambiguous() throws Exception {
    String p = UUID.randomUUID().toString();
    String row = p + ",V1,内科,2026-01-01\n";
    String a = upload(operator, "pat,visit,dept,date\n" + row, "跨批次去重").get("id").asText();
    String b =
        upload(operator, "pat,visit,dept,date\n" + row + p + ",V2,内科,2026-01-01\n", "跨批次去重")
            .get("id")
            .asText();
    process(a, operator);
    process(b, operator);
    request(
        post("/api/pilot/v1/batches/" + a + "/review"),
        reviewer,
        Map.of("decision", "APPROVE", "comment", "核对完成"),
        200);
    request(
        post("/api/pilot/v1/batches/" + b + "/review"),
        reviewer,
        Map.of("decision", "APPROVE", "comment", "必须重查"),
        409);
    String c =
        upload(operator, "pat,visit,dept,date\na|b,c,内科,2026-01-01\na,b|c,内科,2026-01-01\n", "键边界")
            .get("id")
            .asText();
    process(c, operator);
    var records =
        request(get("/api/pilot/v1/batches/" + c + "/records"), reviewer, null, 200).get("data");
    assertNotEquals(records.get(0).get("visitKey"), records.get(1).get("visitKey"));
  }

  @Test
  void downloadRequiresCsrfAndRepeatedRequestDoesNotCreateExtraExport() throws Exception {
    String b = batch();
    publish(b);
    String e = export(b, viewer);
    assertEquals(e, export(b, viewer));
    approveExport(e, admin, 200);
    approveExport(e, reviewer, 200);
    mvc.perform(get("/api/pilot/v1/exports/" + e + "/download").cookie(viewer.cookie()))
        .andExpect(status().isForbidden());
    assertEquals(0, ((Number) db.get("EXPORT", e).get("downloadCount")).intValue());
    request(
        get("/api/pilot/v1/exports/" + e + "/download")
            .header("Origin", "https://attacker.invalid"),
        viewer,
        null,
        403);
    assertEquals(0, ((Number) db.get("EXPORT", e).get("downloadCount")).intValue());
  }
}
