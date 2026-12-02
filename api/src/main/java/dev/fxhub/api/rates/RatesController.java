package dev.fxhub.api.rates;

import java.math.BigDecimal;
import java.time.LocalDate;
import java.time.OffsetDateTime;
import java.time.ZoneOffset;
import java.util.ArrayList;
import java.util.List;

import io.swagger.v3.oas.annotations.Operation;
import io.swagger.v3.oas.annotations.Parameter;
import io.swagger.v3.oas.annotations.tags.Tag;
import org.springframework.format.annotation.DateTimeFormat;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PathVariable;
import org.springframework.web.bind.annotation.RequestAttribute;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RequestParam;
import org.springframework.web.bind.annotation.RestController;

import dev.fxhub.api.FxProperties;
import dev.fxhub.api.auth.Principal;
import dev.fxhub.api.auth.RequiresScope;
import dev.fxhub.api.conversions.CurrencyMath;
import dev.fxhub.api.rates.RateRepository.ListQuery;
import dev.fxhub.api.rates.RateRepository.RateRow;
import dev.fxhub.api.tenancy.TenantDb;
import dev.fxhub.api.web.ApiException;
import dev.fxhub.api.web.CursorCodec;
import dev.fxhub.api.web.Params;

@RestController
@RequestMapping("/v1/rates")
@Tag(name = "rates")
public class RatesController {
    private static final LocalDate EPOCH = LocalDate.of(1999, 1, 4);

    public record RatePage(List<RateRow> data, OffsetDateTime asOf, String nextCursor) {}

    public record LegView(String currency, String rate, OffsetDateTime recordedAt) {}

    public record PairRate(String provider, String from, String to, LocalDate requestedDate, LocalDate rateDate,
                           String rate, String via, List<LegView> legs, OffsetDateTime asOf) {}

    private final TenantDb db;
    private final RateRepository repo;
    private final CursorCodec cursors;
    private final FxProperties props;

    public RatesController(TenantDb db, RateRepository repo, CursorCodec cursors, FxProperties props) {
        this.db = db;
        this.repo = repo;
        this.cursors = cursors;
        this.props = props;
    }

    @GetMapping
    @RequiresScope("rates:read")
    @Operation(summary = "List rates as they were known at `as_of` (default: latest published), keyset-paginated",
            description = "Ordered by (date, provider, quote). Pass `next_cursor` back as `cursor` for the next page; "
                    + "the cursor pins the first page's as_of, so all pages read the same snapshot. The response's `as_of` is "
                    + "min(requested, publication watermark) and is repeatable. Rates are decimal strings.")
    public RatePage list(
            @RequestAttribute(Principal.ATTR) Principal p,
            @RequestParam(required = false) String provider,
            @Parameter(description = "comma-separated ISO codes") @RequestParam(required = false) List<String> quote,
            @RequestParam(required = false) @DateTimeFormat(iso = DateTimeFormat.ISO.DATE) LocalDate from,
            @RequestParam(required = false) @DateTimeFormat(iso = DateTimeFormat.ISO.DATE) LocalDate to,
            @RequestParam(name = "as_of", required = false) @DateTimeFormat(iso = DateTimeFormat.ISO.DATE_TIME) OffsetDateTime asOf,
            @RequestParam(defaultValue = "500") int limit,
            @RequestParam(required = false) String cursor,
            @Parameter(hidden = true) @RequestParam(required = false) Integer offset) {
        Params.provider(provider);
        if (quote != null) quote.forEach(q -> Params.currency("quote", q));
        if (limit < 1 || limit > props.maxPageSize()) throw ApiException.badRequest("limit must be 1.." + props.maxPageSize());
        if (offset != null && !props.offsetPagination()) throw ApiException.badRequest("offset pagination is disabled; use cursor");
        LocalDate f = from == null ? EPOCH : from;
        LocalDate t = to == null ? LocalDate.now(ZoneOffset.UTC).plusDays(1) : to;
        String filters = CursorCodec.filterHash(provider, quote, f, t, limit);

        return db.read(p, jdbc -> {
            OffsetDateTime snapshot = null;
            LocalDate ad = null;
            String ap = null, aq = null;
            if (cursor != null) {
                List<String> c = cursors.decode(p.tenantId(), "rates", cursor, 5);
                if (!c.get(0).equals(filters)) throw ApiException.badRequest("cursor belongs to a different query");
                snapshot = OffsetDateTime.parse(c.get(1));
                ad = LocalDate.parse(c.get(2));
                ap = c.get(3);
                aq = c.get(4);
            } else {
                snapshot = repo.snapshot(jdbc, Params.micros(asOf), props.watermark());
            }
            List<RateRow> rows = repo.list(jdbc, new ListQuery(f, t, provider, quote, snapshot, limit + 1, ad, ap, aq, offset));
            String next = null;
            if (rows.size() > limit) {
                rows = rows.subList(0, limit);
                RateRow last = rows.get(limit - 1);
                if (offset == null) {
                    next = cursors.encode(p.tenantId(), "rates",
                            List.of(filters, snapshot.toString(), last.date().toString(), last.provider(), last.quote()));
                }
            }
            return new RatePage(rows, snapshot, next);
        });
    }

    @GetMapping("/{from}/{to}")
    @RequiresScope("rates:read")
    @Operation(summary = "Rate for one currency pair on a date, crossing through the provider's base (EUR or USD)",
            description = "Uses the latest business date on or before `date` (up to 7 days back). "
                    + "`rate` is informational (18 significant digits); conversions never use it.")
    public PairRate pair(
            @RequestAttribute(Principal.ATTR) Principal p,
            @PathVariable String from, @PathVariable String to,
            @RequestParam(defaultValue = "ecb") String provider,
            @RequestParam(required = false) @DateTimeFormat(iso = DateTimeFormat.ISO.DATE) LocalDate date,
            @RequestParam(name = "as_of", required = false) @DateTimeFormat(iso = DateTimeFormat.ISO.DATE_TIME) OffsetDateTime asOf) {
        Params.currency("from", from);
        Params.currency("to", to);
        Params.provider(provider);
        LocalDate d = date == null ? LocalDate.now(ZoneOffset.UTC) : date;
        return db.read(p, jdbc -> {
            OffsetDateTime snapshot = repo.snapshot(jdbc, Params.micros(asOf), props.watermark());
            String base = repo.baseOf(jdbc, provider).orElseThrow();
            var legs = repo.legs(jdbc, provider, base, d, snapshot, List.of(from, to))
                    .orElseThrow(() -> ApiException.notFound("no " + provider + " rates within 7 days before " + d));
            var lf = legs.byCurrency().get(from);
            var lt = legs.byCurrency().get(to);
            if (lf == null || lt == null) {
                throw ApiException.notFound(provider + " has no rate for " + (lf == null ? from : to) + " on " + legs.rateDate());
            }
            List<LegView> views = new ArrayList<>();
            for (var l : List.of(lf, lt)) {
                if (l.recordedAt() != null) views.add(new LegView(l.currency(), l.rate().toPlainString(), l.recordedAt()));
            }
            BigDecimal rate = CurrencyMath.crossRate(lf.rate(), lt.rate());
            return new PairRate(provider, from, to, d, legs.rateDate(), rate.toPlainString(), base, views, snapshot);
        });
    }
}
