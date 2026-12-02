package dev.fxhub.api.auth;

import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;
import java.sql.Array;
import java.time.Duration;
import java.util.HexFormat;
import java.util.Optional;
import java.util.Set;
import java.util.concurrent.ConcurrentHashMap;

import org.springframework.jdbc.core.simple.JdbcClient;
import org.springframework.stereotype.Component;

/**
 * Looks up sha256(key) in api_key. Positive and negative results are cached briefly, so a flood of bad
 * keys costs one query per distinct key per TTL; revocation takes effect within the TTL.
 */
@Component
public class ApiKeyStore {
    static final Duration TTL = Duration.ofSeconds(30);

    private record Entry(Optional<Principal> principal, long expiresAtNanos) {}

    private final JdbcClient jdbc;
    private final ConcurrentHashMap<String, Entry> cache = new ConcurrentHashMap<>();

    public ApiKeyStore(JdbcClient jdbc) {
        this.jdbc = jdbc;
    }

    public Optional<Principal> resolve(String key) {
        if (key == null || key.length() < 16 || key.length() > 128) return Optional.empty();
        String hash = sha256Hex(key);
        Entry e = cache.get(hash);
        long now = System.nanoTime();
        if (e != null && now < e.expiresAtNanos()) return e.principal();
        Optional<Principal> p = jdbc.sql("""
                        select tenant_id, scopes from api_key
                        where key_hash = decode(:h, 'hex') and revoked_at is null""")
                .param("h", hash)
                .query((rs, i) -> {
                    Array a = rs.getArray("scopes");
                    return new Principal(rs.getLong("tenant_id"), Set.of((String[]) a.getArray()), key.substring(0, 8));
                })
                .optional();
        if (cache.size() > 10_000) cache.clear();
        cache.put(hash, new Entry(p, now + TTL.toNanos()));
        return p;
    }

    static String sha256Hex(String s) {
        try {
            return HexFormat.of().formatHex(MessageDigest.getInstance("SHA-256").digest(s.getBytes(StandardCharsets.UTF_8)));
        } catch (NoSuchAlgorithmException e) {
            throw new IllegalStateException(e);
        }
    }
}
