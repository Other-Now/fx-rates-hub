package dev.fxhub.api;

import org.springframework.boot.context.properties.ConfigurationProperties;

/**
 * @param cursorSecret          HMAC key for pagination cursors (cursors are bound to tenant + query)
 * @param maxPageSize           upper bound for ?limit
 * @param unsafeSessionTenant   CONTROL ONLY: set the tenant with a session-level SET outside a transaction,
 *                              the way it is easy to get wrong with a connection pool (see results/tenancy.md)
 * @param offsetPagination      BENCH ONLY: accept ?offset= on /v1/rates to compare against keyset pagination
 * @param asOfSource            "watermark" (default): clamp as_of to the publication watermark;
 *                              "now": CONTROL ONLY, the non-repeatable behaviour (results/asof.md)
 */
@ConfigurationProperties("fxhub")
public record FxProperties(String cursorSecret, int maxPageSize, boolean unsafeSessionTenant, boolean offsetPagination,
                           String asOfSource) {
    public FxProperties {
        if (cursorSecret == null || cursorSecret.length() < 16) {
            throw new IllegalArgumentException("fxhub.cursor-secret must be at least 16 characters");
        }
        if (maxPageSize <= 0) maxPageSize = 5000;
        if (asOfSource == null) asOfSource = "watermark";
        if (!asOfSource.equals("watermark") && !asOfSource.equals("now")) {
            throw new IllegalArgumentException("fxhub.as-of-source must be watermark or now");
        }
    }

    public boolean watermark() {
        return asOfSource.equals("watermark");
    }
}
