package com.lingshu.medgov.pilot;

import java.io.*;
import java.math.BigDecimal;
import java.nio.ByteBuffer;
import java.nio.charset.*;
import java.security.MessageDigest;
import java.time.*;
import java.util.*;
import java.util.regex.Pattern;
import java.util.stream.Collectors;
import org.apache.commons.csv.*;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;
import org.springframework.web.multipart.MultipartFile;

@Service
public class PilotService {
  public static final List<String> VISIT_FIELDS =
      List.of("patientId", "visitId", "department", "visitDate");
  public static final List<String> LAB_FIELDS =
      List.of(
          "patientId",
          "visitId",
          "department",
          "visitDate",
          "testName",
          "value",
          "unit",
          "testDate");
  public static final List<String> EXPORT_FIELDS =
      List.of(
          "patientKey",
          "visitKey",
          "department",
          "visitDate",
          "testName",
          "value",
          "unit",
          "testDate");
  private static final Set<String> EDITABLE =
      Set.of("RECEIVED", "READY_REVIEW", "REJECTED", "FAILED");
  private static final Pattern PRIVACY =
      Pattern.compile(
          "(?i)(?<![0-9])1[3-9][0-9]{9}(?![0-9])|(?<![0-9])[0-9]{17}[0-9X](?![0-9])|[A-Z0-9._%+-]+@[A-Z0-9.-]+\\.[A-Z]{2,}|(?:姓名|身份证|手机号|电话|住址|patientname|phone|email)\\s*[:：=]");
  private final PilotStore db;
  private final PilotFiles files;
  private final PilotAuth auth;

  public PilotService(PilotStore db, PilotFiles files, PilotAuth auth) {
    this.db = db;
    this.files = files;
    this.auth = auth;
  }

  private record CsvData(List<String> headers, List<Map<String, String>> rows) {}

  public record Download(byte[] bytes, String filename) {}

  public List<Map<String, Object>> publishedBatches(PilotAuth.User actor) {
    PilotAuth.require(actor, "ADMIN", "OPERATOR", "REVIEWER", "VIEWER");
    return db.list("BATCH").stream()
        .filter(b -> "PUBLISHED".equals(b.get("status")))
        .map(
            b ->
                Map.<String, Object>of(
                    "id",
                    b.get("id"),
                    "name",
                    b.get("name"),
                    "domain",
                    b.get("domain"),
                    "version",
                    b.get("version"),
                    "validRows",
                    b.get("validRows"),
                    "purpose",
                    b.get("purpose")))
        .toList();
  }

  public List<Map<String, Object>> batches(PilotAuth.User actor) {
    manager(actor);
    return db.list("BATCH").stream().map(this::publicView).toList();
  }

  public Map<String, Object> batch(PilotAuth.User actor, String id) {
    manager(actor);
    return publicView(db.get("BATCH", id));
  }

  @Transactional
  public Map<String, Object> upload(
      PilotAuth.User actor, MultipartFile file, String name, String purpose, String domain)
      throws IOException {
    operator(actor);
    domain = domain(domain);
    name = text(name, "批次名称", 100);
    purpose = text(purpose, "数据用途", 300);
    if (file == null || file.isEmpty()) throw PilotException.bad("请选择一个非空CSV文件");
    if (file.getSize() > 5 * 1024 * 1024) throw new PilotException(413, "单个CSV文件不能超过5MB");
    String filename = Optional.ofNullable(file.getOriginalFilename()).orElse("");
    if (!filename.toLowerCase(Locale.ROOT).endsWith(".csv"))
      throw PilotException.bad("当前仅支持CSV，不接收DICOM、PDF或原始文本");
    filename = filename.replace('\\', '/');
    filename = filename.substring(filename.lastIndexOf('/') + 1);
    if (filename.length() > 150) throw PilotException.bad("文件名过长");
    byte[] bytes = file.getBytes();
    CsvData csv = readCsv(bytes);
    String hash = sha(bytes);
    // Serialise duplicate checks with inserts. This also makes simultaneous uploads idempotent.
    db.jdbc()
        .queryForObject(
            "SELECT setting_value FROM pilot_settings WHERE name='setup_lock' FOR UPDATE",
            String.class);
    for (var existing : db.list("BATCH")) {
      if (hash.equals(existing.get("fileHash")) && domain.equals(existing.get("domain"))) {
        if (!purpose.equals(existing.get("purpose")))
          throw PilotException.conflict("此文件已有不同用途的批次，请先核对授权范围，不自动复用");
        var view = publicView(existing);
        view.put("duplicate", true);
        return view;
      }
    }
    String id = UUID.randomUUID().toString();
    Map<String, Object> b = new LinkedHashMap<>();
    b.put("id", id);
    b.put("name", name);
    b.put("purpose", purpose);
    b.put("domain", domain);
    b.put("status", "RECEIVED");
    b.put("version", 0);
    b.put("fileName", filename);
    b.put("fileHash", hash);
    b.put("fileSize", bytes.length);
    b.put("headers", csv.headers());
    b.put("mapping", Map.of());
    b.put("totalRows", csv.rows().size());
    b.put("validRows", 0);
    b.put("issueRows", 0);
    b.put("excludedRows", 0);
    b.put("createdBy", actor.id());
    b.put("createdByName", actor.displayName());
    b.put("createdAt", now());
    b.put("updatedAt", now());
    files.put(id, bytes);
    try {
      db.insert("BATCH", null, b);
      db.audit(actor.id(), "BATCH_UPLOAD", id, "文件完整保存，数据行数 " + csv.rows().size());
    } catch (RuntimeException e) {
      files.delete(id);
      throw e;
    }
    return publicView(b);
  }

  @Transactional
  public Map<String, Object> process(
      PilotAuth.User actor, String id, Map<String, String> mapping, String templateName) {
    operator(actor);
    Map<String, Object> b = db.lock("BATCH", id);
    editable(b);
    String domain = s(b, "domain");
    validateMapping(domain, mapping);
    CsvData csv = readCsv(files.get(id));
    for (String h : mapping.values())
      if (!csv.headers().contains(h)) throw PilotException.bad("映射引用了不存在的源字段");
    int version = num(b, "version") + 1;
    db.deleteChildren("RECORD", id);
    db.deleteChildren("ISSUE", id);
    Set<String> seen = new HashSet<>();
    Set<String> publishedIds =
        db.list("BATCH").stream()
            .filter(x -> "PUBLISHED".equals(x.get("status")))
            .map(x -> s(x, "id"))
            .collect(Collectors.toSet());
    for (var r : db.list("RECORD"))
      if (publishedIds.contains(s(r, "batchId")) && "VALID".equals(r.get("status")))
        seen.add(s(r, "_dedupe"));
    int row = 1;
    for (Map<String, String> source : csv.rows()) {
      row++;
      Map<String, String> values = new LinkedHashMap<>();
      for (String target : fields(domain))
        values.put(target, source.getOrDefault(mapping.get(target), "").trim());
      Map<String, Object> record = new LinkedHashMap<>();
      record.put("id", UUID.randomUUID().toString());
      record.put("batchId", id);
      record.put("batchVersion", version);
      record.put("rowNumber", row);
      record.put("domain", domain);
      List<Map<String, Object>> problems = new ArrayList<>();
      for (String f : fields(domain))
        if (values.get(f).isBlank()) problems.add(issue(id, row, "REQUIRED", f, "必填字段为空"));
      for (String f : List.of("department", "testName", "unit")) {
        String v = values.getOrDefault(f, "");
        if (v.length() > 100) problems.add(issue(id, row, "RANGE", f, "字段长度超过100字，不能作为结构化值发布"));
        if (PRIVACY.matcher(v).find())
          problems.add(issue(id, row, "PRIVACY", f, "结构化字段疑似含直接身份信息，请隔离并修正源文件"));
        // Unsafe or suspicious values are never exposed through record APIs, even for blocked rows.
        record.put(f, v.length() > 100 || PRIVACY.matcher(v).find() ? "[已隐藏]" : v);
      }
      for (String f :
          domain.equals("LAB") ? List.of("visitDate", "testDate") : List.of("visitDate")) {
        String v = values.get(f);
        record.put(f, "");
        if (!v.isBlank())
          try {
            LocalDate date = LocalDate.parse(v);
            if (!v.matches("\\d{4}-\\d{2}-\\d{2}")) throw new IllegalArgumentException();
            if (date.isBefore(LocalDate.of(1900, 1, 1))
                || date.isAfter(LocalDate.now(ZoneOffset.UTC).plusDays(1)))
              problems.add(issue(id, row, "RANGE", f, "日期超出允许的数据范围"));
            else record.put(f, v);
          } catch (Exception e) {
            problems.add(issue(id, row, "DATE", f, "日期应为有效的YYYY-MM-DD"));
          }
      }
      if (domain.equals("LAB")) {
        String v = values.get("value");
        if (!v.isBlank())
          try {
            BigDecimal number = new BigDecimal(v);
            if (number.abs().compareTo(new BigDecimal("1000000")) > 0)
              problems.add(issue(id, row, "RANGE", "value", "数值超过数据异常保护范围，此范围不是临床参考范围"));
            else record.put("value", number);
          } catch (Exception e) {
            problems.add(issue(id, row, "TYPE", "value", "检验值必须是有限数值"));
          }
      } else {
        record.remove("testName");
        record.remove("unit");
      }
      String patient = values.get("patientId"), visit = values.get("visitId");
      record.put(
          "patientKey",
          patient.isBlank()
              ? ""
              : files.pseudonym("patient", db.json(List.of(auth.hospitalId(), patient))));
      record.put(
          "visitKey",
          patient.isBlank() || visit.isBlank()
              ? ""
              : files.pseudonym("visit", db.json(List.of(auth.hospitalId(), patient, visit))));
      String fingerprint = files.pseudonym("record", domain + "|" + db.json(values));
      record.put("_dedupe", fingerprint);
      if (!seen.add(fingerprint))
        problems.add(issue(id, row, "DUPLICATE", "record", "与本文件或已发布数据中的一条记录重复"));
      record.put("status", problems.isEmpty() ? "VALID" : "BLOCKED");
      db.insert("RECORD", id, record);
      for (var problem : problems) db.insert("ISSUE", id, problem);
    }
    b.put("lastProcessedBy", actor.id());
    b.put("lastModifiedBy", actor.id());
    b.put("mapping", new LinkedHashMap<>(mapping));
    b.put("version", version);
    b.put("status", "READY_REVIEW");
    b.remove("reviewedBy");
    b.remove("reviewComment");
    b.remove("reviewedAt");
    recount(b);
    db.save(b);
    if (templateName != null && !templateName.isBlank())
      saveTemplate(actor, templateName, domain, mapping);
    db.audit(
        actor.id(),
        "BATCH_PROCESS",
        id,
        "版本 " + version + "，有效 " + b.get("validRows") + "，问题 " + b.get("issueRows"));
    return publicView(b);
  }

  public List<Map<String, Object>> records(PilotAuth.User actor, String id) {
    manager(actor);
    db.get("BATCH", id);
    return db.children("RECORD", id).stream()
        .sorted(Comparator.comparingInt(x -> num(x, "rowNumber")))
        .map(this::publicView)
        .toList();
  }

  public List<Map<String, Object>> issues(PilotAuth.User actor, String id) {
    manager(actor);
    db.get("BATCH", id);
    return db.children("ISSUE", id).stream()
        .sorted(Comparator.comparingInt(x -> num(x, "rowNumber")))
        .map(this::publicView)
        .toList();
  }

  @Transactional
  public Map<String, Object> exclude(
      PilotAuth.User actor, String id, List<Integer> rows, String reason) {
    operator(actor);
    reason = text(reason, "隔离理由", 300);
    var b = db.lock("BATCH", id);
    if (!Set.of("READY_REVIEW", "REJECTED").contains(s(b, "status")))
      throw PilotException.conflict("请先处理批次后再隔离问题行");
    if (rows == null || rows.isEmpty() || rows.size() > 10000)
      throw PilotException.bad("请选择需要隔离的问题行");
    Set<Integer> selected = new HashSet<>(rows);
    var records = db.children("RECORD", id);
    Set<Integer> found = new HashSet<>();
    for (var r : records)
      if (selected.contains(num(r, "rowNumber"))) {
        if (!Set.of("BLOCKED", "EXCLUDED").contains(s(r, "status")))
          throw PilotException.bad("只允许隔离有阻断问题的行");
        found.add(num(r, "rowNumber"));
      }
    if (!found.equals(selected)) throw PilotException.bad("选择的行号不存在");
    for (var r : records)
      if (selected.contains(num(r, "rowNumber"))) {
        r.put("status", "EXCLUDED");
        db.save(r);
      }
    for (var i : db.children("ISSUE", id))
      if (selected.contains(num(i, "rowNumber"))) {
        i.put("resolved", true);
        i.put("resolutionReason", reason);
        i.put("resolvedBy", actor.id());
        db.save(i);
      }
    b.put("lastModifiedBy", actor.id());
    b.put("status", "READY_REVIEW");
    b.remove("reviewedBy");
    b.remove("reviewComment");
    recount(b);
    db.save(b);
    db.audit(actor.id(), "ROWS_EXCLUDE", id, "隔离问题行 " + selected.size() + " 条，理由留存在问题记录");
    return publicView(b);
  }

  @Transactional
  public Map<String, Object> reviewBatch(
      PilotAuth.User actor, String id, String decision, String comment) {
    reviewer(actor);
    decision = decision(decision);
    comment = text(comment, "审核意见", 300);
    var b = db.lock("BATCH", id);
    if (actor.id().equals(b.get("createdBy"))
        || actor.id().equals(b.get("lastProcessedBy"))
        || actor.id().equals(b.get("lastModifiedBy")))
      throw PilotException.forbidden("上传者或本版本处理/隔离操作者不能自审，请交由另一账号复核");
    if (!"READY_REVIEW".equals(b.get("status"))) throw PilotException.conflict("批次未处于待复核状态");
    recount(b);
    if ("APPROVE".equals(decision)) {
      // Processing is only an early check. Serialize final publications and recheck the
      // committed data so two separately prepared batches cannot publish the same record.
      db.jdbc()
          .queryForObject(
              "SELECT setting_value FROM pilot_settings WHERE name='setup_lock' FOR UPDATE",
              String.class);
      Set<String> published =
          db.list("BATCH").stream()
              .filter(x -> "PUBLISHED".equals(x.get("status")))
              .map(x -> s(x, "id"))
              .collect(Collectors.toSet());
      Set<String> fingerprints =
          db.list("RECORD").stream()
              .filter(x -> published.contains(s(x, "batchId")) && "VALID".equals(x.get("status")))
              .map(x -> s(x, "_dedupe"))
              .collect(Collectors.toSet());
      if (db.children("RECORD", id).stream()
          .anyMatch(
              x -> "VALID".equals(x.get("status")) && fingerprints.contains(s(x, "_dedupe")))) {
        throw PilotException.conflict("已有批次发布了相同记录，请重新处理本批次并隔离重复行后再审核");
      }
      if (num(b, "issueRows") > 0 || num(b, "validRows") == 0)
        throw PilotException.conflict("仍有未隔离的阻断问题，或没有可发布记录");
      if (num(b, "totalRows") != num(b, "validRows") + num(b, "excludedRows"))
        throw PilotException.conflict("数据数量不一致，禁止发布");
      b.put("status", "PUBLISHED");
    } else b.put("status", "REJECTED");
    b.put("reviewedBy", actor.id());
    b.put("reviewComment", comment);
    b.put("reviewedAt", now());
    db.save(b);
    db.audit(actor.id(), "BATCH_" + decision, id, "审核版本 " + b.get("version"));
    return publicView(b);
  }

  @Transactional
  public Map<String, Object> revokeBatch(PilotAuth.User actor, String id, String reason) {
    reviewer(actor);
    text(reason, "撤回理由", 300);
    var b = db.lock("BATCH", id);
    if (!"PUBLISHED".equals(b.get("status"))) throw PilotException.conflict("只可撤回已发布批次");
    b.put("status", "REVOKED");
    b.put("revokeReason", reason);
    db.save(b);
    for (var e : db.children("EXPORT", id)) {
      var locked = db.lock("EXPORT", s(e, "id"));
      if (!Set.of("REJECTED", "REVOKED").contains(s(locked, "status"))) {
        locked.put("status", "REVOKED");
        locked.put("revokeReason", "来源批次已撤回");
        db.save(locked);
      }
    }
    db.audit(actor.id(), "BATCH_REVOKE", id, "批次已撤回，关联导出不可下载");
    return publicView(b);
  }

  public Map<String, Object> query(
      PilotAuth.User actor,
      String batchId,
      String patientKey,
      String department,
      String from,
      String to,
      int page,
      int pageSize) {
    PilotAuth.require(actor, "ADMIN", "OPERATOR", "REVIEWER", "VIEWER");
    if (page < 1 || pageSize < 1 || pageSize > 100) throw PilotException.bad("页码需大于0，每页1–100条");
    LocalDate start = filterDate(from), end = filterDate(to);
    if (start != null && end != null && start.isAfter(end))
      throw PilotException.bad("开始日期不能晚于结束日期");
    Set<String> published =
        db.list("BATCH").stream()
            .filter(b -> "PUBLISHED".equals(b.get("status")))
            .filter(b -> blank(batchId) || batchId.equals(b.get("id")))
            .map(b -> s(b, "id"))
            .collect(Collectors.toSet());
    var found =
        db.list("RECORD").stream()
            .filter(r -> published.contains(s(r, "batchId")) && "VALID".equals(r.get("status")))
            .filter(r -> blank(patientKey) || patientKey.equals(r.get("patientKey")))
            .filter(r -> blank(department) || department.equals(r.get("department")))
            .filter(r -> start == null || !LocalDate.parse(s(r, "visitDate")).isBefore(start))
            .filter(r -> end == null || !LocalDate.parse(s(r, "visitDate")).isAfter(end))
            .sorted(
                Comparator.<Map<String, Object>, String>comparing(r -> s(r, "visitDate"))
                    .reversed()
                    .thenComparing(r -> s(r, "id")))
            .toList();
    long offset = (long) (page - 1) * pageSize;
    var items = found.stream().skip(offset).limit(pageSize).map(this::publicView).toList();
    db.audit(
        actor.id(),
        "RECORD_QUERY",
        blank(batchId) ? "PUBLISHED" : batchId,
        "结构化查询，命中记录 " + found.size());
    return Map.of("items", items, "total", found.size(), "page", page, "pageSize", pageSize);
  }

  public List<Map<String, Object>> templates(PilotAuth.User actor) {
    manager(actor);
    return db.list("TEMPLATE").stream().map(this::publicView).toList();
  }

  @Transactional
  public Map<String, Object> saveTemplate(
      PilotAuth.User actor, String name, String domain, Map<String, String> mapping) {
    operator(actor);
    name = text(name, "模板名称", 100);
    domain = domain(domain);
    validateMapping(domain, mapping);
    db.jdbc()
        .queryForObject(
            "SELECT setting_value FROM pilot_settings WHERE name='setup_lock' FOR UPDATE",
            String.class);
    Map<String, Object> t = null;
    for (var old : db.list("TEMPLATE"))
      if (name.equals(old.get("name")) && domain.equals(old.get("domain"))) {
        t = old;
        break;
      }
    if (t == null) {
      t = new LinkedHashMap<>();
      t.put("id", UUID.randomUUID().toString());
      t.put("createdAt", now());
      t.put("name", name);
      t.put("domain", domain);
      t.put("mapping", new LinkedHashMap<>(mapping));
      db.insert("TEMPLATE", null, t);
    } else {
      t.put("mapping", new LinkedHashMap<>(mapping));
      db.save(t);
    }
    db.audit(actor.id(), "TEMPLATE_SAVE", s(t, "id"), "保存字段映射模板");
    return publicView(t);
  }

  @Transactional
  public Map<String, Object> requestExport(
      PilotAuth.User actor,
      String batchId,
      List<String> selectedFields,
      String purpose,
      Integer hours,
      Integer maxDownloads) {
    PilotAuth.require(actor, "ADMIN", "OPERATOR", "REVIEWER", "VIEWER");
    purpose = text(purpose, "导出用途", 300);
    var b = db.lock("BATCH", batchId);
    if (!"PUBLISHED".equals(b.get("status"))) throw PilotException.conflict("只能申请导出已发布批次");
    if (selectedFields == null
        || selectedFields.isEmpty()
        || selectedFields.size() > 8
        || new HashSet<>(selectedFields).size() != selectedFields.size()
        || !EXPORT_FIELDS.containsAll(selectedFields)) throw PilotException.bad("请选择有效且不重复的导出字段");
    if ("VISIT".equals(b.get("domain")) && !EXPORT_FIELDS.subList(0, 4).containsAll(selectedFields))
      throw PilotException.bad("就诊批次不包含检验字段");
    int ttl = hours == null ? 24 : hours, limit = maxDownloads == null ? 1 : maxDownloads;
    if (ttl < 1 || ttl > 72 || limit < 1 || limit > 5)
      throw PilotException.bad("有效期为1–72小时，下载次数为1–5次");
    for (var existing : db.children("EXPORT", batchId)) {
      boolean active =
          Set.of("PENDING_FIRST", "PENDING_SECOND", "APPROVED").contains(s(existing, "status"))
              && Instant.now().isBefore(Instant.parse(s(existing, "expiresAt")))
              && num(existing, "downloadCount") < num(existing, "maxDownloads");
      if (active
          && actor.id().equals(existing.get("requestedBy"))
          && purpose.equals(existing.get("purpose"))
          && num(existing, "batchVersion") == num(b, "version")
          && strings(existing.get("fields")).equals(selectedFields)
          && num(existing, "_requestedTtl") == ttl
          && num(existing, "maxDownloads") == limit) return exportView(existing);
    }

    var rows =
        db.children("RECORD", batchId).stream()
            .filter(r -> "VALID".equals(r.get("status")))
            .sorted(Comparator.comparingInt(r -> num(r, "rowNumber")))
            .toList();
    if (rows.isEmpty()) throw PilotException.conflict("没有可导出的有效记录");
    Map<String, Object> e = new LinkedHashMap<>();
    e.put("id", UUID.randomUUID().toString());
    e.put("batchId", batchId);
    e.put("batchName", b.get("name"));
    e.put("batchVersion", b.get("version"));
    e.put("fields", List.copyOf(selectedFields));
    e.put("purpose", purpose);
    e.put("status", "PENDING_FIRST");
    e.put("requestedBy", actor.id());
    e.put("requestedByName", actor.displayName());
    e.put("createdAt", now());
    e.put("expiresAt", Instant.now().plusSeconds(ttl * 3600L).toString());
    e.put("maxDownloads", limit);
    e.put("downloadCount", 0);
    e.put("recordCount", rows.size());
    e.put("reviewComments", new ArrayList<String>());
    e.put("_recordIds", rows.stream().map(r -> s(r, "id")).toList());
    e.put("_requestedTtl", ttl);
    e.put("fileHash", sha(renderCsv(selectedFields, rows)));
    db.insert("EXPORT", batchId, e);
    db.audit(
        actor.id(),
        "EXPORT_REQUEST",
        s(e, "id"),
        "固定批次版本 " + b.get("version") + "，记录 " + rows.size() + "，字段 " + selectedFields.size());
    return exportView(e);
  }

  public List<Map<String, Object>> exports(PilotAuth.User actor) {
    PilotAuth.require(actor, "ADMIN", "OPERATOR", "REVIEWER", "VIEWER");
    return db.list("EXPORT").stream()
        .filter(e -> canReview(actor) || actor.id().equals(e.get("requestedBy")))
        .map(this::exportView)
        .toList();
  }

  @Transactional
  public Map<String, Object> reviewExport(
      PilotAuth.User actor, String id, String decision, String comment) {
    reviewer(actor);
    decision = decision(decision);
    comment = text(comment, "审核意见", 300);
    Map<String, Object> preliminary = db.get("EXPORT", id);
    var batch = db.lock("BATCH", s(preliminary, "batchId"));
    var e = db.lock("EXPORT", id);
    requireLiveExport(e, batch);
    if (actor.id().equals(e.get("requestedBy"))) throw PilotException.forbidden("申请人不能审批自己的导出申请");
    if (!Set.of("PENDING_FIRST", "PENDING_SECOND").contains(s(e, "status")))
      throw PilotException.conflict("申请当前状态不允许审核");
    if (actor.id().equals(e.get("firstReviewer")))
      throw PilotException.forbidden("第二次审核必须由另一名真实账号完成");
    List<String> comments = strings(e.get("reviewComments"));
    comments.add(comment);
    e.put("reviewComments", comments);
    if ("REJECT".equals(decision)) e.put("status", "REJECTED");
    else if ("PENDING_FIRST".equals(e.get("status"))) {
      e.put("firstReviewer", actor.id());
      e.put("status", "PENDING_SECOND");
    } else {
      e.put("secondReviewer", actor.id());
      e.put("status", "APPROVED");
    }
    db.save(e);
    db.audit(actor.id(), "EXPORT_" + decision, id, "审核后状态 " + e.get("status"));
    return exportView(e);
  }

  @Transactional
  public Map<String, Object> revokeExport(PilotAuth.User actor, String id, String reason) {
    text(reason, "撤销理由", 300);
    var preliminary = db.get("EXPORT", id);
    db.lock("BATCH", s(preliminary, "batchId"));
    var e = db.lock("EXPORT", id);
    if (!canReview(actor) && !actor.id().equals(e.get("requestedBy")))
      throw PilotException.forbidden("只能撤销自己的申请");
    if (Set.of("REJECTED", "REVOKED").contains(s(e, "status")))
      throw PilotException.conflict("申请已关闭");
    e.put("status", "REVOKED");
    e.put("revokeReason", reason);
    db.save(e);
    db.audit(actor.id(), "EXPORT_REVOKE", id, "下载授权撤销");
    return exportView(e);
  }

  @Transactional
  public Download download(PilotAuth.User actor, String id) {
    var preliminary = db.get("EXPORT", id);
    var b = db.lock("BATCH", s(preliminary, "batchId"));
    var e = db.lock("EXPORT", id);
    if (!actor.id().equals(e.get("requestedBy"))) throw PilotException.forbidden("仅申请人可使用自己的下载授权");
    requireLiveExport(e, b);
    if (!"APPROVED".equals(e.get("status"))) throw PilotException.forbidden("导出尚未完成两名不同账号审核");
    if (num(e, "downloadCount") >= num(e, "maxDownloads"))
      throw PilotException.forbidden("下载次数已用尽，请重新申请");
    Set<String> ids = new HashSet<>(strings(e.get("_recordIds")));
    var rows =
        db.children("RECORD", s(e, "batchId")).stream()
            .filter(r -> ids.contains(s(r, "id")) && "VALID".equals(r.get("status")))
            .sorted(Comparator.comparingInt(r -> num(r, "rowNumber")))
            .toList();
    if (rows.size() != num(e, "recordCount")) throw PilotException.conflict("导出记录范围已变化，请重新申请");
    byte[] bytes = renderCsv(strings(e.get("fields")), rows);
    if (!sha(bytes).equals(e.get("fileHash"))) throw PilotException.conflict("导出内容与获准快照不一致，禁止下载");
    e.put("downloadCount", num(e, "downloadCount") + 1);
    db.save(e);
    db.audit(
        actor.id(),
        "EXPORT_DOWNLOAD",
        id,
        "下载次数 " + e.get("downloadCount") + "，文件摘要 " + e.get("fileHash"));
    return new Download(bytes, "pilot-export-" + id + ".csv");
  }

  public List<Map<String, Object>> audit(PilotAuth.User actor, int limit) {
    reviewer(actor);
    if (limit < 1 || limit > 500) throw PilotException.bad("审计条数应为1–500");
    return db.audit(limit);
  }

  private void requireLiveExport(Map<String, Object> e, Map<String, Object> b) {
    if (!"PUBLISHED".equals(b.get("status")) || num(b, "version") != num(e, "batchVersion"))
      throw PilotException.conflict("来源批次已撤回或版本改变，原授权失效");
    if (!Instant.now().isBefore(Instant.parse(s(e, "expiresAt"))))
      throw PilotException.forbidden("导出申请已过期，请重新申请");
    if (Set.of("REVOKED", "REJECTED").contains(s(e, "status")))
      throw PilotException.forbidden("导出申请已撤销或被拒绝");
  }

  private Map<String, Object> exportView(Map<String, Object> e) {
    var v = publicView(e);
    if (!Set.of("REVOKED", "REJECTED").contains(s(e, "status"))
        && !Instant.now().isBefore(Instant.parse(s(e, "expiresAt")))) v.put("status", "EXPIRED");
    return v;
  }

  private byte[] renderCsv(List<String> fields, List<Map<String, Object>> rows) {
    try {
      StringWriter out = new StringWriter();
      out.write('\ufeff');
      try (CSVPrinter printer = new CSVPrinter(out, CSVFormat.DEFAULT)) {
        printer.printRecord(fields);
        for (var row : rows) {
          List<String> values = new ArrayList<>();
          for (String f : fields) {
            Object value = row.get(f);
            String cell = value == null ? "" : String.valueOf(value);
            String stripped = cell.stripLeading();
            if (!stripped.isEmpty() && "=+-@".indexOf(stripped.charAt(0)) >= 0
                || cell.startsWith("\t")
                || cell.startsWith("\r")
                || cell.startsWith("\n")) cell = "'" + cell;
            values.add(cell);
          }
          printer.printRecord(values);
        }
      }
      return out.toString().getBytes(StandardCharsets.UTF_8);
    } catch (IOException e) {
      throw new IllegalStateException("导出文件生成失败", e);
    }
  }

  private CsvData readCsv(byte[] bytes) {
    if (bytes.length > 5 * 1024 * 1024) throw new PilotException(413, "文件超过5MB");
    try {
      String input =
          StandardCharsets.UTF_8
              .newDecoder()
              .onMalformedInput(CodingErrorAction.REPORT)
              .onUnmappableCharacter(CodingErrorAction.REPORT)
              .decode(ByteBuffer.wrap(bytes))
              .toString();
      if (input.startsWith("\ufeff")) input = input.substring(1);
      if (input.indexOf('\0') >= 0) throw PilotException.bad("CSV中包含非法二进制内容");
      CSVFormat format =
          CSVFormat.DEFAULT
              .builder()
              .setHeader()
              .setSkipHeaderRecord(true)
              .setIgnoreEmptyLines(false)
              .setAllowMissingColumnNames(false)
              .setDuplicateHeaderMode(DuplicateHeaderMode.DISALLOW)
              .build();
      try (CSVParser parser = CSVParser.parse(input, format)) {
        List<String> headers = parser.getHeaderNames();
        if (headers.isEmpty()
            || headers.size() > 64
            || headers.stream().anyMatch(h -> h.isBlank() || h.length() > 100))
          throw PilotException.bad("CSV表头不能为空，最多64列，每列名称最多100字");
        List<Map<String, String>> rows = new ArrayList<>();
        for (CSVRecord r : parser) {
          if (rows.size() >= 10000) throw PilotException.bad("单批最多10000条数据行");
          if (!r.isConsistent())
            throw PilotException.bad("CSV第" + (r.getRecordNumber() + 1) + "条记录列数与表头不符");
          Map<String, String> row = r.toMap();
          if (row.values().stream().anyMatch(v -> v.length() > 10000))
            throw PilotException.bad("单元格内容过长，当前仅接收结构化数据");
          rows.add(row);
        }
        if (rows.isEmpty()) throw PilotException.bad("CSV只有表头，没有数据行");
        return new CsvData(List.copyOf(headers), rows);
      }
    } catch (PilotException e) {
      throw e;
    } catch (CharacterCodingException e) {
      throw PilotException.bad("请将CSV保存为UTF-8编码后重试");
    } catch (Exception e) {
      throw PilotException.bad("CSV格式不正确，请检查引号、分隔符和列数");
    }
  }

  private Map<String, Object> issue(
      String batchId, int row, String rule, String field, String message) {
    Map<String, Object> i = new LinkedHashMap<>();
    i.put("id", UUID.randomUUID().toString());
    i.put("batchId", batchId);
    i.put("rowNumber", row);
    i.put("rule", rule);
    i.put("field", field);
    i.put("message", message);
    i.put("resolved", false);
    return i;
  }

  private void recount(Map<String, Object> b) {
    var rows = db.children("RECORD", s(b, "id"));
    b.put("validRows", (int) rows.stream().filter(r -> "VALID".equals(r.get("status"))).count());
    b.put("issueRows", (int) rows.stream().filter(r -> "BLOCKED".equals(r.get("status"))).count());
    b.put(
        "excludedRows",
        (int) rows.stream().filter(r -> "EXCLUDED".equals(r.get("status"))).count());
  }

  private void validateMapping(String domain, Map<String, String> mapping) {
    if (mapping == null
        || !mapping.keySet().equals(new HashSet<>(fields(domain)))
        || mapping.values().stream().anyMatch(v -> v == null || v.isBlank())
        || new HashSet<>(mapping.values()).size() != mapping.size())
      throw PilotException.bad("请为所有目标字段选择不同的源字段，不支持额外目标字段");
    Set<String> sensitive =
        Set.of(
            "姓名",
            "患者姓名",
            "病人姓名",
            "身份证",
            "身份证号",
            "住址",
            "地址",
            "电话",
            "手机号",
            "证件号",
            "邮箱",
            "name",
            "patientname",
            "phone",
            "mobile",
            "tel",
            "email",
            "address",
            "idcard",
            "patientid",
            "personid",
            "rawpatientkey",
            "pat",
            "visitid",
            "visit");
    for (var entry : mapping.entrySet()) {
      String normalized = entry.getValue().replaceAll("[_\\s-]", "").toLowerCase(Locale.ROOT);
      if (!Set.of("patientId", "visitId").contains(entry.getKey())
          && sensitive.contains(normalized)) throw PilotException.bad("直接身份字段不能映射为公开的科室、检验或日期字段");
    }
  }

  private List<String> fields(String domain) {
    return domain.equals("LAB") ? LAB_FIELDS : VISIT_FIELDS;
  }

  private String domain(String d) {
    if (!Set.of("VISIT", "LAB").contains(d == null ? "" : d))
      throw PilotException.bad("当前只支持VISIT就诊或LAB检验CSV");
    return d;
  }

  private String decision(String d) {
    if (!Set.of("APPROVE", "REJECT").contains(d == null ? "" : d))
      throw PilotException.bad("审核决定应为APPROVE或REJECT");
    return d;
  }

  private void editable(Map<String, Object> b) {
    if (!EDITABLE.contains(s(b, "status"))) throw PilotException.conflict("已发布或撤回批次不可修改；请创建新批次");
  }

  private static void operator(PilotAuth.User a) {
    PilotAuth.require(a, "ADMIN", "OPERATOR");
  }

  private static void manager(PilotAuth.User a) {
    PilotAuth.require(a, "ADMIN", "OPERATOR", "REVIEWER");
  }

  private static void reviewer(PilotAuth.User a) {
    PilotAuth.require(a, "ADMIN", "REVIEWER");
  }

  private static boolean canReview(PilotAuth.User a) {
    return Set.of("ADMIN", "REVIEWER").contains(a.role());
  }

  private Map<String, Object> publicView(Map<String, Object> data) {
    Set<String> allowed;
    if (data.containsKey("requestedBy"))
      allowed =
          Set.of(
              "id",
              "batchId",
              "batchName",
              "batchVersion",
              "fields",
              "purpose",
              "status",
              "requestedBy",
              "requestedByName",
              "createdAt",
              "expiresAt",
              "maxDownloads",
              "downloadCount",
              "recordCount",
              "firstReviewer",
              "secondReviewer",
              "reviewComments",
              "fileHash");
    else if (data.containsKey("fileHash"))
      allowed =
          Set.of(
              "id",
              "name",
              "purpose",
              "domain",
              "status",
              "version",
              "fileName",
              "fileHash",
              "fileSize",
              "headers",
              "mapping",
              "totalRows",
              "validRows",
              "issueRows",
              "excludedRows",
              "createdBy",
              "createdByName",
              "createdAt",
              "updatedAt",
              "reviewedBy",
              "reviewComment",
              "duplicate");
    else if (data.containsKey("rule"))
      allowed =
          Set.of(
              "id",
              "batchId",
              "rowNumber",
              "rule",
              "field",
              "message",
              "resolved",
              "resolutionReason");
    else if (data.containsKey("rowNumber"))
      allowed =
          Set.of(
              "id",
              "batchId",
              "batchVersion",
              "rowNumber",
              "domain",
              "patientKey",
              "visitKey",
              "department",
              "visitDate",
              "testName",
              "value",
              "unit",
              "testDate",
              "status");
    else allowed = Set.of("id", "name", "domain", "mapping", "createdAt");
    Map<String, Object> view = new LinkedHashMap<>();
    data.forEach(
        (k, v) -> {
          if (allowed.contains(k)) view.put(k, v);
        });
    return view;
  }

  private static String text(String value, String label, int max) {
    if (value == null || value.isBlank() || value.length() > max)
      throw PilotException.bad(label + "需为1–" + max + "字");
    return value.trim();
  }

  private static boolean blank(String value) {
    return value == null || value.isBlank();
  }

  private static String s(Map<String, Object> m, String key) {
    Object v = m.get(key);
    return v == null ? "" : String.valueOf(v);
  }

  private static int num(Map<String, Object> m, String key) {
    Object n = m.get(key);
    return n instanceof Number ? ((Number) n).intValue() : 0;
  }

  private static List<String> strings(Object o) {
    if (!(o instanceof List<?> list)) return new ArrayList<>();
    return list.stream().map(String::valueOf).collect(Collectors.toCollection(ArrayList::new));
  }

  private static LocalDate filterDate(String value) {
    if (blank(value)) return null;
    try {
      return LocalDate.parse(value);
    } catch (Exception e) {
      throw PilotException.bad("筛选日期格式应为YYYY-MM-DD");
    }
  }

  private static String now() {
    return Instant.now().toString();
  }

  private static String sha(byte[] bytes) {
    try {
      return HexFormat.of().formatHex(MessageDigest.getInstance("SHA-256").digest(bytes));
    } catch (Exception e) {
      throw new IllegalStateException(e);
    }
  }
}
