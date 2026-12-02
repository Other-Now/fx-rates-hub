package dev.fxhub.api;

import static org.assertj.core.api.Assertions.assertThat;

import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.security.MessageDigest;
import java.sql.Connection;
import java.sql.DriverManager;
import java.sql.SQLException;
import java.sql.Statement;
import java.util.ArrayList;
import java.util.HashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.stream.Stream;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import io.zonky.test.db.postgres.embedded.EmbeddedPostgres;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.boot.test.web.client.TestRestTemplate;
import org.springframework.http.HttpEntity;
import org.springframework.http.HttpHeaders;
import org.springframework.http.HttpMethod;
import org.springframework.http.MediaType;
import org.springframework.http.ResponseEntity;
import org.springframework.test.context.DynamicPropertyRegistry;
import org.springframework.test.context.DynamicPropertySource;

/**
 * End to end on a real Postgres 16 (embedded binaries, no Docker), with the API connected as the non-owner
 * role so row-level security is in force, and the schema built from the same db/migrations the ingester applies.
 */
@SpringBootTest(webEnvironment = SpringBootTest.WebEnvironment.RANDOM_PORT)
class ApiIntegrationTest {
    static final EmbeddedPostgres PG;
    static final String KEY_A = "fxh_test_key_tenant_a_0123456789";     // ecb only, all scopes
    static final String KEY_B = "fxh_test_key_tenant_b_0123456789";     // fawaz only, all scopes
    static final String KEY_A_RO = "fxh_test_key_tenant_a_readonly_01";  // tenant A, rates:read only

    static {
        try {
            PG = EmbeddedPostgres.builder().start();
            setUpDatabase();
        } catch (Exception e) {
            throw new IllegalStateException(e);
        }
    }

    @DynamicPropertySource
    static void props(DynamicPropertyRegistry r) {
        r.add("spring.datasource.url", () -> "jdbc:postgresql://localhost:" + PG.getPort() + "/fxhub?stringtype=unspecified");
        r.add("spring.datasource.username", () -> "fxhub_api");
        r.add("spring.datasource.password", () -> "fxhub_api");
        r.add("logging.structured.format.console", () -> "");
    }

    @AfterAll
    static void stop() throws IOException {
        PG.close();
    }

    static Connection as(String user, String db) throws SQLException {
        return DriverManager.getConnection("jdbc:postgresql://localhost:" + PG.getPort() + "/" + db, user, user);
    }

    static void setUpDatabase() throws Exception {
        try (Connection c = PG.getPostgresDatabase().getConnection(); Statement s = c.createStatement()) {
            // one statement per execute: CREATE DATABASE cannot run inside the implicit multi-statement transaction
            for (String stmt : Files.readString(Path.of("../db/bootstrap.sql")).replaceAll("(?m)^--.*$", "").split(";")) {
                if (!stmt.isBlank()) s.execute(stmt);
            }
        }
        Path dir = Path.of(System.getProperty("fxhub.migrations", "../db/migrations"));
        try (Connection c = as("fxhub", "fxhub"); Statement s = c.createStatement();
             Stream<Path> files = Files.list(dir)) {
            for (Path f : files.filter(p -> p.getFileName().toString().matches("V\\d+__.*\\.sql"))
                    .sorted((x, y) -> Integer.compare(version(x), version(y))).toList()) {
                s.execute(Files.readString(f));
            }
            s.execute("""
                    insert into ingest_run (provider, status) values ('ecb', 'ok'), ('fawaz', 'ok'), ('ecb', 'ok');
                    insert into fx_rate (provider, base, quote, rate_date, recorded_at, rate, run_id)
                    select 'ecb', 'EUR', q, d::date, '2026-01-01T00:00:00Z', r, 1
                    from (values ('USD', 1.1), ('GBP', 0.86), ('JPY', 170), ('CHF', 0.94)) v(q, r),
                         generate_series('2025-12-01'::date, '2025-12-31'::date, '1 day') d;
                    insert into fx_rate (provider, base, quote, rate_date, recorded_at, rate, run_id)
                    select 'fawaz', 'EUR', q, '2025-12-31', '2026-01-01T00:00:00Z', r, 2
                    from (values ('USD', 1.2), ('GBP', 0.9)) v(q, r);
                    -- a restatement of one value, recorded a day later
                    insert into fx_rate (provider, base, quote, rate_date, recorded_at, rate, run_id)
                    values ('ecb', 'EUR', 'USD', '2025-12-31', '2026-01-02T00:00:00Z', 1.2, 3);
                    update publication set watermark = '2026-01-02T00:00:00Z';
                    insert into tenant (name) values ('a'), ('b');
                    insert into entitlement values (1, 'ecb'), (2, 'fawaz');
                    """);
            insertKey(s, KEY_A, 1, "{rates:read,conversions:write,conversions:read}");
            insertKey(s, KEY_B, 2, "{rates:read,conversions:write,conversions:read}");
            insertKey(s, KEY_A_RO, 1, "{rates:read}");
        }
    }

    static int version(Path p) {
        return Integer.parseInt(p.getFileName().toString().replaceAll("^V(\\d+)__.*", "$1"));
    }

    static void insertKey(Statement s, String key, int tenant, String scopes) throws Exception {
        String hex = java.util.HexFormat.of().formatHex(MessageDigest.getInstance("SHA-256").digest(key.getBytes(StandardCharsets.UTF_8)));
        s.execute("insert into api_key (tenant_id, prefix, key_hash, scopes) values (" + tenant + ", '" + key.substring(0, 8)
                + "', decode('" + hex + "', 'hex'), '" + scopes + "')");
    }

    @Autowired TestRestTemplate http;
    final ObjectMapper json = new ObjectMapper();

    JsonNode get(String key, String url, int expectStatus) throws Exception {
        var h = new HttpHeaders();
        if (key != null) h.set("X-API-Key", key);
        ResponseEntity<String> r = http.exchange(url, HttpMethod.GET, new HttpEntity<>(h), String.class);
        assertThat(r.getStatusCode().value()).as(url + " -> " + r.getBody()).isEqualTo(expectStatus);
        return r.getBody() == null ? null : json.readTree(r.getBody());
    }

    JsonNode post(String key, String url, Map<String, Object> body, int expectStatus) throws Exception {
        var h = new HttpHeaders();
        h.set("X-API-Key", key);
        h.setContentType(MediaType.APPLICATION_JSON);
        ResponseEntity<String> r = http.exchange(url, HttpMethod.POST, new HttpEntity<>(json.writeValueAsString(body), h), String.class);
        assertThat(r.getStatusCode().value()).as(url + " -> " + r.getBody()).isEqualTo(expectStatus);
        return json.readTree(r.getBody());
    }

    @Test
    void keysetPaginationReturnsEveryRowOnceAndOnlyEntitledProviders() throws Exception {
        Set<String> seen = new HashSet<>();
        String cursor = null;
        int pages = 0;
        do {
            JsonNode page = get(KEY_A, "/v1/rates?limit=7" + (cursor == null ? "" : "&cursor=" + cursor), 200);
            for (JsonNode r : page.get("data")) {
                assertThat(r.get("provider").asText()).isEqualTo("ecb");
                assertThat(seen.add(r.get("date").asText() + r.get("quote").asText())).isTrue();
            }
            cursor = page.path("next_cursor").isMissingNode() || page.get("next_cursor").isNull() ? null : page.get("next_cursor").asText();
            pages++;
        } while (cursor != null);
        assertThat(seen).hasSize(31 * 4);
        assertThat(pages).isEqualTo(18);
    }

    @Test
    void asOfReturnsTheValueKnownAtThatInstant() throws Exception {
        String q = "/v1/rates?quote=USD&from=2025-12-31&to=2025-12-31";
        assertThat(get(KEY_A, q, 200).get("data").get(0).get("rate").asText()).isEqualTo("1.2");
        assertThat(get(KEY_A, q + "&as_of=2026-01-01T12:00:00Z", 200).get("data").get(0).get("rate").asText()).isEqualTo("1.1");
        assertThat(get(KEY_A, q + "&as_of=2025-12-31T23:59:59Z", 200).get("data")).isEmpty();
        // a future as_of is clamped to the publication watermark, and reported
        assertThat(get(KEY_A, q + "&as_of=2030-01-01T00:00:00Z", 200).get("as_of").asText()).isEqualTo("2026-01-02T00:00:00Z");
    }

    @Test
    void entitlementsAreEnforcedByRowLevelSecurity() throws Exception {
        assertThat(get(KEY_A, "/v1/rates?provider=fawaz", 200).get("data")).isEmpty();
        get(KEY_A, "/v1/rates/GBP/USD?provider=fawaz&date=2025-12-31", 404);
        assertThat(get(KEY_B, "/v1/rates/GBP/USD?provider=fawaz&date=2025-12-31", 200).get("rate").asText()).isEqualTo("1.33333333333333333");
        JsonNode providers = get(KEY_B, "/v1/providers", 200);
        assertThat(providers).hasSize(1);
        assertThat(providers.get(0).get("id").asText()).isEqualTo("fawaz");
    }

    @Test
    void conversionsAreExactAndPrivatePerTenant() throws Exception {
        JsonNode c = post(KEY_A, "/v1/conversions", Map.of("from", "GBP", "to", "JPY", "amount", "100.00", "date", "2026-01-04"), 201);
        assertThat(c.get("rate_date").asText()).isEqualTo("2025-12-31");   // latest fix on or before the date
        assertThat(c.get("result").asText()).isEqualTo("19767");            // 100 * 170 / 0.86 = 19767.44 -> 0 dp
        post(KEY_A, "/v1/conversions", Map.of("from", "JPY", "to", "USD", "amount", "10.5"), 400);
        post(KEY_B, "/v1/conversions", Map.of("from", "GBP", "to", "USD", "amount", "1.00", "provider", "fawaz", "date", "2025-12-31"), 201);
        List<Long> aIds = new ArrayList<>();
        get(KEY_A, "/v1/conversions", 200).get("data").forEach(n -> aIds.add(n.get("id").asLong()));
        assertThat(aIds).contains(c.get("id").asLong());
        get(KEY_B, "/v1/conversions", 200).get("data").forEach(n -> assertThat(aIds).doesNotContain(n.get("id").asLong()));
    }

    @Test
    void authenticationScopesAndCursorBinding() throws Exception {
        get(null, "/v1/rates", 401);
        get("fxh_not_a_real_key_000000000000", "/v1/rates", 401);
        get(KEY_A_RO, "/v1/conversions", 403);
        String cursor = get(KEY_A, "/v1/rates?limit=5", 200).get("next_cursor").asText();
        get(KEY_B, "/v1/rates?limit=5&cursor=" + cursor, 400);         // another tenant's cursor
        get(KEY_A, "/v1/rates?limit=6&cursor=" + cursor, 400);         // same tenant, different query
    }

    @Test
    void errorsAreProblemJson() throws Exception {
        JsonNode p = get(KEY_A, "/v1/rates/XXX/USD", 400);
        assertThat(p.get("status").asInt()).isEqualTo(400);
        assertThat(p.get("detail").asText()).contains("ISO 4217");
    }

    /** The committed api/openapi.json must match what the code serves; -Dfxhub.updateOpenapi=true rewrites it. */
    @Test
    void openApiContractHasNotDrifted() throws Exception {
        JsonNode live = get(null, "/v3/api-docs", 200);
        ((com.fasterxml.jackson.databind.node.ObjectNode) live).remove("servers");
        Path file = Path.of(System.getProperty("fxhub.openapi", "openapi.json"));
        String pretty = json.writerWithDefaultPrettyPrinter().writeValueAsString(live) + "\n";
        if (Boolean.getBoolean("fxhub.updateOpenapi") || !Files.exists(file)) {
            Files.writeString(file, pretty);
        }
        assertThat(json.readTree(Files.readString(file))).as("api/openapi.json is stale: rerun with -Dfxhub.updateOpenapi=true")
                .isEqualTo(live);
    }
}
