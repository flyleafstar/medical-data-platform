package com.lingshu.medgov.pilot;

import jakarta.servlet.http.HttpServletRequest;
import java.util.*;
import org.springframework.core.Ordered;
import org.springframework.core.annotation.Order;
import org.springframework.http.*;
import org.springframework.http.converter.HttpMessageNotReadableException;
import org.springframework.web.bind.MissingServletRequestParameterException;
import org.springframework.web.bind.annotation.*;
import org.springframework.web.method.annotation.MethodArgumentTypeMismatchException;
import org.springframework.web.multipart.MaxUploadSizeExceededException;
import org.springframework.web.multipart.support.MissingServletRequestPartException;

@Order(Ordered.HIGHEST_PRECEDENCE)
@RestControllerAdvice(assignableTypes = PilotController.class)
public class PilotErrors {
  private final PilotAudit audit;

  public PilotErrors(PilotAudit audit) {
    this.audit = audit;
  }

  @ExceptionHandler(PilotException.class)
  ResponseEntity<?> expected(PilotException e, HttpServletRequest request) {
    return error(e.status, e.getMessage(), request);
  }

  @ExceptionHandler({
    HttpMessageNotReadableException.class,
    MissingServletRequestParameterException.class,
    MissingServletRequestPartException.class,
    MethodArgumentTypeMismatchException.class
  })
  ResponseEntity<?> bad(Exception e, HttpServletRequest request) {
    return error(400, "请求格式不正确或缺少必要字段，请检查后重试", request);
  }

  @ExceptionHandler(MaxUploadSizeExceededException.class)
  ResponseEntity<?> tooLarge(Exception e, HttpServletRequest request) {
    return error(413, "上传文件不能超过5MB", request);
  }

  @ExceptionHandler(Exception.class)
  ResponseEntity<?> unexpected(Exception e, HttpServletRequest request) {
    return error(500, "服务未能完成操作，请稍后重试并查看运行日志", request);
  }

  private ResponseEntity<?> error(int status, String message, HttpServletRequest request) {
    PilotAuth.Session session = (PilotAuth.Session) request.getAttribute("pilotSession");
    try {
      audit.failure(
          session == null ? "ANONYMOUS" : session.user().id(), request.getRequestURI(), status);
    } catch (Exception ignored) {
    }
    Map<String, Object> body = new LinkedHashMap<>();
    body.put("code", status);
    body.put("message", message);
    body.put("data", null);
    return ResponseEntity.status(status).body(body);
  }
}
