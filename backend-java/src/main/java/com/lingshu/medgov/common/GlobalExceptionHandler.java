package com.lingshu.medgov.common;

import cn.dev33.satoken.exception.NotLoginException;
import org.springframework.context.annotation.Profile;
import cn.dev33.satoken.exception.NotPermissionException;
import cn.dev33.satoken.exception.NotRoleException;
import com.lingshu.medgov.security.SmCryptoService;
import com.lingshu.medgov.security.TenantContextHolder;
import org.springframework.http.HttpStatus;
import org.springframework.http.ResponseEntity;
import org.springframework.validation.FieldError;
import org.springframework.web.bind.MethodArgumentNotValidException;
import org.springframework.web.bind.annotation.ExceptionHandler;
import org.springframework.web.bind.annotation.RestControllerAdvice;

import java.util.stream.Collectors;

/**
 * 全局异常统一包装处理器，确保所有异常响应均遵循 {@link ApiEnvelope} 结构并附带 SM3 追踪摘要.
 */
@Profile("legacy-demo")
@RestControllerAdvice
public class GlobalExceptionHandler {

    private final SmCryptoService smCryptoService;

    public GlobalExceptionHandler(SmCryptoService smCryptoService) {
        this.smCryptoService = smCryptoService;
    }

    @ExceptionHandler(IllegalArgumentException.class)
    public ResponseEntity<ApiEnvelope<Void>> handleIllegalArgument(IllegalArgumentException ex) {
        return ResponseEntity.status(HttpStatus.BAD_REQUEST)
                .body(ApiEnvelope.fail(40001, ex.getMessage(), traceId("BAD_REQUEST")));
    }

    @ExceptionHandler(MethodArgumentNotValidException.class)
    public ResponseEntity<ApiEnvelope<Void>> handleValidation(MethodArgumentNotValidException ex) {
        String detail = ex.getBindingResult().getFieldErrors().stream()
                .map(this::formatFieldError)
                .collect(Collectors.joining("; "));
        return ResponseEntity.status(HttpStatus.BAD_REQUEST)
                .body(ApiEnvelope.fail(40002, detail.isBlank() ? "请求参数校验失败" : detail, traceId("VALIDATION_ERROR")));
    }

    @ExceptionHandler(IllegalStateException.class)
    public ResponseEntity<ApiEnvelope<Void>> handleIllegalState(IllegalStateException ex) {
        return ResponseEntity.status(HttpStatus.CONFLICT)
                .body(ApiEnvelope.fail(40901, ex.getMessage(), traceId("STATE_CONFLICT")));
    }

    @ExceptionHandler(NotLoginException.class)
    public ResponseEntity<ApiEnvelope<Void>> handleNotLogin(NotLoginException ex) {
        return ResponseEntity.status(HttpStatus.UNAUTHORIZED)
                .body(ApiEnvelope.fail(40101, "未认证会话: " + ex.getMessage(), traceId("UNAUTHENTICATED")));
    }

    @ExceptionHandler({NotPermissionException.class, NotRoleException.class})
    public ResponseEntity<ApiEnvelope<Void>> handleAccessDenied(Exception ex) {
        return ResponseEntity.status(HttpStatus.FORBIDDEN)
                .body(ApiEnvelope.fail(40301, "权限不足: " + ex.getMessage(), traceId("FORBIDDEN")));
    }

    @ExceptionHandler(Exception.class)
    public ResponseEntity<ApiEnvelope<Void>> handleGeneric(Exception ex) {
        return ResponseEntity.status(HttpStatus.INTERNAL_SERVER_ERROR)
                .body(ApiEnvelope.fail(50000, "内部服务异常: " + ex.getMessage(), traceId("INTERNAL_ERROR")));
    }

    private String formatFieldError(FieldError error) {
        return error.getField() + ": " + error.getDefaultMessage();
    }

    private String traceId(String action) {
        return smCryptoService.generateTraceId(TenantContextHolder.getTenantId(), action);
    }
}
