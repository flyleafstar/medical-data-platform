package com.lingshu.medgov.pilot;

import static org.junit.jupiter.api.Assertions.*;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.*;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.*;

import com.fasterxml.jackson.databind.ObjectMapper;
import jakarta.servlet.http.Cookie;
import java.nio.charset.StandardCharsets;
import java.nio.file.Path;
import java.util.*;
import org.junit.jupiter.api.*;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.autoconfigure.web.servlet.AutoConfigureMockMvc;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.mock.web.MockMultipartFile;
import org.springframework.test.annotation.DirtiesContext;
import org.springframework.test.context.*;
import org.springframework.test.web.servlet.MockMvc;
import org.springframework.test.web.servlet.request.MockHttpServletRequestBuilder;

@SpringBootTest
@AutoConfigureMockMvc
@ActiveProfiles("local")
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
@DirtiesContext
class ResearchGatewayTest {
  static final Path DATA = PilotIntegrationTest.createDir();
  static final String API = "/api/research/v1/";
  static final String BRIDGE = API + "bridge/import-published";
  static final String KEY = "ResearchFixture123!";

  @DynamicPropertySource
  static void props(DynamicPropertyRegistry registry) {
    registry.add("pilot.data-dir", DATA::toString);
    registry.add("spring.datasource.url",
        () -> "jdbc:h2:file:" + DATA.resolve("database") + ";DB_CLOSE_ON_EXIT=FALSE");
    registry.add("pilot.research-enabled", () -> "true");
    registry.add("pilot.research-script",
        () -> Path.of("src/test/resources/research_echo.py").toAbsolutePath().toString());
  }

  @Autowired MockMvc mvc;
  @Autowired PilotService pilot;
  @Autowired PilotAuth auth;
  @Autowired ObjectMapper json;
  PilotAuth.Session admin, op, reviewer, viewer;

  @BeforeAll
  void setup() {
    admin = auth.setup("root", KEY, "科研 管理员");
    op = create("OPERATOR");
    reviewer = create("REVIEWER");
    viewer = create("VIEWER");
  }

  PilotAuth.Session create(String role) {
    auth.createUser(admin.user(), role, KEY, role, role);
    return auth.login(role, KEY);
  }

  MockHttpServletRequestBuilder as(PilotAuth.Session session,
      MockHttpServletRequestBuilder req) {
    return req.cookie(new Cookie("PILOT_SESSION", session.token()))
        .header("X-CSRF-Token", session.csrfToken());
  }

  @Test
  void usesAccountIdentityAndRequiresCsrfEvenForDirectRequests() throws Exception {
    mvc.perform(get(API + "bootstrap")).andExpect(status().isUnauthorized());
    mvc.perform(post(API + "datasets").cookie(new Cookie("PILOT_SESSION", admin.token())))
        .andExpect(status().isForbidden());
    mvc.perform(as(admin, post(API + "datasets")).header("Origin", "https://untrusted.invalid"))
        .andExpect(status().isForbidden());
    mvc.perform(as(admin, get(API + "bootstrap?tenantId=DOC_CASE"))
            .header("X-LingShu-Tenant", "DOC_CASE")
            .header("X-Pilot-Published", "injected:1")
            .header("X-Research-Token", "forged")
            .header("X-Research-User", "forged")
            .header("X-Research-Role", "forged")
            .header("X-Research-Name", "forged")
            .header("Authorization", "must-not-forward"))
        .andExpect(status().isOk())
        .andExpect(jsonPath("$.actor").value(admin.user().id()))
        .andExpect(jsonPath("$.name").value("科研 管理员"))
        .andExpect(jsonPath("$.role").value("ADMIN"))
        .andExpect(jsonPath("$.tenant").value("DOC_CASE"))
        .andExpect(jsonPath("$.path").value("/api/v1/bootstrap?tenantId=DOC_CASE"))
        .andExpect(jsonPath("$.published").value(""));
  }

  @Test
  void onlyEnabledEditorsMayBeAssignedThroughTheGateway() throws Exception {
    mvc.perform(as(viewer, get(API + "projects/people"))).andExpect(status().isForbidden());
    mvc.perform(as(reviewer, get(API + "projects/people"))).andExpect(status().isForbidden());
    mvc.perform(as(op, get(API + "projects/people")))
        .andExpect(status().isOk())
        .andExpect(jsonPath("$.data.length()").value(2))
        .andExpect(jsonPath("$.data[0].password").doesNotExist());
    mvc.perform(as(op, post(API + "projects/create")).contentType("application/json").content("{}")
            .header("X-Project-Name", "untrusted").header("X-Project-User", "untrusted"))
        .andExpect(status().isOk()).andExpect(jsonPath("$.delegate").value(""));
    mvc.perform(as(op, post(API + "projects/dispatch")).contentType("application/json").content("{}")
            .header("X-Project-Name", "untrusted").header("X-Project-User", "untrusted")
            .header("X-Project-Target", admin.user().id()))
        .andExpect(status().isOk())
        .andExpect(jsonPath("$.delegate").value(admin.user().id()))
        .andExpect(jsonPath("$.projectName").value("科研 管理员"));
    var disabled = auth.createUser(admin.user(), "temporary", KEY, "临时编辑", "OPERATOR");
    auth.disable(admin.user(), disabled.id());
    for (String id : List.of(viewer.user().id(), reviewer.user().id(), disabled.id()))
      mvc.perform(as(op, post(API + "projects/dispatch")).contentType("application/json").content("{}")
              .header("X-Project-Target", id))
          .andExpect(status().isConflict());
    mvc.perform(as(op, get(API + "projects/people")))
        .andExpect(status().isOk()).andExpect(jsonPath("$.data.length()").value(2));
  }

  @Test
  void preservesRawMultipartAndBinaryContentAbovePilotCsvLimit() throws Exception {
    var bytes = new byte[7 * 1024 * 1024];
    new Random(123).nextBytes(bytes);
    String type = "multipart/form-data; boundary=example";
    mvc.perform(as(op, post(API + "ingestion/upload")).contentType(type).content(bytes))
        .andExpect(status().isOk())
        .andExpect(header().string("Content-Type", type))
        .andExpect(header().string("Content-Disposition", "attachment; filename=\"test.bin\""))
        .andExpect(header().doesNotExist("Set-Cookie"))
        .andExpect(header().doesNotExist("X-Research-Token"))
        .andExpect(content().bytes(bytes));
  }

  @Test
  void acceptsOnlyCanonicalPathsAndDoesNotFollowRedirects() throws Exception {
    mvc.perform(as(op, post(API + "ingestion/upload")).contentType("text/html").content("bad"))
        .andExpect(status().isUnsupportedMediaType());
    mvc.perform(as(admin, get(API + "workspaces")).header("X-LingShu-Tenant", ""))
        .andExpect(status().isOk()).andExpect(jsonPath("$.tenant").doesNotExist());
    mvc.perform(as(admin, post(API + "bridge/import-published?tenantId=OTHER")))
        .andExpect(status().isBadRequest());
    mvc.perform(as(admin, post(API + "bridge/other")))
        .andExpect(status().isBadRequest());
    mvc.perform(as(admin, get(API + "redirect"))).andExpect(status().isBadGateway());
    mvc.perform(as(admin, get(API + "path/../bridge/import-published")))
        .andExpect(status().isBadRequest());
    for (var path : List.of("/research", "/research/", "/research/annotation", "/research/a/b"))
      mvc.perform(get(path)).andExpect(forwardedUrl("/index.html"));
    mvc.perform(get("/api/v1/datasets")).andExpect(status().isNotFound());
    mvc.perform(get("/api/v1/annotations/workspace")).andExpect(status().isNotFound());
  }

  @Test
  void bridgeUsesOnlyPublishedValidWhitelistedRowsAndTracksRevocation() throws Exception {
    var csv = "pat,visit,dept,date,姓名\nsecret-p,secret-v,内科,2026-01-01,合成姓名\n"
        + "secret-b,blocked-v,,2026-01-02,忽略\n";
    var row = pilot.upload(op.user(),
        new MockMultipartFile("file", "demo.csv", "text/csv", csv.getBytes(StandardCharsets.UTF_8)),
        "合成测试", "科研试验", "VISIT");
    String id = row.get("id").toString();
    byte[] input = json.writeValueAsBytes(Map.of("batchId", id, "workspaceId", "DOC_TEST"));
    mvc.perform(as(op, post(BRIDGE)).contentType("application/json").content(input))
        .andExpect(status().isConflict());
    pilot.process(op.user(), id,
        Map.of("patientId", "pat", "visitId", "visit", "department", "dept", "visitDate", "date"),
        null);
    pilot.exclude(op.user(), id, List.of(3), "缺失科室");
    pilot.reviewBatch(reviewer.user(), id, "APPROVE", "完成合成审核");
    mvc.perform(as(viewer, post(BRIDGE)).contentType("application/json").content(input))
        .andExpect(status().isForbidden());
    mvc.perform(as(op, post(BRIDGE)).contentType("application/json").content(json.writeValueAsBytes(
        Map.of("batchId", id, "workspaceId", "DOC_TEST", "records", List.of()))))
        .andExpect(status().isBadRequest());
    var result = mvc.perform(as(op, post(BRIDGE)).header("X-LingShu-Tenant", "OTHER")
            .contentType("application/json").content(input))
        .andExpect(status().isOk())
        .andExpect(jsonPath("$.tenant").value("DOC_TEST"))
        .andExpect(jsonPath("$.published").value(id + ":1"))
        .andExpect(jsonPath("$.body.batchId").value(id))
        .andExpect(jsonPath("$.body.version").value(1))
        .andExpect(jsonPath("$.body.domain").value("VISIT"))
        .andExpect(jsonPath("$.body.records.length()").value(1))
        .andExpect(jsonPath("$.body.records[0].department").value("内科"))
        .andReturn();
    var body = json.readTree(result.getResponse().getContentAsByteArray()).get("body");
    assertFalse(body.toString().contains("secret-"));
    assertFalse(body.toString().contains("合成姓名"));
    assertEquals(4, body.get("records").get(0).size());
    pilot.revokeBatch(reviewer.user(), id, "合成撤回");
    mvc.perform(as(admin, get(API + "bootstrap")).header("X-Pilot-Published", id + ":1"))
        .andExpect(status().isOk()).andExpect(jsonPath("$.published").value(""));
    mvc.perform(as(op, post(BRIDGE)).contentType("application/json").content(input))
        .andExpect(status().isConflict());
  }
}
