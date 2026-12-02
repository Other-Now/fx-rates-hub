package dev.fxhub.api.auth;

import java.io.IOException;

import io.micrometer.tracing.Span;
import io.micrometer.tracing.Tracer;
import jakarta.servlet.FilterChain;
import jakarta.servlet.ServletException;
import jakarta.servlet.http.HttpServletRequest;
import jakarta.servlet.http.HttpServletResponse;
import org.slf4j.MDC;
import org.springframework.beans.factory.ObjectProvider;
import org.springframework.stereotype.Component;
import org.springframework.web.filter.OncePerRequestFilter;

/**
 * Authenticates every /v1 request from the X-API-Key header. Runs after the server observation filter, so
 * the tenant can be put on the request's span and in the log MDC.
 */
@Component
public class ApiKeyFilter extends OncePerRequestFilter {
    public static final String HEADER = "X-API-Key";

    private final ApiKeyStore keys;
    private final ObjectProvider<Tracer> tracer;

    public ApiKeyFilter(ApiKeyStore keys, ObjectProvider<Tracer> tracer) {
        this.keys = keys;
        this.tracer = tracer;
    }

    @Override
    protected boolean shouldNotFilter(HttpServletRequest req) {
        return !req.getRequestURI().startsWith("/v1/");
    }

    @Override
    protected void doFilterInternal(HttpServletRequest req, HttpServletResponse res, FilterChain chain)
            throws ServletException, IOException {
        var p = keys.resolve(req.getHeader(HEADER));
        if (p.isEmpty()) {
            res.setStatus(401);
            res.setHeader("WWW-Authenticate", "ApiKey header=\"" + HEADER + "\"");
            res.setContentType("application/problem+json");
            res.getWriter().write("{\"type\":\"about:blank\",\"title\":\"Unauthorized\",\"status\":401,"
                    + "\"detail\":\"missing or invalid " + HEADER + "\"}");
            return;
        }
        req.setAttribute(Principal.ATTR, p.get());
        String tenant = Long.toString(p.get().tenantId());
        Tracer t = tracer.getIfAvailable();
        Span span = t == null ? null : t.currentSpan();
        if (span != null) span.tag("fx.tenant", tenant);
        MDC.put("tenant", tenant);
        try {
            chain.doFilter(req, res);
        } finally {
            MDC.remove("tenant");
        }
    }
}
