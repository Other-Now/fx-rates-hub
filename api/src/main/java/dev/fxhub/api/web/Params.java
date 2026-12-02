package dev.fxhub.api.web;

import java.time.OffsetDateTime;
import java.time.temporal.ChronoUnit;
import java.util.Set;

import dev.fxhub.api.conversions.Iso4217;

/** Shared request-parameter checks. */
public final class Params {
    public static final Set<String> PROVIDERS = Set.of("ecb", "fawaz", "erapi");

    private Params() {}

    public static String currency(String name, String v) {
        if (v == null || !v.matches("[A-Z]{3}") || Iso4217.minorUnits(v).isEmpty()) {
            throw ApiException.badRequest(name + " must be an active ISO 4217 code, got '" + v + "'");
        }
        return v;
    }

    public static String provider(String v) {
        if (v != null && !PROVIDERS.contains(v)) throw ApiException.badRequest("unknown provider '" + v + "'");
        return v;
    }

    /** Postgres keeps microseconds; truncate so a value echoed back in a cursor compares equal. */
    public static OffsetDateTime micros(OffsetDateTime t) {
        return t == null ? null : t.truncatedTo(ChronoUnit.MICROS);
    }
}
