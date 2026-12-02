package dev.fxhub.api.auth;

import jakarta.servlet.http.HttpServletRequest;
import jakarta.servlet.http.HttpServletResponse;
import org.springframework.http.HttpStatus;
import org.springframework.stereotype.Component;
import org.springframework.web.method.HandlerMethod;
import org.springframework.web.servlet.HandlerInterceptor;

import dev.fxhub.api.web.ApiException;

/** Enforces @RequiresScope on /v1 handlers. A /v1 handler without the annotation is a programming error: deny. */
@Component
public class ScopeInterceptor implements HandlerInterceptor {
    @Override
    public boolean preHandle(HttpServletRequest req, HttpServletResponse res, Object handler) {
        if (!(handler instanceof HandlerMethod hm) || !req.getRequestURI().startsWith("/v1/")) return true;
        RequiresScope rs = hm.getMethodAnnotation(RequiresScope.class);
        Principal p = (Principal) req.getAttribute(Principal.ATTR);
        if (rs == null || p == null || !p.scopes().contains(rs.value())) {
            throw new ApiException(HttpStatus.FORBIDDEN,
                    "API key lacks scope " + (rs == null ? "(handler has no scope)" : rs.value()));
        }
        return true;
    }
}
