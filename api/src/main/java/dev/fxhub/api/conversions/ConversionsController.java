package dev.fxhub.api.conversions;

import java.math.BigDecimal;
import java.math.RoundingMode;
import java.time.LocalDate;
import java.time.OffsetDateTime;
import java.time.ZoneOffset;
import java.util.List;

import io.micrometer.core.instrument.MeterRegistry;
import io.swagger.v3.oas.annotations.Operation;
import io.swagger.v3.oas.annotations.media.Schema;
import io.swagger.v3.oas.annotations.tags.Tag;
import org.springframework.http.HttpStatus;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.RequestAttribute;
import org.springframework.web.bind.annotation.RequestBody;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RequestParam;
import org.springframework.web.bind.annotation.ResponseStatus;
import org.springframework.web.bind.annotation.RestController;

import dev.fxhub.api.FxProperties;
import dev.fxhub.api.auth.Principal;
import dev.fxhub.api.auth.RequiresScope;
import dev.fxhub.api.rates.RateRepository;
import dev.fxhub.api.tenancy.TenantDb;
import dev.fxhub.api.web.ApiException;
import dev.fxhub.api.web.CursorCodec;
import dev.fxhub.api.web.Params;

@RestController
@RequestMapping("/v1/conversions")
@Tag(name = "conversions")
public class ConversionsController {
    private static final org.slf4j.Logger log = org.slf4j.LoggerFactory.getLogger(ConversionsController.class);
    private static final BigDecimal MAX_AMOUNT = new BigDecimal("1e15");

    public record ConversionRequest(
            @Schema(example = "GBP") String from,
            @Schema(example = "JPY") String to,
            @Schema(description = "decimal string, at most the source currency's minor units", example = "1250.50") String amount,
            @Schema(description = "business date (default today, UTC); the latest fix on or before it is used") LocalDate date,
            @Schema(description = "answer as known at this instant (default now)") OffsetDateTime asOf,
            @Schema(defaultValue = "ecb") String provider,
            @Schema(defaultValue = "HALF_UP", allowableValues = {"HALF_UP", "HALF_EVEN"}) String rounding) {}

    public record Conversion(long id, String provider, String from, String to, String amount, String result,
                             LocalDate rateDate, String rate, String via, String rounding, OffsetDateTime asOf,
                             OffsetDateTime createdAt) {}

    public record ConversionPage(List<Conversion> data, String nextCursor) {}

    private final TenantDb db;
    private final RateRepository rates;
    private final CursorCodec cursors;
    private final MeterRegistry meters;
    private final FxProperties props;

    public ConversionsController(TenantDb db, RateRepository rates, CursorCodec cursors, MeterRegistry meters,
                                 FxProperties props) {
        this.props = props;
        this.db = db;
        this.rates = rates;
        this.cursors = cursors;
        this.meters = meters;
    }

    @PostMapping
    @ResponseStatus(HttpStatus.CREATED)
    @RequiresScope("conversions:write")
    @Operation(summary = "Convert an amount; the result is recorded in the tenant's conversion history",
            description = "amount * q(to) / q(from), with q = units per 1 unit of the provider's base, rounded once "
                    + "to the target currency's ISO 4217 minor units.")
    public Conversion convert(@RequestAttribute(Principal.ATTR) Principal p, @RequestBody ConversionRequest req) {
        String from = Params.currency("from", req.from());
        String to = Params.currency("to", req.to());
        String provider = req.provider() == null ? "ecb" : Params.provider(req.provider());
        RoundingMode mode = switch (req.rounding() == null ? "HALF_UP" : req.rounding()) {
            case "HALF_UP" -> RoundingMode.HALF_UP;
            case "HALF_EVEN" -> RoundingMode.HALF_EVEN;
            default -> throw ApiException.badRequest("rounding must be HALF_UP or HALF_EVEN");
        };
        BigDecimal amount = parseAmount(req.amount(), from);
        LocalDate date = req.date() == null ? LocalDate.now(ZoneOffset.UTC) : req.date();
        int scale = Iso4217.minorUnits(to).getAsInt();

        Conversion c = db.write(p, jdbc -> {
            OffsetDateTime asOf = rates.snapshot(jdbc, Params.micros(req.asOf()), props.watermark());
            String base = rates.baseOf(jdbc, provider).orElseThrow();
            var legs = rates.legs(jdbc, provider, base, date, asOf, List.of(from, to))
                    .orElseThrow(() -> ApiException.notFound("no " + provider + " rates within 7 days before " + date));
            var lf = legs.byCurrency().get(from);
            var lt = legs.byCurrency().get(to);
            if (lf == null || lt == null) {
                throw ApiException.notFound(provider + " has no rate for " + (lf == null ? from : to) + " on " + legs.rateDate());
            }
            BigDecimal result = CurrencyMath.convert(amount, lf.rate(), lt.rate(), scale, mode);
            var row = jdbc.sql("""
                            insert into conversion (provider, from_ccy, to_ccy, amount, result, rate_date, as_of)
                            values (:p, :f, :t, :a, :r, :d, :asOf) returning id, created_at""")
                    .param("p", provider).param("f", from).param("t", to).param("a", amount).param("r", result)
                    .param("d", legs.rateDate()).param("asOf", asOf)
                    .query((rs, i) -> new Object[] {rs.getLong(1), rs.getObject(2, OffsetDateTime.class)})
                    .single();
            return new Conversion((Long) row[0], provider, from, to, amount.toPlainString(), result.toPlainString(),
                    legs.rateDate(), CurrencyMath.crossRate(lf.rate(), lt.rate()).toPlainString(), base, mode.name(),
                    asOf, (OffsetDateTime) row[1]);
        });
        meters.counter("fx.conversions", "provider", provider).increment();
        log.info("conversion id={} provider={} {}->{} rate_date={}", c.id(), provider, from, to, c.rateDate());
        return c;
    }

    @GetMapping
    @RequiresScope("conversions:read")
    @Operation(summary = "This tenant's conversion history, newest first, keyset-paginated")
    public ConversionPage history(@RequestAttribute(Principal.ATTR) Principal p,
                                  @RequestParam(defaultValue = "100") int limit,
                                  @RequestParam(required = false) String cursor) {
        if (limit < 1 || limit > 1000) throw ApiException.badRequest("limit must be 1..1000");
        String filters = CursorCodec.filterHash("conversions", limit);
        Long before = null;
        if (cursor != null) {
            List<String> c = cursors.decode(p.tenantId(), "conversions", cursor, 2);
            if (!c.get(0).equals(filters)) throw ApiException.badRequest("cursor belongs to a different query");
            before = Long.parseLong(c.get(1));
        }
        Long b = before;
        return db.read(p, jdbc -> {
            List<Conversion> rows = jdbc.sql("""
                            select id, provider, from_ccy, to_ccy, amount, result, rate_date, as_of, created_at
                            from conversion where (cast(:before as bigint) is null or id < :before)
                            order by id desc limit :lim""")
                    .param("before", b).param("lim", limit + 1)
                    .query((rs, i) -> new Conversion(rs.getLong("id"), rs.getString("provider"), rs.getString("from_ccy"),
                            rs.getString("to_ccy"), rs.getBigDecimal("amount").toPlainString(),
                            rs.getBigDecimal("result").toPlainString(), rs.getObject("rate_date", LocalDate.class),
                            null, null, null, rs.getObject("as_of", OffsetDateTime.class),
                            rs.getObject("created_at", OffsetDateTime.class)))
                    .list();
            String next = null;
            if (rows.size() > limit) {
                rows = rows.subList(0, limit);
                next = cursors.encode(p.tenantId(), "conversions", List.of(filters, Long.toString(rows.get(limit - 1).id())));
            }
            return new ConversionPage(rows, next);
        });
    }

    static BigDecimal parseAmount(String s, String currency) {
        BigDecimal a;
        try {
            a = new BigDecimal(s == null ? "" : s);
        } catch (NumberFormatException e) {
            throw ApiException.badRequest("amount must be a decimal string, got '" + s + "'");
        }
        if (a.signum() < 0 || a.compareTo(MAX_AMOUNT) > 0) throw ApiException.badRequest("amount must be in [0, 1e15]");
        int minor = Iso4217.minorUnits(currency).getAsInt();
        if (a.stripTrailingZeros().scale() > minor) {
            throw ApiException.badRequest(currency + " has " + minor + " minor units; amount " + s + " has more decimals");
        }
        return a;
    }
}
