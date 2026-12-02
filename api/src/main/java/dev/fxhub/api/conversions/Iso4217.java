package dev.fxhub.api.conversions;

import java.io.IOException;
import java.io.InputStream;
import java.util.HashMap;
import java.util.Map;
import java.util.OptionalInt;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;

/**
 * Minor units per ISO 4217 code, from the same SIX-derived file the ingester uses.
 * Not java.util.Currency: the JDK table lags ISO amendments (JDK 21.0.12 does not know UYW), and one
 * table shared with the ingester means both languages agree by construction.
 */
public final class Iso4217 {
    private static final Map<String, Integer> MINOR = load();

    private Iso4217() {}

    public static OptionalInt minorUnits(String code) {
        Integer m = MINOR.get(code);
        return m == null ? OptionalInt.empty() : OptionalInt.of(m);
    }

    public static Map<String, Integer> all() {
        return Map.copyOf(MINOR);
    }

    private static Map<String, Integer> load() {
        try (InputStream in = Iso4217.class.getResourceAsStream("/fxhub/iso4217.json")) {
            if (in == null) throw new IllegalStateException("fxhub/iso4217.json missing from classpath");
            JsonNode root = new ObjectMapper().readTree(in).get("currencies");
            Map<String, Integer> m = new HashMap<>();
            root.fields().forEachRemaining(e -> {
                JsonNode c = e.getValue();
                if (c.get("active").asBoolean() && c.hasNonNull("minor")) m.put(e.getKey(), c.get("minor").asInt());
            });
            return m;
        } catch (IOException e) {
            throw new IllegalStateException(e);
        }
    }
}
