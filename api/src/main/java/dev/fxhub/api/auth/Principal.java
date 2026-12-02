package dev.fxhub.api.auth;

import java.util.Set;

/** The caller, resolved from the API key. Everything tenant-scoped flows from tenantId. */
public record Principal(long tenantId, Set<String> scopes, String keyPrefix) {
    public static final String ATTR = "fxhub.principal";
}
