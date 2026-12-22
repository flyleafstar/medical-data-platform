package com.lingshu.medgov.pilot;

import static org.junit.jupiter.api.Assertions.*;

import com.lingshu.medgov.MedMultimodalGovApplication;
import java.nio.charset.StandardCharsets;
import java.nio.file.*;
import java.util.*;
import org.junit.jupiter.api.Test;
import org.springframework.boot.WebApplicationType;
import org.springframework.boot.builder.SpringApplicationBuilder;
import org.springframework.context.ConfigurableApplicationContext;
import org.springframework.mock.web.MockMultipartFile;

class PilotRestartTest {
  @Test
  void orphanResearchDataCannotBeClaimedThroughFirstTimeSetup() throws Exception {
    Path dir = Files.createTempDirectory("pilot-orphan-");
    Path research = Files.createDirectories(dir.resolve("research"));
    Files.writeString(research.resolve("research.sqlite3"), "existing research data");
    assertThrows(Exception.class, () -> start(dir));
    assertFalse(Files.exists(dir.resolve("database.mv.db")));
    assertFalse(Files.exists(dir.resolve("keys/pilot.key")));
    assertEquals("existing research data", Files.readString(research.resolve("research.sqlite3")));
  }

  @Test
  void pairedAccountStoreDoesNotSilentlyRecreateAMissingResearchDatabase() throws Exception {
    Path dir = Files.createTempDirectory("pilot-paired-");
    try (var context = start(dir)) {
      context.getBean(PilotAuth.class).setup("admin", "StrongPassword123!", "管理员");
      context.getBean(PilotStore.class).jdbc()
          .update("INSERT INTO pilot_settings(name,setting_value) VALUES('research_activated','1')");
    }
    assertThrows(Exception.class, () -> start(dir));
    assertFalse(Files.exists(dir.resolve("research/research.sqlite3")));
  }

  @Test
  void interruptedBatchCredentialsFilesAndPseudonymsSurviveFullContextRestart() throws Exception {
    Path dir = Files.createTempDirectory("pilot-restart-");
    String id, token, patientKey;
    Map<String, String> mapping =
        Map.of("patientId", "pat", "visitId", "visit", "department", "dept", "visitDate", "date");
    try (var context = start(dir)) {
      PilotAuth auth = context.getBean(PilotAuth.class);
      PilotService service = context.getBean(PilotService.class);
      var session = auth.setup("admin", "StrongPassword123!", "管理员");
      token = session.token();
      var batch =
          service.upload(
              session.user(),
              new MockMultipartFile(
                  "file",
                  "safe.csv",
                  "text/csv",
                  "pat,visit,dept,date\nSOURCE-PATIENT,V001,内科,2026-01-01\n"
                      .getBytes(StandardCharsets.UTF_8)),
              "断点测试",
              "合成演练",
              "VISIT");
      id = (String) batch.get("id");
      assertEquals("RECEIVED", batch.get("status"));
      byte[] disk = Files.readAllBytes(dir.resolve("files/" + id + ".csv.enc"));
      assertFalse(new String(disk, StandardCharsets.UTF_8).contains("SOURCE-PATIENT"));
      assertTrue(Files.exists(dir.resolve("keys/pilot.key")));
    }
    try (var context = start(dir)) {
      PilotAuth auth = context.getBean(PilotAuth.class);
      PilotService service = context.getBean(PilotService.class);
      var session = auth.resolve(token);
      assertNotNull(session);
      assertEquals("RECEIVED", service.batch(session.user(), id).get("status"));
      service.process(session.user(), id, mapping, null);
      patientKey = (String) service.records(session.user(), id).get(0).get("patientKey");
      assertFalse((Boolean) auth.status().get("setupRequired"));
    }
    try (var context = start(dir)) {
      var auth = context.getBean(PilotAuth.class);
      var service = context.getBean(PilotService.class);
      var session = auth.resolve(token);
      assertEquals("READY_REVIEW", service.batch(session.user(), id).get("status"));
      assertEquals(patientKey, service.records(session.user(), id).get(0).get("patientKey"));
      service.process(session.user(), id, mapping, null);
      assertEquals(patientKey, service.records(session.user(), id).get(0).get("patientKey"));
    }
  }

  @Test
  void lostKeyNeverGetsSilentlyReplaced() throws Exception {
    Path dir = Files.createTempDirectory("pilot-missing-key-");
    try (var context = start(dir)) {
      context.getBean(PilotAuth.class).setup("admin", "StrongPassword123!", "管理员");
    }
    Files.delete(dir.resolve("keys/pilot.key"));
    assertThrows(Exception.class, () -> start(dir));
    assertFalse(Files.exists(dir.resolve("keys/pilot.key")));
  }

  @Test
  void mismatchedKeyAndHospitalRefuseStartup() throws Exception {
    Path dir = Files.createTempDirectory("pilot-integrity-");
    try (var context = start(dir)) {
      context.getBean(PilotAuth.class).setup("admin", "StrongPassword123!", "管理员");
    }
    byte[] original = Files.readAllBytes(dir.resolve("keys/pilot.key"));
    byte[] replacement = new byte[32];
    new java.security.SecureRandom().nextBytes(replacement);
    Files.write(dir.resolve("keys/pilot.key"), replacement);
    assertThrows(Exception.class, () -> start(dir));
    Files.write(dir.resolve("keys/pilot.key"), original);
    assertThrows(
        Exception.class,
        () ->
            new SpringApplicationBuilder(MedMultimodalGovApplication.class)
                .web(WebApplicationType.NONE)
                .profiles("local")
                .run(
                    "--pilot.data-dir=" + dir,
                    "--spring.datasource.url=jdbc:h2:file:"
                        + dir.resolve("database")
                        + ";DB_CLOSE_ON_EXIT=FALSE",
                    "--pilot.hospital-id=OTHER_HOSPITAL",
                    "--logging.level.root=OFF"));
    try (var context = start(dir)) {
      assertFalse((Boolean) context.getBean(PilotAuth.class).status().get("setupRequired"));
    }
  }

  private ConfigurableApplicationContext start(Path dir) {
    return new SpringApplicationBuilder(MedMultimodalGovApplication.class)
        .web(WebApplicationType.NONE)
        .profiles("local")
        .run(
            "--pilot.data-dir=" + dir,
            "--spring.datasource.url=jdbc:h2:file:"
                + dir.resolve("database")
                + ";DB_CLOSE_ON_EXIT=FALSE",
            "--spring.main.banner-mode=off",
            "--logging.level.root=WARN");
  }
}
