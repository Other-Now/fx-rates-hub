package dev.fxhub.api.rates;

import java.time.OffsetDateTime;
import java.util.List;

import io.swagger.v3.oas.annotations.Operation;
import io.swagger.v3.oas.annotations.tags.Tag;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.RequestAttribute;
import org.springframework.web.bind.annotation.RestController;

import dev.fxhub.api.auth.Principal;
import dev.fxhub.api.auth.RequiresScope;
import dev.fxhub.api.tenancy.TenantDb;

@RestController
@Tag(name = "providers")
public class ProvidersController {

    public record ProviderStatus(String id, String base, OffsetDateTime lastSuccessAt, int consecutiveFailures,
                                 String lastError, boolean stale) {}

    private final TenantDb db;

    public ProvidersController(TenantDb db) {
        this.db = db;
    }

    @GetMapping("/v1/providers")
    @RequiresScope("rates:read")
    @Operation(summary = "Providers this tenant is entitled to, with a stale flag",
            description = "stale = no payload accepted within the provider's stale_after window (fetch failures and "
                    + "rejected payloads both count as no payload).")
    public List<ProviderStatus> list(@RequestAttribute(Principal.ATTR) Principal p) {
        return db.read(p, jdbc -> jdbc.sql("""
                        select p.id, p.base, s.last_success_at, s.consecutive_failures, s.last_error,
                               coalesce(now() - s.last_success_at > p.stale_after, true) as stale
                        from provider_status s join provider p on p.id = s.provider
                        order by p.id""")
                .query((rs, i) -> new ProviderStatus(rs.getString("id"), rs.getString("base"),
                        rs.getObject("last_success_at", OffsetDateTime.class), rs.getInt("consecutive_failures"),
                        rs.getString("last_error"), rs.getBoolean("stale")))
                .list());
    }
}
