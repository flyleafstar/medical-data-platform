package com.lingshu.medgov.pilot;

import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.*;

@Service
public class PilotAudit {
  private final PilotStore db;

  public PilotAudit(PilotStore db) {
    this.db = db;
  }

  @Transactional(propagation = Propagation.REQUIRES_NEW)
  public void failure(String actor, String target, int status) {
    db.audit(
        actor,
        "REQUEST_DENIED",
        target.length() > 128 ? "API" : target,
        "HTTP " + status + "，未完成操作");
  }
}
