package dev.fxhub.api.rates;

import java.math.BigDecimal;
import java.time.LocalDate;
import java.time.OffsetDateTime;
import java.util.ArrayList;
import java.util.HashMap;
import java.util.List;
import java.util.Map;
import java.util.Optional;

import org.springframework.jdbc.core.simple.JdbcClient;
import org.springframework.stereotype.Repository;

/** SQL over fx_rate. Every method runs inside TenantDb, so row-level security has already narrowed fx_rate. */
@Repository
public class RateRepository {

    public record RateRow(LocalDate date, String provider, String base, String quote, String rate, OffsetDateTime recordedAt) {}

    public record Leg(String currency, BigDecimal rate, OffsetDateTime recordedAt) {}

    /** Rates for one provider on one business date, as known at asOf. base = the provider's base currency. */
    public record Legs(String provider, String base, LocalDate rateDate, Map<String, Leg> byCurrency) {}

    public record ListQuery(LocalDate from, LocalDate to, String provider, List<String> quotes, OffsetDateTime asOf,
                            int limit, LocalDate afterDate, String afterProvider, String afterQuote, Integer offset) {}

    /**
     * The instant a read is answered "as of". With the publication watermark (default), it is
     * min(requested, watermark): everything stamped at or before the watermark is committed, and any in-flight
     * ingest will be stamped later, so the same as_of always gives the same answer.
     * CONTROL (fxhub.as-of-source=now): requested or the database's now(), which is not repeatable while an
     * ingest is in flight (results/asof.md).
     */
    public OffsetDateTime snapshot(JdbcClient jdbc, OffsetDateTime requested, boolean useWatermark) {
        if (!useWatermark) {
            return requested != null ? requested : jdbc.sql("select now()").query(OffsetDateTime.class).single();
        }
        OffsetDateTime w = jdbc.sql("select watermark from publication where id = 1").query(OffsetDateTime.class).single();
        return requested == null || requested.isAfter(w) ? w : requested;
    }

    /**
     * Bitemporal listing: for each (date, provider, quote) the newest version recorded at or before asOf.
     * Keyset pagination on the index order (rate_date, provider, quote); DISTINCT ON keeps the first row of each
     * group, which the ORDER BY makes the newest version.
     */
    public List<RateRow> list(JdbcClient jdbc, ListQuery q) {
        var sql = new StringBuilder("""
                select distinct on (rate_date, provider, quote) rate_date, provider, base, quote, rate, recorded_at
                from fx_rate
                where rate_date between :from and :to and recorded_at <= :asOf
                """);
        var params = new HashMap<String, Object>();
        params.put("from", q.from());
        params.put("to", q.to());
        params.put("asOf", q.asOf());
        if (q.provider() != null) {
            sql.append(" and provider = :provider");
            params.put("provider", q.provider());
        }
        if (q.quotes() != null && !q.quotes().isEmpty()) {
            sql.append(" and quote in (:quotes)");
            params.put("quotes", q.quotes());
        }
        if (q.afterDate() != null) {
            sql.append(" and (rate_date, provider, quote) > (:ad, :ap, :aq)");
            params.put("ad", q.afterDate());
            params.put("ap", q.afterProvider());
            params.put("aq", q.afterQuote());
        }
        sql.append(" order by rate_date, provider, quote, recorded_at desc limit :lim");
        params.put("lim", q.limit());
        if (q.offset() != null) {
            sql.append(" offset :off");
            params.put("off", q.offset());
        }
        return jdbc.sql(sql.toString()).params(params)
                .query((rs, i) -> new RateRow(rs.getObject("rate_date", LocalDate.class), rs.getString("provider"),
                        rs.getString("base"), rs.getString("quote"), rs.getBigDecimal("rate").toPlainString(),
                        rs.getObject("recorded_at", OffsetDateTime.class)))
                .list();
    }

    public Optional<String> baseOf(JdbcClient jdbc, String provider) {
        return jdbc.sql("select base from provider where id = :p").param("p", provider).query(String.class).optional();
    }

    /**
     * The latest business date on or before `date` (looking back up to 7 days) on which the provider published,
     * as known at asOf, and that day's rates for `currencies`. Empty if the tenant is not entitled to the provider
     * (row-level security hides the rows) or nothing was published in the window.
     */
    public Optional<Legs> legs(JdbcClient jdbc, String provider, String base, LocalDate date, OffsetDateTime asOf,
                               List<String> currencies) {
        Optional<LocalDate> day = jdbc.sql("""
                        select max(rate_date) from fx_rate
                        where provider = :p and rate_date <= :d and rate_date > :d - 7 and recorded_at <= :asOf""")
                .param("p", provider).param("d", date).param("asOf", asOf)
                .query(LocalDate.class).list().stream().filter(d -> d != null).findFirst();
        if (day.isEmpty()) return Optional.empty();
        var wanted = new ArrayList<>(currencies);
        wanted.remove(base);
        Map<String, Leg> legs = new HashMap<>();
        if (!wanted.isEmpty()) {
            jdbc.sql("""
                            select distinct on (quote) quote, rate, recorded_at from fx_rate
                            where provider = :p and rate_date = :d and quote in (:qs) and recorded_at <= :asOf
                            order by quote, recorded_at desc""")
                    .param("p", provider).param("d", day.get()).param("qs", wanted).param("asOf", asOf)
                    .query((rs, i) -> new Leg(rs.getString("quote"), rs.getBigDecimal("rate"),
                            rs.getObject("recorded_at", OffsetDateTime.class)))
                    .list().forEach(l -> legs.put(l.currency(), l));
        }
        legs.put(base, new Leg(base, BigDecimal.ONE, null));
        return Optional.of(new Legs(provider, base, day.get(), legs));
    }
}
