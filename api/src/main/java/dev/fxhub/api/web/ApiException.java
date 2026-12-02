package dev.fxhub.api.web;

import org.springframework.http.HttpStatus;

public class ApiException extends RuntimeException {
    private final HttpStatus status;

    public ApiException(HttpStatus status, String detail) {
        super(detail);
        this.status = status;
    }

    public HttpStatus status() { return status; }

    public static ApiException badRequest(String detail) { return new ApiException(HttpStatus.BAD_REQUEST, detail); }
    public static ApiException notFound(String detail) { return new ApiException(HttpStatus.NOT_FOUND, detail); }
}
