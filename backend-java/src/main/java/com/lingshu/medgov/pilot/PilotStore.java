package com.lingshu.medgov.pilot;

import com.fasterxml.jackson.core.type.TypeReference;
import com.fasterxml.jackson.databind.ObjectMapper;
import java.time.Instant;
import java.util.*;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.stereotype.Repository;

@Repository
public class PilotStore {
  final JdbcTemplate jdbc;
  final ObjectMapper mapper;

  public PilotStore(JdbcTemplate jdbc, ObjectMapper mapper) {
    this.jdbc = jdbc;
    this.mapper = mapper;
  }

  public JdbcTemplate jdbc() {
    return jdbc;
  }

  public String json(Object o) {
    try {
      return mapper.writeValueAsString(o);
    } catch (Exception e) {
      throw new IllegalStateException("数据编码失败", e);
    }
  }

  public Map<String, Object> parse(String s) {
    try {
      return mapper.readValue(s, new TypeReference<LinkedHashMap<String, Object>>() {});
    } catch (Exception e) {
      throw new IllegalStateException("数据解码失败", e);
    }
  }

  public void insert(String kind, String parent, Map<String, Object> data) {
    String time = Instant.now().toString();
    jdbc.update(
        "INSERT INTO pilot_objects(id,kind,parent_id,state,revision,payload,created_at,updated_at)"
            + " VALUES(?,?,?,?,0,?,?,?)",
        data.get("id"),
        kind,
        parent,
        data.get("status"),
        json(data),
        time,
        time);
  }

  public Map<String, Object> get(String kind, String id) {
    return get(kind, id, false);
  }

  public Map<String, Object> lock(String kind, String id) {
    return get(kind, id, true);
  }

  private Map<String, Object> get(String kind, String id, boolean lock) {
    var rows =
        jdbc.query(
            "SELECT payload FROM pilot_objects WHERE id=? AND kind=?" + (lock ? " FOR UPDATE" : ""),
            (r, n) -> parse(r.getString(1)),
            id,
            kind);
    if (rows.isEmpty()) throw new PilotException(404, "未找到指定记录");
    return rows.get(0);
  }

  public void save(Map<String, Object> data) {
    data.put("updatedAt", Instant.now().toString());
    jdbc.update(
        "UPDATE pilot_objects SET payload=?,state=?,revision=revision+1,updated_at=? WHERE id=?",
        json(data),
        data.get("status"),
        data.get("updatedAt"),
        data.get("id"));
  }

  public List<Map<String, Object>> list(String kind) {
    return jdbc.query(
        "SELECT payload FROM pilot_objects WHERE kind=? ORDER BY created_at DESC,id",
        (r, n) -> parse(r.getString(1)),
        kind);
  }

  public List<Map<String, Object>> children(String kind, String parent) {
    return jdbc.query(
        "SELECT payload FROM pilot_objects WHERE kind=? AND parent_id=? ORDER BY created_at,id",
        (r, n) -> parse(r.getString(1)),
        kind,
        parent);
  }

  public void deleteChildren(String kind, String parent) {
    jdbc.update("DELETE FROM pilot_objects WHERE kind=? AND parent_id=?", kind, parent);
  }

  public void audit(String actor, String action, String target, String detail) {
    jdbc.update(
        "INSERT INTO pilot_audit(id,actor,action,target,detail,created_at) VALUES(?,?,?,?,?,?)",
        UUID.randomUUID().toString(),
        actor,
        action,
        target,
        detail,
        Instant.now().toString());
  }

  public List<Map<String, Object>> audit(int limit) {
    return jdbc.query(
        "SELECT id,actor,action,target,detail,created_at FROM pilot_audit ORDER BY seq DESC FETCH"
            + " FIRST ? ROWS ONLY",
        (r, n) ->
            Map.of(
                "id",
                r.getString(1),
                "actor",
                r.getString(2),
                "action",
                r.getString(3),
                "target",
                r.getString(4),
                "detail",
                r.getString(5),
                "createdAt",
                r.getString(6)),
        limit);
  }
}
